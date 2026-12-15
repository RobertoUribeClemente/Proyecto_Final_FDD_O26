"""Build clips from recordings on Wikimedia Commons, without calling Wikimedia."""

import json
import subprocess
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest

from heardle.game.answers import is_correct
from heardle.models import Song
from heardle.pipeline import __main__ as cli
from heardle.pipeline.clips import ClipError, Piece, build_clips
from heardle.pipeline.raw_store import RawStore
from heardle.wikimedia.client import WikimediaClient, WikimediaError
from test_audio import assert_mp3_of

UPLOAD = "https://upload.wikimedia.org/wikipedia/commons/"
PIECE: dict[str, Any] = {
    "file": "File:Elise.ogg",
    "title": "Para Elisa",
    "original": "Für Elise",
    "english": "For Elise",
    "aliases": ["Bagatela en la menor"],
    "composer": "Ludwig van Beethoven",
    "performer": "Pianista de Prueba",
    "year": 1810,
    "start": 5.0,
    "artwork": "File:Beethoven.jpg",
}


@pytest.fixture(scope="module")
def recording(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    """40 tagged seconds: silence until second 5, then a tone."""
    path = tmp_path_factory.mktemp("recording") / "elise.ogg"
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=40", "-af", "volume=0:enable='lt(t,5)'",
         "-metadata", "title=Para Elisa", "-metadata:s:a", "artist=Beethoven", str(path)],
        check=True,
    )
    return path.read_bytes()


class Commons:
    """Stand-in for Commons: files by title, plus statuses to answer first."""

    def __init__(self, recording: bytes) -> None:
        self.recording = recording
        self.licenses = {"File:Elise.ogg": "Public domain", "File:Beethoven.jpg": "CC0"}
        self.statuses: list[int] = []
        self.retry_after = "9"
        self.requests: list[httpx.Request] = []
        self.waits: list[float] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.statuses and (status := self.statuses.pop(0)) != 200:
            return httpx.Response(status, headers={"Retry-After": self.retry_after})
        if request.url.host == "upload.wikimedia.org":
            return httpx.Response(200, content=self.recording)
        title = request.url.params["titles"]
        page: dict[str, Any] = {"title": title, "missing": True}
        if title in self.licenses:
            name = title.removeprefix("File:")
            page = {
                "pageid": 961275 if title == "File:Elise.ogg" else 7,
                "title": title,
                "imageinfo": [{
                    "url": UPLOAD + name + "?utm_source=commons",
                    "thumburl": UPLOAD + "thumb/" + name + "?utm_source=commons",
                    "descriptionurl": "https://commons.wikimedia.org/wiki/" + title,
                    "size": len(self.recording),
                    "extmetadata": {"LicenseShortName": {"value": self.licenses[title]}},
                }],
            }
        return httpx.Response(200, json={"query": {"pages": [page]}})

    def client(self) -> WikimediaClient:
        return WikimediaClient(transport=httpx.MockTransport(self), sleep=self.waits.append)


@pytest.fixture
def commons(recording: bytes) -> Commons:
    return Commons(recording)


def build(commons: Commons, tmp_path: Path, *pieces: dict[str, Any]) -> list[Song]:
    with commons.client() as client:
        return build_clips(
            [Piece(**piece) for piece in pieces or (PIECE,)],
            client,
            RawStore(tmp_path / "raw", s3_bucket="", run_id="run"),
            tmp_path / "clips",
            tmp_path / "deck.json",
            "clasica-wikimedia",
        )


