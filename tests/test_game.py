"""Тесты игровой логики «Кто шпион? Dota 2 edition» (без сети)."""

from __future__ import annotations

import json
import os
import random
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from collections import Counter  # noqa: E402

from game import (  # noqa: E402
    CODENAMES_ASSASSIN_CARDS,
    CODENAMES_CLUE_MAX_LEN,
    CODENAMES_CLUE_SECONDS,
    CODENAMES_FIRST_CARDS,
    CODENAMES_GRID,
    CODENAMES_GUESS_SECONDS,
    CODENAMES_MAX_NUMBER,
    CODENAMES_NEUTRAL_CARDS,
    CODENAMES_POINTS_WIN,
    CODENAMES_SECOND_CARDS,
    CROC_CLUE_MAX_LEN,
    CROC_CLUE_SECONDS,
    CROC_DRAW_COLORS,
    CROC_DRAW_H,
    CROC_DRAW_MAX_POINTS,
    CROC_DRAW_MAX_POINTS_PER_REQUEST,
    CROC_DRAW_MAX_STROKES,
    CROC_DRAW_MAX_WIDTH,
    CROC_DRAW_MIN_WIDTH,
    CROC_DRAW_W,
    CROC_GUESS_MAX_LEN,
    CROC_PHASES,
    CROC_POINTS_EXPLAINER,
    CROC_POINTS_GUESSER,
    CROC_REVEAL_SECONDS,
    CROC_WORDS_PER_GAME,
    FACT_GUESS_SECONDS,
    FACT_MAX_LEN,
    FACT_REVEAL_SECONDS,
    FACT_WRITE_SECONDS,
    GUESS_SECONDS,
    JUDGE_SECONDS,
    MIN_PLAYERS,
    MODES,
    NAME_MAX,
    QUIZ_OPTIONS,
    QUIZ_POINTS_CORRECT,
    QUIZ_POINTS_SPEED,
    QUIZ_QUESTION_SECONDS,
    QUIZ_QUESTIONS,
    QUIZ_REVEAL_SECONDS,
    ROUND_CHOICES,
    SPY_FIRST_SPEAKER_WEIGHT,
    USED_THEMES_ENV,
    VOTING_SECONDS,
    WHOAMI_GUESS_SECONDS,
    WHOAMI_MAX_LEN,
    WHOAMI_POINTS_GUESSER,
    WHOAMI_POINTS_OTHERS,
    WHOAMI_SUBMIT_SECONDS,
    WHOAMI_VOTE_SECONDS,
    GameError,
    GameStore,
    Player,
    Room,
    default_used_file,
)
from themes import CATEGORIES, THEMES  # noqa: E402

from crocodile import (  # noqa: E402
    CROCODILE_BY_ID,
    CROCODILE_CATEGORIES,
    CROCODILE_DIFFICULTIES,
    CROCODILE_WORDS,
    clue_violates,
    is_correct_guess,
    normalize_answer,
    public_word,
)

from codenames import (  # noqa: E402
    CODENAMES_WORDS,
    clue_matches_word,
    clue_violates_board,
)


WRONG_GUESS = "Заведомо неверная догадка"

TEST_THEMES = [
    {"id": f"t{i}", "name": f"Тема {i}", "desc": f"Описание темы {i}.", "category": "test"}
    for i in range(1, 9)
]


class Clock:
    def __init__(self) -> None:
        self.t = 1_700_000_000.0

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class ScriptedRng:
    """Управляемый rng: тема по индексу, шпион по индексу, random() для первого спрашивающего."""

    def __init__(self, theme_index: int = 0, spy_index: int = -1, random_value: float = 0.0) -> None:
        self.theme_index = theme_index
        self.spy_index = spy_index
        self.random_value = random_value
        self.random_calls = 0

    def choice(self, seq):
        seq = list(seq)
        if seq and isinstance(seq[0], dict) and "name" in seq[0]:
            return seq[self.theme_index % len(seq)]
        return seq[self.spy_index % len(seq)]

    def shuffle(self, seq) -> None:
        pass

    def random(self) -> float:
        self.random_calls += 1
        return self.random_value


def make_store(seed: int = 1234, *, themes=None, rng=None, persist: bool = False,
               used_file=None) -> tuple[GameStore, Clock]:
    clock = Clock()
    if rng is None:
        rng = random.Random(seed)
    store = GameStore(
        themes=TEST_THEMES if themes is None else themes,
        rng=rng,
        now_func=clock,
        persist=persist,
        used_file=used_file,
    )
    return store, clock


def make_room(store: GameStore, count: int = 3, prefix: str = "P") -> tuple[str, list[dict]]:
    host = store.create_room(f"{prefix}0")
    code = host["code"]
    players = [{"id": host["player_id"], "token": host["token"], "name": f"{prefix}0", "state": host["state"]}]
    for i in range(1, count):
        joined = store.join_room(code, f"{prefix}{i}")
        players.append({"id": joined["player_id"], "token": joined["token"], "name": f"{prefix}{i}", "state": joined["state"]})
    return code, players


def finish_round_civilians_win(store: GameStore, code: str, players: list[dict], wrong_guess: str | None = None) -> dict:
    """Все мирные голосуют за шпиона, шпион — за мирного, затем шпион ошибается с темой."""
    room = store._rooms[code]
    if room.phase == "lobby":
        store.start_round(code, players[0]["id"], players[0]["token"])
    if room.phase == "playing":
        store.begin_voting(code, players[0]["id"], players[0]["token"])
    spy = next(p for p in players if p["id"] == room.spy_id)
    civs = [p for p in players if p["id"] != room.spy_id]
    for civ in civs:
        store.cast_vote(code, civ["id"], civ["token"], spy["id"])
    store.cast_vote(code, spy["id"], spy["token"], civs[0]["id"])
    st = store.get_state(code, players[0]["id"], players[0]["token"])
    if st["phase"] != "spy_guess":
        raise AssertionError(f"Ожидалась фаза spy_guess, а сейчас {st['phase']}")
    if wrong_guess is None:
        wrong_guess = WRONG_GUESS
    st = store.guess_theme(code, spy["id"], spy["token"], wrong_guess)
    if st["phase"] == "judging":
        # Мирные судят догадку: первый же «не угадал» (или большинство) решает исход.
        for civ in civs:
            cur = store._rooms[code]
            if cur.phase != "judging":
                break
            if cur.player(civ["id"]) is None:
                continue
            st = store.judge_guess(code, civ["id"], civ["token"], False)
    return st


class AuthPayloadTests(unittest.TestCase):
    def test_create_room(self) -> None:
        store, _ = make_store()
        res = store.create_room("  Invoker  ")
        self.assertEqual(len(res["code"]), 4)
        self.assertTrue(res["code"].isalpha())
        self.assertEqual(res["player_id"], res["state"]["you"]["id"])
        self.assertEqual(res["state"]["phase"], "lobby")
        self.assertEqual(res["state"]["you"]["name"], "Invoker")
        self.assertTrue(res["state"]["you"]["is_host"])
        self.assertEqual(res["state"]["host_id"], res["player_id"])
        self.assertEqual(res["state"]["round_number"], 0)
        self.assertEqual(res["state"]["min_players"], MIN_PLAYERS)
        self.assertEqual(res["state"]["settings"]["round_choices"], list(ROUND_CHOICES))
        self.assertEqual(len(res["state"]["players"]), 1)
        self.assertEqual(res["state"]["themes_total"], len(TEST_THEMES))
        self.assertEqual(res["state"]["themes_left"], len(TEST_THEMES))

    def test_codes_are_unique(self) -> None:
        store, _ = make_store()
        codes = {store.create_room(f"Host{i}")["code"] for i in range(40)}
        self.assertEqual(len(codes), 40)

    def test_name_validation(self) -> None:
        store, _ = make_store()
        for bad in ("", "   ", "\x00\x01\n", None, 123, ["x"]):
            with self.assertRaises(GameError) as ctx:
                store.create_room(bad)
            self.assertEqual(ctx.exception.code, "bad_request")
        with self.assertRaises(GameError):
            store.create_room("x" * (NAME_MAX + 1))

    def test_name_cleanup(self) -> None:
        store, _ = make_store()
        res = store.create_room("  \tPudge\x00   King\n ")
        self.assertEqual(res["state"]["you"]["name"], "Pudge King")
        self.assertEqual(store.create_room("x" * NAME_MAX)["state"]["you"]["name"], "x" * NAME_MAX)

    def test_join_room(self) -> None:
        store, _ = make_store()
        host = store.create_room("Host")
        joined = store.join_room(host["code"].lower(), "Guest")
        self.assertEqual(joined["code"], host["code"])
        self.assertNotEqual(joined["player_id"], host["player_id"])
        self.assertFalse(joined["state"]["you"]["is_host"])
        self.assertEqual(len(joined["state"]["players"]), 2)
        self.assertEqual(joined["state"]["you"]["name"], "Guest")

    def test_join_name_taken_case_insensitive(self) -> None:
        store, _ = make_store()
        host = store.create_room("Host")
        with self.assertRaises(GameError) as ctx:
            store.join_room(host["code"], "  hOsT ")
        self.assertEqual(ctx.exception.code, "name_taken")

    def test_join_unknown_room(self) -> None:
        store, _ = make_store()
        for bad in ("ZZZZ", "abc", "", None, 42):
            with self.assertRaises(GameError) as ctx:
                store.join_room(bad, "Guest")
            self.assertIn(ctx.exception.code, ("room_not_found", "bad_request"))

    def test_room_full(self) -> None:
        store, _ = make_store()
        code, players = make_room(store, 12)
        with self.assertRaises(GameError) as ctx:
            store.join_room(code, "Extra")
        self.assertEqual(ctx.exception.code, "full")

    def test_auth_failures(self) -> None:
        store, _ = make_store()
        code, players = make_room(store, 2)
        with self.assertRaises(GameError) as ctx:
            store.get_state(code, players[0]["id"], "wrong-token")
        self.assertEqual(ctx.exception.status, 403)
        self.assertEqual(ctx.exception.code, "session_lost")
        with self.assertRaises(GameError):
            store.get_state(code, "no-such-player", players[0]["token"])


class LobbyTests(unittest.TestCase):
    def test_settings(self) -> None:
        store, _ = make_store()
        code, players = make_room(store, 2)
        host, guest = players
        st = store.update_settings(code, host["id"], host["token"], 180)
        self.assertEqual(st["settings"]["round_seconds"], 180)
        self.assertEqual(st["you"]["id"], host["id"])
        for value in (300, 480):
            self.assertEqual(store.update_settings(code, host["id"], host["token"], str(value))["settings"]["round_seconds"], value)
        for bad in (1, 60, 0, -180, "abc", None, True, False, 180.5, [180]):
            with self.assertRaises(GameError) as ctx:
                store.update_settings(code, host["id"], host["token"], bad)
            self.assertEqual(ctx.exception.code, "bad_request")
        with self.assertRaises(GameError) as ctx:
            store.update_settings(code, guest["id"], guest["token"], 180)
        self.assertEqual(ctx.exception.status, 403)
        self.assertEqual(ctx.exception.code, "forbidden")

    def test_settings_not_allowed_in_round(self) -> None:
        store, _ = make_store()
        code, players = make_room(store, 3)
        store.start_round(code, players[0]["id"], players[0]["token"])
        with self.assertRaises(GameError) as ctx:
            store.update_settings(code, players[0]["id"], players[0]["token"], 180)
        self.assertEqual(ctx.exception.code, "conflict")

    def test_start_requires_host_and_players(self) -> None:
        store, _ = make_store()
        code, players = make_room(store, 2)
        with self.assertRaises(GameError) as ctx:
            store.start_round(code, players[0]["id"], players[0]["token"])
        self.assertEqual(ctx.exception.code, "not_enough_players")
        third = store.join_room(code, "Third")
        self.assertEqual(len(third["state"]["players"]), 3)
        with self.assertRaises(GameError) as ctx:
            store.start_round(code, players[1]["id"], players[1]["token"])
        self.assertEqual(ctx.exception.code, "forbidden")

    def test_join_blocked_mid_round(self) -> None:
        store, _ = make_store()
        code, players = make_room(store, 3)
        store.start_round(code, players[0]["id"], players[0]["token"])
        with self.assertRaises(GameError) as ctx:
            store.join_room(code, "Late")
        self.assertEqual(ctx.exception.code, "conflict")


class RoundTests(unittest.TestCase):
    def _started(self, count: int = 4, rng=None, themes=None):
        store, clock = make_store(
            themes=themes or TEST_THEMES,
            rng=rng or ScriptedRng(spy_index=-1, random_value=0.0),
        )
        code, players = make_room(store, count)
        store.start_round(code, players[0]["id"], players[0]["token"])
        return store, clock, code, players

    def test_round_setup_and_roles(self) -> None:
        store, clock, code, players = self._started(5)
        room = store._rooms[code]
        self.assertEqual(room.phase, "playing")
        self.assertEqual(room.round_number, 1)
        self.assertEqual(len(room.order), 5)
        self.assertEqual(set(room.order), {p["id"] for p in players})
        self.assertIn(room.spy_id, room.order)
        self.assertEqual(sum(1 for p in room.players if p.id == room.spy_id), 1)
        self.assertEqual(room.theme["id"], TEST_THEMES[0]["id"])
        self.assertEqual(room.spy_id, players[-1]["id"])
        self.assertIn(room.theme["id"], store.used_theme_ids())
        self.assertEqual(store.themes_left(room), len(TEST_THEMES) - 1)

        for p in players:
            st = store.get_state(code, p["id"], p["token"])
            self.assertEqual(st["phase"], "playing")
            self.assertIsNone(st["spy_id"])
            self.assertIsNone(st["spy_name"])
            self.assertIsNone(st["theme"])
            self.assertEqual(st["votes"], [])
            self.assertIsNone(st["winner"])
            self.assertEqual(st["themes_left"], len(TEST_THEMES) - 1)
            if p["id"] == room.spy_id:
                self.assertEqual(st["you"]["role"], "spy")
                self.assertIsNone(st["you"]["theme"])
            else:
                self.assertEqual(st["you"]["role"], "civilian")
                self.assertEqual(st["you"]["theme"]["id"], room.theme["id"])
                self.assertEqual(st["you"]["theme"]["name"], room.theme["name"])
                self.assertTrue(st["you"]["theme"]["desc"])
            self.assertEqual(st["turn"]["asker_id"], room.order[0])
            self.assertEqual(st["turn"]["asker_name"], room.player(room.order[0]).name)
            self.assertGreater(st["phase_remaining_ms"], 0)
            self.assertLessEqual(st["phase_remaining_ms"], 300_000)

    def test_round_state_does_not_leak_theme_to_spy_or_public(self) -> None:
        store, clock, code, players = self._started(4)
        room = store._rooms[code]
        spy = next(p for p in players if p["id"] == room.spy_id)
        st = store.get_state(code, spy["id"], spy["token"])
        self.assertIsNone(st["theme"])
        self.assertIsNone(st["spy_id"])
        self.assertIsNone(st["spy_name"])
        self.assertEqual(st["you"]["role"], "spy")
        self.assertIsNone(st["you"]["theme"])
        self.assertNotIn(room.theme["name"], str(st["players"]))
        self.assertNotIn(room.theme["name"], str(st["you"]))
        self.assertNotIn("location", st)
        self.assertNotIn("location", st["you"])

    def test_spy_can_be_first_speaker_but_rarer(self) -> None:
        # 3 игрока: веса [1, 1, 0.75], сумма 2.75; шпион — последний (индекс 2).
        self.assertAlmostEqual(SPY_FIRST_SPEAKER_WEIGHT, 0.75)
        store_spy_first, _ = make_store(
            rng=ScriptedRng(spy_index=-1, random_value=0.8),  # roll = 2.2 > 2.0
        )
        code, players = make_room(store_spy_first, 3)
        store_spy_first.start_round(code, players[0]["id"], players[0]["token"])
        room = store_spy_first._rooms[code]
        self.assertEqual(room.order[0], room.spy_id)
        self.assertEqual(room.order[0], players[-1]["id"])

        # Чуть ниже границы (roll = 1.98 < 2.0) первым становится мирный.
        store_civ_first, _ = make_store(
            rng=ScriptedRng(spy_index=-1, random_value=0.72),
        )
        code2, players2 = make_room(store_civ_first, 3)
        store_civ_first.start_round(code2, players2[0]["id"], players2[0]["token"])
        room2 = store_civ_first._rooms[code2]
        self.assertNotEqual(room2.order[0], room2.spy_id)
        self.assertEqual(room2.order[0], players2[1]["id"])

    def test_first_speaker_weight_statistics(self) -> None:
        store = GameStore(themes=TEST_THEMES, rng=random.Random(2024), persist=False)
        room = Room(code="TEST")
        room.players = [
            Player(id="a", name="A", token="ta"),
            Player(id="b", name="B", token="tb"),
            Player(id="c", name="C", token="tc"),
        ]
        trials = 20_000
        counts = {"a": 0, "b": 0, "c": 0}
        for _ in range(trials):
            order = store._build_order_locked(room, "c")
            counts[order[0]] += 1
        expected = SPY_FIRST_SPEAKER_WEIGHT / (2 + SPY_FIRST_SPEAKER_WEIGHT)
        self.assertGreater(counts["c"], 0, "шпион должен иметь шанс говорить первым")
        self.assertLess(counts["c"], counts["a"])
        self.assertLess(counts["c"], counts["b"])
        self.assertAlmostEqual(counts["c"] / trials, expected, delta=0.015)
        self.assertAlmostEqual(counts["a"] / trials, (1 - expected) / 2, delta=0.015)
        self.assertAlmostEqual(counts["b"] / trials, (1 - expected) / 2, delta=0.015)

    def test_turn_rotation_and_permissions(self) -> None:
        store, clock, code, players = self._started(3)
        room = store._rooms[code]
        asker = room.order[0]
        self.assertEqual(asker, players[0]["id"])
        asker_p = players[0]
        other = next(p for p in players if p["id"] != asker and p["id"] != players[0]["id"])
        with self.assertRaises(GameError) as ctx:
            store.advance_turn(code, other["id"], other["token"])
        self.assertEqual(ctx.exception.code, "forbidden")
        st = store.advance_turn(code, asker_p["id"], asker_p["token"])
        self.assertEqual(st["turn"]["asker_id"], players[1]["id"])
        st = store.advance_turn(code, players[1]["id"], players[1]["token"])
        self.assertEqual(st["turn"]["asker_id"], players[2]["id"])
        st = store.advance_turn(code, players[0]["id"], players[0]["token"])  # хост может передать ход
        self.assertEqual(st["turn"]["asker_id"], players[0]["id"])

    def test_spy_asker_can_pass_turn(self) -> None:
        store, clock, code, players = self._started(
            3, rng=ScriptedRng(spy_index=-1, random_value=0.8),
        )
        room = store._rooms[code]
        spy = players[-1]
        self.assertEqual(room.order[0], spy["id"])
        st = store.advance_turn(code, spy["id"], spy["token"])
        self.assertEqual(st["turn"]["asker_id"], room.order[1])
        self.assertTrue(st["you"]["role"] == "spy")

    def test_advance_turn_only_while_playing(self) -> None:
        store, clock, code, players = self._started(3)
        store.begin_voting(code, players[0]["id"], players[0]["token"])
        with self.assertRaises(GameError) as ctx:
            store.advance_turn(code, players[0]["id"], players[0]["token"])
        self.assertEqual(ctx.exception.code, "conflict")

    def test_timer_moves_to_voting(self) -> None:
        store, clock, code, players = self._started(3)
        clock.advance(299)
        self.assertEqual(store.get_state(code, players[0]["id"], players[0]["token"])["phase"], "playing")
        clock.advance(1)
        st = store.get_state(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["phase"], "voting")
        self.assertIsNone(st["turn"])
        self.assertLessEqual(st["phase_remaining_ms"], VOTING_SECONDS * 1000)
        self.assertGreater(st["phase_remaining_ms"], (VOTING_SECONDS - 1) * 1000)
        # во время голосования шпион ещё не раскрыт публично
        self.assertIsNone(st["spy_id"])
        self.assertIsNone(st["spy_name"])
        self.assertIsNone(st["theme"])
        self.assertIn(st["you"]["role"], ("civilian", "spy"))

    def test_vote_start_only_host_and_only_playing(self) -> None:
        store, clock, code, players = self._started(3)
        with self.assertRaises(GameError) as ctx:
            store.begin_voting(code, players[1]["id"], players[1]["token"])
        self.assertEqual(ctx.exception.code, "forbidden")
        st = store.begin_voting(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["phase"], "voting")
        self.assertEqual(st["votes"], [])
        with self.assertRaises(GameError) as ctx:
            store.begin_voting(code, players[0]["id"], players[0]["token"])
        self.assertEqual(ctx.exception.code, "conflict")


class VotingTests(unittest.TestCase):
    def _voting(self, count: int = 3):
        store, clock = make_store(rng=ScriptedRng(spy_index=-1, random_value=0.0))
        code, players = make_room(store, count)
        store.start_round(code, players[0]["id"], players[0]["token"])
        store.begin_voting(code, players[0]["id"], players[0]["token"])
        return store, clock, code, players

    def test_vote_validation(self) -> None:
        store, clock, code, players = self._voting(3)
        voter = players[1]
        with self.assertRaises(GameError) as ctx:
            store.cast_vote(code, voter["id"], voter["token"], voter["id"])
        self.assertEqual(ctx.exception.code, "bad_request")
        for bad in ("nope", None, 5, []):
            with self.assertRaises(GameError) as ctx:
                store.cast_vote(code, voter["id"], voter["token"], bad)
            self.assertEqual(ctx.exception.code, "bad_request")

    def test_vote_only_during_voting(self) -> None:
        store, clock = make_store()
        code, players = make_room(store, 3)
        with self.assertRaises(GameError) as ctx:
            store.cast_vote(code, players[1]["id"], players[1]["token"], players[2]["id"])
        self.assertEqual(ctx.exception.code, "conflict")

    def _guess_phase(self, count: int = 3):
        """Довести раунд до judging: мирные голосуют за шпиона, шпион называет тему."""
        store, clock, code, players = self._voting(count)
        room = store._rooms[code]
        spy = next(p for p in players if p["id"] == room.spy_id)
        civs = [p for p in players if p["id"] != room.spy_id]
        for civ in civs:
            store.cast_vote(code, civ["id"], civ["token"], spy["id"])
        store.cast_vote(code, spy["id"], spy["token"], civs[0]["id"])
        self.assertEqual(store._rooms[code].phase, "spy_guess")
        st = store.guess_theme(code, spy["id"], spy["token"], WRONG_GUESS)
        self.assertEqual(st["phase"], "judging")
        return store, clock, code, players, spy, civs

    def test_spy_accused_goes_to_guess_then_civilian_judging(self) -> None:
        store, clock, code, players = self._voting(3)
        room = store._rooms[code]
        spy = next(p for p in players if p["id"] == room.spy_id)
        civs = [p for p in players if p["id"] != room.spy_id]
        st = store.cast_vote(code, civs[0]["id"], civs[0]["token"], spy["id"])
        self.assertEqual(st["phase"], "voting")
        self.assertEqual(st["voted_count"], 1)
        self.assertEqual(st["voted_ids"], [civs[0]["id"]])
        self.assertEqual(st["votes"], [])
        self.assertEqual(st["you"]["voted_for"], spy["id"])
        self.assertIsNone(store.get_state(code, spy["id"], spy["token"])["you"]["voted_for"])
        st = store.cast_vote(code, civs[0]["id"], civs[0]["token"], civs[1]["id"])
        self.assertEqual(st["you"]["voted_for"], civs[1]["id"])
        self.assertEqual(st["voted_count"], 1)
        st = store.cast_vote(code, civs[0]["id"], civs[0]["token"], spy["id"])
        self.assertEqual(st["you"]["voted_for"], spy["id"])
        self.assertEqual(st["voted_count"], 1)
        st = store.cast_vote(code, civs[1]["id"], civs[1]["token"], spy["id"])
        self.assertEqual(st["phase"], "voting")
        st = store.cast_vote(code, spy["id"], spy["token"], civs[0]["id"])
        self.assertEqual(st["phase"], "spy_guess")
        self.assertEqual(st["accused_id"], spy["id"])
        self.assertIsNone(st["spy_id"])
        self.assertIsNone(st["spy_name"])
        self.assertIsNone(st["theme"])
        self.assertEqual(st["you"]["role"], "spy")
        self.assertLessEqual(st["phase_remaining_ms"], GUESS_SECONDS * 1000)
        self.assertGreater(st["phase_remaining_ms"], (GUESS_SECONDS - 1) * 1000)

        # не-шпион не может угадывать; пустой / не тот тип / слишком длинный текст — 400
        with self.assertRaises(GameError) as ctx:
            store.guess_theme(code, civs[0]["id"], civs[0]["token"], room.theme["name"])
        self.assertEqual(ctx.exception.code, "forbidden")
        for bad in (None, 123, ["Пудж"], "", "   ", "я" * 61):
            with self.assertRaises(GameError) as ctx:
                store.guess_theme(code, spy["id"], spy["token"], bad)
            self.assertEqual(ctx.exception.code, "bad_request", repr(bad))

        # шпион называет тему текстом — сервер не решает сам, начинается суд мирных
        typed = "  " + room.theme["name"] + "  "
        guessed = " ".join(typed.split())  # пробелы по краям обрезаются, регистр сохраняется
        st = store.guess_theme(code, spy["id"], spy["token"], typed)
        self.assertEqual(st["phase"], "judging")
        self.assertEqual(st["accused_id"], spy["id"])
        self.assertEqual(st["spy_guess"], guessed)
        self.assertIsNone(st["spy_guess_correct"])
        self.assertIsNone(st["winner"])
        self.assertIsNone(st["spy_id"])
        self.assertEqual(st["theme"]["id"], room.theme["id"])
        self.assertEqual(st["theme"]["name"], room.theme["name"])
        self.assertEqual(st["judge_total"], 2)
        self.assertEqual(st["judge_voted_ids"], [])
        self.assertEqual((st["judge_yes_count"], st["judge_no_count"]), (0, 0))
        self.assertEqual(st["judge_votes"], [])
        self.assertEqual(st["you"]["role"], "spy")
        self.assertIsNone(st["you"]["judge_vote"])
        self.assertLessEqual(st["phase_remaining_ms"], JUDGE_SECONDS * 1000)
        self.assertGreater(st["phase_remaining_ms"], (JUDGE_SECONDS - 1) * 1000)
        # во время суда новый игрок не зайдёт
        with self.assertRaises(GameError) as ctx:
            store.join_room(code, "Late")
        self.assertEqual(ctx.exception.code, "conflict")

        civ0, civ1 = civs
        for civ in civs:
            st_civ = store.get_state(code, civ["id"], civ["token"])
            self.assertEqual(st_civ["you"]["role"], "civilian")
            self.assertIsNone(st_civ["you"]["judge_vote"])
            self.assertEqual(st_civ["spy_guess"], guessed)
            self.assertEqual(st_civ["theme"]["id"], room.theme["id"])
            self.assertIsNone(st_civ["spy_id"])
        # шпион не судит сам себя; повторная догадка уже не принимается
        with self.assertRaises(GameError) as ctx:
            store.judge_guess(code, spy["id"], spy["token"], True)
        self.assertEqual((ctx.exception.status, ctx.exception.code), (403, "forbidden"))
        with self.assertRaises(GameError) as ctx:
            store.guess_theme(code, spy["id"], spy["token"], "ещё раз")
        self.assertEqual(ctx.exception.code, "conflict")
        for bad in (None, 1, 0, "true", "yes", [], {}):
            with self.assertRaises(GameError) as ctx:
                store.judge_guess(code, civ0["id"], civ0["token"], bad)
            self.assertEqual(ctx.exception.code, "bad_request", repr(bad))

        # первый мирный говорит «угадал» — этого мало (нужны оба)
        st = store.judge_guess(code, civ0["id"], civ0["token"], True)
        self.assertEqual(st["phase"], "judging")
        self.assertEqual(st["you"]["judge_vote"], True)
        self.assertEqual(st["judge_voted_ids"], [civ0["id"]])
        self.assertEqual((st["judge_yes_count"], st["judge_no_count"]), (1, 0))
        st_other = store.get_state(code, civ1["id"], civ1["token"])
        self.assertIsNone(st_other["you"]["judge_vote"])
        self.assertEqual((st_other["judge_yes_count"], st_other["judge_no_count"]), (1, 0))

        # второй мирный подтверждает — строгое большинство, победа шпиона
        st = store.judge_guess(code, civ1["id"], civ1["token"], True)
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["winner"], "spy")
        self.assertEqual(st["spy_id"], spy["id"])
        self.assertEqual(st["spy_name"], spy["name"])
        self.assertEqual(st["theme"]["id"], room.theme["id"])
        self.assertEqual(st["theme"]["desc"], room.theme["desc"])
        self.assertEqual(st["spy_guess"], guessed)
        self.assertIs(st["spy_guess_correct"], True)
        self.assertEqual(st["accused_id"], spy["id"])
        self.assertEqual(len(st["votes"]), 3)
        self.assertEqual(st["judge_total"], 2)
        self.assertEqual(st["judge_votes"], [
            {"voter_id": civ0["id"], "voter_name": civ0["name"], "correct": True},
            {"voter_id": civ1["id"], "voter_name": civ1["name"], "correct": True},
        ])
        self.assertIn(guessed, st["result_reason"])
        self.assertIn("угадал", st["result_reason"])
        self.assertEqual(st["you"]["id"], civ1["id"])
        self.assertEqual(st["you"]["role"], "civilian")
        self.assertIsNone(st["you"]["judge_vote"])
        self.assertEqual(store.get_state(code, spy["id"], spy["token"])["you"]["role"], "spy")
        scores = {p["id"]: p["score"] for p in st["players"]}
        self.assertEqual(scores[spy["id"]], 2)
        self.assertEqual(scores[civs[0]["id"]], 0)
        self.assertEqual(scores[civs[1]["id"]], 0)
        self.assertEqual(st["round_points"], [{"id": spy["id"], "points": 2}])
        for voter in st["votes"]:
            self.assertIn("voter_name", voter)
            self.assertIn("target_name", voter)

    def test_first_no_from_civilian_ends_judging_civilians_win(self) -> None:
        store, clock, code, players, spy, civs = self._guess_phase(3)
        civ0, civ1 = civs
        st = store.judge_guess(code, civ0["id"], civ0["token"], False)
        # одного «не угадал» из двух мирных уже достаточно — остальных не ждём
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["winner"], "civilians")
        self.assertEqual(st["spy_guess"], WRONG_GUESS)
        self.assertIs(st["spy_guess_correct"], False)
        self.assertEqual(st["judge_total"], 2)
        self.assertEqual(st["judge_votes"], [
            {"voter_id": civ0["id"], "voter_name": civ0["name"], "correct": False},
        ])
        self.assertIn(WRONG_GUESS, st["result_reason"])
        self.assertIn("не угадал", st["result_reason"])
        self.assertEqual(st["theme"]["id"], store._rooms[code].theme["id"])
        scores = {p["id"]: p["score"] for p in st["players"]}
        self.assertEqual(scores[spy["id"]], 0)
        self.assertEqual(scores[civ0["id"]], 1)
        self.assertEqual(scores[civ1["id"]], 1)
        self.assertEqual(
            {r["id"]: r["points"] for r in st["round_points"]},
            {civ0["id"]: 1, civ1["id"]: 1},
        )
        with self.assertRaises(GameError) as ctx:
            store.judge_guess(code, civ1["id"], civ1["token"], True)
        self.assertEqual(ctx.exception.code, "conflict")

    def test_judging_majority_and_changing_vote(self) -> None:
        store, clock, code, players, spy, civs = self._guess_phase(5)  # 4 мирных: нужно 3 «угадал»
        c0, c1, c2, c3 = civs
        st = store.judge_guess(code, c0["id"], c0["token"], True)
        self.assertEqual(st["phase"], "judging")
        st = store.judge_guess(code, c1["id"], c1["token"], False)
        self.assertEqual(st["phase"], "judging")
        st = store.judge_guess(code, c2["id"], c2["token"], True)
        self.assertEqual(st["phase"], "judging")  # 2 «за», 1 «против» — ещё не решено
        self.assertEqual((st["judge_yes_count"], st["judge_no_count"]), (2, 1))
        self.assertEqual(st["judge_voted_ids"], [c0["id"], c1["id"], c2["id"]])
        # передумал: «не угадал» → «угадал»; 3 из 4 — большинство уже не отыграть
        st = store.judge_guess(code, c1["id"], c1["token"], True)
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["winner"], "spy")
        self.assertIs(st["spy_guess_correct"], True)
        self.assertEqual(st["judge_total"], 4)
        self.assertEqual(st["judge_votes"], [
            {"voter_id": c0["id"], "voter_name": c0["name"], "correct": True},
            {"voter_id": c1["id"], "voter_name": c1["name"], "correct": True},
            {"voter_id": c2["id"], "voter_name": c2["name"], "correct": True},
        ])
        scores = {p["id"]: p["score"] for p in st["players"]}
        self.assertEqual(scores[spy["id"]], 2)
        for civ in civs:
            self.assertEqual(scores[civ["id"]], 0)

    def test_judging_tie_gives_civilians_win(self) -> None:
        store, clock, code, players, spy, civs = self._guess_phase(5)
        c0, c1, c2, c3 = civs
        store.judge_guess(code, c0["id"], c0["token"], True)
        store.judge_guess(code, c1["id"], c1["token"], False)
        st = store.judge_guess(code, c2["id"], c2["token"], True)
        self.assertEqual(st["phase"], "judging")
        self.assertEqual((st["judge_yes_count"], st["judge_no_count"]), (2, 1))
        # 2:2 — строгого большинства «угадал» нет, победа мирных
        st = store.judge_guess(code, c3["id"], c3["token"], False)
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["winner"], "civilians")
        self.assertIs(st["spy_guess_correct"], False)
        self.assertEqual([v["correct"] for v in st["judge_votes"]], [True, False, True, False])
        self.assertEqual(st["judge_total"], 4)
        scores = {p["id"]: p["score"] for p in st["players"]}
        self.assertEqual(scores[spy["id"]], 0)
        for civ in civs:
            self.assertEqual(scores[civ["id"]], 1)
        self.assertEqual(sum(p["score"] for p in st["players"]), 4)

    def test_judging_timeout_without_majority_civilians_win(self) -> None:
        store, clock, code, players, spy, civs = self._guess_phase(5)
        c0, c1, c2, c3 = civs
        store.judge_guess(code, c0["id"], c0["token"], True)
        store.judge_guess(code, c1["id"], c1["token"], False)
        clock.advance(JUDGE_SECONDS - 1)
        st = store.get_state(code, c2["id"], c2["token"])
        self.assertEqual(st["phase"], "judging")
        self.assertEqual((st["judge_yes_count"], st["judge_no_count"]), (1, 1))
        self.assertLessEqual(st["phase_remaining_ms"], 1000)
        clock.advance(1)
        st = store.get_state(code, spy["id"], spy["token"])
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["winner"], "civilians")
        self.assertIs(st["spy_guess_correct"], False)
        self.assertIn(WRONG_GUESS, st["result_reason"])
        self.assertIn("не подтвердили", st["result_reason"])
        scores = {p["id"]: p["score"] for p in st["players"]}
        self.assertEqual(scores[spy["id"]], 0)
        for civ in civs:
            self.assertEqual(scores[civ["id"]], 1)
        with self.assertRaises(GameError) as ctx:
            store.judge_guess(code, c2["id"], c2["token"], True)
        self.assertEqual(ctx.exception.code, "conflict")

    def test_judging_after_civilian_leaves_recomputes_majority(self) -> None:
        store, clock, code, players, spy, civs = self._guess_phase(5)
        c0, c1, c2, c3 = civs  # c2 ещё не голосовал и уйдёт
        store.judge_guess(code, c0["id"], c0["token"], True)
        store.judge_guess(code, c1["id"], c1["token"], True)
        st = store.judge_guess(code, c3["id"], c3["token"], False)
        self.assertEqual(st["phase"], "judging")  # 2 «за» из 4 — пока не большинство
        self.assertEqual((st["judge_yes_count"], st["judge_no_count"]), (2, 1))
        self.assertIsNone(store.get_state(code, c2["id"], c2["token"])["you"]["judge_vote"])
        res = store.leave_room(code, c2["id"], c2["token"])
        self.assertEqual(res, {"left": True, "closed": False})
        # осталось 3 мирных: 2 «за» — уже большинство, победа шпиона
        st = store.get_state(code, c0["id"], c0["token"])
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["winner"], "spy")
        self.assertIs(st["spy_guess_correct"], True)
        self.assertEqual(st["judge_total"], 3)
        self.assertEqual([v["voter_id"] for v in st["judge_votes"]], [c0["id"], c1["id"], c3["id"]])
        self.assertEqual(st["host_id"], players[0]["id"])
        scores = {p["id"]: p["score"] for p in st["players"]}
        self.assertEqual(scores[spy["id"]], 2)
        self.assertEqual(sum(scores.values()), 2)

    def test_spy_leaving_during_judging_preserves_guess_without_verdict(self) -> None:
        store, clock, code, players, spy, civs = self._guess_phase(3)
        res = store.leave_room(code, spy["id"], spy["token"])
        self.assertEqual(res, {"left": True, "closed": False})
        st = store.get_state(code, civs[0]["id"], civs[0]["token"])
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["winner"], "civilians")
        self.assertEqual(st["spy_guess"], WRONG_GUESS)
        self.assertIsNone(st["spy_guess_correct"])
        self.assertIn("покинул игру", st["result_reason"])
        self.assertEqual(st["judge_votes"], [])
        self.assertEqual([p["score"] for p in st["players"]], [1, 1])

    def test_spy_guess_timeout(self) -> None:
        store, clock, code, players = self._voting(3)
        room = store._rooms[code]
        spy = next(p for p in players if p["id"] == room.spy_id)
        civs = [p for p in players if p["id"] != room.spy_id]
        store.cast_vote(code, civs[0]["id"], civs[0]["token"], spy["id"])
        store.cast_vote(code, civs[1]["id"], civs[1]["token"], spy["id"])
        store.cast_vote(code, spy["id"], spy["token"], civs[0]["id"])
        clock.advance(GUESS_SECONDS - 1)
        self.assertEqual(store.get_state(code, spy["id"], spy["token"])["phase"], "spy_guess")
        clock.advance(1)
        st = store.get_state(code, civs[0]["id"], civs[0]["token"])
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["winner"], "civilians")
        self.assertIsNone(st["spy_guess"])
        self.assertIsNone(st["spy_guess_correct"])
        self.assertIn("не успел", st["result_reason"])
        with self.assertRaises(GameError) as ctx:
            store.guess_theme(code, spy["id"], spy["token"], room.theme["name"])
        self.assertEqual(ctx.exception.code, "conflict")
        with self.assertRaises(GameError) as ctx:
            store.judge_guess(code, civs[0]["id"], civs[0]["token"], True)
        self.assertEqual(ctx.exception.code, "conflict")

    def test_civilian_accused_spy_wins(self) -> None:
        store, clock, code, players = self._voting(3)
        room = store._rooms[code]
        spy = next(p for p in players if p["id"] == room.spy_id)
        civs = [p for p in players if p["id"] != room.spy_id]
        target = civs[0]
        other = civs[1]
        store.cast_vote(code, spy["id"], spy["token"], target["id"])
        store.cast_vote(code, other["id"], other["token"], target["id"])
        st = store.cast_vote(code, target["id"], target["token"], other["id"])
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["winner"], "spy")
        self.assertEqual(st["accused_id"], target["id"])
        self.assertIn(target["name"], st["result_reason"])
        scores = {p["id"]: p["score"] for p in st["players"]}
        self.assertEqual(scores[spy["id"]], 2)
        self.assertEqual(scores[target["id"]], 0)
        self.assertEqual(scores[other["id"]], 0)
        self.assertEqual(st["spy_id"], spy["id"])
        self.assertEqual(st["spy_name"], spy["name"])
        self.assertEqual(st["theme"]["id"], room.theme["id"])
        self.assertIsNone(st["spy_guess"])
        self.assertIsNone(st["spy_guess_correct"])

    def test_tie_spy_wins(self) -> None:
        store, clock, code, players = self._voting(3)
        room = store._rooms[code]
        spy = next(p for p in players if p["id"] == room.spy_id)
        civs = [p for p in players if p["id"] != room.spy_id]
        # каждый получает по одному голосу: civs[0] → civs[1] → spy → civs[0]
        store.cast_vote(code, civs[0]["id"], civs[0]["token"], civs[1]["id"])
        store.cast_vote(code, civs[1]["id"], civs[1]["token"], spy["id"])
        st = store.cast_vote(code, spy["id"], spy["token"], civs[0]["id"])
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["winner"], "spy")
        self.assertIsNone(st["accused_id"])
        self.assertIn("разделились", st["result_reason"])
        self.assertEqual(sum(p["score"] for p in st["players"]), 2)
        self.assertEqual(len(st["votes"]), 3)

    def test_no_votes_spy_wins(self) -> None:
        store, clock, code, players = self._voting(4)
        st = store.finish_voting(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["winner"], "spy")
        self.assertIsNone(st["accused_id"])
        self.assertEqual(st["votes"], [])
        self.assertEqual(st["result_reason"], "Никто не проголосовал — шпион победил!")

    def test_finish_voting_partial_votes(self) -> None:
        store, clock, code, players = self._voting(4)
        room = store._rooms[code]
        spy = next(p for p in players if p["id"] == room.spy_id)
        civs = [p for p in players if p["id"] != room.spy_id]
        non_host = next(p for p in players if p["id"] != players[0]["id"])
        with self.assertRaises(GameError) as ctx:
            store.finish_voting(code, non_host["id"], non_host["token"])
        self.assertEqual(ctx.exception.code, "forbidden")
        store.cast_vote(code, civs[0]["id"], civs[0]["token"], spy["id"])
        store.cast_vote(code, civs[1]["id"], civs[1]["token"], spy["id"])
        store.cast_vote(code, civs[2]["id"], civs[2]["token"], spy["id"])
        st = store.finish_voting(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["phase"], "spy_guess")
        self.assertEqual(st["accused_id"], spy["id"])
        self.assertEqual(len(store._rooms[code].votes), 3)  # трое мирных успели проголосовать

    def test_voting_timeout_resolves(self) -> None:
        store, clock, code, players = self._voting(3)
        room = store._rooms[code]
        spy = next(p for p in players if p["id"] == room.spy_id)
        civs = [p for p in players if p["id"] != room.spy_id]
        store.cast_vote(code, civs[0]["id"], civs[0]["token"], spy["id"])
        store.cast_vote(code, civs[1]["id"], civs[1]["token"], spy["id"])
        clock.advance(VOTING_SECONDS - 1)
        self.assertEqual(store.get_state(code, spy["id"], spy["token"])["phase"], "voting")
        clock.advance(1)
        st = store.get_state(code, spy["id"], spy["token"])
        self.assertEqual(st["phase"], "spy_guess")
        self.assertEqual(st["accused_id"], spy["id"])
        clock.advance(GUESS_SECONDS)
        st = store.get_state(code, spy["id"], spy["token"])
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["winner"], "civilians")

    def test_finish_voting_requires_voting_phase(self) -> None:
        store, _ = make_store()
        code, players = make_room(store, 3)
        with self.assertRaises(GameError) as ctx:
            store.finish_voting(code, players[0]["id"], players[0]["token"])
        self.assertEqual(ctx.exception.code, "conflict")


