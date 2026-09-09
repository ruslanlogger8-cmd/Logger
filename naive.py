"""Насколько продавец не разбирается в подарках.

Логгер ищет не любой лот, а человека, который случайно оказался с NFT на
руках: подарили, он решил продать и цену взял с потолка. С таким разговор
короткий и покупка дешёвая. Профессионала же видно сразу — и по профилю, и по
тому, как выставлена цена.

Здесь всё, что Telegram про человека отдаёт, сводится в одно число 0-100.
Ничего не отсекается: оценка только сортирует поток, чтобы самые «зелёные»
продавцы уходили в темы первыми.
"""
from __future__ import annotations

# Вес каждого признака. Сумма положительных — 100, штрафы уводят вниз
WEIGHTS = {
    "no_premium": 12,      # Premium есть почти у каждого, кто торгует
    "low_level": 12,       # уровень аккаунта поднимают подарками и звёздами
    "few_gifts": 18,       # один-два подарка — это подарили, а не собирал
    "single_lot": 15,      # на маркете он один, распродажи коллекции нет
    "cheap": 25,           # просит меньше флора: цену не смотрел
    "empty_about": 8,      # пустое «о себе» — не витрина магазина
    "new_account": 10,     # аккаунт недавний, опыта сделок неоткуда взять
}
TRADER_PENALTY = 40        # в профиле род занятий: скупка, гарант, маркет
NO_PHOTO_PENALTY = 10      # без аватарки чаще магазины и боты
# Оформленный профиль: свой канал, часы работы, адрес, день рождения. Человек,
# который всё это завёл, телеграм знает хорошо — и цену подарка тоже
CHANNEL_PENALTY = 20
BUSINESS_PENALTY = 20
BIRTHDAY_PENALTY = 5

HIGH = 70   # «совсем зелёный»
MID = 45    # «похоже на новичка»


def _cheap_points(price_stars: int, floor_stars: int | None) -> int:
    """Скидка ко флору коллекции. Дороже флора — нулём, но не в минус.

    Флор неизвестен — признак просто не участвует: врать оценкой хуже, чем
    посчитать её по остальным.
    """
    if not floor_stars or not price_stars:
        return 0
    discount = 1 - price_stars / floor_stars
    if discount >= 0.3:
        return WEIGHTS["cheap"]
    if discount >= 0.15:
        return int(WEIGHTS["cheap"] * 0.7)
    if discount >= 0.05:
        return int(WEIGHTS["cheap"] * 0.4)
    if discount > 0:
        return int(WEIGHTS["cheap"] * 0.2)
    return 0


def score(owner, listing=None, floor_stars: int | None = None) -> int:
    """0-100: чем больше, тем меньше человек понимает, что продаёт."""
    if owner is None:
        return 0

    points = 0
    if not getattr(owner, "is_premium", False):
        points += WEIGHTS["no_premium"]

    level = getattr(owner, "level", None)
    if level is not None and level <= 1:
        points += WEIGHTS["low_level"]

    gifts = getattr(owner, "nft_gifts", None)
    if gifts is not None:
        if gifts <= 2:
            points += WEIGHTS["few_gifts"]
        elif gifts <= 5:
            points += WEIGHTS["few_gifts"] // 2

    on_sale = getattr(owner, "on_sale", None)
    if on_sale is not None and on_sale <= 1:
        points += WEIGHTS["single_lot"]

    if listing is not None:
        points += _cheap_points(getattr(listing, "price_stars", 0), floor_stars)

    if not (getattr(owner, "about", "") or "").strip():
        points += WEIGHTS["empty_about"]

    from account_age import is_new

    if is_new(getattr(owner, "user_id", None)):
        points += WEIGHTS["new_account"]

    from traders import looks_like_trader

    if looks_like_trader(
        getattr(owner, "username", "") or "",
        getattr(owner, "first_name", "") or "",
        getattr(owner, "last_name", "") or "",
        getattr(owner, "about", "") or "",
    ):
        points -= TRADER_PENALTY
    if not getattr(owner, "has_photo", True):
        points -= NO_PHOTO_PENALTY
    if getattr(owner, "has_channel", False):
        points -= CHANNEL_PENALTY
    if getattr(owner, "has_business", False):
        points -= BUSINESS_PENALTY
    if getattr(owner, "has_birthday", False):
        points -= BIRTHDAY_PENALTY

    return max(0, min(100, points))


def label(value: int) -> str:
    """Подпись для карточки. Пусто — показывать нечего, продавец обычный."""
    if value >= HIGH:
        return "совсем не в теме"
    if value >= MID:
        return "похоже на новичка"
    return ""


def hopeless(value: int) -> bool:
    """Тот самый продавец: подарками не интересуется и цену не смотрел."""
    return value >= HIGH
