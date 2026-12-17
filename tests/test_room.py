import random
from dataclasses import fields

import pytest
from conftest import make_song

from heardle.game.room import (
    DeckExhausted,
    GameAlreadyStarted,
    GameEnd,
    NotEnoughPlayers,
    Room,
    RoomFull,
    RoundEnd,
    RoundStart,
)
from heardle.models import Song

TITLES = ["Yonaguni", "Tití Me Preguntó", "Despacito", "Pepas", "La Bachata", "Ella Baila Sola"]


def fake_deck() -> list[Song]:
    """The 6-song fake deck used until Natalia's pipeline is ready."""
    return [make_song(title, track_id=i) for i, title in enumerate(TITLES, start=1)]


def room_with(players: tuple[str, ...] | list[str], seed: int = 0, **kwargs: float) -> Room:
    room = Room("ABCD", fake_deck(), random.Random(seed), **kwargs)
    for player in players:
        room.join(player, now=0.0)
    return room


def started(players: tuple[str, ...] = ("ana", "beto"), **kwargs: float) -> tuple[Room, RoundStart]:
    room = room_with(players, **kwargs)
    return room, room.start(now=100.0)


def title(room: Room) -> str:
    """Peek at the current song through the audio lookup, as the server would."""
    song = room.song_for_token(room.round_token or "")
    assert song is not None
    return song.answer_title


# --- Lobby ---------------------------------------------------------------


def test_needs_two_players() -> None:
    room = room_with(["ana"])
    with pytest.raises(NotEnoughPlayers):
        room.start(now=0.0)


def test_full_room_scores_five_rounds() -> None:
    players = [f"p{i}" for i in range(15)]
    room = room_with(players)
    with pytest.raises(RoomFull):
        room.join("extra", now=0.0)
    start = room.start(now=0.0)

    expected = {name: 1000 - 60 * i + (100 if i == 0 else 0)
                for i, name in enumerate(players)}
    for number in range(1, 6):
        assert start.round == number
        assert start.duration == 15.0
        answer = title(room)
        for i, name in enumerate(players):
            assert room.tick(start.starts_at + i) is None
            guess = room.guess(name, answer, now=start.starts_at + i)
            assert guess.correct and guess.points == expected[name]
        end = room.tick(start.starts_at + 14)
        assert isinstance(end, RoundEnd)
        assert end.results == expected
        if number < 5:
            start = room.next_round(start.starts_at + 20)

    final = room.tick(start.starts_at + 14)
    assert isinstance(final, GameEnd)
    assert final.scores == {name: 5 * points for name, points in expected.items()}


def test_join_after_start_rejected() -> None:
    room, _ = started()
    with pytest.raises(GameAlreadyStarted):
        room.join("caro", now=101.0)


def test_deck_smaller_than_rounds_rejected() -> None:
    with pytest.raises(ValueError):
        Room("ABCD", fake_deck()[:4], random.Random(0), rounds=5)


# --- Anti-cheat ------------------------------------------------------------


def test_round_start_has_no_song_data() -> None:
    _, start = started()
    names = {f.name for f in fields(start)}
    assert names == {"round", "round_token", "starts_at", "duration"}


def test_round_token_does_not_come_from_the_seeded_rng() -> None:
    # Same seed -> same songs, but tokens must still be unpredictable.
    _, first = started()
    _, second = started()
    assert first.round_token != second.round_token


def test_token_only_valid_during_its_round() -> None:
    room, start = started()
    assert room.song_for_token(start.round_token) is not None
    assert room.song_for_token("not-a-token") is None
    room.tick(now=115.0)  # round over
    assert room.song_for_token(start.round_token) is None


# --- Rounds and points ------------------------------------------------------


def test_round_ends_when_all_correct() -> None:
    room, _ = started()
    answer = title(room)
    assert room.guess("ana", answer, now=101.0).correct
    assert room.tick(now=101.5) is None  # beto still guessing
    assert room.guess("beto", answer, now=102.0).correct
    end = room.tick(now=102.0)
    assert isinstance(end, RoundEnd)
    assert end.round == 1


def test_round_ends_at_15s() -> None:
    room, _ = started()
    assert room.tick(now=114.9) is None
    assert isinstance(room.tick(now=115.0), RoundEnd)


def test_late_guess_rejected() -> None:
    room, _ = started()
    result = room.guess("ana", title(room), now=115.5)
    assert not result.correct
    assert result.points == 0


def test_wrong_guess_scores_nothing_and_can_retry() -> None:
    room, _ = started()
    assert room.guess("ana", "no es esta", now=101.0).points == 0
    assert room.guess("ana", title(room), now=101.0).correct


def test_no_double_points() -> None:
    room, _ = started()
    answer = title(room)
    first = room.guess("ana", answer, now=100.0)
    again = room.guess("ana", answer, now=101.0)
    assert first.points == 1100
    assert again.points == 0
    room.guess("beto", answer, now=115.0)
    end = room.tick(now=115.0)
    assert isinstance(end, RoundEnd)
    assert end.results["ana"] == 1100


def test_first_gets_bonus() -> None:
    room, _ = started()
    answer = title(room)
    assert room.guess("ana", answer, now=100.0).points == 1100
    assert room.guess("beto", answer, now=100.0).points == 1000  # same time, not first


def test_round_end_reveals_song_and_results() -> None:
    room, _ = started()
    answer = title(room)
    room.guess("ana", answer, now=107.5)
    end = room.tick(now=115.0)
    assert isinstance(end, RoundEnd)
    assert end.song.answer_title == answer
    assert end.results == {"ana": 650, "beto": 0}  # 550 + first bonus