class ResultAndScoresTests(unittest.TestCase):
    def _finish_round(self, store: GameStore, code: str, players: list[dict]) -> None:
        finish_round_civilians_win(store, code, players)

    def test_scores_accumulate_and_next_round(self) -> None:
        clock = Clock()
        store = GameStore(
            themes=TEST_THEMES[:4],
            rng=ScriptedRng(spy_index=-1, random_value=0.0),
            now_func=clock,
            persist=False,
        )
        code, players = make_room(store, 4)
        host = players[0]
        spy = players[-1]
        seen_themes: list[str] = []
        for round_no in range(1, 5):
            self._finish_round(store, code, players)
            room = store._rooms[code]
            self.assertEqual(room.phase, "result")
            self.assertEqual(room.round_number, round_no)
            self.assertEqual(room.winner, "civilians")
            self.assertEqual(room.spy_id, spy["id"])
            seen_themes.append(room.theme["id"])
            scores = {p.id: p.score for p in room.players}
            self.assertEqual(scores[spy["id"]], 0)
            for p in players[:-1]:
                self.assertEqual(scores[p["id"]], round_no)
            st = store.update_settings(code, host["id"], host["token"], ROUND_CHOICES[round_no % len(ROUND_CHOICES)])
            self.assertEqual(st["settings"]["round_seconds"], ROUND_CHOICES[round_no % len(ROUND_CHOICES)])
            for p in players:
                st = store.get_state(code, p["id"], p["token"])
                self.assertEqual(st["phase"], "result")
                self.assertEqual(st["you"]["id"], p["id"])
            if round_no < 4:
                st = store.start_round(code, host["id"], host["token"])
                self.assertEqual(st["phase"], "playing")
                self.assertEqual(st["round_number"], round_no + 1)
        self.assertEqual(len(set(seen_themes)), 4)
        self.assertEqual(sum(p.score for p in store._rooms[code].players), 3 * 4)
        with self.assertRaises(GameError) as ctx:
            store.start_round(code, host["id"], host["token"])
        self.assertEqual(ctx.exception.code, "no_themes")

    def test_to_lobby(self) -> None:
        store, _ = make_store(seed=5)
        code, players = make_room(store, 3)
        self._finish_round(store, code, players)
        with self.assertRaises(GameError) as ctx:
            store.to_lobby(code, players[1]["id"], players[1]["token"])
        self.assertEqual(ctx.exception.code, "forbidden")
        st = store.to_lobby(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["phase"], "lobby")
        self.assertEqual(st["round_number"], 1)
        self.assertIsNone(st["winner"])
        self.assertIsNone(st["spy_id"])
        self.assertIsNone(st["spy_name"])
        self.assertIsNone(st["theme"])
        self.assertIsNone(st["spy_guess"])
        self.assertIsNone(st["spy_guess_correct"])
        self.assertEqual(st["judge_votes"], [])
        self.assertEqual(st["judge_total"], 0)
        self.assertEqual(st["round_points"], [])
        self.assertEqual(st["votes"], [])
        self.assertEqual(st["notice"], "")
        with self.assertRaises(GameError) as ctx:
            store.to_lobby(code, players[0]["id"], players[0]["token"])
        self.assertEqual(ctx.exception.code, "conflict")
        # счёт сохранился: двое мирных получили по 1
        room = store._rooms[code]
        self.assertEqual(sum(p.score for p in room.players), 2)

    def test_to_lobby_only_after_result(self) -> None:
        store, _ = make_store()
        code, players = make_room(store, 3)
        store.start_round(code, players[0]["id"], players[0]["token"])
        with self.assertRaises(GameError) as ctx:
            store.to_lobby(code, players[0]["id"], players[0]["token"])
        self.assertEqual(ctx.exception.code, "conflict")

    def test_second_round_state_clean(self) -> None:
        store, _ = make_store(seed=9)
        code, players = make_room(store, 3)
        self._finish_round(store, code, players)
        first_theme = store._rooms[code].theme["id"]
        st = store.start_round(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["phase"], "playing")
        self.assertEqual(st["round_number"], 2)
        self.assertEqual(st["votes"], [])
        self.assertEqual(st["round_points"], [])
        self.assertIsNone(st["winner"])
        self.assertIsNone(st["accused_id"])
        self.assertIsNone(st["spy_id"])
        self.assertIsNone(st["theme"])
        self.assertEqual(st["voted_count"], 0)
        self.assertIsNone(st["you"]["voted_for"])
        self.assertEqual(st["notice"], "")
        room = store._rooms[code]
        self.assertNotEqual(room.theme["id"], first_theme)
        self.assertIsNone(room.spy_guess)
        self.assertIsNone(room.spy_guess_correct)
        self.assertEqual(room.votes, {})
        self.assertEqual(room.judge_votes, {})


class LeaveTests(unittest.TestCase):
    def test_leave_lobby_transfers_host(self) -> None:
        store, _ = make_store()
        code, players = make_room(store, 3)
        res = store.leave_room(code, players[0]["id"], players[0]["token"])
        self.assertEqual(res, {"left": True, "closed": False})
        st = store.get_state(code, players[1]["id"], players[1]["token"])
        self.assertEqual(st["host_id"], players[1]["id"])
        self.assertTrue(st["you"]["is_host"])
        self.assertEqual(len(st["players"]), 2)
        self.assertEqual(len(st["players"][0]["id"]), 12)
        with self.assertRaises(GameError) as ctx:
            store.get_state(code, players[0]["id"], players[0]["token"])
        self.assertEqual(ctx.exception.code, "session_lost")
        joined = store.join_room(code, "P0")
        self.assertEqual(joined["state"]["you"]["name"], "P0")

    def test_leave_last_player_closes_room(self) -> None:
        store, _ = make_store()
        host = store.create_room("Solo")
        res = store.leave_room(host["code"], host["player_id"], host["token"])
        self.assertEqual(res, {"left": True, "closed": True})
        with self.assertRaises(GameError) as ctx:
            store.get_state(host["code"], host["player_id"], host["token"])
        self.assertEqual(ctx.exception.code, "room_not_found")

    def test_leave_mid_game_less_than_min_theme_stays_used(self) -> None:
        store, _ = make_store(rng=ScriptedRng(spy_index=-1, random_value=0.0))
        code, players = make_room(store, 3)
        store.start_round(code, players[0]["id"], players[0]["token"])
        room = store._rooms[code]
        used_theme = room.theme["id"]
        self.assertEqual(store.themes_left(room), len(TEST_THEMES) - 1)
        leaver = next(p for p in players if p["id"] != room.spy_id)  # уходит мирный
        res = store.leave_room(code, leaver["id"], leaver["token"])
        self.assertEqual(res["closed"], False)
        survivor = next(p for p in players if p["id"] != leaver["id"])
        st = store.get_state(code, survivor["id"], survivor["token"])
        self.assertEqual(st["phase"], "lobby")
        self.assertIn("Раунд отменён", st["notice"])
        self.assertIsNone(st["spy_id"])
        self.assertIsNone(st["theme"])
        self.assertEqual(len(st["players"]), 2)
        self.assertEqual([p["score"] for p in st["players"]], [0, 0])
        # тема уже выпала в этой комнате — обратно в её колоду не возвращается
        self.assertEqual(store.themes_left(room), len(TEST_THEMES) - 1)
        self.assertIn(used_theme, store.used_theme_ids())

    def test_spy_leaving_during_playing_gives_civilians_win(self) -> None:
        store, _ = make_store(rng=ScriptedRng(spy_index=-1, random_value=0.0))
        code, players = make_room(store, 4)
        store.start_round(code, players[0]["id"], players[0]["token"])
        room = store._rooms[code]
        spy = next(p for p in players if p["id"] == room.spy_id)
        store.leave_room(code, spy["id"], spy["token"])
        civs = [p for p in players if p["id"] != spy["id"]]
        st = store.get_state(code, civs[0]["id"], civs[0]["token"])
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["winner"], "civilians")
        self.assertIn("Шпион", st["result_reason"])
        self.assertIn("покинул игру", st["result_reason"])
        self.assertIn(spy["name"], st["result_reason"])
        self.assertEqual(st["spy_id"], spy["id"])
        self.assertEqual(st["spy_name"], spy["name"])
        for p in civs:
            st_p = store.get_state(code, p["id"], p["token"])
            self.assertEqual(st_p["phase"], "result")
        room = store._rooms[code]
        self.assertIsNone(room.player(spy["id"]))
        self.assertEqual(sum(p.score for p in room.players), 3)

    def test_spy_leaving_during_guess_gives_civilians_win(self) -> None:
        store, _ = make_store(rng=ScriptedRng(spy_index=-1, random_value=0.0))
        code, players = make_room(store, 3)
        store.start_round(code, players[0]["id"], players[0]["token"])
        store.begin_voting(code, players[0]["id"], players[0]["token"])
        room = store._rooms[code]
        spy = next(p for p in players if p["id"] == room.spy_id)
        civs = [p for p in players if p["id"] != room.spy_id]
        store.cast_vote(code, civs[0]["id"], civs[0]["token"], spy["id"])
        store.cast_vote(code, civs[1]["id"], civs[1]["token"], spy["id"])
        store.cast_vote(code, spy["id"], spy["token"], civs[0]["id"])
        self.assertEqual(store._rooms[code].phase, "spy_guess")
        store.leave_room(code, spy["id"], spy["token"])
        st = store.get_state(code, civs[0]["id"], civs[0]["token"])
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["winner"], "civilians")
        self.assertIn("покинул игру", st["result_reason"])

    def test_leave_during_voting_can_complete_votes(self) -> None:
        store = GameStore(
            themes=TEST_THEMES,
            rng=ScriptedRng(spy_index=-1, random_value=0.0),
            persist=False,
        )
        code, players = make_room(store, 4)
        store.start_round(code, players[0]["id"], players[0]["token"])
        store.begin_voting(code, players[0]["id"], players[0]["token"])
        room = store._rooms[code]
        spy = players[-1]
        civs = players[:-1]
        self.assertEqual(room.spy_id, spy["id"])
        # civs[0] (хост) не голосует и уходит; остальные уже проголосовали
        store.cast_vote(code, civs[1]["id"], civs[1]["token"], spy["id"])
        store.cast_vote(code, civs[2]["id"], civs[2]["token"], spy["id"])
        store.cast_vote(code, spy["id"], spy["token"], civs[1]["id"])
        res = store.leave_room(code, civs[0]["id"], civs[0]["token"])
        self.assertEqual(res, {"left": True, "closed": False})
        st = store.get_state(code, civs[1]["id"], civs[1]["token"])
        self.assertEqual(st["phase"], "spy_guess")
        self.assertEqual(st["accused_id"], spy["id"])
        self.assertEqual(st["host_id"], civs[1]["id"])
        self.assertTrue(st["you"]["is_host"])
        # в фазе угадывания голоса скрыты
        self.assertEqual(st["votes"], [])
        self.assertEqual(st["voted_ids"], [])
        self.assertEqual(len(st["players"]), 3)
        self.assertIsNone(st["turn"])
        room = store._rooms[code]
        self.assertEqual(set(room.votes.keys()), {civs[1]["id"], civs[2]["id"], spy["id"]})
        st_spy = store.get_state(code, spy["id"], spy["token"])
        self.assertEqual(st_spy["phase"], "spy_guess")
        self.assertEqual(st_spy["you"]["role"], "spy")

    def test_asker_leave_updates_turn(self) -> None:
        store = GameStore(
            themes=TEST_THEMES,
            rng=ScriptedRng(spy_index=-1, random_value=0.0),
            persist=False,
        )
        code, players = make_room(store, 4)
        store.start_round(code, players[0]["id"], players[0]["token"])
        room = store._rooms[code]
        asker_id = room.order[0]
        self.assertEqual(asker_id, players[0]["id"])
        self.assertNotEqual(asker_id, room.spy_id)
        store.leave_room(code, players[0]["id"], players[0]["token"])
        self.assertEqual(room.phase, "playing")
        self.assertNotIn(asker_id, room.order)
        self.assertEqual(room.order, [p["id"] for p in players[1:]])  # порядок сохранился
        st = store.get_state(code, players[1]["id"], players[1]["token"])
        self.assertEqual(st["turn"]["asker_id"], players[1]["id"])
        self.assertTrue(st["you"]["is_host"])
        st = store.advance_turn(code, players[1]["id"], players[1]["token"])
        self.assertEqual(st["turn"]["asker_id"], players[2]["id"])

    def test_leave_spectator_not_participant(self) -> None:
        store, _ = make_store(rng=ScriptedRng(spy_index=-1, random_value=0.0))
        code, players = make_room(store, 3)
        store.start_round(code, players[0]["id"], players[0]["token"])
        finish_round_civilians_win(store, code, players)
        late = store.join_room(code, "Late")
        st = late["state"]
        self.assertEqual(st["phase"], "result")
        self.assertIsNone(st["you"]["role"])
        self.assertIsNone(st["you"]["theme"])
        self.assertIsNotNone(st["spy_id"])
        self.assertEqual(st["winner"], "civilians")
        self.assertEqual(st["theme"]["id"], store._rooms[code].theme["id"])
        store.leave_room(code, late["player_id"], late["token"])
        room = store._rooms[code]
        self.assertEqual(room.phase, "result")
        self.assertEqual(len(room.players), 3)


class DeckAndPersistenceTests(unittest.TestCase):
    def test_themes_deck_integrity(self) -> None:
        self.assertGreaterEqual(len(THEMES), 200)
        ids = [t["id"] for t in THEMES]
        self.assertEqual(len(ids), len(set(ids)))
        names = [t["name"].casefold() for t in THEMES]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(set(CATEGORIES), {"heroes", "items"})
        for t in THEMES:
            self.assertEqual(set(t), {"id", "name", "category", "desc"})
            self.assertIn(t["category"], CATEGORIES)
            self.assertTrue(t["name"].strip())
            self.assertTrue(t["desc"].strip())
        heroes = [t for t in THEMES if t["category"] == "heroes"]
        items = [t for t in THEMES if t["category"] == "items"]
        self.assertGreaterEqual(len(heroes), 124)
        self.assertGreaterEqual(len(items), 70)
        # тем из удалённых категорий (ситуации/мемы, места и механики) в колоде нет
        names_set = {t["name"] for t in THEMES}
        for removed in (
            "Мид или фид", "Последний пик", "Пять керри", "Сейф-лейн", "Оффлейн",
            "Яма Рошана", "Крипы", "Нейтралы", "Фонтан Radiant", "Трон уже падает",
        ):
            self.assertNotIn(removed, names_set)
        store = GameStore(persist=False)
        self.assertEqual(store.themes_total, len(THEMES))
        self.assertEqual(store.themes_left(), len(THEMES))
        self.assertFalse(hasattr(store, "themes_catalog"))

    def test_empty_and_duplicate_themes_rejected(self) -> None:
        with self.assertRaises(ValueError):
            GameStore(themes=[], persist=False)
        dup = [dict(TEST_THEMES[0]), dict(TEST_THEMES[0])]
        with self.assertRaises(ValueError):
            GameStore(themes=dup, persist=False)

    def test_theme_never_repeats_in_same_room_and_then_runs_out(self) -> None:
        themes = TEST_THEMES[:3]
        store = GameStore(
            themes=themes,
            rng=ScriptedRng(theme_index=0, spy_index=-1, random_value=0.0),
            persist=False,
        )
        code, players = make_room(store, 3)
        used: list[str] = []
        for _ in range(3):
            st = store.start_round(code, players[0]["id"], players[0]["token"])
            self.assertEqual(st["phase"], "playing")
            self.assertNotIn(st["phase"], ("result",))
            theme_id = store._rooms[code].theme["id"]
            self.assertNotIn(theme_id, used)
            used.append(theme_id)
            finish_round_civilians_win(store, code, players)
        self.assertEqual(set(used), {t["id"] for t in themes})
        self.assertEqual(store.themes_left(store._rooms[code]), 0)
        with self.assertRaises(GameError) as ctx:
            store.start_round(code, players[0]["id"], players[0]["token"])
        self.assertEqual(ctx.exception.code, "no_themes")
        self.assertEqual(ctx.exception.status, 409)
        # после отказа состояние осталось result
        self.assertEqual(store._rooms[code].phase, "result")

    def test_each_room_starts_with_full_deck(self) -> None:
        store = GameStore(
            themes=TEST_THEMES,
            rng=ScriptedRng(theme_index=0, spy_index=-1, random_value=0.0),
            persist=False,
        )
        code_a, players_a = make_room(store, 3, "A")
        code_b, players_b = make_room(store, 3, "B")
        store.start_round(code_a, players_a[0]["id"], players_a[0]["token"])
        first_theme = store._rooms[code_a].theme["id"]
        store.start_round(code_b, players_b[0]["id"], players_b[0]["token"])
        second_theme = store._rooms[code_b].theme["id"]
        # Новая комната получает полную колоду, поэтому тема может совпасть.
        self.assertEqual(first_theme, second_theme)
        self.assertEqual(store.themes_left(store._rooms[code_a]), len(TEST_THEMES) - 1)
        self.assertEqual(store.themes_left(store._rooms[code_b]), len(TEST_THEMES) - 1)
        self.assertEqual(store.themes_left(), len(TEST_THEMES))
        # Внутри каждой комнаты темы по-прежнему не повторяются.
        finish_round_civilians_win(store, code_a, players_a)
        finish_round_civilians_win(store, code_b, players_b)
        store.start_round(code_a, players_a[0]["id"], players_a[0]["token"])
        store.start_round(code_b, players_b[0]["id"], players_b[0]["token"])
        self.assertNotEqual(store._rooms[code_a].theme["id"], first_theme)
        self.assertNotEqual(store._rooms[code_b].theme["id"], second_theme)

    def test_used_file_is_ignored_and_rooms_have_own_decks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            used_file = Path(tmp) / "used.json"
            store1 = GameStore(
                themes=TEST_THEMES,
                rng=ScriptedRng(theme_index=0, spy_index=-1, random_value=0.0),
                used_file=used_file,
                persist=True,
            )
            self.assertEqual(store1.used_theme_ids(), [])
            self.assertEqual(store1.themes_left(), len(TEST_THEMES))
            code1, players1 = make_room(store1, 3, "A")
            store1.start_round(code1, players1[0]["id"], players1[0]["token"])
            self.assertEqual(store1._rooms[code1].theme["id"], "t1")
            self.assertEqual(store1.used_theme_ids(), ["t1"])
            # Глобальный файл использованных тем больше не создаётся и не читается.
            self.assertFalse(used_file.exists())

            used_file.write_text('{"used_theme_ids": ["pudge", "unknown-theme", 42]}', encoding="utf-8")
            store2 = GameStore(
                themes=TEST_THEMES,
                rng=ScriptedRng(theme_index=0, spy_index=-1, random_value=0.0),
                used_file=used_file,
                persist=True,
            )
            self.assertEqual(store2.used_theme_ids(), [])
            self.assertEqual(store2.themes_left(), len(TEST_THEMES))
            code2, players2 = make_room(store2, 3, "B")
            store2.start_round(code2, players2[0]["id"], players2[0]["token"])
            # Новая комната снова получает t1 — темы между комнатами не расходуются.
            self.assertEqual(store2._rooms[code2].theme["id"], "t1")

            used_file.write_text("{broken json", encoding="utf-8")
            store3 = GameStore(themes=TEST_THEMES, used_file=used_file, persist=True)
            self.assertEqual(store3.used_theme_ids(), [])
            self.assertEqual(store3.themes_left(), len(TEST_THEMES))

    def test_env_used_file_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "custom-used.json"
            with mock.patch.dict(os.environ, {USED_THEMES_ENV: str(path)}):
                self.assertEqual(default_used_file(), path)
                store = GameStore(rng=ScriptedRng(theme_index=0, spy_index=-1, random_value=0.0))
                code, players = make_room(store, 3)
                store.start_round(code, players[0]["id"], players[0]["token"])
                # Переменная окружения осталась для совместимости, но файл не пишется.
                self.assertFalse(path.exists())
            with mock.patch.dict(os.environ, {USED_THEMES_ENV: ""}):
                self.assertNotEqual(default_used_file(), path)

    def test_custom_themes_and_deterministic_choice(self) -> None:
        custom = [
            {"id": "a", "name": "Альфа", "desc": "Раз", "category": "places"},
            {"id": "b", "name": "Бета", "desc": "Два", "category": "places"},
        ]
        store = GameStore(
            themes=custom,
            rng=ScriptedRng(theme_index=1, spy_index=-1, random_value=0.0),
            persist=False,
        )
        code, players = make_room(store, 3)
        store.start_round(code, players[0]["id"], players[0]["token"])
        room = store._rooms[code]
        spy = players[-1]
        civs = players[:-1]
        self.assertEqual(room.spy_id, spy["id"])
        self.assertEqual(room.theme["id"], "b")
        st_spy = store.get_state(code, spy["id"], spy["token"])
        self.assertEqual(st_spy["you"]["role"], "spy")
        self.assertIsNone(st_spy["you"]["theme"])
        for p in civs:
            st_civ = store.get_state(code, p["id"], p["token"])
            self.assertEqual(st_civ["you"]["role"], "civilian")
            self.assertEqual(st_civ["you"]["theme"], {"id": "b", "name": "Бета", "desc": "Два", "category": "places"})
        # шпион называет тему вслепую текстом — мирные судят: «Альфа» вместо «Бета» = не угадал
        store.begin_voting(code, players[0]["id"], players[0]["token"])
        for p in civs:
            store.cast_vote(code, p["id"], p["token"], spy["id"])
        store.cast_vote(code, spy["id"], spy["token"], civs[0]["id"])
        st = store.guess_theme(code, spy["id"], spy["token"], "Альфа")
        self.assertEqual(st["phase"], "judging")
        self.assertEqual(st["spy_guess"], "Альфа")
        self.assertEqual(st["theme"]["name"], "Бета")
        st = store.judge_guess(code, civs[1]["id"], civs[1]["token"], False)
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["winner"], "civilians")
        self.assertEqual(st["spy_guess"], "Альфа")
        self.assertIs(st["spy_guess_correct"], False)
        st = store.start_round(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["phase"], "playing")
        self.assertEqual(store._rooms[code].theme["id"], "a")
        finish_round_civilians_win(store, code, players)
        with self.assertRaises(GameError) as ctx:
            store.start_round(code, players[0]["id"], players[0]["token"])
        self.assertEqual(ctx.exception.code, "no_themes")


class MiscTests(unittest.TestCase):
    def test_round_choices(self) -> None:
        self.assertEqual(ROUND_CHOICES, (180, 300, 480))

    def test_idle_cleanup(self) -> None:
        clock = Clock()
        store = GameStore(rng=random.Random(1), now_func=clock, persist=False)
        old = store.create_room("Old")
        clock.advance(6 * 3600 + 1)
        fresh = store.create_room("Fresh")
        self.assertNotIn(old["code"], store._rooms)
        self.assertIn(fresh["code"], store._rooms)
        with self.assertRaises(GameError) as ctx:
            store.get_state(old["code"], old["player_id"], old["token"])
        self.assertEqual(ctx.exception.code, "room_not_found")


