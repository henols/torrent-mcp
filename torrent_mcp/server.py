"""FastMCP server setup and tool registration."""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, Literal

import httpx
import structlog
from fastmcp import Context, FastMCP
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier

from torrent_mcp.clients import TorrentClient
from torrent_mcp.clients.prowlarr import ProwlarrClient
from torrent_mcp.clients.qbittorrent import QBittorrentClient
from torrent_mcp.clients.transmission import TransmissionClient
from torrent_mcp.config import Settings
from torrent_mcp.models.search import IndexerListResponse, SearchResponse
from torrent_mcp.tools import manage, search

log = structlog.get_logger()


@asynccontextmanager
async def lifespan(server: FastMCP) -> AsyncIterator[dict[str, Any]]:
    """Manage HTTP client lifecycles."""
    settings = Settings()  # type: ignore[call-arg]

    backend = settings.torrent_backend.lower()

    async with (
        httpx.AsyncClient(
            base_url=settings.prowlarr_url,
            timeout=settings.http_timeout,
        ) as prowlarr_http,
        httpx.AsyncClient(timeout=settings.http_timeout) as download_http,
    ):
        prowlarr = ProwlarrClient(prowlarr_http, settings.prowlarr_api_key)

        if backend == "qbittorrent":
            async with httpx.AsyncClient(
                base_url=settings.qbittorrent_url,
                timeout=settings.http_timeout,
            ) as qbit_http:
                torrent_client: TorrentClient = QBittorrentClient(
                    qbit_http,
                    settings.qbittorrent_username,
                    settings.qbittorrent_password,
                )
                log.info(
                    "server started",
                    backend="qbittorrent",
                    qbittorrent_url=settings.qbittorrent_url,
                    prowlarr_url=settings.prowlarr_url,
                )
                yield {
                    "settings": settings,
                    "torrent": torrent_client,
                    "prowlarr": prowlarr,
                    "download_http": download_http,
                }
        else:
            transmission_auth: tuple[str, str] | None = None
            if settings.transmission_username and settings.transmission_password:
                transmission_auth = (
                    settings.transmission_username,
                    settings.transmission_password,
                )
            async with httpx.AsyncClient(
                timeout=settings.http_timeout,
                auth=transmission_auth,
            ) as transmission_http:
                torrent_client = TransmissionClient(
                    transmission_http, settings.transmission_url
                )
                log.info(
                    "server started",
                    backend="transmission",
                    transmission_url=settings.transmission_url,
                    prowlarr_url=settings.prowlarr_url,
                )
                yield {
                    "settings": settings,
                    "torrent": torrent_client,
                    "prowlarr": prowlarr,
                    "download_http": download_http,
                }

        log.info("server shutting down")


def _auth() -> StaticTokenVerifier | None:
    """Bearer-token check from MCP_AUTH_TOKENS (comma-separated), or None.

    Read from the environment at import time, because FastMCP needs the
    verifier when the server object is created. Without tokens the server
    accepts every request, as before.
    """
    raw = os.environ.get("MCP_AUTH_TOKENS", "")
    tokens = [t.strip() for t in raw.split(",") if t.strip()]
    if not tokens:
        return None
    return StaticTokenVerifier(
        tokens={t: {"client_id": f"client-{i}", "scopes": []} for i, t in enumerate(tokens, 1)}
    )


mcp = FastMCP("torrent-mcp", lifespan=lifespan, auth=_auth())


def _torrent(ctx: Context) -> TorrentClient:
    """Extract torrent client from lifespan context."""
    return ctx.lifespan_context["torrent"]  # type: ignore[no-any-return]


def _prowlarr(ctx: Context) -> ProwlarrClient:
    """Extract ProwlarrClient from lifespan context."""
    return ctx.lifespan_context["prowlarr"]  # type: ignore[no-any-return]


def _download_http(ctx: Context) -> httpx.AsyncClient:
    """Extract download HTTP client from lifespan context."""
    return ctx.lifespan_context["download_http"]  # type: ignore[no-any-return]


# --- Search tools ---


