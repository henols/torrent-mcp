"""Tests for manage tool formatting."""

from unittest.mock import AsyncMock

import pytest

from torrent_mcp.models.search import SearchResult
from torrent_mcp.models.torrent import (
    CumulativeStats,
    FileInfo,
    SessionStats,
    TorrentDetail,
    TorrentInfo,
    TrackerInfo,
)
from torrent_mcp.tools.manage import (
    _format_eta,
    _format_size,
    _format_speed,
    add_torrent,
    get_session_stats,
    get_torrent,
    list_torrents,
    remove_torrent,
    start_torrent,
    stop_torrent,
)

# --- Formatting helpers ---


def test_format_size() -> None:
    assert _format_size(0) == "Unknown"
    assert _format_size(500) == "500.0 B"
    assert _format_size(1024) == "1.0 KB"
    assert _format_size(1048576) == "1.0 MB"
    assert _format_size(1073741824) == "1.0 GB"


def test_format_speed() -> None:
    assert _format_speed(0) == "0 B/s"
    assert _format_speed(1024) == "1.0 KB/s"
    assert _format_speed(1048576) == "1.0 MB/s"


def test_format_eta() -> None:
    assert _format_eta(-1) == "Unknown"
    assert _format_eta(0) == "Done"
    assert _format_eta(30) == "30s"
    assert _format_eta(90) == "1m 30s"
    assert _format_eta(3661) == "1h 1m"


# --- list_torrents ---


async def test_list_torrents_formats() -> None:
    client = AsyncMock()
    client.list_torrents.return_value = [
        TorrentInfo(
            name="Test.Torrent",
            hash_string="abc123def456abc123def456abc123def456abcd",
            status="downloading",
            percent_done=0.75,
            rate_download=1048576,
            rate_upload=524288,
            total_size=1073741824,
            eta=3600,
            upload_ratio=1.5,
        ),
    ]

    result = await list_torrents(client)
    assert "Test.Torrent" in result
    assert "75.0%" in result
    assert "1.0 MB/s" in result
    assert "ETA: 1h 0m" in result
    assert "abc123def456" in result


async def test_list_torrents_empty() -> None:
    client = AsyncMock()
    client.list_torrents.return_value = []

    result = await list_torrents(client)
    assert "No torrents found" in result


async def test_list_torrents_with_error() -> None:
    client = AsyncMock()
    client.list_torrents.return_value = [
        TorrentInfo(
            name="Bad.Torrent",
            hash_string="abc123",
            status="stopped",
            percent_done=0.0,
            rate_download=0,
            rate_upload=0,
            total_size=100,
            eta=-1,
            upload_ratio=0.0,
            error=3,
            error_string="Tracker error",
        ),
    ]

    result = await list_torrents(client)
    assert "Tracker error" in result


# --- get_torrent ---


async def test_get_torrent_formats() -> None:
    client = AsyncMock()
    client.get_torrent.return_value = TorrentDetail(
        name="Detailed.Torrent",
        hash_string="fullhash123",
        status="seeding",
        percent_done=1.0,
        rate_download=0,
        rate_upload=524288,
        total_size=1073741824,
        eta=0,
        upload_ratio=2.5,
        download_dir="/downloads",
        peers_connected=5,
        files=[FileInfo(name="file.mkv", length=1073741824, bytes_completed=1073741824)],
        trackers=[TrackerInfo(announce="http://tracker.example.com", sitename="example")],
        magnet_link="magnet:?xt=urn:btih:fullhash123",
    )

    result = await get_torrent(client, "fullhash123")
    assert "Detailed.Torrent" in result
    assert "seeding" in result
    assert "100.0%" in result
    assert "file.mkv" in result
    assert "example" in result
    assert "magnet:" in result


async def test_get_torrent_not_found() -> None:
    client = AsyncMock()
    client.get_torrent.return_value = None

    result = await get_torrent(client, "missing")
    assert "not found" in result


# --- add_torrent ---


async def test_add_torrent_new() -> None:
    client = AsyncMock()
    client.add_torrent.return_value = TorrentInfo(
        name="New.Torrent",
        hash_string="newhash",
        status="download queue",
        percent_done=0.0,
        rate_download=0,
        rate_upload=0,
        total_size=0,
        eta=-1,
        upload_ratio=0.0,
    )

    result = await add_torrent(client, "magnet:?xt=urn:btih:newhash")
    assert "Torrent added" in result
    assert "New.Torrent" in result


async def test_add_torrent_duplicate() -> None:
    client = AsyncMock()
    client.add_torrent.return_value = TorrentInfo(
        name="[duplicate] Existing.Torrent",
        hash_string="existhash",
        status="downloading",
        percent_done=0.5,
        rate_download=0,
        rate_upload=0,
        total_size=0,
        eta=-1,
        upload_ratio=0.0,
    )

    result = await add_torrent(client, "magnet:?xt=urn:btih:existhash")
    assert "already exists" in result


