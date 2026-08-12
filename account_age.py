"""Возраст аккаунта по user_id.

Telegram выдаёт номера по возрастанию, поэтому по id видно, когда человек
зарегистрировался. Точной таблицы у Telegram нет, и год здесь всегда
приблизительный — но порядок надёжен: аккаунт с номером 7.9 млрд заведомо
новее, чем с номером 500 млн. Для отбора новичков этого достаточно.

Опорные точки набраны по известным аккаунтам; год считается линейно между
соседними. Если найдёшь точную дату регистрации своего аккаунта — добавь
пару сюда, оценка станет ближе.
"""
from __future__ import annotations

from bisect import bisect_left

# (user_id, год регистрации) — строго по возрастанию id
ANCHORS: list[tuple[int, float]] = [
    (1_000_000, 2013.0),
    (100_000_000, 2015.5),
    (200_000_000, 2017.0),
    (400_000_000, 2018.0),
    (800_000_000, 2020.0),
    (1_200_000_000, 2021.0),
    (2_000_000_000, 2022.0),
    (5_500_000_000, 2023.5),
    (6_500_000_000, 2024.5),
    (7_320_978_699, 2025.0),
    (8_200_000_000, 2026.0),
]

# Аккаунт свежее этого года считаем новым — торгового опыта у него нет
NEW_SINCE = 2025.0


def year(user_id) -> float | None:
    """Примерный год регистрации. None — id нет или он вне таблицы."""
    if not isinstance(user_id, int) or user_id <= 0:
        return None
    if user_id < ANCHORS[0][0] or user_id > ANCHORS[-1][0]:
        # За краями таблицы врать не будем: старее 2013 и новее последней
        # опорной точки — просто «не знаем»
        return None

    ids = [anchor[0] for anchor in ANCHORS]
    index = bisect_left(ids, user_id)
    if ids[index] == user_id:
        return ANCHORS[index][1]

    left_id, left_year = ANCHORS[index - 1]
    right_id, right_year = ANCHORS[index]
    share = (user_id - left_id) / (right_id - left_id)
    return left_year + share * (right_year - left_year)


def is_new(user_id) -> bool:
    """Аккаунт заведён недавно — опыта торговли подарками быть не может."""
    value = year(user_id)
    return value is not None and value >= NEW_SINCE


def label(user_id) -> str:
    """Строка для карточки. Пусто — оценить нечем."""
    value = year(user_id)
    if value is None:
        return ""
    return f"примерно {int(value)} г." + (" — новый" if value >= NEW_SINCE else "")
