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

from game import APP_NAME, GameStore  # noqa: E402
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
        self.assertIn("Кто шпион? — Dota 2 edition", html)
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
        self.assertEqual(data["port"], self.port)
        self.assertIsInstance(data["lan_urls"], list)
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
