"""Tests for the search tools: filters, sorting, dedup, cache and structured output."""

import base64
import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
import structlog
from fastmcp import Client
from fastmcp.exceptions import ToolError

from torrent_mcp.clients.prowlarr import ALL_TORRENT_INDEXERS, ProwlarrClient, ProwlarrSearch
from torrent_mcp.exceptions import ProwlarrError
from torrent_mcp.models.search import (
    IndexerCategoryInfo,
    IndexerHealth,
    IndexerInfo,
    SearchResponse,
    SearchResult,
)
from torrent_mcp.tools import search as search_mod
from torrent_mcp.tools.search import (
    _cache_get,
    _cache_lookup,
    _cache_set,
    _hash_id,
    _result_cache_raw,
    _result_id,
    list_indexers,
    search_torrents,
)

HASH_A = "0123456789abcdef0123456789abcdef01234567"
HASH_B = "fedcba9876543210fedcba9876543210fedcba98"
GB = 1024**3

INDEXERS = [
    IndexerInfo(
        id=1,
        name="1337x",
        enabled=True,
        protocol="torrent",
        categories=[IndexerCategoryInfo(id=100001, name="Custom")],
    ),
    IndexerInfo(id=2, name="YTS", enabled=True, protocol="torrent"),
    IndexerInfo(id=3, name="Off", enabled=False, protocol="torrent"),
    IndexerInfo(id=4, name="NZB", enabled=True, protocol="usenet"),
]


def result(
    title: str,
    *,
    indexer_id: int = 1,
    seeders: int = 10,
    leechers: int = 1,
    size: int = GB,
    info_hash: str | None = None,
    protocol: str = "torrent",
    date: str = "2024-01-01T00:00:00Z",
    cats: list[int] | None = None,
) -> SearchResult:
    return SearchResult(
        title=title,
        indexer_id=indexer_id,
        indexer={1: "1337x", 2: "YTS", 4: "NZB"}.get(indexer_id, "X"),
        seeders=seeders,
        leechers=leechers,
        size=size,
        info_hash=info_hash,
        protocol=protocol,
        publish_date=date,
        guid=f"guid-{indexer_id}-{title}",
        download_url=f"http://prowlarr:9696/{indexer_id}/download?apikey=SECRET&link={title}",
        category_ids=cats if cats is not None else [2000],
        category_names=["Movies"] * len(cats if cats is not None else [2000]),
    )


def make_client(
    results: list[SearchResult], malformed: int = 0, indexers: list[IndexerInfo] | None = None
) -> AsyncMock:
    client = AsyncMock()
    client.list_indexers.return_value = indexers if indexers is not None else INDEXERS
    client.category_ids.return_value = {2000, 2040, 5000, 5040}
    client.search.return_value = ProwlarrSearch(results=results, malformed=malformed)
    return client


@pytest.fixture(autouse=True)
def clear_cache() -> None:
    _result_cache_raw.clear()
    search_mod._expired_ids.clear()


# --- Defaults ---


async def test_default_search_sorted_by_seeders_and_limited_to_15() -> None:
    results = [result(f"R{i:02d}", seeders=i) for i in range(30)]
    client = make_client(results)

    resp = await search_torrents(client, "movie")
    assert resp.returned == 15
    assert resp.matched_before_limit == 30
    assert [r.seeders for r in resp.results] == list(range(29, 14, -1))
    assert resp.query == "movie"
    assert resp.warnings  # always states the upstream-limit caveat


async def test_search_all_indexers_by_default() -> None:
    client = make_client([])
    await search_torrents(client, "movie")
    _, kwargs = client.search.call_args
    assert kwargs["indexer_ids"] is None  # client sends ALL_TORRENT_INDEXERS
    assert ALL_TORRENT_INDEXERS == -2


async def test_search_selected_indexers() -> None:
    client = make_client([])
    await search_torrents(client, "movie", indexer_ids=[2, 1, 2])
    _, kwargs = client.search.call_args
    assert kwargs["indexer_ids"] == [1, 2]


async def test_invalid_indexer_ids() -> None:
    client = make_client([])
    with pytest.raises(ToolError, match="Unknown indexer IDs: \\[99\\]"):
        await search_torrents(client, "movie", indexer_ids=[99])
    with pytest.raises(ToolError, match="disabled or not torrent"):
        await search_torrents(client, "movie", indexer_ids=[3])
    with pytest.raises(ToolError, match="disabled or not torrent"):
        await search_torrents(client, "movie", indexer_ids=[4])
    with pytest.raises(ToolError, match="empty"):
        await search_torrents(client, "movie", indexer_ids=[])
    client.search.assert_not_called()


