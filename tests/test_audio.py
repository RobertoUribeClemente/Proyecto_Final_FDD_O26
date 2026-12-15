import asyncio
import json
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from conftest import make_song, make_wikimedia_song

from heardle.audio import provider as audio
from heardle.audio.provider import (
    AppleProvider,
    AudioUnavailable,
    MockProvider,
    OffProvider,
    WikimediaProvider,
    make_provider,
)

SONG = make_song("Yonaguni")


def probe(data: bytes) -> dict:
    """ffprobe the bytes from stdin and return its JSON (format, streams, packets).

    Read from a pipe, an MP3 has no format duration; sum the packets instead.
    """
    result = subprocess.run(
        [
            "ffprobe", "-v", "error", "-print_format", "json",
            "-show_format", "-show_streams", "-show_entries", "packet=duration_time",
            "-i", "pipe:0",
        ],
        input=data,
        capture_output=True,
        check=True,
    )
    return json.loads(result.stdout)


@pytest.fixture(scope="module")
def tagged_m4a(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    """A 30 s AAC m4a with title tag and cover art, laid out like Apple's previews (moov first)."""
    path: Path = tmp_path_factory.mktemp("audio") / "preview.m4a"
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=30",
            "-f", "lavfi", "-i", "color=red:s=64x64:d=1",
            "-map", "0", "-map", "1", "-c:a", "aac", "-c:v", "mjpeg",
            "-disposition:v", "attached_pic",
            "-metadata", "title=Yonaguni", "-metadata", "artist=Bad Bunny",
            "-movflags", "+faststart", str(path),
        ],
        check=True,
    )
    return path.read_bytes()


def apple_with(handler) -> AppleProvider:
    return AppleProvider(httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def assert_mp3_of(data: bytes, seconds: float) -> dict:
    info = probe(data)
    assert info["format"]["format_name"] == "mp3"
    duration = sum(float(packet["duration_time"]) for packet in info["packets"])
    assert seconds - 0.5 <= duration <= seconds + 0.5
    return info


async def test_mock_returns_mp3_of_15s() -> None:
    assert_mp3_of(await MockProvider().clip(SONG), 15.0)


async def test_apple_trims_to_15s_and_strips_metadata(tagged_m4a: bytes) -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(200, content=tagged_m4a)

    clip = await apple_with(handler).clip(SONG)

    assert requested == [SONG.preview_url]
    info = assert_mp3_of(clip, 15.0)
    assert [s["codec_type"] for s in info["streams"]] == ["audio"]  # cover art dropped
    assert b"Yonaguni" not in clip
    assert b"Bad Bunny" not in clip
    assert "title" not in info["format"].get("tags", {})


async def test_apple_download_error_raises() -> None:
    provider = apple_with(lambda request: httpx.Response(404))
    with pytest.raises(AudioUnavailable):
        await provider.clip(SONG)


async def test_apple_does_not_follow_redirects(tagged_m4a: bytes) -> None:
    """preview_url is validated as an Apple host; a redirect could point anywhere."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "evil.example":
            return httpx.Response(200, content=tagged_m4a)
        return httpx.Response(302, headers={"Location": "https://evil.example/x.m4a"})

    with pytest.raises(AudioUnavailable):
        await apple_with(handler).clip(SONG)


async def test_apple_network_error_raises() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    with pytest.raises(AudioUnavailable):
        await apple_with(handler).clip(SONG)


async def test_apple_slow_download_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """httpx's timeout is per read: a server that drips bytes never triggers it,
    so the whole download needs its own deadline."""
    monkeypatch.setattr(audio, "DOWNLOAD_TIMEOUT", 0.1)

    async def drip() -> AsyncIterator[bytes]:
        for _ in range(20):
            await asyncio.sleep(0.05)
            yield b"x"

    provider = apple_with(lambda request: httpx.Response(200, content=drip()))
    with pytest.raises(AudioUnavailable, match="download timed out"):
        await provider.clip(SONG)


async def test_apple_undecodable_audio_raises() -> None:
    provider = apple_with(lambda request: httpx.Response(200, content=b"not audio at all"))
    with pytest.raises(AudioUnavailable):
        await provider.clip(SONG)


async def test_apple_unreadable_from_pipe_raises(tmp_path: Path) -> None:
    """An m4a with its index (moov) at the end can't be read from a pipe: ffmpeg
    exits 0 with an empty MP3 unless told to fail on errors."""
    path = tmp_path / "moov_at_end.m4a"
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=30", "-c:a", "aac", str(path),
        ],
        check=True,
    )
    provider = apple_with(lambda request: httpx.Response(200, content=path.read_bytes()))
    with pytest.raises(AudioUnavailable):
        await provider.clip(SONG)


async def test_ffmpeg_timeout_raises() -> None:
    args = ["-f", "lavfi", "-i", "sine=frequency=440:duration=600", "-f", "mp3", "pipe:1"]
    with pytest.raises(AudioUnavailable):
        await audio._run_ffmpeg(args, timeout=0.05)


async def test_wikimedia_serves_the_stored_clip(tmp_path: Path) -> None:
    (tmp_path / "-961275.mp3").write_bytes(b"clip")
    song = make_wikimedia_song("Para Elisa", track_id=-961275)
    assert await WikimediaProvider(tmp_path).clip(song) == b"clip"


async def test_wikimedia_without_the_clip_raises(tmp_path: Path) -> None:
    with pytest.raises(AudioUnavailable, match="-961275"):
        await WikimediaProvider(tmp_path).clip(make_wikimedia_song("Para Elisa", track_id=-961275))


async def test_off_raises() -> None:
    with pytest.raises(AudioUnavailable):
        await OffProvider().clip(SONG)


def test_factory() -> None:
    names = ["apple", "mock", "off", "wikimedia"]
    assert [make_provider(name).source for name in names] == names
    assert isinstance(make_provider("mock"), MockProvider)
    assert isinstance(make_provider("off"), OffProvider)
    assert isinstance(make_provider("apple"), AppleProvider)
    with pytest.raises(ValueError):
        make_provider("spotify")
