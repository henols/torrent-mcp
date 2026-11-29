"""Tests for the Prowlarr REST API client."""

from typing import Any

import httpx
import pytest

from tests.conftest import MockTransport
from torrent_mcp.clients.prowlarr import ALL_TORRENT_INDEXERS, ProwlarrClient
from torrent_mcp.exceptions import ProwlarrError

HASH_A = "0123456789abcdef0123456789abcdef01234567"

SAMPLE_SEARCH_RESPONSE: list[dict[str, Any]] = [
    {
        "guid": "https://tracker.example/details/1",
        "title": "Test.Movie.2024.1080p",
        "size": 2147483648,
        "seeders": 50,
        "leechers": 10,
        "downloadUrl": "http://prowlarr:9696/1/download?apikey=SECRET&link=abc",
        "magnetUrl": f"magnet:?xt=urn:btih:{HASH_A}",
        "categories": [{"id": 2000, "name": "Movies", "subCategories": []}],
        "publishDate": "2024-01-01T00:00:00Z",
        "indexer": "1337x",
        "indexerId": 1,
        "protocol": "torrent",
    },
    {
        "guid": "https://other.example/2",
        "title": "Another.Movie.2024",
        "size": 1073741824,
        "seeders": 20,
        "leechers": 5,
        "downloadUrl": "http://prowlarr:9696/2/download?apikey=SECRET&link=def",
        "infoHash": HASH_A.upper(),
        "categories": [{"id": 2040, "name": "Movies/HD", "subCategories": []}],
        "publishDate": "2024-02-01T00:00:00Z",
        "indexer": "YTS",
        "indexerId": 2,
        "protocol": "torrent",
    },
]

SAMPLE_INDEXER_RESPONSE: list[dict[str, Any]] = [
    {
        "id": 1,
        "name": "1337x",
        "enable": True,
        "protocol": "torrent",
        "privacy": "public",
        "description": "Public tracker",
        "supportsSearch": True,
        "fields": [{"name": "apiKey", "value": "INDEXER-SECRET"}],
        "indexerUrls": ["https://1337x.example/"],
        "capabilities": {
            "limitsMax": 100,
            "limitsDefault": 100,
            "supportsRawSearch": True,
            "searchParams": ["q"],
            "tvSearchParams": ["q", "season", "ep"],
            "categories": [
                {
                    "id": 2000,
                    "name": "Movies",
                    "subCategories": [{"id": 2040, "name": "Movies/HD"}],
                }
            ],
        },
    },
    {"id": 2, "name": "YTS", "enable": True, "protocol": "torrent"},
    {"id": 3, "name": "Disabled Indexer", "enable": False, "protocol": "torrent"},
]


@pytest.fixture
def prowlarr_client(mock_transport: MockTransport) -> ProwlarrClient:
    http = httpx.AsyncClient(transport=mock_transport, base_url="http://localhost:9696")
    return ProwlarrClient(http, "test-api-key")


# --- Search ---


async def test_search(mock_transport: MockTransport, prowlarr_client: ProwlarrClient) -> None:
    mock_transport.add_response(httpx.Response(200, json=SAMPLE_SEARCH_RESPONSE))

    search = await prowlarr_client.search("test movie")
    assert len(search.results) == 2
    assert search.malformed == 0

    r = search.results[0]
    assert r.title == "Test.Movie.2024.1080p"
    assert r.seeders == 50
    assert r.leechers == 10
    assert r.size == 2147483648
    assert r.magnet_url == ""
    assert r.download_url == "http://prowlarr:9696/1/download?apikey=SECRET&link=abc"
    assert r.category == "Movies"
    assert r.category_ids == [2000]
    assert r.indexer == "1337x"
    assert r.indexer_id == 1
    assert r.protocol == "torrent"


async def test_search_info_hash_from_magnet_and_field(
    mock_transport: MockTransport, prowlarr_client: ProwlarrClient
) -> None:
    mock_transport.add_response(httpx.Response(200, json=SAMPLE_SEARCH_RESPONSE))

    search = await prowlarr_client.search("movie")
    # From the magnet link, and from the upper-case infoHash field: same hash.
    assert search.results[0].info_hash == HASH_A
    assert search.results[1].info_hash == HASH_A