def start_facts(store: GameStore, code: str, players: list[dict], *, switch_mode: bool = True) -> dict:
    """Переключает комнату в «Два факта и ложь» и запускает игру."""
    if switch_mode:
        store.set_mode(code, players[0]["id"], players[0]["token"], "facts")
    return store.start_round(code, players[0]["id"], players[0]["token"])


def claims_for(name: str, tag: str = "") -> list[str]:
    """Три нейтральных утверждения: по тексту не понять, какое из них ложь."""
    suffix = f" ({tag})" if tag else ""
    return [f"{name}: утверждение 1{suffix}", f"{name}: утверждение 2{suffix}", f"{name}: утверждение 3{suffix}"]


def submit_all_facts(store: GameStore, code: str, players: list[dict], lies: list[int] | None = None) -> dict:
    """Все игроки отправляют по три утверждения; ложь — по индексу из lies (по умолчанию i % 3)."""
    st = store.get_state(code, players[0]["id"], players[0]["token"])
    for i, p in enumerate(players):
        lie = lies[i] if lies else i % 3
        st = store.submit_facts(code, p["id"], p["token"], claims_for(p["name"]), lie)
    return st


class FactsModeTests(unittest.TestCase):
    def _facts_room(self, count: int = 3, seed: int = 7):
        # ScriptedRng.shuffle ничего не делает — порядок авторов совпадает с порядком входа.
        store, clock = make_store(rng=ScriptedRng(theme_index=0, spy_index=-1, random_value=0.0))
        code, players = make_room(store, count)
        start_facts(store, code, players)
        return store, clock, code, players

    # ------------------------------------------------------------------ #
    #  Выбор игры в лобби                                                 #
    # ------------------------------------------------------------------ #

    def test_modes_constant_and_default(self) -> None:
        self.assertEqual(MODES, ("spy", "facts", "whoami", "croc", "quiz", "codenames"))
        store, _ = make_store()
        code, players = make_room(store, 3)
        st = store.get_state(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["mode"], "spy")
        self.assertEqual(st["mode_label"], "Кто шпион?")
        # поля «Двух фактов» и «Кто я?» в режиме шпиона пустые и не раскрывают ничего лишнего
        self.assertEqual(st["fact_claims"], [])
        self.assertIsNone(st["fact_author_id"])
        self.assertIsNone(st["fact_lie"])
        self.assertIsNone(st["you"]["facts"])
        self.assertEqual(st["facts_summary"], [])
        self.assertEqual(st["whoami_candidates"], [])
        self.assertIsNone(st["whoami_guesser_id"])
        self.assertIsNone(st["whoami_identity_text"])
        self.assertIsNone(st["you"]["is_whoami_guesser"])
        self.assertIsNone(st["you"]["whoami_candidate"])
        self.assertIsNone(st["you"]["whoami_vote"])
        self.assertEqual(st["whoami_votes"], [])
        # поля «Dota-крокодила» тоже пустые
        self.assertIsNone(st["croc_explainer_id"])
        self.assertIsNone(st["croc_explainer_name"])
        self.assertIsNone(st["croc_word"])
        self.assertEqual(st["croc_feed"], [])
        self.assertEqual(st["croc_total"], 0)
        self.assertEqual(st["croc_turn"], 0)
        self.assertIsNone(st["croc_guessed_by_id"])
        self.assertIsNone(st["croc_guessed_by_name"])
        self.assertIs(st["croc_timed_out"], False)
        self.assertIs(st["croc_skipped"], False)
        self.assertIsNone(st["croc_winner_id"])
        self.assertEqual(st["croc_summary"], [])
        self.assertIsNone(st["you"]["is_croc_explainer"])
        self.assertIsNone(st["you"]["croc_word"])

    def test_set_mode_only_host_and_only_lobby(self) -> None:
        store, _ = make_store()
        code, players = make_room(store, 3)
        with self.assertRaises(GameError) as ctx:
            store.set_mode(code, players[1]["id"], players[1]["token"], "facts")
        self.assertEqual(ctx.exception.code, "forbidden")
        for bad in ("", "FACTS", None, 42, ["facts"], "spies"):
            with self.assertRaises(GameError) as ctx:
                store.set_mode(code, players[0]["id"], players[0]["token"], bad)
            self.assertEqual(ctx.exception.code, "bad_request", bad)
        st = store.set_mode(code, players[0]["id"], players[0]["token"], "facts")
        self.assertEqual(st["mode"], "facts")
        self.assertEqual(st["mode_label"], "Два факта и ложь")
        self.assertEqual(st["phase"], "lobby")
        # та же игра повторно — без сброса очков
        room = store._rooms[code]
        room.players[0].score = 5
        st = store.set_mode(code, players[0]["id"], players[0]["token"], "facts")
        self.assertEqual(st["players"][0]["score"], 5)
        # смена игры сбрасывает очки
        st = store.set_mode(code, players[0]["id"], players[0]["token"], "spy")
        self.assertEqual(st["mode"], "spy")
        self.assertEqual(st["players"][0]["score"], 0)
        self.assertEqual(room.round_number, 0)
        # в разгар игры режим не поменять
        start_facts(store, code, players)
        with self.assertRaises(GameError) as ctx:
            store.set_mode(code, players[0]["id"], players[0]["token"], "spy")
        self.assertEqual(ctx.exception.code, "conflict")

    # ------------------------------------------------------------------ #
    #  Старт и написание фактов                                           #
    # ------------------------------------------------------------------ #

    def test_facts_start_requires_host_and_players(self) -> None:
        store, _ = make_store()
        code, players = make_room(store, 2)
        store.set_mode(code, players[0]["id"], players[0]["token"], "facts")
        with self.assertRaises(GameError) as ctx:
            store.start_round(code, players[0]["id"], players[0]["token"])
        self.assertEqual(ctx.exception.code, "not_enough_players")
        code2, players2 = make_room(store, 3, prefix="Q")
        store.set_mode(code2, players2[0]["id"], players2[0]["token"], "facts")
        with self.assertRaises(GameError) as ctx:
            store.start_round(code2, players2[1]["id"], players2[1]["token"])
        self.assertEqual(ctx.exception.code, "forbidden")
        st = store.start_round(code2, players2[0]["id"], players2[0]["token"])
        self.assertEqual(st["phase"], "facts_writing")
        self.assertEqual(st["round_number"], 1)
        self.assertEqual(st["facts_total"], 3)
        self.assertEqual(st["facts_submitted_count"], 0)
        self.assertEqual(st["facts_submitted_ids"], [])
        self.assertIsNone(st["you"]["facts"])
        self.assertEqual(st["themes_left"], len(TEST_THEMES))  # темы не расходуются
        self.assertEqual(st["fact_constraints"]["max_len"], FACT_MAX_LEN)
        self.assertEqual(st["fact_constraints"]["write_seconds"], FACT_WRITE_SECONDS)
        self.assertEqual(st["fact_constraints"]["guess_seconds"], FACT_GUESS_SECONDS)
        self.assertEqual(st["fact_constraints"]["reveal_seconds"], FACT_REVEAL_SECONDS)
        # не-хост не может запустить
        with self.assertRaises(GameError) as ctx:
            store.start_round(code2, players2[1]["id"], players2[1]["token"])
        self.assertEqual(ctx.exception.code, "forbidden")

    def test_submit_facts_validation(self) -> None:
        store, clock, code, players = self._facts_room()
        p = players[0]
        # до старта игры (в лобби) слать факты нельзя
        code_l, players_l = make_room(store, 3, prefix="L")
        store.set_mode(code_l, players_l[0]["id"], players_l[0]["token"], "facts")
        with self.assertRaises(GameError) as ctx:
            store.submit_facts(code_l, players_l[0]["id"], players_l[0]["token"], claims_for("L0"), 0)
        self.assertEqual(ctx.exception.code, "conflict")
        bad_payloads = [
            (None, 0), ("строка", 0), ([], 0), (["один", "два"], 0),
            (["один", "два", "три", "четыре"], 0),
            (["", "два", "три"], 0), (["   ", "два", "три"], 0),
            (["один", "\n\t ", "три"], 0), (["один", 2, "три"], 0),
            (["один", "два", None], 0),
            (["один", "два", "я" * (FACT_MAX_LEN + 1)], 0),
            (["один", "один", "три"], 0), (["один ", " ОДИН", "три"], 0),
            (claims_for("P0"), -1), (claims_for("P0"), 3), (claims_for("P0"), None),
            (claims_for("P0"), "1"), (claims_for("P0"), 1.0), (claims_for("P0"), True),
            (claims_for("P0"), [1]),
        ]
        for claims, lie in bad_payloads:
            with self.assertRaises(GameError) as ctx:
                store.submit_facts(code, p["id"], p["token"], claims, lie)
            self.assertEqual(ctx.exception.code, "bad_request", (claims, lie))
        with self.assertRaises(GameError) as ctx:
            store.submit_facts(code, p["id"], "wrong-token", claims_for("P0"), 0)
        self.assertEqual(ctx.exception.code, "session_lost")
        # нормальные факты чистятся от лишних пробелов и переносов
        st = store.submit_facts(code, p["id"], p["token"], ["  Люблю  Pudge ", "Играю\tза\nкерри", "Ношу   Aegis"], 2)
        self.assertEqual(st["phase"], "facts_writing")
        self.assertEqual(st["facts_submitted_count"], 1)
        self.assertEqual(st["facts_submitted_ids"], [p["id"]])
        self.assertEqual(st["you"]["facts"], {"claims": ["Люблю Pudge", "Играю за керри", "Ношу Aegis"], "lie": 2})
        # максимальная длина допустима
        long_claims = ["я" * FACT_MAX_LEN, "б" * FACT_MAX_LEN, "в" * FACT_MAX_LEN]
        st = store.submit_facts(code, p["id"], p["token"], long_claims, 1)
        self.assertEqual(st["you"]["facts"], {"claims": long_claims, "lie": 1})

    def test_facts_submit_overwrite_and_privacy_during_writing(self) -> None:
        store, clock, code, players = self._facts_room()
        p0, p1, p2 = players
        st = store.submit_facts(code, p0["id"], p0["token"], claims_for("P0", "v1"), 0)
        # автор видит свои факты и свою ложь, остальные — только счётчик
        other = store.get_state(code, p1["id"], p1["token"])
        self.assertEqual(other["facts_submitted_count"], 1)
        self.assertEqual(other["facts_submitted_ids"], [p0["id"]])
        self.assertIsNone(other["you"]["facts"])
        self.assertEqual(other["fact_claims"], [])
        self.assertIsNone(other["fact_lie"])
        raw_other = json.dumps(other, ensure_ascii=False)
        self.assertNotIn("утверждение", raw_other)
        # перезапись до конца сбора
        st = store.submit_facts(code, p0["id"], p0["token"], claims_for("P0", "v2"), 2)
        self.assertEqual(st["phase"], "facts_writing")
        self.assertEqual(st["facts_submitted_count"], 1)
        self.assertEqual(st["you"]["facts"]["lie"], 2)
        self.assertEqual(st["you"]["facts"]["claims"], claims_for("P0", "v2"))
        # как только прислали все — сразу начинается угадывание
        store.submit_facts(code, p1["id"], p1["token"], claims_for("P1"), 1)
        st = store.submit_facts(code, p2["id"], p2["token"], claims_for("P2"), 2)
        self.assertEqual(st["phase"], "facts_guessing")
        with self.assertRaises(GameError) as ctx:
            store.submit_facts(code, p1["id"], p1["token"], claims_for("P1"), 0)
        self.assertEqual(ctx.exception.code, "conflict")

    # ------------------------------------------------------------------ #
    #  Угадывание и очки                                                  #
    # ------------------------------------------------------------------ #

    def test_full_facts_flow_privacy_and_scoring(self) -> None:
        store, clock, code, players = self._facts_room()
        p0, p1, p2 = players
        st = submit_all_facts(store, code, players, [0, 1, 2])
        self.assertEqual(st["phase"], "facts_guessing")
        self.assertEqual(st["fact_author_id"], p0["id"])
        self.assertEqual(st["fact_author_name"], "P0")
        self.assertEqual(st["fact_claims"], claims_for("P0"))
        self.assertEqual(st["fact_number"], 1)
        self.assertEqual(st["fact_authors_total"], 3)
        self.assertEqual(st["fact_total"], 2)
        self.assertEqual(st["fact_guessed_count"], 0)
        self.assertEqual(st["fact_guessed_ids"], [])
        self.assertIsNone(st["fact_lie"])

        # приватность: до разоблачения ложь не утекает никому, кроме автора
        for viewer, role in ((p0, "author"), (p1, "guesser"), (p2, "guesser")):
            v = store.get_state(code, viewer["id"], viewer["token"])
            self.assertIsNone(v["fact_lie"])
            self.assertEqual(v["fact_guesses"], [])
            self.assertEqual(v["fact_turn_points"], [])
            if role == "author":
                self.assertEqual(v["you"]["fact_lie"], 0)
                self.assertIsNone(v["you"]["fact_guess"])
            else:
                self.assertIsNone(v["you"]["fact_lie"])
                self.assertIsNone(v["you"]["fact_guess"])
        raw = json.dumps(store.get_state(code, p1["id"], p1["token"]), ensure_ascii=False)
        self.assertIn('"fact_lie": null', raw)
        self.assertIn('"facts": null', raw)
        self.assertIn('"fact_guess": null', raw)
        self.assertNotIn('"fact_lie": 0', raw)

        # автор не может угадывать свой факт; остальные могут; кривые индексы — 400
        with self.assertRaises(GameError) as ctx:
            store.guess_lie(code, p0["id"], p0["token"], 0)
        self.assertEqual(ctx.exception.code, "forbidden")
        for bad in (-1, 3, None, "0", True, [0]):
            with self.assertRaises(GameError) as ctx:
                store.guess_lie(code, p1["id"], p1["token"], bad)
            self.assertEqual(ctx.exception.code, "bad_request", bad)

        # P1 выбирает 1 (неверно), P2 — 0 (верно) → разоблачение
        st = store.guess_lie(code, p1["id"], p1["token"], 1)
        self.assertEqual(st["phase"], "facts_guessing")
        self.assertEqual(st["fact_guessed_ids"], [p1["id"]])
        v1 = store.get_state(code, p1["id"], p1["token"])
        self.assertEqual(v1["you"]["fact_guess"], 1)
        self.assertIsNone(v1["fact_lie"])  # даже свой выбор не раскрывает ложь раньше времени
        st = store.guess_lie(code, p2["id"], p2["token"], 0)
        self.assertEqual(st["phase"], "facts_reveal")
        self.assertEqual(st["fact_lie"], 0)
        self.assertEqual(st["fact_guesses"], [
            {"voter_id": p1["id"], "voter_name": "P1", "guess": 1, "correct": False},
            {"voter_id": p2["id"], "voter_name": "P2", "guess": 0, "correct": True},
        ])
        self.assertEqual(st["fact_guessed_count"], 2)
        self.assertEqual(st["fact_total"], 2)
        self.assertEqual({x["id"]: x["points"] for x in st["fact_turn_points"]}, {p0["id"]: 1, p2["id"]: 1})
        scores = {x["name"]: x["score"] for x in st["players"]}
        self.assertEqual(scores, {"P0": 1, "P1": 0, "P2": 1})
        # во время разоблачения автор тоже видит свою ложь, а верхнеуровневое поле раскрыто всем
        for p in players:
            v = store.get_state(code, p["id"], p["token"])
            self.assertEqual(v["fact_lie"], 0)
        self.assertEqual(store.get_state(code, p0["id"], p0["token"])["you"]["fact_lie"], 0)

        # угадывать после разоблачения нельзя; следующий ход — только хост
        with self.assertRaises(GameError) as ctx:
            store.guess_lie(code, p1["id"], p1["token"], 0)
        self.assertEqual(ctx.exception.code, "conflict")
        with self.assertRaises(GameError) as ctx:
            store.next_fact(code, p1["id"], p1["token"])
        self.assertEqual(ctx.exception.code, "forbidden")

        # ход 2: автор P1, ложь 1. P0 угадывает верно, P2 — неверно
        st = store.next_fact(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "facts_guessing")
        self.assertEqual(st["fact_author_id"], p1["id"])
        self.assertEqual(st["fact_number"], 2)
        self.assertEqual(st["fact_claims"], claims_for("P1"))
        self.assertIsNone(st["you"]["fact_lie"])  # P0 теперь не автор
        self.assertEqual(store.get_state(code, p1["id"], p1["token"])["you"]["fact_lie"], 1)
        store.guess_lie(code, p0["id"], p0["token"], 1)
        st = store.guess_lie(code, p2["id"], p2["token"], 0)
        self.assertEqual(st["phase"], "facts_reveal")
        self.assertEqual(st["fact_lie"], 1)
        self.assertEqual({x["id"]: x["points"] for x in st["fact_turn_points"]}, {p0["id"]: 1, p1["id"]: 1})
        scores = {x["name"]: x["score"] for x in st["players"]}
        self.assertEqual(scores, {"P0": 2, "P1": 1, "P2": 1})

        # ход 3: автор P2, ложь 2. Оба угадывают верно
        store.next_fact(code, p0["id"], p0["token"])
        store.guess_lie(code, p0["id"], p0["token"], 2)
        st = store.guess_lie(code, p1["id"], p1["token"], 2)
        self.assertEqual(st["phase"], "facts_reveal")
        self.assertEqual({x["id"]: x["points"] for x in st["fact_turn_points"]}, {p0["id"]: 1, p1["id"]: 1})
        scores = {x["name"]: x["score"] for x in st["players"]}
        self.assertEqual(scores, {"P0": 3, "P1": 2, "P2": 1})

        # после последней карточки — итоги игры
        st = store.next_fact(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["winner"], p0["id"])
        self.assertEqual(st["facts_winner_id"], p0["id"])
        self.assertEqual(st["result_reason"], "Победил P0: 3 очка за игру!")
        self.assertEqual(len(st["facts_summary"]), 3)
        self.assertEqual([x["author_name"] for x in st["facts_summary"]], ["P0", "P1", "P2"])
        self.assertEqual([x["lie"] for x in st["facts_summary"]], [0, 1, 2])
        self.assertEqual(st["facts_summary"][0]["claims"], claims_for("P0"))
        self.assertEqual(len(st["facts_summary"][1]["guesses"]), 2)
        self.assertTrue(st["facts_summary"][1]["guesses"][0]["correct"])
        self.assertEqual({x["id"]: x["points"] for x in st["round_points"]},
                         {p0["id"]: 3, p1["id"]: 2, p2["id"]: 1})
        # в итогах нет шпионских полей
        self.assertIsNone(st["spy_id"])
        self.assertIsNone(st["theme"])
        self.assertEqual(st["votes"], [])
        self.assertEqual(st["judge_votes"], [])
        # после итогов next_fact уже нельзя
        with self.assertRaises(GameError) as ctx:
            store.next_fact(code, p0["id"], p0["token"])
        self.assertEqual(ctx.exception.code, "conflict")

    def test_unique_winner_in_facts_result(self) -> None:
        store, clock, code, players = self._facts_room(4)
        p0, p1, p2, p3 = players
        submit_all_facts(store, code, players, [0, 1, 2, 0])
        # P0 (ложь 0): P1, P2, P3 — мимо; автор +3
        for g in (p1, p2, p3):
            store.guess_lie(code, g["id"], g["token"], 1)
        self.assertEqual(store.get_state(code, p0["id"], p0["token"])["phase"], "facts_reveal")
        store.next_fact(code, p0["id"], p0["token"])
        # P1 (ложь 1): все угадывают верно → +1 каждому, автору 0
        for g in (p0, p2, p3):
            store.guess_lie(code, g["id"], g["token"], 1)
        store.next_fact(code, p0["id"], p0["token"])
        # P2 (ложь 2), P3 (ложь 0): все угадывают верно
        for author_lie in (2, 0):
            st = store.get_state(code, p0["id"], p0["token"])
            author = st["fact_author_id"]
            for g in players:
                if g["id"] != author:
                    store.guess_lie(code, g["id"], g["token"], author_lie)
            store.next_fact(code, p0["id"], p0["token"])
        st = store.get_state(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "result")
        # P0: +3 за факт (трое мимо) + по +1 за три чужих факта = 6; остальные — по 2 (угадали два чужих)
        scores = {x["name"]: x["score"] for x in st["players"]}
        self.assertEqual(scores, {"P0": 6, "P1": 2, "P2": 2, "P3": 2})
        self.assertEqual(st["facts_winner_id"], p0["id"])
        self.assertEqual(st["winner"], p0["id"])
        self.assertIn("Победил P0: 6 очков за игру!", st["result_reason"])

    def test_guess_vote_can_be_changed_before_all_vote(self) -> None:
        store, clock, code, players = self._facts_room(4)
        p0, p1, p2, p3 = players
        submit_all_facts(store, code, players, [0, 1, 2, 0])
        store.guess_lie(code, p1["id"], p1["token"], 1)
        st = store.guess_lie(code, p1["id"], p1["token"], 2)  # передумал
        self.assertEqual(st["phase"], "facts_guessing")
        self.assertEqual(st["fact_guessed_count"], 1)
        store.guess_lie(code, p2["id"], p2["token"], 0)
        st = store.guess_lie(code, p2["id"], p2["token"], 1)  # тоже передумал
        self.assertEqual(st["fact_guessed_count"], 2)
        self.assertEqual(st["phase"], "facts_guessing")
        st = store.guess_lie(code, p3["id"], p3["token"], 0)
        self.assertEqual(st["phase"], "facts_reveal")
        guesses = {g["voter_id"]: (g["guess"], g["correct"]) for g in st["fact_guesses"]}
        self.assertEqual(guesses, {p1["id"]: (2, False), p2["id"]: (1, False), p3["id"]: (0, True)})
        self.assertEqual({x["id"]: x["points"] for x in st["fact_turn_points"]}, {p0["id"]: 2, p3["id"]: 1})

    # ------------------------------------------------------------------ #
    #  Таймеры                                                            #
    # ------------------------------------------------------------------ #

    def test_writing_timeout_with_subset_and_guess_timeout(self) -> None:
        store, clock, code, players = self._facts_room()
        p0, p1, p2 = players
        store.submit_facts(code, p0["id"], p0["token"], claims_for("P0"), 0)
        clock.advance(FACT_WRITE_SECONDS + 1)
        st = store.get_state(code, p1["id"], p1["token"])
        self.assertEqual(st["phase"], "facts_guessing")
        self.assertEqual(st["fact_author_id"], p0["id"])
        self.assertEqual(st["fact_authors_total"], 1)
        self.assertEqual(st["fact_total"], 2)
        # P1 успел угадать верно, P2 не успел — по таймауту P2 очков не получает
        store.guess_lie(code, p1["id"], p1["token"], 0)
        self.assertEqual(store.get_state(code, p1["id"], p1["token"])["phase"], "facts_guessing")
        clock.advance(FACT_GUESS_SECONDS + 1)
        st = store.get_state(code, p1["id"], p1["token"])
        self.assertEqual(st["phase"], "facts_reveal")
        self.assertEqual(st["fact_guesses"], [
            {"voter_id": p1["id"], "voter_name": "P1", "guess": 0, "correct": True},
        ])
        self.assertEqual({x["id"]: x["points"] for x in st["fact_turn_points"]}, {p1["id"]: 1})
        scores = {x["name"]: x["score"] for x in st["players"]}
        self.assertEqual(scores, {"P0": 0, "P1": 1, "P2": 0})
        # авторы — только те, кто успел прислать факты, поэтому после P0 игра заканчивается
        st = store.next_fact(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["facts_winner_id"], p1["id"])
        self.assertEqual(st["winner"], p1["id"])
        self.assertEqual(st["result_reason"], "Победил P1: 1 очко за игру!")
        self.assertEqual([x["author_name"] for x in st["facts_summary"]], ["P0"])

    def test_zero_guesses_author_gets_nothing_on_timeout(self) -> None:
        store, clock, code, players = self._facts_room()
        submit_all_facts(store, code, players, [0, 1, 2])
        clock.advance(FACT_GUESS_SECONDS + 1)
        st = store.get_state(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["phase"], "facts_reveal")
        self.assertEqual(st["fact_guesses"], [])
        self.assertEqual(st["fact_turn_points"], [])
        self.assertEqual([x["score"] for x in st["players"]], [0, 0, 0])
        # разоблачение само перелистывается на следующего автора
        clock.advance(FACT_REVEAL_SECONDS + 1)
        st = store.get_state(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["phase"], "facts_guessing")
        self.assertEqual(st["fact_author_id"], players[1]["id"])
        self.assertEqual(st["fact_number"], 2)

    def test_writing_timeout_none_submitted_ends_without_winner(self) -> None:
        store, clock, code, players = self._facts_room()
        clock.advance(FACT_WRITE_SECONDS + 1)
        st = store.get_state(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["winner"], "draw")
        self.assertIsNone(st["facts_winner_id"])
        self.assertIn("без результата", st["result_reason"])
        self.assertEqual(st["facts_summary"], [])
        self.assertEqual([x["score"] for x in st["players"]], [0, 0, 0])
        # из такого результата можно начать заново
        st = store.start_round(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["phase"], "facts_writing")
        self.assertEqual(st["round_number"], 2)

    def test_no_guesses_reveal_auto_advances_through_all(self) -> None:
        store, clock, code, players = self._facts_room()
        submit_all_facts(store, code, players, [0, 1, 2])
        for i in range(3):
            st = store.get_state(code, players[0]["id"], players[0]["token"])
            self.assertEqual(st["phase"], "facts_guessing")
            self.assertEqual(st["fact_number"], i + 1)
            clock.advance(FACT_GUESS_SECONDS + 1)
            st = store.get_state(code, players[0]["id"], players[0]["token"])
            self.assertEqual(st["phase"], "facts_reveal")
            clock.advance(FACT_REVEAL_SECONDS + 1)
        st = store.get_state(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["winner"], "draw")
        self.assertIsNone(st["facts_winner_id"])
        self.assertEqual(st["result_reason"], "Никто не набрал очков — ничья!")

    # ------------------------------------------------------------------ #
    #  Выход игроков                                                      #
    # ------------------------------------------------------------------ #

    def test_leave_during_writing_advances_when_remaining_submitted(self) -> None:
        store, clock, code, players = self._facts_room(4)
        p0, p1, p2, p3 = players
        store.submit_facts(code, p0["id"], p0["token"], claims_for("P0"), 0)
        store.submit_facts(code, p1["id"], p1["token"], claims_for("P1"), 1)
        res = store.leave_room(code, p3["id"], p3["token"])
        self.assertTrue(res["left"])
        st = store.get_state(code, p2["id"], p2["token"])
        self.assertEqual(st["phase"], "facts_writing")
        self.assertEqual(st["facts_total"], 3)
        st = store.submit_facts(code, p2["id"], p2["token"], claims_for("P2"), 2)
        self.assertEqual(st["phase"], "facts_guessing")
        self.assertEqual(st["fact_authors_total"], 3)
        self.assertNotIn(p3["id"], [x["id"] for x in st["players"]])

    def test_leave_with_too_few_players_cancels_facts_game(self) -> None:
        store, clock, code, players = self._facts_room()
        store.submit_facts(code, players[0]["id"], players[0]["token"], claims_for("P0"), 0)
        res = store.leave_room(code, players[2]["id"], players[2]["token"])
        self.assertTrue(res["left"])
        room = store._rooms[code]
        self.assertEqual(room.phase, "lobby")
        self.assertEqual(room.mode, "facts")
        self.assertIn(f"меньше {MIN_PLAYERS}", room.notice)
        self.assertEqual(room.facts, {})
        st = store.get_state(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["phase"], "lobby")
        self.assertIsNone(st["you"]["facts"])

    def test_author_leaving_during_guessing_skips_to_next_author(self) -> None:
        store, clock, code, players = self._facts_room(4)
        p0, p1, p2, p3 = players
        submit_all_facts(store, code, players, [0, 1, 2, 0])
        res = store.leave_room(code, p0["id"], p0["token"])
        self.assertTrue(res["left"])
        st = store.get_state(code, p1["id"], p1["token"])
        self.assertEqual(st["phase"], "facts_guessing")
        self.assertEqual(st["fact_author_id"], p1["id"])
        self.assertEqual(st["fact_author_name"], "P1")
        self.assertEqual(st["fact_claims"], claims_for("P1"))
        self.assertEqual(st["fact_number"], 1)
        self.assertEqual(st["fact_authors_total"], 3)
        self.assertEqual(st["fact_total"], 2)
        # новый хост — P1
        self.assertEqual(st["host_id"], p1["id"])
        self.assertTrue(st["you"]["is_host"])
        # P2 угадывает верно, P3 мимо → разоблачение; в итогах только оставшиеся авторы
        store.guess_lie(code, p2["id"], p2["token"], 1)
        st = store.guess_lie(code, p3["id"], p3["token"], 0)
        self.assertEqual(st["phase"], "facts_reveal")
        self.assertEqual(st["fact_lie"], 1)
        self.assertEqual({x["id"]: x["points"] for x in st["fact_turn_points"]}, {p1["id"]: 1, p2["id"]: 1})
        st = store.next_fact(code, p1["id"], p1["token"])
        self.assertEqual(st["phase"], "facts_guessing")
        self.assertEqual(st["fact_author_id"], p2["id"])
        self.assertEqual(st["fact_author_name"], "P2")
        self.assertEqual(st["fact_number"], 2)
        self.assertEqual(st["fact_total"], 2)
        # P1 угадал, P3 — нет
        store.guess_lie(code, p1["id"], p1["token"], 2)
        st = store.guess_lie(code, p3["id"], p3["token"], 0)
        self.assertEqual(st["phase"], "facts_reveal")
        self.assertEqual({x["id"]: x["points"] for x in st["fact_turn_points"]}, {p1["id"]: 1, p2["id"]: 1})
        st = store.next_fact(code, p1["id"], p1["token"])
        self.assertEqual(st["fact_author_id"], p3["id"])
        self.assertEqual(st["fact_number"], 3)
        st = store.guess_lie(code, p1["id"], p1["token"], 0)
        st = store.guess_lie(code, p2["id"], p2["token"], 0)
        self.assertEqual(st["phase"], "facts_reveal")
        st = store.next_fact(code, p1["id"], p1["token"])
        self.assertEqual(st["phase"], "result")
        self.assertEqual([x["author_name"] for x in st["facts_summary"]], ["P1", "P2", "P3"])
        self.assertEqual({x["name"]: x["score"] for x in st["players"]}, {"P1": 3, "P2": 3, "P3": 0})
        self.assertEqual(st["winner"], "draw")
        self.assertIsNone(st["facts_winner_id"])
        self.assertEqual(st["result_reason"], "Ничья: P1, P2 — по 3 очка за игру!")

    def test_guesser_leaving_can_complete_guesses(self) -> None:
        store, clock, code, players = self._facts_room(4)
        p0, p1, p2, p3 = players
        submit_all_facts(store, code, players, [0, 1, 2, 0])
        # ход P0: P1 угадал верно, P2 угадал мимо; P3 выходит — все оставшиеся уже угадали
        store.guess_lie(code, p1["id"], p1["token"], 0)
        store.guess_lie(code, p2["id"], p2["token"], 2)
        st = store.get_state(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "facts_guessing")
        self.assertEqual(st["fact_guessed_count"], 2)
        res = store.leave_room(code, p3["id"], p3["token"])
        self.assertTrue(res["left"])
        st = store.get_state(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "facts_reveal")
        self.assertEqual(st["fact_guesses"], [
            {"voter_id": p1["id"], "voter_name": "P1", "guess": 0, "correct": True},
            {"voter_id": p2["id"], "voter_name": "P2", "guess": 2, "correct": False},
        ])
        self.assertEqual({x["id"]: x["points"] for x in st["fact_turn_points"]}, {p0["id"]: 1, p1["id"]: 1})
        # вышедший P3 не получает очков и не появляется в итогах
        self.assertEqual(st["fact_total"], 2)
        scores = {x["name"]: x["score"] for x in st["players"]}
        self.assertEqual(scores, {"P0": 1, "P1": 1, "P2": 0})

    def test_author_leaving_during_reveal_advances(self) -> None:
        store, clock, code, players = self._facts_room(4)
        p0, p1, p2, p3 = players
        submit_all_facts(store, code, players, [0, 1, 2, 0])
        store.guess_lie(code, p1["id"], p1["token"], 0)
        store.guess_lie(code, p2["id"], p2["token"], 1)
        store.guess_lie(code, p3["id"], p3["token"], 1)
        st = store.get_state(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "facts_reveal")
        res = store.leave_room(code, p0["id"], p0["token"])
        self.assertTrue(res["left"])
        st = store.get_state(code, p1["id"], p1["token"])
        self.assertEqual(st["phase"], "facts_guessing")
        self.assertEqual(st["fact_author_id"], p1["id"])
        self.assertEqual(st["fact_number"], 1)  # после ухода P0 его карточка была первой из оставшихся
        self.assertEqual(st["fact_authors_total"], 3)
        self.assertEqual(st["host_id"], p1["id"])
        self.assertEqual([x["name"] for x in st["players"]], ["P1", "P2", "P3"])

    def test_guesser_leaving_during_reveal_keeps_scored_result(self) -> None:
        store, clock, code, players = self._facts_room(4)
        p0, p1, p2, p3 = players
        submit_all_facts(store, code, players, [0, 1, 2, 0])
        store.guess_lie(code, p1["id"], p1["token"], 0)
        store.guess_lie(code, p2["id"], p2["token"], 1)
        store.guess_lie(code, p3["id"], p3["token"], 1)
        st = store.get_state(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "facts_reveal")
        self.assertEqual(st["players"][0]["score"], 2)  # автор получил +2 за двух ошибившихся
        res = store.leave_room(code, p2["id"], p2["token"])
        self.assertTrue(res["left"])
        st = store.get_state(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "facts_reveal")
        scores = {x["name"]: x["score"] for x in st["players"]}
        self.assertEqual(scores, {"P0": 2, "P1": 1, "P3": 0})

    # ------------------------------------------------------------------ #
    #  Взаимодействие с «Кто шпион?» и повторы игры                       #
    # ------------------------------------------------------------------ #

    def test_to_lobby_and_second_facts_round_keeps_scores_and_mode(self) -> None:
        store, clock, code, players = self._facts_room()
        submit_all_facts(store, code, players, [0, 1, 2])
        for lie in (0, 1, 2):
            st = store.get_state(code, players[0]["id"], players[0]["token"])
            author = st["fact_author_id"]
            for p in players:
                if p["id"] != author:
                    store.guess_lie(code, p["id"], p["token"], lie)
            store.next_fact(code, players[0]["id"], players[0]["token"])
        st = store.get_state(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["winner"], "draw")
        # в лобби — режим сохраняется, очки и счёт раунда очищаются
        st = store.to_lobby(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["phase"], "lobby")
        self.assertEqual(st["mode"], "facts")
        # каждый угадал по два чужих факта, авторам за верные ответы очков не дали
        self.assertEqual([x["score"] for x in st["players"]], [2, 2, 2])
        self.assertEqual(st["round_points"], [])
        # второй раунд в том же режиме: очки копятся, факты прошлого раунда стёрты
        st = store.start_round(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["phase"], "facts_writing")
        self.assertEqual(st["round_number"], 2)
        self.assertEqual(st["facts_submitted_count"], 0)
        self.assertIsNone(st["you"]["facts"])
        self.assertEqual(st["round_points"], [])
        store.submit_facts(code, players[0]["id"], players[0]["token"], claims_for("P0", "new"), 1)
        st = store.get_state(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["you"]["facts"]["claims"], claims_for("P0", "new"))
        self.assertEqual(st["players"][0]["score"], 2)
        self.assertEqual(st["round_points"], [])

    def test_facts_does_not_consume_themes_and_spy_mode_still_works(self) -> None:
        store, clock, code, players = self._facts_room()
        st = store.get_state(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["themes_left"], len(TEST_THEMES))
        submit_all_facts(store, code, players, [0, 1, 2])
        for lie in (2, 1, 0):
            st = store.get_state(code, players[0]["id"], players[0]["token"])
            author = st["fact_author_id"]
            for p in players:
                if p["id"] != author:
                    store.guess_lie(code, p["id"], p["token"], lie)
            store.next_fact(code, players[0]["id"], players[0]["token"])
        st = store.get_state(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["themes_left"], len(TEST_THEMES))
        self.assertEqual(st["themes_total"], len(TEST_THEMES))
        self.assertEqual(store.used_theme_ids(), [])
        # возвращаемся в лобби, переключаемся на шпиона — очки сброшены, темы на месте
        store.to_lobby(code, players[0]["id"], players[0]["token"])
        st = store.set_mode(code, players[0]["id"], players[0]["token"], "spy")
        self.assertEqual(st["mode"], "spy")
        self.assertEqual([x["score"] for x in st["players"]], [0, 0, 0])
        st = store.start_round(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["phase"], "playing")
        self.assertEqual(st["themes_left"], len(TEST_THEMES) - 1)
        self.assertIsNone(st["you"]["facts"])
        self.assertIsNone(st["fact_author_id"])
        self.assertIsNone(st["fact_lie"])
        self.assertEqual(st["fact_claims"], [])
        self.assertEqual(len(store.used_theme_ids()), 1)

    def test_spy_round_cannot_switch_mode_mid_game(self) -> None:
        store, clock = make_store()
        code, players = make_room(store, 3)
        store.start_round(code, players[0]["id"], players[0]["token"])
        with self.assertRaises(GameError) as ctx:
            store.set_mode(code, players[0]["id"], players[0]["token"], "facts")
        self.assertEqual(ctx.exception.code, "conflict")
        # шпионские действия в режиме фактов недоступны
        code_f, players_f = make_room(store, 3, prefix="F")
        start_facts(store, code_f, players_f)
        with self.assertRaises(GameError) as ctx:
            store.begin_voting(code_f, players_f[0]["id"], players_f[0]["token"])
        self.assertEqual(ctx.exception.code, "conflict")
        with self.assertRaises(GameError) as ctx:
            store.advance_turn(code_f, players_f[0]["id"], players_f[0]["token"])
        self.assertEqual(ctx.exception.code, "conflict")
        with self.assertRaises(GameError) as ctx:
            store.guess_theme(code_f, players_f[0]["id"], players_f[0]["token"], "Пудж")
        self.assertEqual(ctx.exception.code, "conflict")
        with self.assertRaises(GameError) as ctx:
            store.judge_guess(code_f, players_f[0]["id"], players_f[0]["token"], True)
        self.assertEqual(ctx.exception.code, "conflict")
        with self.assertRaises(GameError) as ctx:
            store.cast_vote(code_f, players_f[0]["id"], players_f[0]["token"], players_f[1]["id"])
        self.assertEqual(ctx.exception.code, "conflict")
        # и наоборот: факты в шпионском раунде недоступны
        with self.assertRaises(GameError) as ctx:
            store.submit_facts(code, players[0]["id"], players[0]["token"], claims_for("P0"), 0)
        self.assertEqual(ctx.exception.code, "conflict")
        with self.assertRaises(GameError) as ctx:
            store.guess_lie(code, players[0]["id"], players[0]["token"], 0)
        self.assertEqual(ctx.exception.code, "conflict")
        with self.assertRaises(GameError) as ctx:
            store.next_fact(code, players[0]["id"], players[0]["token"])
        self.assertEqual(ctx.exception.code, "conflict")

    def test_new_player_cannot_join_mid_facts_game(self) -> None:
        store, clock, code, players = self._facts_room()
        with self.assertRaises(GameError) as ctx:
            store.join_room(code, "Late")
        self.assertEqual(ctx.exception.code, "conflict")
        self.assertEqual(len(store._rooms[code].players), 3)


