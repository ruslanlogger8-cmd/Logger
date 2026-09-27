"""Конфиг из .env / collections.txt."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent

# Кому принадлежит бот: без ADMIN_IDS панель управления достаётся ему
DEFAULT_ADMIN = 8135785574

load_dotenv(BASE_DIR / ".env")


def _split(raw: str) -> list[str]:
    return [item.strip() for item in raw.split(",") if item.strip()]


def _keywords(raw: str) -> list[str]:
    """Список подстрок для фильтра фона. "*" / "any" / пусто — фильтр отключён."""
    raw = raw.strip()
    if raw.lower() in {"*", "any", ""}:
        return []
    return [kw.lower() for kw in _split(raw)]


def _read_collections_file(path: Path) -> list[str]:
    if not path.exists():
        return []
    lines = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            lines.append(line.replace(" ", ""))
    return lines


def _db_path() -> Path:
    """Где лежит база.

    История разосланных лотов должна пережить редеплой, иначе логгер сочтёт все
    NFT новыми и зальёт их повторно. Поэтому смонтированный том важнее DB_PATH:
    Railway отдаёт его путь в RAILWAY_VOLUME_MOUNT_PATH.
    """
    raw = os.environ.get("DB_PATH", "")
    volume = os.environ.get("RAILWAY_VOLUME_MOUNT_PATH", "")
    if volume and not raw.startswith(volume):
        return Path(volume) / (Path(raw).name or "gifts.db")
    return BASE_DIR / (raw or "gifts.db")


@dataclass(frozen=True)
class Config:
    bot_token: str
    chat_id: str
    collections: list[str]
    backdrop_keywords: list[str]
    notify_all: bool
    poll_interval: float
    request_delay: float
    concurrency: int
    gap_tolerance: int
    db_path: Path
    profiles_json: str
    emoji_json: str
    brand: str
    button_text: str
    timezone: str
    silent: bool
    offer_discount: float
    button_style: str
    startup_delay: float
    stats_interval: float
    diagnose: int
    min_floor_stars: int
    min_floor_ton: float
    stars_per_ton: float
    market_mode: bool
    market_backdrop_keywords: list[str]
    market_min_price: int
    market_max_price: int
    only_stars: bool  # лоты за TON не берём вообще
    owner_lookup_limit: int  # сколько скрытых продавцов пробивать за круг
    heartbeat_minutes: int  # молчание дольше — отчёт в чат; 0 — выключено
    stale_days: int        # лот висит N суток и не продан; 0 — не напоминать
    market_interval: float
    market_round_minutes: float  # дольше круг не идёт: хвост уходит в следующий
    gift_repeat_hours: float  # через сколько часов тот же подарок можно снова; 0 — никогда
    send_batch: int
    send_interval: float
    market_request_delay: float
    upgrades_mode: bool
    owner_filter: bool
    strict_owner: bool
    owner_gifts_range: tuple[int, int]
    owner_level_range: tuple[int, int]
    claim_mode: bool
    claim_limit: int
    claim_window: int
    sales_mode: bool
    sales_bot_token: str
    tariffs_json: str
    invite_chat_id: str
    admin_ids: list[int]
    backup_chat_id: str
    private_chat_id: str
    service_chat_id: str  # куда слать служебные сообщения; пусто — хозяину
    ton_wallet: str
    ton_api_url: str
    ton_api_key: str
    api_id: int
    api_hash: str
    session_name: str
    session_string: str
    session_strings: list[str]


def load_config() -> Config:
    bot_token = os.environ.get("BOT_TOKEN", "").strip()
    chat_id = os.environ.get("CHAT_ID", "").strip()
    if not bot_token or not chat_id:
        raise RuntimeError("Заполни BOT_TOKEN и CHAT_ID в .env (скопируй .env.example)")

    collections = _split(os.environ.get("COLLECTIONS", ""))
    if not collections:
        collections = _read_collections_file(BASE_DIR / "collections.txt")
    if not collections:
        raise RuntimeError("Нет коллекций: заполни COLLECTIONS в .env или collections.txt")

    # По умолчанию фон не фильтруем — берём любой
    keywords = _keywords(os.environ.get("BACKDROP_KEYWORDS", "*"))

    owner_filter = os.environ.get("OWNER_FILTER", "0") == "1"
    # Маркет — основной режим; логгер апгрейдов включается отдельно
    market_mode = os.environ.get("MARKET_MODE", "1") == "1"
    upgrades_mode = os.environ.get("UPGRADES_MODE", "0") == "1"
    api_id = int(os.environ.get("API_ID", 0) or 0)
    api_hash = os.environ.get("API_HASH", "").strip()

    # Можно указать несколько строк через запятую: запасные на случай,
    # если основную отозвали. Первая живая и будет использована
    session_strings = _split(os.environ.get("SESSION_STRING", ""))

    if (owner_filter or market_mode) and not (api_id and api_hash):
        raise RuntimeError(
            "Нужны API_ID и API_HASH (взять на my.telegram.org): "
            "их требуют MARKET_MODE=1 и OWNER_FILTER=1"
        )
    if not market_mode and not upgrades_mode:
        raise RuntimeError("Включи хотя бы один режим: MARKET_MODE=1 или UPGRADES_MODE=1")

    return Config(
        bot_token=bot_token,
        chat_id=chat_id,
        collections=list(dict.fromkeys(collections)),
        backdrop_keywords=keywords,
        notify_all=os.environ.get("NOTIFY_ALL", "0") == "1",
        poll_interval=float(os.environ.get("POLL_INTERVAL", 20)),
        request_delay=float(os.environ.get("REQUEST_DELAY", 0.35)),
        concurrency=int(os.environ.get("CONCURRENCY", 5)),
        gap_tolerance=int(os.environ.get("GAP_TOLERANCE", 3)),
        db_path=_db_path(),
        profiles_json=os.environ.get('PROFILES', ''),
        emoji_json=os.environ.get('EMOJI', ''),
        brand=os.environ.get('BRAND', ''),
        button_text=os.environ.get('BUTTON_TEXT', 'Занять лот'),
        timezone=os.environ.get('TIMEZONE', 'Europe/Moscow'),
        # Карточки без звука — их много
        silent=os.environ.get('SILENT', '1') == '1',
        # На сколько процентов ниже флора предлагать
        offer_discount=float(os.environ.get('OFFER_DISCOUNT', 10)),
        # Цвет кнопок: пусто — не пробовать, 'auto' — перебирать названия,
        # либо конкретное название стиля
        # auto — пробовать цветные кнопки, при отказе Telegram уйти на обычные
        button_style=os.environ.get('BUTTON_STYLE', 'auto').strip(),
        # Пауза перед подключением userbot: даёт старому контейнеру умереть
        startup_delay=float(os.environ.get('STARTUP_DELAY', 45)),
        stats_interval=float(os.environ.get('STATS_INTERVAL', 1800)),
        # Сколько первых карточек разобрать в чат по косточкам
        diagnose=int(os.environ.get('DIAGNOSE', 0)),
        # Порог стоимости коллекции в звёздах (для маркета)
        min_floor_stars=int(os.environ.get('MIN_FLOOR_STARS', 0)),
        min_floor_ton=float(os.environ.get('MIN_FLOOR_TON', 7)),
        stars_per_ton=float(os.environ.get('STARS_PER_TON', 200)),
        market_mode=market_mode,
        # По умолчанию маркет не фильтрует по фону — берём все лоты
        market_backdrop_keywords=_keywords(os.environ.get("MARKET_BACKDROP_KEYWORDS", "*")),
        # 0 — без ограничения по цене лота
        market_min_price=int(os.environ.get("MARKET_MIN_PRICE", 0)),
        market_max_price=int(os.environ.get("MARKET_MAX_PRICE", 0)),
        only_stars=os.environ.get("ONLY_STARS", "1") == "1",
        owner_lookup_limit=int(os.environ.get("OWNER_LOOKUP_LIMIT", 150)),
        heartbeat_minutes=int(os.environ.get("HEARTBEAT_MINUTES", 30)),
        # Напоминания «висит N дней» по умолчанию выключены: STALE_DAYS=3 вернёт
        stale_days=int(os.environ.get("STALE_DAYS", 0)),
        market_interval=float(os.environ.get("MARKET_INTERVAL", 5)),
        # Круг длиннее этого — и живые коллекции ждут его часами. Хвост
        # не теряется: его обходит следующий круг
        market_round_minutes=float(os.environ.get("MARKET_ROUND_MINUTES", 6)),
        # Через сколько часов тот же подарок снова можно показать в теме.
        # Шесть часов упирались в потолок: ходовых моделей десяток, и тема
        # физически не могла отдать больше трёх карточек в час. Полчаса
        # держат ленту от одинаковых подряд, но поток не режут
        gift_repeat_hours=float(os.environ.get("GIFT_REPEAT_HOURS", 0.5)),
        # Темп выдачи карточек: сколько штук и как часто
        send_batch=int(os.environ.get("SEND_BATCH", 10)),
        send_interval=float(os.environ.get("SEND_INTERVAL", 5)),
        market_request_delay=float(os.environ.get("MARKET_REQUEST_DELAY", 0.5)),
        upgrades_mode=upgrades_mode,
        owner_filter=owner_filter,
        # 1 — отсеивать подарки, чей владелец закрыт приватностью
        strict_owner=os.environ.get('STRICT_OWNER', '0') == '1',
        owner_gifts_range=(
            int(os.environ.get("OWNER_GIFTS_MIN", 1)),
            int(os.environ.get("OWNER_GIFTS_MAX", 5)),
        ),
        owner_level_range=(
            int(os.environ.get("OWNER_LEVEL_MIN", 0)),
            int(os.environ.get("OWNER_LEVEL_MAX", 1)),
        ),
        # Кнопка «Занять лот» вместо прямой ссылки
        claim_mode=os.environ.get('CLAIM_MODE', '1') == '1',
        # 0 — занимать можно без ограничений; CLAIM_LIMIT=3 вернёт лимит
        claim_limit=int(os.environ.get('CLAIM_LIMIT', 0)),
        claim_window=int(os.environ.get('CLAIM_WINDOW', 300)),
        sales_mode=os.environ.get('SALES_MODE', '1') == '1',
        sales_bot_token=os.environ.get('SALES_BOT_TOKEN', '').strip(),
        tariffs_json=os.environ.get('TARIFFS', ''),
        # Куда пускаем оплативших; пусто — общий CHAT_ID
        invite_chat_id=os.environ.get('INVITE_CHAT_ID', '').strip() or chat_id,
        # Владелец бота. ADMIN_IDS перебивает список целиком
        admin_ids=[
            int(x) for x in _split(os.environ.get('ADMIN_IDS', str(DEFAULT_ADMIN)))
            if x.lstrip('-').isdigit()
        ],
        # Куда класть копию подписок. Пусто — в личку первому админу
        backup_chat_id=os.environ.get('BACKUP_CHAT_ID', '').strip(),
        # Куда слать лоты личных тем. Пусто — в личку первому админу
        private_chat_id=os.environ.get('PRIVATE_CHAT_ID', '').strip(),
        # Служебные сообщения. Пусто — уходят хозяину в личку
        service_chat_id=os.environ.get('SERVICE_CHAT_ID', '').strip(),
        ton_wallet=os.environ.get('TON_WALLET', '').strip(),
        ton_api_url=os.environ.get('TON_API_URL', '').strip(),
        ton_api_key=os.environ.get('TON_API_KEY', '').strip(),
        api_id=api_id,
        api_hash=api_hash,
        session_name=os.environ.get("SESSION_NAME", "userbot"),
        session_string=session_strings[0] if session_strings else "",
        session_strings=session_strings,
    )