async def test_search_default_params_all_torrent_indexers(
    mock_transport: MockTransport, prowlarr_client: ProwlarrClient
) -> None:
    mock_transport.add_response(httpx.Response(200, json=[]))

    await prowlarr_client.search("test")
    params = mock_transport.requests[0].url.params
    assert params.get_list("indexerIds") == [str(ALL_TORRENT_INDEXERS)]
    assert params["type"] == "search"
    assert params["query"] == "test"
    assert params["limit"] == "100"
    assert "categories" not in params


async def test_search_selected_indexers_and_categories(
    mock_transport: MockTransport, prowlarr_client: ProwlarrClient
) -> None:
    mock_transport.add_response(httpx.Response(200, json=[]))

    await prowlarr_client.search("test", indexer_ids=[1, 2], categories=[2000, 5000])
    params = mock_transport.requests[0].url.params
    assert params.get_list("indexerIds") == ["1", "2"]
    assert params.get_list("categories") == ["2000", "5000"]


async def test_search_empty(
    mock_transport: MockTransport, prowlarr_client: ProwlarrClient
) -> None:
    mock_transport.add_response(httpx.Response(200, json=[]))

    search = await prowlarr_client.search("nonexistent")
    assert search.results == []


async def test_search_skips_malformed_results(
    mock_transport: MockTransport, prowlarr_client: ProwlarrClient
) -> None:
    bad = [
        {"title": "No download URL", "indexerId": 1},
        {"downloadUrl": "http://x/1", "indexerId": 1},  # no title
        "not an object",
        {"title": "Bad numbers", "downloadUrl": "http://x/2", "seeders": "n/a", "size": None},
    ]
    mock_transport.add_response(httpx.Response(200, json=bad))

    search = await prowlarr_client.search("x")
    assert search.malformed == 3
    assert len(search.results) == 1
    assert search.results[0].seeders == 0
    assert search.results[0].size == 0
    assert search.results[0].info_hash is None


async def test_search_keeps_protocol(
    mock_transport: MockTransport, prowlarr_client: ProwlarrClient
) -> None:
    usenet = {**SAMPLE_SEARCH_RESPONSE[0], "protocol": "usenet", "magnetUrl": None}
    mock_transport.add_response(httpx.Response(200, json=[usenet]))

    search = await prowlarr_client.search("x")
    assert search.results[0].protocol == "usenet"


async def test_search_sends_api_key_header(
    mock_transport: MockTransport, prowlarr_client: ProwlarrClient
) -> None:
    mock_transport.add_response(httpx.Response(200, json=[]))

    await prowlarr_client.search("test")
    request = mock_transport.requests[0]
    assert request.headers["X-Api-Key"] == "test-api-key"
    assert "test-api-key" not in str(request.url)


# --- Error handling ---


def _failing_client(exc: Exception) -> ProwlarrClient:
    class FailTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            raise exc

    http = httpx.AsyncClient(transport=FailTransport(), base_url="http://localhost:9696")
    return ProwlarrClient(http, "secret-key")


async def test_search_connection_error() -> None:
    client = _failing_client(httpx.ConnectError("refused"))
    with pytest.raises(ProwlarrError, match="Cannot connect") as info:
        await client.search("test")
    assert "secret-key" not in info.value.message


async def test_search_timeout() -> None:
    client = _failing_client(httpx.ReadTimeout("slow"))
    with pytest.raises(ProwlarrError, match="timeout") as info:
        await client.search("test")
    assert "secret-key" not in info.value.message


async def test_search_auth_failure(
    mock_transport: MockTransport, prowlarr_client: ProwlarrClient
) -> None:
    mock_transport.add_response(httpx.Response(401))

    with pytest.raises(ProwlarrError, match="invalid API key"):
        await prowlarr_client.search("test")


async def test_search_bad_request_shows_prowlarr_message(
    mock_transport: MockTransport, prowlarr_client: ProwlarrClient
) -> None:
    body = {"message": "Search failed due to all selected indexers being unavailable"}
    mock_transport.add_response(httpx.Response(400, json=body))

    with pytest.raises(ProwlarrError, match="all selected indexers being unavailable"):
        await prowlarr_client.search("test", indexer_ids=[9])


async def test_search_http_error(
    mock_transport: MockTransport, prowlarr_client: ProwlarrClient
) -> None:
    mock_transport.add_response(httpx.Response(500))

    with pytest.raises(ProwlarrError, match="HTTP 500"):
        await prowlarr_client.search("test")


