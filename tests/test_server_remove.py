"""Tests for remove_torrent with ALLOW_DELETE_DATA."""

from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastmcp import Client

from torrent_mcp.clients.qbittorrent import QBittorrentClient


async def _remove(monkeypatch: pytest.MonkeyPatch, allow: str, args: dict[str, Any]) -> Any:
    monkeypatch.setenv("PROWLARR_API_KEY", "k")
    monkeypatch.setenv("TORRENT_BACKEND", "qbittorrent")
    monkeypatch.setenv("ALLOW_DELETE_DATA", allow)
    remove = AsyncMock(return_value="My.Torrent")
    monkeypatch.setattr(QBittorrentClient, "remove_torrent", remove)
    from torrent_mcp.server import mcp

    async with Client(mcp) as c:
        res = await c.call_tool("remove_torrent", args)
    return remove, res.content[0].text  # type: ignore[union-attr]


async def test_delete_data_allowed_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    remove, text = await _remove(monkeypatch, "true", {"id_or_hash": "abc", "delete_data": True})
    assert remove.call_args.kwargs["delete_data"] is True
    assert "files deleted" in text


async def test_delete_data_ignored_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    remove, text = await _remove(monkeypatch, "false", {"id_or_hash": "abc", "delete_data": True})
    assert remove.call_args.kwargs["delete_data"] is False
    assert "files kept" in text
    assert "delete_data was ignored" in text


async def test_remove_without_delete_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    remove, text = await _remove(monkeypatch, "false", {"id_or_hash": "abc"})
    assert remove.call_args.kwargs["delete_data"] is False
    assert "ignored" not in text
