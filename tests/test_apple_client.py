import json

import httpx
import pytest

from heardle.apple.client import (
    AppleBlockedError,
    AppleClient,
    AppleResponseError,
    ChartResponse,
    LookupResponse,
)
from heardle.models import ChartItem


class FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _chart_payload(results: list[dict] | None = None) -> dict:
    return {
        "feed": {
            "title": "Top Songs",
            "country": "mx",
            "updated": "2026-12-09T00:00:00.000-06:00",
            "results": results
            if results is not None
            else [
                {
                    "id": "1570323056",
                    "name": "Yonaguni",
                    "artistName": "Bad Bunny",
                    "url": "https://music.apple.com/mx/album/yonaguni/1570323047?i=1570323056",
                },
                {
                    "id": "1600000001",
                    "name": "Tití Me Preguntó",
                    "artistName": "Bad Bunny",
                },
            ],
        }
    }


def test_fetch_chart_defaults_and_parsing() -> None:
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(200, json=_chart_payload())

    clock = FakeClock()
    with AppleClient(
        transport=httpx.MockTransport(handler),
        clock=clock,
        sleep=clock.sleep,
    ) as client:
        items = client.fetch_chart()

    assert seen_urls == [
        "https://rss.marketingtools.apple.com/api/v2/mx/music/most-played/50/songs.json"
    ]
    assert items == [
        ChartItem(id=1570323056, name="Yonaguni", artist_name="Bad Bunny"),
        ChartItem(id=1600000001, name="Tití Me Preguntó", artist_name="Bad Bunny"),
    ]


def test_fetch_chart_follows_redirects() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                302,
                headers={"Location": "https://rss.marketingtools.apple.com/api/v2/mx/music/most-played/50/songs.json?redirected=1"},
            )
        return httpx.Response(200, json=_chart_payload())

    clock = FakeClock()
    with AppleClient(
        transport=httpx.MockTransport(handler),
        clock=clock,
        sleep=clock.sleep,
    ) as client:
        items = client.fetch_chart()

    assert calls == 2
    assert len(items) == 2


def test_lookup_success(yonaguni: dict) -> None:
    seen_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        return httpx.Response(200, json=yonaguni)

    clock = FakeClock()
    with AppleClient(
        transport=httpx.MockTransport(handler),
        clock=clock,
        sleep=clock.sleep,
    ) as client:
        result = client.lookup(1570323056)

    assert seen_urls == ["https://itunes.apple.com/lookup?id=1570323056&country=mx"]
    assert result is not None
    assert result["trackId"] == 1570323056
    assert result["trackName"] == "Yonaguni"


def test_lookup_empty() -> None:
    empty_payload = {"resultCount": 0, "results": []}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=empty_payload)

    clock = FakeClock()
    with AppleClient(
        transport=httpx.MockTransport(handler),
        clock=clock,
        sleep=clock.sleep,
    ) as client:
        response = client.lookup_with_raw(999999999)

    assert isinstance(response, LookupResponse)
    assert response.result is None
    assert response.raw == empty_payload


def test_preserves_complete_raw_json_for_chart_and_lookup(yonaguni: dict) -> None:
    chart_raw = _chart_payload()

    def handler(request: httpx.Request) -> httpx.Response:
        if "rss.marketingtools.apple.com" in str(request.url):
            return httpx.Response(200, json=chart_raw)
        return httpx.Response(200, json=yonaguni)

    clock = FakeClock()
    with AppleClient(
        transport=httpx.MockTransport(handler),
        clock=clock,
        sleep=clock.sleep,
    ) as client:
        chart_res = client.fetch_chart_with_raw()
        lookup_res = client.lookup_with_raw(1570323056)

    assert isinstance(chart_res, ChartResponse)
    assert chart_res.raw == chart_raw
    assert chart_res.raw["feed"]["updated"] == "2026-12-09T00:00:00.000-06:00"
    assert len(chart_res.items) == 2

    assert isinstance(lookup_res, LookupResponse)
    assert lookup_res.raw == yonaguni
    assert lookup_res.raw["resultCount"] == 1
    assert lookup_res.result == yonaguni["results"][0]


