"""Строка сессии логгера рядом с базой: её кладёт вход через бота.

Раньше сессия жила только в переменной SESSION_STRING. Когда Telegram её
отзывал, логгер молчал до тех пор, пока строку не добудут на компьютере и не
впишут руками. Файл на томе решает это: вход делается прямо в боте, строка
переживает перезапуск, а SESSION_STRING остаётся запасным вариантом.
"""
from __future__ import annotations

import logging
from contextlib import suppress
from pathlib import Path

logger = logging.getLogger(__name__)

FILE_NAME = "session.txt"

# Код из Telegram, присланный в чат обычным числом, Telegram гасит сам.
# Поэтому просим писать его с разделителями и чистим сами
DIGITS = "0123456789"


def session_path(db_path: Path) -> Path:
    """Рядом с базой — значит на том же томе, что переживает редеплой."""
    return Path(db_path).parent / FILE_NAME


# Сколько строк держим про запас: одна умирает — логгер встаёт на следующую
MAX_SAVED = 3


def load_all(db_path: Path) -> list[str]:
    """Все сохранённые строки, свежая первой."""
    try:
        raw = session_path(db_path).read_text()
    except OSError:
        return []
    return [line.strip() for line in raw.splitlines() if line.strip()]


def load_saved(db_path: Path) -> str:
    """Самая свежая строка. Пусто — входа ещё не было."""
    saved = load_all(db_path)
    return saved[0] if saved else ""


def save(db_path: Path, session_string: str) -> Path:
    """Новая строка встаёт первой, прежние остаются запасными."""
    path = session_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    fresh = session_string.strip()
    kept = [raw for raw in load_all(db_path) if raw != fresh]
    path.write_text("\n".join([fresh] + kept[: MAX_SAVED - 1]) + "\n")
    logger.info("Сессия сохранена: %s (запасных %s)", path, len(kept[: MAX_SAVED - 1]))
    return path


def drop(db_path: Path, session_string: str) -> bool:
    """Убрать отозванную строку, запасные не трогая."""
    saved = load_all(db_path)
    left = [raw for raw in saved if raw != session_string.strip()]
    if len(left) == len(saved):
        return False

    path = session_path(db_path)
    if left:
        path.write_text("\n".join(left) + "\n")
    else:
        with suppress(OSError):
            path.unlink()
    logger.warning("Отозванную строку убрал, осталось запасных: %s", len(left))
    return True


def clear(db_path: Path) -> bool:
    path = session_path(db_path)
    try:
        path.unlink()
    except OSError:
        return False
    return True


def sessions_for(config) -> list[str]:
    """Все строки для попыток входа: сперва добытые ботом, потом из переменной."""
    out = load_all(config.db_path)
    out += [raw for raw in config.session_strings if raw and raw not in out]
    return out


def clean_code(raw: str) -> str:
    """Из «1-2-3-4-5» и «1 2 3 4 5» делаем код."""
    return "".join(ch for ch in raw if ch in DIGITS)