async def test_search_not_json(
    mock_transport: MockTransport, prowlarr_client: ProwlarrClient
) -> None:
    mock_transport.add_response(httpx.Response(200, text="<html>"))

    with pytest.raises(ProwlarrError, match="not JSON"):
        await prowlarr_client.search("test")


# --- list_indexers ---


async def test_list_indexers(
    mock_transport: MockTransport, prowlarr_client: ProwlarrClient
) -> None:
    mock_transport.add_response(httpx.Response(200, json=SAMPLE_INDEXER_RESPONSE))
    mock_transport.add_response(httpx.Response(200, json=[]))

    indexers = await prowlarr_client.list_indexers()
    assert len(indexers) == 3
    first = indexers[0]
    assert first.name == "1337x"
    assert first.id == 1
    assert first.enabled is True
    assert first.protocol == "torrent"
    assert first.privacy == "public"
    assert first.description == "Public tracker"
    assert first.supports_search is True
    assert [c.id for c in first.categories] == [2000]
    assert first.categories[0].subcategories[0].id == 2040
    assert first.capabilities is not None
    assert first.capabilities.tv_search_params == ["q", "season", "ep"]
    assert first.capabilities.limits_max == 100
    assert first.health.healthy is True
    assert indexers[2].name == "Disabled Indexer"
    assert indexers[2].enabled is False
    assert indexers[1].capabilities is None


async def test_list_indexers_never_exposes_config(
    mock_transport: MockTransport, prowlarr_client: ProwlarrClient
) -> None:
    mock_transport.add_response(httpx.Response(200, json=SAMPLE_INDEXER_RESPONSE))
    mock_transport.add_response(httpx.Response(200, json=[]))

    indexers = await prowlarr_client.list_indexers()
    dumped = str([i.model_dump() for i in indexers])
    assert "INDEXER-SECRET" not in dumped
    assert "fields" not in dumped
    assert "1337x.example" not in dumped


async def test_list_indexers_health(
    mock_transport: MockTransport, prowlarr_client: ProwlarrClient
) -> None:
    status = [
        {
            "indexerId": 1,
            "disabledTill": "2999-01-01T00:00:00Z",
            "mostRecentFailure": "2026-01-01T00:00:00Z",
        },
        {"indexerId": 2, "disabledTill": "2000-01-01T00:00:00Z"},
    ]
    mock_transport.add_response(httpx.Response(200, json=SAMPLE_INDEXER_RESPONSE))
    mock_transport.add_response(httpx.Response(200, json=status))

    indexers = await prowlarr_client.list_indexers()
    assert indexers[0].health.healthy is False
    assert indexers[0].health.most_recent_failure == "2026-01-01T00:00:00Z"
    assert indexers[1].health.healthy is True  # disabled period is over
    assert indexers[2].health.healthy is True


async def test_list_indexers_status_failure_is_not_fatal(
    mock_transport: MockTransport, prowlarr_client: ProwlarrClient
) -> None:
    mock_transport.add_response(httpx.Response(200, json=SAMPLE_INDEXER_RESPONSE))
    mock_transport.add_response(httpx.Response(500))

    indexers = await prowlarr_client.list_indexers()
    assert len(indexers) == 3


async def test_list_indexers_empty(
    mock_transport: MockTransport, prowlarr_client: ProwlarrClient
) -> None:
    mock_transport.add_response(httpx.Response(200, json=[]))
    mock_transport.add_response(httpx.Response(200, json=[]))

    indexers = await prowlarr_client.list_indexers()
    assert indexers == []


async def test_list_indexers_sends_api_key(
    mock_transport: MockTransport, prowlarr_client: ProwlarrClient
) -> None:
    mock_transport.add_response(httpx.Response(200, json=[]))
    mock_transport.add_response(httpx.Response(200, json=[]))

    await prowlarr_client.list_indexers()
    request = mock_transport.requests[0]
    assert request.headers["X-Api-Key"] == "test-api-key"


async def test_category_ids(
    mock_transport: MockTransport, prowlarr_client: ProwlarrClient
) -> None:
    cats = [
        {"id": 2000, "name": "Movies", "subCategories": [{"id": 2040, "name": "Movies/HD"}]},
        {"id": 5000, "name": "TV", "subCategories": []},
    ]
    mock_transport.add_response(httpx.Response(200, json=cats))

    assert await prowlarr_client.category_ids() == {2000, 2040, 5000}
