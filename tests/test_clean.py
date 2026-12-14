import pytest
from pydantic import ValidationError

from heardle.game.answers import is_correct
from heardle.models import Song
from heardle.pipeline.clean import aliases, clean_title
from heardle.text import normalize


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Yonaguni", "Yonaguni"),
        ("Peaches (feat. Daniel Caesar & Giveon)", "Peaches"),
        ("Bohemian Rhapsody (Remastered 2011)", "Bohemian Rhapsody"),
        ("Despacito (Remix) [feat. Justin Bieber]", "Despacito (Remix)"),
        ("Hotel California - Live", "Hotel California"),
        ("Ella Baila Sola", "Ella Baila Sola"),
    ],
)
def test_clean_title_plan_examples(raw: str, expected: str) -> None:
    assert clean_title(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Song (with Someone)", "Song"),
        ("Song [ft. Guest]", "Song"),
        ("Song (Live at Estadio Azteca)", "Song"),
        ("Song - Single", "Song"),
        ("Song (2011 Remaster)", "Song"),
        ("Song (Live) (Remastered 2011)", "Song"),
        ("Song (Remix) (Remastered 2020) [feat. Artist] - Live", "Song (Remix)"),
        ("Song (feat. Artist) (Remix)", "Song (Remix)"),
        ("Tití Me Preguntó (Live)", "Tití Me Preguntó"),
        ("(Everything I Do) I Do It for You", "(Everything I Do) I Do It for You"),
        ("99 Luftballons (German Version)", "99 Luftballons (German Version)"),
        ("Spider-Man", "Spider-Man"),
    ],
)
def test_clean_title_suffixes_and_meaningful_parens(raw: str, expected: str) -> None:
    assert clean_title(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "Como La Flor (Remasterizado)",
        "Como La Flor [Remasterizado 2021]",
        "Como La Flor - 2021 Remasterizado",
        "Como La Flor (Versión remasterizada)",
        "Como La Flor (En Vivo)",
        "Como La Flor [En Vivo en Monterrey]",
        "Como La Flor - En Vivo desde Monterrey (México)",
        "Como La Flor (feat. Invitada / En Vivo) - Remasterizado",
    ],
)
def test_spanish_version_metadata_keeps_base_and_full_title(raw: str) -> None:
    assert clean_title(raw) == "Como La Flor"
    assert aliases(raw) == ["como la flor", normalize(raw)]


@pytest.mark.parametrize(
    "raw",
    [
        "En Vivo",
        "Canción (En Vivo por Ti)",
        "Canción (El Sonido Remasterizado de Ayer)",
    ],
)
def test_spanish_version_words_can_be_part_of_title(raw: str) -> None:
    assert clean_title(raw) == raw


def test_spanish_version_metadata_keeps_meaningful_group() -> None:
    assert clean_title("Canción (El Regreso / En Vivo)") == "Canción (El Regreso)"
    assert aliases("[En Vivo]") == []
    assert aliases("(Remasterizado 2021)") == []


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Movement I - Movement II - 2011 Remaster", "Movement I - Movement II"),
        ("Song - Live at Wembley / Second Song", "Song / Second Song"),
        ("Song (Remix - Club Edit)", "Song (Remix - Club Edit)"),
        ("Song (Love / Hate)", "Song (Love / Hate)"),
        ("Song - Part 2", "Song - Part 2"),
        ("(With a Little Help from My Friends) Reprise", "(With a Little Help from My Friends) Reprise"),
        ("Song (feat. DJ (UK))", "Song"),
        ("Song [feat. Artist)", "Song [feat. Artist)"),
        ("Song (Live) (Remix)", "Song (Remix)"),
        ("Song (Remix / 2011 Remaster)", "Song (Remix)"),
        ("Song (with Someone) (Remix)", "Song (Remix)"),
        ("Song - Live at Wembley (London)", "Song"),
        ("Song - 2011 Remaster (Abbey Road)", "Song"),
        ("Song (Remix) - Live at Wembley (London)", "Song (Remix)"),
        ("Movement I - Movement II (2011 Remaster)", "Movement I - Movement II"),
        ("(feat. Artist / Guest)", ""),
        ("(Live)", ""),
    ],
)
def test_clean_title_regression_cases(raw: str, expected: str) -> None:
    assert clean_title(raw) == expected


def test_aliases_include_normalized_and_original() -> None:
    assert aliases("Tití Me Preguntó") == ["titi me pregunto"]


@pytest.mark.parametrize("title", ["Don't Stop", "DON’T STOP", "Dont Stop"])
def test_aliases_include_base_title_from_soundtrack_credit(title: str) -> None:
    raw = f'{title} (From "Example Film" Soundtrack)'

    assert aliases(raw) == ["dont stop from example film soundtrack", "dont stop"]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Chala Head Chala (Opening D.B.Z. Versión Clásica)", "chala head chala"),
        ("Bailando (feat. Guest) [Spanish Version]", "bailando"),
    ],
)
def test_aliases_include_base_title_from_opening_or_bracketed_version(raw: str, expected: str) -> None:
    assert expected in aliases(raw)


