"""HTTP-тесты сервера «Кто шпион? Dota 2 edition» на реальном локальном порту."""

from __future__ import annotations

import json
import os
import random
import re
import sys
import threading
import unittest
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from game import APP_NAME, VERSION, GameStore  # noqa: E402
from server import make_server  # noqa: E402
from themes import THEMES  # noqa: E402


class ApiTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.store = GameStore(rng=random.Random(4242), persist=False)
        cls.httpd = make_server("127.0.0.1", 0, store=cls.store)
        cls.port = cls.httpd.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=5)

    def call(self, method: str, path: str, body=None, raw: bytes | None = None, headers: dict | None = None):
        data = None
        hdrs = {"Accept": "application/json"}
        if headers:
            hdrs.update(headers)
        if raw is not None:
            data = raw
            hdrs.setdefault("Content-Type", "application/json")
        elif body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read()

    def json_call(self, method: str, path: str, body=None, raw: bytes | None = None):
        status, headers, payload = self.call(method, path, body, raw)
        parsed = json.loads(payload.decode("utf-8"))
        return status, parsed

    def create(self, name: str = "Host") -> dict:
        status, data = self.json_call("POST", "/api/create", {"name": name})
        self.assertEqual(status, 200, data)
        data["name"] = name
        return data

    def join(self, code: str, name: str) -> dict:
        status, data = self.json_call("POST", "/api/join", {"room": code, "name": name})
        self.assertEqual(status, 200, data)
        data["name"] = name
        return data

    def post(self, path: str, auth: dict, **extra):
        payload = {"code": auth["code"], "player_id": auth["player_id"], "token": auth["token"]}
        payload.update(extra)
        return self.json_call("POST", path, payload)

    def get_state(self, auth: dict, code: str | None = None):
        c = code or auth["code"]
        return self.json_call(
            "GET",
            f"/api/state?code={c}&player={auth['player_id']}&token={auth['token']}",
        )


class StaticAndHeadersTests(ApiTestBase):
    def test_index_page(self) -> None:
        status, headers, payload = self.call("GET", "/")
        self.assertEqual(status, 200)
        html = payload.decode("utf-8")
        self.assertIn("Кто шпион? · Два факта и ложь · Кто я? — Dota 2 edition", html)
        self.assertIn("/static/style.css", html)
        self.assertIn("/static/app.js", html)
        self.assertIn('id="modal"', html)
        self.assertIn('id="btn-rules"', html)
        self.assertNotIn("btn-themes", html)
        self.assertNotIn("Темы</button>", html)
        self.assertIn("Content-Security-Policy", headers)
        self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
        self.assertNotIn("unsafe-eval", headers["Content-Security-Policy"])
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(headers.get("Cache-Control"), "no-store")
        self.assertEqual(headers.get("Referrer-Policy"), "no-referrer")
        self.assertIn("text/html", headers.get("Content-Type", ""))

    def test_static_assets(self) -> None:
        for path, ctype in (
            ("/static/app.js", "text/javascript"),
            ("/static/style.css", "text/css"),
            ("/static/favicon.svg", "image/svg+xml"),
        ):
            status, headers, payload = self.call("GET", path)
            self.assertEqual(status, 200, path)
            self.assertIn(ctype, headers.get("Content-Type", ""), path)
            self.assertGreater(len(payload), 100, path)
        status, _, payload = self.call("GET", "/index.html")
        self.assertEqual(status, 200)
        self.assertIn("id=\"app\"".encode("utf-8"), payload)

    def test_no_external_resources_in_frontend(self) -> None:
        js = self.call("GET", "/static/app.js")[2].decode("utf-8")
        css = self.call("GET", "/static/style.css")[2].decode("utf-8")
        html = self.call("GET", "/")[2].decode("utf-8")
        for blob in (js, css, html):
            low = blob.lower()
            self.assertNotIn("http://", low)
            self.assertNotIn("https://", low)
            self.assertNotIn("//cdn", low)

    def test_not_found(self) -> None:
        for path in ("/nope", "/api/nope", "/static/secret.txt", "/static/../server.py", "/static/%2e%2e/server.py"):
            status, headers, payload = self.call("GET", path)
            self.assertEqual(status, 404, path)
            self.assertIn("application/json", headers.get("Content-Type", ""), path)
            data = json.loads(payload)
            self.assertFalse(data["ok"])
            self.assertEqual(data["code"], "not_found")

    def test_method_not_allowed(self) -> None:
        for method in ("PUT", "PATCH", "DELETE", "OPTIONS"):
            status, headers, payload = self.call(method, "/api/info")
            self.assertEqual(status, 405, method)
            self.assertEqual(headers.get("Allow"), "GET, POST")
            data = json.loads(payload)
            self.assertEqual(data["code"], "method_not_allowed")
        # POST на GET-эндпоинт — 404, потому что такого POST-маршрута нет
        status, data = self.json_call("POST", "/api/state", {})
        self.assertEqual(status, 404)
        status, data = self.json_call("GET", "/api/create")
        self.assertEqual(status, 404)

    def test_info(self) -> None:
        status, data = self.json_call("GET", "/api/info")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["app"], APP_NAME)
        self.assertEqual(data["version"], VERSION)
        self.assertEqual(data["port"], self.port)
        self.assertIsInstance(data["lan_urls"], list)
        self.assertEqual([m["id"] for m in data["modes"]], ["spy", "facts", "whoami"])
        self.assertEqual(
            [m["label"] for m in data["modes"]], ["Кто шпион?", "Два факта и ложь", "Кто я?"],
        )
        self.assertNotIn("locations", data)
        # публичного списка тем нет: только счётчики
        self.assertNotIn("themes", data)
        self.assertNotIn("categories", data)
        self.assertEqual(data["themes_total"], len(THEMES))
        self.assertGreaterEqual(data["themes_total"], 200)
        self.assertEqual(data["themes_left"], data["themes_total"])
        body = json.dumps(data, ensure_ascii=False)
        for theme in THEMES:
            self.assertNotIn(theme["name"], body)
            self.assertNotIn(theme["desc"], body)

    def test_frontend_has_no_theme_list(self) -> None:
        js = self.call("GET", "/static/app.js")[2].decode("utf-8")
        css = self.call("GET", "/static/style.css")[2].decode("utf-8")
        for blob in (js, css):
            self.assertNotIn("btn-themes", blob)
            self.assertNotIn("openThemesModal", blob)
            self.assertNotIn("themes_catalog", blob)
        self.assertNotIn("guess-select", js)
        self.assertIn('id="guess-input"', js)
        self.assertIn("/api/guess", js)
        self.assertIn("/api/judge", js)
        self.assertIn('data-action="judge"', js)
        for marker in (
            "/api/mode", "/api/facts", "/api/lie", "/api/facts-next",
            "/api/whoami", "/api/whoami-vote", "/api/whoami-guess",
            'data-action="mode"', 'data-action="facts-submit"', 'data-action="lie"',
            'data-action="facts-next"', "renderFactsWriting", "renderFactsGuessing",
            "renderFactsReveal", "renderFactsResult", "renderLobby",
            'data-action="whoami-submit"', "renderWhoamiSubmit", "renderWhoamiVote",
            "renderWhoamiGuess", "renderWhoamiResult", "'whoami-vote'",
            'data-action="whoami-guess"', "whoami-confirm", "Кто я?",
        ):
            self.assertIn(marker, js, marker)
        self.assertIsNone(re.search(r"info\.themes(?!_)", js))
        self.assertNotIn("info.categories", js)
        self.assertNotIn("state.themes", js)


