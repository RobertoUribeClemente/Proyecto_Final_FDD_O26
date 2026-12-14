"""Read file details and recordings from Wikimedia Commons, one request at a time."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any, Self
from urllib.parse import urlsplit

import httpx

from heardle.models import WIKIMEDIA_HOST

API_URL = "https://commons.wikimedia.org/w/api.php"
USER_AGENT = "heardle-clip-builder/1.0 (non-commercial student project)"
ARTWORK_WIDTH = 600
MIN_INTERVAL = 1.0
DOWNLOAD_INTERVAL = 20.0  # recordings in a row are refused sooner than API calls
MAX_ATTEMPTS = 6
DEFAULT_WAIT = 15.0
MAX_WAIT = 1800.0
TIMEOUT = 60.0


logger = logging.getLogger(__name__)


class WikimediaError(Exception):
    """Wikimedia could not answer, or the answer is not usable."""


class WikimediaClient:
    """Sequential client that waits as long as Wikimedia asks when it answers 429."""

    def __init__(
        self,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._http = httpx.Client(
            transport=transport, timeout=TIMEOUT, headers={"User-Agent": USER_AGENT}
        )
        self._sleep = sleep

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self._http.close()

    def file_page(self, title: str) -> dict[str, Any]:
        """The raw API response about one file, such as "File:Elise.ogg"."""
        response = self._get(
            API_URL,
            params={
                "action": "query",
                "format": "json",
                "formatversion": "2",
                "titles": title,
                "prop": "imageinfo",
                "iiprop": "url|size|mime|sha1|extmetadata",
                "iiurlwidth": str(ARTWORK_WIDTH),
            },
        )
        try:
            payload = response.json()
        except ValueError as exc:
            raise WikimediaError(f"Wikimedia did not answer JSON about {title}") from exc
        if not isinstance(payload, dict):
            raise WikimediaError(f"Unexpected answer from Wikimedia about {title}")
        return payload

    def download(self, url: str) -> bytes:
        """Download a recording to memory."""
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.netloc != WIKIMEDIA_HOST:
            raise WikimediaError(f"{url} is not on {WIKIMEDIA_HOST}")
        content = self._get(url).content
        self._sleep(DOWNLOAD_INTERVAL)
        return content

    def _get(self, url: str, params: dict[str, str] | None = None) -> httpx.Response:
        for _ in range(MAX_ATTEMPTS):
            try:
                response = self._http.get(url, params=params, follow_redirects=False)
            except httpx.HTTPError as exc:
                raise WikimediaError(f"Request to {url} failed: {exc}") from exc
            if response.status_code != 429:
                break
            self._sleep(_retry_after(response))
        if response.status_code != 200:
            raise WikimediaError(f"Wikimedia answered {response.status_code} for {url}")
        self._sleep(MIN_INTERVAL)
        return response


def _retry_after(response: httpx.Response) -> float:
    try:
        seconds = max(float(response.headers["Retry-After"]), MIN_INTERVAL)
    except (KeyError, ValueError):  # missing, or a date
        return DEFAULT_WAIT
    if not seconds <= MAX_WAIT:
        raise WikimediaError(f"Wikimedia asks to wait {seconds:.0f} s: try again later")
    logger.warning("Wikimedia asks to wait %.0f s", seconds)
    return seconds
