import json
from datetime import date
from pathlib import Path

import pytest

from heardle.models import Song

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def yonaguni() -> dict:
    return json.loads((FIXTURES / "lookup_yonaguni.json").read_text(encoding="utf-8"))


def make_song(title: str, track_id: int = 1, aliases: tuple[str, ...] = ()) -> Song:
    """Build a valid Song for tests; only the title, id and aliases vary."""
    return Song(
        track_id=track_id,
        track_name=title,
        artist_name="Artista Prueba",
        answer_title=title,
        aliases=aliases,
        artwork_url="https://is1-ssl.mzstatic.com/x/600x600bb.jpg",
        track_view_url="https://music.apple.com/mx/album/x/1?i=1",
        genre="Pop",
        release_date=date(2024, 1, 1),
        explicit=False,
        preview_url="https://audio-ssl.itunes.apple.com/x.m4a",
    )


def make_wikimedia_song(title: str, track_id: int = -1, **fields: object) -> Song:
    """Build a valid Song whose recording comes from Wikimedia Commons."""
    data = make_song(title, track_id).model_dump() | {
        "artwork_url": "https://upload.wikimedia.org/wikipedia/commons/a/ab/Portrait.jpg",
        "track_view_url": "https://commons.wikimedia.org/wiki/File:Piece.ogg",
        "preview_url": "https://upload.wikimedia.org/wikipedia/commons/a/ab/Piece.ogg",
        "credit": "Orquesta de Prueba",
        "license": "CC0",
    }
    return Song(**data | fields)