class BadRequestTests(ApiTestBase):
    def test_empty_body(self) -> None:
        status, data = self.json_call("POST", "/api/create")
        self.assertEqual(status, 400)
        self.assertEqual(data["code"], "bad_request")

    def test_invalid_json(self) -> None:
        status, data = self.json_call("POST", "/api/create", raw=b"{not json")
        self.assertEqual(status, 400)
        self.assertEqual(data["code"], "bad_request")

    def test_non_object_json(self) -> None:
        for raw in (b"[]", b'"str"', b"123", b"null"):
            status, data = self.json_call("POST", "/api/create", raw=raw)
            self.assertEqual(status, 400, raw)
            self.assertEqual(data["code"], "bad_request")

    def test_invalid_utf8(self) -> None:
        status, data = self.json_call("POST", "/api/create", raw=b'{"name": "\xff\xfe"}')
        self.assertEqual(status, 400)

    def test_too_large(self) -> None:
        huge = json.dumps({"name": "x" * 17000}).encode("utf-8")
        status, data = self.json_call("POST", "/api/create", raw=huge)
        self.assertEqual(status, 413)
        self.assertEqual(data["code"], "too_large")

    def test_create_validation(self) -> None:
        for body in ({}, {"name": ""}, {"name": "   "}, {"name": 123}, {"name": "x" * 40}):
            status, data = self.json_call("POST", "/api/create", body)
            self.assertEqual(status, 400, body)
            self.assertFalse(data["ok"])
            self.assertEqual(data["code"], "bad_request")

    def test_join_validation(self) -> None:
        host = self.create("JoinHost")
        code = host["code"]
        status, data = self.json_call("POST", "/api/join", {"room": "QQQQ", "name": "X"})
        self.assertEqual(status, 404)
        self.assertEqual(data["code"], "room_not_found")
        status, data = self.json_call("POST", "/api/join", {"room": "abc", "name": "X"})
        self.assertEqual(status, 400)
        status, data = self.json_call("POST", "/api/join", {"room": code, "name": ""})
        self.assertEqual(status, 400)
        status, data = self.json_call("POST", "/api/join", {"room": code, "name": "joinhost"})
        self.assertEqual(status, 409)
        self.assertEqual(data["code"], "name_taken")

    def test_settings_validation(self) -> None:
        host = self.create("SetHost")
        for bad in (1, 60, "abc", None, True, 180.5, "180.5", "-180", [180]):
            status, data = self.post("/api/settings", host, round_seconds=bad)
            self.assertEqual(status, 400, bad)
            self.assertEqual(data["code"], "bad_request")
        status, data = self.post("/api/settings", host, round_seconds=480)
        self.assertEqual(status, 200)
        self.assertEqual(data["state"]["settings"]["round_seconds"], 480)
        status, data = self.post("/api/settings", host, round_seconds="180")
        self.assertEqual(status, 200)
        self.assertEqual(data["state"]["settings"]["round_seconds"], 180)


class AuthTests(ApiTestBase):
    def test_bad_token(self) -> None:
        host = self.create("AuthHost")
        status, data = self.post("/api/start", host, token="wrong-token")
        self.assertEqual(status, 403)
        self.assertEqual(data["code"], "session_lost")
        status, data = self.get_state({"code": host["code"], "player_id": host["player_id"], "token": "nope"})
        self.assertEqual(status, 403)
        self.assertEqual(data["code"], "session_lost")

    def test_missing_state_params(self) -> None:
        status, data = self.json_call("GET", "/api/state")
        self.assertEqual(status, 400)
        self.assertEqual(data["code"], "bad_request")
        status, data = self.json_call("GET", "/api/state?code=ABCD")
        self.assertEqual(status, 404)
        self.assertEqual(data["code"], "room_not_found")
        host = self.create("StateHost")
        status, data = self.get_state({"code": host["code"], "player_id": "", "token": ""})
        self.assertEqual(status, 403)
        self.assertEqual(data["code"], "session_lost")

    def test_non_host_actions_forbidden(self) -> None:
        host = self.create("Boss")
        guest = self.join(host["code"], "Guest")
        expected = {
            "/api/settings": (403, "forbidden"),
            "/api/start": (403, "forbidden"),
            "/api/guess": (409, "conflict"),  # сейчас не фаза угадывания
            "/api/judge": (409, "conflict"),  # сейчас не суд мирных
            "/api/to-lobby": (403, "forbidden"),
            "/api/vote-start": (403, "forbidden"),
            "/api/vote": (409, "conflict"),
            "/api/vote-finish": (403, "forbidden"),
            "/api/turn": (409, "conflict"),
        }
        for path, (exp_status, exp_code) in expected.items():
            if path == "/api/settings":
                extra = {"round_seconds": 180}
            elif path == "/api/guess":
                extra = {"guess": "Пудж"}
            elif path == "/api/judge":
                extra = {"correct": True}
            else:
                extra = {}
            status, data = self.post(path, guest, **extra)
            self.assertEqual((status, data.get("code")), (exp_status, exp_code), path)

    def test_guess_and_civilian_judging_over_http(self) -> None:
        host = self.create("G1")
        a = self.join(host["code"], "G2")
        b = self.join(host["code"], "G3")
        players = [host, a, b]
        status, data = self.post("/api/start", host)
        self.assertEqual(status, 200)
        status, data = self.post("/api/vote-start", host)
        self.assertEqual(status, 200)
        room = self.store._rooms[host["code"]]
        spy = next(p for p in players if p["player_id"] == room.spy_id)
        civs = [p for p in players if p["player_id"] != room.spy_id]
        for civ in civs:
            status, data = self.post("/api/vote", civ, target_id=spy["player_id"])
            self.assertEqual(status, 200)
        status, data = self.post("/api/vote", spy, target_id=civs[0]["player_id"])
        self.assertEqual(status, 200)
        self.assertEqual(data["state"]["phase"], "spy_guess")
        # судить можно только в фазе judging
        status, data = self.post("/api/judge", civs[0], correct=True)
        self.assertEqual((status, data["code"]), (409, "conflict"))
        status, data = self.post("/api/guess", civs[0], guess=room.theme["name"])
        self.assertEqual(status, 403)
        self.assertEqual(data["code"], "forbidden")
        # без текста / не тот тип / слишком длинно — 400
        for extra in ({}, {"guess": ""}, {"guess": "   "}, {"guess": 42}, {"guess": ["Пудж"]}, {"guess": "я" * 61}):
            status, data = self.post("/api/guess", spy, **extra)
            self.assertEqual(status, 400, extra)
            self.assertEqual(data["code"], "bad_request", extra)

        # шпион называет тему текстом: сервер не выносит вердикт, начинается суд мирных
        wrong = next(t for t in self.store._themes if t["id"] != room.theme["id"])
        status, data = self.post("/api/guess", spy, guess=wrong["name"])
        self.assertEqual(status, 200)
        st = data["state"]
        self.assertEqual(st["phase"], "judging")
        self.assertEqual(st["accused_id"], spy["player_id"])
        self.assertEqual(st["spy_guess"], wrong["name"])
        self.assertIsNone(st["spy_guess_correct"])
        self.assertIsNone(st["winner"])
        self.assertEqual(st["theme"]["id"], room.theme["id"])
        self.assertEqual(st["judge_total"], 2)
        self.assertEqual((st["judge_yes_count"], st["judge_no_count"]), (0, 0))
        self.assertEqual(st["judge_voted_ids"], [])
        self.assertEqual(st["you"]["role"], "spy")
        self.assertIsNone(st["you"]["judge_vote"])

        # шпион не может судить себя; кривые данные — 400; повторная догадка — 409
        status, data = self.post("/api/judge", spy, correct=True)
        self.assertEqual((status, data["code"]), (403, "forbidden"))
        for extra in ({}, {"correct": None}, {"correct": "true"}, {"correct": "yes"}, {"correct": 1}, {"correct": 0}, {"correct": []}):
            status, data = self.post("/api/judge", civs[0], **extra)
            self.assertEqual(status, 400, extra)
            self.assertEqual(data["code"], "bad_request", extra)
        status, data = self.post("/api/guess", spy, guess=room.theme["name"])
        self.assertEqual((status, data["code"]), (409, "conflict"))

        # первый мирный сказал «угадал» — ждём второго
        status, data = self.post("/api/judge", civs[0], correct=True)
        self.assertEqual(status, 200)
        st = data["state"]
        self.assertEqual(st["phase"], "judging")
        self.assertIs(st["you"]["judge_vote"], True)
        self.assertEqual(st["judge_voted_ids"], [civs[0]["player_id"]])
        self.assertEqual((st["judge_yes_count"], st["judge_no_count"]), (1, 0))
        status, data = self.get_state(civs[1])
        self.assertEqual(data["state"]["you"]["judge_vote"], None)
        self.assertEqual(data["state"]["theme"]["id"], room.theme["id"])

        # второй сказал «не угадал» — 1:1, строгого большинства «за» нет, победа мирных
        status, data = self.post("/api/judge", civs[1], correct=False)
        self.assertEqual(status, 200)
        st = data["state"]
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["winner"], "civilians")
        self.assertEqual(st["spy_guess"], wrong["name"])
        self.assertIs(st["spy_guess_correct"], False)
        self.assertEqual(st["theme"]["id"], room.theme["id"])
        self.assertEqual(st["judge_total"], 2)
        self.assertEqual(st["judge_votes"], [
            {"voter_id": civs[0]["player_id"], "voter_name": civs[0]["name"], "correct": True},
            {"voter_id": civs[1]["player_id"], "voter_name": civs[1]["name"], "correct": False},
        ])
        scores = {p["id"]: p["score"] for p in st["players"]}
        self.assertEqual(scores[spy["player_id"]], 0)
        self.assertEqual(scores[civs[0]["player_id"]], 1)
        self.assertEqual(scores[civs[1]["player_id"]], 1)
        # после итогов судить уже нельзя
        status, data = self.post("/api/judge", civs[0], correct=True)
        self.assertEqual((status, data["code"]), (409, "conflict"))


