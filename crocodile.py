"""Слова для игры «Dota-крокодил».

Каждое слово — это то, что ведущий объясняет словами, не называя его.
Поля:
- `name` — название для показа: по-русски, затем английское в скобках;
- `category` — одна из категорий `CROCODILE_CATEGORIES`;
- `difficulty` — `easy`, `medium` или `hard` (по 30 слов);
- `aliases` — варианты, которые сервер принимает как правильный ответ:
  русские и английские названия, сленг и частые варианты написания.
- `accepted` — нормализованные `aliases` плюс русская и английская части
  `name` (собирается автоматически при импорте).

Ответы сравниваются без учёта регистра, ё/е, апострофов, пунктуации и лишних
пробелов. В «сложных» нейтральных артефактах — только предметы, актуальные в
патче 7.42; устаревшие нейтралки (Medallion of Courage, Trusty Shovel,
Philosopher's Stone, Pupil's Gift, Ocean Heart, Royal Jelly, Spell Prism и
другие выведенные из игры) в колоду не входят.
"""

from __future__ import annotations

import re

CROCODILE_CATEGORIES: dict[str, str] = {
    "heroes": "Герои",
    "items": "Предметы",
    "abilities": "Способности",
    "creeps": "Крипы и боссы",
    "map": "Объекты на карте",
    "runes": "Руны",
    "mechanics": "Варды и механики",
    "neutrals": "Нейтральные артефакты",
    "scenes": "Сценки",
}

CROCODILE_DIFFICULTIES: dict[str, str] = {
    "easy": "Лёгкий",
    "medium": "Средний",
    "hard": "Сложный",
}

_APOSTROPHES = "'’‘`´ʼʻ"
_CYR_ENDINGS = frozenset({
    "а", "я", "у", "ю", "е", "ё", "ы", "и", "о", "ь", "й",
    "ом", "ем", "ём", "ой", "ей", "ою", "ею", "ам", "ям", "ах", "ях",
    "ов", "ев", "ёв", "ью", "ую", "юю", "ого", "его", "ому", "ему",
    "ыми", "ими", "ами", "ями",
})


def normalize_answer(text: str) -> str:
    """Нормализует ответ для сравнения: регистр, ё/е, апострофы, пунктуация."""
    s = str(text).casefold().replace("ё", "е")
    for ch in _APOSTROPHES:
        s = s.replace(ch, "")
    s = s.replace("_", " ")
    s = re.sub(r"[^\w\s]", " ", s)
    return " ".join(s.split())


def _name_parts(name: str) -> list[str]:
    """«Пудж (Pudge)» -> [«Пудж», «Pudge»]; без скобок — всё название целиком."""
    m = re.match(r"^(.*?)\s*\((.*)\)\s*$", name)
    if m:
        return [m.group(1).strip(), m.group(2).strip()]
    return [name.strip()]


def _prepare(raw: dict[str, object]) -> dict[str, object]:
    out = dict(raw)
    raw_aliases = list(raw.get("aliases", []))  # type: ignore[arg-type]
    raw_aliases += _name_parts(str(raw["name"]))
    accepted: list[str] = []
    seen: set[str] = set()
    for alias in raw_aliases:
        norm = normalize_answer(str(alias))
        if norm and norm not in seen:
            seen.add(norm)
            accepted.append(norm)
    out["accepted"] = accepted
    out["category_label"] = CROCODILE_CATEGORIES.get(str(raw["category"]), "")
    out["difficulty_label"] = CROCODILE_DIFFICULTIES.get(str(raw["difficulty"]), "")
    return out


def public_word(word: dict[str, object]) -> dict[str, str]:
    """Безопасная для клиента карточка слова — без списка принятых ответов."""
    return {
        "id": str(word["id"]),
        "name": str(word["name"]),
        "category": str(word["category"]),
        "category_label": str(word.get("category_label", "")),
        "difficulty": str(word["difficulty"]),
        "difficulty_label": str(word.get("difficulty_label", "")),
    }


def is_correct_guess(word: dict[str, object], guess: str) -> bool:
    """Совпадает ли догадка с одним из принятых вариантов написания."""
    norm = normalize_answer(guess)
    if not norm:
        return False
    accepted = word.get("accepted")
    if not isinstance(accepted, (list, tuple, set)):
        accepted = _prepare(word)["accepted"]
    return norm in accepted  # type: ignore[operator]


