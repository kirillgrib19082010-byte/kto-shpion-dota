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

from game import (  # noqa: E402
    FACT_GUESS_SECONDS,
    FACT_MAX_LEN,
    FACT_REVEAL_SECONDS,
    FACT_WRITE_SECONDS,
    GUESS_SECONDS,
    JUDGE_SECONDS,
    MIN_PLAYERS,
    MODES,
    NAME_MAX,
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
        self.assertEqual(store.themes_left(), len(TEST_THEMES) - 1)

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
        self.assertEqual(store.themes_left(), len(TEST_THEMES) - 1)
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
        # тема уже выпала — обратно в колоду не возвращается
        self.assertEqual(store.themes_left(), len(TEST_THEMES) - 1)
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
        self.assertEqual(store.themes_left(), 0)
        with self.assertRaises(GameError) as ctx:
            store.start_round(code, players[0]["id"], players[0]["token"])
        self.assertEqual(ctx.exception.code, "no_themes")
        self.assertEqual(ctx.exception.status, 409)
        # после отказа состояние осталось result
        self.assertEqual(store._rooms[code].phase, "result")

    def test_theme_never_repeats_across_rooms(self) -> None:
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
        self.assertNotEqual(first_theme, second_theme)
        self.assertEqual(store.themes_left(), len(TEST_THEMES) - 2)

    def test_used_themes_persist_across_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            used_file = Path(tmp) / "data" / "used_themes.json"
            store1 = GameStore(
                themes=TEST_THEMES,
                rng=ScriptedRng(theme_index=0, spy_index=-1, random_value=0.0),
                used_file=used_file,
                persist=True,
            )
            code1, players1 = make_room(store1, 3, "A")
            store1.start_round(code1, players1[0]["id"], players1[0]["token"])
            self.assertEqual(store1._rooms[code1].theme["id"], "t1")
            self.assertTrue(used_file.exists())
            saved = json.loads(used_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["used_theme_ids"], ["t1"])

            # «Перезапуск сервера»: новый GameStore читает тот же файл
            store2 = GameStore(
                themes=TEST_THEMES,
                rng=ScriptedRng(theme_index=0, spy_index=-1, random_value=0.0),
                used_file=used_file,
                persist=True,
            )
            self.assertEqual(store2.used_theme_ids(), ["t1"])
            self.assertEqual(store2.themes_left(), len(TEST_THEMES) - 1)
            code2, players2 = make_room(store2, 3, "B")
            store2.start_round(code2, players2[0]["id"], players2[0]["token"])
            self.assertEqual(store2._rooms[code2].theme["id"], "t2")
            saved = json.loads(used_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["used_theme_ids"], ["t1", "t2"])

            # и в первой (старой) комнате из первого запуска тема тоже не повторится
            code3, players3 = make_room(store1, 3, "C")
            store1.start_round(code3, players3[0]["id"], players3[0]["token"])
            self.assertEqual(store1._rooms[code3].theme["id"], "t2")

    def test_used_file_ignores_unknown_ids_and_corruption(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            used_file = Path(tmp) / "used.json"
            used_file.write_text('{"used_theme_ids": ["pudge", "unknown-theme", 42]}', encoding="utf-8")
            store = GameStore(rng=ScriptedRng(theme_index=0, spy_index=-1, random_value=0.0), used_file=used_file)
            self.assertEqual(store.used_theme_ids(), ["pudge"])
            self.assertEqual(store.themes_left(), len(THEMES) - 1)
            code, players = make_room(store, 3)
            store.start_round(code, players[0]["id"], players[0]["token"])
            self.assertNotEqual(store._rooms[code].theme["id"], "pudge")
            saved = json.loads(used_file.read_text(encoding="utf-8"))
            self.assertIn("pudge", saved["used_theme_ids"])
            self.assertEqual(len(saved["used_theme_ids"]), 2)

            used_file.write_text("{broken json", encoding="utf-8")
            store2 = GameStore(used_file=used_file)
            self.assertEqual(store2.used_theme_ids(), [])
            self.assertEqual(store2.themes_left(), len(THEMES))

    def test_env_used_file_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "custom-used.json"
            with mock.patch.dict(os.environ, {USED_THEMES_ENV: str(path)}):
                self.assertEqual(default_used_file(), path)
                store = GameStore(rng=ScriptedRng(theme_index=0, spy_index=-1, random_value=0.0))
                code, players = make_room(store, 3)
                store.start_round(code, players[0]["id"], players[0]["token"])
                self.assertTrue(path.exists())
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
        self.assertEqual(MODES, ("spy", "facts", "whoami"))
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


if __name__ == "__main__":
    unittest.main()