class FullFlowTests(ApiTestBase):
    def test_play_full_round_over_http(self) -> None:
        host = self.create("FlowHost")
        code = host["code"]
        p2 = self.join(code.lower(), "Flow2")
        p3 = self.join(code, "Flow3")
        players = [host, p2, p3]

        # лобби: у всех одинаковый публичный стейт, но свой you
        for p in players:
            status, data = self.get_state(p)
            self.assertEqual(status, 200)
            st = data["state"]
            self.assertEqual(st["phase"], "lobby")
            self.assertEqual(st["you"]["id"], p["player_id"])
            self.assertEqual(len(st["players"]), 3)
            self.assertEqual(st["host_id"], host["player_id"])
            self.assertIsNone(st["you"]["role"])

        status, data = self.post("/api/start", host)
        self.assertEqual(status, 200)
        self.assertEqual(data["state"]["phase"], "playing")
        room = self.store._rooms[code]
        spy = next(p for p in players if p["player_id"] == room.spy_id)
        civs = [p for p in players if p["player_id"] != room.spy_id]

        # у шпиона нет темы, у мирных — одна и та же
        status, data = self.get_state(spy)
        spy_state = data["state"]
        self.assertEqual(spy_state["you"]["role"], "spy")
        self.assertIsNone(spy_state["you"]["theme"])
        self.assertIsNone(spy_state["theme"])
        self.assertIsNone(spy_state["spy_id"])
        self.assertIsNone(spy_state["spy_name"])
        self.assertIn("turn", spy_state)
        for civ in civs:
            status, data = self.get_state(civ)
            st = data["state"]
            self.assertEqual(st["you"]["role"], "civilian")
            self.assertEqual(st["you"]["theme"]["id"], room.theme["id"])
            self.assertEqual(st["you"]["theme"]["desc"], room.theme["desc"])
            self.assertIsNone(st["spy_id"])
            self.assertIsNone(st["spy_name"])
            self.assertIsNone(st["theme"])

        # во время игры новый игрок не зайдёт
        status, data = self.json_call("POST", "/api/join", {"room": code, "name": "Late"})
        self.assertEqual(status, 409)
        self.assertEqual(data["code"], "conflict")

        # ход передаёт тот, кто спрашивает
        asker_id = spy_state["turn"]["asker_id"]
        asker = next(p for p in players if p["player_id"] == asker_id)
        status, data = self.post("/api/turn", asker)
        self.assertEqual(status, 200)
        self.assertNotEqual(data["state"]["turn"]["asker_id"], asker_id)

        # хост начинает голосование
        status, data = self.post("/api/vote-start", host)
        self.assertEqual(status, 200)
        self.assertEqual(data["state"]["phase"], "voting")

        # голос за себя и за несуществующего — 400
        status, data = self.post("/api/vote", spy, target_id=spy["player_id"])
        self.assertEqual(status, 400)
        status, data = self.post("/api/vote", spy, target_id="ghost")
        self.assertEqual(status, 400)

        # мирные голосуют за шпиона, шпион — за первого мирного
        for civ in civs:
            status, data = self.post("/api/vote", civ, target_id=spy["player_id"])
            self.assertEqual(status, 200)
            self.assertEqual(data["state"]["votes"], [])
            self.assertEqual(data["state"]["you"]["voted_for"], spy["player_id"])
        status, data = self.post("/api/vote", spy, target_id=civs[0]["player_id"])
        self.assertEqual(status, 200)
        st = data["state"]
        self.assertEqual(st["phase"], "spy_guess")
        self.assertEqual(st["accused_id"], spy["player_id"])
        self.assertIsNone(st["theme"])
        self.assertIsNone(st["spy_id"])
        self.assertEqual(st["you"]["role"], "spy")

        # шпион называет тему текстом (лишние пробелы обрезаются) — начинается суд мирных
        guessed_text = "  " + room.theme["name"].upper() + "  "
        status, data = self.post("/api/guess", spy, guess=guessed_text)
        self.assertEqual(status, 200)
        st = data["state"]
        self.assertEqual(st["phase"], "judging")
        self.assertEqual(st["accused_id"], spy["player_id"])
        self.assertEqual(st["spy_guess"], room.theme["name"].upper())
        self.assertIsNone(st["spy_guess_correct"])
        # тему и догадку теперь видят все, включая шпиона
        for p in players:
            status, data = self.get_state(p)
            self.assertEqual(status, 200)
            view = data["state"]
            self.assertEqual(view["phase"], "judging")
            self.assertEqual(view["theme"]["id"], room.theme["id"])
            self.assertEqual(view["theme"]["desc"], room.theme["desc"])
            self.assertEqual(view["spy_guess"], room.theme["name"].upper())
            self.assertEqual(view["judge_total"], 2)
            self.assertEqual(view["judge_voted_ids"], [])
            if p is spy:
                self.assertEqual(view["you"]["role"], "spy")
                self.assertIsNone(view["you"]["judge_vote"])
            else:
                self.assertEqual(view["you"]["role"], "civilian")
                self.assertIsNone(view["you"]["judge_vote"])
                self.assertEqual(view["you"]["theme"]["id"], room.theme["id"])

        # шпион не судит себя
        status, data = self.post("/api/judge", spy, correct=True)
        self.assertEqual((status, data["code"]), (403, "forbidden"))
        # мирные подтверждают догадку: первый «угадал» — ждём второго
        status, data = self.post("/api/judge", civs[0], correct=True)
        self.assertEqual(status, 200)
        self.assertEqual(data["state"]["phase"], "judging")
        self.assertEqual(data["state"]["judge_voted_ids"], [civs[0]["player_id"]])
        self.assertEqual((data["state"]["judge_yes_count"], data["state"]["judge_no_count"]), (1, 0))
        # второй «угадал» — строгое большинство, победа шпиона
        status, data = self.post("/api/judge", civs[1], correct=True)
        self.assertEqual(status, 200)
        st = data["state"]
        self.assertEqual(st["phase"], "result")
        self.assertEqual(st["winner"], "spy")
        self.assertEqual(st["spy_id"], spy["player_id"])
        self.assertEqual(st["spy_name"], spy["name"])
        self.assertEqual(st["theme"]["id"], room.theme["id"])
        self.assertEqual(st["theme"]["desc"], room.theme["desc"])
        self.assertEqual(st["spy_guess"], room.theme["name"].upper())
        self.assertIs(st["spy_guess_correct"], True)
        self.assertEqual(st["judge_total"], 2)
        self.assertEqual([v["correct"] for v in st["judge_votes"]], [True, True])
        self.assertEqual(len(st["votes"]), 3)
        self.assertEqual([r["points"] for r in st["round_points"]], [2])
        self.assertEqual({p["id"]: p["score"] for p in st["players"]}[spy["player_id"]], 2)
        self.assertEqual(st["accused_id"], spy["player_id"])

        # в результате все видят раскрытие, вердикт мирных и свои очки
        for p in players:
            status, data = self.get_state(p)
            st = data["state"]
            self.assertEqual(st["winner"], "spy")
            self.assertIsNotNone(st["theme"])
            self.assertEqual(st["theme"]["id"], room.theme["id"])
            self.assertEqual(st["judge_votes"], [
                {"voter_id": civs[0]["player_id"], "voter_name": civs[0]["name"], "correct": True},
                {"voter_id": civs[1]["player_id"], "voter_name": civs[1]["name"], "correct": True},
            ])
            self.assertEqual(st["you"]["role"], "spy" if p is spy else "civilian")
            self.assertEqual(st["phase_remaining_ms"], None)

        # не-хост не может запустить следующий раунд
        non_host = next(p for p in players if p is not host)
        status, data = self.post("/api/start", non_host)
        self.assertEqual(status, 403)
        self.assertEqual(data["code"], "forbidden")

        # хост запускает второй раунд
        status, data = self.post("/api/start", host)
        self.assertEqual(status, 200)
        st = data["state"]
        self.assertEqual(st["phase"], "playing")
        self.assertEqual(st["round_number"], 2)
        self.assertEqual(sum(p["score"] for p in st["players"]), 2)
        self.assertEqual(store_scores(self.store, code), {spy["player_id"]: 2})

        # второй раунд: никто не голосует, хост завершает голосование — победа шпиона
        status, data = self.post("/api/vote-start", host)
        self.assertEqual(status, 200)
        room2 = self.store._rooms[code]
        spy2 = next(p for p in players if p["player_id"] == room2.spy_id)
        status, data = self.post("/api/vote-finish", host)
        self.assertEqual(status, 200)
        self.assertEqual(data["state"]["phase"], "result")
        self.assertEqual(data["state"]["winner"], "spy")
        self.assertEqual(data["state"]["result_reason"], "Никто не проголосовал — шпион победил!")
        self.assertIsNone(data["state"]["accused_id"])
        self.assertEqual({r["id"]: r["points"] for r in data["state"]["round_points"]}, {spy2["player_id"]: 2})
        self.assertEqual(sum(p["score"] for p in data["state"]["players"]), 4)

        # в лобби и обратно
        status, data = self.post("/api/to-lobby", host)
        self.assertEqual(status, 200)
        self.assertEqual(data["state"]["phase"], "lobby")
        self.assertEqual(data["state"]["round_number"], 2)
        self.assertEqual(sum(p["score"] for p in data["state"]["players"]), 4)

    def test_leave_and_room_not_found(self) -> None:
        host = self.create("SoloHost")
        code = host["code"]
        p2 = self.join(code, "Second")
        status, data = self.post("/api/leave", host)
        self.assertEqual(status, 200)
        self.assertEqual(data, {"ok": True, "left": True, "closed": False})
        status, data = self.get_state(host)
        self.assertEqual(status, 403)
        self.assertEqual(data["code"], "session_lost")
        status, data = self.get_state(p2)
        self.assertEqual(status, 200)
        self.assertTrue(data["state"]["you"]["is_host"])
        status, data = self.post("/api/leave", p2)
        self.assertEqual(status, 200)
        self.assertTrue(data["closed"])
        status, data = self.get_state(p2)
        self.assertEqual(status, 404)
        self.assertEqual(data["code"], "room_not_found")

    def test_leave_requires_valid_auth(self) -> None:
        host = self.create("LeaveAuth")
        status, data = self.post("/api/leave", host, token="bad")
        self.assertEqual(status, 403)
        self.assertEqual(data["code"], "session_lost")