def start_whoami(store: GameStore, code: str, players: list[dict], *, switch_mode: bool = True) -> dict:
    """Переключает комнату в «Кто я?» и запускает игру."""
    if switch_mode:
        store.set_mode(code, players[0]["id"], players[0]["token"], "whoami")
    return store.start_round(code, players[0]["id"], players[0]["token"])


def whoami_players(players: list[dict], guesser_id: str) -> tuple[dict, list[dict]]:
    """Возвращает (отгадывающий, остальные участники)."""
    guesser = next(p for p in players if p["id"] == guesser_id)
    return guesser, [p for p in players if p["id"] != guesser_id]


def submit_candidates(store: GameStore, code: str, players: list[dict], texts: dict[str, str]) -> dict:
    """Участники из texts (id -> текст) предлагают свои варианты; возвращает последнее состояние."""
    st: dict = {}
    for p in players:
        if p["id"] in texts:
            st = store.submit_whoami_candidate(code, p["id"], p["token"], texts[p["id"]])
    return st


class WhoamiModeTests(unittest.TestCase):
    def _whoami_room(self, count: int = 3, guesser_index: int = 0):
        # ScriptedRng.choice для игроков возвращает players[spy_index % len]:
        # guesser_index=0 — отгадывает первый игрок (хост), 1 — второй и т.д.
        rng = ScriptedRng(theme_index=0, spy_index=guesser_index, random_value=0.0)
        store, clock = make_store(rng=rng)
        code, players = make_room(store, count)
        start_whoami(store, code, players)
        return store, clock, code, players, rng

    # ------------------------------------------------------------------ #
    #  Выбор игры в лобби                                                 #
    # ------------------------------------------------------------------ #

    def test_set_mode_whoami_host_only_lobby_and_switching(self) -> None:
        store, _ = make_store()
        code, players = make_room(store, 3)
        with self.assertRaises(GameError) as ctx:
            store.set_mode(code, players[1]["id"], players[1]["token"], "whoami")
        self.assertEqual(ctx.exception.code, "forbidden")
        for bad in ("", "WHOAMI", "who-am-i", None, 3, ["whoami"], "spies"):
            with self.assertRaises(GameError) as ctx:
                store.set_mode(code, players[0]["id"], players[0]["token"], bad)
            self.assertEqual((ctx.exception.code, ctx.exception.status), ("bad_request", 400), bad)
        st = store.set_mode(code, players[0]["id"], players[0]["token"], "whoami")
        self.assertEqual(st["mode"], "whoami")
        self.assertEqual(st["mode_label"], "Кто я?")
        self.assertEqual(st["phase"], "lobby")
        # та же игра повторно — без сброса очков
        room = store._rooms[code]
        room.players[0].score = 4
        st = store.set_mode(code, players[0]["id"], players[0]["token"], "whoami")
        self.assertEqual(st["players"][0]["score"], 4)
        # смена игры сбрасывает очки и номер раунда
        room.round_number = 3
        st = store.set_mode(code, players[0]["id"], players[0]["token"], "facts")
        self.assertEqual(st["mode"], "facts")
        self.assertEqual(st["players"][0]["score"], 0)
        self.assertEqual(room.round_number, 0)
        store.set_mode(code, players[0]["id"], players[0]["token"], "whoami")
        start_whoami(store, code, players, switch_mode=False)
        with self.assertRaises(GameError) as ctx:
            store.set_mode(code, players[0]["id"], players[0]["token"], "spy")
        self.assertEqual(ctx.exception.code, "conflict")
        with self.assertRaises(GameError) as ctx:
            store.set_mode(code, players[0]["id"], players[0]["token"], "facts")
        self.assertEqual(ctx.exception.code, "conflict")

    # ------------------------------------------------------------------ #
    #  Старт и предложение вариантов                                      #
    # ------------------------------------------------------------------ #

    def test_whoami_start_host_only_players_and_privacy(self) -> None:
        store, clock = make_store(rng=ScriptedRng(theme_index=0, spy_index=0))
        code, players = make_room(store, 2)
        store.set_mode(code, players[0]["id"], players[0]["token"], "whoami")
        with self.assertRaises(GameError) as ctx:
            store.start_round(code, players[0]["id"], players[0]["token"])
        self.assertEqual(ctx.exception.code, "not_enough_players")
        code2, players2 = make_room(store, 3, prefix="Q")
        store.set_mode(code2, players2[0]["id"], players2[0]["token"], "whoami")
        with self.assertRaises(GameError) as ctx:
            store.start_round(code2, players2[1]["id"], players2[1]["token"])
        self.assertEqual(ctx.exception.code, "forbidden")
        st = store.start_round(code2, players2[0]["id"], players2[0]["token"])
        self.assertEqual(st["phase"], "whoami_submit")
        self.assertEqual(st["round_number"], 1)
        self.assertEqual(st["whoami_guesser_id"], players2[0]["id"])
        self.assertEqual(st["whoami_guesser_name"], "Q0")
        self.assertTrue(st["you"]["is_whoami_guesser"])
        self.assertEqual(st["whoami_candidates"], [])
        self.assertEqual(st["whoami_suggesters_total"], 2)
        self.assertEqual(st["whoami_submitted_count"], 0)
        self.assertEqual(st["whoami_submitted_ids"], [])
        self.assertEqual(st["whoami_constraints"]["max_len"], WHOAMI_MAX_LEN)
        self.assertEqual(st["whoami_constraints"]["submit_seconds"], WHOAMI_SUBMIT_SECONDS)
        self.assertEqual(st["whoami_constraints"]["vote_seconds"], WHOAMI_VOTE_SECONDS)
        self.assertEqual(st["whoami_constraints"]["guess_seconds"], WHOAMI_GUESS_SECONDS)
        self.assertEqual(st["whoami_constraints"]["points_guesser"], WHOAMI_POINTS_GUESSER)
        self.assertEqual(st["whoami_constraints"]["points_others"], WHOAMI_POINTS_OTHERS)
        # темы не расходуются, шпионских и фактовых полей нет
        self.assertEqual(st["themes_left"], len(TEST_THEMES))
        self.assertEqual(store.used_theme_ids(), [])
        self.assertIsNone(st["you"]["role"])
        self.assertIsNone(st["theme"])
        self.assertIsNone(st["spy_id"])
        self.assertIsNone(st["spy_name"])
        self.assertEqual(st["votes"], [])
        self.assertEqual(st["facts_summary"], [])
        self.assertIsNone(st["you"]["facts"])
        self.assertEqual(st["winner"], None)
        # остальные видят, кто отгадывает, но не видят ничего лишнего
        for p in players2[1:]:
            ost = store.get_state(code2, p["id"], p["token"])
            self.assertFalse(ost["you"]["is_whoami_guesser"])
            self.assertEqual(ost["whoami_guesser_id"], players2[0]["id"])
            self.assertEqual(ost["whoami_guesser_name"], "Q0")
            self.assertIsNone(ost["you"]["whoami_candidate"])
            self.assertIsNone(ost["you"]["whoami_vote"])
            self.assertIsNone(ost["whoami_identity_text"])
            self.assertEqual(ost["whoami_candidates"], [])
        # начать игру может только хост
        with self.assertRaises(GameError) as ctx:
            store.start_round(code2, players2[1]["id"], players2[1]["token"])
        self.assertEqual(ctx.exception.code, "forbidden")
        self.assertEqual(len(store.used_theme_ids()), 0)

    def test_whoami_submit_validation_duplicates_and_overwrite(self) -> None:
        store, clock, code, players, rng = self._whoami_room(3, guesser_index=0)
        guesser, (s1, s2) = whoami_players(players, players[0]["id"])
        # в лобби предлагать варианты рано
        code_l, players_l = make_room(store, 3, prefix="L")
        store.set_mode(code_l, players_l[0]["id"], players_l[0]["token"], "whoami")
        with self.assertRaises(GameError) as ctx:
            store.submit_whoami_candidate(code_l, players_l[1]["id"], players_l[1]["token"], "Пудж")
        self.assertEqual(ctx.exception.code, "conflict")
        # отгадывающий варианты не предлагает
        with self.assertRaises(GameError) as ctx:
            store.submit_whoami_candidate(code, guesser["id"], guesser["token"], "Пудж")
        self.assertEqual(ctx.exception.code, "forbidden")
        # валидация текста
        for bad in (None, 42, ["Пудж"], {"text": "Пудж"}, "", "   ", "\n\t", "x" * (WHOAMI_MAX_LEN + 1)):
            with self.assertRaises(GameError) as ctx:
                store.submit_whoami_candidate(code, s1["id"], s1["token"], bad)
            self.assertEqual((ctx.exception.code, ctx.exception.status), ("bad_request", 400), bad)
        # пробелы и переводы строк схлопываются, лишние управляющие символы убираются
        st = store.submit_whoami_candidate(code, s1["id"], s1["token"], "  \n Пудж \t мясник  ")
        self.assertEqual(st["phase"], "whoami_submit")
        self.assertEqual(st["whoami_candidates"], [{"id": s1["id"], "text": "Пудж мясник", "author_name": "P1"}])
        self.assertEqual(st["you"]["whoami_candidate"], "Пудж мясник")
        self.assertEqual(st["whoami_submitted_count"], 1)
        self.assertEqual(st["whoami_submitted_ids"], [s1["id"]])
        self.assertIsNone(st["you"]["whoami_vote"])
        # чужой вариант не раскрывается как свой
        ost = store.get_state(code, s2["id"], s2["token"])
        self.assertIsNone(ost["you"]["whoami_candidate"])
        self.assertEqual(ost["whoami_submitted_ids"], [s1["id"]])
        self.assertEqual(ost["whoami_submitted_count"], 1)
        # ровно максимум символов — можно
        exact = "Я" * WHOAMI_MAX_LEN
        st = store.submit_whoami_candidate(code, s1["id"], s1["token"], exact)
        self.assertEqual(st["you"]["whoami_candidate"], exact)
        # свой вариант можно переписать, пока не все прислали (id автора не меняется)
        st = store.submit_whoami_candidate(code, s1["id"], s1["token"], "Пудж")
        self.assertEqual(st["whoami_candidates"], [{"id": s1["id"], "text": "Пудж", "author_name": "P1"}])
        self.assertEqual(st["whoami_submitted_count"], 1)
        # дубликат (без учёта регистра и ё/е) от другого игрока не принимается
        with self.assertRaises(GameError) as ctx:
            store.submit_whoami_candidate(code, s2["id"], s2["token"], "пудж")
        self.assertEqual(ctx.exception.code, "bad_request")
        # дубликат с ё/е — тоже
        store2, _, code2, players2, _ = self._whoami_room(3, guesser_index=0)
        store2.submit_whoami_candidate(code2, players2[1]["id"], players2[1]["token"], "Тётка")
        with self.assertRaises(GameError) as ctx:
            store2.submit_whoami_candidate(code2, players2[2]["id"], players2[2]["token"], "тетка")
        self.assertEqual(ctx.exception.code, "bad_request")
        # как только прислали все, начинается голосование
        st = store.submit_whoami_candidate(code, s2["id"], s2["token"], "Тётка")
        self.assertEqual(st["phase"], "whoami_vote")
        self.assertEqual([c["text"] for c in st["whoami_candidates"]], ["Пудж", "Тётка"])
        self.assertEqual(st["whoami_submitted_count"], 0)
        self.assertIsNone(st["you"]["whoami_candidate"])
        # в фазе голосования варианты уже не меняют
        with self.assertRaises(GameError) as ctx:
            store.submit_whoami_candidate(code, s1["id"], s1["token"], "Лион")
        self.assertEqual(ctx.exception.code, "conflict")

    # ------------------------------------------------------------------ #
    #  Голосование, приватность и отгадывание                             #
    # ------------------------------------------------------------------ #

    def test_whoami_vote_privacy_and_correct_guess(self) -> None:
        store, clock, code, players, rng = self._whoami_room(4, guesser_index=0)
        guesser, others = whoami_players(players, players[0]["id"])
        s1, s2, s3 = others
        texts = {s1["id"]: "Пудж", s2["id"]: "Лион", s3["id"]: "Антимаг"}
        st = submit_candidates(store, code, players, texts)
        self.assertEqual(st["phase"], "whoami_vote")
        self.assertEqual([c["text"] for c in st["whoami_candidates"]], ["Пудж", "Лион", "Антимаг"])
        self.assertEqual([c["id"] for c in st["whoami_candidates"]], [s1["id"], s2["id"], s3["id"]])
        self.assertEqual([c["author_name"] for c in st["whoami_candidates"]], ["P1", "P2", "P3"])
        self.assertIsNone(st["whoami_identity_text"])
        self.assertEqual(st["whoami_suggesters_total"], 3)
        # отгадывающий не голосует
        with self.assertRaises(GameError) as ctx:
            store.vote_whoami(code, guesser["id"], guesser["token"], s2["id"])
        self.assertEqual(ctx.exception.code, "forbidden")
        # голос только за существующий вариант из списка
        for bad in (None, "", "нет-такого", 1, [s2["id"]], s1["token"]):
            with self.assertRaises(GameError) as ctx:
                store.vote_whoami(code, s1["id"], s1["token"], bad)
            self.assertEqual((ctx.exception.code, ctx.exception.status), ("bad_request", 400), bad)
        # s1 голосует за вариант s2; пока голосуют не все, фаза не меняется
        st = store.vote_whoami(code, s1["id"], s1["token"], s2["id"])
        self.assertEqual(st["phase"], "whoami_vote")
        self.assertEqual(st["you"]["whoami_vote"], s2["id"])
        self.assertEqual(st["whoami_voted_ids"], [s1["id"]])
        self.assertEqual(st["whoami_voted_count"], 1)
        self.assertEqual(st["whoami_votes"], [])
        # свой голос можно поменять до конца голосования
        st = store.vote_whoami(code, s1["id"], s1["token"], s3["id"])
        self.assertEqual(st["you"]["whoami_vote"], s3["id"])
        self.assertEqual(st["whoami_voted_ids"], [s1["id"]])
        self.assertEqual(st["whoami_voted_count"], 1)
        st = store.vote_whoami(code, s2["id"], s2["token"], s2["id"])
        self.assertEqual(st["phase"], "whoami_vote")
        self.assertEqual(st["whoami_voted_count"], 2)
        # пока голосование идёт, никто не видит, кто за кого голосует
        for p in players:
            gst = store.get_state(code, p["id"], p["token"])
            self.assertEqual(gst["phase"], "whoami_vote")
            self.assertIsNone(gst["whoami_identity_text"])
            self.assertEqual(gst["whoami_votes"], [])
            self.assertEqual(gst["whoami_guessed"], None)
            self.assertIsNone(gst["whoami_guess"])
            if p["id"] == guesser["id"]:
                # отгадывающий не видит даже счётчика проголосовавших
                self.assertEqual(gst["whoami_voted_ids"], [])
                self.assertEqual(gst["whoami_voted_count"], 0)
                self.assertIsNone(gst["you"]["whoami_vote"])
            else:
                self.assertEqual(gst["whoami_voted_count"], 2)
            for cand in gst["whoami_candidates"]:
                self.assertEqual(set(cand), {"id", "text", "author_name"})
        # s3 голосует за вариант s2 — у него большинство (2 из 3)
        st = store.vote_whoami(code, s3["id"], s3["token"], s2["id"])
        self.assertEqual(st["phase"], "whoami_guess")
        self.assertEqual(st["whoami_votes"], [])
        self.assertEqual(st["whoami_voted_ids"], [])
        # во время отгадывания загаданный вариант видят только остальные
        for p in others:
            ost = store.get_state(code, p["id"], p["token"])
            self.assertEqual(ost["phase"], "whoami_guess")
            self.assertEqual(ost["whoami_identity_text"], "Лион")
            self.assertIsNone(ost["whoami_guessed"])
            self.assertEqual(ost["whoami_votes"], [])
            for cand in ost["whoami_candidates"]:
                self.assertEqual(set(cand), {"id", "text", "author_name"})
        gst = store.get_state(code, guesser["id"], guesser["token"])
        self.assertEqual(gst["phase"], "whoami_guess")
        self.assertIsNone(gst["whoami_identity_text"])
        self.assertIsNone(gst["whoami_guessed"])
        self.assertIsNone(gst["whoami_guess"])
        self.assertEqual(gst["whoami_votes"], [])
        self.assertIsNone(gst["you"]["whoami_vote"])
        for cand in gst["whoami_candidates"]:
            self.assertEqual(set(cand), {"id", "text", "author_name"})
        # отгадывать может только отгадывающий и только из списка вариантов
        with self.assertRaises(GameError) as ctx:
            store.guess_whoami(code, s1["id"], s1["token"], s2["id"])
        self.assertEqual(ctx.exception.code, "forbidden")
        for bad in (None, "", "нет-такого", 5, [s2["id"]]):
            with self.assertRaises(GameError) as ctx:
                store.guess_whoami(code, guesser["id"], guesser["token"], bad)
            self.assertEqual((ctx.exception.code, ctx.exception.status), ("bad_request", 400), bad)
        # правильная догадка: +3 отгадывающему
        st = store.guess_whoami(code, guesser["id"], guesser["token"], s2["id"])
        self.assertEqual(st["phase"], "result")
        self.assertTrue(st["whoami_guessed"])
        self.assertFalse(st["whoami_timed_out"])
        self.assertEqual(st["whoami_identity_text"], "Лион")
        self.assertEqual(st["whoami_guess"], "Лион")
        self.assertEqual(st["whoami_winner_id"], guesser["id"])
        self.assertEqual(st["winner"], guesser["id"])
        self.assertEqual(st["result_reason"], "Победил P0: 3 очка за игру!")
        self.assertEqual(st["round_points"], [{"id": guesser["id"], "points": 3}])
        self.assertEqual(
            {p["id"]: p["score"] for p in st["players"]},
            {guesser["id"]: 3, s1["id"]: 0, s2["id"]: 0, s3["id"]: 0},
        )
        # шпионских данных в итогах «Кто я?» нет
        self.assertIsNone(st["spy_id"])
        self.assertIsNone(st["theme"])
        self.assertEqual(st["votes"], [])
        self.assertEqual(st["facts_summary"], [])
        # голоса раскрываются только в итогах
        votes = {v["voter_id"]: v for v in st["whoami_votes"]}
        self.assertEqual(len(st["whoami_votes"]), 3)
        self.assertEqual(votes[s1["id"]]["voter_name"], "P1")
        self.assertEqual(votes[s1["id"]]["candidate_id"], s3["id"])
        self.assertEqual(votes[s1["id"]]["candidate_text"], "Антимаг")
        self.assertEqual(votes[s2["id"]]["candidate_id"], s2["id"])
        self.assertEqual(votes[s2["id"]]["candidate_text"], "Лион")
        self.assertEqual(votes[s3["id"]]["candidate_id"], s2["id"])
        self.assertEqual(st["whoami_guesser_id"], guesser["id"])
        self.assertEqual(st["whoami_guesser_name"], "P0")
        self.assertEqual(st["whoami_candidates"][1]["text"], "Лион")
        # итог одинаково виден всем, а роль отгадывающего — только ему
        for p in players:
            rst = store.get_state(code, p["id"], p["token"])
            self.assertEqual(rst["phase"], "result")
            self.assertEqual(rst["winner"], guesser["id"])
            self.assertEqual(rst["result_reason"], "Победил P0: 3 очка за игру!")
            self.assertEqual(rst["whoami_identity_text"], "Лион")
            self.assertEqual(rst["whoami_guess"], "Лион")
            self.assertTrue(rst["whoami_guessed"])
            self.assertEqual(rst["you"]["is_whoami_guesser"], p["id"] == guesser["id"])
            self.assertEqual(rst["whoami_votes"], st["whoami_votes"])
            self.assertEqual(rst["round_points"], [{"id": guesser["id"], "points": 3}])

    def test_whoami_wrong_guess_gives_each_other_point_and_draw(self) -> None:
        store, clock, code, players, rng = self._whoami_room(3, guesser_index=0)
        guesser, (s1, s2) = whoami_players(players, players[0]["id"])
        submit_candidates(store, code, players, {s1["id"]: "Пудж", s2["id"]: "Лион"})
        store.vote_whoami(code, s1["id"], s1["token"], s1["id"])
        st = store.vote_whoami(code, s2["id"], s2["token"], s1["id"])
        self.assertEqual(st["phase"], "whoami_guess")
        st = store.get_state(code, s1["id"], s1["token"])
        self.assertEqual(st["whoami_identity_text"], "Пудж")
        # отгадывающий ошибается
        st = store.guess_whoami(code, guesser["id"], guesser["token"], s2["id"])
        self.assertEqual(st["phase"], "result")
        self.assertFalse(st["whoami_guessed"])
        self.assertFalse(st["whoami_timed_out"])
        self.assertEqual(st["whoami_guess"], "Лион")
        self.assertEqual(st["whoami_identity_text"], "Пудж")
        # при неверной догадке по очку получает каждый из остальных — ничья
        self.assertIsNone(st["whoami_winner_id"])
        self.assertEqual(st["winner"], "draw")
        self.assertEqual(st["result_reason"], "Ничья: P1, P2 — по 1 очку за игру!")
        self.assertEqual(
            {x["id"]: x["points"] for x in st["round_points"]}, {s1["id"]: 1, s2["id"]: 1},
        )
        self.assertEqual(
            {p["id"]: p["score"] for p in st["players"]},
            {guesser["id"]: 0, s1["id"]: 1, s2["id"]: 1},
        )
        # вторая попытка отгадать уже нельзя
        with self.assertRaises(GameError) as ctx:
            store.guess_whoami(code, guesser["id"], guesser["token"], s1["id"])
        self.assertEqual(ctx.exception.code, "conflict")

    def test_whoami_vote_tie_and_empty_votes_are_broken_by_rng(self) -> None:
        # ничья 1:1:1 — побеждает вариант, выбранный rng (spy_index=1 → второй в списке)
        store, clock, code, players, rng = self._whoami_room(4, guesser_index=0)
        guesser, others = whoami_players(players, players[0]["id"])
        s1, s2, s3 = others
        submit_candidates(store, code, players, {s1["id"]: "Пудж", s2["id"]: "Лион", s3["id"]: "Антимаг"})
        rng.spy_index = 1
        store.vote_whoami(code, s1["id"], s1["token"], s1["id"])
        store.vote_whoami(code, s2["id"], s2["token"], s2["id"])
        st = store.vote_whoami(code, s3["id"], s3["token"], s3["id"])
        self.assertEqual(st["phase"], "whoami_guess")
        st = store.get_state(code, s1["id"], s1["token"])
        self.assertEqual(st["whoami_identity_text"], "Лион")
        # если никто не проголосовал до таймаута, вариант тоже выбирается случайно
        store2, clock2, code2, players2, rng2 = self._whoami_room(3, guesser_index=0)
        g2, (a1, a2) = whoami_players(players2, players2[0]["id"])
        submit_candidates(store2, code2, players2, {a1["id"]: "Пудж", a2["id"]: "Лион"})
        rng2.spy_index = -1  # второй из двух вариантов
        clock2.advance(WHOAMI_VOTE_SECONDS)
        st = store2.get_state(code2, a1["id"], a1["token"])
        self.assertEqual(st["phase"], "whoami_guess")
        self.assertEqual(st["whoami_identity_text"], "Лион")
        gst = store2.get_state(code2, g2["id"], g2["token"])
        self.assertIsNone(gst["whoami_identity_text"])
        # при равенстве голосов 2:2 победитель тоже выбирается rng
        store3, clock3, code3, players3, rng3 = self._whoami_room(5, guesser_index=0)
        g3, rest3 = whoami_players(players3, players3[0]["id"])
        b1, b2, b3, b4 = rest3
        submit_candidates(store3, code3, players3, {
            b1["id"]: "Пудж", b2["id"]: "Лион", b3["id"]: "Антимаг", b4["id"]: "Тётка",
        })
        rng3.spy_index = 3  # третий в списке лидеров (b1 и b3) → вариант b3
        store3.vote_whoami(code3, b1["id"], b1["token"], b1["id"])
        store3.vote_whoami(code3, b2["id"], b2["token"], b1["id"])
        store3.vote_whoami(code3, b3["id"], b3["token"], b3["id"])
        st = store3.vote_whoami(code3, b4["id"], b4["token"], b3["id"])
        self.assertEqual(st["phase"], "whoami_guess")
        st = store3.get_state(code3, b1["id"], b1["token"])
        self.assertEqual(st["whoami_identity_text"], "Антимаг")

    def test_whoami_single_candidate_skips_vote_and_timeouts(self) -> None:
        store, clock, code, players, rng = self._whoami_room(3, guesser_index=0)
        guesser, (s1, s2) = whoami_players(players, players[0]["id"])
        st = store.submit_whoami_candidate(code, s1["id"], s1["token"], "Пудж")
        self.assertEqual(st["phase"], "whoami_submit")
        # s2 так и не прислал вариант — по таймауту единственный вариант сразу становится загаданным
        clock.advance(WHOAMI_SUBMIT_SECONDS)
        st = store.get_state(code, s1["id"], s1["token"])
        self.assertEqual(st["phase"], "whoami_guess")
        self.assertEqual(st["whoami_identity_text"], "Пудж")
        self.assertEqual(st["whoami_votes"], [])
        gst = store.get_state(code, guesser["id"], guesser["token"])
        self.assertIsNone(gst["whoami_identity_text"])
        self.assertEqual([c["text"] for c in gst["whoami_candidates"]], ["Пудж"])
        # s2, не успевший предложить вариант, всё равно увидит загаданное
        ost = store.get_state(code, s2["id"], s2["token"])
        self.assertEqual(ost["whoami_identity_text"], "Пудж")
        # отгадывающий не успел — по очку остальным
        clock.advance(WHOAMI_GUESS_SECONDS)
        st = store.get_state(code, guesser["id"], guesser["token"])
        self.assertEqual(st["phase"], "result")
        self.assertFalse(st["whoami_guessed"])
        self.assertTrue(st["whoami_timed_out"])
        self.assertIsNone(st["whoami_guess"])
        self.assertEqual(st["whoami_identity_text"], "Пудж")
        self.assertEqual(st["winner"], "draw")
        self.assertEqual(st["result_reason"], "Ничья: P1, P2 — по 1 очку за игру!")
        self.assertEqual(
            {p["id"]: p["score"] for p in st["players"]},
            {guesser["id"]: 0, s1["id"]: 1, s2["id"]: 1},
        )
        self.assertEqual(
            {x["id"]: x["points"] for x in st["round_points"]}, {s1["id"]: 1, s2["id"]: 1},
        )

    def test_whoami_vote_timeout_picks_leader(self) -> None:
        store, clock, code, players, rng = self._whoami_room(4, guesser_index=0)
        guesser, others = whoami_players(players, players[0]["id"])
        s1, s2, s3 = others
        submit_candidates(store, code, players, {s1["id"]: "Пудж", s2["id"]: "Лион", s3["id"]: "Антимаг"})
        store.vote_whoami(code, s1["id"], s1["token"], s2["id"])
        clock.advance(WHOAMI_VOTE_SECONDS)
        st = store.get_state(code, s1["id"], s1["token"])
        self.assertEqual(st["phase"], "whoami_guess")
        self.assertEqual(st["whoami_identity_text"], "Лион")  # у Лиона 1 голос, у остальных 0
        gst = store.get_state(code, guesser["id"], guesser["token"])
        self.assertIsNone(gst["whoami_identity_text"])
        # не успевшие проголосовать не мешают: отгадывающий угадывает
        st = store.guess_whoami(code, guesser["id"], guesser["token"], s2["id"])
        self.assertEqual(st["phase"], "result")
        self.assertTrue(st["whoami_guessed"])
        self.assertEqual(st["winner"], guesser["id"])
        self.assertEqual({v["voter_id"]: v["candidate_id"] for v in st["whoami_votes"]}, {s1["id"]: s2["id"]})

    def test_whoami_no_candidates_draw(self) -> None:
        store, clock, code, players, rng = self._whoami_room(3, guesser_index=0)
        clock.advance(WHOAMI_SUBMIT_SECONDS)
        st = store.get_state(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["phase"], "result")
        self.assertIsNone(st["whoami_guess"])
        self.assertIsNone(st["whoami_guessed"])
        self.assertFalse(st["whoami_timed_out"])
        self.assertEqual(st["winner"], "draw")
        self.assertIsNone(st["whoami_winner_id"])
        self.assertEqual(st["result_reason"], "Никто не предложил варианты — игра без результата.")
        self.assertEqual(st["round_points"], [])
        self.assertEqual([p["score"] for p in st["players"]], [0, 0, 0])
        # в лобби из такого результата вернуться можно
        st = store.to_lobby(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["phase"], "lobby")
        self.assertEqual(st["notice"], "")

    # ------------------------------------------------------------------ #
    #  Выход игроков                                                      #
    # ------------------------------------------------------------------ #

    def test_whoami_leave_guesser_cancels_game(self) -> None:
        for stage in ("whoami_submit", "whoami_vote", "whoami_guess"):
            with self.subTest(stage=stage):
                store, clock, code, players, rng = self._whoami_room(4, guesser_index=0)
                guesser, others = whoami_players(players, players[0]["id"])
                s1, s2, s3 = others
                if stage != "whoami_submit":
                    submit_candidates(store, code, players, {
                        s1["id"]: "Пудж", s2["id"]: "Лион", s3["id"]: "Антимаг",
                    })
                if stage == "whoami_guess":
                    store.vote_whoami(code, s1["id"], s1["token"], s1["id"])
                    store.vote_whoami(code, s2["id"], s2["token"], s1["id"])
                    store.vote_whoami(code, s3["id"], s3["token"], s1["id"])
                self.assertEqual(store._rooms[code].phase, stage)
                res = store.leave_room(code, guesser["id"], guesser["token"])
                self.assertFalse(res.get("closed"))
                room = store._rooms[code]
                self.assertEqual(room.phase, "lobby")
                self.assertEqual(room.notice, "Игра отменена: отгадывающий вышел из комнаты.")
                self.assertEqual(room.mode, "whoami")
                st = store.get_state(code, s1["id"], s1["token"])
                self.assertEqual(st["phase"], "lobby")
                self.assertEqual(st["whoami_candidates"], [])
                self.assertIsNone(st["whoami_guesser_id"])
                self.assertIsNone(st["whoami_identity_text"])
                self.assertEqual(st["round_number"], 1)
                self.assertEqual([p["score"] for p in st["players"]], [0, 0, 0])
                # хост перешёл к s1, новый раунд запускается без проблем
                self.assertEqual(st["host_id"], s1["id"])
                st2 = store.start_round(code, s1["id"], s1["token"])
                self.assertEqual(st2["phase"], "whoami_submit")
                self.assertEqual(st2["round_number"], 2)
                self.assertEqual(st2["notice"], "")

    def test_whoami_leave_suggester_drops_candidate_and_vote(self) -> None:
        store, clock, code, players, rng = self._whoami_room(5, guesser_index=0)
        guesser, others = whoami_players(players, players[0]["id"])
        s1, s2, s3, s4 = others
        submit_candidates(store, code, players, {
            s1["id"]: "Пудж", s2["id"]: "Лион", s3["id"]: "Антимаг", s4["id"]: "Тётка",
        })
        self.assertEqual(store._rooms[code].phase, "whoami_vote")
        store.vote_whoami(code, s1["id"], s1["token"], s3["id"])
        store.vote_whoami(code, s2["id"], s2["token"], s3["id"])
        # s3 выходит: его вариант исчезает, голоса за него сгорают, фаза остаётся голосованием
        store.leave_room(code, s3["id"], s3["token"])
        room = store._rooms[code]
        self.assertEqual(room.phase, "whoami_vote")
        self.assertEqual([c["text"] for c in room.whoami_candidates], ["Пудж", "Лион", "Тётка"])
        self.assertEqual(room.whoami_votes, {})
        st = store.get_state(code, s1["id"], s1["token"])
        self.assertEqual(st["whoami_candidates"], [
            {"id": s1["id"], "text": "Пудж", "author_name": "P1"},
            {"id": s2["id"], "text": "Лион", "author_name": "P2"},
            {"id": s4["id"], "text": "Тётка", "author_name": "P4"},
        ])
        self.assertIsNone(st["you"]["whoami_vote"])
        self.assertEqual(st["whoami_voted_count"], 0)
        self.assertEqual(st["whoami_suggesters_total"], 3)
        # голос за исчезнувший вариант не принимается
        with self.assertRaises(GameError) as ctx:
            store.vote_whoami(code, s1["id"], s1["token"], s3["id"])
        self.assertEqual(ctx.exception.code, "bad_request")
        # голоса за оставшиеся варианты снова работают, и после всех голосов выбирается «Пудж»
        store.vote_whoami(code, s1["id"], s1["token"], s1["id"])
        store.vote_whoami(code, s2["id"], s2["token"], s1["id"])
        st = store.vote_whoami(code, s4["id"], s4["token"], s1["id"])
        self.assertEqual(st["phase"], "whoami_guess")
        st = store.get_state(code, s2["id"], s2["token"])
        self.assertEqual(st["whoami_identity_text"], "Пудж")
        # уход ещё одного участника в фазе отгадывания не ломает игру (осталось 3)
        store.leave_room(code, s4["id"], s4["token"])
        self.assertEqual(store._rooms[code].phase, "whoami_guess")
        st = store.get_state(code, s1["id"], s1["token"])
        self.assertEqual(st["whoami_identity_text"], "Пудж")
        gst = store.get_state(code, guesser["id"], guesser["token"])
        self.assertIsNone(gst["whoami_identity_text"])
        # отгадывающий угадывает «Пудж» — очко только ему
        st = store.guess_whoami(code, guesser["id"], guesser["token"], s1["id"])
        self.assertEqual(st["phase"], "result")
        self.assertTrue(st["whoami_guessed"])
        self.assertEqual(st["round_points"], [{"id": guesser["id"], "points": 3}])
        # s4 вышел до итогов, поэтому в раскрытых голосах остались только оставшиеся
        self.assertEqual([v["voter_id"] for v in st["whoami_votes"]], [s1["id"], s2["id"]])
        # новый раунд: если во время отгадывания уходит не-отгадывающий и игроков становится < 3 — отмена
        st = store.start_round(code, guesser["id"], guesser["token"])
        self.assertEqual(st["phase"], "whoami_submit")
        self.assertEqual(st["whoami_guesser_id"], guesser["id"])  # rng снова выбирает P0
        submit_candidates(store, code, players, {s1["id"]: "Пудж", s2["id"]: "Лион"})
        store.vote_whoami(code, s1["id"], s1["token"], s1["id"])
        st = store.vote_whoami(code, s2["id"], s2["token"], s1["id"])
        self.assertEqual(st["phase"], "whoami_guess")
        res = store.leave_room(code, s2["id"], s2["token"])
        self.assertFalse(res.get("closed"))
        room = store._rooms[code]
        self.assertEqual(room.phase, "lobby")
        self.assertEqual(room.notice, f"Игра отменена: игроков осталось меньше {MIN_PLAYERS}.")
        self.assertEqual(room.mode, "whoami")
        self.assertEqual(len(room.players), 2)
        # очки, набранные в прошлом раунде, сохранились
        self.assertEqual({p.name: p.score for p in room.players}, {"P0": 3, "P1": 0})

    # ------------------------------------------------------------------ #
    #  Итоги, лобби и изоляция режимов                                    #
    # ------------------------------------------------------------------ #

    def test_whoami_to_lobby_second_round_and_cumulative_scoring(self) -> None:
        store, clock, code, players, rng = self._whoami_room(3, guesser_index=0)
        guesser, (s1, s2) = whoami_players(players, players[0]["id"])
        submit_candidates(store, code, players, {s1["id"]: "Пудж", s2["id"]: "Лион"})
        store.vote_whoami(code, s1["id"], s1["token"], s1["id"])
        store.vote_whoami(code, s2["id"], s2["token"], s1["id"])
        st = store.guess_whoami(code, guesser["id"], guesser["token"], s1["id"])
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["winner"], guesser["id"])
        # в лобби может вернуть только хост
        with self.assertRaises(GameError) as ctx:
            store.to_lobby(code, s1["id"], s1["token"])
        self.assertEqual(ctx.exception.code, "forbidden")
        # второй раунд подряд (без лобби): отгадывающий — P1, очки копятся
        rng.spy_index = 1
        st = store.start_round(code, guesser["id"], guesser["token"])
        self.assertEqual(st["round_number"], 2)
        self.assertEqual(st["phase"], "whoami_submit")
        self.assertEqual(st["whoami_guesser_id"], s1["id"])
        self.assertEqual(st["whoami_candidates"], [])
        self.assertEqual(st["whoami_votes"], [])
        self.assertEqual(st["whoami_submitted_count"], 0)
        self.assertEqual(st["whoami_submitted_ids"], [])
        self.assertIsNone(st["whoami_identity_text"])
        self.assertIsNone(st["whoami_guess"])
        self.assertIsNone(st["whoami_guessed"])
        self.assertIsNone(st["whoami_winner_id"])
        self.assertEqual(st["round_points"], [])
        self.assertEqual(st["winner"], None)
        self.assertEqual(st["result_reason"], "")
        self.assertEqual([p["score"] for p in st["players"]], [3, 0, 0])
        # P1 отгадывает, варианты дают P0 и P2; побеждает вариант «Лион» (2 голоса)
        submit_candidates(store, code, [guesser, s2], {guesser["id"]: "Пудж", s2["id"]: "Лион"})
        store.vote_whoami(code, guesser["id"], guesser["token"], s2["id"])
        st = store.vote_whoami(code, s2["id"], s2["token"], s2["id"])
        self.assertEqual(st["phase"], "whoami_guess")
        # P1 ошибается: по очку P0 и P2; в этой игре ничья, но по сумме очков впереди P0 (4)
        st = store.guess_whoami(code, s1["id"], s1["token"], guesser["id"])
        self.assertEqual(st["phase"], "result")
        self.assertFalse(st["whoami_guessed"])
        self.assertEqual(st["whoami_guess"], "Пудж")
        self.assertEqual(st["whoami_identity_text"], "Лион")
        self.assertEqual(st["winner"], "draw")
        self.assertIsNone(st["whoami_winner_id"])
        self.assertEqual(st["result_reason"], "Ничья: P0, P2 — по 1 очку за игру!")
        self.assertEqual(
            {x["id"]: x["points"] for x in st["round_points"]}, {guesser["id"]: 1, s2["id"]: 1},
        )
        self.assertEqual([p["score"] for p in st["players"]], [4, 0, 1])
        # возврат в лобби сохраняет очки и игру, но чистит поля раунда
        st = store.to_lobby(code, guesser["id"], guesser["token"])
        self.assertEqual(st["phase"], "lobby")
        self.assertEqual(st["mode"], "whoami")
        self.assertEqual(st["round_number"], 2)
        self.assertEqual([p["score"] for p in st["players"]], [4, 0, 1])
        self.assertEqual(st["whoami_candidates"], [])
        self.assertIsNone(st["whoami_guesser_id"])
        self.assertIsNone(st["whoami_guesser_name"])
        self.assertIsNone(st["whoami_identity_text"])
        self.assertIsNone(st["whoami_guess"])
        self.assertIsNone(st["whoami_guessed"])
        self.assertIsNone(st["whoami_winner_id"])
        self.assertEqual(st["whoami_votes"], [])
        self.assertEqual(st["round_points"], [])
        self.assertEqual(st["result_reason"], "")

    def test_whoami_other_modes_isolated_and_themes_untouched(self) -> None:
        store, clock, code, players, rng = self._whoami_room(3, guesser_index=0)
        guesser, (s1, s2) = whoami_players(players, players[0]["id"])
        # шпионские и фактовые действия недоступны в «Кто я?»
        for call in (
            lambda: store.begin_voting(code, guesser["id"], guesser["token"]),
            lambda: store.advance_turn(code, guesser["id"], guesser["token"]),
            lambda: store.guess_theme(code, guesser["id"], guesser["token"], "Пудж"),
            lambda: store.judge_guess(code, guesser["id"], guesser["token"], True),
            lambda: store.cast_vote(code, s1["id"], s1["token"], s2["id"]),
            lambda: store.submit_facts(code, s1["id"], s1["token"], claims_for("P1"), 0),
            lambda: store.guess_lie(code, s1["id"], s1["token"], 0),
            lambda: store.next_fact(code, guesser["id"], guesser["token"]),
        ):
            with self.assertRaises(GameError) as ctx:
                call()
            self.assertEqual(ctx.exception.code, "conflict")
        # в whoami нет шпионских и фактовых полей
        st = store.get_state(code, s1["id"], s1["token"])
        self.assertIsNone(st["spy_id"])
        self.assertIsNone(st["theme"])
        self.assertIsNone(st["you"]["role"])
        self.assertEqual(st["votes"], [])
        self.assertEqual(st["fact_claims"], [])
        self.assertEqual(st["facts_summary"], [])
        # проводим раунд «Кто я?» до конца — темы не расходуются
        submit_candidates(store, code, players, {s1["id"]: "Пудж", s2["id"]: "Лион"})
        store.vote_whoami(code, s1["id"], s1["token"], s1["id"])
        store.vote_whoami(code, s2["id"], s2["token"], s1["id"])
        st = store.guess_whoami(code, guesser["id"], guesser["token"], s1["id"])
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["themes_left"], len(TEST_THEMES))
        self.assertEqual(st["themes_total"], len(TEST_THEMES))
        self.assertEqual(store.used_theme_ids(), [])
        # возвращаемся в лобби, переключаемся на шпиона — очки сброшены, whoami-поля пусты
        store.to_lobby(code, guesser["id"], guesser["token"])
        st = store.set_mode(code, guesser["id"], guesser["token"], "spy")
        self.assertEqual(st["mode"], "spy")
        self.assertEqual([x["score"] for x in st["players"]], [0, 0, 0])
        st = store.start_round(code, guesser["id"], guesser["token"])
        self.assertEqual(st["phase"], "playing")
        self.assertEqual(st["themes_left"], len(TEST_THEMES) - 1)
        self.assertEqual(store.used_theme_ids(), [TEST_THEMES[0]["id"]])
        self.assertEqual(st["whoami_candidates"], [])
        self.assertIsNone(st["whoami_guesser_id"])
        self.assertIsNone(st["whoami_identity_text"])
        self.assertIsNone(st["whoami_guess"])
        self.assertIsNone(st["whoami_guessed"])
        self.assertEqual(st["whoami_votes"], [])
        self.assertIsNone(st["you"]["is_whoami_guesser"])
        self.assertIsNone(st["you"]["whoami_candidate"])
        self.assertIsNone(st["you"]["whoami_vote"])
        # в шпионе и фактах whoami-действия недоступны
        with self.assertRaises(GameError) as ctx:
            store.submit_whoami_candidate(code, s1["id"], s1["token"], "Пудж")
        self.assertEqual(ctx.exception.code, "conflict")
        with self.assertRaises(GameError) as ctx:
            store.vote_whoami(code, s1["id"], s1["token"], s1["id"])
        self.assertEqual(ctx.exception.code, "conflict")
        with self.assertRaises(GameError) as ctx:
            store.guess_whoami(code, s1["id"], s1["token"], s1["id"])
        self.assertEqual(ctx.exception.code, "conflict")
        code_f, players_f = make_room(store, 3, prefix="F")
        start_facts(store, code_f, players_f)
        st = store.get_state(code_f, players_f[0]["id"], players_f[0]["token"])
        self.assertEqual(st["whoami_candidates"], [])
        self.assertIsNone(st["whoami_guesser_id"])
        self.assertIsNone(st["whoami_identity_text"])
        self.assertEqual(st["whoami_votes"], [])
        self.assertIsNone(st["you"]["is_whoami_guesser"])
        with self.assertRaises(GameError) as ctx:
            store.submit_whoami_candidate(code_f, players_f[0]["id"], players_f[0]["token"], "Пудж")
        self.assertEqual(ctx.exception.code, "conflict")
        with self.assertRaises(GameError) as ctx:
            store.guess_whoami(code_f, players_f[0]["id"], players_f[0]["token"], players_f[0]["id"])
        self.assertEqual(ctx.exception.code, "conflict")
        # и обратно: из фактов в whoami (через новую комнату — в активной игре режим не сменить)
        code_w, players_w = make_room(store, 3, prefix="W")
        store.set_mode(code_w, players_w[0]["id"], players_w[0]["token"], "facts")
        store.set_mode(code_w, players_w[0]["id"], players_w[0]["token"], "whoami")
        st = store.start_round(code_w, players_w[0]["id"], players_w[0]["token"])
        self.assertEqual(st["phase"], "whoami_submit")
        self.assertIsNone(st["you"]["facts"])
        self.assertEqual(st["fact_claims"], [])
        self.assertEqual(st["facts_summary"], [])
        # в активной фактовой игре режим не сменить
        with self.assertRaises(GameError) as ctx:
            store.set_mode(code_f, players_f[0]["id"], players_f[0]["token"], "whoami")
        self.assertEqual(ctx.exception.code, "conflict")

    def test_new_player_cannot_join_mid_whoami_game(self) -> None:
        for stage in ("whoami_submit", "whoami_vote", "whoami_guess"):
            with self.subTest(stage=stage):
                store, clock, code, players, rng = self._whoami_room(3, guesser_index=0)
                guesser, (s1, s2) = whoami_players(players, players[0]["id"])
                if stage != "whoami_submit":
                    submit_candidates(store, code, players, {s1["id"]: "Пудж", s2["id"]: "Лион"})
                if stage == "whoami_guess":
                    store.vote_whoami(code, s1["id"], s1["token"], s1["id"])
                    store.vote_whoami(code, s2["id"], s2["token"], s1["id"])
                self.assertEqual(store._rooms[code].phase, stage)
                with self.assertRaises(GameError) as ctx:
                    store.join_room(code, "Late")
                self.assertEqual(ctx.exception.code, "conflict")
                self.assertEqual(len(store._rooms[code].players), 3)


