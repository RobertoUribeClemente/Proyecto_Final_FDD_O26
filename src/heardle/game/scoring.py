"""Points for a correct answer, based on how fast it came."""

ROUND_SECONDS = 15.0
MAX_POINTS = 1000
MIN_POINTS = 100
FIRST_BONUS = 100


def points(elapsed_s: float, first: bool) -> int:
    """Linear drop from 1000 (second 0) to 100 (second 15), +100 for the first.

    An answer after the round ended (elapsed_s > 15) scores 0, bonus included.
    """
    if elapsed_s > ROUND_SECONDS:
        return 0
    base = round(MAX_POINTS - (MAX_POINTS - MIN_POINTS) * elapsed_s / ROUND_SECONDS)
    return base + (FIRST_BONUS if first else 0)
