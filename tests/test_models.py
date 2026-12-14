from datetime import date

import pytest
from pydantic import ValidationError

from conftest import make_song, make_wikimedia_song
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
    assert s.aliases == ("yonaguni",)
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


# --- Regression tests from the PR #5 review ---------------------------------


def _lookup(yonaguni, **overrides):
    result = dict(yonaguni["results"][0])
    for key, value in overrides.items():
        if value is ...:
            del result[key]
        else:
            result[key] = value
    return result


@pytest.mark.parametrize(
    "preview_url",
    [
        "not a url",
        "/relative/path.m4a",
        "http://audio-ssl.itunes.apple.com/a.m4a",  # not https
        "https://",  # no hostname
        "https://169.254.169.254/latest/meta-data/",  # SSRF: not an Apple host
        "https://evil.example.com/a.m4a",
        "https://apple.com.evil.example/a.m4a",  # suffix trick
        "https://user:pw@audio-ssl.itunes.apple.com/a.m4a",  # credentials
        "https://audio-ssl.itunes.apple.com:8443/a.m4a",  # custom port
    ],
)
def test_rejects_invalid_preview_url(yonaguni, preview_url):
    with pytest.raises(ValidationError):
        Song.from_lookup(_lookup(yonaguni, previewUrl=preview_url), "Yonaguni", [])


def test_preview_url_stays_a_plain_str(yonaguni):
    s = Song.from_lookup(_lookup(yonaguni), "Yonaguni", [])
    assert type(s.preview_url) is str


@pytest.mark.parametrize("field", ["artworkUrl100", "trackViewUrl"])
def test_rejects_non_https_display_urls(yonaguni, field):
    with pytest.raises(ValidationError):
        Song.from_lookup(_lookup(yonaguni, **{field: "http://example.com/x"}), "Yonaguni", [])


@pytest.mark.parametrize("field", ["trackName", "artistName", "primaryGenreName"])
@pytest.mark.parametrize("value", ["", "   ", "\t\n"])
def test_rejects_blank_required_text(yonaguni, field, value):
    with pytest.raises(ValidationError):
        Song.from_lookup(_lookup(yonaguni, **{field: value}), "Yonaguni", [])


@pytest.mark.parametrize("answer_title", ["", "   ", "!!!", "¿?¡!"])
def test_rejects_answer_title_that_normalizes_to_empty(yonaguni, answer_title):
    with pytest.raises(ValidationError):
        Song.from_lookup(_lookup(yonaguni), answer_title, [])


@pytest.mark.parametrize("alias", ["", "  ", "..."])
def test_rejects_alias_that_normalizes_to_empty(yonaguni, alias):
    with pytest.raises(ValidationError):
        Song.from_lookup(_lookup(yonaguni), "Yonaguni", ["yonaguni", alias])


@pytest.mark.parametrize("value", [..., None, "", "unknown", "Explicit"])
def test_rejects_missing_null_or_unknown_explicitness(yonaguni, value):
    with pytest.raises(ValidationError):
        Song.from_lookup(_lookup(yonaguni, trackExplicitness=value), "Yonaguni", [])


@pytest.mark.parametrize(("raw", "expected"), [("explicit", True), ("cleaned", False), ("notExplicit", False)])
def test_known_explicitness_values(yonaguni, raw, expected):
    assert Song.from_lookup(_lookup(yonaguni, trackExplicitness=raw), "Yonaguni", []).explicit is expected


def test_song_is_hashable_and_aliases_immutable(yonaguni):
    s = Song.from_lookup(_lookup(yonaguni), "Yonaguni", ["yonaguni"])
    assert hash(s) == hash(Song.from_lookup(_lookup(yonaguni), "Yonaguni", ["yonaguni"]))
    assert isinstance(s.aliases, tuple)


@pytest.mark.parametrize("field", ["name", "artist_name"])
def test_chart_item_rejects_blank_text(field):
    data = {"id": 1, "name": "Yonaguni", "artist_name": "Bad Bunny", field: "   "}
    with pytest.raises(ValidationError):
        ChartItem(**data)


# --- Recordings from Wikimedia Commons (plan B) ------------------------------


def test_source_follows_the_recording_host():
    assert make_song("Yonaguni").source == "apple"
    assert make_wikimedia_song("Para Elisa").source == "wikimedia"


def test_apple_songs_need_no_credit_or_license():
    song = make_song("Yonaguni")
    assert (song.credit, song.license) == ("", "")


@pytest.mark.parametrize("field", ["credit", "license"])
@pytest.mark.parametrize("value", ["", "   "])
def test_wikimedia_songs_need_credit_and_license(field, value):
    with pytest.raises(ValidationError, match="credit and license"):
        make_wikimedia_song("Para Elisa", **{field: value})


@pytest.mark.parametrize(
    "preview_url",
    [
        "https://commons.wikimedia.org/a.ogg",
        "https://evil.upload.wikimedia.org/a.ogg",
        "https://upload.wikimedia.org.evil.example/a.ogg",
        "http://upload.wikimedia.org/a.ogg",
        "https://upload.wikimedia.org:8443/a.ogg",
    ],
)
def test_only_the_wikimedia_upload_host_is_allowed(preview_url):
    with pytest.raises(ValidationError):
        make_wikimedia_song("Para Elisa", preview_url=preview_url)
