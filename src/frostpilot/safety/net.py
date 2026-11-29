"""The only outbound HTTP path available to tools: GET requests to allowlisted hosts."""
from __future__ import annotations

from urllib.parse import urlparse

import httpx

ALLOWED_HOSTS = {"api.open-meteo.com"}


class DestinationNotAllowed(Exception):
    pass


def safe_get_json(url: str, params: dict, timeout_s: float = 8.0) -> dict:
    host = urlparse(url).hostname or ""
    if urlparse(url).scheme != "https" or host not in ALLOWED_HOSTS:
        raise DestinationNotAllowed(f"outbound request to '{host}' is not allowlisted")
    r = httpx.get(url, params=params, timeout=timeout_s, follow_redirects=False)
    r.raise_for_status()
    return r.json()