class FactsApiTests(ApiTestBase):
    def _room(self, count: int = 3):
        host = self.create("FactsHost")
        code = host["code"]
        players = [host]
        for i in range(1, count):
            players.append(self.join(code, f"Facts{i}"))
        return code, players

    def test_mode_route_permissions_and_validation(self) -> None:
        code, players = self._room()
        host, guest = players[0], players[1]
        status, data = self.post("/api/mode", guest, mode="facts")
        self.assertEqual((status, data.get("code")), (403, "forbidden"))
        for bad in ({}, {"mode": ""}, {"mode": "FACTS"}, {"mode": None}, {"mode": 1}, {"mode": ["facts"]}):
            status, data = self.post("/api/mode", host, **bad)
            self.assertEqual((status, data.get("code")), (400, "bad_request"), bad)
        status, data = self.post("/api/mode", host, mode="facts")
        self.assertEqual(status, 200, data)
        st = data["state"]
        self.assertEqual(st["mode"], "facts")
        self.assertEqual(st["mode_label"], "Два факта и ложь")
        self.assertEqual(st["phase"], "lobby")
        # гость видит выбранную игру, но не может её сменить
        status, data = self.get_state(guest, code)
        self.assertEqual(data["state"]["mode"], "facts")
        status, data = self.post("/api/mode", guest, mode="spy")
        self.assertEqual((status, data.get("code")), (403, "forbidden"))
        # переключение на шпиона в лобби работает
        status, data = self.post("/api/mode", host, mode="spy")
        self.assertEqual(status, 200)
        self.assertEqual(data["state"]["mode"], "spy")
        self.assertEqual(data["state"]["phase"], "lobby")

    def test_facts_flow_over_http(self) -> None:
        code, players = self._room(4)
        host, p1, p2, p3 = players
        status, data = self.post("/api/mode", host, mode="facts")
        self.assertEqual(status, 200)

        # в лобби слать факты рано
        status, data = self.post("/api/facts", host, claims=["a", "b", "c"], lie=0)
        self.assertEqual((status, data.get("code")), (409, "conflict"))

        status, data = self.post("/api/start", host)
        self.assertEqual(status, 200, data)
        st = data["state"]
        self.assertEqual(st["phase"], "facts_writing")
        self.assertEqual(st["facts_total"], 4)
        self.assertEqual(st["fact_constraints"]["count"], 3)

        # валидация фактов
        bad_bodies = [
            {},
            {"claims": ["a", "b"], "lie": 0},
            {"claims": ["a", "b", "c"], "lie": 3},
            {"claims": ["a", "b", "c"], "lie": -1},
            {"claims": ["a", "b", "c"], "lie": "0"},
            {"claims": ["a", "b", "c"], "lie": True},
            {"claims": ["a", "b", "c"]},
            {"claims": ["a", "", "c"], "lie": 0},
            {"claims": ["a", "a", "c"], "lie": 0},
            {"claims": ["a", "b", "c" * 121], "lie": 0},
            {"claims": "abc", "lie": 0},
        ]
        for body in bad_bodies:
            status, data = self.post("/api/facts", host, **body)
            self.assertEqual((status, data.get("code")), (400, "bad_request"), body)

        lies = {host["player_id"]: 0, p1["player_id"]: 1, p2["player_id"]: 2, p3["player_id"]: 0}
        claims = {p["player_id"]: [f"{p['name']}: 1", f"{p['name']}: 2", f"{p['name']}: 3"] for p in players}
        for i, p in enumerate(players):
            status, data = self.post("/api/facts", p, claims=claims[p["player_id"]], lie=lies[p["player_id"]])
            self.assertEqual(status, 200, data)
            st = data["state"]
            if i < len(players) - 1:
                self.assertEqual(st["you"]["facts"], {"claims": claims[p["player_id"]], "lie": lies[p["player_id"]]})
                self.assertEqual(st["phase"], "facts_writing")
                self.assertEqual(st["facts_submitted_count"], i + 1)
                self.assertEqual(st["facts_submitted_ids"], [players[k]["player_id"] for k in range(i + 1)])
            else:
                self.assertEqual(st["phase"], "facts_guessing")
                self.assertEqual(st["facts_submitted_count"], 0)
                self.assertIsNone(st["you"]["facts"])

        # порядок авторов случайный: дальше идём по фактическому ходу игры
        status, data = self.get_state(host, code)
        st = data["state"]
        self.assertEqual(st["phase"], "facts_guessing")
        self.assertEqual(st["fact_total"], 3)
        self.assertEqual(st["fact_authors_total"], 4)
        self.assertEqual(st["fact_number"], 1)
        self.assertIsNone(st["fact_lie"])
        self.assertEqual(st["fact_guesses"], [])
        self.assertIsNone(st["you"]["facts"])

        expected = {p["player_id"]: 0 for p in players}
        order_seen: list[str] = []
        for turn in range(1, 5):
            status, data = self.get_state(host, code)
            self.assertEqual(status, 200)
            st = data["state"]
            self.assertEqual(st["phase"], "facts_guessing", turn)
            self.assertEqual(st["fact_number"], turn)
            self.assertEqual(st["fact_authors_total"], 4)
            self.assertEqual(st["fact_total"], 3)
            author_id = st["fact_author_id"]
            self.assertIn(author_id, lies)
            self.assertNotIn(author_id, order_seen)
            order_seen.append(author_id)
            lie = lies[author_id]
            self.assertEqual(st["fact_claims"], claims[author_id])
            self.assertIsNone(st["fact_lie"])  # ложь не раскрыта до разоблачения
            author = next(p for p in players if p["player_id"] == author_id)
            guessers = [p for p in players if p["player_id"] != author_id]

            # приватность: автор видит свою ложь, остальные — нет
            status, data = self.get_state(author, code)
            self.assertEqual(data["state"]["you"]["fact_lie"], lie)
            self.assertIsNone(data["state"]["you"]["fact_guess"])
            for g in guessers:
                status, data = self.get_state(g, code)
                gst = data["state"]
                self.assertIsNone(gst["you"]["fact_lie"])
                self.assertIsNone(gst["fact_lie"])
                self.assertIsNone(gst["you"]["fact_guess"])
                raw = json.dumps(gst, ensure_ascii=False)
                self.assertNotIn('"fact_lie": %d' % lie, raw)

            if turn == 1:
                # автор не может угадывать сам; кривые данные — 400; чужой токен — 403
                status, data = self.post("/api/lie", author, index=0)
                self.assertEqual((status, data.get("code")), (403, "forbidden"))
                for bad in ({}, {"index": -1}, {"index": 3}, {"index": "1"}, {"index": True}):
                    status, data = self.post("/api/lie", guessers[0], **bad)
                    self.assertEqual((status, data.get("code")), (400, "bad_request"), bad)
                status, data = self.post("/api/lie", guessers[0], token="nope", index=0)
                self.assertEqual((status, data.get("code")), (403, "session_lost"))
                # /api/facts-next только для хоста и только в фазе разоблачения
                non_host = next(g for g in guessers if g["player_id"] != host["player_id"])
                status, data = self.post("/api/facts-next", non_host)
                self.assertEqual((status, data.get("code")), (403, "forbidden"))
                status, data = self.post("/api/facts-next", host)
                self.assertEqual((status, data.get("code")), (409, "conflict"))

            # Стратегия для детерминированных очков:
            # p2 ошибается, когда угадывает; когда автор p2 — ошибаются host и p1.
            def is_wrong(guessers_list, g) -> bool:
                if author_id == p2["player_id"]:
                    return g["player_id"] in (host["player_id"], p1["player_id"])
                return g["player_id"] == p2["player_id"]

            turn_points: dict[str, int] = {}
            for gi, g in enumerate(guessers):
                wrong = is_wrong(guessers, g)
                idx = (lie + 1) % 3 if wrong else lie
                status, data = self.post("/api/lie", g, index=idx)
                self.assertEqual(status, 200, data)
                gst = data["state"]
                self.assertEqual(gst["you"]["fact_guess"], idx)
                if wrong:
                    turn_points[author_id] = turn_points.get(author_id, 0) + 1
                else:
                    turn_points[g["player_id"]] = turn_points.get(g["player_id"], 0) + 1
                if gi < len(guessers) - 1:
                    self.assertEqual(gst["phase"], "facts_guessing")
                    self.assertEqual(gst["fact_guessed_count"], gi + 1)
                    self.assertIsNone(gst["fact_lie"])
                else:
                    self.assertEqual(gst["phase"], "facts_reveal")
            st = gst
            self.assertEqual(st["fact_lie"], lie)
            self.assertEqual(st["fact_guessed_count"], 3)
            self.assertEqual(st["fact_total"], 3)
            guesses_expected = []
            for g in guessers:
                wrong = is_wrong(guessers, g)
                guesses_expected.append({
                    "voter_id": g["player_id"], "voter_name": g["name"],
                    "guess": (lie + 1) % 3 if wrong else lie, "correct": not wrong,
                })

            def guess_key(x):
                return (x["voter_id"], x["guess"], x["correct"])

            self.assertEqual(sorted(st["fact_guesses"], key=guess_key), sorted(guesses_expected, key=guess_key))
            self.assertEqual({x["id"]: x["points"] for x in st["fact_turn_points"]}, turn_points)
            for pid, pts in turn_points.items():
                expected[pid] += pts
            self.assertEqual({x["id"]: x["score"] for x in st["players"]}, expected)
            # во время разоблачения ложь видна всем
            status, data = self.get_state(guessers[0], code)
            self.assertEqual(data["state"]["fact_lie"], lie)
            self.assertIsNone(data["state"]["you"]["fact_lie"])
            # угадывать после разоблачения нельзя
            status, data = self.post("/api/lie", guessers[0], index=0)
            self.assertEqual((status, data.get("code")), (409, "conflict"))
            # хост открывает следующую карточку (после последней — итоги)
            status, data = self.post("/api/facts-next", host)
            self.assertEqual(status, 200, data)

        st = data["state"]
        self.assertEqual(st["phase"], "result")
        self.assertEqual(sorted(order_seen), sorted(lies))
        self.assertEqual({x["id"]: x["points"] for x in st["round_points"]}, expected)
        self.assertEqual({host["name"]: 3, p1["name"]: 3, p2["name"]: 2, p3["name"]: 4},
                         {p["name"]: expected[p["player_id"]] for p in players})
        self.assertEqual(st["facts_winner_id"], p3["player_id"])
        self.assertEqual(st["winner"], p3["player_id"])
        self.assertEqual(st["result_reason"], f"Победил {p3['name']}: 4 очка за игру!")
        self.assertEqual([x["author_id"] for x in st["facts_summary"]], order_seen)
        self.assertEqual([x["lie"] for x in st["facts_summary"]], [lies[a] for a in order_seen])
        for card in st["facts_summary"]:
            self.assertEqual(card["claims"], claims[card["author_id"]])
            self.assertEqual(len(card["guesses"]), 3)
        self.assertIsNone(st["spy_id"])
        self.assertIsNone(st["theme"])
        self.assertEqual(st["votes"], [])
        self.assertEqual(st["judge_votes"], [])
        # после итогов next_fact уже нельзя
        status, data = self.post("/api/facts-next", host)
        self.assertEqual((status, data.get("code")), (409, "conflict"))
        # из итогов — в лобби, режим сохраняется, очки остаются
        status, data = self.post("/api/to-lobby", host)
        self.assertEqual(status, 200, data)
        self.assertEqual(data["state"]["phase"], "lobby")
        self.assertEqual(data["state"]["mode"], "facts")
        self.assertEqual({p["name"]: p["score"] for p in data["state"]["players"]},
                         {host["name"]: 3, p1["name"]: 3, p2["name"]: 2, p3["name"]: 4})
        # переключаемся обратно на шпиона и запускаем обычный раунд
        status, data = self.post("/api/mode", host, mode="spy")
        self.assertEqual(status, 200)
        self.assertEqual(data["state"]["mode"], "spy")
        self.assertEqual([p["score"] for p in data["state"]["players"]], [0, 0, 0, 0])
        status, data = self.post("/api/start", host)
        self.assertEqual(status, 200, data)
        self.assertEqual(data["state"]["phase"], "playing")
        self.assertIsNone(data["state"]["fact_author_id"])
        self.assertEqual(data["state"]["fact_claims"], [])

    def test_facts_routes_conflict_in_spy_mode(self) -> None:
        code, players = self._room()
        host, guest = players[0], players[1]
        status, data = self.post("/api/start", host)
        self.assertEqual(data["state"]["phase"], "playing")
        checks = [
            ("/api/facts", {"claims": ["a", "b", "c"], "lie": 0}),
            ("/api/lie", {"index": 0}),
            ("/api/facts-next", {}),
            ("/api/mode", {"mode": "facts"}),
        ]
        for path, extra in checks:
            status, data = self.post(path, host, **extra)
            self.assertEqual((status, data.get("code")), (409, "conflict"), path)
        status, data = self.post("/api/judge", guest, correct=True)
        self.assertEqual((status, data.get("code")), (409, "conflict"))
        status, data = self.post("/api/guess", guest, guess="Пудж")
        self.assertEqual((status, data.get("code")), (409, "conflict"))

    def test_facts_validation_errors_over_http(self) -> None:
        code, players = self._room()
        host = players[0]
        self.post("/api/mode", host, mode="facts")
        self.post("/api/start", host)
        # пустой список, лишние элементы, null, не-строка
        bad_claims = [
            {"claims": [], "lie": 0},
            {"claims": ["a", "b", "c", "d"], "lie": 0},
            {"claims": ["a", "b", None], "lie": 0},
            {"claims": ["a", 1, "c"], "lie": 0},
            {"claims": ["a", "b", "c"], "lie": None},
        ]
        for body in bad_claims:
            status, data = self.post("/api/facts", host, **body)
            self.assertEqual((status, data.get("code")), (400, "bad_request"), body)
        # после старта /api/start повторно нельзя
        status, data = self.post("/api/start", host)
        self.assertEqual((status, data.get("code")), (409, "conflict"))
        # новый игрок в разгар игры не войдёт
        status, data = self.json_call("POST", "/api/join", {"room": code, "name": "Late"})
        self.assertEqual((status, data.get("code")), (409, "conflict"))


