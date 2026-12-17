"""Логика игры «Кто шпион? Dota 2 edition».

Правила раунда:
- случайная тема из колоды достаётся всем мирным (название + описание);
- один случайный игрок — шпион: он знает, что он шпион, но темы не видит;
- первый спрашивающий выбирается случайно, но шпион может выпасть первым
  чуть реже мирного (вес SPY_FIRST_SPEAKER_WEIGHT против 1.0);
- голосование: если обвинили шпиона — он получает 60 секунд, чтобы вслепую
  назвать тему (списка тем нет ни у кого); затем мирные видят настоящую тему
  и догадку шпиона и решают, угадал ли он. Шпион побеждает, только если
  строго больше половины мирных сказали «угадал». Иначе (большинство против,
  равенство голосов, не все успели, шпион не назвал тему) побеждают мирные;
- если обвинили мирного, голоса разделились или никто не голосовал —
  побеждает шпион;
- очки: шпион +2 за победу, каждый мирный +1 за победу мирных.

Тема расходуется навсегда: выпавшая тема помечается использованной в
JSON-файле и больше не выпадает ни в этой комнате, ни в новых комнатах,
ни после перезапуска сервера. Комнаты и очки хранятся в памяти.
"""

from __future__ import annotations

import json
import os
import random
import re
import secrets
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from themes import THEMES

APP_NAME = "Кто шпион? Dota 2 edition"
VERSION = "2.2.0"

MIN_PLAYERS = 3
MAX_PLAYERS = 12
ROUND_CHOICES = (180, 300, 480)
DEFAULT_ROUND_SECONDS = 300
VOTING_SECONDS = 90
GUESS_SECONDS = 60
JUDGE_SECONDS = 60
GUESS_MAX_LEN = 60
SPY_FIRST_SPEAKER_WEIGHT = 0.75  # шпион может говорить первым, но чуть реже мирного
NAME_MAX = 18
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ"
CODE_LEN = 4
ROOM_IDLE_SECONDS = 6 * 3600
MAX_ROOMS = 150

USED_THEMES_ENV = "SPY_DOTA_USED_FILE"
DEFAULT_USED_FILE = Path(__file__).resolve().parent / "data" / "used_themes.json"


def default_used_file() -> Path:
    """Путь к файлу использованных тем (можно переопределить через env)."""
    raw = os.environ.get(USED_THEMES_ENV, "").strip()
    return Path(raw) if raw else DEFAULT_USED_FILE


class GameError(Exception):
    """Ошибка игры с HTTP-статусом и машинным кодом для клиента."""

    def __init__(self, message: str, status: int = 400, code: str = "bad_request") -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


@dataclass
class Player:
    id: str
    name: str
    token: str
    score: int = 0


@dataclass
class Room:
    code: str
    players: list[Player] = field(default_factory=list)
    host_id: str | None = None
    phase: str = "lobby"  # lobby | playing | voting | spy_guess | judging | result
    round_number: int = 0
    settings: dict[str, int] = field(default_factory=lambda: {"round_seconds": DEFAULT_ROUND_SECONDS})
    theme: dict[str, str] | None = None
    spy_id: str | None = None
    spy_name: str | None = None
    participants: list[str] = field(default_factory=list)
    started_at: float = 0.0
    phase_started_at: float = 0.0
    order: list[str] = field(default_factory=list)
    turn_index: int = 0
    votes: dict[str, str] = field(default_factory=dict)
    accused_id: str | None = None
    winner: str | None = None
    result_reason: str = ""
    spy_guess: str | None = None
    spy_guess_correct: bool | None = None
    judge_votes: dict[str, bool] = field(default_factory=dict)
    round_points: dict[str, int] = field(default_factory=dict)
    notice: str = ""
    updated_at: float = 0.0

    def player(self, player_id: str | None) -> Player | None:
        for p in self.players:
            if p.id == player_id:
                return p
        return None

    def ids(self) -> set[str]:
        return {p.id for p in self.players}


