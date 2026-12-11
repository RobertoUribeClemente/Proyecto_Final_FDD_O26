import json
import logging

import httpx
import pytest

from heardle.apple.client import (
    AppleBlockedError,
    AppleClient,
    AppleError,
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
    clock = FakeClock()
    with AppleClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=empty_payload)),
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
        return httpx.Response(
            200,
            content=json.dumps(yonaguni).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )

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
    clock = FakeClock(start=100.0)
    with AppleClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=yonaguni)),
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


@pytest.mark.parametrize(
    ("block_wait", "second_status", "expected_sleep", "expected_error", "expected_cause"),
    [
        (60.0, 200, 60.0, None, None),
        (60.0, 403, 60.0, AppleBlockedError, None),
        (1.0, 200, 4.0, None, None),
        (1.0, 403, 4.0, AppleBlockedError, None),
        (60.0, 500, 60.0, AppleError, httpx.HTTPStatusError),
    ],
)
def test_http_403_cooldown_and_retry(
    yonaguni: dict,
    block_wait: float,
    second_status: int,
    expected_sleep: float,
    expected_error: type[Exception] | None,
    expected_cause: type[Exception] | None,
) -> None:
    timestamps: list[float] = []
    clock = FakeClock(start=10.0)

    def handler(request: httpx.Request) -> httpx.Response:
        timestamps.append(clock())
        if len(timestamps) == 1:
            return httpx.Response(403, text="Forbidden")
        if second_status == 200:
            return httpx.Response(200, json=yonaguni)
        return httpx.Response(second_status, text="Error")

    with AppleClient(
        transport=httpx.MockTransport(handler),
        min_interval=4.0,
        block_wait=block_wait,
        clock=clock,
        sleep=clock.sleep,
    ) as client:
        if expected_error is None:
            result = client.lookup(1570323056)
            assert result is not None
            assert result["trackId"] == 1570323056
        else:
            with pytest.raises(expected_error) as exc_info:
                client.lookup(1570323056)
            if expected_cause is not None:
                assert isinstance(exc_info.value.__cause__, expected_cause)

    assert timestamps == [10.0, 10.0 + expected_sleep]
    assert clock.sleeps == [pytest.approx(expected_sleep)]


