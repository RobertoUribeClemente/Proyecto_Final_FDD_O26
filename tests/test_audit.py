from unittest.mock import Mock

import pytest
from psycopg import Connection, OperationalError
from pydantic import ValidationError

from conftest import make_song
from harness.audit import auditoria_mazo
from heardle.db import repo
from heardle.models import Song

DECK = "mazo-demo"


@pytest.fixture
def conn() -> Mock:
    return Mock(spec=Connection)


@pytest.fixture
def get_deck(monkeypatch: pytest.MonkeyPatch) -> Mock:
    load = Mock(spec=repo.get_deck)
    monkeypatch.setattr(repo, "get_deck", load)
    return load


def test_auditoria_acepta_mazo_valido(conn: Mock, get_deck: Mock) -> None:
    get_deck.return_value = [make_song("Primera", 1), make_song("Segunda", 2)]

    assert auditoria_mazo(conn, DECK) is True
    get_deck.assert_called_once_with(conn, DECK)


def test_auditoria_rechaza_mazo_vacio_o_ausente(
    conn: Mock, get_deck: Mock, caplog: pytest.LogCaptureFixture
) -> None:
    get_deck.return_value = []

    assert auditoria_mazo(conn, DECK) is False
    assert DECK in caplog.text
    assert "no existe o está vacío" in caplog.text


def test_auditoria_rechaza_track_id_repetido(
    conn: Mock, get_deck: Mock, caplog: pytest.LogCaptureFixture
) -> None:
    get_deck.return_value = [make_song("Primera", 42), make_song("Segunda", 42)]

    assert auditoria_mazo(conn, DECK) is False
    assert DECK in caplog.text
    assert "track_id 42" in caplog.text


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("preview_url", "http://audio-ssl.itunes.apple.com/x.m4a"),
        ("answer_title", "  "),
        ("answer_title", "!!!"),
        ("artist_name", ""),
    ],
)
def test_auditoria_revalida_las_canciones(
    conn: Mock, get_deck: Mock, caplog: pytest.LogCaptureFixture, field: str, value: str
) -> None:
    invalid = make_song("Segunda", 2).model_copy(update={field: value})
    get_deck.return_value = [make_song("Primera", 1), invalid]

    assert auditoria_mazo(conn, DECK) is False
    assert DECK in caplog.text
    assert "posición 2" in caplog.text
    assert field in caplog.text


def test_auditoria_reporta_validacion_fallida_en_el_repo(
    conn: Mock, get_deck: Mock, caplog: pytest.LogCaptureFixture
) -> None:
    with pytest.raises(ValidationError) as error:
        Song.model_validate({**dict(make_song("Primera")), "answer_title": ""})
    get_deck.side_effect = error.value

    assert auditoria_mazo(conn, DECK) is False
    assert DECK in caplog.text
    assert "answer_title" in caplog.text


def test_auditoria_reporta_error_de_lectura(
    conn: Mock, get_deck: Mock, caplog: pytest.LogCaptureFixture
) -> None:
    get_deck.side_effect = OperationalError("connection closed")

    assert auditoria_mazo(conn, DECK) is False
    assert DECK in caplog.text
    assert "connection closed" in caplog.text
