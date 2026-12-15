import pytest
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


@pytest.mark.parametrize("guess", ["stayin alive", "Stayin' Alive", "STAYIN’ ALIVE"])
def test_frozen_soundtrack_title_accepts_base_title(guess: str) -> None:
    song = make_song(
        'Stayin\' Alive (From "Saturday Night Fever" Soundtrack)',
        aliases=("stayin alive from saturday night fever soundtrack",),
    )

    assert is_correct(guess, song)
    for wrong_guess in ("stayin", "alive", "saturday night fever", "dancing queen"):
        assert not is_correct(wrong_guess, song)


@pytest.mark.parametrize("guess", ["don't", "DON’T", "dont"])
def test_short_alias_accepts_apostrophe_variants_exactly(guess: str) -> None:
    song = make_song("Another Title", aliases=("Don’t",))

    assert is_correct(guess, song)
    assert not is_correct("don", song)


def test_meaningful_parenthetical_does_not_create_shorter_answer() -> None:
    song = make_song("Song (From the Heart)")

    assert not is_correct("song", song)


@pytest.mark.parametrize(
    "guess", ["Cha-La Head-Cha-La", "Chala Head Chala", "Cha La Head Cha La", "chala head chala"]
)
def test_frozen_opening_title_accepts_spelling_variants(guess: str) -> None:
    song = make_song(
        "Chala Head Chala (Opening D.B.Z. Versión Clásica)",
        aliases=("chala head chala opening d b z version clasica",),
    )

    assert is_correct(guess, song, threshold=100)
    for wrong_guess in ("chala", "chala head", "chala chala", "dancing queen", "opening d b z"):
        assert not is_correct(wrong_guess, song)


def test_frozen_bracketed_version_accepts_base_title() -> None:
    song = make_song("Bailando [Spanish Version]", aliases=("bailando spanish version",))

    assert is_correct("Bailando", song)
    assert not is_correct("Spanish Version", song)


def test_exact_spacing_variants_preserve_every_letter() -> None:
    song = make_song("APT.")

    assert is_correct("A.P.T.", song)
    assert is_correct("a p t", song)
    assert not is_correct("A.P.", song)


@pytest.mark.parametrize(
    ("title", "incomplete"),
    [("Shake It Off", "shake off"), ("I Want It That Way", "i want it that"),
     ("Rolling in the Deep", "rolling the deep")],
)
def test_fuzzy_matching_rejects_omitted_words(title: str, incomplete: str) -> None:
    assert not is_correct(incomplete, make_song(title))


def test_fuzzy_matching_keeps_explicit_short_aliases() -> None:
    assert is_correct("shake off", make_song("Shake It Off", aliases=("shake off",)))


def test_legacy_apostrophe_alias_cannot_hide_omitted_word() -> None:
    song = make_song("I Don't Wanna Wait", aliases=("i don t wanna wait",))

    assert is_correct("i dont wanna wait", song)
    assert not is_correct("dont wanna wait", song)


def test_a_different_number_is_a_different_piece():
    song = make_song("Sinfonía n.º 40")
    assert is_correct("sinfonia no. 40", song)
    assert not is_correct("sinfonia n.º 5", song)
    assert not is_correct("sinfonia n.º 41", song)


def test_typos_are_still_accepted_in_titles_with_numbers():
    assert is_correct("99 luftbalons", make_song("99 Luftballons"))
