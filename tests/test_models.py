from datetime import date

import pytest
from pydantic import ValidationError

from heardle.models import ChartItem, Song


def test_song_from_lookup(yonaguni):
    s = Song.from_lookup(yonaguni["results"][0], answer_title="Yonaguni", aliases=[])
    assert s.track_id == 1570323056
    assert s.artist_name == "Bad Bunny"
    assert s.explicit is True
    assert s.artwork_url.endswith("600x600bb.jpg")  # 100x100bb -> 600x600bb


def test_song_from_lookup_other_fields(yonaguni):
    s = Song.from_lookup(yonaguni["results"][0], answer_title="Yonaguni", aliases=["yonaguni"])
    assert s.track_name == "Yonaguni"
    assert s.answer_title == "Yonaguni"
    assert s.aliases == ["yonaguni"]
    assert s.release_date == date(2021, 6, 4)
    assert s.genre == "Urbano latino"
    assert s.preview_url.startswith("https://")
    assert s.track_view_url.startswith("https://music.apple.com/")


def test_song_from_lookup_without_preview_fails(yonaguni):
    result = dict(yonaguni["results"][0])
    del result["previewUrl"]
    with pytest.raises(ValidationError):
        Song.from_lookup(result, answer_title="Yonaguni", aliases=[])


def test_chart_item_coerces_string_id():
    item = ChartItem(id="1570323056", name="Yonaguni", artist_name="Bad Bunny")
    assert item.id == 1570323056
