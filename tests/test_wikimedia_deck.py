"""The files of plan B in the repository: list of pieces, deck and clips."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from pydantic import TypeAdapter

from heardle.audio.provider import CLIP_SECONDS
from heardle.game.answers import is_correct
from heardle.models import Song
from heardle.pipeline.clips import Piece

DATA = Path(__file__).parents[1] / "data"
DECK = json.loads((DATA / "seed/clasica-wikimedia.json").read_text(encoding="utf-8"))
SONGS = TypeAdapter(list[Song]).validate_python(DECK["songs"])
PIECES = TypeAdapter(list[Piece]).validate_json((DATA / "wikimedia/pieces.json").read_bytes())


def test_deck_has_enough_free_pieces() -> None:
    assert DECK["deck"] == "clasica-wikimedia"
    assert len(SONGS) == 30
    assert {song.source for song in SONGS} == {"wikimedia"}
    assert {song.license for song in SONGS} <= {"Public domain", "CC0"}


def test_deck_matches_the_list_of_pieces() -> None:
    """Editing pieces.json without running build-clips leaves them different."""
    assert [(s.track_name, s.artist_name, s.credit) for s in SONGS] == [
        (p.title, p.composer, p.performer) for p in PIECES
    ]


def test_each_answer_belongs_to_one_piece() -> None:
    for song in SONGS:
        for other in SONGS:
            for text in (other.answer_title, *other.aliases):
                assert is_correct(text, song) == (song is other), (text, song.answer_title)


@pytest.mark.parametrize("piece", PIECES, ids=lambda piece: piece.title)
def test_answers_in_the_original_language_spanish_and_english(piece: Piece) -> None:
    song = next(song for song in SONGS if song.track_name == piece.title)
    for answer in (piece.title, piece.original, piece.english, *piece.aliases):
        assert is_correct(answer, song), answer


def test_there_are_no_missing_or_extra_clips() -> None:
    assert {p.name for p in (DATA / "clips").iterdir()} == {f"{s.track_id}.mp3" for s in SONGS}


@pytest.mark.parametrize("song", SONGS, ids=lambda song: song.track_name)
def test_clip_is_15_seconds_and_has_no_tags(song: Song) -> None:
    """A tag would give away the answer to whoever opens the audio."""
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration:format_tags:stream_tags",
         "-of", "json", str(DATA / f"clips/{song.track_id}.mp3")],
        capture_output=True, check=True,
    )
    info = json.loads(probe.stdout)
    assert float(info["format"]["duration"]) == pytest.approx(CLIP_SECONDS, abs=0.2)
    assert "tags" not in info["format"]
    assert all("tags" not in stream for stream in info["streams"])