# ====================================================================== #
#  Колода «Dota-крокодил»                                                #
# ====================================================================== #

class CrocodileBankTests(unittest.TestCase):
    def test_bank_structure_categories_and_names(self) -> None:
        self.assertEqual(len(CROCODILE_WORDS), 90)
        self.assertEqual(len(CROCODILE_BY_ID), 90)
        ids = [w["id"] for w in CROCODILE_WORDS]
        self.assertEqual(len(set(ids)), 90)
        self.assertEqual(list(CROCODILE_BY_ID), ids)
        self.assertEqual(
            Counter(w["difficulty"] for w in CROCODILE_WORDS),
            {"easy": 30, "medium": 30, "hard": 30},
        )
        self.assertEqual(CROCODILE_DIFFICULTIES, {"easy": "Лёгкий", "medium": "Средний", "hard": "Сложный"})
        self.assertEqual(CROCODILE_CATEGORIES, {
            "heroes": "Герои",
            "items": "Предметы",
            "abilities": "Способности",
            "creeps": "Крипы и боссы",
            "map": "Объекты на карте",
            "runes": "Руны",
            "mechanics": "Варды и механики",
            "neutrals": "Нейтральные артефакты",
            "scenes": "Сценки",
        })
        self.assertEqual(Counter(w["category"] for w in CROCODILE_WORDS), {
            "items": 26, "heroes": 20, "abilities": 12, "scenes": 8, "neutrals": 6,
            "creeps": 5, "map": 5, "runes": 4, "mechanics": 4,
        })
        # удалённые категории не вернулись
        self.assertNotIn("memes", CROCODILE_CATEGORIES)
        self.assertNotIn("Мемы и сленг", CROCODILE_CATEGORIES.values())
        self.assertNotIn("Сценки и мемы", CROCODILE_CATEGORIES.values())
        for w in CROCODILE_WORDS:
            self.assertEqual(w["category_label"], CROCODILE_CATEGORIES[w["category"]], w["id"])
            self.assertEqual(w["difficulty_label"], CROCODILE_DIFFICULTIES[w["difficulty"]], w["id"])
            # формат названия: по-русски, затем английское в скобках
            self.assertRegex(w["name"], r"^[^(]+ \([^()]+\)$", w["id"])
            self.assertIsInstance(w["aliases"], list)
            self.assertTrue(w["aliases"], w["id"])
            self.assertTrue(w["accepted"], w["id"])
            self.assertEqual(len(w["accepted"]), len(set(w["accepted"])), w["id"])
            for alias in w["accepted"]:
                self.assertTrue(alias, w["id"])
                self.assertEqual(alias, normalize_answer(alias), w["id"])
            ru, en = str(w["name"]).rsplit(" (", 1)
            self.assertIn(normalize_answer(ru), w["accepted"], w["id"])
            self.assertIn(normalize_answer(en[:-1]), w["accepted"], w["id"])

    def test_scenes_only_hard_and_exact_list(self) -> None:
        scenes = [w for w in CROCODILE_WORDS if w["category"] == "scenes"]
        self.assertEqual(len(scenes), 8)
        self.assertTrue(all(w["difficulty"] == "hard" for w in scenes))
        self.assertEqual([w["name"] for w in scenes], [
            "Оффлейнер в лесу (Offlaner in the jungle)",
            "Течис заминировал фонтан (Techies mined the fountain)",
            "Ганк с смоком (Smoke gank)",
            "Купи БКБ (Buy BKB)",
            "Умер без байбека (Died without buyback)",
            "Нафидил (Fed)",
            "Украл аегис (Stole Aegis)",
            "Миссклик (Misclick)",
        ])
        self.assertEqual([w["id"] for w in scenes], [
            "offlaner_in_jungle", "techies_mined_fountain", "smoke_gank", "buy_bkb",
            "died_without_buyback", "fed", "stole_aegis", "misclick",
        ])

    def test_patch_742_neutrals_and_no_cycled_out_items(self) -> None:
        neutrals = [w for w in CROCODILE_WORDS if w["category"] == "neutrals"]
        self.assertEqual(
            {w["id"] for w in neutrals},
            {"red_ledger", "brick", "balmhook", "vile_phial", "helm_of_the_hivemind", "chipped_vest"},
        )
        self.assertTrue(all(w["difficulty"] == "hard" for w in neutrals))
        neutral_names = " | ".join(
            str(w["name"]).casefold() + " " + " ".join(w["aliases"]).casefold() for w in neutrals
        )
        for banned in (
            "medallion of courage", "trusty shovel", "philosopher", "pupil",
            "ocean heart", "royal jelly", "spell prism",
        ):
            self.assertNotIn(banned, neutral_names, banned)
        all_text = " ".join(
            str(w["name"]).casefold() + " " + " ".join(w["aliases"]).casefold() for w in CROCODILE_WORDS
        )
        for banned in (
            "medallion of courage", "trusty shovel", "philosopher", "pupil",
            "ocean heart", "royal jelly", "spell prism", "necronomicon", "stout shield",
            "poor man", "iron talon", "ring of aquila",
        ):
            self.assertNotIn(banned, all_text, banned)

    def test_aliases_accept_slang_spelling_and_normalization(self) -> None:
        cases = {
            "euls_scepter": [
                "еул", "ЕУЛ", "  еул  ", "Eul's Scepter of Divinity", "euls scepter of divinity",
                "Eul’s Scepter of Divinity!", "EUL'S SCEPTER OF DIVINITY", "eul", "euls", "юл", "еулс",
            ],
            "abyssal_blade": [
                "абик", "АБИК", "абисал", "Абисал!", "абиссал", "Абиссал", "Abissal", "abissal",
                "Abyssal Blade", "abyssal blade", "абизал", "абиссал блейд", "Абик!",
            ],
            "aegis": ["аегис", "Аегис", "Aegis of the Immortal", "aegis", "эгида", "Эгида"],
            "aghanims_scepter": ["аган", "Aghanim's Scepter", "aghanims scepter", "Аган!"],
            "linkens_sphere": ["линка", "Linken's Sphere", "linkens sphere", "линкенс сфера"],
            "io": ["ио", "Ио", "io", "IO", "висп", "Wisp"],
            "smoke_of_deceit": ["смок", "Smoke of Deceit"],
            "ghost_scepter": ["гост", "Ghost Scepter"],
            "lotus_orb": ["лотус", "Lotus Orb"],
            "pudge": ["пудж", "Pudge", "мясник"],
            "drum_of_endurance": ["драм", "барабан", "Drum of Endurance"],
            "misclick": ["миссклик", "misclick", "Мисклик"],
        }
        for wid, guesses in cases.items():
            word = CROCODILE_BY_ID[wid]
            for guess in guesses:
                with self.subTest(word=wid, guess=guess):
                    self.assertTrue(is_correct_guess(word, guess))
        # слишком короткие/другие слова не принимаются
        self.assertFalse(is_correct_guess(CROCODILE_BY_ID["euls_scepter"], "еу"))
        self.assertFalse(is_correct_guess(CROCODILE_BY_ID["abyssal_blade"], "аби"))
        self.assertFalse(is_correct_guess(CROCODILE_BY_ID["pudge"], ""))
        self.assertFalse(is_correct_guess(CROCODILE_BY_ID["pudge"], "   !!! "))
        self.assertFalse(is_correct_guess(CROCODILE_BY_ID["pudge"], "Акс"))
        self.assertFalse(is_correct_guess(CROCODILE_BY_ID["euls_scepter"], "Eul's Scepter of Ice"))
        self.assertFalse(is_correct_guess(CROCODILE_BY_ID["euls_scepter"], "Eul's Scepter of"))

    def test_normalize_answer_and_public_word(self) -> None:
        self.assertEqual(normalize_answer("  Eul’s  Scepter of Divinity! "), "euls scepter of divinity")
        self.assertEqual(normalize_answer("Ёлка, ёж и ЁЖИК"), "елка еж и ежик")
        self.assertEqual(normalize_answer("Aghanim's_Scepter"), "aghanims scepter")
        self.assertEqual(normalize_answer("..."), "")
        word = CROCODILE_BY_ID["euls_scepter"]
        pub = public_word(word)
        self.assertEqual(pub, {
            "id": "euls_scepter",
            "name": "Еул (Eul's Scepter of Divinity)",
            "category": "items",
            "category_label": "Предметы",
            "difficulty": "hard",
            "difficulty_label": "Сложный",
        })
        self.assertNotIn("accepted", pub)
        self.assertNotIn("aliases", pub)

    def test_clue_violation_rules(self) -> None:
        b = CROCODILE_BY_ID
        # точное слово, однокоренные, синонимы и английские варианты запрещены
        for text in (
            "Пудж", "пуджа", "пуджик", "Pudge", "PUDGE", "Это мясник с крюком",
            "ну пудж!", "пуджем", "пуджей",
        ):
            self.assertTrue(clue_violates(b["pudge"], text), text)
        # обычные слова и окончания вне списка не блокируются
        for text in ("пудинг", "крюк и мясо", "Толстый герой с крюком", "топор"):
            self.assertFalse(clue_violates(b["pudge"], text), text)
        # фразы-синонимы из нескольких слов
        self.assertTrue(clue_violates(b["euls_scepter"], "Это eul's scepter of divinity"))
        self.assertTrue(clue_violates(b["euls_scepter"], "просто еул"))
        self.assertTrue(clue_violates(b["euls_scepter"], "еулс"))
        self.assertTrue(clue_violates(b["euls_scepter"], "еула"))
        self.assertFalse(clue_violates(b["euls_scepter"], "еулка"))
        self.assertFalse(clue_violates(b["euls_scepter"], "скипетр"))
        self.assertTrue(clue_violates(b["aegis"], "украл аегис"))
        self.assertTrue(clue_violates(b["aegis"], "эгида"))
        self.assertFalse(clue_violates(b["aegis"], "щит"))
        self.assertTrue(clue_violates(b["drum_of_endurance"], "Драм"))
        self.assertTrue(clue_violates(b["drum_of_endurance"], "барабан"))
        self.assertFalse(clue_violates(b["drum_of_endurance"], "драмка"))
        self.assertFalse(clue_violates(b["drum_of_endurance"], "барабанит"))
        # короткие алиасы из двух букв ловятся только целиком
        self.assertTrue(clue_violates(b["io"], "ио"))
        self.assertTrue(clue_violates(b["io"], "io"))
        self.assertTrue(clue_violates(b["io"], "висп"))
        self.assertFalse(clue_violates(b["io"], "ион"))
        self.assertTrue(clue_violates(b["crystal_maiden"], "cm"))
        self.assertFalse(clue_violates(b["crystal_maiden"], "cmy"))
        self.assertFalse(clue_violates(b["crystal_maiden"], "комната"))
        self.assertTrue(clue_violates(b["crystal_maiden"], "кристалка"))
        self.assertTrue(clue_violates(b["anti_mage"], "am"))
        self.assertFalse(clue_violates(b["anti_mage"], "among"))
        # пустой текст подсказкой не считается
        self.assertFalse(clue_violates(b["pudge"], ""))
        self.assertFalse(clue_violates(b["pudge"], "   ...  "))


# ====================================================================== #
#  Режим «Dota-крокодил»                                                 #
# ====================================================================== #

def start_croc(store: GameStore, code: str, players: list[dict], *, switch_mode: bool = True) -> dict:
    """Переключает комнату в «Dota-крокодил» и запускает игру."""
    if switch_mode:
        store.set_mode(code, players[0]["id"], players[0]["token"], "croc")
    return store.start_round(code, players[0]["id"], players[0]["token"])


def croc_explainer(players: list[dict], st: dict) -> dict:
    return next(p for p in players if p["id"] == st["croc_explainer_id"])


def croc_guessers(players: list[dict], st: dict) -> list[dict]:
    return [p for p in players if p["id"] != st["croc_explainer_id"]]


def croc_secret_word(store: GameStore, code: str, players: list[dict], st: dict) -> dict:
    """Секретное слово хода — читаем из состояния ведущего."""
    expl = croc_explainer(players, st)
    est = store.get_state(code, expl["id"], expl["token"])
    return est["you"]["croc_word"]


def store_scores(store: GameStore, code: str) -> dict[str, int]:
    """Набранные очки игроков комнаты (только ненулевые)."""
    room = store._rooms[code]
    return {p.id: p.score for p in room.players if p.score}


def croc_correct_variant(word: dict, index: int = 0) -> str:
    """Вариант верного ответа с другим регистром, пробелами и пунктуацией."""
    alias = str(CROCODILE_BY_ID[word["id"]]["accepted"][index])
    return "  " + alias.upper() + "! "


