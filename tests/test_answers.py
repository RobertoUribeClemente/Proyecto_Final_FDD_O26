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
    assert is_correct("despacito remix", make_song("Despacito (Remix)", aliases=("despacito remix",)))