@mcp.tool()
async def search_torrents(
    query: str,
    ctx: Context,
    limit: int = 15,
    indexer_ids: list[int] | None = None,
    categories: list[int] | None = None,
    min_seeders: int = 0,
    min_size: int | None = None,
    max_size: int | None = None,
    sort_by: Literal["seeders", "size", "date", "leechers"] = "seeders",
    descending: bool = True,
    deduplicate: bool = True,
) -> SearchResponse:
    """Search torrent indexers through Prowlarr. Returns structured results.

    Searches all enabled BitTorrent indexers unless indexer_ids is given.
    Usenet results are never returned. Filters, deduplication and sorting
    happen before the limit. Default: the 15 results with the most seeders.

    Each result has an `id` (12 hex characters) to pass to add_torrent. IDs
    stay valid for 24 hours. Results with the same info hash from several
    indexers are merged; the other copies are in `alternative_indexers`, and
    their IDs also work with add_torrent.

    `matched_before_limit` counts only what the indexers returned to Prowlarr
    (up to 100 per indexer), not every torrent that exists. Read `warnings`.

    Args:
        query: Search terms
        limit: Maximum number of results to return, 1-100 (default: 15)
        indexer_ids: Prowlarr indexer IDs to search (see list_indexers).
            Omit to search all enabled torrent indexers.
        categories: Newznab category IDs, e.g. 2000 movies, 5000 TV,
            3000 audio, 7000 books (see list_indexers). A parent ID also
            matches its subcategories.
        min_seeders: Only results with at least this many seeders
        min_size: Minimum size in bytes. Results of unknown size are excluded.
        max_size: Maximum size in bytes. Results of unknown size are excluded.
        sort_by: seeders, size, date (publication date) or leechers
        descending: Largest/newest first (default: true)
        deduplicate: Merge results with the same info hash (default: true)
    """
    return await search.search_torrents(
        _prowlarr(ctx),
        query,
        limit=limit,
        indexer_ids=indexer_ids,
        categories=categories,
        min_seeders=min_seeders,
        min_size=min_size,
        max_size=max_size,
        sort_by=sort_by,
        descending=descending,
        deduplicate=deduplicate,
    )


@mcp.tool()
async def list_indexers(ctx: Context) -> IndexerListResponse:
    """List the indexers configured in Prowlarr.

    For each indexer: ID, name, description, protocol (torrent or usenet),
    enabled state, privacy (public, semiPrivate, private), supported
    categories, search capabilities and health. Use the IDs and categories
    with search_torrents. Only enabled torrent indexers can be searched.
    """
    return await search.list_indexers(_prowlarr(ctx))


# --- Management tools ---


@mcp.tool()
async def list_torrents(ctx: Context, status_filter: str | None = None) -> str:
    """List all torrents with their current status.

    Args:
        status_filter: Filter by status: downloading, seeding, stopped, all (default: all)
    """
    return await manage.list_torrents(_torrent(ctx), status_filter=status_filter)


@mcp.tool()
async def get_torrent(id_or_hash: str, ctx: Context) -> str:
    """Get detailed information about a specific torrent.

    Args:
        id_or_hash: Torrent ID (integer) or hash string
    """
    return await manage.get_torrent(_torrent(ctx), id_or_hash)


@mcp.tool()
async def add_torrent(
    torrent_id: str,
    ctx: Context,
    download_dir: str | None = None,
    paused: bool = False,
) -> str:
    """Add a torrent from search results.

    Use the `id` from search_torrents results (12 hex characters, e.g.
    "3fa2c91b07de"), or an ID from a result's alternative_indexers. Also
    accepts magnet links and direct http(s) .torrent URLs.

    Args:
        torrent_id: Result ID from search_torrents, a magnet link, or a URL
        download_dir: Optional override for download directory
        paused: Add in paused state (default: false)
    """
    return await manage.add_torrent(
        _torrent(ctx),
        torrent_id,
        download_dir=download_dir,
        paused=paused,
        http_client=_download_http(ctx),
    )


@mcp.tool()
async def start_torrent(id_or_hash: str, ctx: Context) -> str:
    """Resume a stopped torrent.

    Args:
        id_or_hash: Torrent ID (integer) or hash string
    """
    return await manage.start_torrent(_torrent(ctx), id_or_hash)


@mcp.tool()
async def stop_torrent(id_or_hash: str, ctx: Context) -> str:
    """Pause an active torrent.

    Args:
        id_or_hash: Torrent ID (integer) or hash string
    """
    return await manage.stop_torrent(_torrent(ctx), id_or_hash)


@mcp.tool()
async def remove_torrent(
    id_or_hash: str,
    ctx: Context,
    delete_data: bool = False,
) -> str:
    """Remove a torrent.

    The server can be set to never delete files (ALLOW_DELETE_DATA=false).
    Then delete_data is ignored, the files stay, and the reply says so.

    Args:
        id_or_hash: Torrent ID (integer) or hash string
        delete_data: Also delete downloaded files (default: false)
    """
    settings: Settings = ctx.lifespan_context["settings"]
    ignored = delete_data and not settings.allow_delete_data
    result = await manage.remove_torrent(
        _torrent(ctx), id_or_hash, delete_data=delete_data and settings.allow_delete_data
    )
    if ignored:
        result += "\nThis server does not delete files, so delete_data was ignored."
    return result


@mcp.tool()
async def get_session_stats(ctx: Context) -> str:
    """Get global transfer statistics and disk space."""
    return await manage.get_session_stats(_torrent(ctx))
