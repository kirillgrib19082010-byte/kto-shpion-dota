"""Логика настольных игр для компании: «Кто шпион?» и «Два факта и ложь».

Игра «Кто шпион?» (режим mode="spy"), правила раунда:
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

Игра «Два факта и ложь» (режим mode="facts"):
- каждый игрок пишет о себе три утверждения про Dota 2: два правдивых и одно
  ложное, и отмечает, какое именно — ложь (до 180 секунд);
- авторы по очереди показывают свои тройки: остальные за 45 секунд угадывают,
  какое утверждение ложное;
- очки: +1 каждому, кто угадал ложь, и +1 автору за каждого, кто поверил
  в ложь (выбрал правдивое утверждение); не успевшие не получают очков;
- после всех авторов — итоги игры: побеждает тот, кто набрал больше всех
  очков за игру; при равенстве — ничья.

Игра «Кто я?» (режим mode="whoami"):
- случайный игрок становится отгадывающим и не знает, кем является;
- остальные присылают по варианту, кем он может быть, и голосуют, какой
  вариант станет загаданным (отгадывающий не видит голосов и выбора);
- отгадывающий спрашивает «да/нет» и в конце выбирает вариант из списка:
  угадал — +3 ему, не угадал или не успел — по +1 остальным.

Игра «Dota-крокодил» (режим mode="croc"):
- в игре 5 слов из колоды «Крокодила» (90 слов: герои, предметы, способности,
  крипы, объекты карты, руны, варды и механики, нейтральные артефакты и сценки);
- ведущие сменяются по кругу: ведущий видит слово и пишет подсказки в общую
  ленту (до 160 символов), остальные угадывают (до 60 символов); называть само
  слово и однокоренные в подсказках запрещено;
- первое верное совпадение (с учётом синонимов и вариантов написания) закрывает
  ход: угадавший получает +2, ведущий +1; если время вышло или слово пропустили —
  очков никому; после 5 слов побеждает тот, у кого больше очков за игру.

Темы «Шпиона» расходуются навсегда: выпавшая тема помечается использованной в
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

from crocodile import (
    CROCODILE_BY_ID,
    CROCODILE_WORDS,
    clue_violates,
    is_correct_guess,
    public_word,
)
from themes import THEMES

APP_NAME = "Кто шпион? Dota 2 edition"
VERSION = "2.6.0"

MIN_PLAYERS = 3
MAX_PLAYERS = 12
ROUND_CHOICES = (180, 300, 480)
DEFAULT_ROUND_SECONDS = 300
VOTING_SECONDS = 90
GUESS_SECONDS = 60
JUDGE_SECONDS = 60
GUESS_MAX_LEN = 60
SPY_FIRST_SPEAKER_WEIGHT = 0.75  # шпион может говорить первым, но чуть реже мирного

# Игры: «Кто шпион?», «Два факта и ложь», «Кто я?», «Dota-крокодил»
MODES = ("spy", "facts", "whoami", "croc")
MODE_LABELS = {
    "spy": "Кто шпион?",
    "facts": "Два факта и ложь",
    "whoami": "Кто я?",
    "croc": "Dota-крокодил",
}
FACT_WRITE_SECONDS = 180
FACT_GUESS_SECONDS = 45
FACT_REVEAL_SECONDS = 45
FACT_MAX_LEN = 120
FACT_COUNT = 3

# «Кто я?»: остальные предлагают варианты, голосуют, отгадывающий спрашивает «да/нет»
WHOAMI_SUBMIT_SECONDS = 90
WHOAMI_VOTE_SECONDS = 45
WHOAMI_GUESS_SECONDS = 180
WHOAMI_MAX_LEN = 40
WHOAMI_POINTS_GUESSER = 3
WHOAMI_POINTS_OTHERS = 1

# «Dota-крокодил»: ведущий рисует слово на доске (и может подсказать текстом),
# остальные угадывают
CROC_WORDS_PER_GAME = 5
CROC_CLUE_SECONDS = 90
CROC_REVEAL_SECONDS = 20
CROC_CLUE_MAX_LEN = 160
CROC_GUESS_MAX_LEN = 60
CROC_POINTS_GUESSER = 2
CROC_POINTS_EXPLAINER = 1
# Доска для рисования: координаты в логической системе 1000×640, точки — целые.
# Цвета 0..6 — кисти, 7 — ластик (стирает белым цветом фона доски).
CROC_DRAW_W = 1000
CROC_DRAW_H = 640
CROC_DRAW_COLORS = 8
CROC_DRAW_MIN_WIDTH = 2
CROC_DRAW_MAX_WIDTH = 32
CROC_DRAW_MAX_STROKES = 400
CROC_DRAW_MAX_POINTS = 6000  # всего пар координат на доске
CROC_DRAW_MAX_POINTS_PER_REQUEST = 600  # пар координат за один запрос

FACT_PHASES = ("facts_writing", "facts_guessing", "facts_reveal")
WHOAMI_PHASES = ("whoami_submit", "whoami_vote", "whoami_guess")
CROC_PHASES = ("croc_clue", "croc_reveal")
ACTIVE_PHASES = (
    ("playing", "voting", "spy_guess", "judging")
    + FACT_PHASES + WHOAMI_PHASES + CROC_PHASES
)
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
    mode: str = "spy"  # spy | facts | whoami
    # lobby | playing | voting | spy_guess | judging | result
    #       | facts_writing | facts_guessing | facts_reveal | result
    #       | whoami_submit | whoami_vote | whoami_guess | result
    phase: str = "lobby"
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
    # «Два факта и ложь»: автор -> {"claims": [3 строки], "lie": индекс лжи}
    facts: dict[str, dict[str, Any]] = field(default_factory=dict)
    facts_order: list[str] = field(default_factory=list)
    facts_index: int = 0
    # автор -> {кто угадывал: индекс выбранного утверждения}
    fact_guesses: dict[str, dict[str, int]] = field(default_factory=dict)
    facts_winner_id: str | None = None
    # «Кто я?»: отгадывающий, варианты (id = автор варианта), голоса, выбранный вариант, ответ
    whoami_guesser_id: str | None = None
    whoami_candidates: list[dict[str, str]] = field(default_factory=list)
    whoami_votes: dict[str, str] = field(default_factory=dict)
    whoami_identity_id: str | None = None
    whoami_identity_text: str | None = None
    whoami_guess: str | None = None
    whoami_guessed: bool | None = None
    whoami_timed_out: bool = False
    whoami_winner_id: str | None = None
    # «Dota-крокодил»: порядок ведущих, слова партии, текущее слово, лента и итоги
    croc_order: list[str] = field(default_factory=list)
    croc_word_ids: list[str] = field(default_factory=list)
    croc_index: int = 0
    croc_word: dict[str, Any] | None = None
    croc_explainer_id: str | None = None
    croc_explainer_name: str | None = None
    croc_feed: list[dict[str, Any]] = field(default_factory=list)
    croc_guessed_by_id: str | None = None
    croc_guessed_by_name: str | None = None
    croc_timed_out: bool = False
    croc_skipped: bool = False
    croc_winner_id: str | None = None
    croc_turn_log: list[dict[str, Any]] = field(default_factory=list)
    # Доска ведущего: штрихи {"id", "c", "w", "p"}, версия для синхронизации
    # и поколение (растёт при очистке/новом слове — старые запросы рисования отклоняются)
    croc_draw: list[dict[str, Any]] = field(default_factory=list)
    croc_draw_version: int = 0
    croc_draw_gen: int = 0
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
            if room.phase in ACTIVE_PHASES:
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

    def set_mode(self, code: Any, player_id: Any, token: Any, mode: Any) -> dict[str, Any]:
        """Хост выбирает игру в лобби: «Кто шпион?», «Два факта и ложь» или «Кто я?»."""
        with self._lock:
            now = self._now()
            room = self._get_room_locked(code)
            self._tick_locked(room, now)
            player = self._auth_locked(room, player_id, token)
            self._require_host(room, player)
            if room.phase != "lobby":
                raise GameError("Игру можно выбрать только в лобби.", 409, "conflict")
            if not isinstance(mode, str) or mode not in MODES:
                raise GameError("Неизвестная игра.", 400, "bad_request")
            if mode != room.mode:
                room.mode = mode
                room.round_number = 0
                for p in room.players:
                    p.score = 0
                room.notice = ""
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
            if room.mode == "facts":
                self._start_facts_locked(room, now)
                return self._serialize_locked(room, player.id, now)
            if room.mode == "whoami":
                self._start_whoami_locked(room, now)
                return self._serialize_locked(room, player.id, now)
            if room.mode == "croc":
                self._start_croc_locked(room, now)
                return self._serialize_locked(room, player.id, now)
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

    # ------------------------------------------------------------------ #
    #  «Два факта и ложь»                                                 #
    # ------------------------------------------------------------------ #

    def submit_facts(self, code: Any, player_id: Any, token: Any, claims: Any, lie: Any) -> dict[str, Any]:
        """Игрок присылает три утверждения о себе и номер того, которое является ложью."""
        with self._lock:
            now = self._now()
            room = self._get_room_locked(code)
            self._tick_locked(room, now)
            player = self._auth_locked(room, player_id, token)
            if room.phase != "facts_writing":
                raise GameError("Сейчас не время писать факты.", 409, "conflict")
            if player.id not in room.participants:
                raise GameError("Ты не участвуешь в этой игре.", 403, "forbidden")
            clean = self._norm_claims(claims)
            if isinstance(lie, bool) or not isinstance(lie, int) or not (0 <= lie < FACT_COUNT):
                raise GameError("Отметь, какое из трёх утверждений — ложь.", 400, "bad_request")
            room.facts[player.id] = {"claims": clean, "lie": lie}
            room.updated_at = now
            parts = self._facts_participants_locked(room)
            if parts and all(pid in room.facts for pid in parts):
                self._begin_facts_guessing_locked(room, now)
            return self._serialize_locked(room, player.id, now)

    def guess_lie(self, code: Any, player_id: Any, token: Any, index: Any) -> dict[str, Any]:
        """Участник (не автор) выбирает, какое из трёх утверждений автора — ложь."""
        with self._lock:
            now = self._now()
            room = self._get_room_locked(code)
            self._tick_locked(room, now)
            player = self._auth_locked(room, player_id, token)
            if room.phase != "facts_guessing":
                raise GameError("Сейчас не время угадывать ложь.", 409, "conflict")
            author_id = self._fact_author_id_locked(room)
            if author_id is None or author_id not in room.facts:
                raise GameError("Сейчас нечего угадывать.", 409, "conflict")
            if player.id == author_id:
                raise GameError("Свои факты не угадывают — это делают остальные.", 403, "forbidden")
            if player.id not in room.participants:
                raise GameError("Угадывать ложь могут только участники игры.", 403, "forbidden")
            if isinstance(index, bool) or not isinstance(index, int) or not (0 <= index < FACT_COUNT):
                raise GameError("Выбери одно из трёх утверждений.", 400, "bad_request")
            room.fact_guesses.setdefault(author_id, {})[player.id] = index
            room.updated_at = now
            self._maybe_reveal_fact_locked(room, now)
            return self._serialize_locked(room, player.id, now)

    def next_fact(self, code: Any, player_id: Any, token: Any) -> dict[str, Any]:
        """Хост открывает следующую карточку после разоблачения (или завершает игру)."""
        with self._lock:
            now = self._now()
            room = self._get_room_locked(code)
            self._tick_locked(room, now)
            player = self._auth_locked(room, player_id, token)
            self._require_host(room, player)
            if room.phase != "facts_reveal":
                raise GameError("Сейчас не время переходить к следующему факту.", 409, "conflict")
            self._advance_fact_locked(room, now)
            return self._serialize_locked(room, player.id, now)

    # ------------------------------------------------------------------ #
    #  «Кто я?»                                                           #
    # ------------------------------------------------------------------ #

    def submit_whoami_candidate(self, code: Any, player_id: Any, token: Any, text: Any) -> dict[str, Any]:
        """Участник (не отгадывающий) предлагает, кем может быть отгадывающий."""
        with self._lock:
            now = self._now()
            room = self._get_room_locked(code)
            self._tick_locked(room, now)
            player = self._auth_locked(room, player_id, token)
            if room.phase != "whoami_submit":
                raise GameError("Сейчас не время предлагать варианты.", 409, "conflict")
            if player.id == room.whoami_guesser_id:
                raise GameError("Ты отгадываешь — варианты предлагают остальные.", 403, "forbidden")
            if player.id not in room.participants:
                raise GameError("Ты не участвуешь в этой игре.", 403, "forbidden")
            clean = self._norm_whoami_candidate(text)
            key = self._whoami_key(clean)
            for cand in room.whoami_candidates:
                if cand["id"] != player.id and self._whoami_key(cand["text"]) == key:
                    raise GameError("Такой вариант уже предложили — придумай другой.", 400, "bad_request")
            for cand in room.whoami_candidates:
                if cand["id"] == player.id:
                    cand["text"] = clean
                    break
            else:
                room.whoami_candidates.append({"id": player.id, "text": clean})
            room.updated_at = now
            self._maybe_begin_whoami_vote_locked(room, now)
            return self._serialize_locked(room, player.id, now)

    def vote_whoami(self, code: Any, player_id: Any, token: Any, candidate_id: Any) -> dict[str, Any]:
        """Участник (не отгадывающий) голосует, какой вариант станет загаданным."""
        with self._lock:
            now = self._now()
            room = self._get_room_locked(code)
            self._tick_locked(room, now)
            player = self._auth_locked(room, player_id, token)
            if room.phase != "whoami_vote":
                raise GameError("Сейчас не время голосовать за вариант.", 409, "conflict")
            if player.id == room.whoami_guesser_id:
                raise GameError("Ты отгадываешь — вариант выбирают остальные.", 403, "forbidden")
            if player.id not in room.participants:
                raise GameError("Ты не участвуешь в этой игре.", 403, "forbidden")
            if not isinstance(candidate_id, str) or not any(
                c["id"] == candidate_id for c in room.whoami_candidates
            ):
                raise GameError("Такого варианта нет — выбери из списка.", 400, "bad_request")
            room.whoami_votes[player.id] = candidate_id
            room.updated_at = now
            self._maybe_resolve_whoami_vote_locked(room, now)
            return self._serialize_locked(room, player.id, now)

    def guess_whoami(self, code: Any, player_id: Any, token: Any, candidate_id: Any) -> dict[str, Any]:
        """Отгадывающий делает единственную попытку: выбирает, кем он является."""
        with self._lock:
            now = self._now()
            room = self._get_room_locked(code)
            self._tick_locked(room, now)
            player = self._auth_locked(room, player_id, token)
            if room.phase != "whoami_guess":
                raise GameError("Сейчас не время отгадывать.", 409, "conflict")
            if player.id != room.whoami_guesser_id:
                raise GameError("Отвечает только отгадывающий.", 403, "forbidden")
            if room.whoami_identity_text is None:
                raise GameError("Загаданный вариант ещё не выбран.", 409, "conflict")
            chosen = None
            if isinstance(candidate_id, str):
                chosen = next((c for c in room.whoami_candidates if c["id"] == candidate_id), None)
            if chosen is None:
                raise GameError("Выбери вариант из списка.", 400, "bad_request")
            room.whoami_guess = chosen["text"]
            self._finish_whoami_locked(
                room, now, guessed=chosen["id"] == room.whoami_identity_id, timed_out=False,
            )
            return self._serialize_locked(room, player.id, now)

    # ------------------------------------------------------------------ #
    #  «Dota-крокодил»                                                     #
    # ------------------------------------------------------------------ #

    def submit_croc_clue(self, code: Any, player_id: Any, token: Any, text: Any) -> dict[str, Any]:
        """Ведущий пишет подсказку к загаданному слову в общую ленту."""
        with self._lock:
            now = self._now()
            room = self._get_room_locked(code)
            self._tick_locked(room, now)
            player = self._auth_locked(room, player_id, token)
            if room.phase != "croc_clue":
                raise GameError("Сейчас не время подсказывать слово.", 409, "conflict")
            if player.id != room.croc_explainer_id:
                raise GameError("Слово объясняет только ведущий.", 403, "forbidden")
            clean = self._norm_croc_text(text, CROC_CLUE_MAX_LEN, "Напиши подсказку для слова.")
            word = room.croc_word or {}
            if clue_violates(word, clean):
                raise GameError(
                    "Нельзя называть загаданное слово или его однокоренные — объясни иначе.",
                    400, "word_in_clue",
                )
            self._push_croc_feed_locked(room, "clue", player.id, player.name, clean)
            room.updated_at = now
            return self._serialize_locked(room, player.id, now)

    def guess_croc(self, code: Any, player_id: Any, token: Any, guess: Any) -> dict[str, Any]:
        """Игрок (не ведущий) угадывает слово; первое верное совпадение закрывает ход."""
        with self._lock:
            now = self._now()
            room = self._get_room_locked(code)
            self._tick_locked(room, now)
            player = self._auth_locked(room, player_id, token)
            if room.phase != "croc_clue":
                raise GameError("Сейчас не время угадывать слово.", 409, "conflict")
            if player.id == room.croc_explainer_id:
                raise GameError("Ты объясняешь слово — угадывают остальные.", 403, "forbidden")
            if player.id not in room.participants:
                raise GameError("Ты не участвуешь в этой игре.", 403, "forbidden")
            clean = self._norm_croc_text(guess, CROC_GUESS_MAX_LEN, "Введи вариант ответа.")
            word = room.croc_word or {}
            if is_correct_guess(word, clean):
                self._push_croc_feed_locked(room, "correct", player.id, player.name, clean)
                self._reveal_croc_turn_locked(room, now, guessed_by=player)
            else:
                self._push_croc_feed_locked(room, "guess", player.id, player.name, clean)
                room.updated_at = now
            return self._serialize_locked(room, player.id, now)

    def skip_croc(self, code: Any, player_id: Any, token: Any) -> dict[str, Any]:
        """Ведущий или хост пропускает слово: ход закрывается без очков."""
        with self._lock:
            now = self._now()
            room = self._get_room_locked(code)
            self._tick_locked(room, now)
            player = self._auth_locked(room, player_id, token)
            if room.phase != "croc_clue":
                raise GameError("Сейчас не время пропускать слово.", 409, "conflict")
            if player.id != room.croc_explainer_id and player.id != room.host_id:
                raise GameError("Пропустить слово может ведущий или хост.", 403, "forbidden")
            self._reveal_croc_turn_locked(room, now, skipped=True)
            return self._serialize_locked(room, player.id, now)

    def next_croc(self, code: Any, player_id: Any, token: Any) -> dict[str, Any]:
        """Хост открывает следующее слово после разгадки (или завершает игру)."""
        with self._lock:
            now = self._now()
            room = self._get_room_locked(code)
            self._tick_locked(room, now)
            player = self._auth_locked(room, player_id, token)
            self._require_host(room, player)
            if room.phase != "croc_reveal":
                raise GameError("Сейчас не время переходить к следующему слову.", 409, "conflict")
            room.croc_index += 1
            self._begin_croc_turn_locked(room, now)
            return self._serialize_locked(room, player.id, now)

    def draw_croc(
        self, code: Any, player_id: Any, token: Any, stroke_id: Any, color: Any,
        width: Any, offset: Any, points: Any, gen: Any,
    ) -> dict[str, Any]:
        """Ведущий добавляет порцию точек к штриху на доске (новый штрих или продолжение).

        `offset` — сколько пар координат этого штриха уже было отправлено раньше:
        повторная отправка того же куска (например, после обрыва сети) безопасна.
        `gen` — поколение доски: после «Очистить» или смены слова старые запросы
        отклоняются, чтобы не вернуть на доску стёртое.
        """
        with self._lock:
            now = self._now()
            room = self._get_room_locked(code)
            self._tick_locked(room, now)
            player = self._auth_locked(room, player_id, token)
            if room.phase != "croc_clue":
                raise GameError("Сейчас не время рисовать.", 409, "conflict")
            if player.id != room.croc_explainer_id:
                raise GameError("Рисует только ведущий.", 403, "forbidden")
            g = self._norm_croc_int(gen, 0, 1_000_000, "Некорректное поколение доски.")
            if g != room.croc_draw_gen:
                raise GameError(
                    "Доска уже обновилась — начни штрих заново.", 409, "draw_conflict",
                )
            sid = self._norm_croc_int(stroke_id, 1, 1_000_000, "Некорректный номер штриха.")
            c = self._norm_croc_int(color, 0, CROC_DRAW_COLORS - 1, "Некорректный цвет кисти.")
            w = self._norm_croc_int(
                width, CROC_DRAW_MIN_WIDTH, CROC_DRAW_MAX_WIDTH, "Некорректная толщина кисти.",
            )
            off = self._norm_croc_int(offset, 0, CROC_DRAW_MAX_POINTS, "Некорректная позиция штриха.")
            pts = self._norm_croc_points(points)
            pairs = len(pts) // 2
            used = sum(len(s["p"]) // 2 for s in room.croc_draw)
            stroke = next((s for s in room.croc_draw if s["id"] == sid), None)
            if stroke is None:
                if off != 0:
                    raise GameError(
                        "Штрих не найден на доске — начни его заново.", 409, "draw_conflict",
                    )
                if len(room.croc_draw) >= CROC_DRAW_MAX_STROKES:
                    raise GameError(
                        "На доске слишком много штрихов — нажми «Очистить».", 409, "draw_full",
                    )
                if used + pairs > CROC_DRAW_MAX_POINTS:
                    raise GameError(
                        "Рисунок слишком большой — нажми «Очистить».", 409, "draw_full",
                    )
                room.croc_draw.append({"id": sid, "c": c, "w": w, "p": pts})
            else:
                if stroke["c"] != c or stroke["w"] != w:
                    raise GameError(
                        "Параметры кисти не совпадают с началом штриха.", 400, "bad_request",
                    )
                current = len(stroke["p"]) // 2
                if off < current:
                    if off + pairs <= current:
                        # повтор уже принятого куска — ничего не меняем
                        return self._serialize_locked(room, player.id, now)
                    raise GameError(
                        "Штрих на доске устарел — начни его заново.", 409, "draw_conflict",
                    )
                if off > current:
                    raise GameError(
                        "Штрих на доске устарел — начни его заново.", 409, "draw_conflict",
                    )
                if used + pairs > CROC_DRAW_MAX_POINTS:
                    raise GameError(
                        "Рисунок слишком большой — нажми «Очистить».", 409, "draw_full",
                    )
                stroke["p"].extend(pts)
            room.croc_draw_version += 1
            room.updated_at = now
            return self._serialize_locked(room, player.id, now)

    def clear_croc_draw(self, code: Any, player_id: Any, token: Any) -> dict[str, Any]:
        """Ведущий очищает доску целиком."""
        with self._lock:
            now = self._now()
            room = self._get_room_locked(code)
            self._tick_locked(room, now)
            player = self._auth_locked(room, player_id, token)
            if room.phase != "croc_clue":
                raise GameError("Сейчас не время рисовать.", 409, "conflict")
            if player.id != room.croc_explainer_id:
                raise GameError("Рисует только ведущий.", 403, "forbidden")
            room.croc_draw = []
            room.croc_draw_version += 1
            room.croc_draw_gen += 1
            room.updated_at = now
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
            active = room.phase in ACTIVE_PHASES
            was_facts = room.phase in FACT_PHASES
            was_whoami = room.phase in WHOAMI_PHASES
            was_croc = room.phase in CROC_PHASES
            was_spy = (
                pid == room.spy_id
                if active and not was_facts and not was_whoami and not was_croc
                else False
            )
            was_participant = pid in room.participants
            was_current_fact_author = was_facts and self._fact_author_id_locked(room) == pid
            was_croc_explainer = was_croc and room.croc_explainer_id == pid

            # Убираем игрока из списков и голосов
            room.players = [p for p in room.players if p.id != pid]
            room.votes = {v: t for v, t in room.votes.items() if v != pid and t != pid}
            room.judge_votes = {v: c for v, c in room.judge_votes.items() if v != pid}
            room.whoami_votes = {
                v: t for v, t in room.whoami_votes.items() if v != pid and t != pid
            }
            room.whoami_candidates = [c for c in room.whoami_candidates if c["id"] != pid]
            if pid in room.order:
                idx = room.order.index(pid)
                room.order.remove(pid)
                if idx < room.turn_index:
                    room.turn_index -= 1
                if room.order:
                    room.turn_index %= len(room.order)
            if pid in room.participants:
                room.participants.remove(pid)
            if pid in room.croc_order:
                room.croc_order.remove(pid)
            room.facts.pop(pid, None)
            room.fact_guesses.pop(pid, None)
            for author_guesses in room.fact_guesses.values():
                author_guesses.pop(pid, None)
            if pid in room.facts_order:
                fidx = room.facts_order.index(pid)
                room.facts_order.remove(pid)
                if fidx < room.facts_index:
                    room.facts_index -= 1
            if not room.players:
                self._rooms.pop(room.code, None)
                return {"left": True, "closed": True}
            if room.host_id == pid:
                room.host_id = room.players[0].id

            if active and was_croc:
                self._croc_leave_locked(room, was_croc_explainer, now)
            elif active and was_whoami:
                self._whoami_leave_locked(room, pid, now)
            elif active and was_facts:
                if len(room.players) < MIN_PLAYERS:
                    self._clear_round_locked(room)
                    room.phase = "lobby"
                    room.notice = f"Игра отменена: игроков осталось меньше {MIN_PLAYERS}."
                elif room.phase == "facts_writing":
                    parts = self._facts_participants_locked(room)
                    if parts and all(x in room.facts for x in parts):
                        self._begin_facts_guessing_locked(room, now)
                elif room.phase == "facts_guessing":
                    if was_current_fact_author or self._fact_author_id_locked(room) not in room.facts:
                        self._start_fact_turn_locked(room, room.facts_index, now)
                    else:
                        self._maybe_reveal_fact_locked(room, now)
                elif room.phase == "facts_reveal" and was_current_fact_author:
                    # автор выбыл уже на разоблачении: его слот в facts_order указывает на следующего
                    self._start_fact_turn_locked(room, room.facts_index, now)
            elif active:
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
        room.facts = {}
        room.facts_order = []
        room.facts_index = 0
        room.fact_guesses = {}
        room.facts_winner_id = None
        room.whoami_guesser_id = None
        room.whoami_candidates = []
        room.whoami_votes = {}
        room.whoami_identity_id = None
        room.whoami_identity_text = None
        room.whoami_guess = None
        room.whoami_guessed = None
        room.whoami_timed_out = False
        room.whoami_winner_id = None
        room.croc_order = []
        room.croc_word_ids = []
        room.croc_index = 0
        room.croc_word = None
        room.croc_explainer_id = None
        room.croc_explainer_name = None
        room.croc_feed = []
        room.croc_guessed_by_id = None
        room.croc_guessed_by_name = None
        room.croc_timed_out = False
        room.croc_skipped = False
        room.croc_winner_id = None
        room.croc_turn_log = []
        room.croc_draw = []
        room.croc_draw_version = 0
        room.croc_draw_gen = 0

    # ------------------------------------------------------------------ #
    #  «Два факта и ложь»: внутренние помощники                           #
    # ------------------------------------------------------------------ #

    @staticmethod
    def _plural_points(n: int) -> str:
        n = abs(n) % 100
        if 11 <= n <= 14:
            return "очков"
        n %= 10
        if n == 1:
            return "очко"
        if 2 <= n <= 4:
            return "очка"
        return "очков"

    @staticmethod
    def _plural_points_dative(n: int) -> str:
        """Форма слова «очко» после «по»: по 1 очку, по 2 очка, по 5 очков."""
        m = abs(n) % 100
        if 11 <= m <= 14:
            return "очков"
        m %= 10
        if m == 1:
            return "очку"
        if 2 <= m <= 4:
            return "очка"
        return "очков"

    @staticmethod
    def _norm_claims(claims: Any) -> list[str]:
        if not isinstance(claims, list) or len(claims) != FACT_COUNT:
            raise GameError("Нужно ровно три утверждения.", 400, "bad_request")
        out: list[str] = []
        for raw in claims:
            if not isinstance(raw, str):
                raise GameError("Каждое утверждение должно быть текстом.", 400, "bad_request")
            text = " ".join(raw.split())
            if not text:
                raise GameError("Заполни все три утверждения.", 400, "bad_request")
            if len(text) > FACT_MAX_LEN:
                raise GameError(
                    f"Утверждение слишком длинное — максимум {FACT_MAX_LEN} символов.",
                    400, "bad_request",
                )
            out.append(text)
        if len({c.casefold() for c in out}) != FACT_COUNT:
            raise GameError("Все три утверждения должны отличаться.", 400, "bad_request")
        return out

    @staticmethod
    def _facts_participants_locked(room: Room) -> list[str]:
        return [pid for pid in room.participants if room.player(pid) is not None]

    def _fact_author_id_locked(self, room: Room) -> str | None:
        if 0 <= room.facts_index < len(room.facts_order):
            return room.facts_order[room.facts_index]
        return None

    def _fact_guessers_locked(self, room: Room, author_id: str) -> list[str]:
        """Все участники игры, кроме автора текущей карточки."""
        return [
            p.id for p in room.players
            if p.id != author_id and p.id in room.participants
        ]

    def _valid_fact_index_locked(self, room: Room, start: int) -> int | None:
        i = max(0, start)
        while i < len(room.facts_order):
            aid = room.facts_order[i]
            if room.player(aid) is not None and aid in room.facts:
                return i
            i += 1
        return None

    def _start_facts_locked(self, room: Room, now: float) -> None:
        self._clear_round_locked(room)
        room.round_number += 1
        room.notice = ""
        room.participants = [p.id for p in room.players]
        room.phase = "facts_writing"
        room.started_at = now
        room.phase_started_at = now
        room.updated_at = now

    def _begin_facts_guessing_locked(self, room: Room, now: float) -> None:
        order = [pid for pid in self._facts_participants_locked(room) if pid in room.facts]
        self._rng.shuffle(order)
        room.facts_order = order
        room.facts_index = 0
        room.fact_guesses = {pid: {} for pid in order}
        if not order:
            room.phase = "result"
            room.winner = "draw"
            room.facts_winner_id = None
            room.result_reason = "Никто не успел написать факты — игра без результата."
            room.updated_at = now
            return
        self._start_fact_turn_locked(room, 0, now)

    def _start_fact_turn_locked(self, room: Room, start: int, now: float) -> None:
        idx = self._valid_fact_index_locked(room, start)
        if idx is None:
            self._finish_facts_game_locked(room, now)
            return
        room.facts_index = idx
        room.phase = "facts_guessing"
        room.phase_started_at = now
        room.updated_at = now

    def _advance_fact_locked(self, room: Room, now: float) -> None:
        self._start_fact_turn_locked(room, room.facts_index + 1, now)

    def _maybe_reveal_fact_locked(self, room: Room, now: float, timed_out: bool = False) -> None:
        if room.phase != "facts_guessing":
            return
        author_id = self._fact_author_id_locked(room)
        if author_id is None or author_id not in room.facts or room.player(author_id) is None:
            self._start_fact_turn_locked(room, room.facts_index, now)
            return
        guessers = self._fact_guessers_locked(room, author_id)
        guesses = room.fact_guesses.get(author_id, {})
        if timed_out or all(gid in guesses for gid in guessers):
            self._reveal_fact_locked(room, now)

    def _reveal_fact_locked(self, room: Room, now: float) -> None:
        author_id = self._fact_author_id_locked(room)
        if author_id is None or author_id not in room.facts:
            self._advance_fact_locked(room, now)
            return
        fact = room.facts[author_id]
        lie = fact["lie"]
        guessers = self._fact_guessers_locked(room, author_id)
        raw = room.fact_guesses.get(author_id, {})
        guesses = {
            gid: raw[gid] for gid in guessers
            if gid in raw and isinstance(raw[gid], int) and 0 <= raw[gid] < FACT_COUNT
        }
        room.fact_guesses[author_id] = guesses
        points: dict[str, int] = {}
        for gid, idx in guesses.items():
            if idx == lie:
                points[gid] = points.get(gid, 0) + 1
            else:
                points[author_id] = points.get(author_id, 0) + 1
        for pid, pts in points.items():
            p = room.player(pid)
            if p is not None and pts:
                p.score += pts
                room.round_points[pid] = room.round_points.get(pid, 0) + pts
        room.phase = "facts_reveal"
        room.phase_started_at = now
        room.updated_at = now

    def _finish_facts_game_locked(self, room: Room, now: float) -> None:
        room.phase = "result"
        room.phase_started_at = 0.0
        parts = self._facts_participants_locked(room)
        game_points = {pid: room.round_points.get(pid, 0) for pid in parts}
        best = max(game_points.values()) if game_points else 0
        leaders = [pid for pid in parts if game_points.get(pid, 0) == best and best > 0]
        if not leaders:
            room.facts_winner_id = None
            room.winner = "draw"
            room.result_reason = "Никто не набрал очков — ничья!"
        elif len(leaders) == 1:
            room.facts_winner_id = leaders[0]
            room.winner = leaders[0]
            name = self._player_name(room, leaders[0])
            room.result_reason = f"Победил {name}: {best} {self._plural_points(best)} за игру!"
        else:
            room.facts_winner_id = None
            room.winner = "draw"
            names = ", ".join(self._player_name(room, pid) for pid in leaders)
            room.result_reason = (
                f"Ничья: {names} — по {best} {self._plural_points(best)} за игру!"
            )
        room.updated_at = now

    def _facts_writing_timeout_locked(self, room: Room, now: float) -> None:
        parts = self._facts_participants_locked(room)
        if any(pid in room.facts for pid in parts):
            self._begin_facts_guessing_locked(room, now)
            return
        room.phase = "result"
        room.winner = "draw"
        room.facts_winner_id = None
        room.result_reason = "Никто не успел написать факты — игра без результата."
        room.updated_at = now

    # ------------------------------------------------------------------ #
    #  «Кто я?»: внутренние помощники                                     #
    # ------------------------------------------------------------------ #

    @staticmethod
    def _whoami_key(text: str) -> str:
        """Ключ сравнения вариантов: без регистра, лишних пробелов и разницы ё/е."""
        return " ".join(text.casefold().replace("ё", "е").split())

    @staticmethod
    def _norm_whoami_candidate(raw: Any) -> str:
        if not isinstance(raw, str):
            raise GameError("Напиши вариант, кем может быть отгадывающий.", 400, "bad_request")
        clean = "".join(ch for ch in raw if ch.isprintable())
        text = " ".join(clean.split())
        if not text:
            raise GameError("Напиши вариант, кем может быть отгадывающий.", 400, "bad_request")
        if len(text) > WHOAMI_MAX_LEN:
            raise GameError(
                f"Слишком длинный вариант — максимум {WHOAMI_MAX_LEN} символов.", 400, "bad_request",
            )
        return text

    @staticmethod
    def _whoami_suggesters_locked(room: Room) -> list[str]:
        """Участники, кроме отгадывающего: они предлагают варианты и голосуют."""
        return [
            pid for pid in room.participants
            if pid != room.whoami_guesser_id and room.player(pid) is not None
        ]

    def _whoami_votes_pub_locked(self, room: Room) -> list[dict[str, str]]:
        names = {p.id: p.name for p in room.players}
        by_id = {c["id"]: c["text"] for c in room.whoami_candidates}
        out: list[dict[str, str]] = []
        for vid, cid in room.whoami_votes.items():
            if vid in names and cid in by_id:
                out.append({
                    "voter_id": vid, "voter_name": names[vid],
                    "candidate_id": cid, "candidate_text": by_id[cid],
                })
        return out

    def _start_whoami_locked(self, room: Room, now: float) -> None:
        self._clear_round_locked(room)
        room.round_number += 1
        room.notice = ""
        room.participants = [p.id for p in room.players]
        guesser = self._rng.choice(room.players)
        room.whoami_guesser_id = guesser.id
        room.phase = "whoami_submit"
        room.started_at = now
        room.phase_started_at = now
        room.updated_at = now

    def _maybe_begin_whoami_vote_locked(self, room: Room, now: float) -> None:
        if room.phase != "whoami_submit":
            return
        ids = {c["id"] for c in room.whoami_candidates}
        suggesters = self._whoami_suggesters_locked(room)
        if suggesters and all(pid in ids for pid in suggesters):
            self._begin_whoami_vote_locked(room, now)

    def _begin_whoami_vote_locked(self, room: Room, now: float) -> None:
        cands = room.whoami_candidates
        if not cands:
            self._finish_whoami_locked(
                room, now, guessed=None, timed_out=False,
                draw_reason="Никто не предложил варианты — игра без результата.",
            )
            return
        if len(cands) == 1:
            # выбирать не из чего — единственный вариант сразу становится загаданным
            self._choose_whoami_identity_locked(room, cands[0], now)
            return
        room.phase = "whoami_vote"
        room.phase_started_at = now
        room.whoami_votes = {}
        room.updated_at = now

    def _choose_whoami_identity_locked(self, room: Room, candidate: dict[str, str], now: float) -> None:
        room.whoami_identity_id = candidate["id"]
        room.whoami_identity_text = candidate["text"]
        room.phase = "whoami_guess"
        room.phase_started_at = now
        room.updated_at = now

    def _maybe_resolve_whoami_vote_locked(self, room: Room, now: float) -> None:
        if room.phase != "whoami_vote":
            return
        suggesters = self._whoami_suggesters_locked(room)
        cand_ids = {c["id"] for c in room.whoami_candidates}
        if not suggesters or all(room.whoami_votes.get(pid) in cand_ids for pid in suggesters):
            self._resolve_whoami_vote_locked(room, now)

    def _resolve_whoami_vote_locked(self, room: Room, now: float) -> None:
        if room.phase != "whoami_vote":
            return
        cands = room.whoami_candidates
        if not cands:
            self._finish_whoami_locked(
                room, now, guessed=None, timed_out=False,
                draw_reason="Никто не предложил варианты — игра без результата.",
            )
            return
        voters = set(self._whoami_suggesters_locked(room))
        counts = {c["id"]: 0 for c in cands}
        for vid, cid in room.whoami_votes.items():
            if vid in voters and cid in counts:
                counts[cid] += 1
        best = max(counts.values())
        leaders = [c for c in cands if counts[c["id"]] == best]
        # при равенстве голосов (или если никто не голосовал) вариант выбирается случайно
        winner = leaders[0] if len(leaders) == 1 else self._rng.choice(leaders)
        self._choose_whoami_identity_locked(room, winner, now)

    def _whoami_submit_timeout_locked(self, room: Room, now: float) -> None:
        self._begin_whoami_vote_locked(room, now)

    def _finish_whoami_locked(
        self, room: Room, now: float, *, guessed: bool | None,
        timed_out: bool = False, draw_reason: str | None = None,
    ) -> None:
        room.phase = "result"
        room.phase_started_at = 0.0
        room.whoami_guessed = guessed
        room.whoami_timed_out = bool(timed_out)
        if draw_reason is not None:
            room.winner = "draw"
            room.whoami_winner_id = None
            room.result_reason = draw_reason
            room.updated_at = now
            return
        parts = [pid for pid in room.participants if room.player(pid) is not None]
        points: dict[str, int] = {}
        if guessed:
            if room.whoami_guesser_id in parts:
                points[room.whoami_guesser_id] = WHOAMI_POINTS_GUESSER
        else:
            for pid in parts:
                if pid != room.whoami_guesser_id:
                    points[pid] = WHOAMI_POINTS_OTHERS
        for pid, pts in points.items():
            p = room.player(pid)
            if p is not None and pts:
                p.score += pts
                room.round_points[pid] = room.round_points.get(pid, 0) + pts
        game_points = {pid: room.round_points.get(pid, 0) for pid in parts}
        best = max(game_points.values()) if game_points else 0
        leaders = [pid for pid in parts if game_points.get(pid, 0) == best and best > 0]
        if not leaders:
            room.whoami_winner_id = None
            room.winner = "draw"
            room.result_reason = "Никто не набрал очков — ничья!"
        elif len(leaders) == 1:
            room.whoami_winner_id = leaders[0]
            room.winner = leaders[0]
            name = self._player_name(room, leaders[0])
            room.result_reason = f"Победил {name}: {best} {self._plural_points(best)} за игру!"
        else:
            room.whoami_winner_id = None
            room.winner = "draw"
            names = ", ".join(self._player_name(room, pid) for pid in leaders)
            room.result_reason = f"Ничья: {names} — по {best} {self._plural_points_dative(best)} за игру!"
        room.updated_at = now

    def _whoami_leave_locked(self, room: Room, leaver_id: str, now: float) -> None:
        """Выход игрока во время игры «Кто я?» (игрок уже удалён из комнаты)."""
        if leaver_id == room.whoami_guesser_id:
            # без отгадывающего игра теряет смысл — возвращаемся в лобби без очков
            self._clear_round_locked(room)
            room.phase = "lobby"
            room.notice = "Игра отменена: отгадывающий вышел из комнаты."
            room.updated_at = now
            return
        if len(room.players) < MIN_PLAYERS:
            self._clear_round_locked(room)
            room.phase = "lobby"
            room.notice = f"Игра отменена: игроков осталось меньше {MIN_PLAYERS}."
            room.updated_at = now
            return
        if room.phase == "whoami_submit":
            self._maybe_begin_whoami_vote_locked(room, now)
        elif room.phase == "whoami_vote":
            self._maybe_resolve_whoami_vote_locked(room, now)
        room.updated_at = now

    # ------------------------------------------------------------------ #
    #  «Dota-крокодил»: внутренние помощники                              #
    # ------------------------------------------------------------------ #

    @staticmethod
    def _norm_croc_text(raw: Any, max_len: int, empty_msg: str) -> str:
        if not isinstance(raw, str):
            raise GameError(empty_msg, 400, "bad_request")
        spaced = raw.replace("\r", " ").replace("\n", " ").replace("\t", " ")
        clean = "".join(ch for ch in spaced if ch.isprintable())
        text = " ".join(clean.split())
        if not text:
            raise GameError(empty_msg, 400, "bad_request")
        if len(text) > max_len:
            raise GameError(
                f"Слишком длинный текст — максимум {max_len} символов.", 400, "bad_request",
            )
        return text

    @staticmethod
    def _norm_croc_int(raw: Any, lo: int, hi: int, msg: str) -> int:
        if isinstance(raw, bool) or not isinstance(raw, int) or raw < lo or raw > hi:
            raise GameError(msg, 400, "bad_request")
        return raw

    @staticmethod
    def _norm_croc_points(raw: Any) -> list[int]:
        if not isinstance(raw, list) or len(raw) < 2 or len(raw) % 2 != 0:
            raise GameError("Некорректные точки штриха.", 400, "bad_request")
        if len(raw) // 2 > CROC_DRAW_MAX_POINTS_PER_REQUEST:
            raise GameError("Слишком длинный штрих за раз.", 400, "bad_request")
        out: list[int] = []
        for i, v in enumerate(raw):
            if isinstance(v, bool) or not isinstance(v, int):
                raise GameError("Координаты штриха должны быть целыми числами.", 400, "bad_request")
            limit = CROC_DRAW_W if i % 2 == 0 else CROC_DRAW_H
            if v < 0 or v > limit:
                raise GameError("Точка рисунка вне доски.", 400, "bad_request")
            out.append(v)
        return out

    @staticmethod
    def _push_croc_feed_locked(
        room: Room, kind: str, author_id: str | None,
        author_name: str | None, text: str,
    ) -> None:
        room.croc_feed.append({
            "id": len(room.croc_feed) + 1,
            "kind": kind,
            "author_id": author_id,
            "author_name": author_name or "—",
            "text": text,
        })

    def _start_croc_locked(self, room: Room, now: float) -> None:
        self._clear_round_locked(room)
        room.round_number += 1
        room.notice = ""
        room.participants = [p.id for p in room.players]
        pool = list(CROCODILE_WORDS)
        picked: list[dict[str, Any]] = []
        for _ in range(min(CROC_WORDS_PER_GAME, len(pool))):
            word = self._rng.choice(pool)
            picked.append(word)
            pool = [w for w in pool if w["id"] != word["id"]]
        room.croc_word_ids = [str(w["id"]) for w in picked]
        order = [p.id for p in room.players]
        self._rng.shuffle(order)
        room.croc_order = order
        room.croc_index = 0
        room.started_at = now
        room.updated_at = now
        self._begin_croc_turn_locked(room, now)

    def _begin_croc_turn_locked(self, room: Room, now: float) -> None:
        if room.croc_index >= len(room.croc_word_ids):
            self._finish_croc_game_locked(room, now)
            return
        order = [pid for pid in room.croc_order if room.player(pid) is not None]
        if not order:
            order = [p.id for p in room.players]
            room.croc_order = order
        explainer_id = order[room.croc_index % len(order)] if order else None
        explainer = room.player(explainer_id)
        word = CROCODILE_BY_ID.get(room.croc_word_ids[room.croc_index])
        if explainer is None or word is None:
            self._finish_croc_game_locked(room, now)
            return
        room.croc_word = word
        room.croc_explainer_id = explainer_id
        room.croc_explainer_name = explainer.name
        room.croc_feed = []
        room.croc_guessed_by_id = None
        room.croc_guessed_by_name = None
        room.croc_timed_out = False
        room.croc_skipped = False
        room.croc_draw = []
        room.croc_draw_version += 1
        room.croc_draw_gen += 1
        room.phase = "croc_clue"
        room.phase_started_at = now
        room.updated_at = now

    def _reveal_croc_turn_locked(
        self, room: Room, now: float, *, guessed_by: Player | None = None,
        timed_out: bool = False, skipped: bool = False,
    ) -> None:
        if room.phase != "croc_clue":
            return
        room.croc_timed_out = bool(timed_out)
        room.croc_skipped = bool(skipped)
        room.croc_guessed_by_id = guessed_by.id if guessed_by else None
        room.croc_guessed_by_name = guessed_by.name if guessed_by else None
        explainer_id = room.croc_explainer_id
        explainer_name = room.croc_explainer_name or self._player_name(room, explainer_id)
        points: dict[str, int] = {}
        if guessed_by is not None:
            guesser = room.player(guessed_by.id)
            explainer = room.player(explainer_id)
            if guesser is not None:
                points[guesser.id] = CROC_POINTS_GUESSER
            if explainer is not None and explainer.id != guessed_by.id:
                points[explainer.id] = CROC_POINTS_EXPLAINER
            for pid, pts in points.items():
                p = room.player(pid)
                if p is not None and pts:
                    p.score += pts
                    room.round_points[pid] = room.round_points.get(pid, 0) + pts
        word = room.croc_word or {}
        room.croc_turn_log.append({
            "word_id": str(word.get("id", "")),
            "word_name": str(word.get("name", "")),
            "category_label": str(word.get("category_label", "")),
            "difficulty_label": str(word.get("difficulty_label", "")),
            "explainer_id": explainer_id,
            "explainer_name": explainer_name,
            "guessed_by_id": guessed_by.id if guessed_by else None,
            "guessed_by_name": guessed_by.name if guessed_by else None,
            "timed_out": bool(timed_out),
            "skipped": bool(skipped),
            "points": dict(points),
        })
        room.phase = "croc_reveal"
        room.phase_started_at = now
        room.updated_at = now

    def _croc_leave_locked(self, room: Room, was_explainer: bool, now: float) -> None:
        """Выход игрока во время «Dota-крокодила» (игрок уже удалён из комнаты)."""
        if len(room.players) < MIN_PLAYERS:
            self._clear_round_locked(room)
            room.phase = "lobby"
            room.notice = f"Игра отменена: игроков осталось меньше {MIN_PLAYERS}."
            room.updated_at = now
            return
        if room.phase == "croc_clue" and was_explainer:
            # ведущий вышел — слово раскрываем без очков, чтобы партия шла дальше
            self._reveal_croc_turn_locked(room, now, skipped=True)
        room.updated_at = now

    def _finish_croc_game_locked(self, room: Room, now: float) -> None:
        room.phase = "result"
        room.phase_started_at = 0.0
        parts = [pid for pid in room.participants if room.player(pid) is not None]
        if not parts:
            parts = [p.id for p in room.players]
        game_points = {pid: room.round_points.get(pid, 0) for pid in parts}
        best = max(game_points.values()) if game_points else 0
        leaders = [pid for pid in parts if game_points.get(pid, 0) == best and best > 0]
        if not leaders:
            room.croc_winner_id = None
            room.winner = "draw"
            room.result_reason = "Никто не набрал очков — ничья!"
        elif len(leaders) == 1:
            room.croc_winner_id = leaders[0]
            room.winner = leaders[0]
            name = self._player_name(room, leaders[0])
            room.result_reason = (
                f"Победил {name}: {best} {self._plural_points(best)} за игру!"
            )
        else:
            room.croc_winner_id = None
            room.winner = "draw"
            names = ", ".join(self._player_name(room, pid) for pid in leaders)
            room.result_reason = (
                f"Ничья: {names} — по {best} {self._plural_points_dative(best)} за игру!"
            )
        room.updated_at = now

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
        elif room.phase == "facts_writing":
            if now - room.phase_started_at >= FACT_WRITE_SECONDS:
                self._facts_writing_timeout_locked(room, now)
        elif room.phase == "facts_guessing":
            if now - room.phase_started_at >= FACT_GUESS_SECONDS:
                self._maybe_reveal_fact_locked(room, now, timed_out=True)
        elif room.phase == "facts_reveal":
            if now - room.phase_started_at >= FACT_REVEAL_SECONDS:
                self._advance_fact_locked(room, now)
        elif room.phase == "whoami_submit":
            if now - room.phase_started_at >= WHOAMI_SUBMIT_SECONDS:
                self._whoami_submit_timeout_locked(room, now)
        elif room.phase == "whoami_vote":
            if now - room.phase_started_at >= WHOAMI_VOTE_SECONDS:
                self._resolve_whoami_vote_locked(room, now)
        elif room.phase == "whoami_guess":
            if now - room.phase_started_at >= WHOAMI_GUESS_SECONDS:
                self._finish_whoami_locked(room, now, guessed=False, timed_out=True)
        elif room.phase == "croc_clue":
            if now - room.phase_started_at >= CROC_CLUE_SECONDS:
                self._reveal_croc_turn_locked(room, now, timed_out=True)
        elif room.phase == "croc_reveal":
            if now - room.phase_started_at >= CROC_REVEAL_SECONDS:
                room.croc_index += 1
                self._begin_croc_turn_locked(room, now)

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
        elif phase == "facts_writing":
            remaining_ms = int(max(0.0, FACT_WRITE_SECONDS - (now - room.phase_started_at)) * 1000)
        elif phase == "facts_guessing":
            remaining_ms = int(max(0.0, FACT_GUESS_SECONDS - (now - room.phase_started_at)) * 1000)
        elif phase == "facts_reveal":
            remaining_ms = int(max(0.0, FACT_REVEAL_SECONDS - (now - room.phase_started_at)) * 1000)
        elif phase == "whoami_submit":
            remaining_ms = int(max(0.0, WHOAMI_SUBMIT_SECONDS - (now - room.phase_started_at)) * 1000)
        elif phase == "whoami_vote":
            remaining_ms = int(max(0.0, WHOAMI_VOTE_SECONDS - (now - room.phase_started_at)) * 1000)
        elif phase == "whoami_guess":
            remaining_ms = int(max(0.0, WHOAMI_GUESS_SECONDS - (now - room.phase_started_at)) * 1000)
        elif phase == "croc_clue":
            remaining_ms = int(max(0.0, CROC_CLUE_SECONDS - (now - room.phase_started_at)) * 1000)
        elif phase == "croc_reveal":
            remaining_ms = int(max(0.0, CROC_REVEAL_SECONDS - (now - room.phase_started_at)) * 1000)

        out: dict[str, Any] = {
            "code": room.code,
            "mode": room.mode,
            "mode_label": MODE_LABELS.get(room.mode, ""),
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
            "facts_total": 0,
            "facts_submitted_ids": [],
            "facts_submitted_count": 0,
            "fact_constraints": {"write_seconds": FACT_WRITE_SECONDS, "guess_seconds": FACT_GUESS_SECONDS,
                                 "reveal_seconds": FACT_REVEAL_SECONDS, "max_len": FACT_MAX_LEN,
                                 "count": FACT_COUNT},
            "fact_author_id": None,
            "fact_author_name": None,
            "fact_claims": [],
            "fact_lie": None,
            "fact_number": 0,
            "fact_authors_total": 0,
            "fact_total": 0,
            "fact_guessed_ids": [],
            "fact_guessed_count": 0,
            "fact_guesses": [],
            "fact_turn_points": [],
            "facts_winner_id": None,
            "facts_summary": [],
            "whoami_guesser_id": None,
            "whoami_guesser_name": None,
            "whoami_candidates": [],
            "whoami_submitted_ids": [],
            "whoami_submitted_count": 0,
            "whoami_suggesters_total": 0,
            "whoami_voted_ids": [],
            "whoami_voted_count": 0,
            "whoami_identity_text": None,
            "whoami_guess": None,
            "whoami_guessed": None,
            "whoami_timed_out": False,
            "whoami_winner_id": None,
            "whoami_votes": [],
            "whoami_constraints": {
                "submit_seconds": WHOAMI_SUBMIT_SECONDS, "vote_seconds": WHOAMI_VOTE_SECONDS,
                "guess_seconds": WHOAMI_GUESS_SECONDS, "max_len": WHOAMI_MAX_LEN,
                "points_guesser": WHOAMI_POINTS_GUESSER, "points_others": WHOAMI_POINTS_OTHERS,
            },
            "croc_total": 0,
            "croc_turn": 0,
            "croc_explainer_id": None,
            "croc_explainer_name": None,
            "croc_word": None,
            "croc_feed": [],
            "croc_guessed_by_id": None,
            "croc_guessed_by_name": None,
            "croc_timed_out": False,
            "croc_skipped": False,
            "croc_winner_id": None,
            "croc_summary": [],
            "croc_draw": [],
            "croc_draw_version": 0,
            "croc_draw_gen": 0,
            "croc_constraints": {
                "words_per_game": CROC_WORDS_PER_GAME, "clue_seconds": CROC_CLUE_SECONDS,
                "reveal_seconds": CROC_REVEAL_SECONDS, "clue_max_len": CROC_CLUE_MAX_LEN,
                "guess_max_len": CROC_GUESS_MAX_LEN, "points_guesser": CROC_POINTS_GUESSER,
                "points_explainer": CROC_POINTS_EXPLAINER,
                "draw_w": CROC_DRAW_W, "draw_h": CROC_DRAW_H,
                "draw_colors": CROC_DRAW_COLORS,
                "draw_min_width": CROC_DRAW_MIN_WIDTH, "draw_max_width": CROC_DRAW_MAX_WIDTH,
                "draw_max_strokes": CROC_DRAW_MAX_STROKES,
                "draw_max_points": CROC_DRAW_MAX_POINTS,
                "draw_max_points_per_request": CROC_DRAW_MAX_POINTS_PER_REQUEST,
            },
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
            "facts": None,
            "fact_guess": None,
            "fact_lie": None,
            "is_whoami_guesser": None,
            "whoami_candidate": None,
            "whoami_vote": None,
            "is_croc_explainer": None,
            "croc_word": None,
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
        elif phase == "facts_writing":
            parts = self._facts_participants_locked(room)
            out["facts_total"] = len(parts)
            out["facts_submitted_ids"] = [pid for pid in parts if pid in room.facts]
            out["facts_submitted_count"] = len(out["facts_submitted_ids"])
            if viewer and viewer.id in room.facts:
                mine = room.facts[viewer.id]
                you["facts"] = {"claims": list(mine["claims"]), "lie": mine["lie"]}
        elif phase in ("facts_guessing", "facts_reveal"):
            author_id = self._fact_author_id_locked(room)
            fact = room.facts.get(author_id) if author_id else None
            if author_id and fact:
                out["fact_author_id"] = author_id
                out["fact_author_name"] = self._player_name(room, author_id)
                out["fact_claims"] = list(fact["claims"])
                out["fact_number"] = room.facts_index + 1
                out["fact_authors_total"] = len(room.facts_order)
                guessers = self._fact_guessers_locked(room, author_id)
                raw = room.fact_guesses.get(author_id, {})
                out["fact_total"] = len(guessers)
                out["fact_guessed_ids"] = [gid for gid in guessers if gid in raw]
                out["fact_guessed_count"] = len(out["fact_guessed_ids"])
                if viewer and viewer.id == author_id:
                    you["fact_lie"] = fact["lie"]
                if viewer and viewer.id in guessers:
                    you["fact_guess"] = raw.get(viewer.id)
                if phase == "facts_reveal":
                    out["fact_lie"] = fact["lie"]
                    names = {p.id: p.name for p in room.players}
                    out["fact_guesses"] = [
                        {"voter_id": gid, "voter_name": names.get(gid, "—"),
                         "guess": idx, "correct": idx == fact["lie"]}
                        for gid, idx in raw.items() if gid in names
                    ]
                    turn_points: dict[str, int] = {}
                    for gid, idx in raw.items():
                        if gid not in names:
                            continue
                        if idx == fact["lie"]:
                            turn_points[gid] = turn_points.get(gid, 0) + 1
                        else:
                            turn_points[author_id] = turn_points.get(author_id, 0) + 1
                    out["fact_turn_points"] = [
                        {"id": pid, "points": pts} for pid, pts in turn_points.items() if pts
                    ]
        elif phase in ("whoami_submit", "whoami_vote", "whoami_guess"):
            guesser_id = room.whoami_guesser_id
            names = {p.id: p.name for p in room.players}
            is_guesser = bool(viewer and viewer.id == guesser_id)
            suggesters = self._whoami_suggesters_locked(room)
            live_cands = [c for c in room.whoami_candidates if c["id"] in names]
            cand_ids = {c["id"] for c in live_cands}
            out["whoami_guesser_id"] = guesser_id
            out["whoami_guesser_name"] = names.get(guesser_id, "—") if guesser_id else None
            out["whoami_candidates"] = [
                {"id": c["id"], "text": c["text"], "author_name": names.get(c["id"], "—")}
                for c in live_cands
            ]
            out["whoami_suggesters_total"] = len(suggesters)
            you["is_whoami_guesser"] = is_guesser
            if phase == "whoami_submit":
                authors = {c["id"] for c in live_cands}
                out["whoami_submitted_ids"] = [pid for pid in suggesters if pid in authors]
                out["whoami_submitted_count"] = len(out["whoami_submitted_ids"])
                if viewer and viewer.id in authors:
                    you["whoami_candidate"] = next(c["text"] for c in live_cands if c["id"] == viewer.id)
            elif phase == "whoami_vote":
                # Отгадывающий не должен видеть, кто и как голосует, — только сам факт ожидания.
                if not is_guesser:
                    voted = [pid for pid in suggesters if room.whoami_votes.get(pid) in cand_ids]
                    out["whoami_voted_ids"] = voted
                    out["whoami_voted_count"] = len(voted)
                    if viewer:
                        vote = room.whoami_votes.get(viewer.id)
                        you["whoami_vote"] = vote if vote in cand_ids else None
            elif phase == "whoami_guess":
                # Загаданный вариант видят только остальные — отгадывающий узнаёт его лишь в итогах.
                if not is_guesser:
                    out["whoami_identity_text"] = room.whoami_identity_text
        elif phase in ("croc_clue", "croc_reveal"):
            names = {p.id: p.name for p in room.players}
            explainer_id = room.croc_explainer_id
            is_explainer = bool(viewer and viewer.id == explainer_id)
            out["croc_total"] = len(room.croc_word_ids)
            out["croc_turn"] = room.croc_index + 1
            out["croc_explainer_id"] = explainer_id
            out["croc_explainer_name"] = room.croc_explainer_name or names.get(explainer_id, "—")
            out["croc_feed"] = [dict(item) for item in room.croc_feed]
            out["croc_draw"] = [
                {"id": int(s["id"]), "c": int(s["c"]), "w": int(s["w"]), "p": list(s["p"])}
                for s in room.croc_draw
            ]
            out["croc_draw_version"] = int(room.croc_draw_version)
            out["croc_draw_gen"] = int(room.croc_draw_gen)
            you["is_croc_explainer"] = is_explainer
            if phase == "croc_clue":
                # Слово видит только ведущий; угадывающие не получают его даже в API.
                if is_explainer and room.croc_word is not None:
                    you["croc_word"] = public_word(room.croc_word)
            else:
                out["croc_word"] = public_word(room.croc_word) if room.croc_word else None
                out["croc_guessed_by_id"] = room.croc_guessed_by_id
                out["croc_guessed_by_name"] = room.croc_guessed_by_name
                out["croc_timed_out"] = room.croc_timed_out
                out["croc_skipped"] = room.croc_skipped

        # Роль и тема — только для себя и только пока раунд не раскрыт.
        if phase in ("playing", "voting", "spy_guess", "judging") and viewer:
            if viewer.id == room.spy_id:
                you["role"] = "spy"
                you["theme"] = None
            elif viewer.id in room.participants:
                you["role"] = "civilian"
                you["theme"] = dict(room.theme) if room.theme else None

        if phase == "result" and room.mode == "facts":
            names = {p.id: p.name for p in room.players}
            out["winner"] = room.winner
            out["result_reason"] = room.result_reason
            out["facts_winner_id"] = room.facts_winner_id
            summary: list[dict[str, Any]] = []
            for aid in room.facts_order:
                if aid not in names or aid not in room.facts:
                    continue
                fact = room.facts[aid]
                raw = room.fact_guesses.get(aid, {})
                glist = [
                    {"voter_id": gid, "voter_name": names.get(gid, "—"), "guess": idx,
                     "correct": idx == fact["lie"]}
                    for gid, idx in raw.items() if gid in names
                ]
                summary.append({
                    "author_id": aid, "author_name": names[aid],
                    "claims": list(fact["claims"]), "lie": fact["lie"],
                    "guesses": glist,
                })
            out["facts_summary"] = summary
            out["round_points"] = [
                {"id": p.id, "points": room.round_points[p.id]}
                for p in room.players if room.round_points.get(p.id)
            ]
        elif phase == "result" and room.mode == "whoami":
            names = {p.id: p.name for p in room.players}
            guesser_id = room.whoami_guesser_id
            out["winner"] = room.winner
            out["result_reason"] = room.result_reason
            out["whoami_winner_id"] = room.whoami_winner_id
            out["whoami_guesser_id"] = guesser_id
            out["whoami_guesser_name"] = names.get(guesser_id, "—") if guesser_id else None
            out["whoami_candidates"] = [
                {"id": c["id"], "text": c["text"], "author_name": names.get(c["id"], "—")}
                for c in room.whoami_candidates if c["id"] in names
            ]
            out["whoami_votes"] = self._whoami_votes_pub_locked(room)
            out["whoami_identity_text"] = room.whoami_identity_text
            out["whoami_guess"] = room.whoami_guess
            out["whoami_guessed"] = room.whoami_guessed
            out["whoami_timed_out"] = room.whoami_timed_out
            out["round_points"] = [
                {"id": p.id, "points": room.round_points[p.id]}
                for p in room.players if room.round_points.get(p.id)
            ]
            if viewer:
                you["is_whoami_guesser"] = viewer.id == guesser_id
        elif phase == "result" and room.mode == "croc":
            out["winner"] = room.winner
            out["result_reason"] = room.result_reason
            out["croc_winner_id"] = room.croc_winner_id
            out["croc_total"] = len(room.croc_word_ids)
            summary: list[dict[str, Any]] = []
            for entry in room.croc_turn_log:
                item = dict(entry)
                item["points"] = [
                    {"id": pid, "points": pts}
                    for pid, pts in entry.get("points", {}).items() if pts
                ]
                summary.append(item)
            out["croc_summary"] = summary
            out["round_points"] = [
                {"id": p.id, "points": room.round_points[p.id]}
                for p in room.players if room.round_points.get(p.id)
            ]
        elif phase == "result":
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
