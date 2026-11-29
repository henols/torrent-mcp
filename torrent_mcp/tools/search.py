"""MCP tools for Prowlarr torrent search."""

import hashlib
import threading
import time
from collections import OrderedDict
from datetime import UTC, datetime
from typing import Literal

from fastmcp.exceptions import ToolError

from torrent_mcp.clients.prowlarr import UPSTREAM_LIMIT, ProwlarrClient
from torrent_mcp.models.search import (
    AlternativeIndexer,
    CategoryRef,
    IndexerInfo,
    IndexerListResponse,
    SearchResponse,
    SearchResult,
    SearchResultItem,
)

_CACHE_TTL = 86400  # 1 day in seconds
_CACHE_MAX_ENTRIES = 2000
_ID_LENGTH = 12  # hex characters (48 bits)
MAX_LIMIT = 100

SortField = Literal["seeders", "size", "date", "leechers"]

# Search results keyed by result ID: (SearchResult, timestamp), oldest first.
_result_cache_raw: OrderedDict[str, tuple[SearchResult, float]] = OrderedDict()
# IDs that expired, so add_torrent can say "expired" instead of "not found".
_expired_ids: OrderedDict[str, None] = OrderedDict()
_cache_lock = threading.Lock()

CacheStatus = Literal["ok", "expired", "missing"]


def _purge_expired(now: float) -> None:
    """Remove expired entries. Caller holds the lock."""
    while _result_cache_raw:
        hid, (_, ts) = next(iter(_result_cache_raw.items()))
        if now - ts <= _CACHE_TTL:
            break
        del _result_cache_raw[hid]
        _mark_expired(hid)


def _mark_expired(hid: str) -> None:
    _expired_ids[hid] = None
    _expired_ids.move_to_end(hid)
    while len(_expired_ids) > _CACHE_MAX_ENTRIES:
        _expired_ids.popitem(last=False)


def _cache_lookup(hid: str) -> tuple[SearchResult | None, CacheStatus]:
    """Look up a result ID. Tells apart expired and unknown IDs."""
    with _cache_lock:
        now = time.time()
        _purge_expired(now)
        entry = _result_cache_raw.get(hid)
        if entry is not None:
            result, ts = entry
            if now - ts <= _CACHE_TTL:
                return result, "ok"
            del _result_cache_raw[hid]
            _mark_expired(hid)
        if hid in _expired_ids:
            return None, "expired"
        return None, "missing"


def _cache_get(hid: str) -> SearchResult | None:
    """Get a cached result, returning None if expired or missing."""
    return _cache_lookup(hid)[0]


def _cache_set(hid: str, result: SearchResult) -> None:
    """Store a result with the current timestamp. Evicts the oldest entries."""
    with _cache_lock:
        now = time.time()
        _purge_expired(now)
        _result_cache_raw[hid] = (result, now)
        _result_cache_raw.move_to_end(hid)
        _expired_ids.pop(hid, None)
        while len(_result_cache_raw) > _CACHE_MAX_ENTRIES:
            _result_cache_raw.popitem(last=False)


def _hash_id(key: str) -> str:
    """Generate a deterministic 12-char hex result ID."""
    return hashlib.sha256(key.encode()).hexdigest()[:_ID_LENGTH]


def _result_id(r: SearchResult) -> str:
    """Stable ID for a search result: the indexer plus its guid or download URL."""
    return _hash_id(f"{r.indexer_id}|{r.guid or r.download_url}")