def test_builds_the_clip_and_the_deck(commons: Commons, tmp_path: Path) -> None:
    [song] = build(commons, tmp_path)

    assert song.source == "wikimedia"
    assert song.track_id == -961275  # never an Apple ID
    assert (song.track_name, song.answer_title) == ("Para Elisa", "Para Elisa")
    assert song.aliases == ("para elisa", "fur elise", "for elise", "bagatela en la menor")
    assert song.artist_name == "Ludwig van Beethoven"
    assert (song.credit, song.license) == ("Pianista de Prueba", "Public domain")
    assert song.release_date == date(1810, 1, 1)
    assert song.preview_url == UPLOAD + "Elise.ogg"
    assert song.artwork_url == UPLOAD + "thumb/Beethoven.jpg"
    assert song.track_view_url == "https://commons.wikimedia.org/wiki/File:Elise.ogg"

    seed = json.loads((tmp_path / "deck.json").read_text(encoding="utf-8"))
    assert seed["deck"] == "clasica-wikimedia"
    assert [Song.model_validate(row) for row in seed["songs"]] == [song]


def test_clip_starts_at_the_famous_part_without_tags(commons: Commons, tmp_path: Path) -> None:
    build(commons, tmp_path)
    clip = (tmp_path / "clips" / "-961275.mp3").read_bytes()

    info = assert_mp3_of(clip, 15.0)
    assert not info["format"].get("tags") and not info["streams"][0].get("tags")
    assert b"Elisa" not in clip and b"Beethoven" not in clip and not clip.startswith(b"ID3")
    silence = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", "pipe:0", "-af", "silencedetect=d=0.5", "-f", "null", "-"],
        input=clip, capture_output=True, check=True,
    ).stderr
    assert b"silence_start" not in silence


def test_what_comes_before_the_clip_does_not_change_its_volume(
    commons: Commons, tmp_path: Path
) -> None:
    """The recording opens with silence; the first seconds must not come out quieter."""
    build(commons, tmp_path)
    report = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", "pipe:0", "-af", "ebur128", "-f", "null", "-"],
        input=(tmp_path / "clips" / "-961275.mp3").read_bytes(), capture_output=True, check=True,
    ).stderr.decode()
    loudness = float(report.rsplit("I:", 1)[1].split()[0])
    assert loudness == pytest.approx(-16, abs=2)


@pytest.mark.parametrize("field", ["original", "english"])
def test_every_piece_needs_its_name_in_the_three_languages(field: str) -> None:
    with pytest.raises(ValueError, match=field):
        Piece(**{key: value for key, value in PIECE.items() if key != field})


def test_numbers_can_be_written_in_several_ways(commons: Commons, tmp_path: Path) -> None:
    names = {"title": "Sinfonía n.º 40", "original": "Sinfonie Nr. 40", "english": "Symphony No. 40"}
    [song] = build(commons, tmp_path, PIECE | names | {"aliases": []})
    for guess in ("sinfonía 40", "sinfonia n 40", "sinfonía no. 40", "sinfonía número 40",
                  "symphony 40", "symphony number 40", "Symphony No. 40", "Sinfonie 40"):
        assert is_correct(guess, song), guess
    assert not is_correct("symphony no. 5", song)


def test_raw_responses_are_kept_but_not_the_audio(commons: Commons, tmp_path: Path) -> None:
    build(commons, tmp_path)
    saved = sorted(path.name for path in (tmp_path / "raw").rglob("*") if path.is_file())
    assert saved == ["wikimedia-7.json", "wikimedia-961275.json"]


@pytest.mark.parametrize("license_name", ["CC BY-SA 4.0", "CC BY 3.0", "No restrictions", "GFDL", ""])
@pytest.mark.parametrize("file", ["File:Elise.ogg", "File:Beethoven.jpg"])
def test_other_licenses_are_rejected_before_downloading(
    commons: Commons, tmp_path: Path, license_name: str, file: str
) -> None:
    commons.licenses[file] = license_name
    with pytest.raises(ClipError, match=file):
        build(commons, tmp_path)
    assert not any(r.url.host == "upload.wikimedia.org" for r in commons.requests)


def test_waits_as_long_as_wikimedia_asks(commons: Commons, tmp_path: Path) -> None:
    commons.statuses = [429, 200, 200, 429, 429]
    build(commons, tmp_path)
    assert commons.waits.count(9.0) == 3


