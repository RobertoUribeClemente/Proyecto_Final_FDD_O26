from conftest import make_song

from heardle.game.answers import is_correct


def test_exact() -> None:
    assert is_correct("Yonaguni", make_song("Yonaguni"))


def test_accents_and_case() -> None:
    assert is_correct("titi me pregunto", make_song("Tití Me Preguntó"))


def test_small_typo() -> None:
    assert is_correct("yonagni", make_song("Yonaguni"))


def test_wrong_song() -> None:
    assert not is_correct("Despacito", make_song("Yonaguni"))


def test_empty() -> None:
    assert not is_correct("   ", make_song("Yonaguni"))


def test_alias() -> None:
    assert is_correct("Ella baila sola", make_song("EBS", aliases=("Ella baila sola",)))


def test_alias_required() -> None:
    assert not is_correct("Ella baila sola", make_song("EBS"))


def test_short_title_rejects_near_match() -> None:
    assert not is_correct("Once", make_song("One"))
    assert not is_correct("One", make_song("Once"))


def test_short_title_exact() -> None:
    assert is_correct("one", make_song("One"))


def test_short_alias_rejects_near_match() -> None:
    assert not is_correct("Once", make_song("Una canción larga", aliases=("One",)))


def test_long_title_keeps_typo_tolerance() -> None:
    assert is_correct("yonaguny", make_song("Yonaguni"))
