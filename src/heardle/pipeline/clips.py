"""Cut 15-second clips from public-domain recordings on Wikimedia Commons (plan B).

Unlike Apple's audio, these clips are stored in the repository: both the piece and
the recording are public domain or CC0, and each one keeps its source and license.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from heardle.audio.provider import CLIP_SECONDS, AudioUnavailable, _run_ffmpeg
from heardle.models import GuessText, NonEmptyStr, Song
from heardle.pipeline.export import write_seed
from heardle.pipeline.raw_store import RawStore
from heardle.text import normalize
from heardle.wikimedia.client import WikimediaClient

GENRE = "Clásica"
BITRATE = 128_000
# Commons' license labels that are accepted, and the name each one gets in the deck.
# "PDM-owner": the owner of the recording dedicated it with the Public Domain Mark.
_FREE_LICENSES = {"public domain": "Public domain", "pdm-owner": "Public domain", "cc0": "CC0"}
_NUMBER_SIGN = re.compile(r"\b(?:n o|no|nr) (?=\d)")  # "n.º", "No." and "Nr." once normalized
_CLIP_NAME = re.compile(r"-\d+\.mp3")


class ClipError(ValueError):
    """A piece cannot be used."""


class Piece(BaseModel):
    """One entry of data/wikimedia/pieces.json, chosen by hand."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    file: NonEmptyStr  # "File:..." on Commons
    title: GuessText  # in Spanish: the one shown in the game
    original: GuessText  # in the language of the piece
    english: GuessText
    aliases: tuple[GuessText, ...] = ()
    composer: NonEmptyStr
    performer: NonEmptyStr
    year: int  # of the piece, not of the recording
    start: float = Field(ge=0)  # second where the famous part begins
    artwork: NonEmptyStr  # "File:..." on Commons


@dataclass(frozen=True)
class _File:
    page_id: int
    url: str
    thumb_url: str
    page_url: str
    license: str


def build_clips(
    pieces: list[Piece],
    client: WikimediaClient,
    store: RawStore,
    clips_dir: Path,
    out: Path,
    deck: str,
) -> list[Song]:
    """Write one clip per piece and the deck that uses them.

    Every license is checked before downloading any audio, and nothing is written
    until all the clips are ready, so a failure leaves the previous deck intact.
    """
    if not pieces:
        raise ClipError("the list of pieces is empty")
    if len({piece.file for piece in pieces}) != len(pieces):
        raise ClipError("the list has a repeated recording")

    files: dict[str, _File] = {}
    for title in [piece.file for piece in pieces] + [piece.artwork for piece in pieces]:
        if title not in files:
            files[title] = _free_file(client, store, title)
    songs = [_song(piece, files[piece.file], files[piece.artwork]) for piece in pieces]
    clips = {
        f"{song.track_id}.mp3": _cut(piece, client.download(files[piece.file].url))
        for piece, song in zip(pieces, songs, strict=True)
    }

    clips_dir.mkdir(parents=True, exist_ok=True)
    for name, clip in clips.items():
        (clips_dir / name).write_bytes(clip)
    write_seed(out, deck, songs)
    for path in clips_dir.iterdir():
        if _CLIP_NAME.fullmatch(path.name) and path.name not in clips:
            path.unlink()
    return songs


def _free_file(client: WikimediaClient, store: RawStore, title: str) -> _File:
    """Details of a file on Commons, kept raw as evidence of its license."""
    raw = client.file_page(title)
    try:
        page: dict[str, Any] = raw["query"]["pages"][0]
        info: dict[str, Any] = page["imageinfo"][0]
        file = _File(
            page_id=page["pageid"],
            url=_without_tracking(info["url"]),
            thumb_url=_without_tracking(info.get("thumburl") or info["url"]),
            page_url=info["descriptionurl"],
            license=info["extmetadata"].get("LicenseShortName", {}).get("value", "").strip(),
        )
    except (KeyError, IndexError, TypeError) as exc:
        raise ClipError(f"{title} is not a file on Wikimedia Commons") from exc
    license_name = _FREE_LICENSES.get(file.license.casefold())
    store.save(f"wikimedia-{file.page_id}", raw, datetime.now(UTC).date())
    if license_name is None:
        raise ClipError(f"{title} is {file.license or 'unlicensed'!r}, not public domain or CC0")
    return replace(file, license=license_name)


def _without_tracking(url: str) -> str:
    """Commons adds utm_* parameters to its links; the files do not need any."""
    return url.partition("?")[0]


def _spellings(name: str) -> list[str]:
    """Also "sinfonia 40", "sinfonia n 40"... for a normalized "sinfonia n o 40"."""
    if not _NUMBER_SIGN.search(name):
        return [name]
    return [name] + [_NUMBER_SIGN.sub(sign, name) for sign in ("", "n ", "no ", "numero ", "number ")]


def _song(piece: Piece, recording: _File, artwork: _File) -> Song:
    names = (piece.title, piece.original, piece.english, *piece.aliases)
    aliases = dict.fromkeys(text for name in names for text in _spellings(normalize(name)))
    try:
        return Song(
            track_id=-recording.page_id,  # negative: never an Apple ID
            track_name=piece.title,
            artist_name=piece.composer,
            answer_title=piece.title,
            aliases=tuple(aliases),
            artwork_url=artwork.thumb_url,
            track_view_url=recording.page_url,
            genre=GENRE,
            release_date=date(piece.year, 1, 1),
            explicit=False,
            preview_url=recording.url,
            credit=piece.performer,
            license=recording.license,
        )
    except ValidationError as exc:
        raise ClipError(f"{piece.file}: {exc}") from exc


def _cut(piece: Piece, recording: bytes) -> bytes:
    """15 seconds at a similar loudness for every piece, with no title in the tags."""
    # Cut before adjusting the volume, so that the rest of the recording does not affect it.
    filters = (
        f"atrim=start={piece.start}:duration={CLIP_SECONDS},asetpts=PTS-STARTPTS,"
        "loudnorm=I=-16:TP=-1.5"
    )
    try:
        clip = asyncio.run(
            _run_ffmpeg(
                ["-i", "pipe:0", "-map", "0:a:0", "-af", filters, "-ar", "44100", "-ac", "2",
                 "-b:a", str(BITRATE), "-map_metadata", "-1", "-map_metadata:s:a", "-1",
                 "-id3v2_version", "0", "-write_xing", "0", "-f", "mp3", "pipe:1"],
                stdin=recording,
                timeout=120.0,
            )
        )
    except AudioUnavailable as exc:
        raise ClipError(f"{piece.file}: {exc}") from exc
    seconds = len(clip) * 8 / BITRATE
    if seconds < CLIP_SECONDS - 0.1:
        raise ClipError(f"{piece.file} has only {seconds:.1f} s after second {piece.start}")
    return clip
