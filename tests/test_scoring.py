import pytest

from heardle.game.scoring import points


@pytest.mark.parametrize(
    ("elapsed_s", "first", "expected"),
    [
        (0, False, 1000),
        (15, False, 100),
        (7.5, False, 550),
        (0, True, 1100),
        (15.01, True, 0),
    ],
)
def test_points(elapsed_s: float, first: bool, expected: int) -> None:
    assert points(elapsed_s, first=first) == expected


@pytest.mark.parametrize("elapsed_s", [-5.0, -0.1, float("nan"), float("inf"), float("-inf")])
@pytest.mark.parametrize("first", [False, True])
def test_invalid_elapsed_scores_zero(elapsed_s: float, first: bool) -> None:
    assert points(elapsed_s, first=first) == 0