def _parse_date(value: str) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _matches_categories(r: SearchResult, wanted: set[int]) -> bool:
    """True if a result is in a wanted category or one of its subcategories."""
    for cat in r.category_ids:
        if cat in wanted or (cat < 100000 and cat // 1000 * 1000 in wanted):
            return True
    return False


def _deduplicate(
    results: list[SearchResult],
) -> list[tuple[SearchResult, list[SearchResult]]]:
    """Group results with the same info hash. Results without a hash stay separate.

    The representative is the copy with the most seeders, then the lowest
    indexer ID, then the lowest result ID, so the choice is deterministic.
    """

    def rank(r: SearchResult) -> tuple[int, int, str]:
        idx = r.indexer_id if r.indexer_id is not None else 2**31
        return (-r.seeders, idx, _result_id(r))

    groups: dict[str, list[SearchResult]] = {}
    out: list[tuple[SearchResult, list[SearchResult]]] = []
    for r in results:
        if r.info_hash:
            groups.setdefault(r.info_hash, []).append(r)
        else:
            out.append((r, []))
    for members in groups.values():
        members.sort(key=rank)
        out.append((members[0], members[1:]))
    return out


def _sort(
    groups: list[tuple[SearchResult, list[SearchResult]]],
    sort_by: SortField,
    descending: bool,
) -> list[tuple[SearchResult, list[SearchResult]]]:
    """Sort deterministically. Results without a date always go last."""
    groups = sorted(
        groups,
        key=lambda g: (
            g[0].title.lower(),
            g[0].indexer_id if g[0].indexer_id is not None else 2**31,
            _result_id(g[0]),
        ),
    )
    if sort_by == "date":
        dated = [(g, _parse_date(g[0].publish_date)) for g in groups]
        with_date = [(g, d) for g, d in dated if d is not None]
        with_date.sort(key=lambda gd: gd[1], reverse=descending)
        return [g for g, _ in with_date] + [g for g, d in dated if d is None]
    attr = {"seeders": "seeders", "size": "size", "leechers": "leechers"}[sort_by]
    return sorted(groups, key=lambda g: int(getattr(g[0], attr)), reverse=descending)


def _to_item(r: SearchResult, alternatives: list[SearchResult]) -> SearchResultItem:
    return SearchResultItem(
        id=_result_id(r),
        title=r.title,
        indexer_id=r.indexer_id,
        indexer=r.indexer,
        size=r.size,
        seeders=r.seeders,
        leechers=r.leechers,
        categories=[
            CategoryRef(id=i, name=n)
            for i, n in zip(r.category_ids, r.category_names, strict=False)
        ],
        publish_date=r.publish_date or None,
        info_hash=r.info_hash,
        protocol=r.protocol,
        alternative_indexers=[
            AlternativeIndexer(
                id=_result_id(a),
                indexer_id=a.indexer_id,
                indexer=a.indexer,
                seeders=a.seeders,
                leechers=a.leechers,
            )
            for a in alternatives
        ],
    )


def _validate(
    query: str,
    limit: int,
    min_seeders: int,
    min_size: int | None,
    max_size: int | None,
) -> None:
    if not query or not query.strip():
        raise ToolError("query must not be empty")
    if not 1 <= limit <= MAX_LIMIT:
        raise ToolError(f"limit must be between 1 and {MAX_LIMIT}")
    if min_seeders < 0:
        raise ToolError("min_seeders must be 0 or more")
    if min_size is not None and min_size < 0:
        raise ToolError("min_size must be 0 or more (bytes)")
    if max_size is not None and max_size < 0:
        raise ToolError("max_size must be 0 or more (bytes)")
    if min_size is not None and max_size is not None and min_size > max_size:
        raise ToolError("min_size must not be larger than max_size")


async def search_torrents(
    client: ProwlarrClient,
    query: str,
    limit: int = 15,
    indexer_ids: list[int] | None = None,
    categories: list[int] | None = None,
    min_seeders: int = 0,
    min_size: int | None = None,
    max_size: int | None = None,
    sort_by: SortField = "seeders",
    descending: bool = True,
    deduplicate: bool = True,
) -> SearchResponse:
    """Search torrent indexers through Prowlarr and return structured results.

    Order of work: Prowlarr search (indexers and categories server-side), then
    local filters (protocol, seeders, size, categories), deduplication, sorting,
    and finally the limit.
    """
    _validate(query, limit, min_seeders, min_size, max_size)
    if sort_by not in ("seeders", "size", "date", "leechers"):
        raise ToolError("sort_by must be one of: seeders, size, date, leechers")
    query = query.strip()
    warnings: list[str] = [
        "Results are what the indexers returned to Prowlarr for this query "
        f"(up to {UPSTREAM_LIMIT} per indexer), not every matching torrent."
    ]

    indexers = await client.list_indexers()
    torrent_indexers = {i.id: i for i in indexers if i.enabled and i.protocol == "torrent"}
    if indexer_ids is not None:
        indexer_ids = sorted(set(indexer_ids))
        if not indexer_ids:
            raise ToolError("indexer_ids must not be an empty list; omit it to search all")
        known = {i.id: i for i in indexers}
        unknown = [i for i in indexer_ids if i not in known]
        if unknown:
            raise ToolError(f"Unknown indexer IDs: {unknown}. Use list_indexers.")
        unusable = [i for i in indexer_ids if i not in torrent_indexers]
        if unusable:
            raise ToolError(
                f"Indexer IDs {unusable} are disabled or not torrent indexers. Use list_indexers."
            )
        selected = [torrent_indexers[i] for i in indexer_ids]
    else:
        selected = list(torrent_indexers.values())

    if not selected:
        warnings.append("Prowlarr has no enabled torrent indexers.")
        return SearchResponse(query=query, returned=0, matched_before_limit=0, warnings=warnings)

    if categories is not None:
        categories = sorted(set(categories))
        if not categories:
            raise ToolError("categories must not be an empty list; omit it to search all")
        valid = await client.category_ids()
        for idx in selected:
            stack = list(idx.categories)
            while stack:
                cat = stack.pop()
                valid.add(cat.id)
                stack.extend(cat.subcategories)
        invalid = [c for c in categories if c not in valid]
        if invalid:
            raise ToolError(
                f"Unknown category IDs: {invalid}. Use list_indexers to see categories."
            )

    unhealthy = [i.name for i in selected if not i.health.healthy]
    if unhealthy:
        warnings.append(
            "These indexers are disabled by Prowlarr after failures and may return "
            f"nothing: {', '.join(sorted(unhealthy))}."
        )

    search = await client.search(
        query, indexer_ids=indexer_ids, categories=categories, limit=UPSTREAM_LIMIT
    )
    if search.malformed:
        warnings.append(f"{search.malformed} results had missing data and were skipped.")

    results = [r for r in search.results if r.protocol == "torrent"]
    if len(results) != len(search.results):
        warnings.append(
            f"{len(search.results) - len(results)} non-BitTorrent results were dropped."
        )

    if categories:
        wanted = set(categories)
        uncategorized = sum(1 for r in results if not r.category_ids)
        results = [r for r in results if not r.category_ids or _matches_categories(r, wanted)]
        if uncategorized:
            warnings.append(
                f"{uncategorized} results have no category and were kept, as Prowlarr does."
            )

    results = [
        r
        for r in results
        if r.seeders >= min_seeders
        and (min_size is None or (r.size > 0 and r.size >= min_size))
        and (max_size is None or (r.size > 0 and r.size <= max_size))
    ]

    groups = _deduplicate(results) if deduplicate else [(r, []) for r in results]
    groups = _sort(groups, sort_by, descending)
    matched = len(groups)
    groups = groups[:limit]

    items: list[SearchResultItem] = []
    for rep, alternatives in groups:
        for r in (rep, *alternatives):
            _cache_set(_result_id(r), r)
        items.append(_to_item(rep, alternatives))

    if not items:
        warnings.append("No results matched the query and filters.")

    return SearchResponse(
        query=query,
        returned=len(items),
        matched_before_limit=matched,
        results=items,
        warnings=warnings,
    )


async def list_indexers(client: ProwlarrClient) -> IndexerListResponse:
    """List configured Prowlarr indexers, their categories, capabilities and health."""
    indexers: list[IndexerInfo] = await client.list_indexers()
    return IndexerListResponse(count=len(indexers), indexers=indexers)
