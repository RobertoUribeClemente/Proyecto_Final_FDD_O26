from heardle.text import normalize


def test_normalize():
    assert normalize("Tití Me Preguntó") == "titi me pregunto"
    assert normalize("  ¡Hola, Mundo!  ") == "hola mundo"


def test_normalize_collapses_inner_spaces_and_punctuation():
    assert normalize("Despacito (Remix) - Live") == "despacito remix live"
    assert normalize("Ñañaña   ¿qué?") == "nanana que"


def test_normalize_empty():
    assert normalize("   ") == ""
    assert normalize("!!!") == ""
