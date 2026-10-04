"""Кнопка «Тест»: жив ли логгер и не пора ли переезжать на другой хост.

Сам ответ бота уже значит, что хост работает: упавший процесс не ответит.
Но бот может отвечать и тогда, когда обход маркета встал, — поэтому ещё
смотрим в базу: когда последний раз нашли лот и когда ушла карточка.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

# Круг по маркету идёт минуты; полчаса без единого нового лота — уже не тишина
STALE_MINUTES = 30


@dataclass(frozen=True)
class Health:
    last_found: datetime | None   # последний лот с маркета
    last_sent: datetime | None    # последняя карточка в группу
    now: datetime

    def minutes(self, moment: datetime | None) -> float | None:
        if moment is None:
            return None
        return (self.now - moment).total_seconds() / 60

    @property
    def market_alive(self) -> bool:
        age = self.minutes(self.last_found)
        return age is not None and age < STALE_MINUTES


def _parse(value) -> datetime | None:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def check(path, now: datetime | None = None) -> Health:
    """Читает базу только на чтение: проверка не должна мешать логгеру."""
    now = now or datetime.now(timezone.utc)
    found = sent = None
    if Path(path).exists():
        try:
            conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
            try:
                found = conn.execute("SELECT MAX(found_at) FROM listings").fetchone()[0]
                sent = conn.execute("SELECT MAX(sent_at) FROM listing_hits").fetchone()[0]
            finally:
                conn.close()
        except sqlite3.Error:
            pass
    return Health(_parse(found), _parse(sent), now)


def ago(minutes: float | None) -> str:
    if minutes is None:
        return "ещё не было"
    if minutes < 1:
        return "только что"
    whole = int(minutes)
    if whole < 60:
        return f"{whole} мин назад"
    hours, rest = divmod(whole, 60)
    return f"{hours} ч {rest} мин назад" if rest else f"{hours} ч назад"
