"""Audio providers selected by AUDIO_PROVIDER=apple|wikimedia|mock|off.

Apple's audio only lives in memory: the preview is downloaded into bytes and piped
through ffmpeg (stdin -> stdout). Nothing touches the disk. Wikimedia's clips are
public domain or CC0 and are read from data/clips, where `build-clips` left them.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Protocol

import httpx

from heardle.models import Song

CLIP_SECONDS = 15.0
DOWNLOAD_TIMEOUT = 10.0
FFMPEG_TIMEOUT = 20.0
CLIPS_DIR = Path(__file__).resolve().parents[3] / "data" / "clips"


class AudioUnavailable(Exception):
    """No clip can be served for this song (download, decode or provider is off)."""


class AudioProvider(Protocol):
    source: str  # "apple", "wikimedia", "mock" or "off": the page credits the audio with it

    async def clip(self, song: Song, seconds: float = CLIP_SECONDS) -> bytes: ...


async def _run_ffmpeg(
    args: list[str], stdin: bytes | None = None, timeout: float = FFMPEG_TIMEOUT
) -> bytes:
    """Run ffmpeg with stdin/stdout pipes and return stdout.

    -xerror makes ffmpeg exit non-zero on input errors; without it, an unreadable
    input still exits 0 with an empty MP3.
    """
    try:
        process = await asyncio.create_subprocess_exec(
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-xerror", *args,
            stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as exc:
        raise AudioUnavailable("ffmpeg could not start") from exc

    try:
        async with asyncio.timeout(timeout):
            stdout, stderr = await process.communicate(stdin)
    except TimeoutError as exc:
        raise AudioUnavailable("ffmpeg timed out") from exc
    finally:
        # Also runs when the caller cancels (e.g. the round ended): don't leave ffmpeg behind.
        if process.returncode is None:
            process.kill()
            await process.wait()

    if process.returncode != 0 or not stdout:
        detail = stderr.decode(errors="replace").strip()[:200]
        raise AudioUnavailable(f"ffmpeg failed ({process.returncode}): {detail}")
    return stdout


class AppleProvider:
    """Downloads the song's Apple preview and trims it to an untagged MP3."""

    source = "apple"

    def __init__(self, http: httpx.AsyncClient) -> None:
        self._http = http

    async def clip(self, song: Song, seconds: float = CLIP_SECONDS) -> bytes:
        try:
            # Song only accepts Apple hosts for preview_url; a redirect could
            # leave that host, so redirects are treated as failures.
            # httpx's timeout is per read, so a slow drip needs the outer deadline.
            async with asyncio.timeout(DOWNLOAD_TIMEOUT):
                response = await self._http.get(
                    song.preview_url, follow_redirects=False, timeout=DOWNLOAD_TIMEOUT
                )
            response.raise_for_status()
        except TimeoutError as exc:
            raise AudioUnavailable("preview download timed out") from exc
        except httpx.HTTPError as exc:
            raise AudioUnavailable(f"preview download failed: {exc}") from exc
        if response.status_code != 200:
            raise AudioUnavailable(f"preview download returned {response.status_code}")

        # -map 0:a:0 keeps only the audio (drops cover art); -map_metadata -1
        # drops the tags, so the title can't be read from the clip.
        return await _run_ffmpeg(
            ["-i", "pipe:0", "-map", "0:a:0", "-t", str(seconds),
             "-map_metadata", "-1", "-f", "mp3", "pipe:1"],
            stdin=response.content,
        )


class WikimediaProvider:
    """Serves the clips stored in the repository, so a game never depends on Wikimedia."""

    source = "wikimedia"

    def __init__(self, clips_dir: Path = CLIPS_DIR) -> None:
        self._clips_dir = clips_dir

    async def clip(self, song: Song, seconds: float = CLIP_SECONDS) -> bytes:
        """The stored clip. `build-clips` already cut it to CLIP_SECONDS."""
        path = self._clips_dir / f"{song.track_id}.mp3"
        try:
            return await asyncio.to_thread(path.read_bytes)
        except OSError as exc:
            raise AudioUnavailable(f"could not read {path}: {exc}") from exc


class MockProvider:
    """A 440 Hz tone for tests and the harness; never calls Apple."""

    source = "mock"

    async def clip(self, song: Song, seconds: float = CLIP_SECONDS) -> bytes:
        return await _run_ffmpeg(
            ["-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-f", "mp3", "pipe:1"]
        )


class OffProvider:
    """Kill switch: audio is withdrawn immediately."""

    source = "off"

    async def clip(self, song: Song, seconds: float = CLIP_SECONDS) -> bytes:
        raise AudioUnavailable("audio is turned off (AUDIO_PROVIDER=off)")


def make_provider(name: str, http: httpx.AsyncClient | None = None) -> AudioProvider:
    """Build the provider named by AUDIO_PROVIDER. The server should pass its own
    AsyncClient for "apple" so it can close it on shutdown."""
    if name == "apple":
        return AppleProvider(http or httpx.AsyncClient())
    if name == "wikimedia":
        return WikimediaProvider()
    if name == "mock":
        return MockProvider()
    if name == "off":
        return OffProvider()
    raise ValueError(f"unknown AUDIO_PROVIDER {name!r}: expected apple, wikimedia, mock or off")
