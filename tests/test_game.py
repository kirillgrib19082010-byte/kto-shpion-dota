"""Тесты игровой логики «Кто шпион? Dota 2 edition» (без сети)."""

from __future__ import annotations

import os
import random
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from game import (  # noqa: E402
    GUESS_SECONDS,
    MIN_PLAYERS,
    NAME_MAX,
    ROUND_CHOICES,
    VOTING_SECONDS,
    GameError,
    GameStore,
)
from locations import LOCATIONS  # noqa: E402


class Clock:
    def __init__(self) -> None:
        self.t = 1_700_000_000.0

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class FixedRng:
    """Предсказуемый генератор: локация по индексу, шпион по индексу, порядок не меняется."""

    def __init__(self, location_index: int = 0, spy_index: int = -1) -> None:
        self.location_index = location_index
        self.spy_index = spy_index

    def choice(self, seq):
        if isinstance(seq[0], dict):
            return seq[self.location_index % len(seq)]
        return seq[self.spy_index % len(seq)]

    def shuffle(self, seq) -> None:
        pass


def make_store(seed: int = 1234) -> tuple[GameStore, Clock]:
    clock = Clock()
    store = GameStore(rng=random.Random(seed), now_func=clock)
    return store, clock


def make_room(store: GameStore, count: int = 3, prefix: str = "P") -> tuple[str, list[dict]]:
    host = store.create_room(f"{prefix}0")
    code = host["code"]
    players = [{"id": host["player_id"], "token": host["token"], "name": f"{prefix}0", "state": host["state"]}]
    for i in range(1, count):
        joined = store.join_room(code, f"{prefix}{i}")
        players.append({"id": joined["player_id"], "token": joined["token"], "name": f"{prefix}{i}", "state": joined["state"]})
    return code, players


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
    def _started(self, count: int = 4):
        store, clock = make_store()
        code, players = make_room(store, count)
        host = players[0]
        store.start_round(code, host["id"], host["token"])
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
        self.assertIn(room.location["id"], {loc["id"] for loc in LOCATIONS})

        for p in players:
            st = store.get_state(code, p["id"], p["token"])
            self.assertEqual(st["phase"], "playing")
            self.assertIsNone(st["spy_id"])
            self.assertIsNone(st["location"])
            self.assertEqual(st["votes"], [])
            self.assertEqual(st["winner"], None)
            if p["id"] == room.spy_id:
                self.assertEqual(st["you"]["role"], "spy")
                self.assertIsNone(st["you"]["location"])
            else:
                self.assertEqual(st["you"]["role"], "civilian")
                self.assertEqual(st["you"]["location"]["id"], room.location["id"])
                self.assertEqual(st["you"]["location"]["name"], room.location["name"])
                self.assertTrue(st["you"]["location"]["desc"])
            self.assertEqual(st["turn"]["asker_id"], room.order[0])
            self.assertEqual(st["turn"]["asker_name"], room.player(room.order[0]).name)
            self.assertGreater(st["phase_remaining_ms"], 0)
            self.assertLessEqual(st["phase_remaining_ms"], 300_000)

    def test_round_state_does_not_leak_location_name_into_public_fields(self) -> None:
        store, clock, code, players = self._started(4)
        room = store._rooms[code]
        spy = next(p for p in players if p["id"] == room.spy_id)
        st = store.get_state(code, spy["id"], spy["token"])
        self.assertIsNone(st["location"])
        self.assertIsNone(st["spy_id"])
        self.assertIsNone(st["spy_name"])
        self.assertNotIn(room.location["name"], str(st["players"]))
        self.assertEqual(st["you"]["role"], "spy")

    def test_turn_rotation_and_permissions(self) -> None:
        store, clock, code, players = self._started(3)
        room = store._rooms[code]
        asker = room.order[0]
        asker_p = next(p for p in players if p["id"] == asker)
        other = next(p for p in players if p["id"] != asker and p["id"] != players[0]["id"])
        with self.assertRaises(GameError) as ctx:
            store.advance_turn(code, other["id"], other["token"])
        self.assertEqual(ctx.exception.code, "forbidden")
        st = store.advance_turn(code, asker_p["id"], asker_p["token"])
        self.assertEqual(st["turn"]["asker_id"], room.order[1])
        st = store.advance_turn(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["turn"]["asker_id"], room.order[2])
        st = store.advance_turn(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["turn"]["asker_id"], room.order[0])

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
        self.assertEqual(st["turn"], None)
        self.assertLessEqual(st["phase_remaining_ms"], VOTING_SECONDS * 1000)
        self.assertGreater(st["phase_remaining_ms"], (VOTING_SECONDS - 1) * 1000)
        # во время голосования роли всё ещё скрыты
        self.assertIsNone(st["spy_id"])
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
        store, clock = make_store()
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

    def test_spy_accused_goes_to_guess_then_correct(self) -> None:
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
        self.assertEqual(st["you"]["role"], "spy")
        self.assertLessEqual(st["phase_remaining_ms"], GUESS_SECONDS * 1000)
        self.assertGreater(st["phase_remaining_ms"], (GUESS_SECONDS - 1) * 1000)

        # не-шпион не может угадывать
        with self.assertRaises(GameError) as ctx:
            store.guess_location(code, civs[0]["id"], civs[0]["token"], room.location["id"])
        self.assertEqual(ctx.exception.code, "forbidden")
        with self.assertRaises(GameError) as ctx:
            store.guess_location(code, spy["id"], spy["token"], "no-such-location")
        self.assertEqual(ctx.exception.code, "bad_request")
        with self.assertRaises(GameError) as ctx:
            store.guess_location(code, spy["id"], spy["token"], None)
        self.assertEqual(ctx.exception.code, "bad_request")

        st = store.guess_location(code, spy["id"], spy["token"], room.location["id"])
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["winner"], "spy")
        self.assertEqual(st["spy_id"], spy["id"])
        self.assertEqual(st["spy_name"], spy["name"])
        self.assertEqual(st["location"]["id"], room.location["id"])
        self.assertEqual(st["spy_guess"], room.location["name"])
        self.assertIs(st["spy_guess_correct"], True)
        self.assertEqual(st["accused_id"], spy["id"])
        self.assertEqual(len(st["votes"]), 3)
        self.assertEqual(st["you"]["role"], "spy")
        scores = {p["id"]: p["score"] for p in st["players"]}
        self.assertEqual(scores[spy["id"]], 2)
        self.assertEqual(scores[civs[0]["id"]], 0)
        self.assertEqual(scores[civs[1]["id"]], 0)
        self.assertEqual(st["round_points"], [{"id": spy["id"], "points": 2}])
        for voter in st["votes"]:
            self.assertIn("voter_name", voter)
            self.assertIn("target_name", voter)

    def test_spy_accused_wrong_guess_civilians_win(self) -> None:
        store, clock, code, players = self._voting(3)
        room = store._rooms[code]
        spy = next(p for p in players if p["id"] == room.spy_id)
        civs = [p for p in players if p["id"] != room.spy_id]
        store.cast_vote(code, civs[0]["id"], civs[0]["token"], spy["id"])
        store.cast_vote(code, civs[1]["id"], civs[1]["token"], spy["id"])
        store.cast_vote(code, spy["id"], spy["token"], civs[0]["id"])
        wrong = next(loc for loc in LOCATIONS if loc["id"] != room.location["id"])
        st = store.guess_location(code, spy["id"], spy["token"], wrong["id"])
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["winner"], "civilians")
        self.assertEqual(st["spy_guess"], wrong["name"])
        self.assertIs(st["spy_guess_correct"], False)
        self.assertIn(wrong["name"], st["result_reason"])
        scores = {p["id"]: p["score"] for p in st["players"]}
        self.assertEqual(scores[spy["id"]], 0)
        self.assertEqual(scores[civs[0]["id"]], 1)
        self.assertEqual(scores[civs[1]["id"]], 1)
        self.assertEqual({r["id"]: r["points"] for r in st["round_points"]}, {civs[0]["id"]: 1, civs[1]["id"]: 1})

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
            store.guess_location(code, spy["id"], spy["token"], room.location["id"])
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

    def test_finish_voting_requires_voting_phase(self) -> None:
        store, _ = make_store()
        code, players = make_room(store, 3)
        with self.assertRaises(GameError) as ctx:
            store.finish_voting(code, players[0]["id"], players[0]["token"])
        self.assertEqual(ctx.exception.code, "conflict")


