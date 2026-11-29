"""Prowlarr REST API v1 client."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
import structlog

from torrent_mcp.exceptions import ProwlarrError
from torrent_mcp.infohash import info_hash_from_magnet, normalize_info_hash
from torrent_mcp.models.search import (
    IndexerCapabilities,
    IndexerCategoryInfo,
    IndexerHealth,
    IndexerInfo,
    SearchResult,
)

log = structlog.get_logger()

# Newznab/Torznab standard category IDs
CATEGORY_MAP: dict[str, int] = {
    "movies": 2000,
    "music": 3000,
    "tv": 5000,
    "books": 7000,
    "other": 8000,
}

# Prowlarr's special indexerIds value: all enabled torrent indexers
# (Prowlarr ReleaseSearchService.Dispatch: -1 = all usenet, -2 = all torrent).
ALL_TORRENT_INDEXERS = -2

# Prowlarr passes `limit` to every indexer, and each indexer caps it at its own
# maximum. The total is therefore up to limit x indexers. 100 is the common
# Torznab default maximum.
UPSTREAM_LIMIT = 100


@dataclass
class ProwlarrSearch:
    """Parsed search response."""

    results: list[SearchResult]
    malformed: int = 0


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _str_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(v) for v in value]


def _parse_categories(value: Any) -> list[IndexerCategoryInfo]:
    if not isinstance(value, list):
        return []
    cats: list[IndexerCategoryInfo] = []
    for item in value:
        if isinstance(item, dict) and isinstance(item.get("id"), int):
            cats.append(
                IndexerCategoryInfo(
                    id=item["id"],
                    name=str(item.get("name") or ""),
                    subcategories=_parse_categories(item.get("subCategories")),
                )
            )
    return cats


def _category_ids(cats: list[IndexerCategoryInfo]) -> set[int]:
    ids: set[int] = set()
    for c in cats:
        ids.add(c.id)
        ids |= _category_ids(c.subcategories)
    return ids


def _parse_release(item: Any) -> SearchResult | None:
    """Parse one ReleaseResource. Returns None if it is unusable."""
    if not isinstance(item, dict):
        return None
    title = item.get("title")
    download_url = item.get("downloadUrl") or item.get("magnetUrl")
    if not title or not download_url:
        return None

    cat_ids: list[int] = []
    cat_names: list[str] = []
    categories = item.get("categories")
    if isinstance(categories, list):
        for cat in categories:
            if isinstance(cat, dict) and isinstance(cat.get("id"), int):
                cat_ids.append(cat["id"])
                cat_names.append(str(cat.get("name") or ""))

    magnet = item.get("magnetUrl")
    info_hash = normalize_info_hash(item.get("infoHash")) or info_hash_from_magnet(
        magnet if isinstance(magnet, str) else None
    )
    indexer_id = item.get("indexerId")

    return SearchResult(
        title=str(title),
        size=max(_as_int(item.get("size")), 0),
        seeders=max(_as_int(item.get("seeders")), 0),
        leechers=max(_as_int(item.get("leechers")), 0),
        download_url=str(download_url),
        category=cat_names[0] if cat_names else "",
        publish_date=str(item.get("publishDate") or ""),
        indexer=str(item.get("indexer") or ""),
        guid=str(item.get("guid") or ""),
        indexer_id=indexer_id if isinstance(indexer_id, int) else None,
        protocol=str(item.get("protocol") or "unknown").lower(),
        info_hash=info_hash,
        category_ids=cat_ids,
        category_names=cat_names,
    )


def _health(status: dict[str, Any] | None) -> IndexerHealth:
    if not status:
        return IndexerHealth()
    disabled_till = status.get("disabledTill")
    healthy = True
    if isinstance(disabled_till, str) and disabled_till:
        try:
            till = datetime.fromisoformat(disabled_till.replace("Z", "+00:00"))
            if till.tzinfo is None:
                till = till.replace(tzinfo=UTC)
            healthy = till <= datetime.now(UTC)
        except ValueError:
            healthy = False
    failure = status.get("mostRecentFailure")
    return IndexerHealth(
        healthy=healthy,
        disabled_till=disabled_till if isinstance(disabled_till, str) else None,
        most_recent_failure=failure if isinstance(failure, str) else None,
    )


class ProwlarrClient:
    """Async client for Prowlarr's REST API v1."""

    def __init__(self, http_client: httpx.AsyncClient, api_key: str) -> None:
        self._client = http_client
        self._api_key = api_key

    def _headers(self) -> dict[str, str]:
        return {"X-Api-Key": self._api_key}

    async def _get(self, path: str, params: Any = None) -> Any:
        """GET a Prowlarr endpoint and return the parsed JSON.

        Error messages never contain the API key or request URL parameters.
        """
        try:
            response = await self._client.get(path, params=params, headers=self._headers())
        except httpx.ConnectError as exc:
            raise ProwlarrError(f"Cannot connect to Prowlarr at {self._client.base_url}") from exc
        except httpx.TimeoutException as exc:
            raise ProwlarrError("Prowlarr did not answer in time (timeout)") from exc
        except httpx.HTTPError as exc:
            raise ProwlarrError(f"Prowlarr request failed: {type(exc).__name__}") from exc

        if response.status_code == 401:
            raise ProwlarrError("Prowlarr authentication failed: invalid API key")
        if response.status_code == 400:
            message = ""
            try:
                body = response.json()
                if isinstance(body, dict):
                    message = str(body.get("message") or "")[:200]
            except ValueError:
                pass
            raise ProwlarrError(f"Prowlarr rejected the request: {message or 'HTTP 400'}")
        if response.status_code != 200:
            raise ProwlarrError(f"Prowlarr returned HTTP {response.status_code}")

        try:
            return response.json()
        except ValueError as exc:
            raise ProwlarrError("Prowlarr returned a response that is not JSON") from exc

    async def search(
        self,
        query: str,
        indexer_ids: list[int] | None = None,
        categories: list[int] | None = None,
        limit: int = UPSTREAM_LIMIT,
    ) -> ProwlarrSearch:
        """Search Prowlarr. Returns every parsed release, unsorted and unfiltered.

        Without indexer_ids, searches all enabled torrent indexers. `limit` is
        sent to Prowlarr, which applies it per indexer.
        """
        params: dict[str, Any] = {
            "query": query,
            "type": "search",
            "limit": limit,
            "indexerIds": indexer_ids or [ALL_TORRENT_INDEXERS],
        }
        if categories:
            params["categories"] = categories

        raw = await self._get("/api/v1/search", params=params)
        if not isinstance(raw, list):
            raise ProwlarrError("Prowlarr returned an unexpected search response")
        log.debug("prowlarr search results", result_count=len(raw))

        results: list[SearchResult] = []
        malformed = 0
        for item in raw:
            parsed = _parse_release(item)
            if parsed is None:
                malformed += 1
            else:
                results.append(parsed)
        return ProwlarrSearch(results=results, malformed=malformed)

    async def list_indexers(self) -> list[IndexerInfo]:
        """List all configured indexers with allow-listed fields and health."""
        raw = await self._get("/api/v1/indexer")
        if not isinstance(raw, list):
            raise ProwlarrError("Prowlarr returned an unexpected indexer response")
        log.debug("prowlarr indexers", count=len(raw))

        statuses: dict[int, dict[str, Any]] = {}
        try:
            for s in await self._get("/api/v1/indexerstatus") or []:
                if isinstance(s, dict) and isinstance(s.get("indexerId"), int):
                    statuses[s["indexerId"]] = s
        except ProwlarrError as exc:
            log.warning("prowlarr indexer status unavailable", error=exc.message)

        indexers: list[IndexerInfo] = []
        for idx in raw:
            if not isinstance(idx, dict):
                continue
            idx_id = _as_int(idx.get("id"))
            caps = idx.get("capabilities")
            capabilities: IndexerCapabilities | None = None
            categories: list[IndexerCategoryInfo] = []
            if isinstance(caps, dict):
                categories = _parse_categories(caps.get("categories"))
                raw_search = caps.get("supportsRawSearch")
                limits_default = caps.get("limitsDefault")
                limits_max = caps.get("limitsMax")
                capabilities = IndexerCapabilities(
                    search_params=_str_list(caps.get("searchParams")),
                    tv_search_params=_str_list(caps.get("tvSearchParams")),
                    movie_search_params=_str_list(caps.get("movieSearchParams")),
                    music_search_params=_str_list(caps.get("musicSearchParams")),
                    book_search_params=_str_list(caps.get("bookSearchParams")),
                    supports_raw_search=raw_search if isinstance(raw_search, bool) else None,
                    limits_default=limits_default if isinstance(limits_default, int) else None,
                    limits_max=limits_max if isinstance(limits_max, int) else None,
                )
            description = idx.get("description")
            protocol = idx.get("protocol")
            privacy = idx.get("privacy")
            supports_search = idx.get("supportsSearch")
            indexers.append(
                IndexerInfo(
                    name=str(idx.get("name") or "Unknown"),
                    id=idx_id,
                    enabled=bool(idx.get("enable", False)),
                    description=description if isinstance(description, str) else None,
                    protocol=str(protocol).lower() if protocol else None,
                    privacy=str(privacy) if privacy else None,
                    supports_search=supports_search if isinstance(supports_search, bool) else None,
                    categories=categories,
                    capabilities=capabilities,
                    health=_health(statuses.get(idx_id)),
                )
            )
        return indexers

    async def category_ids(self) -> set[int]:
        """Return all standard Newznab category IDs known to Prowlarr."""
        raw = await self._get("/api/v1/indexer/categories")
        return _category_ids(_parse_categories(raw))
