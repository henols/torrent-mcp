"""Pydantic models for Prowlarr search data."""

from pydantic import BaseModel, Field


class SearchResult(BaseModel):
    """A single torrent search result from Prowlarr.

    Internal model. It holds the download URL, which contains the Prowlarr API
    key, so it is never returned to MCP clients. See SearchResultItem.
    """

    title: str
    size: int = 0
    seeders: int = 0
    leechers: int = 0
    download_url: str = ""
    magnet_url: str = ""
    category: str = ""
    publish_date: str = ""
    indexer: str = ""
    guid: str = ""
    indexer_id: int | None = None
    protocol: str = "torrent"
    info_hash: str | None = None
    category_ids: list[int] = []
    category_names: list[str] = []


class CategoryRef(BaseModel):
    """A Newznab/Torznab category on a search result."""

    id: int
    name: str = ""


class AlternativeIndexer(BaseModel):
    """Another indexer that returned the same torrent (same info hash)."""

    id: str = Field(description="Result ID for this copy; also works with add_torrent")
    indexer_id: int | None = None
    indexer: str = ""
    seeders: int = 0
    leechers: int = 0


class SearchResultItem(BaseModel):
    """A search result as returned to MCP clients. Contains no download URLs."""

    id: str = Field(description="Result ID to pass to add_torrent")
    title: str
    indexer_id: int | None = None
    indexer: str = ""
    size: int = Field(0, description="Size in bytes (0 if unknown)")
    seeders: int = 0
    leechers: int = 0
    categories: list[CategoryRef] = []
    publish_date: str | None = None
    info_hash: str | None = Field(None, description="BitTorrent v1 info hash, lower-case hex")
    protocol: str = "torrent"
    alternative_indexers: list[AlternativeIndexer] = []


class SearchResponse(BaseModel):
    """Structured response of search_torrents."""

    query: str
    returned: int = Field(description="Number of results in this response")
    matched_before_limit: int = Field(
        description=(
            "Results that matched the filters (after deduplication) before the "
            "limit was applied. Counts only what Prowlarr returned, not every "
            "result that exists on the indexers."
        )
    )
    results: list[SearchResultItem] = []
    warnings: list[str] = []


class IndexerCategoryInfo(BaseModel):
    """A category supported by an indexer."""

    id: int
    name: str = ""
    subcategories: list["IndexerCategoryInfo"] = []


class IndexerCapabilities(BaseModel):
    """Search capabilities reported by Prowlarr for an indexer."""

    search_params: list[str] = []
    tv_search_params: list[str] = []
    movie_search_params: list[str] = []
    music_search_params: list[str] = []
    book_search_params: list[str] = []
    supports_raw_search: bool | None = None
    limits_default: int | None = None
    limits_max: int | None = None


class IndexerHealth(BaseModel):
    """Indexer health from Prowlarr's indexer status."""

    healthy: bool = True
    disabled_till: str | None = None
    most_recent_failure: str | None = None


class IndexerInfo(BaseModel):
    """A configured Prowlarr indexer (allow-listed fields only, no credentials)."""

    name: str
    id: int
    enabled: bool = True
    description: str | None = None
    protocol: str | None = None
    privacy: str | None = None
    supports_search: bool | None = None
    categories: list[IndexerCategoryInfo] = []
    capabilities: IndexerCapabilities | None = None
    health: IndexerHealth = IndexerHealth()


class IndexerListResponse(BaseModel):
    """Structured response of list_indexers."""

    count: int
    indexers: list[IndexerInfo] = []