class ResultAndScoresTests(unittest.TestCase):
    def _finish_round(self, store: GameStore, code: str, players: list[dict]) -> None:
        store.start_round(code, players[0]["id"], players[0]["token"])
        store.begin_voting(code, players[0]["id"], players[0]["token"])
        room = store._rooms[code]
        spy = next(p for p in players if p["id"] == room.spy_id)
        for p in players:
            if p["id"] != spy["id"]:
                store.cast_vote(code, p["id"], p["token"], spy["id"])
        store.cast_vote(code, spy["id"], spy["token"], players[0]["id"] if spy["id"] != players[0]["id"] else players[1]["id"])
        wrong = next(loc for loc in LOCATIONS if loc["id"] != room.location["id"])
        store.guess_location(code, spy["id"], spy["token"], wrong["id"])

    def test_scores_accumulate_and_next_round(self) -> None:
        clock = Clock()
        store = GameStore(rng=FixedRng(spy_index=-1), now_func=clock)
        code, players = make_room(store, 4)
        host = players[0]
        spy = players[-1]
        for round_no in range(1, 5):
            self._finish_round(store, code, players)
            room = store._rooms[code]
            self.assertEqual(room.phase, "result")
            self.assertEqual(room.round_number, round_no)
            self.assertEqual(room.winner, "civilians")
            self.assertEqual(room.spy_id, spy["id"])
            # мирные получают по +1 каждый раунд, шпион — 0
            scores = {p.id: p.score for p in room.players}
            self.assertEqual(scores[spy["id"]], 0)
            for p in players[:-1]:
                self.assertEqual(scores[p["id"]], round_no)
            # настройки можно менять между раундами, счёт при этом сохраняется
            st = store.update_settings(code, host["id"], host["token"], ROUND_CHOICES[round_no % len(ROUND_CHOICES)])
            self.assertEqual(st["settings"]["round_seconds"], ROUND_CHOICES[round_no % len(ROUND_CHOICES)])
            for p in players:
                st = store.get_state(code, p["id"], p["token"])
                self.assertEqual(st["phase"], "result")
                self.assertEqual(st["you"]["id"], p["id"])
        self.assertEqual(sum(p.score for p in store._rooms[code].players), 3 * 4)

    def test_to_lobby(self) -> None:
        store, _ = make_store(seed=5)
        code, players = make_room(store, 3)
        self._finish_round(store, code, players)
        scores_before = {p["id"]: p["state"]["you"]["id"] for p in players}
        del scores_before
        with self.assertRaises(GameError) as ctx:
            store.to_lobby(code, players[1]["id"], players[1]["token"])
        self.assertEqual(ctx.exception.code, "forbidden")
        st = store.to_lobby(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["phase"], "lobby")
        self.assertEqual(st["round_number"], 1)
        self.assertIsNone(st["winner"])
        self.assertIsNone(st["spy_id"])
        self.assertEqual(st["round_points"], [])
        self.assertEqual(st["votes"], [])
        self.assertEqual(st["notice"], "")
        with self.assertRaises(GameError) as ctx:
            store.to_lobby(code, players[0]["id"], players[0]["token"])
        self.assertEqual(ctx.exception.code, "conflict")
        # счёт сохранился
        room = store._rooms[code]
        self.assertEqual(sum(p.score for p in room.players), 2)  # мирные 2 шт. по 1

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
        st = store.start_round(code, players[0]["id"], players[0]["token"])
        self.assertEqual(st["phase"], "playing")
        self.assertEqual(st["round_number"], 2)
        self.assertEqual(st["votes"], [])
        self.assertEqual(st["round_points"], [])
        self.assertIsNone(st["winner"])
        self.assertIsNone(st["accused_id"])
        self.assertEqual(st["voted_count"], 0)
        self.assertIsNone(st["you"]["voted_for"])
        self.assertIsNotNone(st["notice"] == "")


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
        # ушедший больше не может пользоваться своей сессией
        with self.assertRaises(GameError) as ctx:
            store.get_state(code, players[0]["id"], players[0]["token"])
        self.assertEqual(ctx.exception.code, "session_lost")
        # имя освободилось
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

    def test_leave_mid_game_less_than_min(self) -> None:
        store, _ = make_store()
        code, players = make_room(store, 3)
        store.start_round(code, players[0]["id"], players[0]["token"])
        room = store._rooms[code]
        leaver = next(p for p in players if p["id"] != room.spy_id)  # уходит мирный
        res = store.leave_room(code, leaver["id"], leaver["token"])
        self.assertEqual(res["closed"], False)
        survivor = next(p for p in players if p["id"] != leaver["id"])
        st = store.get_state(code, survivor["id"], survivor["token"])
        self.assertEqual(st["phase"], "lobby")
        self.assertIn("Раунд отменён", st["notice"])
        self.assertIsNone(st["spy_id"])
        self.assertIsNone(st["location"])
        self.assertEqual(len(st["players"]), 2)
        self.assertEqual([p["score"] for p in st["players"]], [0, 0])

    def test_spy_leaving_during_playing_gives_civilians_win(self) -> None:
        store, _ = make_store()
        code, players = make_room(store, 4)
        store.start_round(code, players[0]["id"], players[0]["token"])
        room = store._rooms[code]
        spy = next(p for p in players if p["id"] == room.spy_id)
        store.leave_room(code, spy["id"], spy["token"])
        civs = [p for p in players if p["id"] != spy["id"]]
        st = store.get_state(code, civs[0]["id"], civs[0]["token"])
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["winner"], "civilians")
        self.assertIn("Шпион покинул игру", st["result_reason"])
        self.assertEqual(st["spy_id"], spy["id"])
        self.assertEqual(st["spy_name"], spy["name"])
        for p in civs:
            st_p = store.get_state(code, p["id"], p["token"])
            self.assertEqual(st_p["phase"], "result")
        room = store._rooms[code]
        self.assertEqual(room.player(spy["id"]), None)
        self.assertEqual(sum(p.score for p in room.players), 3)

    def test_spy_leaving_during_guess_gives_civilians_win(self) -> None:
        store, _ = make_store()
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

    def test_leave_during_voting_can_complete_votes(self) -> None:
        store = GameStore(rng=FixedRng(spy_index=-1))
        code, players = make_room(store, 4)
        store.start_round(code, players[0]["id"], players[0]["token"])
        store.begin_voting(code, players[0]["id"], players[0]["token"])
        room = store._rooms[code]
        spy = players[-1]
        civs = players[:-1]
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
        # голос ушедшего и голоса за него удалены (в фазе угадывания голоса скрыты)
        self.assertEqual(st["votes"], [])
        self.assertEqual(st["voted_ids"], [])
        # два мирных всё ещё числятся в комнате, шпион — тоже
        self.assertEqual(len(st["players"]), 3)
        self.assertEqual(st["turn"], None)
        room = store._rooms[code]
        self.assertEqual(set(room.votes.keys()), {civs[1]["id"], civs[2]["id"], spy["id"]})
        st_spy = store.get_state(code, spy["id"], spy["token"])
        self.assertEqual(st_spy["phase"], "spy_guess")
        self.assertEqual(st_spy["you"]["role"], "spy")

    def test_asker_leave_updates_turn(self) -> None:
        store = GameStore(rng=FixedRng(spy_index=-1))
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
        store, _ = make_store()
        code, players = make_room(store, 3)
        store.start_round(code, players[0]["id"], players[0]["token"])
        store.begin_voting(code, players[0]["id"], players[0]["token"])
        room = store._rooms[code]
        spy = next(p for p in players if p["id"] == room.spy_id)
        civs = [p for p in players if p["id"] != room.spy_id]
        store.cast_vote(code, civs[0]["id"], civs[0]["token"], spy["id"])
        store.cast_vote(code, civs[1]["id"], civs[1]["token"], spy["id"])
        store.cast_vote(code, spy["id"], spy["token"], civs[0]["id"])
        wrong = next(loc for loc in LOCATIONS if loc["id"] != room.location["id"])
        store.guess_location(code, spy["id"], spy["token"], wrong["id"])
        # в результате можно войти новому игроку и он не получит роль
        late = store.join_room(code, "Late")
        st = late["state"]
        self.assertEqual(st["phase"], "result")
        self.assertIsNone(st["you"]["role"])
        self.assertIsNotNone(st["spy_id"])
        self.assertEqual(st["winner"], "civilians")
        store.leave_room(code, late["player_id"], late["token"])
        room = store._rooms[code]
        self.assertEqual(room.phase, "result")
        self.assertEqual(len(room.players), 3)


