"""Профили: наборы фильтров, каждый со своим адресом доставки.

Один логгер обслуживает несколько тем: «дешёвые», «дорогие», «новички» и так
далее. Каждый лот прогоняется через все профили и уходит в те, что подошли.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

# На сколько раздвигаются рамки, когда лента молчит
RELAX_GIFTS = 7
RELAX_LEVEL = 2


@dataclass(frozen=True)
class Profile:
    name: str
    chat_id: str = ""          # пусто — берётся общий CHAT_ID
    thread_id: int | None = None  # тема форума в супергруппе
    emoji: str = ""            # обычный эмодзи перед названием
    emoji_id: str = ""         # id премиум-эмодзи, если бот умеет их слать
    min_num: int = 0              # номер экземпляра из ссылки t.me/nft/Slug-<num>
    max_num: int = 0              # 0 — без верхней границы
    min_price: int = 0
    max_price: int = 0            # 0 — без потолка
    min_price_ton: float = 0.0    # цена самого лота в TON
    max_price_ton: float = 0.0    # 0 — без потолка
    min_value_ton: float = 0.0    # настоящая цена подарка в TON (оценка/флор)
    max_value_ton: float = 0.0    # 0 — без потолка
    min_floor_ton: float = 0.0
    backdrop_keywords: list[str] = field(default_factory=list)
    model_keywords: list[str] = field(default_factory=list)
    owner_gifts_range: tuple[int, int] = (0, 10_000)
    owner_level_range: tuple[int, int] = (0, 10_000)
    max_rarity_permille: int = 0  # самый редкий атрибут не реже N‰; 0 — не важно
    has_username: bool = False    # у продавца должен быть @ник, иначе не написать
    new_account: bool = False     # аккаунт заведён недавно — торгового опыта нет
    free_messages: bool = False   # брать только тех, кому можно писать бесплатно
    only_stars: bool = False      # брать только лоты, выставленные за звёзды
    female_only: bool = False     # женское имя в нике или в имени профиля
    has_photo: bool = False       # у продавца стоит аватарка
    russian_only: bool = False    # русскоязычный продавец
    first_sale: bool = False      # у продавца это единственный лот на маркете
    new_seller: bool = False      # логгер этого продавца ещё ни разу не показывал
    # Оценка «не в теме» (naive.py) не ниже этой: 0 — порога нет, 45 — новичок,
    # 70 — человек, который явно не понимает, что продаёт
    min_naive: int = 0
    no_traders: bool = False      # отсеять тех, кто сам заявил, что торгует
    stale: bool = False           # тема для лотов, которые давно висят
    private: bool = False         # лоты этой темы уходят в личку, а не в группу
    vip_free: bool = False        # тему VIP не забирает: занять может любой
    # Копии карточки: та же находка уходит ещё и сюда, (чат, тема)
    mirror: tuple[tuple[str, int | None], ...] = ()
    max_seen_days: int = 0        # заходил не позже N дней назад; 0 — не важно
    online_now: bool = False      # продавец прямо сейчас в сети
    max_floor_ratio: float = 0.0  # цена лота не выше флора × это; 0 — не важно
    # Цена лота не выше настоящей цены подарка × это: 0.9 — скидка от 10%.
    # Так ловится продавец, который сам не знает, сколько его подарок стоит
    max_value_ratio: float = 0.0
    max_offer_stars: int = 0      # минимальный оффер продавца не выше N; 0 — не важно

    def matches_num(self, num: int) -> bool:
        if num < self.min_num:
            return False
        return self.max_num <= 0 or num <= self.max_num

    def matches_price(self, stars: int) -> bool:
        if stars < self.min_price:
            return False
        return self.max_price <= 0 or stars <= self.max_price

    def matches_price_ton(self, ton: float | None) -> bool:
        """Цена лота в TON. Вилка не задана — пропускаем всё."""
        if self.min_price_ton <= 0 and self.max_price_ton <= 0:
            return True
        if not ton:
            return False  # цену в TON не знаем — в вилку не попадаем
        if ton < self.min_price_ton:
            return False
        return self.max_price_ton <= 0 or ton <= self.max_price_ton

    def matches_value_ton(self, ton: float | None) -> bool:
        """Настоящая цена подарка, а не ценник продавца на маркете.

        Продавец может просить сколько угодно — темы делим по тому, сколько
        подарок стоит на самом деле: оценка Telegram, иначе флор коллекции.
        """
        if self.min_value_ton <= 0 and self.max_value_ton <= 0:
            return True
        if not ton:
            return False  # настоящую цену не знаем — в вилку не попадаем
        if ton < self.min_value_ton:
            return False
        return self.max_value_ton <= 0 or ton <= self.max_value_ton

    def wants_value_ton(self) -> bool:
        return self.min_value_ton > 0 or self.max_value_ton > 0

    def matches_currency(self, stars_native: bool) -> bool:
        return bool(stars_native) or not self.only_stars

    def matches_floor(self, floor_ton: float | None) -> bool:
        if self.min_floor_ton <= 0 or floor_ton is None:
            return True
        return floor_ton >= self.min_floor_ton

    def matches_rarity(self, permille: int) -> bool:
        """Цену на вторичке задаёт самый редкий атрибут — по нему и отбираем."""
        if self.max_rarity_permille <= 0:
            return True
        if permille <= 0:
            return False  # редкость неизвестна — сравнивать не с чем
        return permille <= self.max_rarity_permille

    def matches_offer(self, offer_min_stars: int | None) -> bool:
        """Продавец готов рассмотреть оффер не дороже нашего порога."""
        if self.max_offer_stars <= 0:
            return True
        if not offer_min_stars:
            return False  # порог оффера неизвестен — не наш случай
        return offer_min_stars <= self.max_offer_stars

    def matches_discount(self, price_stars: int, floor_stars: int | None) -> bool:
        """Лот не дороже флора: такой продавец и правда хочет продать.

        Флор неизвестен — не отсеиваем: иначе сбой в одной коллекции обрубает
        весь поток, как это уже было с фильтрами по продавцу.
        """
        if self.max_floor_ratio <= 0 or not floor_stars:
            return True
        return price_stars <= floor_stars * self.max_floor_ratio

    def matches_value_ratio(
        self, price_ton: float | None, value_ton: float | None
    ) -> bool:
        """Продаёт ли он заметно дешевле, чем подарок стоит на самом деле.

        Оценки нет — не отсеиваем: половина коллекций её не отдаёт, и жёсткость
        тут обрубила бы поток, как когда-то фильтры по продавцу.
        """
        if self.max_value_ratio <= 0 or not value_ton or not price_ton:
            return True
        return price_ton <= value_ton * self.max_value_ratio

    def matches_text(self, keywords: list[str], value: str) -> bool:
        if not keywords:
            return True
        lowered = value.lower()
        return any(keyword in lowered for keyword in keywords)

    def reject_reason(self, profile, name_hint: str = "") -> str | None:
        """На каком фильтре отсеялся продавец. None — прошёл.

        Нужен, чтобы видеть, какой именно фильтр съедает поток: одного «мимо»
        для этого мало, а фильтров по продавцу уже девять.
        """
        if profile is None:
            # Проверять нечем: имя из подписи лота ничего не решает, потому что
            # уровень, подарки и статус всё равно останутся неизвестными
            return "профиль закрыт" if self.requires_owner() else None
        if self.female_only and not self.looks_female(profile, name_hint):
            return "не женское имя"
        if self.has_photo and not getattr(profile, "has_photo", False):
            return "нет аватарки"
        if self.russian_only and not self.looks_russian(profile, name_hint):
            return "не русскоязычный"
        if self.has_username and not (getattr(profile, "username", "") or "").strip():
            return "нет @ника"
        if self.new_account:
            from account_age import is_new

            if not is_new(getattr(profile, "user_id", None)):
                return "аккаунт не новый"
        if self.online_now and not getattr(profile, "online", False):
            return "не в сети"
        if self.free_messages and getattr(profile, "paid_message_stars", 0):
            return "сообщения платные"
        if self.first_sale and not getattr(profile, "first_sale", True):
            return "уже торгует"
        if self.no_traders:
            from traders import looks_like_trader

            if looks_like_trader(*self._person(profile, name_hint)):
                return "торгует подарками"
        if self.max_seen_days > 0:
            seen = getattr(profile, "seen_days", None)
            if seen is None or seen > self.max_seen_days:
                return "давно не заходил"
        if getattr(profile, "hidden", False):
            return "витрина закрыта"
        gifts = getattr(profile, "nft_gifts", 0)
        if not self.owner_gifts_range[0] <= gifts <= self.owner_gifts_range[1]:
            return "подарков не столько"
        if not profile.fits(self.owner_gifts_range, self.owner_level_range):
            return "уровень не тот"
        return None

    def matches_owner(self, profile, name_hint: str = "") -> bool:
        """profile — OwnerProfile или None (профиль закрыт).

        Закрытый профиль не проходит: если тема отбирает по продавцу, а
        проверить его нечем — лот мимо. Иначе фильтры по уровню, количеству
        подарков и платным сообщениям молча пропускали кого угодно.

        Решение принимает `reject_reason` — одно место, чтобы отбор и его
        объяснение не разъехались.
        """
        return self.reject_reason(profile, name_hint) is None

    @staticmethod
    def _person(profile, name_hint: str = "") -> tuple[str, ...]:
        """Всё, по чему судим о продавце: подпись лота, ник, имя, «о себе»."""
        return (
            name_hint,
            getattr(profile, "username", "") or "",
            getattr(profile, "first_name", "") or "",
            getattr(profile, "last_name", "") or "",
            getattr(profile, "about", "") or "",
        )

    @classmethod
    def looks_female(cls, profile, name_hint: str = "") -> bool:
        """Девушка ли продавец.

        Имя и женские слова ищем всюду, фамилию по окончанию — только в нике,
        имени и фамилии: в «о себе» на «-ина» кончается каждое второе слово.
        """
        from names import is_female

        hint, username, first, last, about = cls._person(profile, name_hint)
        if is_female(hint, username, first, last, about):
            return True
        return is_female(username, first, last, surnames=True)

    @classmethod
    def looks_russian(cls, profile, name_hint: str = "") -> bool:
        from names import is_russian

        return is_russian(*cls._person(profile, name_hint))

    def relaxed(self) -> "Profile":
        """Та же тема, но с раздвинутыми рамками по продавцу.

        Нужна, когда лента молчит: лучше показать чуть более опытного продавца,
        чем не показать никого. Всё остальное — ник, язык, перекупы, повторы —
        остаётся как было.
        """
        from dataclasses import replace

        gifts_lo, gifts_hi = self.owner_gifts_range
        level_lo, level_hi = self.owner_level_range
        return replace(
            self,
            owner_gifts_range=(gifts_lo, gifts_hi + RELAX_GIFTS),
            owner_level_range=(level_lo, level_hi + RELAX_LEVEL),
        )

    def requires_owner(self) -> bool:
        """Тема отбирает по продавцу — значит, без его профиля решать нельзя."""
        return self.wants_owner_check()

    def wants_owner_check(self) -> bool:
        return (
            self.has_username
            or self.has_photo
            or self.new_account
            or self.free_messages
            or self.female_only
            or self.russian_only
            or self.first_sale
            or self.no_traders
            or self.online_now
            or self.max_seen_days > 0
            or self.owner_gifts_range != (0, 10_000)
            or self.owner_level_range != (0, 10_000)
        )


def _range(raw, default: tuple, cast=int) -> tuple:
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        return cast(raw[0]), cast(raw[1])
    return default


def _keywords(raw) -> list[str]:
    if isinstance(raw, str):
        raw = [part.strip() for part in raw.split(",")]
    if not isinstance(raw, (list, tuple)):
        return []
    cleaned = [str(item).strip().lower() for item in raw if str(item).strip()]
    return [] if cleaned in ([], ["*"], ["any"]) else cleaned


def profile_from_dict(data: dict, index: int) -> Profile:
    # "num": [1000, 10000] либо отдельные min_num / max_num
    num_range = _range(data.get("num"), (int(data.get("min_num", 0)), int(data.get("max_num", 0))))
    # "price_ton": [1, 15] либо отдельные min_price_ton / max_price_ton
    ton_range = _range(
        data.get("price_ton"),
        (float(data.get("min_price_ton", 0)), float(data.get("max_price_ton", 0))),
        float,
    )

    # "value_ton": [0, 5] — вилка по настоящей цене подарка, не по ценнику лота
    value_range = _range(
        data.get("value_ton"),
        (float(data.get("min_value_ton", 0)), float(data.get("max_value_ton", 0))),
        float,
    )

    return Profile(
        name=str(data.get("name") or f"Профиль {index}"),
        chat_id=str(data.get("chat_id") or ""),
        thread_id=int(data["thread_id"]) if data.get("thread_id") else None,
        emoji=str(data.get("emoji") or ""),
        emoji_id=str(data.get("emoji_id") or ""),
        min_num=num_range[0],
        max_num=num_range[1],
        min_price=int(data.get("min_price", 0)),
        max_price=int(data.get("max_price", 0)),
        min_price_ton=ton_range[0],
        max_price_ton=ton_range[1],
        min_value_ton=value_range[0],
        max_value_ton=value_range[1],
        min_floor_ton=float(data.get("min_floor_ton", 0)),
        backdrop_keywords=_keywords(data.get("backdrop")),
        model_keywords=_keywords(data.get("model")),
        owner_gifts_range=_range(data.get("owner_gifts"), (0, 10_000)),
        owner_level_range=_range(data.get("owner_level"), (0, 10_000)),
        max_rarity_permille=int(data.get("max_rarity_permille", 0)),
        has_username=bool(data.get("has_username", False)),
        has_photo=bool(data.get("has_photo", False)),
        max_value_ratio=float(data.get("max_value_ratio", 0) or 0),
        new_seller=bool(data.get("new_seller", False)),
        min_naive=int(data.get("min_naive", 0) or 0),
        new_account=bool(data.get("new_account", False)),
        free_messages=bool(data.get("free_messages", False)),
        only_stars=bool(data.get("only_stars", False)),
        female_only=bool(data.get("female_only", False)),
        russian_only=bool(data.get("russian_only", False)),
        first_sale=bool(data.get("first_sale", False)),
        no_traders=bool(data.get("no_traders", False)),
        stale=bool(data.get("stale", False)),
        private=bool(data.get("private", False)),
        vip_free=bool(data.get("vip_free", False)),
        mirror=_mirror(data.get("mirror")),
        max_seen_days=int(data.get("max_seen_days", 0)),
        online_now=bool(data.get("online_now", False)),
        max_floor_ratio=float(data.get("max_floor_ratio", 0)),
        max_offer_stars=int(data.get("max_offer_stars", 0)),
    )


def _mirror(raw) -> tuple[tuple[str, int | None], ...]:
    """Куда ещё слать ту же карточку: список из {chat_id, thread_id}."""
    if not isinstance(raw, list):
        return ()

    targets = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        chat = str(item.get("chat_id", "") or "").strip()
        if not chat:
            continue
        thread = item.get("thread_id")
        targets.append((chat, int(thread) if thread else None))
    return tuple(targets)


def load_profiles(path: Path, raw_json: str = "") -> list[Profile]:
    """Профили из JSON-строки или файла. Пусто — работаем без профилей."""
    payload = raw_json.strip()
    if not payload and path.exists():
        payload = path.read_text(encoding="utf-8")
    if not payload.strip():
        return []

    try:
        data = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Профили: битый JSON ({exc})") from exc

    if isinstance(data, dict):
        data = data.get("profiles", [])
    if not isinstance(data, list):
        raise RuntimeError("Профили: ожидался список")

    profiles = [profile_from_dict(item, i) for i, item in enumerate(data, 1) if item]
    logger.info("Профилей загружено: %s (%s)", len(profiles), ", ".join(p.name for p in profiles))
    return profiles