def test_five_rounds_then_game_end() -> None:
    room, _ = started()
    for n in range(1, 6):
        end = room.tick(now=100.0 + 20 * n)
        assert isinstance(end, RoundEnd) and end.round == n
        if n < 5:
            room.next_round(now=105.0 + 20 * n)
    game_end = room.tick(now=300.0)
    assert isinstance(game_end, GameEnd)
    assert room.tick(now=301.0) is None  # only once


def test_next_round_only_between_rounds() -> None:
    room, _ = started()
    with pytest.raises(RuntimeError):
        room.next_round(now=101.0)  # round 1 still running


def test_no_repeated_songs() -> None:
    room, start = started()
    seen = []
    for n in range(5):
        seen.append(room.song_for_token(room.round_token or ""))
        end = room.tick(now=1000.0 * (n + 1))
        assert isinstance(end, RoundEnd)
        if n < 4:
            room.next_round(now=1000.0 * (n + 1) + 5)
    assert len({song.track_id for song in seen if song}) == 5


def test_scores_add_up_across_rounds() -> None:
    room, _ = started()
    room.guess("ana", title(room), now=100.0)  # 1100
    room.tick(now=115.0)
    room.next_round(now=120.0)
    room.guess("ana", title(room), now=135.0)  # 100 + 100 bonus
    room.tick(now=135.0)
    assert room.scores == {"ana": 1300, "beto": 0}


# --- Audio failures ------------------------------------------------------------


def test_skip_song_swaps_song_and_token() -> None:
    room, start = started()
    old_song = room.song_for_token(start.round_token)
    skipped = room.skip_song(now=101.0)
    assert skipped.round == start.round
    assert skipped.round_token != start.round_token
    assert room.song_for_token(start.round_token) is None
    assert room.song_for_token(skipped.round_token) != old_song
    assert room.tick(now=115.5) is None  # timer restarted at 101
    assert isinstance(room.tick(now=116.0), RoundEnd)


def test_skip_song_fails_when_deck_runs_out() -> None:
    room, _ = started()  # 6 songs, 1 used
    for _ in range(5):
        room.skip_song(now=101.0)
    with pytest.raises(DeckExhausted):
        room.skip_song(now=102.0)


def test_game_ends_early_when_skips_use_up_the_deck() -> None:
    room, _ = started()  # 6 songs for 5 rounds: one spare
    room.skip_song(now=101.0)  # uses the spare...
    room.skip_song(now=101.0)  # ...and the song meant for round 5
    for n in range(1, 4):
        assert isinstance(room.tick(now=100.0 + 20 * n), RoundEnd)
        room.next_round(now=105.0 + 20 * n)
    assert isinstance(room.tick(now=180.0), RoundEnd)  # round 4, deck now empty
    with pytest.raises(DeckExhausted):
        room.next_round(now=185.0)
    assert isinstance(room.tick(now=185.0), GameEnd)  # instead of hanging in the reveal


# --- Disconnections ---------------------------------------------------------------


def test_reconnect_within_30s_keeps_score() -> None:
    room, _ = started()
    room.guess("ana", title(room), now=100.0)
    room.disconnect("ana", now=105.0)
    assert room.reconnect("ana", now=135.0)
    assert room.scores["ana"] == 1100


def test_disconnected_player_does_not_block_round_end() -> None:
    room, _ = started(["ana", "beto", "caro"])
    room.disconnect("caro", now=101.0)
    answer = title(room)
    room.guess("ana", answer, now=102.0)
    room.guess("beto", answer, now=102.0)
    assert isinstance(room.tick(now=102.0), RoundEnd)


def test_leaves_after_30s_and_game_ends_below_two() -> None:
    room, _ = started()
    room.disconnect("beto", now=101.0)
    assert isinstance(room.tick(now=115.0), RoundEnd)
    assert room.tick(now=131.0) is None  # exactly 30 s: still has a seat
    end = room.tick(now=131.1)
    assert isinstance(end, GameEnd)
    assert end.scores == {"ana": 0}
    assert not room.reconnect("beto", now=131.2)


def test_reconnect_too_late_fails_even_without_tick() -> None:
    room, _ = started(["ana", "beto", "caro"])
    room.disconnect("caro", now=101.0)
    assert not room.reconnect("caro", now=140.0)


def test_disconnect_in_lobby_frees_the_seat() -> None:
    room = room_with(["ana", "beto", "caro", "dani"])
    room.disconnect("dani", now=1.0)
    room.join("eli", now=2.0)
    assert set(room.scores) == {"ana", "beto", "caro", "eli"}


def test_schedule_round_moves_the_start_once_audio_is_ready():
    room, first = started()  # at 100.0
    scheduled = room.schedule_round(108.0)
    assert (scheduled.round, scheduled.round_token) == (first.round, first.round_token)
    assert scheduled.starts_at == 108.0
    assert room.guess("ana", title(room), 107.9).correct is False  # not started yet
    assert room.tick(115.0) is None  # 15 s after start(), but only 7 s of round
    assert room.guess("ana", title(room), 108.0).points == 1100
    assert isinstance(room.tick(123.0), RoundEnd)


def test_schedule_round_needs_a_round_in_progress():
    with pytest.raises(RuntimeError):
        room_with(["ana", "beto"]).schedule_round(1.0)