def test_rate_limiting_enforces_four_seconds_between_requests(yonaguni: dict) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=yonaguni)

    clock = FakeClock(start=100.0)
    with AppleClient(
        transport=httpx.MockTransport(handler),
        clock=clock,
        sleep=clock.sleep,
    ) as client:
        client.lookup(1)
        assert clock.sleeps == []

        clock.now += 1.5
        client.lookup(2)
        assert clock.sleeps == [pytest.approx(2.5)]

        clock.now += 5.0
        client.lookup(3)
        assert clock.sleeps == [pytest.approx(2.5)]


def test_http_403_waits_60_seconds_and_retries_once(yonaguni: dict) -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(403, text="Forbidden")
        return httpx.Response(200, json=yonaguni)

    clock = FakeClock(start=10.0)
    with AppleClient(
        transport=httpx.MockTransport(handler),
        clock=clock,
        sleep=clock.sleep,
    ) as client:
        result = client.lookup(1570323056)

    assert attempts == 2
    assert clock.sleeps == [60.0]
    assert result is not None
    assert result["trackId"] == 1570323056


def test_repeated_http_403_raises_apple_blocked_error() -> None:
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(403, text="Blocked")

    clock = FakeClock(start=10.0)
    with AppleClient(
        transport=httpx.MockTransport(handler),
        clock=clock,
        sleep=clock.sleep,
    ) as client:
        with pytest.raises(AppleBlockedError):
            client.lookup(1570323056)

    assert attempts == 2
    assert clock.sleeps == [60.0]


@pytest.mark.parametrize(
    "response_factory",
    [
        lambda: httpx.Response(200, content=b"not-json"),
        lambda: httpx.Response(200, json=["not", "a", "dict"]),
        lambda: httpx.Response(200, json={"no_feed": {}}),
        lambda: httpx.Response(200, json={"feed": {"results": "not-a-list"}}),
        lambda: httpx.Response(200, json={"feed": {"results": [{"id": "bad", "name": "x", "artistName": "y"}]}}),
    ],
)
def test_malformed_chart_responses_raise_apple_response_error(response_factory) -> None:
    clock = FakeClock()
    with AppleClient(
        transport=httpx.MockTransport(lambda _: response_factory()),
        clock=clock,
        sleep=clock.sleep,
    ) as client:
        with pytest.raises(AppleResponseError):
            client.fetch_chart_with_raw()


@pytest.mark.parametrize(
    "response_factory",
    [
        lambda: httpx.Response(200, content=b"{invalid"),
        lambda: httpx.Response(200, json=["not", "a", "dict"]),
        lambda: httpx.Response(200, json={"resultCount": 1}),
        lambda: httpx.Response(200, json={"resultCount": 1, "results": ["not-a-dict"]}),
    ],
)
def test_malformed_lookup_responses_raise_apple_response_error(response_factory) -> None:
    clock = FakeClock()
    with AppleClient(
        transport=httpx.MockTransport(lambda _: response_factory()),
        clock=clock,
        sleep=clock.sleep,
    ) as client:
        with pytest.raises(AppleResponseError):
            client.lookup_with_raw(1570323056)


def test_client_configures_finite_timeouts() -> None:
    clock = FakeClock()
    with AppleClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"results": []})),
        clock=clock,
        sleep=clock.sleep,
    ) as client:
        timeout = client.timeout
        assert timeout.connect is not None and timeout.connect > 0
        assert timeout.read is not None and timeout.read > 0
        assert timeout.write is not None and timeout.write > 0
        assert timeout.pool is not None and timeout.pool > 0


def test_raw_json_strings_roundtrip_without_loss(yonaguni: dict) -> None:
    raw_bytes = json.dumps(yonaguni).encode("utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=raw_bytes, headers={"Content-Type": "application/json"})

    clock = FakeClock()
    with AppleClient(
        transport=httpx.MockTransport(handler),
        clock=clock,
        sleep=clock.sleep,
    ) as client:
        res = client.lookup_with_raw(1570323056)

    assert res.raw == yonaguni
