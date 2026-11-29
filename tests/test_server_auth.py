"""Tests for optional bearer-token authentication."""

import httpx
import pytest
from fastmcp import FastMCP

from torrent_mcp.server import _auth


def test_no_tokens_means_no_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MCP_AUTH_TOKENS", raising=False)
    assert _auth() is None
    monkeypatch.setenv("MCP_AUTH_TOKENS", " , ")
    assert _auth() is None


async def test_tokens_are_verified(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_AUTH_TOKENS", "token-one, token-two")
    verifier = _auth()
    assert verifier is not None
    assert await verifier.verify_token("token-one") is not None
    assert await verifier.verify_token("token-two") is not None
    assert await verifier.verify_token("wrong") is None


async def test_http_request_without_token_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_AUTH_TOKENS", "token-one")
    server = FastMCP("t", auth=_auth())
    app = server.http_app()
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    headers = {"Accept": "application/json, text/event-stream"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post("/mcp", json=body, headers=headers)
        assert response.status_code == 401
        bad = {**headers, "Authorization": "Bearer wrong"}
        response = await client.post("/mcp", json=body, headers=bad)
        assert response.status_code == 401