class GameStore:
    """Все комнаты, колода тем и учёт использованных тем. Один экземпляр на сервер."""

    def __init__(
        self,
        themes: list[dict[str, Any]] | None = None,
        rng: Any = None,
        now_func: Callable[[], float] | None = None,
        used_file: str | os.PathLike[str] | None = None,
        persist: bool = True,
    ) -> None:
        self._lock = threading.RLock()
        self._rooms: dict[str, Room] = {}
        raw_themes = THEMES if themes is None else themes
        self._themes = [self._normalize_theme(t) for t in raw_themes]
        if not self._themes:
            raise ValueError("Нужна хотя бы одна тема")
        theme_ids = [t["id"] for t in self._themes]
        if len(set(theme_ids)) != len(theme_ids):
            raise ValueError("id тем должны быть уникальны")
        self._theme_by_id = {t["id"]: t for t in self._themes}
        self._theme_order = {t["id"]: i for i, t in enumerate(self._themes)}
        self._rng = rng or random.Random()
        self._now = now_func or time.time
        self._persist = persist
        self._used_file: Path | None = None
        if persist:
            self._used_file = Path(used_file) if used_file is not None else default_used_file()
        self._used_ids: set[str] = set()
        self._load_used_locked()

    # ------------------------------------------------------------------ #
    #  Колода и учёт использованных тем                                  #
    # ------------------------------------------------------------------ #

    @staticmethod
    def _normalize_theme(raw: Any) -> dict[str, str]:
        if not isinstance(raw, dict):
            raise ValueError("Тема должна быть словарём")
        tid = raw.get("id")
        name = raw.get("name")
        desc = raw.get("desc")
        category = raw.get("category", "")
        if not isinstance(tid, str) or not tid.strip():
            raise ValueError("У темы должен быть непустой id")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"У темы {tid!r} должно быть название")
        if not isinstance(desc, str) or not desc.strip():
            raise ValueError(f"У темы {tid!r} должно быть описание")
        if not isinstance(category, str):
            category = ""
        return {
            "id": tid.strip(),
            "name": name.strip(),
            "desc": desc.strip(),
            "category": category.strip(),
        }

    @property
    def themes_total(self) -> int:
        return len(self._themes)

    def themes_left(self) -> int:
        with self._lock:
            return len(self._available_themes_locked())

    def used_theme_ids(self) -> list[str]:
        with self._lock:
            return [t["id"] for t in self._themes if t["id"] in self._used_ids]

    def _available_themes_locked(self) -> list[dict[str, str]]:
        return [t for t in self._themes if t["id"] not in self._used_ids]

    def _load_used_locked(self) -> None:
        path = self._used_file
        if path is None:
            return
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except OSError as exc:
            print(f"[game] не удалось прочитать {path}: {exc}", file=sys.stderr, flush=True)
            return
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            print(f"[game] файл {path} повреждён — начинаем с чистого списка тем.", file=sys.stderr, flush=True)
            return
        ids = data.get("used_theme_ids") if isinstance(data, dict) else data
        if not isinstance(ids, list):
            return
        self._used_ids = {
            x for x in ids if isinstance(x, str) and x in self._theme_by_id
        }

    def _save_used_locked(self) -> bool:
        path = self._used_file
        if path is None:
            return True
        payload = {
            "version": 1,
            "used_theme_ids": sorted(self._used_ids, key=lambda tid: self._theme_order.get(tid, 0)),
        }
        tmp = path.with_name(path.name + ".tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.replace(tmp, path)
            return True
        except OSError as exc:
            try:
                tmp.unlink()
            except OSError:
                pass
            print(f"[game] не удалось сохранить использованные темы в {path}: {exc}", file=sys.stderr, flush=True)
            return False

    # ------------------------------------------------------------------ #
    #  Публичные операции                                                #
    # ------------------------------------------------------------------ #

    def create_room(self, name: Any) -> dict[str, Any]:
        clean = self._norm_name(name)
        with self._lock:
            now = self._now()
            self._cleanup_locked(now)
            if len(self._rooms) >= MAX_ROOMS:
                raise GameError("Слишком много комнат — попробуйте позже.", 503, "busy")
            code = self._new_code_locked()
            room = Room(code=code, updated_at=now)
            player = self._new_player_locked(room, clean)
            room.host_id = player.id
            room.updated_at = now
            self._rooms[code] = room
            return self._auth_payload_locked(room, player, now)

    def join_room(self, code: Any, name: Any) -> dict[str, Any]:
        clean = self._norm_name(name)
        with self._lock:
            now = self._now()
            room = self._get_room_locked(code)
            self._tick_locked(room, now)
            if room.phase in ("playing", "voting", "spy_guess", "judging"):
                raise GameError("Игра уже идёт — дождитесь конца раунда.", 409, "conflict")
            if any(p.name.casefold() == clean.casefold() for p in room.players):
                raise GameError("Это имя уже занято в комнате — выбери другое.", 409, "name_taken")
            if len(room.players) >= MAX_PLAYERS:
                raise GameError(f"В комнате уже максимум игроков ({MAX_PLAYERS}).", 409, "full")
            player = self._new_player_locked(room, clean)
            if room.host_id is None:
                room.host_id = player.id
            room.updated_at = now
            return self._auth_payload_locked(room, player, now)

    def get_state(self, code: Any, player_id: Any, token: Any) -> dict[str, Any]:
        with self._lock:
            now = self._now()
            room = self._get_room_locked(code)
            self._tick_locked(room, now)
            player = self._auth_locked(room, player_id, token)
            return self._serialize_locked(room, player.id, now)

    def update_settings(self, code: Any, player_id: Any, token: Any, round_seconds: Any) -> dict[str, Any]:
        with self._lock:
            now = self._now()
            room = self._get_room_locked(code)
            self._tick_locked(room, now)
            player = self._auth_locked(room, player_id, token)
            self._require_host(room, player)
            if room.phase not in ("lobby", "result"):
                raise GameError("Настройки можно менять только в лобби или между раундами.", 409, "conflict")
            if isinstance(round_seconds, bool) or not isinstance(round_seconds, (int, str)):
                raise GameError("Длительность раунда должна быть 3, 5 или 8 минут.", 400, "bad_request")
            if isinstance(round_seconds, str):
                text = round_seconds.strip()
                if not text.isdigit():
                    raise GameError("Некорректная длительность раунда.", 400, "bad_request")
                seconds = int(text)
            else:
                seconds = round_seconds
            if seconds not in ROUND_CHOICES:
                raise GameError("Длительность раунда должна быть 3, 5 или 8 минут.", 400, "bad_request")
            room.settings["round_seconds"] = seconds
            room.updated_at = now
            return self._serialize_locked(room, player.id, now)

    def start_round(self, code: Any, player_id: Any, token: Any) -> dict[str, Any]:
        with self._lock:
            now = self._now()
            room = self._get_room_locked(code)
            self._tick_locked(room, now)
            player = self._auth_locked(room, player_id, token)
            self._require_host(room, player)
            if room.phase not in ("lobby", "result"):
                raise GameError("Раунд уже идёт.", 409, "conflict")
            if len(room.players) < MIN_PLAYERS:
                raise GameError(
                    f"Нужно минимум {MIN_PLAYERS} игрока, а сейчас {len(room.players)}. Позови друзей!",
                    409, "not_enough_players",
                )
            available = self._available_themes_locked()
            if not available:
                raise GameError(
                    "Темы закончились: все темы из колоды уже сыграны. Добавьте новые темы в колоду!",
                    409, "no_themes",
                )
            self._clear_round_locked(room)
            room.round_number += 1
            room.notice = ""
            theme = dict(self._rng.choice(available))
            spy = self._rng.choice(room.players)
            room.theme = theme
            room.spy_id = spy.id
            room.spy_name = spy.name
            room.participants = [p.id for p in room.players]
            # Тема выпала — сразу считаем её использованной и сохраняем на диск.
            self._used_ids.add(theme["id"])
            self._save_used_locked()
            room.phase = "playing"
            room.started_at = now
            room.phase_started_at = now
            room.order = self._build_order_locked(room, spy.id)
            room.turn_index = 0
            room.updated_at = now
            return self._serialize_locked(room, player.id, now)

    def advance_turn(self, code: Any, player_id: Any, token: Any) -> dict[str, Any]:
        with self._lock:
            now = self._now()
            room = self._get_room_locked(code)
            self._tick_locked(room, now)
            player = self._auth_locked(room, player_id, token)
            if room.phase != "playing":
                raise GameError("Сейчас идёт не обсуждение.", 409, "conflict")
            asker = self._current_asker_id(room)
            if player.id != room.host_id and player.id != asker:
                raise GameError("Передать ход может хост или тот, кто сейчас задаёт вопрос.", 403, "forbidden")
            if not room.order:
                raise GameError("Некому передавать ход.", 409, "conflict")
            room.turn_index = (room.turn_index + 1) % len(room.order)
            room.updated_at = now
            return self._serialize_locked(room, player.id, now)

    def begin_voting(self, code: Any, player_id: Any, token: Any) -> dict[str, Any]:
        with self._lock:
            now = self._now()
            room = self._get_room_locked(code)
            self._tick_locked(room, now)
            player = self._auth_locked(room, player_id, token)
            self._require_host(room, player)
            if room.phase != "playing":
                raise GameError("Сейчас не этап обсуждения.", 409, "conflict")
            self._begin_voting_locked(room, now)
            return self._serialize_locked(room, player.id, now)

    def cast_vote(self, code: Any, player_id: Any, token: Any, target_id: Any) -> dict[str, Any]:
        with self._lock:
            now = self._now()
            room = self._get_room_locked(code)
            self._tick_locked(room, now)
            player = self._auth_locked(room, player_id, token)
            if room.phase != "voting":
                raise GameError("Сейчас не голосование.", 409, "conflict")
            if not isinstance(target_id, str) or room.player(target_id) is None:
                raise GameError("Такого игрока нет в комнате.", 400, "bad_request")
            if target_id == player.id:
                raise GameError("Нельзя голосовать за себя.", 400, "bad_request")
            room.votes[player.id] = target_id
            room.updated_at = now
            if all(p.id in room.votes for p in room.players):
                self._resolve_vote_locked(room, now)
            return self._serialize_locked(room, player.id, now)

    def finish_voting(self, code: Any, player_id: Any, token: Any) -> dict[str, Any]:
        with self._lock:
            now = self._now()
            room = self._get_room_locked(code)
            self._tick_locked(room, now)
            player = self._auth_locked(room, player_id, token)
            self._require_host(room, player)
            if room.phase != "voting":
                raise GameError("Сейчас не голосование.", 409, "conflict")
            self._resolve_vote_locked(room, now)
            return self._serialize_locked(room, player.id, now)

    def guess_theme(self, code: Any, player_id: Any, token: Any, guess: Any) -> dict[str, Any]:
        with self._lock:
            now = self._now()
            room = self._get_room_locked(code)
            self._tick_locked(room, now)
            player = self._auth_locked(room, player_id, token)
            if room.phase != "spy_guess":
                raise GameError("Сейчас не время угадывать тему.", 409, "conflict")
            if player.id != room.spy_id:
                raise GameError("Угадывать тему может только шпион.", 403, "forbidden")
            if not isinstance(guess, str):
                raise GameError("Введи название темы.", 400, "bad_request")
            text = " ".join(guess.split())
            if not text:
                raise GameError("Введи название темы.", 400, "bad_request")
            if len(text) > GUESS_MAX_LEN:
                raise GameError(
                    f"Слишком длинное название — до {GUESS_MAX_LEN} символов.", 400, "bad_request",
                )
            room.spy_guess = text
            room.spy_guess_correct = None
            room.judge_votes = {}
            room.phase = "judging"
            room.phase_started_at = now
            room.updated_at = now
            return self._serialize_locked(room, player.id, now)

    def judge_guess(self, code: Any, player_id: Any, token: Any, correct: Any) -> dict[str, Any]:
        """Мирный решает, угадал ли шпион тему: True — угадал, False — нет."""
        with self._lock:
            now = self._now()
            room = self._get_room_locked(code)
            self._tick_locked(room, now)
            player = self._auth_locked(room, player_id, token)
            if room.phase != "judging":
                raise GameError("Сейчас не время решать, угадал ли шпион.", 409, "conflict")
            if player.id == room.spy_id:
                raise GameError("Шпион не может судить сам себя — решают мирные.", 403, "forbidden")
            if player.id not in room.participants:
                raise GameError("Решать, угадал ли шпион, могут только мирные из этого раунда.", 403, "forbidden")
            if not isinstance(correct, bool):
                raise GameError("Голос должен быть true (угадал) или false (не угадал).", 400, "bad_request")
            room.judge_votes[player.id] = correct
            room.updated_at = now
            self._maybe_resolve_judging_locked(room, now)
            return self._serialize_locked(room, player.id, now)

    def to_lobby(self, code: Any, player_id: Any, token: Any) -> dict[str, Any]:
        with self._lock:
            now = self._now()
            room = self._get_room_locked(code)
            self._tick_locked(room, now)
            player = self._auth_locked(room, player_id, token)
            self._require_host(room, player)
            if room.phase != "result":
                raise GameError("Вернуться в лобби можно только после раунда.", 409, "conflict")
            self._clear_round_locked(room)
            room.phase = "lobby"
            room.notice = ""
            room.updated_at = now
            return self._serialize_locked(room, player.id, now)

    def leave_room(self, code: Any, player_id: Any, token: Any) -> dict[str, Any]:
        with self._lock:
            now = self._now()
            room = self._get_room_locked(code)
            self._tick_locked(room, now)
            player = self._auth_locked(room, player_id, token)
            pid = player.id
            leaver_name = player.name
            active = room.phase in ("playing", "voting", "spy_guess", "judging")
            was_spy = pid == room.spy_id if active else False
            was_participant = pid in room.participants

            # Убираем игрока из списков и голосов
            room.players = [p for p in room.players if p.id != pid]
            room.votes = {v: t for v, t in room.votes.items() if v != pid and t != pid}
            room.judge_votes = {v: c for v, c in room.judge_votes.items() if v != pid}
            if pid in room.order:
                idx = room.order.index(pid)
                room.order.remove(pid)
                if idx < room.turn_index:
                    room.turn_index -= 1
                if room.order:
                    room.turn_index %= len(room.order)
            if pid in room.participants:
                room.participants.remove(pid)
            if not room.players:
                self._rooms.pop(room.code, None)
                return {"left": True, "closed": True}
            if room.host_id == pid:
                room.host_id = room.players[0].id

            if active:
                if was_spy:
                    self._finish_round_locked(
                        room, "civilians", f"Шпион ({leaver_name}) покинул игру — победа мирных!", now,
                        guess_name=room.spy_guess, guess_correct=None,
                    )
                elif len(room.players) < MIN_PLAYERS:
                    self._clear_round_locked(room)
                    room.phase = "lobby"
                    room.notice = f"Раунд отменён: игроков осталось меньше {MIN_PLAYERS}."
                elif room.phase == "voting" and room.players and all(p.id in room.votes for p in room.players):
                    self._resolve_vote_locked(room, now)
                elif room.phase == "judging":
                    self._maybe_resolve_judging_locked(room, now)
                elif room.phase == "playing" and not room.order:
                    room.order = [p.id for p in room.players]
                    room.turn_index = 0
            elif room.phase == "result" and not was_participant:
                pass  # зритель/новый игрок просто ушёл
            room.updated_at = now
            return {"left": True, "closed": False}

    # ------------------------------------------------------------------ #
    #  Внутренние помощники                                               #
    # ------------------------------------------------------------------ #

    @staticmethod
    def _norm_name(raw: Any) -> str:
        if not isinstance(raw, str):
            raise GameError("Введи имя игрока.", 400, "bad_request")
        name = "".join(ch for ch in raw if ch.isprintable())
        name = re.sub(r"\s+", " ", name).strip()
        if not name:
            raise GameError("Введи имя игрока.", 400, "bad_request")
        if len(name) > NAME_MAX:
            raise GameError(f"Имя слишком длинное — максимум {NAME_MAX} символов.", 400, "bad_request")
        return name

    @staticmethod
    def _norm_code(raw: Any) -> str:
        if not isinstance(raw, str):
            raise GameError("Неверный код комнаты.", 400, "bad_request")
        code = raw.strip().upper()
        if len(code) != CODE_LEN or any(ch not in CODE_ALPHABET for ch in code):
            raise GameError("Код комнаты — 4 буквы или цифры, например ABCD.", 400, "bad_request")
        return code

    def _cleanup_locked(self, now: float) -> None:
        stale = [
            code for code, room in self._rooms.items()
            if not room.players or (now - room.updated_at) > ROOM_IDLE_SECONDS
        ]
        for code in stale:
            self._rooms.pop(code, None)

    def _new_code_locked(self) -> str:
        for _ in range(100):
            code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LEN))
            if code not in self._rooms:
                return code
        raise GameError("Не удалось создать комнату — попробуйте ещё раз.", 500, "error")

    @staticmethod
    def _new_player_locked(room: Room, name: str) -> Player:
        player = Player(
            id=uuid.uuid4().hex[:12],
            name=name,
            token=secrets.token_urlsafe(18),
        )
        room.players.append(player)
        return player

    def _get_room_locked(self, code: Any) -> Room:
        clean = self._norm_code(code)
        room = self._rooms.get(clean)
        if room is None:
            raise GameError("Комната не найдена — проверь код или попроси новую ссылку.", 404, "room_not_found")
        return room

    def _auth_locked(self, room: Room, player_id: Any, token: Any) -> Player:
        player = room.player(player_id) if isinstance(player_id, str) else None
        if player is None or not isinstance(token, str) or not secrets.compare_digest(player.token, token):
            raise GameError("Ты не в этой комнате или сессия устарела. Зайди заново.", 403, "session_lost")
        return player

    @staticmethod
    def _require_host(room: Room, player: Player) -> None:
        if player.id != room.host_id:
            raise GameError("Это действие доступно только хосту комнаты.", 403, "forbidden")

    def _auth_payload_locked(self, room: Room, player: Player, now: float) -> dict[str, Any]:
        return {
            "code": room.code,
            "player_id": player.id,
            "token": player.token,
            "state": self._serialize_locked(room, player.id, now),
        }

    @staticmethod
    def _player_name(room: Room, player_id: str | None) -> str:
        p = room.player(player_id)
        return p.name if p else "—"

    def _current_asker_id(self, room: Room) -> str | None:
        if not room.order:
            return None
        return room.order[room.turn_index % len(room.order)]

    def _build_order_locked(self, room: Room, spy_id: str) -> list[str]:
        """Порядок опроса: первый спрашивающий — взвешенный случай.

        У мирных вес 1.0, у шпиона — SPY_FIRST_SPEAKER_WEIGHT (0.75): шпион
        вполне может говорить первым, просто чуть реже любого мирного.
        Остальные игроки идут в случайном порядке.
        """
        weights = [SPY_FIRST_SPEAKER_WEIGHT if p.id == spy_id else 1.0 for p in room.players]
        total = sum(weights)
        roll = self._rng.random() * total
        first = room.players[-1]
        upto = 0.0
        for p, weight in zip(room.players, weights):
            upto += weight
            if roll < upto:
                first = p
                break
        rest = [p.id for p in room.players if p.id != first.id]
        self._rng.shuffle(rest)
        return [first.id] + rest

    def _clear_round_locked(self, room: Room) -> None:
        room.theme = None
        room.spy_id = None
        room.spy_name = None
        room.participants = []
        room.started_at = 0.0
        room.phase_started_at = 0.0
        room.order = []
        room.turn_index = 0
        room.votes = {}
        room.accused_id = None
        room.winner = None
        room.result_reason = ""
        room.spy_guess = None
        room.spy_guess_correct = None
        room.judge_votes = {}
        room.round_points = {}

    # ------------------------------------------------------------------ #
    #  Таймеры и переходы фаз                                             #
    # ------------------------------------------------------------------ #

    def _tick_locked(self, room: Room, now: float) -> None:
        if room.phase == "playing":
            if now - room.started_at >= room.settings["round_seconds"]:
                self._begin_voting_locked(room, now)
        elif room.phase == "voting":
            if now - room.phase_started_at >= VOTING_SECONDS:
                self._resolve_vote_locked(room, now)
        elif room.phase == "spy_guess":
            if now - room.phase_started_at >= GUESS_SECONDS:
                self._resolve_guess_timeout_locked(room, now)
        elif room.phase == "judging":
            if now - room.phase_started_at >= JUDGE_SECONDS:
                self._maybe_resolve_judging_locked(room, now, timed_out=True)

    def _begin_voting_locked(self, room: Room, now: float) -> None:
        room.phase = "voting"
        room.phase_started_at = now
        room.votes = {}
        room.updated_at = now

    def _resolve_vote_locked(self, room: Room, now: float) -> None:
        id_set = room.ids()
        counts: dict[str, int] = {p.id: 0 for p in room.players}
        for voter, target in room.votes.items():
            if voter in id_set and target in id_set:
                counts[target] = counts.get(target, 0) + 1
        max_votes = max(counts.values()) if counts else 0
        leaders = [pid for pid in counts if max_votes > 0 and counts[pid] == max_votes]
        if max_votes <= 0:
            room.accused_id = None
            self._finish_round_locked(room, "spy", "Никто не проголосовал — шпион победил!", now)
            return
        if len(leaders) != 1:
            room.accused_id = None
            self._finish_round_locked(
                room, "spy", "Голоса разделились — шпион остался незамеченным. Победа шпиона!", now,
            )
            return
        accused = leaders[0]
        room.accused_id = accused
        if accused == room.spy_id:
            room.phase = "spy_guess"
            room.phase_started_at = now
            room.updated_at = now
            return
        name = self._player_name(room, accused)
        self._finish_round_locked(
            room, "spy", f"Обвинили не того: {name} — не шпион. Шпион победил!", now,
        )

    def _resolve_guess_timeout_locked(self, room: Room, now: float) -> None:
        self._finish_round_locked(
            room, "civilians", "Шпион не успел назвать тему — победа мирных!", now,
            guess_name=None, guess_correct=None,
        )

    def _judge_ids_locked(self, room: Room) -> list[str]:
        """Мирные этого раунда, которые решают, угадал ли шпион."""
        return [
            pid for pid in room.participants
            if pid != room.spy_id and room.player(pid) is not None
        ]

    def _maybe_resolve_judging_locked(self, room: Room, now: float, timed_out: bool = False) -> None:
        """Подвести вердикт мирных, если исход уже определён или вышло время.

        Шпион побеждает, только если строго больше половины мирных (от числа
        мирных в раунде) сказали «угадал». Как только большинство за или против
        уже не отыграть, раунд завершается сразу. Таймаут без большинства —
        победа мирных.
        """
        judges = self._judge_ids_locked(room)
        total = len(judges)
        yes = sum(1 for pid in judges if room.judge_votes.get(pid) is True)
        no = sum(1 for pid in judges if room.judge_votes.get(pid) is False)
        need_yes = total // 2 + 1  # строгое большинство всех мирных в раунде
        need_no = (total + 1) // 2  # столько «не угадал» уже не отыграть
        guess = room.spy_guess or ""
        if total > 0 and yes >= need_yes:
            self._finish_round_locked(
                room, "spy",
                f"Шпион назвал «{guess}» — мирные подтвердили: угадал! Победа шпиона!",
                now, guess_name=room.spy_guess, guess_correct=True,
            )
            return
        if total == 0 or no >= need_no:
            self._finish_round_locked(
                room, "civilians",
                f"Шпион назвал «{guess}» — мирные решили: не угадал. Победа мирных!",
                now, guess_name=room.spy_guess, guess_correct=False,
            )
            return
        if timed_out:
            self._finish_round_locked(
                room, "civilians",
                f"Шпион назвал «{guess}», но мирные не подтвердили догадку — победа мирных!",
                now, guess_name=room.spy_guess, guess_correct=False,
            )

    def _finish_round_locked(
        self, room: Room, winner: str, reason: str, now: float,
        guess_name: str | None = None, guess_correct: bool | None = None,
    ) -> None:
        room.phase = "result"
        room.winner = winner
        room.result_reason = reason
        room.spy_guess = guess_name
        room.spy_guess_correct = guess_correct
        points: dict[str, int] = {}
        if winner == "spy":
            if room.spy_id:
                points[room.spy_id] = 2
        else:
            for pid in room.participants:
                if pid != room.spy_id:
                    points[pid] = 1
        room.round_points = {}
        for p in room.players:
            pts = points.get(p.id, 0)
            if pts:
                p.score += pts
                room.round_points[p.id] = pts
        room.updated_at = now

    # ------------------------------------------------------------------ #
    #  Сериализация для клиента                                           #
    # ------------------------------------------------------------------ #

    def _serialize_locked(self, room: Room, viewer_id: str, now: float) -> dict[str, Any]:
        phase = room.phase
        id_set = room.ids()
        viewer = room.player(viewer_id)
        players_pub = [
            {"id": p.id, "name": p.name, "is_host": p.id == room.host_id, "score": p.score}
            for p in room.players
        ]
        remaining_ms: int | None = None
        if phase == "playing":
            remaining_ms = int(max(0.0, room.settings["round_seconds"] - (now - room.started_at)) * 1000)
        elif phase == "voting":
            remaining_ms = int(max(0.0, VOTING_SECONDS - (now - room.phase_started_at)) * 1000)
        elif phase == "spy_guess":
            remaining_ms = int(max(0.0, GUESS_SECONDS - (now - room.phase_started_at)) * 1000)
        elif phase == "judging":
            remaining_ms = int(max(0.0, JUDGE_SECONDS - (now - room.phase_started_at)) * 1000)

        out: dict[str, Any] = {
            "code": room.code,
            "phase": phase,
            "round_number": room.round_number,
            "host_id": room.host_id,
            "players": players_pub,
            "settings": {
                "round_seconds": room.settings["round_seconds"],
                "round_choices": list(ROUND_CHOICES),
            },
            "min_players": MIN_PLAYERS,
            "max_players": MAX_PLAYERS,
            "notice": room.notice,
            "phase_remaining_ms": remaining_ms,
            "server_now": now,
            "turn": None,
            "voted_ids": [],
            "voted_count": 0,
            "accused_id": None,
            "theme": None,
            "spy_id": None,
            "spy_name": None,
            "winner": None,
            "result_reason": "",
            "votes": [],
            "spy_guess": None,
            "spy_guess_correct": None,
            "judge_total": 0,
            "judge_yes_count": 0,
            "judge_no_count": 0,
            "judge_voted_ids": [],
            "judge_votes": [],
            "round_points": [],
            "themes_left": len(self._available_themes_locked()),
            "themes_total": len(self._themes),
        }
        you: dict[str, Any] = {
            "id": viewer.id if viewer else viewer_id,
            "name": viewer.name if viewer else "",
            "is_host": bool(viewer and viewer.id == room.host_id),
            "role": None,
            "voted_for": None,
            "judge_vote": None,
            "theme": None,
        }

        if phase == "playing":
            asker_id = self._current_asker_id(room)
            out["turn"] = {"asker_id": asker_id, "asker_name": self._player_name(room, asker_id)}
        elif phase == "voting":
            out["voted_ids"] = [p.id for p in room.players if p.id in room.votes]
            out["voted_count"] = len(out["voted_ids"])
            if viewer:
                you["voted_for"] = room.votes.get(viewer.id)
        elif phase == "spy_guess":
            out["accused_id"] = room.accused_id
        elif phase == "judging":
            out["accused_id"] = room.accused_id
            out["theme"] = dict(room.theme) if room.theme else None
            out["spy_guess"] = room.spy_guess
            judges = self._judge_ids_locked(room)
            out["judge_total"] = len(judges)
            out["judge_voted_ids"] = [pid for pid in judges if pid in room.judge_votes]
            out["judge_yes_count"] = sum(1 for pid in judges if room.judge_votes.get(pid) is True)
            out["judge_no_count"] = sum(1 for pid in judges if room.judge_votes.get(pid) is False)
            if viewer and viewer.id in judges:
                you["judge_vote"] = room.judge_votes.get(viewer.id)

        # Роль и тема — только для себя и только пока раунд не раскрыт.
        if phase in ("playing", "voting", "spy_guess", "judging") and viewer:
            if viewer.id == room.spy_id:
                you["role"] = "spy"
                you["theme"] = None
            elif viewer.id in room.participants:
                you["role"] = "civilian"
                you["theme"] = dict(room.theme) if room.theme else None

        if phase == "result":
            out["accused_id"] = room.accused_id
            out["theme"] = dict(room.theme) if room.theme else None
            out["spy_id"] = room.spy_id
            out["spy_name"] = room.spy_name
            out["winner"] = room.winner
            out["result_reason"] = room.result_reason
            out["spy_guess"] = room.spy_guess
            out["spy_guess_correct"] = room.spy_guess_correct
            names = {p.id: p.name for p in room.players}
            votes_pub: list[dict[str, str]] = []
            for voter_id, target_id in room.votes.items():
                if voter_id in names and target_id in names:
                    votes_pub.append({
                        "voter_id": voter_id, "voter_name": names[voter_id],
                        "target_id": target_id, "target_name": names[target_id],
                    })
            out["votes"] = votes_pub
            out["judge_total"] = len([
                pid for pid in room.participants if pid != room.spy_id and pid in id_set
            ])
            out["judge_votes"] = [
                {"voter_id": pid, "voter_name": names[pid], "correct": bool(room.judge_votes[pid])}
                for pid in room.participants
                if pid in names and room.judge_votes.get(pid) is not None
            ]
            out["round_points"] = [
                {"id": pid, "points": room.round_points[pid]}
                for pid in room.participants
                if pid in id_set and room.round_points.get(pid)
            ]
            if viewer and viewer.id in room.participants:
                you["role"] = "spy" if viewer.id == room.spy_id else "civilian"

        out["you"] = you
        return out
