# torrent-mcp

MCP server for torrent search and management. Search via [Prowlarr](https://prowlarr.com/) (REST API), manage downloads via [Transmission](https://transmissionbt.com/) or [qBittorrent](https://www.qbittorrent.org/).

Built with [FastMCP](https://gofastmcp.com) 3.x using streamable HTTP transport.

## Setup

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e .
```

## Configuration

All configuration via environment variables:

| Variable | Default | Description |
|----------|---------|-------------|
| `TORRENT_BACKEND` | `transmission` | `transmission` or `qbittorrent` |
| `PROWLARR_URL` | `http://localhost:9696` | Prowlarr base URL |
| `PROWLARR_API_KEY` | *(required)* | Prowlarr API key |
| `TRANSMISSION_URL` | `http://localhost:9091/transmission/rpc` | Transmission RPC URL |
| `TRANSMISSION_USERNAME` | | Transmission username |
| `TRANSMISSION_PASSWORD` | | Transmission password |
| `QBITTORRENT_URL` | `http://localhost:8080` | qBittorrent WebUI URL |
| `QBITTORRENT_USERNAME` | `admin` | qBittorrent username |
| `QBITTORRENT_PASSWORD` | `adminadmin` | qBittorrent password |
| `MCP_HOST` | `127.0.0.1` | Server bind host |
| `MCP_PORT` | `8000` | Server bind port |
| `ALLOW_DELETE_DATA` | `true` | `false`: `remove_torrent` never deletes downloaded files. It ignores `delete_data` and says so in its reply. Use it for unattended agents |
| `MCP_AUTH_TOKENS` | | Comma-separated bearer tokens. When set, every MCP request needs `Authorization: Bearer <token>`. Empty: no authentication |

## Run (Docker)

```bash
cp .env.example .env        # edit .env with your values
docker compose up -d
```

Server will be available at `127.0.0.1:6735`.

## Run (Local)

```bash
PROWLARR_API_KEY=your-key python -m torrent_mcp
```

## MCP Tools

- `search_torrents` / `list_indexers` -- Prowlarr search (structured results)
- `list_torrents` / `get_torrent` / `add_torrent` -- torrent management
- `start_torrent` / `stop_torrent` / `remove_torrent` -- torrent control
- `get_session_stats` -- transfer stats and disk space

### `list_indexers`

Returns the indexers configured in Prowlarr, so an agent can choose indexers and
categories before it searches. No arguments.

Each indexer has: `id`, `name`, `description`, `protocol` (`torrent` or
`usenet`), `enabled`, `privacy` (`public`, `semiPrivate`, `private`),
`supports_search`, `categories` (with `subcategories`), `capabilities` (supported
search parameters and result limits) and `health` (`healthy`, `disabled_till`,
`most_recent_failure`). Credentials, indexer settings and URLs are never
returned.

```json
{"count": 1, "indexers": [{"id": 3, "name": "1337x", "protocol": "torrent",
  "enabled": true, "privacy": "public", "supports_search": true,
  "categories": [{"id": 2000, "name": "Movies", "subcategories": [{"id": 2040, "name": "Movies/HD", "subcategories": []}]}],
  "capabilities": {"search_params": ["q"], "limits_default": 100, "limits_max": 100, "...": "..."},
  "health": {"healthy": true, "disabled_till": null, "most_recent_failure": null}}]}
```

### `search_torrents`

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `query` | string | *(required)* | Search terms |
| `limit` | int | `15` | Results to return, 1-100 |
| `indexer_ids` | list of int | all | Prowlarr indexer IDs. Omit to search all enabled torrent indexers |
| `categories` | list of int | all | Newznab category IDs (2000 movies, 5000 TV, 3000 audio, 7000 books, ...). A parent ID also matches its subcategories |
| `min_seeders` | int | `0` | Minimum seeders |
| `min_size` | int | none | Minimum size in bytes. Results of unknown size are excluded |
| `max_size` | int | none | Maximum size in bytes. Results of unknown size are excluded |
| `sort_by` | `seeders`, `size`, `date`, `leechers` | `seeders` | Sort field. `date` is the publication date. Results without a date go last |
| `descending` | bool | `true` | Largest or newest first |
| `deduplicate` | bool | `true` | Merge results that have the same info hash |

How a search works:

1. Prowlarr searches the selected indexers (default: all enabled torrent
   indexers, `indexerIds=-2`) with the categories. Prowlarr sends `limit=100` to
   **each** indexer, and each indexer can return fewer.
2. Usenet results are dropped. The seeder, size and category filters are applied.
3. Results with the same BitTorrent info hash are merged (see below).
4. The results are sorted, and then the `limit` is applied.

The response:

```json
{
  "query": "big buck bunny",
  "returned": 2,
  "matched_before_limit": 7,
  "results": [
    {
      "id": "3fa2c91b07de",
      "title": "Big Buck Bunny 1080p",
      "indexer_id": 3,
      "indexer": "1337x",
      "size": 928670754,
      "seeders": 120,
      "leechers": 4,
      "categories": [{"id": 2040, "name": "Movies/HD"}],
      "publish_date": "2008-05-20T00:00:00Z",
      "info_hash": "dd8255ecdc7ca55fb0bbf81323d87062db1f6d1c",
      "protocol": "torrent",
      "alternative_indexers": [
        {"id": "a81d0c55e2f4", "indexer_id": 5, "indexer": "TPB", "seeders": 80, "leechers": 2}
      ]
    }
  ],
  "warnings": [
    "Results are what the indexers returned to Prowlarr for this query (up to 100 per indexer), not every matching torrent."
  ]
}
```

- `id`: pass it to `add_torrent`. IDs are valid for 24 hours.
- `matched_before_limit`: results that passed the filters and deduplication
  before the limit. It counts only what Prowlarr received, not every torrent on
  the indexers. Prowlarr's search API has no reliable pagination across
  indexers, so this server does not page.
- `alternative_indexers`: other indexers that returned the same torrent. Their
  `id` values also work with `add_torrent`.
- `warnings`: limits and problems, for example indexers that Prowlarr disabled
  after failures, skipped results with missing data, or dropped Usenet results.

**Duplicate detection** merges results only when they have the same info hash.
The hash comes from Prowlarr's `infoHash` or from the magnet link, and 40-char
hex and 32-char base32 hashes are both read. Results without a hash are never
merged, even when the title and size are the same. The copy with the most
seeders is shown, then the lowest indexer ID wins ties.

Download URLs, magnet links, guids, API keys and passkeys are never returned.
They stay in the server's search-result cache (in memory, at most 2000
entries, 24 hours).

### Examples for agents

Search all indexers:

```json
{"name": "search_torrents", "arguments": {"query": "debian 12 netinst"}}
```

Find the indexers and categories, then search only some indexers:

```json
{"name": "list_indexers", "arguments": {}}
{"name": "search_torrents", "arguments": {"query": "debian", "indexer_ids": [3, 5]}}
```

At least 10 seeders, between 1 GB and 8 GB:

```json
{"name": "search_torrents", "arguments": {"query": "big buck bunny", "min_seeders": 10,
  "min_size": 1073741824, "max_size": 8589934592}}
```

TV only, newest first:

```json
{"name": "search_torrents", "arguments": {"query": "open source documentary",
  "categories": [5000], "sort_by": "date"}}
```

Show every copy, without merging:

```json
{"name": "search_torrents", "arguments": {"query": "ubuntu 24.04", "deduplicate": false}}
```

Download a result, stopped, into a folder:

```json
{"name": "add_torrent", "arguments": {"torrent_id": "3fa2c91b07de",
  "download_dir": "/downloads/linux", "paused": true}}
```

`add_torrent` also accepts magnet links and direct `http(s)` `.torrent` URLs. If
an ID is too old it answers "Search result has expired. Run search_torrents
again."

### Compatibility

- `search_torrents` and `list_indexers` return structured content with an output
  schema. The same data is in the text content as JSON, for clients that do not
  read structured content. Before, they returned formatted text.
- Result IDs are 12 hex characters (before: 5).
- qBittorrent 5.x is supported: login (HTTP 204), the new `torrents/add`
  response, and `stopped` for adding paused torrents. 4.x still works.
- Errors such as an invalid parameter, an unknown indexer or category, or
  Prowlarr being down or timing out come back as MCP tool errors with a clear
  message.

## Tests

```bash
pip install -e ".[dev]"
pytest
```