def clue_violates(word: dict[str, object], text: str) -> bool:
    """Называет ли подсказка загаданное слово или его однокоренные.

    Сравнение по словам: точное совпадение слова с вариантом ответа или
    начало слова с вариантом (для русских — с типичным окончанием). Короткие
    варианты из двух букв (am, cm, io) ловятся только целиком, чтобы не
    запрещать обычные слова.
    """
    norm = normalize_answer(text)
    if not norm:
        return False
    tokens = norm.split()
    padded = " " + norm + " "
    accepted = word.get("accepted")
    if not isinstance(accepted, (list, tuple, set)):
        accepted = _prepare(word)["accepted"]
    for alias in accepted:  # type: ignore[union-attr]
        alias = str(alias)
        if " " in alias:
            if (" " + alias + " ") in padded:
                return True
            continue
        for token in tokens:
            if token == alias:
                return True
            if len(alias) >= 3 and token.startswith(alias) and len(token) > len(alias):
                rest = token[len(alias):]
                if alias.isascii():
                    if rest.isalpha() and len(rest) <= 3:
                        return True
                elif rest in _CYR_ENDINGS:
                    return True
    return False


def _w(
    word_id: str,
    name: str,
    category: str,
    difficulty: str,
    aliases: list[str],
) -> dict[str, object]:
    return _prepare({
        "id": word_id,
        "name": name,
        "category": category,
        "difficulty": difficulty,
        "aliases": aliases,
    })


