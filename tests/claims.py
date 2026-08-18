"""Захват лота: кто занял, когда и в каком сообщении.

Занятый лот больше никому не достаётся. Частота ограничена скользящим окном:
не больше N захватов за последние M секунд.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS claims (
    slug        TEXT PRIMARY KEY,
    user_id     INTEGER NOT NULL,
    username    TEXT NOT NULL DEFAULT '',
    chat_id     TEXT NOT NULL DEFAULT '',
    message_id  INTEGER,
    claimed_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_claims_user ON claims(user_id, claimed_at);

-- Чем закончился разговор с продавцом: 'sold' — продал, 'no' — не продал
CREATE TABLE IF NOT EXISTS outcomes (
    slug     TEXT PRIMARY KEY,
    user_id  INTEGER NOT NULL,
    result   TEXT NOT NULL,
    at       TEXT NOT NULL
);
"""

# Занятый лот без отметки — дыра в статистике, поэтому о нём напоминаем один раз
REMIND_COLUMN = "ALTER TABLE claims ADD COLUMN reminded INTEGER NOT NULL DEFAULT 0"

# Ссылка на лот в карточке — при захвате её убираем из канала
LINK_RE = re.compile(r'<a href="[^"]*">(.*?)</a>', re.DOTALL)


@dataclass(frozen=True)
class Claim:
    slug: str
    user_id: int
    username: str
    claimed_at: datetime

    @property
    def mention(self) -> str:
        return f"@{self.username}" if self.username else str(self.user_id)


class ClaimStore:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        columns = {row["name"] for row in self.conn.execute("PRAGMA table_info(claims)")}
        if "reminded" not in columns:
            self.conn.execute(REMIND_COLUMN)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def get(self, slug: str) -> Claim | None:
        row = self.conn.execute(
            "SELECT * FROM claims WHERE slug = ?", (slug,)
        ).fetchone()
        return _to_claim(row) if row else None

    def claim(
        self,
        slug: str,
        user_id: int,
        username: str = "",
        chat_id: str = "",
        message_id: int | None = None,
    ) -> Claim | None:
        """Занять лот. None — уже занят кем-то (в том числе этим же человеком)."""
        now = _utcnow()
        cursor = self.conn.execute(
            "INSERT OR IGNORE INTO claims(slug, user_id, username, chat_id,"
            " message_id, claimed_at) VALUES (?,?,?,?,?,?)",
            (slug, user_id, username, chat_id, message_id, _iso(now)),
        )
        self.conn.commit()
        if cursor.rowcount == 0:
            return None
        return Claim(slug, user_id, username, now)

    def release(self, slug: str) -> bool:
        cursor = self.conn.execute("DELETE FROM claims WHERE slug = ?", (slug,))
        self.conn.commit()
        return cursor.rowcount > 0

    def recent_count(self, user_id: int, window_seconds: int) -> int:
        edge = _utcnow() - timedelta(seconds=window_seconds)
        row = self.conn.execute(
            "SELECT COUNT(*) AS taken FROM claims WHERE user_id = ? AND claimed_at > ?",
            (user_id, _iso(edge)),
        ).fetchone()
        return row["taken"]

    def wait_seconds(self, user_id: int, window_seconds: int, limit: int) -> int:
        """Через сколько секунд освободится слот. 0 — можно занимать сейчас."""
        rows = self.conn.execute(
            "SELECT claimed_at FROM claims WHERE user_id = ?"
            " ORDER BY claimed_at DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
        if len(rows) < limit:
            return 0

        oldest = _parse(rows[-1]["claimed_at"])
        free_at = oldest + timedelta(seconds=window_seconds)
        left = (free_at - _utcnow()).total_seconds()
        return max(0, int(left) + 1)

    def by_user(self, user_id: int, limit: int = 20) -> list[Claim]:
        rows = self.conn.execute(
            "SELECT * FROM claims WHERE user_id = ? ORDER BY claimed_at DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
        return [_to_claim(row) for row in rows]

    def total(self) -> int:
        return self.conn.execute("SELECT COUNT(*) AS n FROM claims").fetchone()["n"]

    # --- исход разговора с продавцом ---

    def mark_outcome(self, slug: str, user_id: int, result: str) -> None:
        """Отметить исход. Повторная отметка перезаписывает прежнюю."""
        self.conn.execute(
            "INSERT INTO outcomes(slug, user_id, result, at) VALUES (?,?,?,?)"
            " ON CONFLICT(slug) DO UPDATE SET result = excluded.result,"
            " at = excluded.at",
            (slug, user_id, result, _iso(_utcnow())),
        )
        self.conn.commit()

    def outcome(self, slug: str) -> str | None:
        row = self.conn.execute(
            "SELECT result FROM outcomes WHERE slug = ?", (slug,)
        ).fetchone()
        return row["result"] if row else None

    def unmarked(self, older_than_minutes: int, limit: int = 20) -> list[Claim]:
        """Занятые лоты без отметки исхода, о которых ещё не напоминали."""
        edge = _utcnow() - timedelta(minutes=older_than_minutes)
        rows = self.conn.execute(
            "SELECT c.* FROM claims c LEFT JOIN outcomes o ON o.slug = c.slug"
            " WHERE o.slug IS NULL AND c.reminded = 0 AND c.claimed_at <= ?"
            " ORDER BY c.claimed_at LIMIT ?",
            (_iso(edge), limit),
        ).fetchall()
        return [_to_claim(row) for row in rows]

    def mark_reminded(self, slug: str) -> None:
        self.conn.execute("UPDATE claims SET reminded = 1 WHERE slug = ?", (slug,))
        self.conn.commit()

    def clear_outcomes(self) -> int:
        """Стереть все отметки исходов. Отдаёт, сколько было стёрто.

        Сами захваты не трогаем: лот, который уже показывали, не должен
        всплыть заново. Обнуляется только статистика продаж.
        """
        cursor = self.conn.execute("DELETE FROM outcomes")
        self.conn.execute("UPDATE claims SET reminded = 0")
        self.conn.commit()
        return cursor.rowcount

    def outcomes(self) -> dict[str, str]:
        """Все отмеченные исходы: слаг и результат ('sold' либо 'no')."""
        rows = self.conn.execute("SELECT slug, result FROM outcomes").fetchall()
        return {row["slug"]: row["result"] for row in rows}


def strip_links(html_text: str) -> str:
    """Убираем ссылку на подарок — занятый лот в канале больше не кликается."""
    return LINK_RE.sub(r"\1", html_text)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def _parse(value: str) -> datetime:
    moment = datetime.fromisoformat(value)
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _to_claim(row: sqlite3.Row) -> Claim:
    return Claim(
        slug=row["slug"],
        user_id=row["user_id"],
        username=row["username"],
        claimed_at=_parse(row["claimed_at"]),
    )