async def test_add_torrent_magnet_passthrough() -> None:
    """Magnet links should be passed directly without downloading."""
    client = AsyncMock()
    client.add_torrent.return_value = TorrentInfo(
        name="Magnet.Torrent",
        hash_string="magnethash",
        status="download queue",
        percent_done=0.0,
        rate_download=0,
        rate_upload=0,
        total_size=0,
        eta=-1,
        upload_ratio=0.0,
    )

    http_client = AsyncMock()
    result = await add_torrent(
        client, "magnet:?xt=urn:btih:magnethash", http_client=http_client
    )
    assert "Torrent added" in result
    # http_client should NOT have been called for magnet links
    http_client.get.assert_not_called()
    # torrent_data should be None
    client.add_torrent.assert_called_once()
    call_kwargs = client.add_torrent.call_args
    assert call_kwargs.kwargs.get("torrent_data") is None


async def test_add_torrent_http_torrent_file() -> None:
    """HTTP URLs returning .torrent files should be passed as torrent_data."""
    client = AsyncMock()
    client.add_torrent.return_value = TorrentInfo(
        name="Downloaded.Torrent",
        hash_string="dlhash",
        status="download queue",
        percent_done=0.0,
        rate_download=0,
        rate_upload=0,
        total_size=0,
        eta=-1,
        upload_ratio=0.0,
    )

    mock_response = AsyncMock()
    mock_response.status_code = 200
    mock_response.content = b"fake torrent data"
    mock_response.raise_for_status = lambda: None
    mock_response.headers = {}

    http_client = AsyncMock()
    http_client.get.return_value = mock_response

    result = await add_torrent(
        client,
        "http://prowlarr:9696/1/download?link=abc",
        http_client=http_client,
    )
    assert "Torrent added" in result
    http_client.get.assert_called_once()
    call_kwargs = client.add_torrent.call_args
    assert call_kwargs.kwargs.get("torrent_data") == b"fake torrent data"


async def test_add_torrent_by_hash_id() -> None:
    """Hash IDs from search results should resolve via cache."""
    from torrent_mcp.tools.search import _cache_set, _hash_id, _result_cache_raw

    _result_cache_raw.clear()
    url = "http://prowlarr:9696/1/download?link=cached123"
    hid = _hash_id(url)
    _cache_set(hid, SearchResult(
        title="Cached.Torrent",
        download_url=url,
        indexer="1337x",
        seeders=100,
    ))

    client = AsyncMock()
    client.add_torrent.return_value = TorrentInfo(
        name="Cached.Torrent",
        hash_string="cachedhash",
        status="download queue",
        percent_done=0.0,
        rate_download=0,
        rate_upload=0,
        total_size=0,
        eta=-1,
        upload_ratio=0.0,
    )

    mock_response = AsyncMock()
    mock_response.status_code = 200
    mock_response.content = b"fake torrent data"
    mock_response.raise_for_status = lambda: None
    mock_response.headers = {}

    http_client = AsyncMock()
    http_client.get.return_value = mock_response

    result = await add_torrent(client, hid, http_client=http_client)
    assert "Torrent added" in result
    # Should have downloaded from the cached URL
    http_client.get.assert_called_once()


async def test_add_torrent_hash_id_not_found() -> None:
    """Unknown hash ID should return error."""
    from torrent_mcp.tools.search import _result_cache_raw

    _result_cache_raw.clear()
    client = AsyncMock()
    result = await add_torrent(client, "zzzzz")
    assert "Search result not found" in result


def _added(name: str = "Cached.Torrent") -> TorrentInfo:
    return TorrentInfo(
        name=name,
        hash_string="cachedhash",
        status="download queue",
        percent_done=0.0,
        rate_download=0,
        rate_upload=0,
        total_size=0,
        eta=-1,
        upload_ratio=0.0,
    )


def _torrent_file_http() -> AsyncMock:
    mock_response = AsyncMock()
    mock_response.status_code = 200
    mock_response.content = b"fake torrent data"
    mock_response.raise_for_status = lambda: None
    mock_response.headers = {}
    http_client = AsyncMock()
    http_client.get.return_value = mock_response
    return http_client


async def test_add_torrent_from_deduplicated_search_result() -> None:
    """Representative and alternative IDs from a search both resolve to their own URL."""
    from torrent_mcp.clients.prowlarr import ProwlarrSearch
    from torrent_mcp.models.search import IndexerInfo
    from torrent_mcp.tools.search import _result_cache_raw, search_torrents

    _result_cache_raw.clear()
    info_hash = "0123456789abcdef0123456789abcdef01234567"
    copies = [
        SearchResult(
            title="Movie",
            indexer_id=i,
            indexer=f"idx{i}",
            seeders=seeders,
            info_hash=info_hash,
            guid=f"g{i}",
            download_url=f"http://prowlarr:9696/{i}/download?apikey=K&link=x",
            category_ids=[2000],
        )
        for i, seeders in ((1, 5), (2, 50))
    ]
    prowlarr = AsyncMock()
    prowlarr.list_indexers.return_value = [
        IndexerInfo(id=1, name="idx1", protocol="torrent"),
        IndexerInfo(id=2, name="idx2", protocol="torrent"),
    ]
    prowlarr.search.return_value = ProwlarrSearch(results=copies)
    resp = await search_torrents(prowlarr, "movie", sort_by="size", descending=False)
    rep = resp.results[0]
    assert rep.indexer_id == 2

    for result_id, expected_indexer in ((rep.id, 2), (rep.alternative_indexers[0].id, 1)):
        client = AsyncMock()
        client.add_torrent.return_value = _added()
        http_client = _torrent_file_http()
        result = await add_torrent(
            client, result_id, download_dir="/data/movies", paused=True, http_client=http_client
        )
        assert "Torrent added" in result
        url = http_client.get.call_args.args[0]
        assert url.startswith(f"http://prowlarr:9696/{expected_indexer}/")
        kwargs = client.add_torrent.call_args.kwargs
        assert kwargs["download_dir"] == "/data/movies"
        assert kwargs["paused"] is True
        assert kwargs["torrent_data"] == b"fake torrent data"


