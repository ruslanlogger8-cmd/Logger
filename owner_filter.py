"""Проверка владельца подарка через userbot: сколько у него NFT-подарков и какой уровень.

Эти данные Telegram отдаёт только по MTProto, поэтому нужен обычный аккаунт
(api_id/api_hash с https://my.telegram.org), а не бот.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from time import monotonic

try:  # telethon нужен только когда OWNER_FILTER=1
    from telethon import functions
    from telethon.errors import RPCError
except ImportError:  # pragma: no cover
    functions = None
    RPCError = Exception

logger = logging.getLogger(__name__)

# Имя поля уровня в TL-схеме менялось — пробуем известные варианты.
LEVEL_FIELDS = ("level", "profile_level", "stars_level", "stars_rating_level")
GIFTS_PAGE = 100
GIFTS_PAGES = 3  # больше трёх страниц смотреть незачем: пороги фильтров куда ниже
ONLINE_GRACE = 120  # сек: вышел из сети только что — считаем, что ещё в телефоне


@dataclass(frozen=True)
class OwnerProfile:
    username: str
    nft_gifts: int
    level: int | None
    hidden: bool = False
    user_id: int | None = None
    is_premium: bool = False
    paid_message_stars: int = 0  # плата за сообщение незнакомцу, 0 — бесплатно
    first_name: str = ""
    last_name: str = ""
    about: str = ""  # «о себе»: по нему тоже виден язык продавца
    on_sale: int = 0  # сколько его подарков выставлено на маркет прямо сейчас
    has_photo: bool = False  # есть аватарка; пол по ней не определить, но
                             # пустой профиль — это чаще магазин, чем человек
    # Оформленный профиль: свой канал, рабочие часы, адрес, день рождения.
    # Человек, который всё это заполнил, живёт в телеграме и цену подарка знает
    has_channel: bool = False
    has_business: bool = False
    has_birthday: bool = False
    seen_days: int | None = None  # давность визита в днях; None — скрыто
    online: bool = False  # прямо сейчас в сети (или вышел минуту назад)

    @property
    def first_sale(self) -> bool:
        """На маркете у него сейчас один лот.

        Это НЕ «продаёт впервые в жизни»: Telegram истории продаж не отдаёт, и
        человек мог продать десяток подарков месяц назад. Проверяется только то,
        что видно сегодня.
        """
        return self.on_sale <= 1

    @property
    def seen_label(self) -> str:
        if self.online:
            return "в сети"
        if self.seen_days is None:
            return "скрыто"
        if self.seen_days <= 0:
            return "сегодня"
        if self.seen_days <= 1:
            return "недавно"
        if self.seen_days <= 7:
            return "на этой неделе"
        if self.seen_days <= 30:
            return "в этом месяце"
        return "давно"

    @property
    def display_name(self) -> str:
        return " ".join(part for part in (self.first_name, self.last_name) if part)

    @property
    def mention(self) -> str:
        """@username, либо id, если юзернейма нет."""
        if self.username and not self.username.isdigit():
            return f"@{self.username}"
        return str(self.user_id or self.username or "—")

    @property
    def messages_label(self) -> str:
        return "бесплатно" if not self.paid_message_stars else f"{self.paid_message_stars} ⭐"

    @property
    def status_label(self) -> str:
        return "Premium" if self.is_premium else "обычный"

    def fits(self, gifts_range: tuple[int, int], level_range: tuple[int, int]) -> bool:
        if self.hidden:
            return False
        if not gifts_range[0] <= self.nft_gifts <= gifts_range[1]:
            return False
        if self.level is None:
            # Уровень не прочитался. Раньше такой продавец проходил, и фильтр
            # по уровню молча не работал — теперь пропускаем, только если
            # уровень и не спрашивали.
            return level_range == (0, 10_000)
        return level_range[0] <= self.level <= level_range[1]


CACHE_TTL = 900  # профиль живёт 15 минут: «в сети» и лоты быстро устаревают
CACHE_MAX = 2000


class OwnerChecker:
    def __init__(self, client) -> None:
        if functions is None:
            raise RuntimeError("Нужен telethon: pip install telethon")
        self.client = client
        self._cache: dict[str, tuple[float, OwnerProfile]] = {}

    async def profile_by_slug(self, slug: str) -> OwnerProfile | None:
        """Владелец по слагу подарка (PlushPepe-123).

        На странице t.me/nft владелец часто скрыт, но MTProto отдаёт owner_id.
        """
        if not slug or functions is None:
            return None

        request = getattr(functions.payments, "GetUniqueStarGiftRequest", None)
        if request is None:
            logger.debug("В telethon нет payments.getUniqueStarGift")
            return None

        try:
            result = await self.client(request(slug=slug))
        except (RPCError, ValueError, TypeError) as exc:
            logger.debug("Подарок %s недоступен: %s", slug, exc)
            return None

        gift = getattr(result, "gift", None)
        owner_id = getattr(gift, "owner_id", None)
        if not isinstance(owner_id, int):
            owner_id = getattr(owner_id, "user_id", None)
        if not isinstance(owner_id, int):
            return None
        return await self.profile(owner_id)

    async def profile(self, user: str | int) -> OwnerProfile | None:
        """Принимает @username или user_id. None — профиль не резолвится."""
        if not user:
            return None
        key = str(user)
        cached = self._cache.get(key)
        if cached is not None and monotonic() - cached[0] < CACHE_TTL:
            return cached[1]

        try:
            entity = await self.client.get_entity(user)
            full = await self.client(functions.users.GetFullUserRequest(entity))
        except (RPCError, ValueError, TypeError) as exc:
            logger.warning("Профиль %s недоступен: %s", key, exc)
            return None

        user_full = full.full_user
        level = _level(user_full)
        nft_gifts, on_sale, hidden = await self._count_nft_gifts(entity, user_full)

        profile = OwnerProfile(
            username=getattr(entity, "username", None) or key,
            nft_gifts=nft_gifts,
            level=level,
            hidden=hidden,
            user_id=getattr(entity, "id", None),
            is_premium=bool(getattr(entity, "premium", False)),
            paid_message_stars=_paid_message_stars(user_full),
            first_name=getattr(entity, "first_name", None) or "",
            last_name=getattr(entity, "last_name", None) or "",
            about=getattr(user_full, "about", None) or "",
            on_sale=on_sale,
            seen_days=_seen_days(entity),
            online=_online(entity),
            has_photo=_has_photo(entity),
            has_channel=_has(user_full, ("personal_channel_id",)),
            has_business=_has(user_full, (
                "business_work_hours", "business_location", "business_intro",
                "business_greeting_message", "business_away_message",
            )),
            has_birthday=_has(user_full, ("birthday",)),
        )
        if len(self._cache) >= CACHE_MAX:
            self._cache.clear()  # проще обнулить, чем вести LRU ради процесса-одиночки
        self._cache[key] = (monotonic(), profile)
        return profile

    async def _count_nft_gifts(self, entity, user_full) -> tuple[int, int, bool]:
        """Подарки продавца: сколько всего и сколько выставлено на маркет.

        Видимая витрина показывает не всё: выставленные на продажу и убранные
        из профиля в чужой список не попадают. Поэтому берём ещё и счётчик из
        самого профиля и оставляем большее из двух — иначе продавец с тремя
        подарками выглядел как продавец с одним.

        hidden=True — витрину не отдали и посчитать нечем.
        """
        request = getattr(functions.payments, "GetSavedStarGiftsRequest", None)
        if request is None:
            # Старая telethon без API подарков — работаем по счётчику из профиля
            count = _first_int(user_full, ("stargifts_count", "star_gifts_count"))
            if count is None:
                logger.error("Обнови telethon: pip install -U telethon")
            return (count or 0), 0, count is None

        try:
            pages = await self._gift_pages(request, entity)
        except (RPCError, TypeError) as exc:
            logger.debug("Витрина подарков @%s закрыта: %s", getattr(entity, "username", "?"), exc)
            # Фолбэк: счётчик из профиля, если он там есть
            count = _first_int(user_full, ("stargifts_count", "star_gifts_count"))
            return (count or 0), 0, count is None

        unique = on_sale = shown = 0
        for result in pages:
            for saved in getattr(result, "gifts", []):
                shown += 1
                gift = getattr(saved, "gift", None)
                if type(gift).__name__ != "StarGiftUnique":
                    continue
                unique += 1
                if _is_listed(gift):
                    on_sale += 1

        # Считаем только уникальные (NFT). Счётчик из профиля сюда не годится:
        # он включает и обычные подарки, и продавец с одним NFT выглядел как
        # продавец с двумя. Выставленные на маркет добавит market_watcher —
        # из витрины они пропадают, а он их видит.
        logger.debug(
            "Подарки @%s: в витрине %s, из них NFT %s (на продаже %s)",
            getattr(entity, "username", "?"), shown, unique, on_sale,
        )
        return unique, on_sale, False


    async def _gift_pages(self, request, entity) -> list:
        """Все страницы витрины, а не только первая.

        `exclude_hosted` убирает подарки, которые лишь гостят в профиле и
        принадлежат другим. Флаг новый, поэтому при отказе повторяем без него.
        """
        pages, offset = [], ""
        for _ in range(GIFTS_PAGES):
            try:
                page = await self.client(
                    request(peer=entity, offset=offset, limit=GIFTS_PAGE,
                            exclude_hosted=True)
                )
            except TypeError:
                page = await self.client(
                    request(peer=entity, offset=offset, limit=GIFTS_PAGE)
                )
            pages.append(page)

            offset = getattr(page, "next_offset", "") or ""
            if not offset or not getattr(page, "gifts", None):
                break
        return pages


def _online(entity) -> bool:
    """Продавец прямо сейчас в телефоне.

    Одного `seen_days == 0` мало: у того, кто выходил из сети двадцать часов
    назад, дней тоже ноль. Считаем в сети только явный статус «онлайн» и тех,
    кто вышел минуту-две назад — Telegram показывает их как «был только что».
    """
    status = getattr(entity, "status", None)
    name = type(status).__name__
    if name == "UserStatusOnline":
        return True
    if name != "UserStatusOffline":
        return False  # «недавно», «на неделе» — точного времени нет

    was = getattr(status, "was_online", None)
    if was is None:
        return False
    return (datetime.now(timezone.utc) - was).total_seconds() <= ONLINE_GRACE


def _has(user_full, fields: tuple[str, ...]) -> bool:
    """Заполнено ли хоть одно из полей профиля."""
    return any(getattr(user_full, field, None) is not None for field in fields)


def _has_photo(entity) -> bool:
    """Стоит ли аватарка. У профиля без неё Telegram отдаёт пустой объект,
    а не None — и проверка «не None» пропускала всех подряд."""
    photo = getattr(entity, "photo", None)
    if photo is None:
        return False
    return "Empty" not in type(photo).__name__


def _seen_days(entity) -> int | None:
    """Сколько дней назад продавец заходил. None — статус скрыт настройками.

    Точное время даёт только UserStatusOffline, остальные статусы — «недавно»,
    «на неделе», «в этом месяце»; переводим их в верхнюю границу интервала.
    """
    status = getattr(entity, "status", None)
    name = type(status).__name__
    if name == "UserStatusOnline":
        return 0
    if name == "UserStatusRecently":
        return 1
    if name == "UserStatusLastWeek":
        return 7
    if name == "UserStatusLastMonth":
        return 30
    if name == "UserStatusOffline":
        was = getattr(status, "was_online", None)
        if was is None:
            return None
        delta = datetime.now(timezone.utc) - was
        return max(0, delta.days)
    return None


def _is_listed(gift) -> bool:
    """Подарок сейчас выставлен на продажу — у него проставлена цена перепродажи."""
    if getattr(gift, "resell_amount", None):
        return True
    return isinstance(getattr(gift, "resell_stars", None), int)


def _paid_message_stars(user_full) -> int:
    """Сколько звёзд стоит написать этому человеку. 0 — пишут бесплатно."""
    stars = _first_int(
        user_full, ("send_paid_messages_stars", "paid_messages_stars", "charge_stars")
    )
    return stars or 0


def _level(user_full) -> int | None:
    """Уровень телеграм-рейтинга. Лежит внутри stars_rating, отсюда вложенный поиск."""
    for container in ("stars_rating", "stars_rating_pending", "profile_rating"):
        rating = getattr(user_full, container, None)
        if rating is not None:
            level = _first_int(rating, ("level",))
            if level is not None:
                return level
    level = _first_int(user_full, LEVEL_FIELDS)
    if level is None:
        logger.debug("Уровень не найден в профиле, фильтр по уровню пропущен")
    return level


def _first_int(obj, names: tuple[str, ...]) -> int | None:
    for name in names:
        value = getattr(obj, name, None)
        if isinstance(value, int):
            return value
    return None