class WhoamiApiTests(ApiTestBase):
    def _room(self, count: int = 4):
        host = self.create("WhoHost")
        code = host["code"]
        players = [host]
        for i in range(1, count):
            players.append(self.join(code, f"Who{i}"))
        return code, players

    def test_mode_route_whoami(self) -> None:
        code, players = self._room(3)
        host, guest = players[0], players[1]
        status, data = self.post("/api/mode", guest, mode="whoami")
        self.assertEqual((status, data.get("code")), (403, "forbidden"))
        status, data = self.post("/api/mode", host, mode="whoami")
        self.assertEqual(status, 200, data)
        st = data["state"]
        self.assertEqual(st["mode"], "whoami")
        self.assertEqual(st["mode_label"], "Кто я?")
        self.assertEqual(st["phase"], "lobby")
        status, data = self.get_state(guest, code)
        self.assertEqual(data["state"]["mode"], "whoami")
        self.assertEqual(data["state"]["phase"], "lobby")
        status, data = self.post("/api/mode", host, mode="spy")
        self.assertEqual(status, 200)
        self.assertEqual(data["state"]["mode"], "spy")

    def test_whoami_flow_over_http(self) -> None:
        code, players = self._room(4)
        host = players[0]
        # до старта игры whoami-маршруты недоступны
        for path, extra in (
            ("/api/whoami", {"text": "Пудж"}),
            ("/api/whoami-vote", {"candidate_id": host["player_id"]}),
            ("/api/whoami-guess", {"candidate_id": host["player_id"]}),
        ):
            status, data = self.post(path, host, **extra)
            self.assertEqual((status, data.get("code")), (409, "conflict"), path)

        status, data = self.post("/api/mode", host, mode="whoami")
        self.assertEqual(status, 200, data)
        self.assertEqual(data["state"]["mode"], "whoami")
        self.assertEqual(data["state"]["mode_label"], "Кто я?")
        status, data = self.post("/api/start", host)
        self.assertEqual(status, 200, data)
        st = data["state"]
        self.assertEqual(st["phase"], "whoami_submit")
        self.assertEqual(st["whoami_suggesters_total"], 3)
        guesser_id = st["whoami_guesser_id"]
        guesser = next(p for p in players if p["player_id"] == guesser_id)
        suggesters = [p for p in players if p["player_id"] != guesser_id]

        # в фазе предложения вариантов отгадывающий не может предлагать
        status, data = self.post("/api/whoami", guesser, text="Пудж")
        self.assertEqual((status, data.get("code")), (403, "forbidden"))
        # валидация текста варианта
        for index, body in enumerate((
            {}, {"text": ""}, {"text": "   "}, {"text": 5},
            {"text": "x" * 41}, {"text": ["Пудж"]}, {"text": None},
        )):
            status, data = self.post("/api/whoami", suggesters[index % 3], **body)
            self.assertEqual((status, data.get("code")), (400, "bad_request"), body)

        texts = ["Пудж", "Лион", "Антимаг"]
        for i, p in enumerate(suggesters):
            status, data = self.post("/api/whoami", p, text=texts[i])
            self.assertEqual(status, 200, data)
            st = data["state"]
            if i < len(suggesters) - 1:
                self.assertEqual(st["phase"], "whoami_submit")
                self.assertEqual(st["you"]["whoami_candidate"], texts[i])
                self.assertEqual(st["whoami_submitted_count"], i + 1)
                self.assertEqual(st["whoami_submitted_ids"], [suggesters[k]["player_id"] for k in range(i + 1)])
            else:
                self.assertEqual(st["phase"], "whoami_vote")
                self.assertEqual(st["whoami_submitted_count"], 0)
                self.assertIsNone(st["you"]["whoami_candidate"])

        # дубликат (без учёта регистра) в фазе голосования уже не пройдёт — другой код ошибки
        status, data = self.post("/api/whoami", suggesters[0], text="пудж")
        self.assertEqual((status, data.get("code")), (409, "conflict"))

        # фаза голосования: отгадывающий не видит ни голосов, ни счётчиков, ни выбранного
        status, data = self.get_state(guesser, code)
        gst = data["state"]
        self.assertEqual(gst["phase"], "whoami_vote")
        self.assertEqual([c["text"] for c in gst["whoami_candidates"]], texts)
        self.assertEqual(gst["whoami_suggesters_total"], 3)
        self.assertEqual(gst["whoami_voted_count"], 0)
        self.assertEqual(gst["whoami_voted_ids"], [])
        self.assertEqual(gst["whoami_votes"], [])
        self.assertIsNone(gst["whoami_identity_text"])
        self.assertIsNone(gst["you"]["whoami_vote"])
        self.assertTrue(gst["you"]["is_whoami_guesser"])
        for cand in gst["whoami_candidates"]:
            self.assertEqual(set(cand), {"id", "text", "author_name"})

        status, data = self.post("/api/whoami-vote", guesser, candidate_id=suggesters[1]["player_id"])
        self.assertEqual((status, data.get("code")), (403, "forbidden"))
        for body in (
            {}, {"candidate_id": ""}, {"candidate_id": "нет-такого"},
            {"candidate_id": 3}, {"candidate_id": guesser_id}, {"candidate_id": None},
        ):
            status, data = self.post("/api/whoami-vote", suggesters[0], **body)
            self.assertEqual((status, data.get("code")), (400, "bad_request"), body)

        chosen_id = suggesters[1]["player_id"]
        for i, p in enumerate(suggesters):
            status, data = self.post("/api/whoami-vote", p, candidate_id=chosen_id)
            self.assertEqual(status, 200, data)
            st = data["state"]
            if i < len(suggesters) - 1:
                self.assertEqual(st["phase"], "whoami_vote")
                self.assertEqual(st["you"]["whoami_vote"], chosen_id)
                self.assertEqual(st["whoami_voted_count"], i + 1)
                self.assertEqual(st["whoami_votes"], [])
                # отгадывающий по-прежнему ничего не знает о голосах
                status, gdata = self.get_state(guesser, code)
                self.assertEqual(gdata["state"]["phase"], "whoami_vote")
                self.assertEqual(gdata["state"]["whoami_voted_count"], 0)
                self.assertEqual(gdata["state"]["whoami_voted_ids"], [])
                self.assertEqual(gdata["state"]["whoami_votes"], [])
                self.assertIsNone(gdata["state"]["whoami_identity_text"])
            else:
                self.assertEqual(st["phase"], "whoami_guess")
                self.assertEqual(st["whoami_votes"], [])
                self.assertEqual(st["whoami_voted_ids"], [])

        # фаза отгадывания: остальные видят загаданный вариант, отгадывающий — нет
        for p in suggesters:
            status, data = self.get_state(p, code)
            self.assertEqual(data["state"]["phase"], "whoami_guess")
            self.assertEqual(data["state"]["whoami_identity_text"], "Лион")
            self.assertIsNone(data["state"]["whoami_guessed"])
            self.assertIsNone(data["state"]["whoami_guess"])
        status, data = self.get_state(guesser, code)
        gst = data["state"]
        self.assertEqual(gst["phase"], "whoami_guess")
        self.assertIsNone(gst["whoami_identity_text"])
        self.assertIsNone(gst["whoami_guessed"])
        self.assertIsNone(gst["whoami_guess"])
        self.assertEqual(gst["whoami_votes"], [])
        self.assertIsNone(gst["you"]["whoami_vote"])
        self.assertGreater(gst["phase_remaining_ms"], 0)
        for cand in gst["whoami_candidates"]:
            self.assertEqual(set(cand), {"id", "text", "author_name"})

        status, data = self.post("/api/whoami-guess", suggesters[0], candidate_id=chosen_id)
        self.assertEqual((status, data.get("code")), (403, "forbidden"))
        for body in (
            {}, {"candidate_id": "нет-такого"}, {"candidate_id": None}, {"candidate_id": 7},
        ):
            status, data = self.post("/api/whoami-guess", guesser, **body)
            self.assertEqual((status, data.get("code")), (400, "bad_request"), body)

        status, data = self.post("/api/whoami-guess", guesser, candidate_id=chosen_id)
        self.assertEqual(status, 200, data)
        st = data["state"]
        self.assertEqual(st["phase"], "result")
        self.assertTrue(st["whoami_guessed"])
        self.assertFalse(st["whoami_timed_out"])
        self.assertEqual(st["whoami_identity_text"], "Лион")
        self.assertEqual(st["whoami_guess"], "Лион")
        self.assertEqual(st["whoami_winner_id"], guesser_id)
        self.assertEqual(st["winner"], guesser_id)
        self.assertEqual(st["result_reason"], f"Победил {guesser['name']}: 3 очка за игру!")
        self.assertEqual(st["round_points"], [{"id": guesser_id, "points": 3}])
        expected_scores = {p["name"]: (3 if p["player_id"] == guesser_id else 0) for p in players}
        self.assertEqual({p["name"]: p["score"] for p in st["players"]}, expected_scores)
        self.assertEqual(len(st["whoami_votes"]), 3)
        self.assertEqual(
            {v["voter_id"]: v["candidate_id"] for v in st["whoami_votes"]},
            {p["player_id"]: chosen_id for p in suggesters},
        )
        # итог одинаково виден всем
        for p in players:
            status, data = self.get_state(p, code)
            rst = data["state"]
            self.assertEqual(rst["phase"], "result")
            self.assertEqual(rst["whoami_identity_text"], "Лион")
            self.assertEqual(rst["winner"], guesser_id)
            self.assertEqual(rst["whoami_guess"], "Лион")
            self.assertTrue(rst["whoami_guessed"])
            self.assertEqual(rst["you"]["is_whoami_guesser"], p["player_id"] == guesser_id)

        # после итогов whoami-действия недоступны
        for path, body in (
            ("/api/whoami", {"text": "Пудж"}),
            ("/api/whoami-vote", {"candidate_id": chosen_id}),
            ("/api/whoami-guess", {"candidate_id": chosen_id}),
        ):
            status, data = self.post(path, suggesters[0], **body)
            self.assertEqual((status, data.get("code")), (409, "conflict"), path)

        # в лобби: очки и режим сохраняются, поля раунда очищены
        status, data = self.post("/api/to-lobby", host)
        self.assertEqual(status, 200, data)
        st = data["state"]
        self.assertEqual(st["phase"], "lobby")
        self.assertEqual(st["mode"], "whoami")
        self.assertEqual(st["round_number"], 1)
        self.assertEqual({p["name"]: p["score"] for p in st["players"]}, expected_scores)
        self.assertEqual(st["whoami_candidates"], [])
        self.assertIsNone(st["whoami_guesser_id"])
        self.assertIsNone(st["whoami_identity_text"])
        # переключение на шпиона сбрасывает очки и убирает whoami-поля
        status, data = self.post("/api/mode", host, mode="spy")
        self.assertEqual(status, 200)
        self.assertEqual([p["score"] for p in data["state"]["players"]], [0, 0, 0, 0])
        status, data = self.post("/api/start", host)
        self.assertEqual(status, 200, data)
        self.assertEqual(data["state"]["phase"], "playing")
        self.assertEqual(data["state"]["whoami_candidates"], [])
        self.assertIsNone(data["state"]["whoami_guesser_id"])
        self.assertIsNone(data["state"]["whoami_identity_text"])
        self.assertEqual(data["state"]["whoami_votes"], [])
        self.assertIsNone(data["state"]["you"]["is_whoami_guesser"])
        self.assertIsNone(data["state"]["you"]["whoami_candidate"])
        self.assertIsNone(data["state"]["you"]["whoami_vote"])

    def test_whoami_conflicts_in_spy_mode(self) -> None:
        code, players = self._room(3)
        host, guest = players[0], players[1]
        status, data = self.post("/api/start", host)
        self.assertEqual(data["state"]["phase"], "playing")
        checks = [
            ("/api/whoami", {"text": "Пудж"}),
            ("/api/whoami-vote", {"candidate_id": guest["player_id"]}),
            ("/api/whoami-guess", {"candidate_id": guest["player_id"]}),
        ]
        for path, extra in checks:
            status, data = self.post(path, guest, **extra)
            self.assertEqual((status, data.get("code")), (409, "conflict"), path)
        # сменить игру в активном раунде нельзя даже хосту
        status, data = self.post("/api/mode", host, mode="whoami")
        self.assertEqual((status, data.get("code")), (409, "conflict"))
        # и в фактовой игре тоже
        code_f, players_f = self._room(3)
        self.post("/api/mode", players_f[0], mode="facts")
        self.post("/api/start", players_f[0])
        for path, extra in checks:
            status, data = self.post(path, players_f[1], **extra)
            self.assertEqual((status, data.get("code")), (409, "conflict"), path)
        status, data = self.post("/api/mode", players_f[0], mode="whoami")
        self.assertEqual((status, data.get("code")), (409, "conflict"))
        # новый игрок в разгар whoami-игры не войдёт
        code_w, players_w = self._room(3)
        self.post("/api/mode", players_w[0], mode="whoami")
        self.post("/api/start", players_w[0])
        status, data = self.json_call("POST", "/api/join", {"room": code_w, "name": "Late"})
        self.assertEqual((status, data.get("code")), (409, "conflict"))

    def test_whoami_wrong_guess_over_http(self) -> None:
        code, players = self._room(3)
        host = players[0]
        self.post("/api/mode", host, mode="whoami")
        status, data = self.post("/api/start", host)
        self.assertEqual(status, 200, data)
        guesser_id = data["state"]["whoami_guesser_id"]
        guesser = next(p for p in players if p["player_id"] == guesser_id)
        others = [p for p in players if p["player_id"] != guesser_id]
        for p, text in zip(others, ["Пудж", "Лион"]):
            status, data = self.post("/api/whoami", p, text=text)
            self.assertEqual(status, 200, data)
        self.assertEqual(data["state"]["phase"], "whoami_vote")
        status, data = self.post("/api/whoami-vote", others[0], candidate_id=others[0]["player_id"])
        self.assertEqual(status, 200, data)
        self.assertEqual(data["state"]["phase"], "whoami_vote")
        # свой голос можно поменять, пока не проголосовали все
        status, data = self.post("/api/whoami-vote", others[0], candidate_id=others[1]["player_id"])
        self.assertEqual(status, 200, data)
        status, data = self.post("/api/whoami-vote", others[0], candidate_id=others[0]["player_id"])
        self.assertEqual(status, 200, data)
        status, data = self.post("/api/whoami-vote", others[1], candidate_id=others[0]["player_id"])
        self.assertEqual(status, 200, data)
        self.assertEqual(data["state"]["phase"], "whoami_guess")
        # отгадывающий ошибается
        status, data = self.post("/api/whoami-guess", guesser, candidate_id=others[1]["player_id"])
        self.assertEqual(status, 200, data)
        st = data["state"]
        self.assertEqual(st["phase"], "result")
        self.assertFalse(st["whoami_guessed"])
        self.assertFalse(st["whoami_timed_out"])
        self.assertEqual(st["whoami_guess"], "Лион")
        self.assertEqual(st["whoami_identity_text"], "Пудж")
        self.assertEqual(st["winner"], "draw")
        self.assertIsNone(st["whoami_winner_id"])
        self.assertEqual(
            st["result_reason"],
            f"Ничья: {others[0]['name']}, {others[1]['name']} — по 1 очку за игру!",
        )
        self.assertEqual(
            {x["id"]: x["points"] for x in st["round_points"]},
            {others[0]["player_id"]: 1, others[1]["player_id"]: 1},
        )
        self.assertEqual(
            {p["name"]: p["score"] for p in st["players"]},
            {p["name"]: (0 if p["player_id"] == guesser_id else 1) for p in players},
        )
        self.assertEqual(
            {v["voter_id"]: v["candidate_id"] for v in st["whoami_votes"]},
            {others[0]["player_id"]: others[0]["player_id"], others[1]["player_id"]: others[0]["player_id"]},
        )