class CrocModeTests(unittest.TestCase):
    def _croc_room(self, count: int = 3, theme_index: int = 0):
        rng = ScriptedRng(theme_index=theme_index, spy_index=0, random_value=0.0)
        store, clock = make_store(rng=rng)
        code, players = make_room(store, count)
        st = start_croc(store, code, players)
        return store, clock, code, players, rng, st

    # ------------------------------------------------------------------ #
    #  Выбор игры и старт                                                  #
    # ------------------------------------------------------------------ #

    def test_set_mode_croc_host_only_and_switch(self) -> None:
        store, _ = make_store()
        code, players = make_room(store, 3)
        with self.assertRaises(GameError) as ctx:
            store.set_mode(code, players[1]["id"], players[1]["token"], "croc")
        self.assertEqual(ctx.exception.code, "forbidden")
        for bad in ("", "CROC", "crocodile", "dota-croc", None, 7, ["croc"]):
            with self.assertRaises(GameError) as ctx:
                store.set_mode(code, players[0]["id"], players[0]["token"], bad)
            self.assertEqual((ctx.exception.code, ctx.exception.status), ("bad_request", 400), bad)
        st = store.set_mode(code, players[0]["id"], players[0]["token"], "croc")
        self.assertEqual(st["mode"], "croc")
        self.assertEqual(st["mode_label"], "Dota-крокодил")
        self.assertEqual(st["phase"], "lobby")
        # та же игра повторно — без сброса очков
        room = store._rooms[code]
        room.players[0].score = 4
        st = store.set_mode(code, players[0]["id"], players[0]["token"], "croc")
        self.assertEqual(st["players"][0]["score"], 4)
        # смена игры сбрасывает очки и номер раунда
        room.round_number = 2
        st = store.set_mode(code, players[0]["id"], players[0]["token"], "spy")
        self.assertEqual(st["mode"], "spy")
        self.assertEqual(st["players"][0]["score"], 0)
        self.assertEqual(room.round_number, 0)
        store.set_mode(code, players[0]["id"], players[0]["token"], "croc")
        start_croc(store, code, players, switch_mode=False)
        for other_mode in ("spy", "facts", "whoami", "croc"):
            with self.assertRaises(GameError) as ctx:
                store.set_mode(code, players[0]["id"], players[0]["token"], other_mode)
            self.assertEqual(ctx.exception.code, "conflict")

    def test_croc_start_requires_host_and_min_players(self) -> None:
        store, _ = make_store(rng=ScriptedRng(theme_index=0, spy_index=0))
        code, players = make_room(store, 2)
        store.set_mode(code, players[0]["id"], players[0]["token"], "croc")
        with self.assertRaises(GameError) as ctx:
            store.start_round(code, players[0]["id"], players[0]["token"])
        self.assertEqual(ctx.exception.code, "not_enough_players")
        code2, players2 = make_room(store, 3, prefix="Q")
        store.set_mode(code2, players2[0]["id"], players2[0]["token"], "croc")
        with self.assertRaises(GameError) as ctx:
            store.start_round(code2, players2[1]["id"], players2[1]["token"])
        self.assertEqual(ctx.exception.code, "forbidden")
        st = store.start_round(code2, players2[0]["id"], players2[0]["token"])
        self.assertEqual(st["phase"], "croc_clue")
        self.assertEqual(st["round_number"], 1)
        self.assertEqual(st["croc_total"], CROC_WORDS_PER_GAME)
        self.assertEqual(st["croc_turn"], 1)
        self.assertEqual(st["croc_total"], 5)
        self.assertEqual(st["croc_explainer_id"], players2[0]["id"])
        self.assertEqual(st["croc_explainer_name"], "Q0")
        self.assertEqual(st["croc_feed"], [])
        self.assertIsNone(st["croc_word"])
        self.assertIsNone(st["croc_guessed_by_id"])
        self.assertIsNone(st["croc_guessed_by_name"])
        self.assertIs(st["croc_timed_out"], False)
        self.assertIs(st["croc_skipped"], False)
        self.assertIsNone(st["croc_winner_id"])
        self.assertEqual(st["croc_summary"], [])
        self.assertEqual(st["croc_constraints"], {
            "words_per_game": CROC_WORDS_PER_GAME,
            "clue_seconds": CROC_CLUE_SECONDS,
            "reveal_seconds": CROC_REVEAL_SECONDS,
            "clue_max_len": CROC_CLUE_MAX_LEN,
            "guess_max_len": CROC_GUESS_MAX_LEN,
            "points_guesser": CROC_POINTS_GUESSER,
            "points_explainer": CROC_POINTS_EXPLAINER,
            "draw_w": CROC_DRAW_W,
            "draw_h": CROC_DRAW_H,
            "draw_colors": CROC_DRAW_COLORS,
            "draw_min_width": CROC_DRAW_MIN_WIDTH,
            "draw_max_width": CROC_DRAW_MAX_WIDTH,
            "draw_max_strokes": CROC_DRAW_MAX_STROKES,
            "draw_max_points": CROC_DRAW_MAX_POINTS,
            "draw_max_points_per_request": CROC_DRAW_MAX_POINTS_PER_REQUEST,
        })
        self.assertEqual(CROC_PHASES, ("croc_clue", "croc_reveal"))
        self.assertEqual((CROC_WORDS_PER_GAME, CROC_CLUE_SECONDS, CROC_REVEAL_SECONDS), (5, 90, 20))
        self.assertEqual((CROC_CLUE_MAX_LEN, CROC_GUESS_MAX_LEN), (160, 60))
        self.assertEqual((CROC_POINTS_GUESSER, CROC_POINTS_EXPLAINER), (2, 1))
        # темы не расходуются, шпионских/фактовых/«кто я» полей нет
        self.assertEqual(st["themes_left"], len(TEST_THEMES))
        self.assertEqual(store.used_theme_ids(), [])
        self.assertIsNone(st["theme"])
        self.assertIsNone(st["spy_id"])
        self.assertEqual(st["facts_summary"], [])
        self.assertEqual(st["whoami_candidates"], [])
        # начать игру может только хост; повторно в активной игре — нельзя
        with self.assertRaises(GameError) as ctx:
            store.start_round(code2, players2[1]["id"], players2[1]["token"])
        self.assertEqual(ctx.exception.code, "forbidden")
        with self.assertRaises(GameError) as ctx:
            store.start_round(code2, players2[0]["id"], players2[0]["token"])
        self.assertEqual(ctx.exception.code, "conflict")

    def test_croc_start_five_distinct_words_and_word_privacy(self) -> None:
        store, clock, code, players, rng, st = self._croc_room(3, theme_index=0)
        expl = players[0]
        self.assertEqual(st["croc_explainer_id"], expl["id"])
        word = croc_secret_word(store, code, players, st)
        # pool[0], затем pool[0] без выбранного и т.д. — первые пять слов колоды
        self.assertEqual([w["id"] for w in CROCODILE_WORDS[:5]],
                         ["pudge", "axe", "sniper", "crystal_maiden", "juggernaut"])
        self.assertEqual(word["id"], "pudge")
        self.assertEqual(word, public_word(CROCODILE_WORDS[0]))
        self.assertEqual(set(word), {"id", "name", "category", "category_label", "difficulty", "difficulty_label"})
        self.assertIs(st["you"]["is_croc_explainer"], True)
        self.assertEqual(st["you"]["croc_word"], word)
        self.assertIsNone(st["croc_word"])
        # даже ведущему не отдаётся список принятых ответов
        self.assertNotIn("accepted", json.dumps(st, ensure_ascii=False))
        self.assertNotIn("aliases", json.dumps(st, ensure_ascii=False))
        ru, en = word["name"].rsplit(" (", 1)
        en = en[:-1]
        for p in players[1:]:
            gst = store.get_state(code, p["id"], p["token"])
            self.assertEqual(gst["phase"], "croc_clue")
            self.assertIs(gst["you"]["is_croc_explainer"], False)
            self.assertIsNone(gst["you"]["croc_word"])
            self.assertIsNone(gst["croc_word"])
            self.assertEqual(gst["croc_explainer_id"], expl["id"])
            self.assertEqual(gst["croc_explainer_name"], "P0")
            blob = json.dumps(gst, ensure_ascii=False)
            for needle in (word["name"], ru, en, word["id"], "accepted", "aliases"):
                self.assertNotIn(needle, blob, needle)

    # ------------------------------------------------------------------ #
    #  Подсказки                                                           #
    # ------------------------------------------------------------------ #

    def test_croc_clue_validation_mistake_and_feed(self) -> None:
        store, clock, code, players, rng, st = self._croc_room(3, theme_index=0)
        expl = players[0]
        guesser, other = players[1], players[2]
        # подсказывать может только ведущий
        for p in (guesser, other):
            with self.assertRaises(GameError) as ctx:
                store.submit_croc_clue(code, p["id"], p["token"], "Толстый герой с крюком")
            self.assertEqual((ctx.exception.code, ctx.exception.status), ("forbidden", 403))
        # валидация текста подсказки
        for bad in (None, 5, ["x"], {"text": "x"}, "", "   ", "\n\t", "x" * (CROC_CLUE_MAX_LEN + 1)):
            with self.assertRaises(GameError) as ctx:
                store.submit_croc_clue(code, expl["id"], expl["token"], bad)
            self.assertEqual((ctx.exception.code, ctx.exception.status), ("bad_request", 400), repr(bad))
        # слово, однокоренные и алиасы называть нельзя
        word = croc_secret_word(store, code, players, st)
        ru, en = word["name"].rsplit(" (", 1)
        en = en[:-1]
        for text in (
            word["name"], ru, en, word["name"].upper(), "ну " + ru + "!",
            ru + "а", "это " + str(CROCODILE_BY_ID[word["id"]]["accepted"][0]).upper(),
        ):
            with self.assertRaises(GameError) as ctx:
                store.submit_croc_clue(code, expl["id"], expl["token"], text)
            self.assertEqual((ctx.exception.code, ctx.exception.status), ("word_in_clue", 400), text)
        self.assertEqual(st["croc_feed"], [])
        self.assertEqual(store._rooms[code].phase, "croc_clue")
        # корректная подсказка: пробелы и переводы строк нормализуются
        st = store.submit_croc_clue(
            code, expl["id"], expl["token"],
            "  Толстый\n герой\tс крюком — ищи   его на линии!  ",
        )
        self.assertEqual(st["phase"], "croc_clue")
        self.assertEqual(len(st["croc_feed"]), 1)
        item = st["croc_feed"][0]
        self.assertEqual(item["id"], 1)
        self.assertEqual(item["kind"], "clue")
        self.assertEqual(item["author_id"], expl["id"])
        self.assertEqual(item["author_name"], "P0")
        self.assertEqual(item["text"], "Толстый герой с крюком — ищи его на линии!")
        # лента одинакова для всех, секретов в ней нет
        gst = store.get_state(code, guesser["id"], guesser["token"])
        self.assertEqual(gst["croc_feed"], st["croc_feed"])
        self.assertIsNone(gst["you"]["croc_word"])
        # ровно 160 символов можно, id подсказок растут
        exact = "а" * CROC_CLUE_MAX_LEN
        st = store.submit_croc_clue(code, expl["id"], expl["token"], exact)
        self.assertEqual(st["croc_feed"][-1]["text"], exact)
        self.assertEqual([x["id"] for x in st["croc_feed"]], [1, 2])
        self.assertEqual([x["kind"] for x in st["croc_feed"]], ["clue", "clue"])
        # очки за подсказки не начисляются
        self.assertEqual(store_scores(store, code), {})
        self.assertEqual(st["round_points"], [])

    # ------------------------------------------------------------------ #
    #  Догадки                                                             #
    # ------------------------------------------------------------------ #

    def test_croc_guess_wrong_correct_scoring_and_next(self) -> None:
        store, clock, code, players, rng, st = self._croc_room(3, theme_index=0)
        expl, guesser, other = players
        word = croc_secret_word(store, code, players, st)
        # ведущий угадывать не может
        with self.assertRaises(GameError) as ctx:
            store.guess_croc(code, expl["id"], expl["token"], "Пудж")
        self.assertEqual((ctx.exception.code, ctx.exception.status), ("forbidden", 403))
        # валидация догадки
        for bad in (None, 5, ["x"], "", "   ", "x" * (CROC_GUESS_MAX_LEN + 1)):
            with self.assertRaises(GameError) as ctx:
                store.guess_croc(code, guesser["id"], guesser["token"], bad)
            self.assertEqual((ctx.exception.code, ctx.exception.status), ("bad_request", 400), repr(bad))
        # неверная догадка попадает в ленту, ход продолжается
        st = store.guess_croc(code, guesser["id"], guesser["token"], "  Кристалка! ")
        self.assertEqual(st["phase"], "croc_clue")
        self.assertEqual(len(st["croc_feed"]), 1)
        item = st["croc_feed"][0]
        self.assertEqual((item["id"], item["kind"], item["author_id"], item["author_name"], item["text"]),
                         (1, "guess", guesser["id"], "P1", "Кристалка!"))
        self.assertIsNone(st["you"]["croc_word"])  # угадывающий по-прежнему не видит слово
        self.assertEqual(store_scores(store, code), {})
        # ещё одна неверная от другого игрока
        st = store.guess_croc(code, other["id"], other["token"], "Лион")
        self.assertEqual([x["kind"] for x in st["croc_feed"]], ["guess", "guess"])
        self.assertEqual(st["croc_feed"][-1]["author_name"], "P2")
        # максимум 60 символов принимается
        st = store.guess_croc(code, guesser["id"], guesser["token"], "ы" * CROC_GUESS_MAX_LEN)
        self.assertEqual(st["croc_feed"][-1]["text"], "ы" * CROC_GUESS_MAX_LEN)
        self.assertEqual(len(st["croc_feed"]), 3)
        # верная догадка другим написанием (регистр, пунктуация, пробелы)
        variant = croc_correct_variant(word)
        self.assertNotEqual(normalize_answer(variant), normalize_answer(word["name"]))
        self.assertTrue(is_correct_guess(word, variant))
        st = store.guess_croc(code, guesser["id"], guesser["token"], variant)
        self.assertEqual(st["phase"], "croc_reveal")
        self.assertEqual(st["croc_guessed_by_id"], guesser["id"])
        self.assertEqual(st["croc_guessed_by_name"], "P1")
        self.assertIs(st["croc_timed_out"], False)
        self.assertIs(st["croc_skipped"], False)
        self.assertEqual(st["croc_word"], word)
        self.assertEqual(st["croc_explainer_id"], expl["id"])
        self.assertEqual(st["croc_explainer_name"], "P0")
        feed = st["croc_feed"]
        self.assertEqual(len(feed), 4)
        self.assertEqual((feed[-1]["kind"], feed[-1]["author_id"], feed[-1]["author_name"], feed[-1]["text"]),
                         ("correct", guesser["id"], "P1", variant.strip()))
        # очки: +2 угадавшему, +1 ведущему
        self.assertEqual(store_scores(store, code), {expl["id"]: 1, guesser["id"]: 2})
        self.assertEqual({p["id"]: p["score"] for p in st["players"]},
                         {expl["id"]: 1, guesser["id"]: 2, other["id"]: 0})
        self.assertEqual(st["round_points"], [])
        # разгадку и ленту видят все
        ost = store.get_state(code, other["id"], other["token"])
        self.assertEqual(ost["phase"], "croc_reveal")
        self.assertEqual(ost["croc_word"], word)
        self.assertEqual(ost["croc_guessed_by_id"], guesser["id"])
        self.assertEqual(ost["croc_guessed_by_name"], "P1")
        self.assertEqual(ost["croc_feed"], feed)
        self.assertIs(ost["you"]["is_croc_explainer"], False)
        # в фазе разгадки подсказки, догадки и пропуск уже не принимаются
        for fn in (
            lambda: store.submit_croc_clue(code, expl["id"], expl["token"], "ещё подсказка"),
            lambda: store.guess_croc(code, other["id"], other["token"], "неверно"),
            lambda: store.guess_croc(code, guesser["id"], guesser["token"], "неверно"),
            lambda: store.skip_croc(code, expl["id"], expl["token"]),
            lambda: store.skip_croc(code, players[0]["id"], players[0]["token"]),
        ):
            with self.assertRaises(GameError) as ctx:
                fn()
            self.assertEqual((ctx.exception.code, ctx.exception.status), ("conflict", 409))
        # только хост открывает следующее слово
        for p in (guesser, other):
            with self.assertRaises(GameError) as ctx:
                store.next_croc(code, p["id"], p["token"])
            self.assertEqual((ctx.exception.code, ctx.exception.status), ("forbidden", 403))
        # хост здесь — ведущий P0; он тоже может нажать «следующее слово»
        st = store.next_croc(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["phase"], "croc_clue")
        self.assertEqual(st["croc_turn"], 2)
        self.assertEqual(st["croc_total"], 5)
        self.assertEqual(st["croc_feed"], [])
        self.assertEqual(st["croc_explainer_id"], players[1]["id"])
        self.assertEqual(st["croc_explainer_name"], "P1")
        self.assertIsNone(st["croc_guessed_by_id"])
        self.assertIsNone(st["croc_guessed_by_name"])
        self.assertIs(st["croc_timed_out"], False)
        self.assertIs(st["croc_skipped"], False)
        self.assertIsNone(st["croc_word"])
        self.assertIsNone(st["you"]["croc_word"])
        self.assertIs(st["you"]["is_croc_explainer"], False)
        # второе слово — следующее в колоде, его видит новый ведущий
        word2 = croc_secret_word(store, code, players, st)
        self.assertEqual(word2["id"], "axe")
        self.assertEqual(st["you"]["is_croc_explainer"], False)
        # счёт за прошлое слово сохранился
        self.assertEqual(store_scores(store, code), {expl["id"]: 1, guesser["id"]: 2})

    # ------------------------------------------------------------------ #
    #  Пропуск и таймеры                                                   #
    # ------------------------------------------------------------------ #

    def test_croc_skip_permissions_and_effects(self) -> None:
        store, clock, code, players, rng, st = self._croc_room(4, theme_index=0)
        expl = players[0]
        # обычный угадывающий пропустить не может
        for p in players[1:]:
            with self.assertRaises(GameError) as ctx:
                store.skip_croc(code, p["id"], p["token"])
            self.assertEqual((ctx.exception.code, ctx.exception.status), ("forbidden", 403))
        word = croc_secret_word(store, code, players, st)
        st = store.submit_croc_clue(code, expl["id"], expl["token"], "Толстый герой с крюком")
        st = store.skip_croc(code, expl["id"], expl["token"])
        self.assertEqual(st["phase"], "croc_reveal")
        self.assertIs(st["croc_skipped"], True)
        self.assertIs(st["croc_timed_out"], False)
        self.assertIsNone(st["croc_guessed_by_id"])
        self.assertIsNone(st["croc_guessed_by_name"])
        self.assertEqual(st["croc_word"], word)
        # подсказка остаётся в ленте разгадки
        self.assertEqual([x["kind"] for x in st["croc_feed"]], ["clue"])
        self.assertEqual(st["croc_feed"][0]["text"], "Толстый герой с крюком")
        self.assertEqual(store_scores(store, code), {})
        # хост (не ведущий) тоже может пропустить слово
        st = store.next_croc(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["croc_explainer_id"], players[1]["id"])
        self.assertEqual(st["croc_turn"], 2)
        st = store.skip_croc(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["phase"], "croc_reveal")
        self.assertIs(st["croc_skipped"], True)
        self.assertIsNone(st["croc_guessed_by_id"])
        self.assertEqual(st["croc_turn"], 2)
        self.assertEqual(store_scores(store, code), {})

    def test_croc_clue_timeout_and_reveal_autoadvance(self) -> None:
        store, clock, code, players, rng, st = self._croc_room(3, theme_index=0)
        expl, guesser, other = players
        word = croc_secret_word(store, code, players, st)
        st = store.submit_croc_clue(code, expl["id"], expl["token"], "Толстый герой с крюком")
        # до истечения 90 секунд фаза не меняется
        clock.advance(CROC_CLUE_SECONDS - 1)
        st = store.get_state(code, expl["id"], expl["token"])
        self.assertEqual(st["phase"], "croc_clue")
        self.assertEqual(st["croc_turn"], 1)
        self.assertGreater(st["phase_remaining_ms"], 0)
        self.assertLessEqual(st["phase_remaining_ms"], 1000)
        # время вышло — разгадка без очков
        clock.advance(2)
        st = store.get_state(code, guesser["id"], guesser["token"])
        self.assertEqual(st["phase"], "croc_reveal")
        self.assertIs(st["croc_timed_out"], True)
        self.assertIs(st["croc_skipped"], False)
        self.assertIsNone(st["croc_guessed_by_id"])
        self.assertIsNone(st["croc_guessed_by_name"])
        self.assertEqual(st["croc_word"], word)
        self.assertEqual([x["kind"] for x in st["croc_feed"]], ["clue"])
        self.assertEqual(store_scores(store, code), {})
        self.assertLessEqual(st["phase_remaining_ms"], CROC_REVEAL_SECONDS * 1000)
        self.assertGreater(st["phase_remaining_ms"], (CROC_REVEAL_SECONDS - 1) * 1000)
        # в разгадке пропуск уже нельзя
        with self.assertRaises(GameError) as ctx:
            store.skip_croc(code, expl["id"], expl["token"])
        self.assertEqual(ctx.exception.code, "conflict")
        # через 20 секунд само начинается следующее слово
        clock.advance(CROC_REVEAL_SECONDS - 1)
        st = store.get_state(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["phase"], "croc_reveal")
        self.assertEqual(st["croc_turn"], 1)
        clock.advance(2)
        st = store.get_state(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["phase"], "croc_clue")
        self.assertEqual(st["croc_turn"], 2)
        self.assertEqual(st["croc_explainer_id"], players[1]["id"])
        self.assertEqual(st["croc_explainer_name"], "P1")
        self.assertEqual(st["croc_feed"], [])
        self.assertIs(st["croc_timed_out"], False)
        self.assertIs(st["croc_skipped"], False)
        self.assertIsNone(st["croc_word"])
        self.assertEqual(store_scores(store, code), {})

    def test_croc_all_turns_timeout_to_result(self) -> None:
        store, clock, code, players, rng, st = self._croc_room(3, theme_index=0)
        expl_ids = []
        for turn in range(1, 6):
            self.assertEqual(st["phase"], "croc_clue")
            self.assertEqual(st["croc_turn"], turn)
            expl = croc_explainer(players, st)
            expl_ids.append(expl["id"])
            # в каждом ходе ведущий пишет подсказку, но никто не угадывает
            st = store.submit_croc_clue(
                code, expl["id"], expl["token"], f"Подсказка номер {turn}",
            )
            self.assertEqual(st["phase"], "croc_clue")
            clock.advance(CROC_CLUE_SECONDS + 1)
            st = store.get_state(code, players[0]["id"], players[0]["token"])
            self.assertEqual(st["phase"], "croc_reveal")
            self.assertIs(st["croc_timed_out"], True)
            self.assertIs(st["croc_skipped"], False)
            self.assertEqual(st["croc_turn"], turn)
            self.assertEqual(st["croc_feed"][0]["text"], f"Подсказка номер {turn}")
            clock.advance(CROC_REVEAL_SECONDS + 1)
            st = store.get_state(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["phase"], "result")
        self.assertEqual(expl_ids, [players[0]["id"], players[1]["id"], players[2]["id"],
                                    players[0]["id"], players[1]["id"]])
        self.assertEqual(st["winner"], "draw")
        self.assertIsNone(st["croc_winner_id"])
        self.assertEqual(st["result_reason"], "Никто не набрал очков — ничья!")
        self.assertEqual(len(st["croc_summary"]), 5)
        for i, item in enumerate(st["croc_summary"]):
            self.assertEqual(item["word_id"], CROCODILE_WORDS[i]["id"])
            self.assertEqual(item["word_name"], CROCODILE_WORDS[i]["name"])
            self.assertEqual(item["explainer_id"], expl_ids[i])
            self.assertEqual(item["explainer_name"], f"P{i % 3}")
            self.assertIsNone(item["guessed_by_id"])
            self.assertIsNone(item["guessed_by_name"])
            self.assertIs(item["timed_out"], True)
            self.assertIs(item["skipped"], False)
            self.assertEqual(item["points"], [])
            self.assertEqual(item["category_label"], CROCODILE_CATEGORIES[CROCODILE_WORDS[i]["category"]])
            self.assertEqual(item["difficulty_label"], CROCODILE_DIFFICULTIES[CROCODILE_WORDS[i]["difficulty"]])
        self.assertEqual(st["round_points"], [])
        self.assertEqual(st["croc_feed"], [])
        self.assertIsNone(st["croc_word"])
        self.assertIsNone(st["croc_explainer_id"])
        self.assertEqual(st["croc_total"], 5)
        self.assertEqual(st["croc_turn"], 0)
        self.assertEqual(store_scores(store, code), {})
        self.assertEqual(st["themes_left"], len(TEST_THEMES))
        self.assertEqual(store.used_theme_ids(), [])

    # ------------------------------------------------------------------ #
    #  Очки, итоги и новая игра                                            #
    # ------------------------------------------------------------------ #

    def test_croc_scoring_winner_summary_and_next_game(self) -> None:
        store, clock, code, players, rng, st = self._croc_room(3, theme_index=0)
        p0, p1, p2 = players

        def win_turn(guesser: dict) -> dict:
            nonlocal st
            word = croc_secret_word(store, code, players, st)
            st = store.guess_croc(code, guesser["id"], guesser["token"], croc_correct_variant(word))
            self.assertEqual(st["phase"], "croc_reveal")
            st = store.next_croc(code, p0["id"], p0["token"])
            return word

        # ход 1: ведёт P0, угадывает P1 → P1 +2, P0 +1
        self.assertEqual(st["croc_explainer_id"], p0["id"])
        w1 = win_turn(p1)
        # ход 2: ведёт P1, угадывает P2 → P2 +2, P1 +1
        self.assertEqual(st["croc_explainer_id"], p1["id"])
        self.assertEqual(st["croc_turn"], 2)
        word2 = croc_secret_word(store, code, players, st)
        self.assertEqual((word2["id"], word2["name"]), ("axe", "Акс (Axe)"))
        st = store.guess_croc(code, p2["id"], p2["token"], "  Акс! ")  # полное русское название тоже принимается
        self.assertEqual(st["phase"], "croc_reveal")
        self.assertEqual(st["croc_guessed_by_id"], p2["id"])
        w2 = word2
        st = store.next_croc(code, p0["id"], p0["token"])
        # ход 3: ведёт P2, угадывает P0 → P0 +2, P2 +1
        self.assertEqual(st["croc_explainer_id"], p2["id"])
        w3 = win_turn(p0)
        # ход 4: снова ведёт P0, угадывает P1 → P1 +2, P0 +1
        self.assertEqual(st["croc_explainer_id"], p0["id"])
        w4 = win_turn(p1)
        # ход 5: ведёт P1, никто не успевает — таймаут
        self.assertEqual(st["croc_explainer_id"], p1["id"])
        self.assertEqual(st["croc_turn"], 5)
        w5 = croc_secret_word(store, code, players, st)
        clock.advance(CROC_CLUE_SECONDS + 1)
        st = store.get_state(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "croc_reveal")
        self.assertIs(st["croc_timed_out"], True)
        self.assertEqual(st["croc_word"], w5)
        self.assertEqual({x["id"] for x in [w1, w2, w3, w4, w5]}, {str(w["id"]) for w in CROCODILE_WORDS[:5]})
        self.assertEqual(len({w["id"] for w in [w1, w2, w3, w4, w5]}), 5)
        st = store.next_croc(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "result")
        # P0: 1+2+1=4, P1: 2+1+2=5, P2: 2+1=3 → победил P1
        scores = {p["id"]: p["score"] for p in st["players"]}
        self.assertEqual(scores, {p0["id"]: 4, p1["id"]: 5, p2["id"]: 3})
        self.assertEqual(st["winner"], p1["id"])
        self.assertEqual(st["croc_winner_id"], p1["id"])
        self.assertEqual(st["result_reason"], "Победил P1: 5 очков за игру!")
        self.assertEqual({r["id"]: r["points"] for r in st["round_points"]},
                         {p0["id"]: 4, p1["id"]: 5, p2["id"]: 3})
        summary = st["croc_summary"]
        self.assertEqual(len(summary), 5)
        self.assertEqual([x["guessed_by_id"] for x in summary],
                         [p1["id"], p2["id"], p0["id"], p1["id"], None])
        self.assertEqual([x["guessed_by_name"] for x in summary],
                         ["P1", "P2", "P0", "P1", None])
        self.assertEqual([x["explainer_id"] for x in summary],
                         [p0["id"], p1["id"], p2["id"], p0["id"], p1["id"]])
        self.assertEqual([x["explainer_name"] for x in summary], ["P0", "P1", "P2", "P0", "P1"])
        self.assertEqual([x["word_id"] for x in summary],
                         ["pudge", "axe", "sniper", "crystal_maiden", "juggernaut"])
        self.assertEqual([x["timed_out"] for x in summary], [False, False, False, False, True])
        self.assertEqual([x["skipped"] for x in summary], [False, False, False, False, False])
        self.assertEqual(
            [{p["id"]: p["points"] for p in x["points"]} for x in summary],
            [
                {p1["id"]: 2, p0["id"]: 1},
                {p2["id"]: 2, p1["id"]: 1},
                {p0["id"]: 2, p2["id"]: 1},
                {p1["id"]: 2, p0["id"]: 1},
                {},
            ],
        )
        # новая игра из итогов: счёт копится, номер раунда растёт, прошлые итоги очищены
        st2 = store.start_round(code, p0["id"], p0["token"])
        self.assertEqual(st2["phase"], "croc_clue")
        self.assertEqual(st2["round_number"], 2)
        self.assertEqual(st2["croc_turn"], 1)
        self.assertEqual(st2["croc_total"], 5)
        self.assertEqual(st2["croc_summary"], [])
        self.assertIsNone(st2["croc_winner_id"])
        self.assertEqual(st2["round_points"], [])
        self.assertEqual(st2["croc_feed"], [])
        self.assertIsNone(st2["croc_word"])
        self.assertEqual(st2["croc_explainer_id"], p0["id"])
        self.assertEqual({p["id"]: p["score"] for p in st2["players"]}, scores)
        self.assertEqual(st2["themes_left"], len(TEST_THEMES))
        self.assertEqual(store.used_theme_ids(), [])
        # во второй игре очки за игру считаются заново
        self.assertEqual([r for r in st2["round_points"]], [])

    def test_croc_tie_result(self) -> None:
        store, clock, code, players, rng, st = self._croc_room(3, theme_index=0)
        p0, p1, p2 = players
        # P0 ведёт — угадывает P1; P1 ведёт — угадывает P2; P2 ведёт — угадывает P0
        for guesser in (p1, p2, p0):
            word = croc_secret_word(store, code, players, st)
            st = store.guess_croc(code, guesser["id"], guesser["token"], croc_correct_variant(word))
            self.assertEqual(st["phase"], "croc_reveal")
            st = store.next_croc(code, p0["id"], p0["token"])
        # ходы 4 и 5 пропускает хост
        for _ in range(2):
            self.assertEqual(st["phase"], "croc_clue")
            st = store.skip_croc(code, p0["id"], p0["token"])
            self.assertEqual(st["phase"], "croc_reveal")
            self.assertIs(st["croc_skipped"], True)
            st = store.next_croc(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "result")
        self.assertEqual({p["id"]: p["score"] for p in st["players"]},
                         {p0["id"]: 3, p1["id"]: 3, p2["id"]: 3})
        self.assertEqual(st["winner"], "draw")
        self.assertIsNone(st["croc_winner_id"])
        self.assertEqual(st["result_reason"], "Ничья: P0, P1, P2 — по 3 очка за игру!")
        self.assertEqual({r["id"]: r["points"] for r in st["round_points"]},
                         {p0["id"]: 3, p1["id"]: 3, p2["id"]: 3})
        self.assertEqual([x["skipped"] for x in st["croc_summary"]],
                         [False, False, False, True, True])

    # ------------------------------------------------------------------ #
    #  Выход игроков                                                       #
    # ------------------------------------------------------------------ #

    def test_croc_leave_cancels_when_too_few_players(self) -> None:
        store, clock, code, players, rng, st = self._croc_room(3, theme_index=0)
        p0, p1, p2 = players
        st = store.submit_croc_clue(code, p0["id"], p0["token"], "Толстый герой с крюком")
        res = store.leave_room(code, p1["id"], p1["token"])
        self.assertEqual(res, {"left": True, "closed": False})
        room = store._rooms[code]
        self.assertEqual(room.phase, "lobby")
        self.assertEqual(len(room.players), 2)
        self.assertEqual(room.host_id, p0["id"])
        st = store.get_state(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "lobby")
        self.assertIn("Игра отменена", st["notice"])
        self.assertEqual(st["croc_feed"], [])
        self.assertIsNone(st["croc_explainer_id"])
        self.assertIsNone(st["croc_explainer_name"])
        self.assertIsNone(st["croc_word"])
        self.assertEqual(st["croc_total"], 0)
        self.assertEqual(st["croc_turn"], 0)
        self.assertEqual(st["croc_summary"], [])
        self.assertIsNone(st["you"]["croc_word"])
        self.assertIs(st["you"]["is_croc_explainer"], None)
        self.assertEqual([p["name"] for p in st["players"]], ["P0", "P2"])
        self.assertEqual(store_scores(store, code), {})
        # с двумя игроками новую игру не начать
        with self.assertRaises(GameError) as ctx:
            store.start_round(code, p0["id"], p0["token"])
        self.assertEqual(ctx.exception.code, "not_enough_players")
        # вернулся третий — можно снова играть
        joined = store.join_room(code, "P3")
        st = store.start_round(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "croc_clue")
        self.assertEqual(st["croc_total"], 5)
        self.assertEqual(st["themes_left"], len(TEST_THEMES))
        self.assertIn(joined["player_id"], {p["id"] for p in st["players"]})

    def test_croc_leave_guesser_continues_and_rotates(self) -> None:
        store, clock, code, players, rng, st = self._croc_room(4, theme_index=0)
        p0, p1, p2, p3 = players
        # P0 ведёт; обычный угадывающий P1 выходит — игра продолжается
        res = store.leave_room(code, p1["id"], p1["token"])
        self.assertEqual(res, {"left": True, "closed": False})
        room = store._rooms[code]
        self.assertEqual(room.phase, "croc_clue")
        self.assertEqual(len(room.players), 3)
        self.assertEqual(room.croc_explainer_id, p0["id"])
        self.assertEqual(room.croc_order, [p0["id"], p2["id"], p3["id"]])
        # выбывший больше не может писать догадки и подсказки
        for fn in (
            lambda: store.guess_croc(code, p1["id"], p1["token"], "Пудж"),
            lambda: store.submit_croc_clue(code, p1["id"], p1["token"], "Толстый герой с крюком"),
        ):
            with self.assertRaises(GameError) as ctx:
                fn()
            self.assertEqual(ctx.exception.code, "session_lost")
        self.assertEqual(store_scores(store, code), {})
        st = store.submit_croc_clue(code, p0["id"], p0["token"], "Толстый герой с крюком")
        st = store.skip_croc(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "croc_reveal")
        self.assertIs(st["croc_skipped"], True)
        self.assertIsNone(st["croc_guessed_by_id"])
        self.assertEqual(st["croc_feed"][0]["author_id"], p0["id"])
        # дальше ведущие по кругу без выбывшего: P2, P3, P0
        st = store.next_croc(code, p0["id"], p0["token"])
        self.assertEqual((st["phase"], st["croc_turn"]), ("croc_clue", 2))
        self.assertEqual(st["croc_explainer_id"], p2["id"])
        self.assertEqual(st["croc_explainer_name"], "P2")
        st = store.skip_croc(code, p2["id"], p2["token"])
        st = store.next_croc(code, p0["id"], p0["token"])
        self.assertEqual(st["croc_explainer_id"], p3["id"])
        self.assertEqual(st["croc_turn"], 3)
        st = store.skip_croc(code, p3["id"], p3["token"])
        st = store.next_croc(code, p0["id"], p0["token"])
        self.assertEqual(st["croc_explainer_id"], p0["id"])
        self.assertEqual(st["croc_turn"], 4)
        self.assertNotIn(p1["id"], [p["id"] for p in st["players"]])
        self.assertEqual(store_scores(store, code), {})

    def test_croc_leave_explainer_reveals_skipped_and_host_moves(self) -> None:
        store, clock, code, players, rng, st = self._croc_room(4, theme_index=0)
        p0, p1, p2, p3 = players
        word = croc_secret_word(store, code, players, st)
        st = store.submit_croc_clue(code, p0["id"], p0["token"], "Толстый герой с крюком")
        # ведущий (он же хост) выходит — слово раскрывается без очков
        res = store.leave_room(code, p0["id"], p0["token"])
        self.assertEqual(res, {"left": True, "closed": False})
        room = store._rooms[code]
        self.assertEqual(room.phase, "croc_reveal")
        self.assertEqual(len(room.players), 3)
        self.assertEqual(room.host_id, p1["id"])
        self.assertEqual(room.croc_order, [p1["id"], p2["id"], p3["id"]])
        st = store.get_state(code, p1["id"], p1["token"])
        self.assertEqual(st["phase"], "croc_reveal")
        self.assertIs(st["you"]["is_host"], True)
        self.assertIs(st["croc_skipped"], True)
        self.assertIs(st["croc_timed_out"], False)
        self.assertIsNone(st["croc_guessed_by_id"])
        self.assertIsNone(st["croc_guessed_by_name"])
        self.assertEqual(st["croc_explainer_id"], p0["id"])
        self.assertEqual(st["croc_explainer_name"], "P0")
        self.assertEqual(st["croc_word"], word)
        self.assertEqual([x["kind"] for x in st["croc_feed"]], ["clue"])
        self.assertEqual(st["croc_feed"][0]["author_name"], "P0")
        self.assertNotIn(p0["id"], [p["id"] for p in st["players"]])
        self.assertEqual(store_scores(store, code), {})
        self.assertEqual(st["round_points"], [])
        # новый хост открывает следующее слово; порядок [P1, P2, P3], индекс 1 → P2
        st = store.next_croc(code, p1["id"], p1["token"])
        self.assertEqual(st["phase"], "croc_clue")
        self.assertEqual(st["croc_turn"], 2)
        self.assertEqual(st["croc_explainer_id"], p2["id"])
        self.assertEqual(st["croc_explainer_name"], "P2")
        self.assertIs(st["croc_skipped"], False)
        self.assertEqual(st["croc_feed"], [])
        # партия доигрывается до итогов
        for _ in range(4):
            expl = croc_explainer(players, st)
            st = store.skip_croc(code, expl["id"], expl["token"])
            st = store.next_croc(code, p1["id"], p1["token"])
        self.assertEqual(st["phase"], "result")
        self.assertEqual(len(st["croc_summary"]), 5)
        self.assertEqual(st["croc_summary"][0]["explainer_id"], p0["id"])
        self.assertEqual(len(st["croc_summary"][0]["points"]), 0)
        self.assertEqual(st["winner"], "draw")
        self.assertIsNone(st["croc_winner_id"])
        self.assertEqual(store_scores(store, code), {})

    def test_croc_leave_during_reveal_keeps_reveal(self) -> None:
        store, clock, code, players, rng, st = self._croc_room(4, theme_index=0)
        p0, p1, p2, p3 = players
        st = store.skip_croc(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "croc_reveal")
        res = store.leave_room(code, p1["id"], p1["token"])
        self.assertEqual(res, {"left": True, "closed": False})
        room = store._rooms[code]
        self.assertEqual(room.phase, "croc_reveal")
        self.assertEqual(room.croc_order, [p0["id"], p2["id"], p3["id"]])
        # открыть следующее слово может только хост
        with self.assertRaises(GameError) as ctx:
            store.next_croc(code, p2["id"], p2["token"])
        self.assertEqual(ctx.exception.code, "forbidden")
        st = store.next_croc(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "croc_clue")
        self.assertEqual(st["croc_turn"], 2)
        self.assertEqual(st["croc_explainer_id"], p2["id"])
        self.assertEqual(st["croc_feed"], [])
        # если во время разгадки остаётся меньше 3 игроков — игра отменяется
        store2, clock2, code2, players2, rng2, st2 = self._croc_room(3, theme_index=0)
        st2 = store2.skip_croc(code2, players2[0]["id"], players2[0]["token"])
        self.assertEqual(st2["phase"], "croc_reveal")
        store2.leave_room(code2, players2[2]["id"], players2[2]["token"])
        room2 = store2._rooms[code2]
        self.assertEqual(room2.phase, "lobby")
        st2 = store2.get_state(code2, players2[0]["id"], players2[0]["token"])
        self.assertIn("Игра отменена", st2["notice"])
        self.assertEqual(st2["croc_summary"], [])

    # ------------------------------------------------------------------ #
    #  Возврат в лобби и совместимость со старыми играми                  #
    # ------------------------------------------------------------------ #

    def test_croc_to_lobby_and_switch_back_to_spy(self) -> None:
        store, clock, code, players, rng, st = self._croc_room(3, theme_index=0)
        p0, p1, p2 = players
        # до итогов в лобби и менять игру нельзя
        with self.assertRaises(GameError) as ctx:
            store.to_lobby(code, p0["id"], p0["token"])
        self.assertEqual(ctx.exception.code, "conflict")
        with self.assertRaises(GameError) as ctx:
            store.set_mode(code, p0["id"], p0["token"], "spy")
        self.assertEqual(ctx.exception.code, "conflict")
        # доигрываем партию пропусками
        for _ in range(5):
            expl = croc_explainer(players, st)
            st = store.skip_croc(code, expl["id"], expl["token"])
            self.assertEqual(st["phase"], "croc_reveal")
            st = store.next_croc(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "result")
        self.assertEqual(len(st["croc_summary"]), 5)
        self.assertTrue(all(x["skipped"] for x in st["croc_summary"]))
        # в итогах ходы крокодила и смена режима недоступны
        for fn in (
            lambda: store.submit_croc_clue(code, p0["id"], p0["token"], "ещё"),
            lambda: store.guess_croc(code, p1["id"], p1["token"], "Пудж"),
            lambda: store.skip_croc(code, p0["id"], p0["token"]),
            lambda: store.next_croc(code, p0["id"], p0["token"]),
            lambda: store.set_mode(code, p0["id"], p0["token"], "spy"),
        ):
            with self.assertRaises(GameError) as ctx:
                fn()
            self.assertEqual((ctx.exception.code, ctx.exception.status), ("conflict", 409))
        # в лобби только хост
        with self.assertRaises(GameError) as ctx:
            store.to_lobby(code, p1["id"], p1["token"])
        self.assertEqual(ctx.exception.code, "forbidden")
        st = store.to_lobby(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "lobby")
        self.assertEqual(st["croc_summary"], [])
        self.assertEqual(st["croc_feed"], [])
        self.assertEqual(st["croc_total"], 0)
        self.assertIsNone(st["croc_explainer_id"])
        self.assertIsNone(st["croc_winner_id"])
        # переключаемся обратно на «Кто шпион?» — игра работает как раньше
        st = store.set_mode(code, p0["id"], p0["token"], "spy")
        self.assertEqual(st["mode_label"], "Кто шпион?")
        self.assertEqual(st["round_number"], 0)
        st = store.start_round(code, p0["id"], p0["token"])
        room = store._rooms[code]
        self.assertEqual(st["phase"], "playing")
        self.assertEqual(room.mode, "spy")
        self.assertIsNone(st["you"]["theme"])  # шпион темы не видит
        self.assertEqual(st["you"]["role"], "spy")
        self.assertIn(room.spy_id, {p["id"] for p in players})
        civ = next(p for p in players if p["id"] != room.spy_id)
        cst = store.get_state(code, civ["id"], civ["token"])
        self.assertEqual(cst["you"]["role"], "civilian")
        self.assertIsNotNone(cst["you"]["theme"])
        self.assertEqual(cst["you"]["theme"], room.theme)
        self.assertEqual([p["score"] for p in st["players"]], [0, 0, 0])
        self.assertEqual(st["croc_total"], 0)
        self.assertIsNone(st["croc_explainer_id"])
        self.assertIsNone(st["croc_word"])
        self.assertIsNone(st["you"]["croc_word"])
        self.assertIsNone(st["you"]["is_croc_explainer"])
        self.assertEqual(st["croc_summary"], [])
        self.assertEqual(st["croc_feed"], [])
        self.assertEqual(len(store.used_theme_ids()), 1)
        # завершаем раунд шпиона штатно и возвращаемся в лобби
        room.phase = "result"
        st = store.to_lobby(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "lobby")
        # после шпиона снова включается «Кто я?» и стартует без остатков крокодила
        st = store.set_mode(code, p0["id"], p0["token"], "whoami")
        self.assertEqual((st["mode"], st["mode_label"]), ("whoami", "Кто я?"))
        st = store.start_round(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "whoami_submit")
        self.assertEqual(st["croc_total"], 0)
        self.assertEqual(st["croc_feed"], [])
        self.assertIsNone(st["croc_word"])
        self.assertIsNone(st["you"]["is_croc_explainer"])

    def test_new_player_cannot_join_mid_croc_game(self) -> None:
        for stage in ("croc_clue", "croc_reveal"):
            with self.subTest(stage=stage):
                store, clock, code, players, rng, st = self._croc_room(3, theme_index=0)
                if stage == "croc_reveal":
                    st = store.skip_croc(code, players[0]["id"], players[0]["token"])
                self.assertEqual(store._rooms[code].phase, stage)
                with self.assertRaises(GameError) as ctx:
                    store.join_room(code, "Late")
                self.assertEqual(ctx.exception.code, "conflict")
                self.assertEqual(len(store._rooms[code].players), 3)

    # ------------------------------------------------------------------ #
    #  Доска для рисования                                                 #
    # ------------------------------------------------------------------ #

    def test_croc_draw_strokes_chunks_privacy_reveal_and_reset(self) -> None:
        store, clock, code, players, rng, st = self._croc_room(4, theme_index=0)
        p0, p1, p2, p3 = players
        expl = p0
        self.assertEqual(st["croc_explainer_id"], expl["id"])
        self.assertEqual(st["croc_draw"], [])
        # версия растёт при каждом изменении доски (в т.ч. при старте слова)
        ver0 = st["croc_draw_version"]
        self.assertGreaterEqual(ver0, 1)
        gen = st["croc_draw_gen"]
        self.assertEqual(gen, 1)
        word = croc_secret_word(store, code, players, st)

        # первый штрих: 2 точки
        st = store.draw_croc(code, expl["id"], expl["token"], 1, 1, 8, 0, [100, 100, 200, 150], gen)
        self.assertEqual(st["phase"], "croc_clue")
        self.assertEqual(st["croc_draw"], [{"id": 1, "c": 1, "w": 8, "p": [100, 100, 200, 150]}])
        self.assertEqual(st["croc_draw_version"], ver0 + 1)
        self.assertEqual(st["croc_draw_gen"], gen)
        self.assertEqual(st["croc_feed"], [])
        self.assertEqual(store_scores(store, code), {})

        # продолжение того же штриха (offset = 2 пары уже на доске)
        st = store.draw_croc(
            code, expl["id"], expl["token"], 1, 1, 8, 2, [300, 200, 400, 250, 500, 300], gen,
        )
        self.assertEqual(st["croc_draw"], [{
            "id": 1, "c": 1, "w": 8,
            "p": [100, 100, 200, 150, 300, 200, 400, 250, 500, 300],
        }])
        self.assertEqual(st["croc_draw_version"], ver0 + 2)

        # повторная отправка уже принятого куска безопасна (например, после обрыва сети)
        st = store.draw_croc(code, expl["id"], expl["token"], 1, 1, 8, 2, [300, 200, 400, 250], gen)
        self.assertEqual(st["croc_draw_version"], ver0 + 2)
        self.assertEqual(len(st["croc_draw"][0]["p"]), 10)

        # перекрывающийся кусок со сдвигом — конфликт
        with self.assertRaises(GameError) as ctx:
            store.draw_croc(code, expl["id"], expl["token"], 1, 1, 8, 4, [333, 333, 444, 444], gen)
        self.assertEqual((ctx.exception.code, ctx.exception.status), ("draw_conflict", 409))

        # второй штрих: одна точка (точка-клик) и ластик
        st = store.draw_croc(code, expl["id"], expl["token"], 2, 7, 22, 0, [640, 320], gen)
        self.assertEqual(st["croc_draw_version"], ver0 + 3)
        self.assertEqual(st["croc_draw"][1], {"id": 2, "c": 7, "w": 22, "p": [640, 320]})

        # все (включая угадывающих) видят доску, но не слово
        gst = store.get_state(code, p1["id"], p1["token"])
        self.assertEqual(gst["croc_draw"], st["croc_draw"])
        self.assertEqual(gst["croc_draw_version"], st["croc_draw_version"])
        self.assertEqual(gst["croc_draw_gen"], gen)
        self.assertIsNone(gst["you"]["croc_word"])
        self.assertIsNone(gst["croc_word"])
        ru, en = word["name"].rsplit(" (", 1)
        blob = json.dumps(gst, ensure_ascii=False)
        for needle in (word["id"], ru, en[:-1], "accepted", "aliases"):
            self.assertNotIn(needle, blob, needle)
        self.assertEqual(store.get_state(code, expl["id"], expl["token"])["you"]["croc_word"], word)

        # разгадка сохраняет рисунок для всех
        st = store.guess_croc(code, p1["id"], p1["token"], croc_correct_variant(word))
        self.assertEqual(st["phase"], "croc_reveal")
        self.assertEqual(st["croc_draw"], gst["croc_draw"])
        self.assertEqual(st["croc_draw_version"], ver0 + 3)
        self.assertEqual(st["croc_draw_gen"], gen)
        ost = store.get_state(code, p2["id"], p2["token"])
        self.assertEqual(ost["croc_draw"], gst["croc_draw"])
        # в разгадке рисовать и очищать уже нельзя (даже ведущему и хосту)
        for pid, token in ((expl["id"], expl["token"]), (p0["id"], p0["token"])):
            with self.assertRaises(GameError) as ctx:
                store.draw_croc(code, pid, token, 3, 0, 8, 0, [1, 1], gen)
            self.assertEqual(ctx.exception.code, "conflict")
            with self.assertRaises(GameError) as ctx:
                store.clear_croc_draw(code, pid, token)
            self.assertEqual(ctx.exception.code, "conflict")

        # следующее слово: доска пустая, версия и поколение выросли, новый ведущий
        st = store.next_croc(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "croc_clue")
        self.assertEqual(st["croc_turn"], 2)
        self.assertEqual(st["croc_explainer_id"], p1["id"])
        self.assertEqual(st["croc_draw"], [])
        self.assertEqual(st["croc_draw_version"], ver0 + 4)
        self.assertEqual(st["croc_draw_gen"], gen + 1)
        # старый запрос с прежним поколением отклоняется, даже если его шлёт новый ведущий
        with self.assertRaises(GameError) as ctx:
            store.draw_croc(code, p1["id"], p1["token"], 1, 0, 8, 0, [10, 10], gen)
        self.assertEqual((ctx.exception.code, ctx.exception.status), ("draw_conflict", 409))
        # а хост, который больше не ведущий, рисовать не может
        with self.assertRaises(GameError) as ctx:
            store.draw_croc(code, p0["id"], p0["token"], 1, 0, 8, 0, [10, 10], gen + 1)
        self.assertEqual(ctx.exception.code, "forbidden")
        # новый ведущий рисует в новом поколении
        st = store.draw_croc(code, p1["id"], p1["token"], 1, 3, 14, 0, [10, 20, 30, 40], gen + 1)
        self.assertEqual(st["croc_draw"], [{"id": 1, "c": 3, "w": 14, "p": [10, 20, 30, 40]}])

        # доигрываем пропусками до итогов: доска и счётчики рисования сбрасываются
        st = store.skip_croc(code, p1["id"], p1["token"])
        self.assertEqual(st["croc_draw"][0]["id"], 1)
        st = store.next_croc(code, p0["id"], p0["token"])
        for _ in range(3):
            expl_now = croc_explainer(players, st)
            st = store.skip_croc(code, expl_now["id"], expl_now["token"])
            st = store.next_croc(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["croc_draw"], [])
        self.assertEqual(st["croc_draw_version"], 0)
        self.assertEqual(st["croc_draw_gen"], 0)
        self.assertEqual(st["croc_total"], 5)
        # в итогах рисовать нельзя
        with self.assertRaises(GameError) as ctx:
            store.draw_croc(code, p0["id"], p0["token"], 1, 0, 8, 0, [1, 1], 0)
        self.assertEqual(ctx.exception.code, "conflict")
        st = store.to_lobby(code, p0["id"], p0["token"])
        self.assertEqual((st["croc_draw"], st["croc_draw_version"], st["croc_draw_gen"]), ([], 0, 0))

    def test_croc_draw_validation_clear_and_limits(self) -> None:
        store, clock, code, players, rng, st = self._croc_room(3, theme_index=0)
        p0, p1, p2 = players
        expl = p0
        gen = st["croc_draw_gen"]
        ver0 = st["croc_draw_version"]

        draw_default_points = [10, 10, 20, 20]

        def draw(pid=p0["id"], token=None, sid=1, color=0, width=8, offset=0,
                 points=draw_default_points, g=gen):
            return store.draw_croc(
                code, pid, token if token is not None else p0["token"], sid, color, width,
                offset, points, g,
            )

        def bad(expected_code, expected_status=400, **kw):
            with self.assertRaises(GameError) as ctx:
                draw(**kw)
            self.assertEqual(
                (ctx.exception.code, ctx.exception.status), (expected_code, expected_status), kw,
            )
            return ctx.exception

        # рисовать и очищать может только ведущий
        for pid, token in ((p1["id"], p1["token"]), (p2["id"], p2["token"])):
            with self.assertRaises(GameError) as ctx:
                store.draw_croc(code, pid, token, 1, 0, 8, 0, [1, 1], gen)
            self.assertEqual((ctx.exception.code, ctx.exception.status), ("forbidden", 403))
            with self.assertRaises(GameError) as ctx:
                store.clear_croc_draw(code, pid, token)
            self.assertEqual((ctx.exception.code, ctx.exception.status), ("forbidden", 403))
        # удалённый игрок / чужой токен — сессия не распознана
        with self.assertRaises(GameError) as ctx:
            store.draw_croc(code, p1["id"], "wrong-token", 1, 0, 8, 0, [1, 1], gen)
        self.assertEqual((ctx.exception.code, ctx.exception.status), ("session_lost", 403))
        self.assertEqual(store._rooms[code].croc_draw, [])

        # валидация параметров штриха
        for bad_sid in (0, -1, 1_000_001, 1.5, True, "1", None):
            bad("bad_request", sid=bad_sid)
        for bad_color in (-1, CROC_DRAW_COLORS, 7.1, True, "1", None):
            bad("bad_request", color=bad_color)
        for bad_width in (CROC_DRAW_MIN_WIDTH - 1, CROC_DRAW_MAX_WIDTH + 1, 8.5, True, "8", None):
            bad("bad_request", width=bad_width)
        for bad_offset in (-1, CROC_DRAW_MAX_POINTS + 1, 1.5, True, "0", None):
            bad("bad_request", offset=bad_offset)
        for bad_gen in (-1, 1_000_001, 1.5, True, "1", None):
            bad("bad_request", g=bad_gen)
        bad("draw_conflict", 409, g=gen + 5)
        bad("draw_conflict", 409, g=gen, points=[1, 1], offset=1)  # offset без такого штриха
        for bad_points in (
            [], [1], [1, 2, 3], "x", 5, None, (1, 2), {"x": 1},
            [True, 1], [1, False], [1.0, 2], ["1", 2],
            [-1, 0], [CROC_DRAW_W + 1, 0], [0, -1], [0, CROC_DRAW_H + 1],
            [0, 0] * (CROC_DRAW_MAX_POINTS_PER_REQUEST + 1),
        ):
            bad("bad_request", points=bad_points)
        self.assertEqual(store._rooms[code].croc_draw, [])
        self.assertEqual(store._rooms[code].croc_draw_version, ver0)

        # границы допустимых значений проходят
        st = draw(sid=5, color=CROC_DRAW_COLORS - 1, width=CROC_DRAW_MIN_WIDTH,
                  points=[0, 0, CROC_DRAW_W, CROC_DRAW_H])
        self.assertEqual(st["croc_draw"], [{
            "id": 5, "c": CROC_DRAW_COLORS - 1, "w": CROC_DRAW_MIN_WIDTH,
            "p": [0, 0, CROC_DRAW_W, CROC_DRAW_H],
        }])
        st = draw(sid=6, width=CROC_DRAW_MAX_WIDTH, points=[500, 320])
        self.assertEqual(st["croc_draw"][1]["p"], [500, 320])
        # параметры уже созданного штриха менять нельзя
        for kw in (
            {"sid": 5, "color": 2, "width": CROC_DRAW_MIN_WIDTH},
            {"sid": 6, "color": 0, "width": 9},
        ):
            with self.assertRaises(GameError) as ctx:
                draw(**kw)
            self.assertEqual((ctx.exception.code, ctx.exception.status), ("bad_request", 400))

        # очистка: доска пуста, версия и поколение выросли, старые запросы отклоняются
        ver_before = st["croc_draw_version"]
        st = store.clear_croc_draw(code, expl["id"], expl["token"])
        self.assertEqual(st["croc_draw"], [])
        self.assertEqual(st["croc_draw_version"], ver_before + 1)
        self.assertEqual(st["croc_draw_gen"], gen + 1)
        g2 = st["croc_draw_gen"]
        with self.assertRaises(GameError) as ctx:
            draw(sid=1, g=gen)
        self.assertEqual(ctx.exception.code, "draw_conflict")
        # повторная очистка пустой доски тоже безопасна
        st = store.clear_croc_draw(code, expl["id"], expl["token"])
        self.assertEqual((st["croc_draw"], st["croc_draw_gen"]), ([], g2 + 1))
        g3 = st["croc_draw_gen"]

        # лимит точек: 6000 пар суммарно, кусками по 600 пар
        chunk = [0, 0] * CROC_DRAW_MAX_POINTS_PER_REQUEST
        for i in range(CROC_DRAW_MAX_POINTS // CROC_DRAW_MAX_POINTS_PER_REQUEST):
            st = draw(sid=10, g=g3, offset=i * CROC_DRAW_MAX_POINTS_PER_REQUEST, points=chunk,
                      width=4, color=0)
        self.assertEqual(len(st["croc_draw"]), 1)
        self.assertEqual(len(st["croc_draw"][0]["p"]) // 2, CROC_DRAW_MAX_POINTS)
        full_points_ver = st["croc_draw_version"]
        with self.assertRaises(GameError) as ctx:
            draw(sid=10, g=g3, offset=CROC_DRAW_MAX_POINTS, points=[1, 1], width=4, color=0)
        self.assertEqual((ctx.exception.code, ctx.exception.status), ("draw_full", 409))
        with self.assertRaises(GameError) as ctx:
            draw(sid=11, g=g3, points=[1, 1])
        self.assertEqual(ctx.exception.code, "draw_full")
        self.assertEqual(store._rooms[code].croc_draw_version, full_points_ver)
        # дубликат уже принятого куска проходит, даже когда лимит достигнут — он ничего не добавляет
        st = draw(sid=10, g=g3, offset=0, points=chunk, width=4, color=0)
        self.assertEqual(st["croc_draw_version"], full_points_ver)

        # лимит штрихов: после очистки можно создать ровно 400
        st = store.clear_croc_draw(code, expl["id"], expl["token"])
        g4 = st["croc_draw_gen"]
        for sid in range(1, CROC_DRAW_MAX_STROKES + 1):
            draw(sid=sid, g=g4, points=[sid % (CROC_DRAW_W + 1), 0], width=2, color=0)
        room = store._rooms[code]
        self.assertEqual(len(room.croc_draw), CROC_DRAW_MAX_STROKES)
        with self.assertRaises(GameError) as ctx:
            draw(sid=CROC_DRAW_MAX_STROKES + 1, g=g4, points=[1, 1])
        self.assertEqual((ctx.exception.code, ctx.exception.status), ("draw_full", 409))
        self.assertEqual(len(room.croc_draw), CROC_DRAW_MAX_STROKES)


class QuizModeTests(unittest.TestCase):
    def _quiz_room(self, count: int = 3, seed: int = 7):
        store, clock = make_store(seed=seed)
        code, players = make_room(store, count)
        store.set_mode(code, players[0]["id"], players[0]["token"], "quiz")
        st = store.start_round(code, players[0]["id"], players[0]["token"])
        return store, clock, code, players, st

    def _correct_id(self, store, code):
        room = store._rooms[code]
        return room.quiz_questions[room.quiz_index]["correct_id"]

    def _wrong_id(self, store, code):
        room = store._rooms[code]
        question = room.quiz_questions[room.quiz_index]
        return next(o["id"] for o in question["options"] if o["id"] != question["correct_id"])

    def test_quiz_setup_validation_and_mode(self) -> None:
        store, clock, code, players, st = self._quiz_room(3)
        room = store._rooms[code]
        self.assertEqual(st["mode"], "quiz")
        self.assertEqual(st["mode_label"], "Дота-квиз")
        self.assertEqual(st["phase"], "quiz_question")
        self.assertEqual(st["round_number"], 1)
        self.assertEqual(st["quiz_total"], QUIZ_QUESTIONS)
        self.assertEqual(st["quiz_number"], 1)
        self.assertEqual(st["quiz_category"], "test")
        self.assertEqual(st["quiz_category_label"], "Dota 2")
        self.assertEqual(st["quiz_description"], room.quiz_questions[0]["description"])
        self.assertEqual(len(st["quiz_options"]), QUIZ_OPTIONS)
        self.assertEqual(len({o["id"] for o in st["quiz_options"]}), QUIZ_OPTIONS)
        self.assertEqual(len({o["name"] for o in st["quiz_options"]}), QUIZ_OPTIONS)
        ids = {o["id"] for o in st["quiz_options"]}
        self.assertIn(self._correct_id(store, code), ids)
        self.assertEqual(st["quiz_answered_ids"], [])
        self.assertEqual(st["quiz_answered_count"], 0)
        self.assertIsNone(st["quiz_correct_id"])
        self.assertEqual(st["quiz_answers"], [])
        self.assertEqual(st["quiz_turn_points"], [])
        self.assertEqual(st["quiz_summary"], [])
        self.assertIsNone(st["you"]["quiz_answer"])
        self.assertEqual(st["quiz_constraints"]["questions"], QUIZ_QUESTIONS)
        self.assertEqual(st["quiz_constraints"]["options"], QUIZ_OPTIONS)
        self.assertGreater(st["phase_remaining_ms"], 0)
        self.assertLessEqual(st["phase_remaining_ms"], QUIZ_QUESTION_SECONDS * 1000)
        # Квиз не расходует темы из колоды комнаты.
        self.assertEqual(room.used_theme_ids, set())
        self.assertEqual(store.themes_left(room), len(TEST_THEMES))
        self.assertEqual(len(room.quiz_questions), QUIZ_QUESTIONS)
        self.assertTrue(all(len(q["options"]) == QUIZ_OPTIONS for q in room.quiz_questions))

        # отвечать можно только в фазе вопроса и только участникам
        with self.assertRaises(GameError) as ctx:
            store.answer_quiz(code, players[0]["id"], players[0]["token"], "no-such-option")
        self.assertEqual(ctx.exception.code, "bad_request")
        for bad in (None, 42, True, [], {}):
            with self.assertRaises(GameError) as ctx:
                store.answer_quiz(code, players[0]["id"], players[0]["token"], bad)
            self.assertEqual(ctx.exception.code, "bad_request")
        # сменить ответ или ответить дважды нельзя
        correct = self._correct_id(store, code)
        wrong = self._wrong_id(store, code)
        st = store.answer_quiz(code, players[0]["id"], players[0]["token"], correct)
        self.assertIn(players[0]["id"], st["quiz_answered_ids"])
        self.assertEqual(st["you"]["quiz_answer"], correct)
        with self.assertRaises(GameError) as ctx:
            store.answer_quiz(code, players[0]["id"], players[0]["token"], wrong)
        self.assertEqual((ctx.exception.code, ctx.exception.status), ("already_answered", 409))
        with self.assertRaises(GameError) as ctx:
            store.next_quiz(code, players[0]["id"], players[0]["token"])
        self.assertEqual(ctx.exception.code, "conflict")

    def test_quiz_answers_scoring_reveal_and_next(self) -> None:
        store, clock, code, players, st = self._quiz_room(3)
        p0, p1, p2 = players
        correct = self._correct_id(store, code)
        wrong = self._wrong_id(store, code)
        st = store.answer_quiz(code, p0["id"], p0["token"], correct)
        self.assertEqual(st["phase"], "quiz_question")
        st = store.answer_quiz(code, p1["id"], p1["token"], correct)
        self.assertEqual(st["phase"], "quiz_question")
        st = store.answer_quiz(code, p2["id"], p2["token"], wrong)
        # все ответили — разгадка наступила сразу
        self.assertEqual(st["phase"], "quiz_reveal")
        self.assertEqual(st["quiz_correct_id"], correct)
        self.assertEqual(st["quiz_correct_name"], store._rooms[code].quiz_questions[0]["name"])
        self.assertEqual(st["quiz_first_correct_id"], p0["id"])
        self.assertEqual(st["quiz_first_correct_name"], p0["name"])
        self.assertFalse(st["quiz_timed_out"])
        self.assertEqual(st["quiz_answered_count"], 3)
        self.assertGreater(st["phase_remaining_ms"], 0)
        self.assertLessEqual(st["phase_remaining_ms"], QUIZ_REVEAL_SECONDS * 1000)
        answers = {a["player_id"]: a for a in st["quiz_answers"]}
        self.assertEqual(answers[p0["id"]]["points"], QUIZ_POINTS_CORRECT + QUIZ_POINTS_SPEED)
        self.assertEqual(answers[p1["id"]]["points"], QUIZ_POINTS_CORRECT)
        self.assertEqual(answers[p2["id"]]["points"], 0)
        self.assertTrue(answers[p0["id"]]["correct"])
        self.assertFalse(answers[p2["id"]]["correct"])
        tp = {r["id"]: r["points"] for r in st["quiz_turn_points"]}
        self.assertEqual(tp, {p0["id"]: 3, p1["id"]: 2})
        scores = {p["id"]: p["score"] for p in st["players"]}
        self.assertEqual(scores, {p0["id"]: 3, p1["id"]: 2, p2["id"]: 0})
        # после разгадки отвечать нельзя
        with self.assertRaises(GameError) as ctx:
            store.answer_quiz(code, p0["id"], p0["token"], correct)
        self.assertEqual(ctx.exception.code, "conflict")
        # только хост открывает следующий вопрос
        with self.assertRaises(GameError) as ctx:
            store.next_quiz(code, p1["id"], p1["token"])
        self.assertEqual(ctx.exception.code, "forbidden")
        st = store.next_quiz(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "quiz_question")
        self.assertEqual(st["quiz_number"], 2)
        self.assertEqual(st["quiz_answered_ids"], [])
        self.assertEqual(st["quiz_answers"], [])
        self.assertIsNone(st["you"]["quiz_answer"])
        self.assertEqual(st["quiz_correct_id"], None)
        # очки за первый вопрос сохраняются
        scores = {p["id"]: p["score"] for p in st["players"]}
        self.assertEqual(scores, {p0["id"]: 3, p1["id"]: 2, p2["id"]: 0})

    def test_quiz_timeouts_and_auto_advance(self) -> None:
        store, clock, code, players, st = self._quiz_room(3)
        p0, p1, p2 = players
        correct = self._correct_id(store, code)
        store.answer_quiz(code, p0["id"], p0["token"], correct)
        clock.advance(QUIZ_QUESTION_SECONDS + 0.1)
        st = store.get_state(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "quiz_reveal")
        self.assertTrue(st["quiz_timed_out"])
        answers = {a["player_id"]: a for a in st["quiz_answers"]}
        self.assertEqual(answers[p0["id"]]["points"], 3)
        self.assertIsNone(answers[p1["id"]]["option_id"])
        self.assertIsNone(answers[p2["id"]]["option_id"])
        # через 20 секунд вопрос сменяется сам
        clock.advance(QUIZ_REVEAL_SECONDS + 0.1)
        st = store.get_state(code, p1["id"], p1["token"])
        self.assertEqual(st["phase"], "quiz_question")
        self.assertEqual(st["quiz_number"], 2)
        self.assertEqual(st["quiz_answered_ids"], [])
        self.assertFalse(st["quiz_timed_out"])

    def test_quiz_full_game_winner_summary_and_to_lobby(self) -> None:
        store, clock, code, players, st = self._quiz_room(3)
        p0, p1, p2 = players
        first_question_name = store._rooms[code].quiz_questions[0]["name"]
        for qnum in range(1, QUIZ_QUESTIONS + 1):
            self.assertEqual(st["quiz_number"], qnum)
            correct = self._correct_id(store, code)
            wrong = self._wrong_id(store, code)
            store.answer_quiz(code, p0["id"], p0["token"], correct)
            store.answer_quiz(code, p1["id"], p1["token"], correct)
            st = store.answer_quiz(code, p2["id"], p2["token"], wrong)
            self.assertEqual(st["phase"], "quiz_reveal")
            st = store.next_quiz(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["winner"], p0["id"])
        self.assertEqual(st["quiz_winner_id"], p0["id"])
        self.assertIn(p0["name"], st["result_reason"])
        self.assertEqual(len(st["quiz_summary"]), QUIZ_QUESTIONS)
        first = st["quiz_summary"][0]
        self.assertEqual(first["number"], 1)
        self.assertEqual(first["correct_name"], first_question_name)
        self.assertEqual(len(first["answers"]), 3)
        self.assertEqual(len(first["points"]), 2)
        scores = {p["id"]: p["score"] for p in st["players"]}
        self.assertEqual(scores[p0["id"]], 3 * QUIZ_QUESTIONS)
        self.assertEqual(scores[p1["id"]], 2 * QUIZ_QUESTIONS)
        self.assertEqual(scores[p2["id"]], 0)
        rp = {r["id"]: r["points"] for r in st["round_points"]}
        self.assertEqual(rp[p0["id"]], 3 * QUIZ_QUESTIONS)
        self.assertEqual(rp[p1["id"]], 2 * QUIZ_QUESTIONS)
        # в итогах нельзя отвечать/листать вопросы
        with self.assertRaises(GameError) as ctx:
            store.next_quiz(code, p0["id"], p0["token"])
        self.assertEqual(ctx.exception.code, "conflict")
        with self.assertRaises(GameError) as ctx:
            store.answer_quiz(code, p0["id"], p0["token"], "x")
        self.assertEqual(ctx.exception.code, "conflict")
        # только хост возвращает в лобби, очки сохраняются, можно сменить игру
        with self.assertRaises(GameError) as ctx:
            store.to_lobby(code, p1["id"], p1["token"])
        self.assertEqual(ctx.exception.code, "forbidden")
        st = store.to_lobby(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "lobby")
        self.assertEqual(st["mode"], "quiz")
        self.assertEqual(st["quiz_summary"], [])
        self.assertEqual(st["quiz_total"], 0)
        self.assertEqual({p["id"]: p["score"] for p in st["players"]}, scores)
        st = store.set_mode(code, p0["id"], p0["token"], "codenames")
        self.assertEqual(st["mode"], "codenames")
        self.assertEqual(st["mode_label"], "Кодовые имена")

    def test_quiz_draw_and_leave_cancel(self) -> None:
        store, clock, code, players, st = self._quiz_room(3)
        p0, p1, p2 = players
        for i in range(QUIZ_QUESTIONS):
            wrong = self._wrong_id(store, code)
            for p in players:
                st = store.answer_quiz(code, p["id"], p["token"], wrong)
            self.assertEqual(st["phase"], "quiz_reveal")
            st = store.next_quiz(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["winner"], "draw")
        self.assertIsNone(st["quiz_winner_id"])
        self.assertIn("ничья", st["result_reason"])
        self.assertEqual({p["id"]: p["score"] for p in st["players"]}, {p["id"]: 0 for p in players})
        self.assertEqual(len(st["quiz_summary"]), QUIZ_QUESTIONS)

        # выход во время вопроса при нехватке игроков отменяет игру
        store2, clock2, code2, players2, st2 = self._quiz_room(3)
        res = store2.leave_room(code2, players2[2]["id"], players2[2]["token"])
        self.assertFalse(res["closed"])
        st2 = store2.get_state(code2, players2[0]["id"], players2[0]["token"])
        self.assertEqual(st2["phase"], "lobby")
        self.assertIn("Игра отменена", st2["notice"])
        self.assertEqual(st2["quiz_total"], 0)

    def test_quiz_first_bonus_transfers_after_author_leaves(self) -> None:
        store, clock, code, players, st = self._quiz_room(4)
        p0, p1, p2, p3 = players
        correct = self._correct_id(store, code)
        wrong = self._wrong_id(store, code)
        store.answer_quiz(code, p0["id"], p0["token"], correct)
        store.leave_room(code, p0["id"], p0["token"])
        st = store.get_state(code, p1["id"], p1["token"])
        self.assertEqual(st["phase"], "quiz_question")
        self.assertEqual(len(st["players"]), 3)
        store.answer_quiz(code, p1["id"], p1["token"], correct)
        store.answer_quiz(code, p2["id"], p2["token"], wrong)
        st = store.answer_quiz(code, p3["id"], p3["token"], wrong)
        # теперь p1 — первый верно ответивший из оставшихся, получает +3
        self.assertEqual(st["phase"], "quiz_reveal")
        answers = {a["player_id"]: a for a in st["quiz_answers"]}
        self.assertEqual(answers[p1["id"]]["points"], QUIZ_POINTS_CORRECT + QUIZ_POINTS_SPEED)
        self.assertEqual(st["quiz_first_correct_name"], p1["name"])


class CodenamesModeTests(unittest.TestCase):
    def _codenames_room(self, count: int = 5):
        store, clock = make_store(rng=ScriptedRng(theme_index=0, spy_index=-1, random_value=0.0))
        code, players = make_room(store, count)
        store.set_mode(code, players[0]["id"], players[0]["token"], "codenames")
        st = store.start_round(code, players[0]["id"], players[0]["token"])
        return store, clock, code, players, st

    def _by_id(self, players, pid):
        return next(p for p in players if p["id"] == pid)

    def _correct_clue(self, n: int = 1) -> str:
        return f"Ъыф{n}"

    def _state(self, store, code, player):
        return store.get_state(code, player["id"], player["token"])

    def _captain(self, st, team):
        return st["codenames_captains"][team]

    def _clue(self, store, code, players, st, word="Ъыф", number=9):
        team = st["codenames_turn_team"]
        cap_id = self._captain(st, team)["id"]
        cap = self._by_id(players, cap_id)
        return store.submit_codenames_clue(code, cap_id, cap["token"], word, number)

    def _guess(self, store, code, players, st, index):
        team = st["codenames_turn_team"]
        cap_id = self._captain(st, team)["id"]
        team_ids = [m["id"] for m in st["codenames_teams"][team]]
        guessers = [x for x in team_ids if x != cap_id] or team_ids
        p = self._by_id(players, guessers[0])
        return store.guess_codenames(code, p["id"], p["token"], index)

    def test_codenames_bank_and_mode(self) -> None:
        self.assertEqual(len(CODENAMES_WORDS), 102)
        self.assertEqual(len(set(CODENAMES_WORDS)), 102)
        self.assertTrue(all(" " not in w and w for w in CODENAMES_WORDS))
        self.assertGreaterEqual(len(CODENAMES_WORDS), 25)
        self.assertEqual(len(set(w.lower() for w in CODENAMES_WORDS)), 102)
        store, clock, code, players, st = self._codenames_room(5)
        self.assertEqual(st["mode"], "codenames")
        self.assertEqual(st["mode_label"], "Кодовые имена")
        self.assertEqual(st["phase"], "codenames_clue")
        self.assertEqual(len(st["codenames_board"]), CODENAMES_GRID)
        words = [c["word"] for c in st["codenames_board"]]
        self.assertEqual(len(words), 25)
        self.assertEqual(len(set(words)), 25)
        self.assertTrue(all(w in CODENAMES_WORDS for w in words))
        self.assertEqual(store._rooms[code].used_theme_ids, set())
        self.assertEqual(store.themes_left(store._rooms[code]), len(TEST_THEMES))
        # команды, капитаны и стартовая команда
        teams = st["codenames_teams"]
        team_ids = [m["id"] for team in ("radiant", "dire") for m in teams[team]]
        self.assertEqual(sorted(team_ids), sorted(p["id"] for p in players))
        self.assertEqual(abs(len(teams["radiant"]) - len(teams["dire"])), 1)
        for team in ("radiant", "dire"):
            self.assertTrue(teams[team])
            caps = [m for m in teams[team] if m["is_captain"]]
            self.assertEqual(len(caps), 1)
            self.assertEqual(st["codenames_captains"][team]["id"], caps[0]["id"])
        self.assertEqual(st["codenames_start_team"], st["codenames_turn_team"])
        self.assertIn(st["codenames_turn_team"], ("radiant", "dire"))
        # ключ-карта: 9/8/7/1 (смотрим внутреннее поле, т.к. хост-оперативник ключа не видит)
        owners = [c["owner"] for c in store._rooms[code].codenames_board]
        first = st["codenames_start_team"]
        second = "radiant" if first == "dire" else "dire"
        self.assertEqual(owners.count(first), CODENAMES_FIRST_CARDS)
        self.assertEqual(owners.count(second), CODENAMES_SECOND_CARDS)
        self.assertEqual(owners.count("neutral"), CODENAMES_NEUTRAL_CARDS)
        self.assertEqual(owners.count("assassin"), CODENAMES_ASSASSIN_CARDS)
        self.assertEqual(st["codenames_remaining"], {first: 9, second: 8})
        self.assertEqual(st["codenames_constraints"]["grid"], CODENAMES_GRID)
        self.assertEqual(st["codenames_constraints"]["size"], 5)
        self.assertEqual(st["codenames_constraints"]["cards_first"], CODENAMES_FIRST_CARDS)
        self.assertEqual(st["codenames_constraints"]["cards_second"], CODENAMES_SECOND_CARDS)
        self.assertEqual(st["codenames_constraints"]["cards_neutral"], CODENAMES_NEUTRAL_CARDS)
        self.assertEqual(st["codenames_constraints"]["cards_assassin"], CODENAMES_ASSASSIN_CARDS)
        self.assertEqual(st["codenames_constraints"]["clue_max_len"], CODENAMES_CLUE_MAX_LEN)
        self.assertEqual(st["codenames_constraints"]["points_win"], CODENAMES_POINTS_WIN)

    def test_codenames_key_privacy_and_you_flags(self) -> None:
        store, clock, code, players, st = self._codenames_room(5)
        p0, p1, p2, p3, p4 = players
        # Детерминированный ScriptedRng: radiant [P0,P1,P2], dire [P3,P4],
        # капитаны — последние в команде (P2 и P4), первым ходит dire.
        self.assertEqual(st["codenames_turn_team"], "dire")
        self.assertEqual(self._captain(st, "radiant")["id"], p2["id"])
        self.assertEqual(self._captain(st, "dire")["id"], p4["id"])
        for cap in (p2, p4):
            sc = self._state(store, code, cap)
            self.assertTrue(sc["you"]["codenames_is_captain"])
            self.assertTrue(all(c["owner"] is not None for c in sc["codenames_board"]))
            self.assertFalse(sc["you"]["codenames_can_guess"])
        self.assertTrue(self._state(store, code, p4)["you"]["codenames_can_clue"])
        self.assertFalse(self._state(store, code, p2)["you"]["codenames_can_clue"])
        for op in (p0, p1, p3):
            so = self._state(store, code, op)
            self.assertFalse(so["you"]["codenames_is_captain"])
            self.assertFalse(so["you"]["codenames_can_clue"])
            self.assertFalse(so["you"]["codenames_can_guess"])
            self.assertFalse(so["you"]["codenames_can_end_turn"])
            self.assertTrue(all(c["owner"] is None for c in so["codenames_board"]))
        self.assertEqual(self._state(store, code, p3)["you"]["codenames_team"], "dire")
        self.assertEqual(self._state(store, code, p0)["you"]["codenames_team"], "radiant")
        # приватность держится и в разгадывании: цвета скрыты до открытия
        st = self._clue(store, code, players, st, "Ъыф", 2)
        self.assertEqual(st["phase"], "codenames_guess")
        so = self._state(store, code, p3)
        self.assertTrue(so["you"]["codenames_can_guess"])
        self.assertTrue(all(c["owner"] is None for c in so["codenames_board"]))
        self.assertEqual(so["codenames_clue_word"], "Ъыф")
        self.assertEqual(so["codenames_clue_number"], 2)
        self.assertEqual(so["codenames_guesses_left"], 3)
        self.assertEqual(so["codenames_turn_guesses"], 0)
        # после открытия своей карточки её цвет виден всем, остальные — нет
        st = self._guess(store, code, players, st, 0)
        so = self._state(store, code, p3)
        self.assertEqual(so["codenames_board"][0]["owner"], "dire")
        self.assertTrue(so["codenames_board"][0]["revealed"])
        self.assertTrue(all(c["owner"] is None for c in so["codenames_board"][1:]))
        log = so["codenames_log"]
        self.assertEqual(log[0]["type"], "clue")
        self.assertEqual(log[0]["word"], "Ъыф")
        self.assertEqual(log[1]["type"], "guess")
        self.assertEqual(log[1]["index"], 0)
        self.assertEqual(log[1]["owner"], "dire")

    def test_codenames_clue_validation_same_root_and_number(self) -> None:
        store, clock, code, players, st = self._codenames_room(5)
        p0, p1, p2, p3, p4 = players
        room = store._rooms[code]
        board_word = st["codenames_board"][0]["word"]
        # не капитан / капитан другой команды / оперативник — 403
        for p in (p0, p1, p2, p3):
            with self.assertRaises(GameError) as ctx:
                store.submit_codenames_clue(code, p["id"], p["token"], "Ъыф", 2)
            self.assertEqual((ctx.exception.code, ctx.exception.status), ("forbidden", 403))
        for bad_word in ("Два слова", "", "   ", "12345", "-", "Ъыф\nвторое", "x" * (CODENAMES_CLUE_MAX_LEN + 1), None, 42):
            with self.assertRaises(GameError) as ctx:
                store.submit_codenames_clue(code, p4["id"], p4["token"], bad_word, 2)
            self.assertEqual((ctx.exception.code, ctx.exception.status), ("bad_request", 400), bad_word)
        for bad_num in (0, 10, -1, 1.5, True, False, None, "abc", "2.5", "0", "10", 100):
            with self.assertRaises(GameError) as ctx:
                store.submit_codenames_clue(code, p4["id"], p4["token"], "Ъыф", bad_num)
            self.assertEqual((ctx.exception.code, ctx.exception.status), ("bad_request", 400), bad_num)
        # слово с поля и однокоренные запрещены
        with self.assertRaises(GameError) as ctx:
            store.submit_codenames_clue(code, p4["id"], p4["token"], board_word, 2)
        self.assertEqual((ctx.exception.code, ctx.exception.status), ("clue_violates", 400))
        self.assertIn(board_word, [c["word"] for c in st["codenames_board"]])
        self.assertTrue(clue_matches_word(board_word, board_word + "ик"))
        with self.assertRaises(GameError) as ctx:
            store.submit_codenames_clue(code, p4["id"], p4["token"], board_word + "ик", 2)
        self.assertEqual(ctx.exception.code, "clue_violates")
        self.assertTrue(clue_violates_board(board_word, [board_word]))
        # всё ещё фаза подсказки, ничего не записалось
        self.assertEqual(room.phase, "codenames_clue")
        self.assertEqual(st["codenames_log"], [])
        # корректные границы: число 1..9, строка-число разрешена
        st = store.submit_codenames_clue(code, p4["id"], p4["token"], "Ъыф", 9)
        self.assertEqual(st["phase"], "codenames_guess")
        self.assertEqual(st["codenames_clue_number"], 9)
        self.assertEqual(st["codenames_guesses_left"], 10)
        self.assertEqual(st["codenames_turn_guesses"], 0)
        self.assertEqual(st["codenames_log"][-1]["type"], "clue")
        self.assertEqual(st["codenames_log"][-1]["captain_id"], p4["id"])

    def test_codenames_guess_restrictions_own_neutral_and_limit(self) -> None:
        store, clock, code, players, st = self._codenames_room(5)
        p0, p1, p2, p3, p4 = players
        st = self._clue(store, code, players, st, "Ъыф", 2)  # 3 попытки
        # капитан ходящей команды и игроки другой команды открывать не могут
        with self.assertRaises(GameError) as ctx:
            store.guess_codenames(code, p4["id"], p4["token"], 0)
        self.assertEqual((ctx.exception.code, ctx.exception.status), ("forbidden", 403))
        for p in (p0, p1, p2):
            with self.assertRaises(GameError) as ctx:
                store.guess_codenames(code, p["id"], p["token"], 0)
            self.assertEqual((ctx.exception.code, ctx.exception.status), ("forbidden", 403))
        for bad_idx in (-1, 25, 100, 1.5, True, False, None, "abc", "1.5"):
            with self.assertRaises(GameError) as ctx:
                store.guess_codenames(code, p3["id"], p3["token"], bad_idx)
            self.assertEqual((ctx.exception.code, ctx.exception.status), ("bad_request", 400), bad_idx)
        # своя карточка — можно продолжать
        st = self._guess(store, code, players, st, 0)
        self.assertEqual(st["phase"], "codenames_guess")
        self.assertEqual(st["codenames_turn_guesses"], 1)
        self.assertEqual(st["codenames_guesses_left"], 2)
        self.assertEqual(st["codenames_turn_team"], "dire")
        with self.assertRaises(GameError) as ctx:
            store.guess_codenames(code, p3["id"], p3["token"], 0)
        self.assertEqual((ctx.exception.code, ctx.exception.status), ("card_revealed", 409))
        # своя вторая карточка — попытки ещё есть (limit = 2, попыток 3)
        st = self._guess(store, code, players, st, 1)
        self.assertEqual(st["phase"], "codenames_guess")
        self.assertEqual(st["codenames_turn_guesses"], 2)
        self.assertEqual(st["codenames_guesses_left"], 1)
        st = self._guess(store, code, players, st, 2)
        # попытки кончились (3 = число 2 + 1) — ход сразу переходит radiant
        self.assertEqual(st["phase"], "codenames_clue")
        self.assertEqual(st["codenames_turn_team"], "radiant")
        self.assertEqual(st["codenames_guesses_left"], 0)
        self.assertEqual(st["codenames_turn_guesses"], 0)
        self.assertEqual(st["codenames_log"][-1]["type"], "turn_end")
        self.assertEqual(st["codenames_log"][-1]["reason"], "limit")
        self.assertEqual(st["codenames_remaining"], {"radiant": 8, "dire": 6})
        # radiant: нейтральная карточка сразу передаёт ход dire
        st = self._clue(store, code, players, st, "Ъыф2", 1)
        self.assertEqual(st["codenames_turn_team"], "radiant")
        neutral_idx = next(c["index"] for c in self._state(store, code, p2)["codenames_board"] if c["owner"] == "neutral")
        st = self._guess(store, code, players, st, neutral_idx)
        self.assertEqual(st["phase"], "codenames_clue")
        self.assertEqual(st["codenames_turn_team"], "dire")
        self.assertEqual(st["codenames_log"][-2]["type"], "guess")
        self.assertEqual(st["codenames_log"][-2]["owner"], "neutral")
        self.assertEqual(st["codenames_log"][-1]["reason"], "neutral")
        self.assertTrue(st["codenames_board"][neutral_idx]["revealed"])
        self.assertEqual(st["codenames_remaining"], {"radiant": 8, "dire": 6})

    def test_codenames_opponent_card_passes_turn_and_can_win(self) -> None:
        store, clock, code, players, st = self._codenames_room(5)
        st = self._clue(store, code, players, st, "Ъыф", 9)
        # открываем карточку соперника — она засчитывается radiant, ход сразу его
        st = self._guess(store, code, players, st, 9)
        self.assertEqual(st["phase"], "codenames_clue")
        self.assertEqual(st["codenames_turn_team"], "radiant")
        self.assertEqual(st["codenames_remaining"], {"radiant": 7, "dire": 9})
        self.assertTrue(st["codenames_board"][9]["revealed"])
        self.assertEqual(st["codenames_log"][-1]["type"], "turn_end")
        self.assertEqual(st["codenames_log"][-1]["reason"], "opponent_card")
        # если последняя карточка соперника открыта — соперник сразу побеждает
        store2, clock2, code2, players2, st2 = self._codenames_room(5)
        room2 = store2._rooms[code2]
        for idx in range(9, 16):
            room2.codenames_board[idx]["revealed"] = True
        st2 = self._clue(store2, code2, players2, st2, "Ъыф", 2)
        st2 = self._guess(store2, code2, players2, st2, 16)
        self.assertEqual(st2["phase"], "result")
        self.assertEqual(st2["winner"], "radiant")
        self.assertEqual(st2["codenames_winner_team"], "radiant")
        self.assertIn("открыла все свои карточки", st2["result_reason"])
        scores = {p["id"]: p["score"] for p in st2["players"]}
        for m in st2["codenames_teams"]["radiant"]:
            self.assertEqual(scores[m["id"]], CODENAMES_POINTS_WIN)
        for m in st2["codenames_teams"]["dire"]:
            self.assertEqual(scores[m["id"]], 0)

    def test_codenames_assassin_loses_and_result_to_lobby(self) -> None:
        store, clock, code, players, st = self._codenames_room(5)
        p0, p1, p2, p3, p4 = players
        st = self._clue(store, code, players, st, "Ъыф", 2)
        assassin_idx = next(c["index"] for c in self._state(store, code, p4)["codenames_board"] if c["owner"] == "assassin")
        st = self._guess(store, code, players, st, assassin_idx)
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["winner"], "radiant")
        self.assertEqual(st["codenames_winner_team"], "radiant")
        self.assertIn("Убийцу", st["result_reason"])
        scores = {p["id"]: p["score"] for p in st["players"]}
        for m in st["codenames_teams"]["radiant"]:
            self.assertEqual(scores[m["id"]], CODENAMES_POINTS_WIN)
        for m in st["codenames_teams"]["dire"]:
            self.assertEqual(scores[m["id"]], 0)
        # в итогах ключ-карта открыта всем, даже оперативникам
        for p in (p0, p1, p3):
            sr = self._state(store, code, p)
            self.assertEqual(sr["phase"], "result")
            self.assertTrue(all(c["owner"] is not None for c in sr["codenames_board"]))
            self.assertFalse(sr["you"]["codenames_can_guess"])
            self.assertFalse(sr["you"]["codenames_can_clue"])
            self.assertFalse(sr["you"]["codenames_can_end_turn"])
        rp = {r["id"]: r["points"] for r in st["round_points"]}
        self.assertEqual(len(rp), 3)
        # только хост может вернуться в лобби; доска и лог сбрасываются, очки — нет
        with self.assertRaises(GameError) as ctx:
            store.to_lobby(code, p1["id"], p1["token"])
        self.assertEqual(ctx.exception.code, "forbidden")
        with self.assertRaises(GameError) as ctx:
            store.guess_codenames(code, p3["id"], p3["token"], 0)
        self.assertEqual(ctx.exception.code, "conflict")
        st = store.to_lobby(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "lobby")
        self.assertEqual(st["mode"], "codenames")
        self.assertEqual(st["codenames_board"], [])
        self.assertEqual(st["codenames_log"], [])
        self.assertEqual(st["codenames_teams"], {"radiant": [], "dire": []})
        self.assertEqual({p["id"]: p["score"] for p in st["players"]}, scores)
        # можно переключить игру и начать новую
        st = store.set_mode(code, p0["id"], p0["token"], "quiz")
        self.assertEqual(st["mode"], "quiz")
        st = store.start_round(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "quiz_question")
        self.assertEqual(st["mode"], "quiz")

    def test_codenames_own_cards_win_and_scores(self) -> None:
        store, clock, code, players, st = self._codenames_room(5)
        st = self._clue(store, code, players, st, "Ъыф", 9)
        # У dire 9 своих карточек (индексы 0..8); открываем все за один ход.
        for idx in range(8):
            st = self._guess(store, code, players, st, idx)
            self.assertEqual(st["phase"], "codenames_guess")
        st = self._guess(store, code, players, st, 8)
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["winner"], "dire")
        self.assertEqual(st["codenames_winner_team"], "dire")
        self.assertIn("открыла все свои карточки", st["result_reason"])
        scores = {p["id"]: p["score"] for p in st["players"]}
        for m in st["codenames_teams"]["dire"]:
            self.assertEqual(scores[m["id"]], CODENAMES_POINTS_WIN)
        for m in st["codenames_teams"]["radiant"]:
            self.assertEqual(scores[m["id"]], 0)
        self.assertEqual(st["codenames_remaining"], {"radiant": 8, "dire": 0})
        self.assertEqual(len([c for c in st["codenames_board"] if c["revealed"]]), 9)

    def test_codenames_voluntary_end_turn_and_3_player_captain_fallback(self) -> None:
        store, clock, code, players, st = self._codenames_room(5)
        p0, p1, p2, p3, p4 = players
        st = self._clue(store, code, players, st, "Ъыф", 9)
        # до первой открытой карточки закончить ход нельзя
        for p in (p3, p4, p0):
            with self.assertRaises(GameError) as ctx:
                store.end_codenames_turn(code, p["id"], p["token"])
            self.assertEqual((ctx.exception.code, ctx.exception.status), ("must_guess" if p is p3 else "forbidden", 409 if p is p3 else 403))
        st = self._guess(store, code, players, st, 0)
        self.assertTrue(self._state(store, code, p3)["you"]["codenames_can_end_turn"])
        self.assertFalse(self._state(store, code, p4)["you"]["codenames_can_end_turn"])
        with self.assertRaises(GameError) as ctx:
            store.end_codenames_turn(code, p4["id"], p4["token"])
        self.assertEqual(ctx.exception.code, "forbidden")
        st = store.end_codenames_turn(code, p3["id"], p3["token"])
        self.assertEqual(st["phase"], "codenames_clue")
        self.assertEqual(st["codenames_turn_team"], "radiant")
        self.assertEqual(st["codenames_log"][-1]["reason"], "voluntary")
        self.assertEqual(st["codenames_guesses_left"], 0)

        # 3 игрока: radiant [P0,P1] (капитан P1), dire [P2] (капитан и оперативник P2)
        store3, clock3, code3, players3, st3 = self._codenames_room(3)
        q0, q1, q2 = players3
        # ScriptedRng: стартует dire, капитан dire — P2; он один в команде
        self.assertEqual(st3["codenames_turn_team"], "dire")
        self.assertEqual(self._captain(st3, "dire")["id"], q2["id"])
        self.assertTrue(self._state(store3, code3, q2)["you"]["codenames_can_clue"])
        st3 = store3.submit_codenames_clue(code3, q2["id"], q2["token"], "Ъыф", 2)
        self.assertEqual(st3["phase"], "codenames_guess")
        self.assertTrue(self._state(store3, code3, q2)["you"]["codenames_can_guess"])
        # капитан-одиночка сам открывает карточку
        st3 = store3.guess_codenames(code3, q2["id"], q2["token"], 0)
        self.assertEqual(st3["phase"], "codenames_guess")
        self.assertEqual(st3["codenames_turn_guesses"], 1)
        st3 = store3.end_codenames_turn(code3, q2["id"], q2["token"])
        self.assertEqual(st3["phase"], "codenames_clue")
        self.assertEqual(st3["codenames_turn_team"], "radiant")

    def test_codenames_timeouts(self) -> None:
        store, clock, code, players, st = self._codenames_room(5)
        p0, p1, p2, p3, p4 = players
        self.assertEqual(st["codenames_turn_team"], "dire")
        clock.advance(CODENAMES_CLUE_SECONDS + 0.1)
        st = store.get_state(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "codenames_clue")
        self.assertEqual(st["codenames_turn_team"], "radiant")
        self.assertEqual(st["codenames_log"][-1]["type"], "turn_end")
        self.assertEqual(st["codenames_log"][-1]["reason"], "clue_timeout")
        # подсказка radiant, затем таймаут отгадывания
        st = store.submit_codenames_clue(code, p2["id"], p2["token"], "Ъыф", 2)
        self.assertEqual(st["phase"], "codenames_guess")
        clock.advance(CODENAMES_GUESS_SECONDS + 0.1)
        st = store.get_state(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "codenames_clue")
        self.assertEqual(st["codenames_turn_team"], "dire")
        self.assertEqual(st["codenames_log"][-1]["reason"], "guess_timeout")
        self.assertEqual(st["codenames_guesses_left"], 0)
        self.assertEqual(st["codenames_turn_guesses"], 0)

    def test_codenames_leave_and_team_empty_cancel(self) -> None:
        store, clock, code, players, st = self._codenames_room(6)
        p0, p1, p2, p3, p4, p5 = players
        # radiant [P0,P1,P2] (капитан P2), dire [P3,P4,P5] (капитан P5), старт dire
        self.assertEqual(self._captain(st, "dire")["id"], p5["id"])
        self.assertEqual(self._captain(st, "radiant")["id"], p2["id"])
        # уходит оперативник dire — команда и капитан на месте
        store.leave_room(code, p4["id"], p4["token"])
        st = store.get_state(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "codenames_clue")
        self.assertEqual([m["id"] for m in st["codenames_teams"]["dire"]], [p3["id"], p5["id"]])
        self.assertEqual(st["codenames_turn_team"], "dire")
        # уходит капитан dire — капитан переназначается из оставшихся (P3)
        store.leave_room(code, p5["id"], p5["token"])
        st = store.get_state(code, p0["id"], p0["token"])
        self.assertEqual([m["id"] for m in st["codenames_teams"]["dire"]], [p3["id"]])
        self.assertEqual(st["codenames_captains"]["dire"]["id"], p3["id"])
        self.assertTrue(self._state(store, code, p3)["you"]["codenames_can_clue"])
        # уходит капитан radiant P2 — капитан P1; остаётся 3 игрока
        store.leave_room(code, p2["id"], p2["token"])
        st = store.get_state(code, p0["id"], p0["token"])
        self.assertEqual(st["codenames_captains"]["radiant"]["id"], p1["id"])
        self.assertEqual(len(st["players"]), 3)
        # уходит ещё один — меньше 3, игра отменяется в лобби
        store.leave_room(code, p1["id"], p1["token"])
        st = store.get_state(code, p0["id"], p0["token"])
        self.assertEqual(st["phase"], "lobby")
        self.assertIn("Игра отменена", st["notice"])
        self.assertEqual(st["codenames_board"], [])
        self.assertEqual({p["id"]: p["score"] for p in st["players"]}, {p0["id"]: 0, p3["id"]: 0})

        # 6 игроков: уход всех троих из dire опустошает команду — отмена при 3 игроках
        store2, clock2, code2, players2, st2 = self._codenames_room(6)
        for p in (players2[3], players2[4], players2[5]):
            store2.leave_room(code2, p["id"], p["token"])
        st2 = store2.get_state(code2, players2[0]["id"], players2[0]["token"])
        self.assertEqual(st2["phase"], "lobby")
        self.assertIn("без игроков", st2["notice"])
        self.assertEqual(len(st2["players"]), 3)

    def test_codenames_join_blocked_and_repeat_round(self) -> None:
        store, clock, code, players, st = self._codenames_room(5)
        for stage in ("codenames_clue", "codenames_guess"):
            with self.subTest(stage=stage):
                current = store._rooms[code].phase
                self.assertEqual(current, stage)
                with self.assertRaises(GameError) as ctx:
                    store.join_room(code, "Late")
                self.assertEqual(ctx.exception.code, "conflict")
                if stage == "codenames_clue":
                    st = self._clue(store, code, players, st, "Ъыф", 2)
        # завершаем игру Убийцей, затем «Играть ещё» без лобби начинает новый раунд
        # (при детерминированном ScriptedRng Убийца — последняя карточка, индекс 24)
        assassin_idx = 24
        # после подсказки dire всё ещё ходит dire
        st = self._guess(store, code, players, st, assassin_idx)
        self.assertEqual(st["phase"], "result")
        scores_before = {p["id"]: p["score"] for p in st["players"]}
        st = store.start_round(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["phase"], "codenames_clue")
        self.assertEqual(st["round_number"], 2)
        self.assertEqual(st["codenames_board"][0]["revealed"], False)
        self.assertEqual(len(st["codenames_board"]), 25)
        self.assertEqual({p["id"]: p["score"] for p in st["players"]}, scores_before)


if __name__ == "__main__":
    unittest.main()