def test_long_waits_are_respected(commons: Commons, tmp_path: Path) -> None:
    """Wikimedia has asked for 10 minutes: insisting earlier only makes it worse."""
    commons.statuses, commons.retry_after = [429], "600"
    build(commons, tmp_path)
    assert 600.0 in commons.waits


def test_absurd_waits_stop_the_command(commons: Commons, tmp_path: Path) -> None:
    commons.statuses, commons.retry_after = [429], "86400"
    with pytest.raises(WikimediaError, match="86400"):
        build(commons, tmp_path)
    assert commons.waits == []


def test_owner_public_domain_mark_is_accepted(commons: Commons, tmp_path: Path) -> None:
    """Commons' label when the owner of the recording dedicates it with that mark."""
    commons.licenses["File:Elise.ogg"] = "PDM-owner"
    assert build(commons, tmp_path)[0].license == "Public domain"


def test_gives_up_if_wikimedia_keeps_refusing(commons: Commons, tmp_path: Path) -> None:
    commons.statuses = [429] * 50
    with pytest.raises(WikimediaError, match="429"):
        build(commons, tmp_path)
    assert len(commons.requests) < 10


def test_one_bad_piece_leaves_the_previous_files_untouched(
    commons: Commons, tmp_path: Path
) -> None:
    build(commons, tmp_path)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}

    missing = PIECE | {"file": "File:Missing.ogg"}
    with commons.client() as client, pytest.raises(ClipError, match="File:Missing.ogg"):
        build_clips(
            [Piece(**PIECE | {"start": 8.0}), Piece(**missing)],
            client,
            RawStore(tmp_path / "raw2", s3_bucket="", run_id="run"),
            tmp_path / "clips",
            tmp_path / "deck.json",
            "clasica-wikimedia",
        )
    assert {p: p.read_bytes() for p in before} == before


def test_clips_of_pieces_no_longer_in_the_list_are_removed(
    commons: Commons, tmp_path: Path
) -> None:
    (tmp_path / "clips").mkdir()
    (tmp_path / "clips" / "-5.mp3").write_bytes(b"old")
    (tmp_path / "clips" / "notes.txt").write_text("keep")
    build(commons, tmp_path)
    assert sorted(p.name for p in (tmp_path / "clips").iterdir()) == ["-961275.mp3", "notes.txt"]


def test_recording_must_last_15_seconds_from_the_start(commons: Commons, tmp_path: Path) -> None:
    with pytest.raises(ClipError, match="File:Elise.ogg"):
        build(commons, tmp_path, PIECE | {"start": 30.0})


def test_repeated_recordings_are_rejected(commons: Commons, tmp_path: Path) -> None:
    with pytest.raises(ClipError, match="repeated"):
        build(commons, tmp_path, PIECE, PIECE)


def test_files_outside_wikimedia_are_not_downloaded() -> None:
    with WikimediaClient(transport=httpx.MockTransport(lambda r: httpx.Response(200))) as client:
        with pytest.raises(WikimediaError, match="evil.example"):
            client.download("https://evil.example/a.ogg")


def test_cli_needs_no_database(
    commons: Commons, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("S3_BUCKET", "")
    monkeypatch.setattr(cli, "WikimediaClient", commons.client)
    (tmp_path / "pieces.json").write_text(json.dumps([PIECE]), encoding="utf-8")
    args = ["build-clips", "--pieces", "pieces.json", "--clips", "clips", "--out", "deck.json"]

    assert cli.main([*args, "--deck", "clasica-wikimedia"]) == 0
    assert "1 clip(s)" in capsys.readouterr().out
    assert (tmp_path / "clips" / "-961275.mp3").is_file()

    (tmp_path / "pieces.json").write_text("[]", encoding="utf-8")
    assert cli.main([*args, "--deck", "clasica-wikimedia"]) == 1
    assert "Error (build-clips)" in capsys.readouterr().err