class PortEnvTests(unittest.TestCase):
    """Порт для облачного хостинга (Render) берётся из переменной окружения PORT."""

    def setUp(self) -> None:
        self._old = os.environ.get("PORT")

    def tearDown(self) -> None:
        if self._old is None:
            os.environ.pop("PORT", None)
        else:
            os.environ["PORT"] = self._old

    def test_env_port(self) -> None:
        from server import DEFAULT_PORT, default_port_from_env

        for raw, expected in (("10000", 10000), (" 8080 ", 8080), ("1", 1), ("65535", 65535)):
            os.environ["PORT"] = raw
            self.assertEqual(default_port_from_env(), expected, raw)
        for raw in ("", "0", "65536", "-5", "abc", "80.5", "999999999999"):
            os.environ["PORT"] = raw
            self.assertEqual(default_port_from_env(), DEFAULT_PORT, raw)
        os.environ.pop("PORT", None)
        self.assertEqual(default_port_from_env(), DEFAULT_PORT)
        self.assertEqual(DEFAULT_PORT, 8780)

    def test_main_uses_env_port(self) -> None:
        from unittest import mock

        import server

        os.environ["PORT"] = "10000"
        with mock.patch.object(server, "run_server") as run:
            self.assertEqual(server.main(["--no-browser"]), 0)
        run.assert_called_once_with(host="0.0.0.0", port=10000, open_browser=False, verbose=False)
        with mock.patch.object(server, "run_server") as run:
            self.assertEqual(server.main(["--port", "9001"]), 0)
        run.assert_called_once_with(host="0.0.0.0", port=9001, open_browser=True, verbose=False)


def store_scores(store: GameStore, code: str) -> dict[str, int]:
    room = store._rooms[code]
    return {p.id: p.score for p in room.players if p.score}


if __name__ == "__main__":
    unittest.main()