def test_aliases_preserve_meaningful_opening_subtitle() -> None:
    assert aliases("Song (Opening Night)") == ["song opening night"]


@pytest.mark.parametrize(
    ("raw", "guess", "metadata"),
    [
        ("Despacito (Remix)", "Despacito", "Remix"),
        ("Mon Amour - Remix", "Mon Amour", "Remix"),
        ("La Bachata (Versión Mariachi)", "La Bachata", "Versión Mariachi"),
        ("Daddy Yankee - Gasolina", "Gasolina", None),
    ],
)
def test_game_accepts_cleaning_aliases(
    yonaguni: dict, raw: str, guess: str, metadata: str | None
) -> None:
    raw_result = dict(yonaguni["results"][0], trackName=raw)
    song = Song.from_lookup(raw_result, answer_title=clean_title(raw), aliases=aliases(raw))

    assert song.answer_title == raw
    assert is_correct(guess, song)
    if metadata is not None:
        assert not is_correct(metadata, song)


@pytest.mark.parametrize(
    "raw", ["Song - (Remix)", "Song - Club Remix (2020)", "Song (German Version)"]
)
def test_aliases_keep_base_title_without_standalone_version_label(raw: str) -> None:
    assert aliases(raw) == [normalize(raw), "song"]


def test_aliases_include_cleaned_and_original_without_removed_metadata_parts() -> None:
    result = aliases("Hotel California - Live")
    assert result == ["hotel california", "hotel california live"]


def test_aliases_do_not_split_removed_feat_metadata() -> None:
    result = aliases("Peaches (feat. Daniel Caesar / Giveon)")
    assert "peaches" in result
    assert "daniel caesar" not in result
    assert "giveon" not in result


def test_aliases_preserve_top_level_medley_titles() -> None:
    assert aliases("Song A / Song B") == ["song a song b", "song a", "song b"]
    assert aliases("Song - Live at Wembley / Second Song") == [
        "song second song",
        "song live at wembley second song",
        "song",
        "second song",
    ]


def test_aliases_no_standalone_from_nested_annotations_or_generic_qualifiers() -> None:
    club_aliases = aliases("Song (Remix - Club Edit)")
    assert club_aliases == ["song remix club edit", "song"]
    assert "club edit" not in club_aliases

    love_hate_aliases = aliases("Song (Love / Hate)")
    assert love_hate_aliases == ["song love hate"]
    assert "hate" not in love_hate_aliases

    part2_aliases = aliases("Song - Part 2")
    assert part2_aliases == ["song part 2"]
    assert "part 2" not in part2_aliases

    medley_part2_aliases = aliases("Song / Part 2")
    assert medley_part2_aliases == ["song part 2", "song"]
    assert "part 2" not in medley_part2_aliases


def test_aliases_unicode_compatibility_deduplication() -> None:
    result = aliases("𝐀 / A")
    assert result == ["a a", "a"]


def test_aliases_are_unique_deterministic_and_nonempty() -> None:
    first = aliases("Despacito (Remix) [feat. Justin Bieber]")
    second = aliases("Despacito (Remix) [feat. Justin Bieber]")
    assert first == second
    assert len(first) == len(set(first))
    assert all(alias and normalize(alias) == alias for alias in first)


@pytest.mark.parametrize("raw", ["!!!", "!!! - ???", "(Live)", "(feat. Artist / Guest)"])
def test_aliases_empty_when_no_guessable_title_remains(raw: str) -> None:
    assert aliases(raw) == []


def test_metadata_only_title_rejected_by_song_model(yonaguni: dict) -> None:
    for metadata_only in ("(Live)", "(feat. Artist / Guest)"):
        raw_result = dict(yonaguni["results"][0])
        raw_result["trackName"] = metadata_only
        with pytest.raises(ValidationError):
            Song.from_lookup(
                raw_result,
                answer_title=clean_title(metadata_only),
                aliases=aliases(metadata_only),
            )


def test_clean_and_aliases_compatible_with_song_model(yonaguni: dict) -> None:
    raw_result = dict(yonaguni["results"][0])
    raw_result["trackName"] = "Yonaguni (Remix) [feat. Someone] - Single"
    cleaned = clean_title(raw_result["trackName"])
    song_aliases = aliases(raw_result["trackName"])

    song = Song.from_lookup(raw_result, answer_title=cleaned, aliases=song_aliases)
    assert song.answer_title == "Yonaguni (Remix)"
    assert song.aliases == ("yonaguni remix", "yonaguni remix feat someone single", "yonaguni")