class MiscTests(unittest.TestCase):
    def test_round_choices(self) -> None:
        self.assertEqual(ROUND_CHOICES, (180, 300, 480))
        self.assertEqual(len(LOCATIONS), len({loc["id"] for loc in LOCATIONS}))
        self.assertTrue(all(loc["name"] and loc["desc"] for loc in LOCATIONS))

    def test_idle_cleanup(self) -> None:
        clock = Clock()
        store = GameStore(rng=random.Random(1), now_func=clock)
        old = store.create_room("Old")
        clock.advance(6 * 3600 + 1)
        fresh = store.create_room("Fresh")
        self.assertNotIn(old["code"], store._rooms)
        self.assertIn(fresh["code"], store._rooms)
        # старая комната уже недоступна
        with self.assertRaises(GameError) as ctx:
            store.get_state(old["code"], old["player_id"], old["token"])
        self.assertEqual(ctx.exception.code, "room_not_found")

    def test_empty_locations_rejected(self) -> None:
        with self.assertRaises(ValueError):
            GameStore(locations=[])

    def test_custom_locations_and_deterministic_choice(self) -> None:
        locs = [{"id": "a", "name": "Альфа", "desc": "Раз"}, {"id": "b", "name": "Бета", "desc": "Два"}]
        store = GameStore(locations=locs, rng=FixedRng(location_index=1, spy_index=-1))
        code, players = make_room(store, 3)
        store.start_round(code, players[0]["id"], players[0]["token"])
        room = store._rooms[code]
        self.assertEqual(room.spy_id, players[-1]["id"])
        self.assertEqual(room.location["id"], "b")
        spy = players[-1]
        civs = players[:-1]
        st_spy = store.get_state(code, spy["id"], spy["token"])
        self.assertEqual(st_spy["you"]["role"], "spy")
        self.assertIsNone(st_spy["you"]["location"])
        for p in civs:
            st_civ = store.get_state(code, p["id"], p["token"])
            self.assertEqual(st_civ["you"]["role"], "civilian")
            self.assertEqual(st_civ["you"]["location"], {"id": "b", "name": "Бета", "desc": "Два"})
        # шпион угадывает по id из переданного списка
        store.begin_voting(code, players[0]["id"], players[0]["token"])
        for p in civs:
            store.cast_vote(code, p["id"], p["token"], spy["id"])
        store.cast_vote(code, spy["id"], spy["token"], civs[0]["id"])
        st = store.guess_location(code, spy["id"], spy["token"], "a")
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["winner"], "civilians")
        self.assertEqual(st["spy_guess"], "Альфа")
        self.assertIs(st["spy_guess_correct"], False)


if __name__ == "__main__":
    unittest.main()
