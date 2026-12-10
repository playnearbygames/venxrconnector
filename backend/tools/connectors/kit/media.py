"""Reading a file a connector is asked to upload (the create contract's upload_media): only from hosts it is told to
trust (MEDIA_SOURCE_HOSTS, host[:port], comma-separated; default Google's API host, where Google Drive downloads come
from), so a request can never make a connector fetch any other address."""
from __future__ import annotations

import os
from typing import Any
from urllib.parse import urlparse

import httpx

MB = 1024 * 1024


class MediaError(Exception):
    """Why a file couldn't be read, worded for the person."""


def trusted_hosts() -> frozenset[str]:
    return frozenset(h.strip().lower() for h in os.getenv("MEDIA_SOURCE_HOSTS", "www.googleapis.com").split(",")
                     if h.strip())


def source_of(source: dict[str, Any] | None) -> tuple[str, dict[str, str], int | None]:
    """(url, headers, size) of upload_media's source, or MediaError when it isn't one this connector reads."""
    url = str((source or {}).get("url") or "")
    u = urlparse(url)
    if u.scheme not in ("https", "http") or (u.netloc or "").lower() not in trusted_hosts():
        raise MediaError("The file's address isn't one this connector reads from.")
    headers = {str(k): str(v) for k, v in ((source or {}).get("headers") or {}).items()
               if str(k).lower() == "authorization"}
    size = (source or {}).get("size")
    return url, headers, int(size) if size not in (None, "") else None


async def read_all(source: dict[str, Any] | None, max_mb: int) -> bytes:
    """The whole file (refused when it is larger than max_mb)."""
    url, headers, size = source_of(source)
    if size and size > max_mb * MB:
        raise MediaError(f"The file is larger than {max_mb} MB.")
    async with httpx.AsyncClient(timeout=httpx.Timeout(120, connect=10), follow_redirects=False) as http:
        async with http.stream("GET", url, headers=headers) as r:
            if r.status_code >= 400:
                raise MediaError(f"Couldn't read the file from Google Drive (HTTP {r.status_code}).")
            buf = bytearray()
            async for chunk in r.aiter_bytes():
                buf += chunk
                if len(buf) > max_mb * MB:
                    raise MediaError(f"The file is larger than {max_mb} MB.")
            return bytes(buf)