CROCODILE_WORDS: list[dict[str, object]] = [
    # ------------------------------------------------------------------ #
    #  Лёгкий уровень                                                     #
    # ------------------------------------------------------------------ #
    _w("pudge", "Пудж (Pudge)", "heroes", "easy",
       ["пудж", "pudge", "мясник", "пуджик"]),
    _w("axe", "Акс (Axe)", "heroes", "easy",
       ["акс", "axe", "топор", "аксель"]),
    _w("sniper", "Снайпер (Sniper)", "heroes", "easy",
       ["снайпер", "sniper", "снайп"]),
    _w("crystal_maiden", "Кристалка (Crystal Maiden)", "heroes", "easy",
       ["кристалка", "crystal maiden", "кристал мейден", "cm", "мейден"]),
    _w("juggernaut", "Джаггернаут (Juggernaut)", "heroes", "easy",
       ["джаггернаут", "juggernaut", "джагер", "джага", "jugg"]),
    _w("anti_mage", "Антимаг (Anti-Mage)", "heroes", "easy",
       ["антимаг", "anti mage", "анти маг", "am"]),
    _w("lion", "Лион (Lion)", "heroes", "easy",
       ["лион", "lion"]),
    _w("lina", "Лина (Lina)", "heroes", "easy",
       ["лина", "lina"]),
    _w("slark", "Сларк (Slark)", "heroes", "easy",
       ["сларк", "slark"]),
    _w("invoker", "Инвокер (Invoker)", "heroes", "easy",
       ["инвокер", "invoker", "вокер", "voker"]),

    _w("blink_dagger", "Блинк (Blink Dagger)", "items", "easy",
       ["блинк", "блинк даггер", "blink", "blink dagger", "даггер", "dagger"]),
    _w("black_king_bar", "БКБ (Black King Bar)", "items", "easy",
       ["бкб", "bkb", "black king bar", "блэк кинг бар"]),
    _w("tango", "Танго (Tango)", "items", "easy",
       ["танго", "tango"]),
    _w("healing_salve", "Хилка (Healing Salve)", "items", "easy",
       ["хилка", "хил салв", "healing salve", "salve", "салв"]),
    _w("clarity", "Кларити (Clarity)", "items", "easy",
       ["кларити", "клара", "clarity"]),
    _w("boots_of_speed", "Боты (Boots of Speed)", "items", "easy",
       ["боты", "ботинки", "bутсы", "boots", "boots of speed", "бутсы"]),
    _w("power_treads", "Треды (Power Treads)", "items", "easy",
       ["треды", "пауэр тредс", "power treads", "treads"]),
    _w("magic_wand", "Ванд (Magic Wand)", "items", "easy",
       ["ванд", "магик ванд", "magic wand", "wand", "жезл", "палочка"]),
    _w("aghanims_scepter", "Аган (Aghanim's Scepter)", "items", "easy",
       ["аган", "аганим", "аган скипетр", "аганим скипетр",
        "aghanim", "aghanims", "aghanim's", "aghanim's scepter",
        "aghanims scepter"]),
    _w("aegis", "Аегис (Aegis of the Immortal)", "items", "easy",
       ["аегис", "эгида", "эгис", "aegis", "aegis of the immortal",
        "аегис бессмертия"]),

    _w("roshan", "Рошан (Roshan)", "creeps", "easy",
       ["рошан", "roshan", "рошанчик"]),
    _w("creep", "Крип (Creep)", "creeps", "easy",
       ["крип", "creep", "крипы"]),
    _w("siege_creep", "Осадный крип (Siege Creep)", "creeps", "easy",
       ["осадный крип", "siege creep", "осадный", "siege"]),
    _w("neutral_creep", "Нейтральный крип (Neutral Creep)", "creeps", "easy",
       ["нейтральный крип", "neutral creep", "нейтрал"]),
    _w("tormentor", "Терзатель (Tormentor)", "creeps", "easy",
       ["терзатель", "tormentor", "терзатор"]),

    _w("tower", "Башня (Tower)", "map", "easy",
       ["башня", "tower", "вышка"]),
    _w("fountain", "Фонтан (Fountain)", "map", "easy",
       ["фонтан", "fountain"]),
    _w("barracks", "Бараки (Barracks)", "map", "easy",
       ["бараки", "barracks", "ракс", "rax"]),
    _w("outpost", "Аванпост (Outpost)", "map", "easy",
       ["аванпост", "outpost", "аутпост"]),
    _w("ancient", "Трон (Ancient)", "map", "easy",
       ["трон", "древний", "ancient", "трон древних", "древо"]),

    # ------------------------------------------------------------------ #
    #  Средний уровень                                                    #
    # ------------------------------------------------------------------ #
    _w("timbersaw", "Тимбер (Timbersaw)", "heroes", "medium",
       ["тимбер", "timbersaw", "тимберсоу", "timber"]),
    _w("tinker", "Тинкер (Tinker)", "heroes", "medium",
       ["тинкер", "tinker"]),
    _w("medusa", "Медуза (Medusa)", "heroes", "medium",
       ["медуза", "medusa", "медузка"]),
    _w("pangolier", "Панголир (Pangolier)", "heroes", "medium",
       ["панголир", "pangolier", "панго", "pango"]),
    _w("storm_spirit", "Шторм (Storm Spirit)", "heroes", "medium",
       ["шторм", "storm spirit", "storm", "шторм спирит"]),
    _w("rubick", "Рубик (Rubick)", "heroes", "medium",
       ["рубик", "rubick"]),

    _w("meat_hook", "Хук (Meat Hook)", "abilities", "medium",
       ["хук", "meat hook", "hook", "мясной хук"]),
    _w("chronosphere", "Хрона (Chronosphere)", "abilities", "medium",
       ["хрона", "хроносфера", "chronosphere", "chrono", "купол"]),
    _w("sun_strike", "Санстрайк (Sun Strike)", "abilities", "medium",
       ["санстрайк", "сан страйк", "sun strike", "sunstrike", "сан"]),
    _w("sacred_arrow", "Стрела (Sacred Arrow)", "abilities", "medium",
       ["стрела", "sacred arrow", "arrow", "священная стрела", "стрела мираны"]),
    _w("blade_fury", "Спин (Blade Fury)", "abilities", "medium",
       ["спин", "blade fury", "spin", "вихрь", "блейд фьюри"]),
    _w("heat_seeking_missile", "Ракеты (Heat-Seeking Missile)", "abilities", "medium",
       ["ракеты", "heat seeking missile", "rockets", "missile", "ракета"]),
    _w("counter_helix", "Спираль (Counter Helix)", "abilities", "medium",
       ["спираль", "counter helix", "helix", "хеликс", "контрхеликс"]),
    _w("lightning_bolt", "Молния (Lightning Bolt)", "abilities", "medium",
       ["молния", "lightning bolt", "bolt", "зигзаг"]),

    _w("aghanims_shard", "Шард (Aghanim's Shard)", "items", "medium",
       ["шард", "аган шард", "аганим шард", "aghanim's shard",
        "aghanims shard", "shard"]),
    _w("manta_style", "Манта (Manta Style)", "items", "medium",
       ["манта", "manta", "manta style"]),
    _w("silver_edge", "Сильвер (Silver Edge)", "items", "medium",
       ["сильвер", "сильвер эдж", "silver", "silver edge"]),
    _w("hurricane_pike", "Пика (Hurricane Pike)", "items", "medium",
       ["пика", "пайк", "харрикейн пайк", "харрикейн пика",
        "pike", "hurricane pike"]),
    _w("satanic", "Сатаник (Satanic)", "items", "medium",
       ["сатаник", "satanic"]),
    _w("eye_of_skadi", "Скади (Eye of Skadi)", "items", "medium",
       ["скади", "eye of skadi", "skadi"]),
    _w("abyssal_blade", "Абик (Abyssal Blade)", "items", "medium",
       ["абик", "абисал", "абиссал", "абизал", "абиссал блейд",
        "абисал блейд", "abyssal", "abissal", "abyssal blade", "abissal blade"]),
    _w("linkens_sphere", "Линка (Linken's Sphere)", "items", "medium",
       ["линка", "линкен", "линкенс", "линка сфера", "линкенс сфера",
        "linken", "linkens", "linken's", "linken's sphere", "linkens sphere"]),

    _w("bounty_rune", "Руна богатства (Bounty Rune)", "runes", "medium",
       ["руна богатства", "bounty rune", "bounty", "богатство"]),
    _w("haste_rune", "Руна скорости (Haste Rune)", "runes", "medium",
       ["руна скорости", "haste rune", "haste", "скорость"]),
    _w("regeneration_rune", "Руна регенерации (Regeneration Rune)", "runes", "medium",
       ["руна регенерации", "regeneration rune", "regen", "регенерация"]),
    _w("invisibility_rune", "Руна невидимости (Invisibility Rune)", "runes", "medium",
       ["руна невидимости", "invisibility rune", "invis", "невидимость"]),

    _w("observer_ward", "Обсервер (Observer Ward)", "mechanics", "medium",
       ["обсервер", "observer ward", "observer", "обсервер вард", "вард обсервер"]),
    _w("sentry_ward", "Сентри (Sentry Ward)", "mechanics", "medium",
       ["сентри", "sentry ward", "sentry", "сентри вард"]),
    _w("smoke_of_deceit", "Смок (Smoke of Deceit)", "mechanics", "medium",
       ["смок", "smoke of deceit", "smoke", "смок оф десит"]),
    _w("courier", "Курьер (Courier)", "mechanics", "medium",
       ["курьер", "courier", "курьерчик", "ослик"]),

    # ------------------------------------------------------------------ #
    #  Сложный уровень                                                    #
    # ------------------------------------------------------------------ #
    _w("meepo", "Мипо (Meepo)", "heroes", "hard",
       ["мипо", "meepo"]),
    _w("io", "Ио (Io)", "heroes", "hard",
       ["ио", "io", "висп", "wisp"]),
    _w("arc_warden", "Арк Варден (Arc Warden)", "heroes", "hard",
       ["арк варден", "arc warden", "арк", "arc"]),
    _w("broodmother", "Брудо (Broodmother)", "heroes", "hard",
       ["брудо", "broodmother", "бруда", "brood"]),

    _w("nether_swap", "Свап (Nether Swap)", "abilities", "hard",
       ["свап", "nether swap", "swap", "обмен"]),
    _w("mass_serpent_ward", "Змеи (Mass Serpent Ward)", "abilities", "hard",
       ["змеи", "mass serpent ward", "serpent ward", "тотем", "змеиный тотем"]),
    _w("pounce", "Прыжок (Pounce)", "abilities", "hard",
       ["прыжок", "pounce", "поунс", "leap"]),
    _w("nightmare", "Сон (Nightmare)", "abilities", "hard",
       ["сон", "nightmare", "найтмер", "кошмар"]),

    _w("euls_scepter", "Еул (Eul's Scepter of Divinity)", "items", "hard",
       ["еул", "юл", "еулс", "eul", "euls", "eul's", "eul's scepter",
        "eul's scepter of divinity", "еулс скипетр божественности"]),
    _w("ghost_scepter", "Гост (Ghost Scepter)", "items", "hard",
       ["гост", "гост скипетр", "призрачный скипетр", "ghost", "ghost scepter"]),
    _w("lotus_orb", "Лотус (Lotus Orb)", "items", "hard",
       ["лотус", "лотус орб", "сфера лотоса", "lotus", "lotus orb"]),
    _w("solar_crest", "Солар (Solar Crest)", "items", "hard",
       ["солар", "солар крест", "солнечный гребень", "solar", "solar crest"]),
    _w("heavens_halberd", "Халберд (Heaven's Halberd)", "items", "hard",
       ["халберд", "хевенс халберд", "небесная алебарда", "halberd",
        "heaven's halberd", "heavens halberd"]),
    _w("glimmer_cape", "Глиммер (Glimmer Cape)", "items", "hard",
       ["глиммер", "глиммер кейп", "мерцающий плащ", "glimmer", "glimmer cape"]),
    _w("drum_of_endurance", "Драм (Drum of Endurance)", "items", "hard",
       ["драм", "барабан", "барабан выносливости", "drum", "drum of endurance"]),
    _w("rod_of_atos", "Атос (Rod of Atos)", "items", "hard",
       ["атос", "род оф атос", "жезл атоса", "atos", "rod of atos"]),

    _w("red_ledger", "Красный гроссбух (Red Ledger)", "neutrals", "hard",
       ["ред леджер", "красный гроссбух", "гроссбух", "ledger", "леджер", "red ledger"]),
    _w("brick", "Кирпич (Brick)", "neutrals", "hard",
       ["брик", "кирпич", "brick"]),
    _w("balmhook", "Балмхук (Balmhook)", "neutrals", "hard",
       ["балмхук", "бальзамный крюк", "балм хук", "крюк с бальзамом",
        "balmhook", "balm hook"]),
    _w("vile_phial", "Мерзкий фиал (Vile Phial)", "neutrals", "hard",
       ["вайл фиал", "мерзкий фиал", "подлый фиал", "vile phial", "phial", "фиал"]),
    _w("helm_of_the_hivemind", "Шлем улья (Helm of the Hivemind)", "neutrals", "hard",
       ["хелм оф зе хайвмайнд", "шлем улья", "хайвмайнд", "helm",
        "hivemind", "helm of the hivemind"]),
    _w("chipped_vest", "Щербатый жилет (Chipped Vest)", "neutrals", "hard",
       ["чиппед вест", "щербатый жилет", "поношенный жилет", "vest",
        "chipped vest", "жилет"]),

    _w("offlaner_in_jungle", "Оффлейнер в лесу (Offlaner in the jungle)", "scenes", "hard",
       ["оффлейнер в лесу", "offlaner in the jungle", "оффлейнер", "offlaner"]),
    _w("techies_mined_fountain", "Течис заминировал фонтан (Techies mined the fountain)", "scenes", "hard",
       ["течис заминировал фонтан", "techies mined the fountain", "течис",
        "techies", "заминировал фонтан"]),
    _w("smoke_gank", "Ганк с смоком (Smoke gank)", "scenes", "hard",
       ["ганк с смоком", "smoke gank", "ганк", "gank", "смок ганк"]),
    _w("buy_bkb", "Купи БКБ (Buy BKB)", "scenes", "hard",
       ["купи бкб", "buy bkb", "бкб", "bkb", "купить бкб"]),
    _w("died_without_buyback", "Умер без байбека (Died without buyback)", "scenes", "hard",
       ["умер без байбека", "died without buyback", "без байбека",
        "no buyback", "байбек"]),
    _w("fed", "Нафидил (Fed)", "scenes", "hard",
       ["нафидил", "fed", "фид"]),
    _w("stole_aegis", "Украл аегис (Stole Aegis)", "scenes", "hard",
       ["украл аегис", "stole aegis", "украл эгиду", "аегис", "aegis"]),
    _w("misclick", "Миссклик (Misclick)", "scenes", "hard",
       ["миссклик", "misclick", "мисклик", "мисскликнул"]),
]

CROCODILE_BY_ID: dict[str, dict[str, object]] = {str(w["id"]): w for w in CROCODILE_WORDS}
