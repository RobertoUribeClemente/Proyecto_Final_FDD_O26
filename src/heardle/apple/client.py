"""Reusable HTTP client for Apple's RSS chart and iTunes lookup APIs."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Self

import httpx
from pydantic import ValidationError

from heardle.models import ChartItem

DEFAULT_COUNTRY = "mx"
DEFAULT_CHART_LIMIT = 50
DEFAULT_MIN_INTERVAL = 4.0
DEFAULT_BLOCK_WAIT = 60.0
DEFAULT_TIMEOUT = 10.0

CHART_URL_TEMPLATE = (
    "https://rss.marketingtools.apple.com/api/v2/{country}/music/most-played/{limit}/songs.json"
)
LOOKUP_URL = "https://itunes.apple.com/lookup"


class AppleError(Exception):
    """Base error for Apple API client failures."""


class AppleBlockedError(AppleError):
    """Raised when Apple returns HTTP 403 again after the cooldown retry."""


class AppleResponseError(AppleError, ValueError):
    """Raised when an Apple API response cannot be parsed as expected."""


@dataclass(frozen=True, slots=True)
class ChartResponse:
    """Complete decoded chart JSON paired with its parsed ChartItem list."""

    raw: dict[str, Any]
    items: list[ChartItem]


@dataclass(frozen=True, slots=True)
class LookupResponse:
    """Complete decoded lookup JSON paired with its first result, if any."""

    raw: dict[str, Any]
    result: dict[str, Any] | None


class AppleClient:
    """Rate-limited client for Apple's public chart RSS and iTunes lookup APIs."""

    def __init__(
        self,
        *,
        country: str = DEFAULT_COUNTRY,
        chart_limit: int = DEFAULT_CHART_LIMIT,
        min_interval: float = DEFAULT_MIN_INTERVAL,
        block_wait: float = DEFAULT_BLOCK_WAIT,
        timeout: float | httpx.Timeout = DEFAULT_TIMEOUT,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        transport: httpx.BaseTransport | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        if chart_limit <= 0:
            raise ValueError("chart_limit must be positive")
        if min_interval < 0:
            raise ValueError("min_interval must be non-negative")
        if block_wait < 0:
            raise ValueError("block_wait must be non-negative")

        self._country = country
        self._chart_limit = chart_limit
        self._min_interval = min_interval
        self._block_wait = block_wait
        self._clock = clock
        self._sleep = sleep
        self._last_request_at: float | None = None

        if client is None:
            resolved_timeout = httpx.Timeout(timeout) if isinstance(timeout, (int, float)) else timeout
            self._client = httpx.Client(
                follow_redirects=True,
                timeout=resolved_timeout,
                transport=transport,
            )
            self._owns_client = True
        else:
            self._client = client
            self._owns_client = False

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying HTTP client if owned by this instance."""
        if self._owns_client:
            self._client.close()

    @property
    def timeout(self) -> httpx.Timeout:
        """Return the configured timeout on the underlying httpx client."""
        return self._client.timeout

    def fetch_chart_with_raw(
        self,
        country: str | None = None,
        limit: int | None = None,
    ) -> ChartResponse:
        """Fetch the most-played chart, returning both raw JSON and parsed items."""
        resolved_country = self._country if country is None else country
        resolved_limit = self._chart_limit if limit is None else limit
        if resolved_limit <= 0:
            raise ValueError("limit must be positive")

        url = CHART_URL_TEMPLATE.format(country=resolved_country, limit=resolved_limit)
        raw = self._request_json(url)
        items = _parse_chart(raw)
        return ChartResponse(raw=raw, items=items)

    def fetch_chart(
        self,
        country: str | None = None,
        limit: int | None = None,
    ) -> list[ChartItem]:
        """Fetch and parse the most-played chart items."""
        return self.fetch_chart_with_raw(country=country, limit=limit).items

    def lookup_with_raw(
        self,
        track_id: int,
        country: str | None = None,
    ) -> LookupResponse:
        """Look up a track by ID, returning both raw JSON and the first result."""
        resolved_country = self._country if country is None else country
        raw = self._request_json(
            LOOKUP_URL,
            params={"id": str(track_id), "country": resolved_country},
        )
        result = _parse_lookup(raw)
        return LookupResponse(raw=raw, result=result)

    def lookup(
        self,
        track_id: int,
        country: str | None = None,
    ) -> dict[str, Any] | None:
        """Look up a track by ID and return the first result dict, or None."""
        return self.lookup_with_raw(track_id=track_id, country=country).result

    def _wait_rate_limit(self) -> None:
        if self._last_request_at is None:
            return
        elapsed = self._clock() - self._last_request_at
        remaining = self._min_interval - elapsed
        if remaining > 0:
            self._sleep(remaining)

    def _get(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
    ) -> httpx.Response:
        self._last_request_at = self._clock()
        return self._client.get(url, params=params)

    def _request_json(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        self._wait_rate_limit()
        response = self._get(url, params=params)

        if response.status_code == 403:
            self._sleep(self._block_wait)
            response = self._get(url, params=params)
            if response.status_code == 403:
                raise AppleBlockedError(f"Apple API returned HTTP 403 twice for {url}")

        response.raise_for_status()

        try:
            payload: Any = response.json()
        except ValueError as exc:
            raise AppleResponseError("Apple API response is not valid JSON") from exc

        if not isinstance(payload, dict):
            raise AppleResponseError("Apple API response must be a JSON object")

        return payload


def _parse_chart(payload: dict[str, Any]) -> list[ChartItem]:
    feed = payload.get("feed")
    if not isinstance(feed, dict):
        raise AppleResponseError("Chart response missing 'feed' object")

    results = feed.get("results")
    if not isinstance(results, list):
        raise AppleResponseError("Chart response missing 'results' list")

    items: list[ChartItem] = []
    for entry in results:
        if not isinstance(entry, dict):
            raise AppleResponseError("Chart entry must be a JSON object")
        try:
            items.append(
                ChartItem(
                    id=entry.get("id"),
                    name=entry.get("name"),
                    artist_name=entry.get("artistName"),
                )
            )
        except ValidationError as exc:
            raise AppleResponseError("Invalid chart entry in Apple response") from exc

    return items


def _parse_lookup(payload: dict[str, Any]) -> dict[str, Any] | None:
    results = payload.get("results")
    if not isinstance(results, list):
        raise AppleResponseError("Lookup response missing 'results' list")

    if not results:
        return None

    first = results[0]
    if not isinstance(first, dict):
        raise AppleResponseError("Lookup result entry must be a JSON object")

    return first