async def test_no_enabled_torrent_indexers() -> None:
    client = make_client([], indexers=[INDEXERS[3]])
    resp = await search_torrents(client, "movie")
    assert resp.returned == 0
    assert any("no enabled torrent indexers" in w for w in resp.warnings)
    client.search.assert_not_called()


async def test_unhealthy_indexer_warning() -> None:
    sick = INDEXERS[1].model_copy(update={"health": IndexerHealth(healthy=False)})
    client = make_client([], indexers=[INDEXERS[0], sick])
    resp = await search_torrents(client, "movie")
    assert any("YTS" in w for w in resp.warnings)


# --- Categories ---


async def test_category_filter_sent_and_applied() -> None:
    results = [
        result("Movie", cats=[2040]),
        result("Show", cats=[5040]),
        result("Uncategorized", cats=[]),
    ]
    client = make_client(results)

    resp = await search_torrents(client, "x", categories=[2000])
    _, kwargs = client.search.call_args
    assert kwargs["categories"] == [2000]
    titles = {r.title for r in resp.results}
    assert titles == {"Movie", "Uncategorized"}  # 2040 is a subcategory of 2000
    assert any("no category" in w for w in resp.warnings)


async def test_indexer_custom_category_is_valid() -> None:
    client = make_client([result("A", cats=[100001])])
    resp = await search_torrents(client, "x", categories=[100001])
    assert resp.returned == 1


async def test_invalid_category_ids() -> None:
    client = make_client([])
    with pytest.raises(ToolError, match="Unknown category IDs: \\[1234\\]"):
        await search_torrents(client, "x", categories=[1234])
    with pytest.raises(ToolError, match="empty"):
        await search_torrents(client, "x", categories=[])


# --- Seeders, size, protocol ---


async def test_min_seeders() -> None:
    client = make_client([result("A", seeders=5), result("B", seeders=50)])
    resp = await search_torrents(client, "x", min_seeders=10)
    assert [r.title for r in resp.results] == ["B"]