@pytest.mark.parametrize(
    "response_factory",
    [
        lambda: httpx.Response(200, content=b"not-json"),
        lambda: httpx.Response(200, json=["not", "a", "dict"]),
        lambda: httpx.Response(200, json={"no_feed": {}}),
        lambda: httpx.Response(200, json={"feed": {"results": "not-a-list"}}),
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


@pytest.mark.parametrize("use_keyword", [False, True])
@pytest.mark.parametrize("client_follow_redirects", [False, True])
def test_injected_client_compatibility_and_rate_limited_redirects(
    yonaguni: dict,
    use_keyword: bool,
    client_follow_redirects: bool,
) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if len(calls) == 1:
            return httpx.Response(
                301,
                headers={
                    "Location": "https://rss.marketingtools.apple.com/api/v2/mx/music/most-played/50/songs.json?moved=1"
                },
            )
        if "rss.marketingtools.apple.com" in str(request.url):
            return httpx.Response(200, json=_chart_payload())
        return httpx.Response(200, json=yonaguni)

    clock = FakeClock(start=100.0)
    with httpx.Client(
        transport=httpx.MockTransport(handler),
        follow_redirects=client_follow_redirects,
    ) as http_client:
        if use_keyword:
            client = AppleClient(client=http_client, clock=clock, sleep=clock.sleep)
        else:
            client = AppleClient(http_client, clock=clock, sleep=clock.sleep)
        items = client.fetch_chart()
        clock.now += 1.0
        result = client.lookup(1570323056)

    assert len(calls) == 3
    assert len(items) == 2
    assert result is not None
    assert clock.sleeps == [pytest.approx(4.0), pytest.approx(3.0)]


@pytest.mark.parametrize(
    ("outcome", "expected_cause"),
    [
        (lambda req: httpx.ReadTimeout("timed out", request=req), httpx.ReadTimeout),
        (lambda req: httpx.ConnectError("connection failed", request=req), httpx.ConnectError),
        (lambda _: httpx.Response(500, text="Server Error"), httpx.HTTPStatusError),
        (
            lambda _: httpx.Response(
                304,
                headers={"Location": "https://rss.marketingtools.apple.com/not-a-redirect"},
            ),
            httpx.HTTPStatusError,
        ),
    ],
)
def test_request_errors_are_wrapped_in_apple_error_with_cause(
    outcome,
    expected_cause: type[Exception],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        result = outcome(request)
        if isinstance(result, Exception):
            raise result
        return result

    clock = FakeClock()
    with AppleClient(
        transport=httpx.MockTransport(handler),
        clock=clock,
        sleep=clock.sleep,
    ) as client:
        with pytest.raises(AppleError) as exc_info:
            client.lookup(1570323056)

    assert isinstance(exc_info.value.__cause__, expected_cause)


def test_fetch_chart_skips_malformed_entries_and_preserves_order_and_raw(
    caplog: pytest.LogCaptureFixture,
) -> None:
    payload = _chart_payload(
        results=[
            {"id": "1570323056", "name": "Yonaguni", "artistName": "Bad Bunny"},
            {"id": "bad", "name": "Broken", "artistName": "Unknown"},
            "not-a-dict",
            {"id": "1600000001", "name": "Tití Me Preguntó", "artistName": "Bad Bunny"},
            {"id": "1700000002", "name": "   ", "artistName": "Blank Title"},
        ]
    )

    clock = FakeClock()
    with caplog.at_level(logging.WARNING, logger="heardle.apple.client"):
        with AppleClient(
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload)),
            clock=clock,
            sleep=clock.sleep,
        ) as client:
            res = client.fetch_chart_with_raw()

    assert res.items == [
        ChartItem(id=1570323056, name="Yonaguni", artist_name="Bad Bunny"),
        ChartItem(id=1600000001, name="Tití Me Preguntó", artist_name="Bad Bunny"),
    ]
    assert res.raw == payload
    assert len(res.raw["feed"]["results"]) == 5
    assert len(caplog.records) == 3
    assert all(record.levelno == logging.WARNING for record in caplog.records)


def test_redirect_hops_enforce_min_interval_and_resolve_relative_urls() -> None:
    request_log: list[tuple[float, str]] = []
    clock = FakeClock(start=100.0)

    def handler(request: httpx.Request) -> httpx.Response:
        request_log.append((clock(), str(request.url)))
        if len(request_log) == 1:
            return httpx.Response(301, headers={"Location": "/api/v2/mx/music/most-played/50/songs.json?hop=1"})
        if len(request_log) == 2:
            return httpx.Response(302, headers={"Location": "songs.json?hop=2"})
        return httpx.Response(200, json=_chart_payload())

    with AppleClient(
        transport=httpx.MockTransport(handler),
        clock=clock,
        sleep=clock.sleep,
    ) as client:
        items = client.fetch_chart()

    assert len(items) == 2
    assert request_log == [
        (100.0, "https://rss.marketingtools.apple.com/api/v2/mx/music/most-played/50/songs.json"),
        (104.0, "https://rss.marketingtools.apple.com/api/v2/mx/music/most-played/50/songs.json?hop=1"),
        (108.0, "https://rss.marketingtools.apple.com/api/v2/mx/music/most-played/50/songs.json?hop=2"),
    ]
    assert clock.sleeps == [pytest.approx(4.0), pytest.approx(4.0)]


def test_min_interval_enforced_between_redirect_hop_and_subsequent_lookup(yonaguni: dict) -> None:
    timestamps: list[float] = []
    clock = FakeClock(start=50.0)

    def handler(request: httpx.Request) -> httpx.Response:
        timestamps.append(clock())
        if len(timestamps) == 1:
            return httpx.Response(
                301,
                headers={"Location": "https://rss.marketingtools.apple.com/moved/songs.json"},
            )
        if len(timestamps) == 2:
            return httpx.Response(200, json=_chart_payload())
        return httpx.Response(200, json=yonaguni)

    with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
        client = AppleClient(http_client, clock=clock, sleep=clock.sleep)
        client.fetch_chart()
        result = client.lookup(1570323056)

    assert result is not None
    assert timestamps == [50.0, 54.0, 58.0]
    assert clock.sleeps == [pytest.approx(4.0), pytest.approx(4.0)]


def test_no_more_than_15_requests_in_60s_half_open_window_with_redirects(yonaguni: dict) -> None:
    timestamps: list[float] = []
    clock = FakeClock(start=0.0)

    def handler(request: httpx.Request) -> httpx.Response:
        timestamps.append(clock())
        if len(timestamps) % 4 == 1:
            return httpx.Response(
                301,
                headers={"Location": "https://itunes.apple.com/lookup?id=1570323056&country=mx&hop=1"},
            )
        return httpx.Response(200, json=yonaguni)

    with AppleClient(
        transport=httpx.MockTransport(handler),
        clock=clock,
        sleep=clock.sleep,
    ) as client:
        for _ in range(16):
            client.lookup(1570323056)

    assert len(timestamps) == 22
    for idx in range(1, len(timestamps)):
        assert timestamps[idx] - timestamps[idx - 1] >= 4.0
    for window_start in timestamps:
        count_in_window = sum(window_start <= ts < window_start + 60.0 for ts in timestamps)
        assert count_in_window <= 15


def test_bounded_redirect_handling_raises_apple_error() -> None:
    attempts = 0
    clock = FakeClock(start=0.0)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(
            301,
            headers={"Location": f"https://rss.marketingtools.apple.com/loop/{attempts}"},
        )

    with httpx.Client(transport=httpx.MockTransport(handler), max_redirects=3) as http_client:
        client = AppleClient(http_client, clock=clock, sleep=clock.sleep)
        with pytest.raises(AppleError, match="maximum redirects"):
            client.fetch_chart()

    assert attempts == 4
    assert clock.sleeps == [pytest.approx(4.0), pytest.approx(4.0), pytest.approx(4.0)]


@pytest.mark.parametrize(
    "redirect_location",
    [
        "https://rss.marketingtools.apple.com/moved/songs.json?country=mx&hop=1",
        "https://rss.marketingtools.apple.com/moved/songs.json",
        "https://rss.marketingtools.apple.com/moved/songs.json?",
    ],
)
def test_redirect_preserves_target_query_with_injected_client_default_params(
    redirect_location: str,
) -> None:
    seen_urls: list[str] = []
    clock = FakeClock(start=100.0)

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if len(seen_urls) == 1:
            return httpx.Response(301, headers={"Location": redirect_location})
        return httpx.Response(200, json=_chart_payload())

    with httpx.Client(
        params={"country": "us", "extra": "injected"},
        transport=httpx.MockTransport(handler),
    ) as http_client:
        client = AppleClient(http_client, clock=clock, sleep=clock.sleep)
        items = client.fetch_chart()

    assert len(items) == 2
    assert seen_urls[1] == redirect_location
    assert clock.sleeps == [pytest.approx(4.0)]


def test_lookup_redirect_to_empty_query_preserves_trailing_question_mark(yonaguni: dict) -> None:
    seen_urls: list[str] = []
    clock = FakeClock(start=100.0)

    def handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if len(seen_urls) == 1:
            return httpx.Response(302, headers={"Location": "https://itunes.apple.com/moved?"})
        return httpx.Response(200, json=yonaguni)

    with AppleClient(
        transport=httpx.MockTransport(handler),
        clock=clock,
        sleep=clock.sleep,
    ) as client:
        result = client.lookup(1570323056)

    assert result is not None
    assert seen_urls == [
        "https://itunes.apple.com/lookup?id=1570323056&country=mx",
        "https://itunes.apple.com/moved?",
    ]


@pytest.mark.parametrize(
    "client_kwargs",
    [
        {"auth": ("user", "secret")},
        {"headers": {"Authorization": "Bearer secret"}},
        {"headers": {"Proxy-Authorization": "Basic c2VjcmV0"}},
    ],
)
def test_rejects_authenticated_injected_client(client_kwargs: dict) -> None:
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=_chart_payload())),
        **client_kwargs,
    ) as http_client:
        with pytest.raises(ValueError, match="unauthenticated"):
            AppleClient(http_client)


