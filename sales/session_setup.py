"""Строка сессии логгера рядом с базой: её кладёт вход через бота.

Раньше сессия жила только в переменной SESSION_STRING. Когда Telegram её
отзывал, логгер молчал до тех пор, пока строку не добудут на компьютере и не
впишут руками. Файл на томе решает это: вход делается прямо в боте, строка
переживает перезапуск, а SESSION_STRING остаётся запасным вариантом.
"""
from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger(__name__)

FILE_NAME = "session.txt"

# Код из Telegram, присланный в чат обычным числом, Telegram гасит сам.
# Поэтому просим писать его с разделителями и чистим сами
DIGITS = "0123456789"


def session_path(db_path: Path) -> Path:
    """Рядом с базой — значит на том же томе, что переживает редеплой."""
    return Path(db_path).parent / FILE_NAME


def load_saved(db_path: Path) -> str:
    try:
        raw = session_path(db_path).read_text().strip()
    except OSError:
        return ""
    return raw


def save(db_path: Path, session_string: str) -> Path:
    path = session_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(session_string.strip())
    logger.info("Сессия сохранена: %s", path)
    return path


def clear(db_path: Path) -> bool:
    path = session_path(db_path)
    try:
        path.unlink()
    except OSError:
        return False
    return True


def sessions_for(config) -> list[str]:
    """Все строки для попыток входа: сперва сохранённая, потом из переменной."""
    saved = load_saved(config.db_path)
    out = [saved] if saved else []
    out += [raw for raw in config.session_strings if raw and raw != saved]
    return out


def clean_code(raw: str) -> str:
    """Из «1-2-3-4-5» и «1 2 3 4 5» делаем код."""
    return "".join(ch for ch in raw if ch in DIGITS)