async def test_add_torrent_expired_result_id(monkeypatch: pytest.MonkeyPatch) -> None:
    from torrent_mcp.tools import search as search_mod

    search_mod._result_cache_raw.clear()
    now = 1_000_000.0
    monkeypatch.setattr(search_mod.time, "time", lambda: now)
    search_mod._cache_set("abcdef012345", SearchResult(title="Old", download_url="http://x/1"))
    now += search_mod._CACHE_TTL + 1

    client = AsyncMock()
    result = await add_torrent(client, "abcdef012345")
    assert "expired" in result
    client.add_torrent.assert_not_called()


async def test_add_torrent_connect_error_hides_url_secrets() -> None:
    import httpx

    client = AsyncMock()
    http_client = AsyncMock()
    http_client.get.side_effect = httpx.ConnectError("refused")
    result = await add_torrent(
        client, "http://prowlarr:9696/1/download?apikey=SECRET&link=x", http_client=http_client
    )
    assert "prowlarr" in result
    assert "SECRET" not in result
    assert "apikey" not in result


async def test_add_torrent_logs_no_urls() -> None:
    import structlog

    client = AsyncMock()
    client.add_torrent.return_value = _added()
    with structlog.testing.capture_logs() as logs:
        await add_torrent(
            client,
            "http://prowlarr:9696/1/download?apikey=SECRET&link=x",
            http_client=_torrent_file_http(),
        )
    assert "SECRET" not in str(logs)


async def test_add_torrent_http_redirect_magnet() -> None:
    """HTTP URLs that redirect to magnet: should pass magnet URI directly."""
    client = AsyncMock()
    client.add_torrent.return_value = TorrentInfo(
        name="Magnet.Redirect.Torrent",
        hash_string="redirecthash",
        status="download queue",
        percent_done=0.0,
        rate_download=0,
        rate_upload=0,
        total_size=0,
        eta=-1,
        upload_ratio=0.0,
    )

    mock_response = AsyncMock()
    mock_response.status_code = 301
    mock_response.headers = {"location": "magnet:?xt=urn:btih:abc123&dn=Test"}

    http_client = AsyncMock()
    http_client.get.return_value = mock_response

    result = await add_torrent(
        client,
        "http://prowlarr:9696/4/download?link=xyz",
        http_client=http_client,
    )
    assert "Torrent added" in result
    call_kwargs = client.add_torrent.call_args
    # Should pass the magnet URI as url, not torrent_data
    assert call_kwargs.args[0] == "magnet:?xt=urn:btih:abc123&dn=Test"
    assert call_kwargs.kwargs.get("torrent_data") is None


# --- start/stop/remove ---


async def test_start_torrent() -> None:
    client = AsyncMock()
    client.start_torrent.return_value = "My.Torrent"

    result = await start_torrent(client, "1")
    assert "Started" in result
    assert "My.Torrent" in result


async def test_stop_torrent() -> None:
    client = AsyncMock()
    client.stop_torrent.return_value = "My.Torrent"

    result = await stop_torrent(client, "1")
    assert "Stopped" in result


async def test_remove_torrent_keep_files() -> None:
    client = AsyncMock()
    client.remove_torrent.return_value = "My.Torrent"

    result = await remove_torrent(client, "1")
    assert "Removed" in result
    assert "files kept" in result


async def test_remove_torrent_delete_files() -> None:
    client = AsyncMock()
    client.remove_torrent.return_value = "My.Torrent"

    result = await remove_torrent(client, "1", delete_data=True)
    assert "files deleted" in result


# --- get_session_stats ---


async def test_get_session_stats() -> None:
    client = AsyncMock()
    client.get_session_stats.return_value = SessionStats(
        active_torrent_count=2,
        paused_torrent_count=1,
        torrent_count=3,
        download_speed=5242880,
        upload_speed=1048576,
        cumulative_stats=CumulativeStats(
            uploaded_bytes=10737418240,
            downloaded_bytes=21474836480,
            files_added=42,
            seconds_active=86400,
        ),
        free_space_bytes=107374182400,
        download_dir="/downloads",
    )

    result = await get_session_stats(client)
    assert "2 active" in result
    assert "3 total" in result
    assert "5.0 MB/s" in result
    assert "42" in result
    assert "100.0 GB" in result  # free space
    assert "/downloads" in result
