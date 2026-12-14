"""Reusable HTTP client for Apple's RSS chart and iTunes lookup APIs."""

from __future__ import annotations

import logging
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
DEFAULT_MAX_REDIRECTS = 20

CHART_URL_TEMPLATE = (
    "https://rss.marketingtools.apple.com/api/v2/{country}/music/most-played/{limit}/songs.json"
)
LOOKUP_URL = "https://itunes.apple.com/lookup"

logger = logging.getLogger(__name__)


class AppleError(Exception):
    """Base error for Apple API client failures."""


class AppleBlockedError(AppleError):
    """Raised when Apple returns HTTP 403 again after the cooldown retry."""


class AppleResponseError(AppleError, ValueError):
    """Raised for an invalid response, with the decoded object when available."""

    def __init__(self, message: str, *, raw: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.raw = raw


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
    """Sequential, rate-limited client for Apple's public chart RSS and iTunes lookup APIs.

    Only unauthenticated ``httpx.Client`` instances are supported.
    """

    def __init__(
        self,
        client: httpx.Client | None = None,
        *,
        country: str = DEFAULT_COUNTRY,
        chart_limit: int = DEFAULT_CHART_LIMIT,
        min_interval: float = DEFAULT_MIN_INTERVAL,
        block_wait: float = DEFAULT_BLOCK_WAIT,
        timeout: float | httpx.Timeout = DEFAULT_TIMEOUT,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        transport: httpx.BaseTransport | None = None,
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
                follow_redirects=False,
                timeout=resolved_timeout,
                transport=transport,
            )
            self._owns_client = True
        else:
            self._client = client
            self._owns_client = False
            self._ensure_unauthenticated()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def close(self) -> None:
        """Close the underlying HTTP client if owned by this instance."""
        if self._owns_client:
            self._client.close()

    @property
    def country(self) -> str:
        """Return the default storefront used for chart and lookup requests."""
        return self._country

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
        return ChartResponse(raw=raw, items=_parse_chart(raw))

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
        return LookupResponse(raw=raw, result=_parse_lookup(raw))

    def lookup(
        self,
        track_id: int,
        country: str | None = None,
    ) -> dict[str, Any] | None:
        """Look up a track by ID and return the first result dict, or None."""
        return self.lookup_with_raw(track_id=track_id, country=country).result

    def _ensure_unauthenticated(self) -> None:
        if (
            self._client.auth is not None
            or "authorization" in self._client.headers
            or "proxy-authorization" in self._client.headers
        ):
            raise ValueError(
                "AppleClient supports unauthenticated httpx.Client instances only"
            )

    def _wait_before_request(self, min_wait: float = 0.0) -> None:
        remaining = 0.0
        if self._last_request_at is not None:
            remaining = max(0.0, self._min_interval - (self._clock() - self._last_request_at))
        wait_seconds = max(min_wait, remaining)
        if wait_seconds > 0:
            self._sleep(wait_seconds)

    def _get(self, request: httpx.Request, *, min_wait: float = 0.0) -> httpx.Response:
        self._ensure_unauthenticated()
        # Strip any URL userinfo (e.g. from redirect targets) so every outgoing request stays unauthenticated.
        if request.url.username or request.url.password:
            request.url = request.url.copy_with(username=None, password=None)
        request.headers.pop("authorization", None)
        request.headers.pop("proxy-authorization", None)

        self._wait_before_request(min_wait=min_wait)
        self._last_request_at = self._clock()
        try:
            return self._client.send(request, auth=None, follow_redirects=False)
        except httpx.HTTPError as exc:
            raise AppleError(f"Apple API request failed for {request.url}: {exc}") from exc

    def _request_json(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        self._ensure_unauthenticated()
        try:
            request = self._client.build_request("GET", url, params=params)
        except httpx.HTTPError as exc:
            raise AppleError(f"Apple API request failed for {url}: {exc}") from exc

        max_redirects = getattr(self._client, "max_redirects", DEFAULT_MAX_REDIRECTS)
        redirects_followed = 0
        retried_403 = False
        min_wait = 0.0

        while True:
            response = self._get(request, min_wait=min_wait)
            min_wait = 0.0

            if response.status_code == 403:
                if retried_403:
                    raise AppleBlockedError(f"Apple API returned HTTP 403 twice for {request.url}")
                retried_403 = True
                min_wait = self._block_wait
                continue

            if response.next_request is not None:
                if redirects_followed >= max_redirects:
                    raise AppleError(
                        f"Apple API exceeded maximum redirects ({max_redirects}) for {url}"
                    )
                redirects_followed += 1
                request = response.next_request
                continue

            break

        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise AppleError(
                f"Apple API returned HTTP {response.status_code} for {request.url}"
            ) from exc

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
        raise AppleResponseError("Chart response missing 'feed' object", raw=payload)

    results = feed.get("results")
    if not isinstance(results, list):
        raise AppleResponseError("Chart response missing 'results' list", raw=payload)

    items: list[ChartItem] = []
    for index, entry in enumerate(results):
        if not isinstance(entry, dict):
            logger.warning(
                "Skipping malformed chart entry at index %d: expected JSON object, got %s",
                index,
                type(entry).__name__,
            )
            continue
        try:
            items.append(
                ChartItem(
                    id=entry.get("id"),
                    name=entry.get("name"),
                    artist_name=entry.get("artistName"),
                )
            )
        except ValidationError as exc:
            logger.warning(
                "Skipping malformed chart entry at index %d (id=%r): %s",
                index,
                entry.get("id"),
                exc,
            )
            continue

    return items


def _parse_lookup(payload: dict[str, Any]) -> dict[str, Any] | None:
    results = payload.get("results")
    if not isinstance(results, list):
        raise AppleResponseError("Lookup response missing 'results' list", raw=payload)

    if not results:
        return None

    first = results[0]
    if not isinstance(first, dict):
        raise AppleResponseError("Lookup result entry must be a JSON object", raw=payload)

    return first