async def test_size_filters() -> None:
    client = make_client(
        [
            result("Small", size=GB // 2),
            result("Mid", size=2 * GB),
            result("Big", size=10 * GB),
            result("Unknown", size=0),
        ]
    )
    resp = await search_torrents(client, "x", min_size=GB, max_size=5 * GB)
    assert [r.title for r in resp.results] == ["Mid"]

    resp = await search_torrents(client, "x", min_size=GB)
    assert {r.title for r in resp.results} == {"Mid", "Big"}


async def test_mixed_torrent_and_usenet() -> None:
    client = make_client([result("T"), result("U", indexer_id=4, protocol="usenet")])
    resp = await search_torrents(client, "x")
    assert [r.title for r in resp.results] == ["T"]
    assert all(r.protocol == "torrent" for r in resp.results)
    assert any("non-BitTorrent" in w for w in resp.warnings)


async def test_malformed_results_warning() -> None:
    client = make_client([result("A")], malformed=2)
    resp = await search_torrents(client, "x")
    assert any("2 results had missing data" in w for w in resp.warnings)


async def test_filtering_happens_before_limit() -> None:
    # 20 results below the seeder threshold have the most seeders overall, but
    # must not take slots from the 3 results that pass the size filter.
    results = [result(f"Big{i}", seeders=100 + i, size=50 * GB) for i in range(20)]
    results += [result(f"Ok{i}", seeders=i, size=GB) for i in range(3)]
    client = make_client(results)

    resp = await search_torrents(client, "x", max_size=2 * GB, limit=3)
    assert [r.title for r in resp.results] == ["Ok2", "Ok1", "Ok0"]
    assert resp.matched_before_limit == 3


# --- Sorting ---


async def test_sort_ascending_and_descending() -> None:
    client = make_client(
        [result("A", size=3 * GB), result("B", size=1 * GB), result("C", size=2 * GB)]
    )
    resp = await search_torrents(client, "x", sort_by="size", descending=False)
    assert [r.title for r in resp.results] == ["B", "C", "A"]
    resp = await search_torrents(client, "x", sort_by="size")
    assert [r.title for r in resp.results] == ["A", "C", "B"]


async def test_sort_by_leechers() -> None:
    client = make_client([result("A", leechers=1), result("B", leechers=9)])
    resp = await search_torrents(client, "x", sort_by="leechers")
    assert [r.title for r in resp.results] == ["B", "A"]


async def test_sort_by_date_missing_dates_last() -> None:
    client = make_client(
        [
            result("Old", date="2020-01-01T00:00:00Z"),
            result("NoDate", date=""),
            result("New", date="2025-06-01T12:00:00+00:00"),
        ]
    )
    resp = await search_torrents(client, "x", sort_by="date")
    assert [r.title for r in resp.results] == ["New", "Old", "NoDate"]
    resp = await search_torrents(client, "x", sort_by="date", descending=False)
    assert [r.title for r in resp.results] == ["Old", "New", "NoDate"]


async def test_sort_ties_are_deterministic() -> None:
    a, b = result("Same", indexer_id=2), result("Same", indexer_id=1)
    first = await search_torrents(make_client([a, b]), "x")
    second = await search_torrents(make_client([b, a]), "x")
    assert [r.id for r in first.results] == [r.id for r in second.results]


# --- Duplicate detection ---


async def test_dedup_by_info_hash_keeps_alternatives() -> None:
    client = make_client(
        [
            result("Movie.1080p", indexer_id=2, seeders=40, info_hash=HASH_A),
            result("Movie 1080p", indexer_id=1, seeders=90, info_hash=HASH_A),
            result("Other", indexer_id=1, seeders=5, info_hash=HASH_B),
        ]
    )
    resp = await search_torrents(client, "x")
    assert resp.returned == 2
    rep = resp.results[0]
    assert rep.indexer_id == 1  # most seeders wins
    assert rep.info_hash == HASH_A
    assert [a.indexer_id for a in rep.alternative_indexers] == [2]
    assert rep.alternative_indexers[0].seeders == 40


async def test_dedup_representative_tie_break_on_indexer_id() -> None:
    client = make_client(
        [
            result("A", indexer_id=2, seeders=10, info_hash=HASH_A),
            result("A", indexer_id=1, seeders=10, info_hash=HASH_A),
        ]
    )
    resp = await search_torrents(client, "x")
    assert resp.results[0].indexer_id == 1


async def test_missing_hash_never_merged() -> None:
    # Same title and size, but no info hash: identity is unknown, keep both.
    client = make_client(
        [result("Same", indexer_id=1, size=GB), result("Same", indexer_id=2, size=GB)]
    )
    resp = await search_torrents(client, "x")
    assert resp.returned == 2
    assert all(not r.alternative_indexers for r in resp.results)


async def test_dedup_can_be_disabled() -> None:
    client = make_client(
        [
            result("A", indexer_id=1, info_hash=HASH_A),
            result("A", indexer_id=2, info_hash=HASH_A),
        ]
    )
    resp = await search_torrents(client, "x", deduplicate=False)
    assert resp.returned == 2


def test_base32_hash_normalization() -> None:
    from torrent_mcp.infohash import info_hash_from_magnet, normalize_info_hash

    b32 = base64.b32encode(bytes.fromhex(HASH_A)).decode()
    assert normalize_info_hash(b32) == HASH_A
    assert normalize_info_hash(b32.lower()) == HASH_A
    assert info_hash_from_magnet(f"magnet:?xt=urn:btih:{b32}&dn=x") == HASH_A
    assert info_hash_from_magnet(f"magnet:?dn=x&xt=urn:btih:{HASH_A.upper()}") == HASH_A
    assert normalize_info_hash("abc123") is None
    assert normalize_info_hash("") is None
    assert info_hash_from_magnet("http://example/file.torrent") is None


# --- Validation ---


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"query": "  "}, "query"),
        ({"limit": 0}, "limit"),
        ({"limit": 101}, "limit"),
        ({"min_seeders": -1}, "min_seeders"),
        ({"min_size": -1}, "min_size"),
        ({"max_size": -5}, "max_size"),
        ({"min_size": 10, "max_size": 5}, "larger than max_size"),
        ({"sort_by": "title"}, "sort_by"),
    ],
)
async def test_parameter_validation(kwargs: dict[str, Any], message: str) -> None:
    client = make_client([])
    args: dict[str, Any] = {"query": "movie", **kwargs}
    with pytest.raises(ToolError, match=message):
        await search_torrents(client, **args)
    client.search.assert_not_called()


async def test_prowlarr_error_propagates() -> None:
    client = make_client([])
    client.search.side_effect = ProwlarrError("Prowlarr did not answer in time (timeout)")
    with pytest.raises(ProwlarrError, match="timeout"):
        await search_torrents(client, "x")


async def test_empty_results() -> None:
    resp = await search_torrents(make_client([]), "nothing")
    assert resp.returned == 0
    assert resp.matched_before_limit == 0
    assert any("No results" in w for w in resp.warnings)


# --- Cache ---


