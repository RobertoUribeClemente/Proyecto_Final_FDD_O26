"""Songs already played go to the end of the next games."""

import random

from conftest import make_song
from heardle.game.history import SongHistory
from heardle.game.room import Room

ROUNDS = 5


def deck_of(size: int) -> list:
    return [make_song(f"Cancion {i}", track_id=i + 1) for i in range(size)]


def play_games(size: int, games: int, seed: int = 0) -> list[set[int]]:
    """Track ids of each game, played one after another on the same server."""
    history, played = SongHistory(), []
    for game in range(games):
        room = Room("ABCD", deck_of(size), random.Random(seed * 1000 + game), rounds=ROUNDS)
        room.join("ana", 0.0)
        room.join("beto", 0.0)
        start = room.start(0.0, history.rank())
        history.add(room.upcoming)
        ids = {room.song_for_token(start.round_token).track_id}
        now = 0.0
        while len(ids) < ROUNDS:
            now += 1000
            room.tick(now)
            ids.add(room.song_for_token(room.next_round(now).round_token).track_id)
        played.append(ids)
    return played


def test_no_song_repeats_until_the_whole_deck_has_been_played() -> None:
    for seed in range(20):
        games = play_games(30, 6, seed)
        assert len(set().union(*games)) == 30


def test_after_the_whole_deck_the_latest_songs_wait() -> None:
    for seed in range(20):
        games = play_games(30, 7, seed)
        assert not games[6] & (games[5] | games[4])


def test_the_second_lap_mixes_songs_of_different_games() -> None:
    """Otherwise game 7 would be game 1 again, and whoever was there would know it."""
    assert any(g[6] not in g[:6] for g in (play_games(30, 7, seed) for seed in range(20)))


def test_a_deck_that_does_not_divide_evenly_uses_its_last_new_songs_first() -> None:
    for seed in range(20):
        games = play_games(13, 3, seed)
        assert len(set().union(*games)) == 13


def test_a_small_deck_can_still_be_played() -> None:
    assert [len(game) for game in play_games(5, 3)] == [5, 5, 5]


def test_without_history_the_order_is_the_shuffled_one() -> None:
    room = Room("ABCD", deck_of(10), random.Random(1), rounds=ROUNDS)
    assert len({song.track_id for song in room.upcoming}) == ROUNDS
