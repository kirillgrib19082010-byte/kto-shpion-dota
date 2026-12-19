"""Локальный веб-сервер «Кто шпион? Dota 2 edition».

Поднимается на компьютере хоста и раздаёт игру всем в локальной сети (Wi-Fi):
друзья открывают ссылку с телефонов, вводят имя и играют. Интернет не нужен.
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import math
import os
import re
import socket
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from game import APP_NAME, MODE_LABELS, MODES, VERSION, GameError, GameStore

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
DEFAULT_PORT = 8780


def default_port_from_env() -> int:
    """Порт из переменной окружения PORT (так Render сообщает, какой порт слушать)."""
    raw = os.environ.get("PORT", "").strip()
    if raw.isdigit():
        value = int(raw)
        if 1 <= value <= 65535:
            return value
    return DEFAULT_PORT
CSP = (
    "default-src 'self'; img-src 'self' data:; "
    "style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; "
    "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)

# CSP с TikTok Pixel включается только когда в окружении задан TIKTOK_PIXEL_ID.
CSP_TIKTOK = (
    "default-src 'self'; "
    "img-src 'self' data: https://analytics.tiktok.com https://*.tiktok.com https://*.tiktokv.com; "
    "style-src 'self' 'unsafe-inline'; "
    "script-src 'self' https://analytics.tiktok.com https://*.tiktok.com; "
    "connect-src 'self' https://analytics.tiktok.com https://*.tiktok.com https://*.tiktokv.com; "
    "frame-src https://*.tiktok.com; "
    "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)

# Защита от флуда: (ёмкость корзины, пополнение токенов в секунду) на IP.
RATE_LIMITS: dict[str, tuple[float, float]] = {
    "create": (20.0, 20.0 / 60.0),       # 20 комнат залпом, дальше 20/мин
    "join": (40.0, 40.0 / 60.0),         # 40 попыток входа залпом, дальше 40/мин
    "action": (180.0, 3.0),              # игровые действия: 180 залпом, 180/мин
    "state": (360.0, 40.0),              # опрос состояния: 360 залпом, 2400/мин
}
MAX_CONNECTIONS = 256
REQUEST_TIMEOUT = 20.0
MAX_BODY = 16384

HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?(?::\d{1,5})?$")
PIXEL_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


def tiktok_pixel_id() -> str:
    """ID TikTok Pixel из окружения (пустая строка, если аналитика не подключена)."""
    raw = os.environ.get("TIKTOK_PIXEL_ID", "").strip()
    return raw if PIXEL_ID_RE.fullmatch(raw) else ""


def build_csp() -> str:
    return CSP_TIKTOK if tiktok_pixel_id() else CSP


def is_hosted() -> bool:
    """True на облачном хостинге (Render), где локальные Wi-Fi адреса светить не нужно."""
    return bool(
        os.environ.get("RENDER")
        or os.environ.get("RENDER_EXTERNAL_URL")
        or os.environ.get("RENDER_SERVICE_ID")
    )


class RateLimiter:
    """Простой потокобезопасный token bucket по ключу (bucket + IP)."""

    def __init__(self, clock: Any = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._buckets: dict[str, tuple[float, float]] = {}

    def allow(self, key: str, capacity: float, refill_per_second: float,
              cost: float = 1.0) -> tuple[bool, float]:
        now = self._clock()
        with self._lock:
            if len(self._buckets) > 4096:
                cutoff = now - 600.0
                self._buckets = {k: v for k, v in self._buckets.items() if v[1] >= cutoff}
            tokens, updated = self._buckets.get(key, (capacity, now))
            elapsed = max(0.0, now - updated)
            tokens = min(capacity, tokens + elapsed * refill_per_second)
            if tokens >= cost:
                self._buckets[key] = (tokens - cost, now)
                return True, 0.0
            self._buckets[key] = (tokens, now)
            retry_after = (cost - tokens) / refill_per_second if refill_per_second > 0 else 60.0
            return False, max(0.5, retry_after)


STATIC_FILES: dict[str, tuple[str, str]] = {
    "/static/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/static/style.css": ("style.css", "text/css; charset=utf-8"),
    "/static/favicon.svg": ("favicon.svg", "image/svg+xml"),
    "/static/og.png": ("og.png", "image/png"),
    "/privacy": ("privacy.html", "text/html; charset=utf-8"),
    "/privacy.html": ("privacy.html", "text/html; charset=utf-8"),
    "/terms": ("terms.html", "text/html; charset=utf-8"),
    "/terms.html": ("terms.html", "text/html; charset=utf-8"),
}

ACTION_ROUTES = {
    "/api/settings",
    "/api/mode",
    "/api/start",
    "/api/turn",
    "/api/vote-start",
    "/api/vote",
    "/api/vote-finish",
    "/api/guess",
    "/api/judge",
    "/api/facts",
    "/api/lie",
    "/api/facts-next",
    "/api/whoami",
    "/api/whoami-vote",
    "/api/whoami-guess",
    "/api/croc-clue",
    "/api/croc-guess",
    "/api/croc-draw",
    "/api/croc-clear",
    "/api/croc-skip",
    "/api/croc-next",
    "/api/quiz-answer",
    "/api/quiz-next",
    "/api/codenames-clue",
    "/api/codenames-guess",
    "/api/codenames-end-turn",
    "/api/to-lobby",
    "/api/leave",
}


def get_lan_ips() -> list[str]:
    """Возвращает IPv4-адреса этого компьютера в локальной сети (без 127.*)."""
    found: list[str] = []

    def add(ip: str) -> None:
        if ip and not ip.startswith("127.") and ip not in found:
            found.append(ip)

    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            # UDP-connect не отправляет пакеты, только выбирает исходящий интерфейс.
            sock.connect(("10.255.255.255", 1))
            add(sock.getsockname()[0])
        finally:
            sock.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            add(str(info[4][0]))
    except OSError:
        pass

    def rank(ip: str) -> tuple[int, str]:
        if ip.startswith("192.168."):
            return (0, ip)
        if ip.startswith("10."):
            return (1, ip)
        if ip.startswith("172."):
            second = ip.split(".")[1] if ip.count(".") == 3 else "0"
            if second.isdigit() and 16 <= int(second) <= 31:
                return (2, ip)
        if ip.startswith("169.254."):
            return (9, ip)
        return (5, ip)

    found.sort(key=rank)
    return found


def _lan_urls(port: int) -> list[str]:
    ips = [ip for ip in get_lan_ips() if not ip.startswith("169.254.")]
    return [f"http://{ip}:{port}" for ip in ips]


class GameHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False
    request_queue_size = 128

    def __init__(self, address: tuple[str, int], handler: type[BaseHTTPRequestHandler],
                 store: GameStore, verbose: bool = False,
                 max_connections: int = MAX_CONNECTIONS,
                 request_timeout: float = REQUEST_TIMEOUT) -> None:
        self.store = store
        self.verbose = verbose
        self.request_timeout = request_timeout
        self.rate_limiter = RateLimiter()
        self._conn_slots = threading.BoundedSemaphore(max(1, int(max_connections)))
        super().__init__(address, handler)

    def get_request(self) -> tuple[socket.socket, Any]:
        sock, addr = super().get_request()
        try:
            sock.settimeout(self.request_timeout)
        except OSError:
            pass
        return sock, addr

    def process_request(self, request: socket.socket, client_address: Any) -> None:
        # Ограничиваем число одновременных соединений: лишние сразу получают 503,
        # чтобы медленные клиенты не исчерпали потоки и память инстанса.
        if not self._conn_slots.acquire(blocking=False):
            try:
                request.sendall(
                    b"HTTP/1.1 503 Service Unavailable\r\n"
                    b"Content-Length: 0\r\nConnection: close\r\nRetry-After: 2\r\n\r\n"
                )
            except OSError:
                pass
            self.close_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._conn_slots.release()
            raise

    def shutdown_request(self, request: socket.socket) -> None:
        try:
            super().shutdown_request(request)
        finally:
            self._conn_slots.release()

    def handle_error(self, request: Any, client_address: Any) -> None:
        exc = sys.exc_info()[1]
        if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
            return
        super().handle_error(request, client_address)


class GameRequestHandler(BaseHTTPRequestHandler):
    server_version = f"SpyDota/{VERSION}"

    # ------------------------------------------------------------------ #
    #  Базовые ответы                                                     #
    # ------------------------------------------------------------------ #

    def _common_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.send_header("Strict-Transport-Security", "max-age=31536000")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", build_csp())

    def _send_bytes(self, status: int, data: bytes, content_type: str,
                    extra: dict[str, str] | None = None) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self._common_headers()
            if extra:
                for k, v in extra.items():
                    self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _send_json(self, status: int, payload: dict[str, Any],
                   extra: dict[str, str] | None = None) -> None:
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send_bytes(status, data, "application/json; charset=utf-8", extra)

    def _error_json(self, status: int, message: str, code: str = "error",
                    extra: dict[str, str] | None = None) -> None:
        self._send_json(status, {"ok": False, "error": message, "code": code}, extra)

    @staticmethod
    def _valid_ip(raw: str) -> str:
        try:
            return str(ipaddress.ip_address(raw.strip()))
        except ValueError:
            return ""

    def _client_ip(self) -> str:
        # Заголовкам прокси доверяем только на хостинге (или при явном TRUST_PROXY),
        # иначе локальный клиент мог бы подделать IP и обойти лимит.
        if (os.environ.get("RENDER") or os.environ.get("RENDER_EXTERNAL_URL")
                or os.environ.get("RENDER_SERVICE_ID") or os.environ.get("TRUST_PROXY")):
            cf_ip = self._valid_ip(self.headers.get("CF-Connecting-IP", ""))
            if cf_ip:
                return cf_ip
            # X-Forwarded-For: берём ПОСЛЕДНИЙ адрес (его дописал ближайший прокси),
            # потому что левые адреса клиент может подставить сам.
            raw = self.headers.get("X-Forwarded-For", "")
            for part in reversed(raw.split(",")):
                ip = self._valid_ip(part)
                if ip:
                    return ip
        try:
            return str(self.client_address[0])
        except Exception:  # noqa: BLE001
            return "unknown"

    def _allow_request(self, bucket: str) -> bool:
        limiter = getattr(self.server, "rate_limiter", None)
        if limiter is None:
            return True
        capacity, refill = RATE_LIMITS[bucket]
        allowed, retry_after = limiter.allow(
            f"{bucket}:{self._client_ip()}", capacity, refill,
        )
        if allowed:
            return True
        self._error_json(
            429,
            "Слишком много запросов — подожди немного и попробуй снова.",
            "rate_limited",
            {"Retry-After": str(max(1, int(math.ceil(retry_after))))},
        )
        return False

    def _public_base(self) -> str:
        """Базовый URL для Open Graph: https://host на хостинге, //host локально."""
        host = (self.headers.get("Host") or "").strip()
        if not host or len(host) > 255 or not HOST_RE.fullmatch(host):
            addr = self.server.server_address  # type: ignore[attr-defined]
            host_part = f"[{addr[0]}]" if ":" in str(addr[0]) else str(addr[0])
            host = f"{host_part}:{addr[1]}"
        proto = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
        if proto not in ("http", "https"):
            bare_host = host.split(":", 1)[0].lower()
            proto = "https" if bare_host.endswith(".onrender.com") else ""
        return f"{proto}://{host}" if proto else f"//{host}"

    def _send_index(self) -> None:
        """index.html с подставленным хостом для абсолютных OG-ссылок."""
        path = STATIC_DIR / "index.html"
        try:
            html = path.read_text(encoding="utf-8")
        except OSError:
            self._error_json(404, "Файл не найден.", "not_found")
            return
        html = html.replace("__PUBLIC_BASE__", self._public_base())
        self._send_bytes(200, html.encode("utf-8"), "text/html; charset=utf-8")

    def _send_static(self, filename: str, content_type: str) -> None:
        path = STATIC_DIR / filename
        try:
            data = path.read_bytes()
        except OSError:
            self._error_json(404, "Файл не найден.", "not_found")
            return
        self._send_bytes(200, data, content_type)

    # ------------------------------------------------------------------ #
    #  GET                                                                 #
    # ------------------------------------------------------------------ #

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            if path == "/api/info":
                port = self.server.server_address[1]  # type: ignore[attr-defined]
                store: GameStore = self.server.store  # type: ignore[attr-defined]
                hosted = is_hosted()
                self._send_json(200, {
                    "ok": True,
                    "app": APP_NAME,
                    "version": VERSION,
                    "port": port,
                    "lan_urls": [] if hosted else _lan_urls(port),
                    "themes_total": store.themes_total,
                    "themes_left": store.themes_left(),
                    "modes": [{"id": m, "label": MODE_LABELS[m]} for m in MODES],
                    "analytics": {"tiktok_pixel_id": tiktok_pixel_id()},
                })
                return
            if path == "/api/state":
                if not self._allow_request("state"):
                    return
                query = parse_qs(parsed.query)
                code = (query.get("code") or [""])[0]
                player_id = (query.get("player") or [""])[0]
                token = (query.get("token") or [""])[0]
                state = self.server.store.get_state(code, player_id, token)  # type: ignore[attr-defined]
                self._send_json(200, {"ok": True, "state": state})
                return
            if path in ("/", "/index.html"):
                self._send_index()
                return
            if path in STATIC_FILES:
                filename, ctype = STATIC_FILES[path]
                self._send_static(filename, ctype)
                return
            if path.startswith("/api/"):
                self._error_json(404, "Метод API не найден.", "not_found")
            else:
                self._error_json(404, "Страница не найдена.", "not_found")
        except GameError as exc:
            self._error_json(exc.status, exc.message, exc.code)
        except Exception as exc:  # noqa: BLE001
            self._log_internal(exc)
            self._error_json(500, "Внутренняя ошибка сервера.", "error")

    # ------------------------------------------------------------------ #
    #  POST                                                                #
    # ------------------------------------------------------------------ #

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        path = parsed.path
        if path not in ("/api/create", "/api/join") and path not in ACTION_ROUTES:
            self._error_json(404, "Метод API не найден.", "not_found")
            return
        bucket = "create" if path == "/api/create" else "join" if path == "/api/join" else "action"
        if not self._allow_request(bucket):
            return
        try:
            data = self._read_json()
            self._dispatch_post(path, data)
        except GameError as exc:
            self._error_json(exc.status, exc.message, exc.code)
        except Exception as exc:  # noqa: BLE001
            self._log_internal(exc)
            self._error_json(500, "Внутренняя ошибка сервера.", "error")

    def _dispatch_post(self, path: str, data: dict[str, Any]) -> None:
        store: GameStore = self.server.store  # type: ignore[attr-defined]
        if path == "/api/create":
            result = store.create_room(data.get("name"))
            self._send_json(200, {"ok": True, **result})
            return
        if path == "/api/join":
            result = store.join_room(data.get("room"), data.get("name"))
            self._send_json(200, {"ok": True, **result})
            return

        code = data.get("code")
        player_id = data.get("player_id")
        token = data.get("token")

        if path == "/api/settings":
            state = store.update_settings(code, player_id, token, data.get("round_seconds"))
        elif path == "/api/mode":
            state = store.set_mode(code, player_id, token, data.get("mode"))
        elif path == "/api/start":
            state = store.start_round(code, player_id, token)
        elif path == "/api/turn":
            state = store.advance_turn(code, player_id, token)
        elif path == "/api/vote-start":
            state = store.begin_voting(code, player_id, token)
        elif path == "/api/vote":
            state = store.cast_vote(code, player_id, token, data.get("target_id"))
        elif path == "/api/vote-finish":
            state = store.finish_voting(code, player_id, token)
        elif path == "/api/guess":
            state = store.guess_theme(code, player_id, token, data.get("guess"))
        elif path == "/api/judge":
            state = store.judge_guess(code, player_id, token, data.get("correct"))
        elif path == "/api/facts":
            state = store.submit_facts(code, player_id, token, data.get("claims"), data.get("lie"))
        elif path == "/api/lie":
            state = store.guess_lie(code, player_id, token, data.get("index"))
        elif path == "/api/facts-next":
            state = store.next_fact(code, player_id, token)
        elif path == "/api/whoami":
            state = store.submit_whoami_candidate(code, player_id, token, data.get("text"))
        elif path == "/api/whoami-vote":
            state = store.vote_whoami(code, player_id, token, data.get("candidate_id"))
        elif path == "/api/whoami-guess":
            state = store.guess_whoami(code, player_id, token, data.get("candidate_id"))
        elif path == "/api/croc-clue":
            state = store.submit_croc_clue(code, player_id, token, data.get("text"))
        elif path == "/api/croc-guess":
            state = store.guess_croc(code, player_id, token, data.get("guess"))
        elif path == "/api/croc-draw":
            state = store.draw_croc(
                code, player_id, token, data.get("stroke_id"), data.get("color"),
                data.get("width"), data.get("offset"), data.get("points"), data.get("gen"),
            )
        elif path == "/api/croc-clear":
            state = store.clear_croc_draw(code, player_id, token)
        elif path == "/api/croc-skip":
            state = store.skip_croc(code, player_id, token)
        elif path == "/api/croc-next":
            state = store.next_croc(code, player_id, token)
        elif path == "/api/quiz-answer":
            state = store.answer_quiz(code, player_id, token, data.get("option_id"))
        elif path == "/api/quiz-next":
            state = store.next_quiz(code, player_id, token)
        elif path == "/api/codenames-clue":
            state = store.submit_codenames_clue(
                code, player_id, token, data.get("word"), data.get("number"),
            )
        elif path == "/api/codenames-guess":
            state = store.guess_codenames(code, player_id, token, data.get("index"))
        elif path == "/api/codenames-end-turn":
            state = store.end_codenames_turn(code, player_id, token)
        elif path == "/api/to-lobby":
            state = store.to_lobby(code, player_id, token)
        elif path == "/api/leave":
            result = store.leave_room(code, player_id, token)
            self._send_json(200, {"ok": True, **result})
            return
        else:
            raise GameError("Метод API не найден.", 404, "not_found")
        self._send_json(200, {"ok": True, "state": state})

    def _read_json(self) -> dict[str, Any]:
        raw_len = self.headers.get("Content-Length")
        try:
            length = int(raw_len) if raw_len is not None else 0
        except ValueError:
            raise GameError("Некорректный заголовок Content-Length.", 400, "bad_request") from None
        if length <= 0:
            raise GameError("Пустой запрос.", 400, "bad_request")
        if length > MAX_BODY:
            self.close_connection = True
            raise GameError("Слишком большой запрос.", 413, "too_large")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise GameError("Некорректный JSON в запросе.", 400, "bad_request") from None
        if not isinstance(data, dict):
            raise GameError("Тело запроса должно быть JSON-объектом.", 400, "bad_request")
        return data

    # ------------------------------------------------------------------ #
    #  Прочие методы и логирование                                        #
    # ------------------------------------------------------------------ #

    def _method_not_allowed(self) -> None:
        self._error_json(405, "Метод не поддерживается.", "method_not_allowed")
        # _error_json уже отправил ответ; Allow добавим отдельным способом ниже

    def do_PUT(self) -> None:  # noqa: N802
        self._send_json(405, {"ok": False, "error": "Метод не поддерживается.", "code": "method_not_allowed"},
                        {"Allow": "GET, POST"})

    def do_PATCH(self) -> None:  # noqa: N802
        self.do_PUT()

    def do_DELETE(self) -> None:  # noqa: N802
        self.do_PUT()

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.do_PUT()

    def _log_internal(self, exc: Exception) -> None:
        print(f"[server] internal error: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        server = self.server
        if getattr(server, "verbose", False):
            super().log_message(fmt, *args)


# ---------------------------------------------------------------------- #
#  Запуск сервера                                                        #
# ---------------------------------------------------------------------- #


def make_server(host: str = "127.0.0.1", port: int = 0, store: GameStore | None = None,
                verbose: bool = False) -> GameHTTPServer:
    return GameHTTPServer((host, port), GameRequestHandler, store=store or GameStore(), verbose=verbose)


def bind_server(host: str, port: int, store: GameStore, verbose: bool = False) -> GameHTTPServer:
    """Занимает указанный порт, а если он занят — следующий свободный."""
    if port <= 0:
        return make_server(host, 0, store=store, verbose=verbose)
    last_exc: OSError | None = None
    for candidate in range(port, min(port + 20, 65535) + 1):
        try:
            return make_server(host, candidate, store=store, verbose=verbose)
        except OSError as exc:
            last_exc = exc
    try:
        return make_server(host, 0, store=store, verbose=verbose)
    except OSError:
        raise last_exc  # type: ignore[misc]


def run_server(host: str = "0.0.0.0", port: int = DEFAULT_PORT,
               open_browser: bool = True, verbose: bool = False) -> None:
    store = GameStore()
    httpd = bind_server(host, port, store, verbose=verbose)
    actual_port = httpd.server_address[1]
    local_url = f"http://127.0.0.1:{actual_port}/"
    lan_urls = _lan_urls(actual_port)

    print(f"«{APP_NAME}» v{VERSION} запущен!", flush=True)
    print(f"  На этом компьютере: {local_url}", flush=True)
    print(f"  Тем в колоде: {store.themes_total}, осталось неиспользованных: {store.themes_left()}", flush=True)
    if lan_urls:
        for url in lan_urls:
            print(f"  Для друзей в той же Wi-Fi: {url}/", flush=True)
    else:
        print("  Локальная сеть не найдена: подключитесь к Wi-Fi, чтобы друзья могли зайти.", flush=True)
    print("  Закройте это окно или нажмите Ctrl+C, чтобы остановить игру.", flush=True)
    if port > 0 and actual_port != port:
        print(f"  (порт {port} был занят — выбран {actual_port})", flush=True)

    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(local_url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nОстановка…", flush=True)
    finally:
        httpd.server_close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Кто шпион? Dota 2 edition — локальная игра для компании")
    parser.add_argument("--host", default="0.0.0.0", help="Адрес прослушивания (по умолчанию 0.0.0.0 — для Wi-Fi)")
    parser.add_argument("--port", type=int, default=default_port_from_env(),
                        help=f"Порт (по умолчанию {DEFAULT_PORT} или $PORT)")
    parser.add_argument("--no-browser", action="store_true", help="Не открывать браузер автоматически")
    parser.add_argument("--verbose", action="store_true", help="Писать журнал запросов")
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {VERSION}")
    args = parser.parse_args(argv)
    try:
        run_server(host=args.host, port=args.port, open_browser=not args.no_browser, verbose=args.verbose)
    except OSError as exc:
        print(f"Не удалось запустить сервер: {exc}", file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
