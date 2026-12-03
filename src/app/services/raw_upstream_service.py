"""Fetching a raw file from the real raw.githubusercontent.com.

The raw route (``app.api.raw_content``) serves the emulator's own
repositories. For any other repository asked for on the raw host, it fetches
the file from the real host through this module, when
``RAW_CONTENT_UPSTREAM_ADDR`` is set.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import httpx

from app.config import settings

logger = logging.getLogger("github_emulator.raw")
_UPSTREAM_HOST = "raw.githubusercontent.com"


class RawUpstreamError(Exception):
    """The file could not be fetched upstream, or the answer is not passed on."""


@dataclass(frozen=True)
class UpstreamFile:
    """What the real host answered: status, body and its Content-Type, if any."""

    status_code: int
    content: bytes
    content_type: str | None


async def fetch(path: str) -> UpstreamFile:
    """Fetch ``path`` from the real raw.githubusercontent.com.

    ``path`` is percent-encoded, as the request carried it, and has no query
    string. The name resolves to this emulator on this machine, so connect to
    the address recorded before that, and present the real name for TLS (SNI
    and certificate check against certifi's bundle) and in Host. Proxy and
    certificate settings from the environment are not used (``trust_env``
    off), so they cannot redirect the connection. No credentials are
    forwarded. A failed connection, a redirect, or a body over
    ``RAW_CONTENT_UPSTREAM_MAX_BYTES`` raises ``RawUpstreamError``.
    """
    url = f"https://{settings.RAW_CONTENT_UPSTREAM_ADDR}{path}"
    limit = settings.RAW_CONTENT_UPSTREAM_MAX_BYTES
    try:
        async with httpx.AsyncClient(timeout=30.0, trust_env=False) as client:
            async with client.stream(
                "GET", url, headers={"Host": _UPSTREAM_HOST},
                extensions={"sni_hostname": _UPSTREAM_HOST},
            ) as upstream:
                logger.info("raw upstream %s -> %d", path, upstream.status_code)
                if 300 <= upstream.status_code < 400:
                    # Passing it on without following it would leave the
                    # client with a Location on the real host, or none.
                    raise RawUpstreamError(f"redirect {upstream.status_code}")
                body = bytearray()
                async for chunk in upstream.aiter_bytes():
                    body += chunk
                    if len(body) > limit:
                        logger.warning("raw upstream %s is over %d bytes", path, limit)
                        raise RawUpstreamError(f"body over {limit} bytes")
    except httpx.HTTPError as exc:
        logger.warning("raw upstream fetch of %s failed: %s", path, exc)
        raise RawUpstreamError(str(exc)) from None
    return UpstreamFile(
        status_code=upstream.status_code,
        content=bytes(body),
        content_type=upstream.headers.get("content-type"),
    )