async def test_search_populates_cache_including_alternatives() -> None:
    a = result("A", indexer_id=1, seeders=9, info_hash=HASH_A)
    b = result("A", indexer_id=2, seeders=1, info_hash=HASH_A)
    resp = await search_torrents(make_client([a, b]), "x")
    rep = resp.results[0]
    assert _cache_get(rep.id) == a
    assert _cache_get(rep.alternative_indexers[0].id) == b


def test_result_ids_are_12_hex_and_deterministic() -> None:
    r = result("A")
    assert _result_id(r) == _result_id(r.model_copy())
    assert len(_result_id(r)) == 12
    int(_result_id(r), 16)
    assert len(_hash_id("x")) == 12


def test_result_id_uniqueness() -> None:
    ids = {_result_id(result(f"T{i}", indexer_id=i % 7)) for i in range(5000)}
    assert len(ids) == 5000


def test_cache_expiration(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 1_000_000.0
    monkeypatch.setattr(search_mod.time, "time", lambda: now)
    _cache_set("aaaaaaaaaaaa", result("A"))
    assert _cache_lookup("aaaaaaaaaaaa")[1] == "ok"

    now += search_mod._CACHE_TTL + 1
    assert _cache_lookup("aaaaaaaaaaaa") == (None, "expired")
    assert "aaaaaaaaaaaa" not in _result_cache_raw
    assert _cache_lookup("bbbbbbbbbbbb") == (None, "missing")


def test_expired_entries_are_purged_on_write(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 1_000_000.0
    monkeypatch.setattr(search_mod.time, "time", lambda: now)
    for i in range(10):
        _cache_set(f"old{i:09d}", result(f"Old{i}"))
    now += search_mod._CACHE_TTL + 1
    _cache_set("new000000000", result("New"))
    assert list(_result_cache_raw) == ["new000000000"]


def test_cache_capacity(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(search_mod, "_CACHE_MAX_ENTRIES", 5)
    for i in range(8):
        _cache_set(f"{i:012d}", result(f"T{i}"))
    assert len(_result_cache_raw) == 5
    assert _cache_get(f"{0:012d}") is None  # oldest evicted
    assert _cache_get(f"{7:012d}") is not None


# --- Credential leakage ---


async def test_no_secrets_in_response_or_logs() -> None:
    magnet_with_passkey = result("A", info_hash=HASH_A)
    magnet_with_passkey.magnet_url = "magnet:?xt=urn:btih:x&tr=https://t.example/PASSKEY/announce"
    client = make_client([magnet_with_passkey, result("B")])

    with structlog.testing.capture_logs() as logs:
        resp = await search_torrents(client, "x")
    dumped = resp.model_dump_json()
    for secret in ("SECRET", "apikey", "PASSKEY", "download", "guid-", "magnet:"):
        assert secret not in dumped
        assert secret not in json.dumps(logs, default=str)


# --- list_indexers ---


async def test_list_indexers_structured() -> None:
    client = AsyncMock()
    client.list_indexers.return_value = INDEXERS[:2]
    resp = await list_indexers(client)
    assert resp.count == 2
    assert resp.indexers[0].name == "1337x"
    assert resp.indexers[0].categories[0].id == 100001


async def test_list_indexers_empty() -> None:
    client = AsyncMock()
    client.list_indexers.return_value = []
    resp = await list_indexers(client)
    assert resp.count == 0
    assert resp.indexers == []


# --- Structured MCP output (end to end through FastMCP) ---


async def test_structured_output_through_mcp(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PROWLARR_API_KEY", "SECRET")
    monkeypatch.setattr(ProwlarrClient, "list_indexers", AsyncMock(return_value=INDEXERS))
    monkeypatch.setattr(
        ProwlarrClient,
        "search",
        AsyncMock(return_value=ProwlarrSearch(results=[result("A", info_hash=HASH_A)])),
    )
    from torrent_mcp.server import mcp

    async with Client(mcp) as c:
        tools = {t.name: t for t in await c.list_tools()}
        assert len(tools) == 9
        schema = tools["search_torrents"].outputSchema
        assert schema is not None
        assert "results" in schema["properties"]
        assert tools["list_indexers"].outputSchema is not None

        res = await c.call_tool("search_torrents", {"query": "movie", "min_seeders": 1})
        assert res.structured_content is not None
        parsed = SearchResponse.model_validate(res.structured_content)
        assert parsed.results[0].info_hash == HASH_A
        # Older clients get the same data as JSON text.
        text = res.content[0].text  # type: ignore[union-attr]
        assert json.loads(text)["results"][0]["id"] == parsed.results[0].id
        assert "SECRET" not in text

        bad = await c.call_tool(
            "search_torrents", {"query": "x", "limit": 0}, raise_on_error=False
        )
        assert bad.is_error
