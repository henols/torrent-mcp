"""BitTorrent info-hash helpers."""

import base64
import binascii
import re

_HEX40_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_BASE32_RE = re.compile(r"^[A-Za-z2-7]{32}$")
_MAGNET_BTIH_RE = re.compile(r"xt=urn:btih:([0-9a-zA-Z]+)", re.IGNORECASE)


def normalize_info_hash(value: str | None) -> str | None:
    """Return a v1 info hash as 40 lower-case hex characters, or None.

    Accepts 40-character hex and 32-character base32 (as used in some magnet
    links). Anything else (empty, truncated, v2 multihash) returns None, so the
    caller treats the identity as unknown.
    """
    if not value:
        return None
    value = value.strip()
    if _HEX40_RE.match(value):
        return value.lower()
    if _BASE32_RE.match(value):
        try:
            return base64.b32decode(value.upper()).hex()
        except (binascii.Error, ValueError):
            return None
    return None


def info_hash_from_magnet(magnet: str | None) -> str | None:
    """Extract and normalize the btih info hash from a magnet URI."""
    if not magnet or not magnet.startswith("magnet:"):
        return None
    match = _MAGNET_BTIH_RE.search(magnet)
    return normalize_info_hash(match.group(1)) if match else None