@pytest.mark.parametrize(
    "mutator",
    [
        lambda c: setattr(c, "auth", httpx.BasicAuth("user", "secret")),
        lambda c: c.headers.__setitem__("Authorization", "Bearer leaked"),
        lambda c: c.headers.__setitem__("Proxy-Authorization", "Basic leaked"),
    ],
)
def test_mutated_client_auth_after_init_is_rejected_without_requests(mutator) -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=_chart_payload())

    with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
        client = AppleClient(http_client)
        mutator(http_client)
        with pytest.raises(ValueError, match="unauthenticated"):
            client.fetch_chart()

    assert calls == 0


@pytest.mark.parametrize(
    ("location", "expected_url", "expected_host"),
    [
        (
            "https://user:pass@cdn.example.net/chart.json?v=2",
            "https://cdn.example.net/chart.json?v=2",
            "cdn.example.net",
        ),
        (
            "https://user:pass@rss.marketingtools.apple.com/chart.json?v=2",
            "https://rss.marketingtools.apple.com/chart.json?v=2",
            "rss.marketingtools.apple.com",
        ),
    ],
)
def test_redirect_strips_url_credentials_and_updates_host(
    location: str,
    expected_url: str,
    expected_host: str,
) -> None:
    seen_requests: list[tuple[str, str | None, str | None, str | None]] = []
    clock = FakeClock(start=0.0)

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(
            (
                str(request.url),
                request.headers.get("host"),
                request.headers.get("authorization"),
                request.headers.get("proxy-authorization"),
            )
        )
        if len(seen_requests) == 1:
            return httpx.Response(302, headers={"Location": location})
        return httpx.Response(200, json=_chart_payload())

    with httpx.Client(transport=httpx.MockTransport(handler)) as http_client:
        client = AppleClient(http_client, clock=clock, sleep=clock.sleep)
        items = client.fetch_chart()

    assert len(items) == 2
    assert seen_requests[1] == (expected_url, expected_host, None, None)
