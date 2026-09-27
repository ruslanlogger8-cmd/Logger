"""Подписки и заказы в той же SQLite, что и находки логгера."""
from __future__ import annotations

import secrets
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS subscriptions (
    user_id     INTEGER PRIMARY KEY,
    username    TEXT NOT NULL DEFAULT '',
    tariff      TEXT NOT NULL DEFAULT '',
    expires_at  TEXT,                      -- NULL = навсегда
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    kicked      INTEGER NOT NULL DEFAULT 0,
    warned      INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS orders (
    code        TEXT PRIMARY KEY,          -- комментарий к переводу
    user_id     INTEGER NOT NULL,
    tariff      TEXT NOT NULL,
    method      TEXT NOT NULL,             -- stars | ton
    amount      REAL NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending',
    created_at  TEXT NOT NULL,
    paid_at     TEXT
);

CREATE TABLE IF NOT EXISTS known_users (
    user_id     INTEGER PRIMARY KEY,
    username    TEXT NOT NULL DEFAULT '',
    name        TEXT NOT NULL DEFAULT '',
    first_seen  TEXT NOT NULL,
    last_seen   TEXT NOT NULL
);

-- VIP-место: пока оно занято, логи идут без данных продавца и занять лот
-- может только держатель. Место одно, но админ волен выдать его нескольким
CREATE TABLE IF NOT EXISTS vip (
    user_id     INTEGER PRIMARY KEY,
    username    TEXT NOT NULL DEFAULT '',
    source      TEXT NOT NULL DEFAULT '',   -- stars | ton | admin
    expires_at  TEXT,                       -- NULL = навсегда, только от админа
    granted_at  TEXT NOT NULL,
    notified    INTEGER NOT NULL DEFAULT 0  -- сказали, что срок вышел
);

-- Свой текст первого сообщения продавцу: у каждого подписчика свой
CREATE TABLE IF NOT EXISTS pitch_text (
    user_id    INTEGER PRIMARY KEY,
    text       TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Вход за задание: человек разместил рекламу бота и прислал пруфы
CREATE TABLE IF NOT EXISTS tasks (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    username    TEXT NOT NULL DEFAULT '',
    tier        TEXT NOT NULL,
    proof       TEXT NOT NULL DEFAULT '',   -- ссылки и подпись
    photo_id    TEXT NOT NULL DEFAULT '',   -- file_id скриншота
    status      TEXT NOT NULL DEFAULT 'review',  -- review | done | declined
    created_at  TEXT NOT NULL,
    decided_at  TEXT
);

CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status, created_at);

-- Всё, что писали боту в личку: логгер больше ничего не забывает. Раньше
-- сообщение без начатого шага просто пропадало — вместе с заявками
CREATE TABLE IF NOT EXISTS inbox (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL,
    username   TEXT NOT NULL DEFAULT '',
    name       TEXT NOT NULL DEFAULT '',
    text       TEXT NOT NULL DEFAULT '',
    photo_id   TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_inbox_user ON inbox(user_id, created_at);

-- Каждое действие в боте: нажал кнопку, подал заявку, оплатил. Логгер
-- помнит всё — по журналу видно, кто что просил и чем это кончилось
CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL,
    username   TEXT NOT NULL DEFAULT '',
    kind       TEXT NOT NULL,              -- button | message | team | task | ad
    detail     TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_user ON events(user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_events_kind ON events(kind, created_at);

-- Успешные сделки: хозяин отмечает ник продавца, который продал. По ним
-- логгер учится, какие продавцы реально отдают подарки
CREATE TABLE IF NOT EXISTS deals (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    seller     TEXT NOT NULL,             -- ник без @, в нижнем регистре
    marked_by  INTEGER NOT NULL,
    lots       INTEGER NOT NULL DEFAULT 0,  -- сколько его лотов нашлось в логах
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_deals_seller ON deals(seller);

-- Чего ждём от человека: он нажал кнопку и пишет ответ. Раньше это жило
-- только в памяти, и перезапуск бота превращал ответ в молчание
CREATE TABLE IF NOT EXISTS pending (
    user_id    INTEGER PRIMARY KEY,
    kind       TEXT NOT NULL,              -- team | task | ad | pitch | days
    payload    TEXT NOT NULL DEFAULT '',   -- уровень задания и прочее
    created_at TEXT NOT NULL
);

-- Топ тима: заявка на вход в группу работы, её принимает админ
CREATE TABLE IF NOT EXISTS team (
    user_id     INTEGER PRIMARY KEY,
    username    TEXT NOT NULL DEFAULT '',
    note        TEXT NOT NULL DEFAULT '',        -- пара слов о себе
    status      TEXT NOT NULL DEFAULT 'review',  -- review | member | declined
    created_at  TEXT NOT NULL,
    decided_at  TEXT,
    idle_at     TEXT                             -- когда отметили, что не работает
);

CREATE INDEX IF NOT EXISTS idx_team_status ON team(status, created_at);

-- Реклама в боте: оплаченное размещение ждёт текста, потом модерации
CREATE TABLE IF NOT EXISTS ads (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL,
    username     TEXT NOT NULL DEFAULT '',
    plan         TEXT NOT NULL,
    method       TEXT NOT NULL DEFAULT '',    -- stars | ton
    text         TEXT NOT NULL DEFAULT '',
    photo_id     TEXT NOT NULL DEFAULT '',     -- file_id картинки поста
    status       TEXT NOT NULL DEFAULT 'paid', -- paid | review | published | declined
    created_at   TEXT NOT NULL,
    published_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_ads_status ON ads(status, created_at);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status, created_at);
CREATE INDEX IF NOT EXISTS idx_subs_expires ON subscriptions(expires_at);
CREATE INDEX IF NOT EXISTS idx_known_seen ON known_users(last_seen);
CREATE INDEX IF NOT EXISTS idx_vip_expires ON vip(expires_at);
"""


@dataclass(frozen=True)
class Subscription:
    user_id: int
    username: str
    tariff: str
    expires_at: datetime | None
    kicked: bool = False

    @property
    def forever(self) -> bool:
        return self.expires_at is None

    def active(self, now: datetime | None = None) -> bool:
        if self.forever:
            return True
        return self.expires_at > (now or _utcnow())

    def left_label(self) -> str:
        """Сколько осталось. Округляем вверх: выдал на 7 дней — пишем 7, а не 6.

        Между выдачей и подсчётом проходят доли секунды, и округление вниз
        съедало целые сутки.
        """
        if self.forever:
            return "навсегда"
        seconds = (self.expires_at - _utcnow()).total_seconds()
        if seconds <= 0:
            return "истекла"
        if seconds >= 86400:
            return f"{-(-seconds // 86400):.0f} дн."
        return f"{-(-seconds // 3600):.0f} ч."


@dataclass(frozen=True)
class Task:
    """Заявка на вход за задание."""

    id: int
    user_id: int
    username: str
    tier: str
    proof: str
    photo_id: str
    status: str
    created_at: datetime

    @property
    def mention(self) -> str:
        return f"@{self.username}" if self.username else str(self.user_id)


@dataclass(frozen=True)
class TeamMember:
    """Заявка в топ тиму или уже принятый работник."""

    user_id: int
    username: str
    note: str
    status: str
    created_at: datetime
    idle_at: datetime | None = None

    @property
    def mention(self) -> str:
        return f"@{self.username}" if self.username else str(self.user_id)


@dataclass(frozen=True)
class Ad:
    """Оплаченное рекламное размещение."""

    id: int
    user_id: int
    username: str
    plan: str
    method: str
    text: str
    status: str
    created_at: datetime
    photo_id: str = ""

    @property
    def mention(self) -> str:
        return f"@{self.username}" if self.username else str(self.user_id)


@dataclass(frozen=True)
class Vip:
    """Держатель VIP-места."""

    user_id: int
    username: str
    source: str
    expires_at: datetime | None

    @property
    def forever(self) -> bool:
        return self.expires_at is None

    def active(self, now: datetime | None = None) -> bool:
        return self.forever or self.expires_at > (now or _utcnow())

    @property
    def mention(self) -> str:
        return f"@{self.username}" if self.username else str(self.user_id)

    def until_label(self, timezone_name: str = "Europe/Moscow") -> str:
        """«до 10:00 МСК». На завтрашний срок добавляем дату, иначе непонятно."""
        if self.forever:
            return "бессрочно"

        from zoneinfo import ZoneInfo

        try:
            tz = ZoneInfo(timezone_name)
        except Exception:  # неизвестная зона не должна ломать сообщение
            tz = ZoneInfo("UTC")

        local = self.expires_at.astimezone(tz)
        mark = "МСК" if timezone_name == "Europe/Moscow" else ""
        stamp = local.strftime("%H:%M")
        if local.date() != _utcnow().astimezone(tz).date():
            stamp = local.strftime("%d.%m %H:%M")
        return f"до {stamp} {mark}".strip()

    def left_label(self) -> str:
        """Сколько осталось. Округляем вверх — как у подписки."""
        if self.forever:
            return "бессрочно"
        seconds = (self.expires_at - _utcnow()).total_seconds()
        if seconds <= 0:
            return "истёк"
        if seconds >= 3600:
            return f"{-(-seconds // 3600):.0f} ч."
        return f"{-(-seconds // 60):.0f} мин."


@dataclass(frozen=True)
class KnownUser:
    """Тот, кто хоть раз написал боту: только его и можно выбрать кнопкой."""

    user_id: int
    username: str
    name: str

    def label(self) -> str:
        """Подпись на кнопке: ник, если он есть, иначе имя."""
        if self.username:
            return f"@{self.username}"
        return self.name or str(self.user_id)


@dataclass(frozen=True)
class Order:
    code: str
    user_id: int
    tariff: str
    method: str
    amount: float
    status: str
    created_at: datetime


class SalesStore:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self._add_missing_columns()
        self.conn.commit()

    def _add_missing_columns(self) -> None:
        """Старым базам новые столбцы CREATE TABLE не добавляет — дописываем."""
        for table, column, sql in (
            ("ads", "photo_id",
             "ALTER TABLE ads ADD COLUMN photo_id TEXT NOT NULL DEFAULT ''"),
        ):
            columns = {
                row["name"] for row in self.conn.execute(f"PRAGMA table_info({table})")
            }
            if column not in columns:
                self.conn.execute(sql)

    def close(self) -> None:
        self.conn.close()

    # --- подписки ---

    def get(self, user_id: int) -> Subscription | None:
        row = self.conn.execute(
            "SELECT * FROM subscriptions WHERE user_id = ?", (user_id,)
        ).fetchone()
        return _to_subscription(row) if row else None

    def grant(
        self, user_id: int, tariff: str, days: int = 0, username: str = "",
        hours: float = 0,
    ) -> Subscription:
        """Выдать или продлить. Продление считается от текущего окончания.

        Срок можно задать днями, часами или тем и другим сразу. Нулевой срок —
        навсегда: так это работало с самого начала, тарифы на это опираются.
        """
        current = self.get(user_id)
        now = _utcnow()

        span = timedelta(days=max(0, days), hours=max(0.0, hours))
        if span.total_seconds() <= 0:
            expires = None  # навсегда
        else:
            base = now
            if current and not current.forever and current.expires_at > now:
                base = current.expires_at
            expires = base + span
            if current and current.forever:
                expires = None  # бессрочную не сокращаем

        self.conn.execute(
            "INSERT INTO subscriptions(user_id, username, tariff, expires_at,"
            " created_at, updated_at, kicked, warned) VALUES (?,?,?,?,?,?,0,0) "
            "ON CONFLICT(user_id) DO UPDATE SET tariff = excluded.tariff,"
            " username = excluded.username, expires_at = excluded.expires_at,"
            " updated_at = excluded.updated_at, kicked = 0, warned = 0",
            (
                user_id, username, tariff,
                expires.isoformat() if expires else None,
                _iso(now), _iso(now),
            ),
        )
        self.conn.commit()
        return self.get(user_id)

    def revoke(self, user_id: int) -> bool:
        cursor = self.conn.execute(
            "DELETE FROM subscriptions WHERE user_id = ?", (user_id,)
        )
        self.conn.commit()
        return cursor.rowcount > 0

    def active_subscriptions(self) -> list[Subscription]:
        rows = self.conn.execute(
            "SELECT * FROM subscriptions WHERE expires_at IS NULL OR expires_at > ?"
            " ORDER BY expires_at IS NULL DESC, expires_at",
            (_iso(_utcnow()),),
        ).fetchall()
        return [_to_subscription(row) for row in rows]

    def expired_subscriptions(self) -> list[Subscription]:
        """Истекшие и ещё не выгнанные."""
        rows = self.conn.execute(
            "SELECT * FROM subscriptions WHERE expires_at IS NOT NULL"
            " AND expires_at <= ? AND kicked = 0",
            (_iso(_utcnow()),),
        ).fetchall()
        return [_to_subscription(row) for row in rows]

    def expiring_soon(self, hours: int = 24) -> list[Subscription]:
        """Кому пора напомнить о продлении."""
        edge = _utcnow() + timedelta(hours=hours)
        rows = self.conn.execute(
            "SELECT * FROM subscriptions WHERE expires_at IS NOT NULL"
            " AND expires_at <= ? AND expires_at > ? AND warned = 0",
            (_iso(edge), _iso(_utcnow())),
        ).fetchall()
        return [_to_subscription(row) for row in rows]

    def mark_kicked(self, user_id: int) -> None:
        self.conn.execute(
            "UPDATE subscriptions SET kicked = 1, updated_at = ? WHERE user_id = ?",
            (_iso(_utcnow()), user_id),
        )
        self.conn.commit()

    def mark_warned(self, user_id: int) -> None:
        self.conn.execute(
            "UPDATE subscriptions SET warned = 1 WHERE user_id = ?", (user_id,)
        )
        self.conn.commit()

    # --- VIP-место ---

    def grant_vip(
        self, user_id: int, hours: float = 0, username: str = "", source: str = "admin"
    ) -> Vip:
        """Выдать или продлить VIP. Продление считается от текущего окончания.

        Нулевой срок — бессрочно: так же, как у подписки.
        """
        current = self.get_vip(user_id)
        now = _utcnow()

        span = timedelta(hours=max(0.0, hours))
        if span.total_seconds() <= 0:
            expires = None
        else:
            base = now
            if current and not current.forever and current.expires_at > now:
                base = current.expires_at
            expires = base + span
            if current and current.forever:
                expires = None  # бессрочный не сокращаем

        self.conn.execute(
            "INSERT INTO vip(user_id, username, source, expires_at, granted_at,"
            " notified) VALUES (?,?,?,?,?,0) ON CONFLICT(user_id) DO UPDATE SET"
            # продление без ника не должно стирать уже известный
            " username = CASE WHEN excluded.username <> '' THEN excluded.username"
            " ELSE vip.username END, source = excluded.source,"
            " expires_at = excluded.expires_at, notified = 0",
            (
                user_id, username, source,
                expires.isoformat() if expires else None,
                _iso(now),
            ),
        )
        self.conn.commit()
        return self.get_vip(user_id)

    def get_vip(self, user_id: int) -> Vip | None:
        row = self.conn.execute(
            "SELECT * FROM vip WHERE user_id = ?", (user_id,)
        ).fetchone()
        return _to_vip(row) if row else None

    def revoke_vip(self, user_id: int) -> bool:
        cursor = self.conn.execute("DELETE FROM vip WHERE user_id = ?", (user_id,))
        self.conn.commit()
        return cursor.rowcount > 0

    def vip_holders(self) -> list[Vip]:
        """Действующие держатели. Пустой список — место свободно."""
        rows = self.conn.execute(
            "SELECT * FROM vip WHERE expires_at IS NULL OR expires_at > ?"
            " ORDER BY expires_at IS NULL DESC, expires_at",
            (_iso(_utcnow()),),
        ).fetchall()
        return [_to_vip(row) for row in rows]

    def is_vip(self, user_id: int) -> bool:
        vip = self.get_vip(user_id)
        return bool(vip and vip.active())

    def vip_until(self, timezone_name: str = "Europe/Moscow") -> str:
        """До какого времени место занято. Пусто — свободно.

        Берём самый поздний срок: место освободится, когда выйдет последний.
        """
        holders = self.vip_holders()
        if not holders:
            return ""
        if any(vip.forever for vip in holders):
            return "бессрочно"
        return max(holders, key=lambda v: v.expires_at).until_label(timezone_name)

    def expired_vip(self) -> list[Vip]:
        """Истёкшие, кому ещё не сказали."""
        rows = self.conn.execute(
            "SELECT * FROM vip WHERE expires_at IS NOT NULL AND expires_at <= ?"
            " AND notified = 0",
            (_iso(_utcnow()),),
        ).fetchall()
        return [_to_vip(row) for row in rows]

    def mark_vip_notified(self, user_id: int) -> None:
        self.conn.execute(
            "UPDATE vip SET notified = 1 WHERE user_id = ?", (user_id,)
        )
        self.conn.commit()

    # --- кто писал боту ---

    def remember(self, user_id: int, username: str = "", name: str = "") -> None:
        """Запомнить нажавшего /start. Ник обновляем — люди их меняют."""
        now = _iso(_utcnow())
        self.conn.execute(
            "INSERT INTO known_users(user_id, username, name, first_seen, last_seen)"
            " VALUES (?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET"
            " username = excluded.username, name = excluded.name,"
            " last_seen = excluded.last_seen",
            (user_id, username or "", name or "", now, now),
        )
        self.conn.commit()

    def known_user(self, user_id: int) -> KnownUser | None:
        row = self.conn.execute(
            "SELECT user_id, username, name FROM known_users WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        if row is None:
            return None
        return KnownUser(row["user_id"], row["username"], row["name"])

    def known_users(self, limit: int = 100) -> list[KnownUser]:
        """Кто писал боту, свежие первыми."""
        rows = self.conn.execute(
            "SELECT user_id, username, name FROM known_users"
            " ORDER BY last_seen DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [
            KnownUser(row["user_id"], row["username"], row["name"]) for row in rows
        ]

    def users_count(self) -> int:
        """Сколько людей хоть раз открыли бота."""
        row = self.conn.execute(
            "SELECT COUNT(*) AS n FROM known_users"
        ).fetchone()
        return row["n"] if row else 0

    def users_joined(self, hours: int = 24) -> int:
        """Сколько пришло за последние часы — по первому /start."""
        cutoff = _iso(_utcnow() - timedelta(hours=hours))
        row = self.conn.execute(
            "SELECT COUNT(*) AS n FROM known_users WHERE first_seen > ?", (cutoff,)
        ).fetchone()
        return row["n"] if row else 0

    def users_active(self, hours: int = 24) -> int:
        """Сколько заходило в бота за последние часы."""
        cutoff = _iso(_utcnow() - timedelta(hours=hours))
        row = self.conn.execute(
            "SELECT COUNT(*) AS n FROM known_users WHERE last_seen > ?", (cutoff,)
        ).fetchone()
        return row["n"] if row else 0

    def all_user_ids(self) -> list[int]:
        """Все, кто писал боту, — адресаты рассылки. Свежие первыми."""
        rows = self.conn.execute(
            "SELECT user_id FROM known_users ORDER BY last_seen DESC"
        ).fetchall()
        return [row["user_id"] for row in rows]

    # --- вход за задание ---

    def create_task(
        self, user_id: int, tier: str, proof: str, photo_id: str = "",
        username: str = "",
    ) -> Task:
        now = _utcnow()
        cursor = self.conn.execute(
            "INSERT INTO tasks(user_id, username, tier, proof, photo_id, status,"
            " created_at) VALUES (?,?,?,?,?,'review',?)",
            (user_id, username or "", tier, proof, photo_id, _iso(now)),
        )
        self.conn.commit()
        return Task(
            cursor.lastrowid, user_id, username or "", tier, proof, photo_id,
            "review", now,
        )

    def task(self, task_id: int) -> Task | None:
        row = self.conn.execute(
            "SELECT * FROM tasks WHERE id = ?", (task_id,)
        ).fetchone()
        return _to_task(row) if row else None

    def tasks(self, status: str = "review", limit: int = 20) -> list[Task]:
        rows = self.conn.execute(
            "SELECT * FROM tasks WHERE status = ? ORDER BY created_at LIMIT ?",
            (status, limit),
        ).fetchall()
        return [_to_task(row) for row in rows]

    def set_task_status(self, task_id: int, status: str) -> bool:
        cursor = self.conn.execute(
            "UPDATE tasks SET status = ?, decided_at = ?"
            " WHERE id = ? AND status = 'review'",
            (status, _iso(_utcnow()), task_id),
        )
        self.conn.commit()
        return cursor.rowcount > 0

    def tasks_count(self) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT status, COUNT(*) AS n FROM tasks GROUP BY status"
        ).fetchall()
        return {row["status"]: row["n"] for row in rows}

    def task_waiting(self, user_id: int) -> Task | None:
        """Его заявка уже на проверке — вторую слать незачем."""
        row = self.conn.execute(
            "SELECT * FROM tasks WHERE user_id = ? AND status = 'review'"
            " ORDER BY created_at LIMIT 1",
            (user_id,),
        ).fetchone()
        return _to_task(row) if row else None

    # --- успешные сделки ---

    def add_deal(self, seller: str, marked_by: int, lots: int = 0) -> int:
        """Записать сделку. Отдаём, сколько сделок с этим ником всего."""
        seller = seller.strip().lstrip("@").lower()
        self.conn.execute(
            "INSERT INTO deals(seller, marked_by, lots, created_at) VALUES (?,?,?,?)",
            (seller, marked_by, lots, _iso(_utcnow())),
        )
        self.conn.commit()
        row = self.conn.execute(
            "SELECT COUNT(*) AS n FROM deals WHERE seller = ?", (seller,)
        ).fetchone()
        return row["n"] if row else 1

    def deals(self, limit: int = 20) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM deals ORDER BY created_at DESC, id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(row) for row in rows]

    def deals_count(self, hours: int = 0) -> int:
        """Сколько сделок всего или за последние часы."""
        if hours > 0:
            since = _iso(_utcnow() - timedelta(hours=hours))
            row = self.conn.execute(
                "SELECT COUNT(*) AS n FROM deals WHERE created_at > ?", (since,)
            ).fetchone()
        else:
            row = self.conn.execute("SELECT COUNT(*) AS n FROM deals").fetchone()
        return row["n"] if row else 0

    # --- журнал: что человек делал в боте ---

    def save_event(
        self, user_id: int, kind: str, detail: str = "", username: str = ""
    ) -> None:
        """Одна строка журнала. Пишется на каждое действие, поэтому дешёвая."""
        self.conn.execute(
            "INSERT INTO events(user_id, username, kind, detail, created_at)"
            " VALUES (?,?,?,?,?)",
            (user_id, username or "", kind, (detail or "")[:500], _iso(_utcnow())),
        )
        self.conn.commit()

    def events_of(self, user_id: int, limit: int = 20) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM events WHERE user_id = ?"
            " ORDER BY created_at DESC, id DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
        return [dict(row) for row in rows]

    def events(self, kind: str = "", limit: int = 50) -> list[dict]:
        if kind:
            rows = self.conn.execute(
                "SELECT * FROM events WHERE kind = ?"
                " ORDER BY created_at DESC, id DESC LIMIT ?",
                (kind, limit),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM events ORDER BY created_at DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def events_count(self) -> int:
        row = self.conn.execute("SELECT COUNT(*) AS n FROM events").fetchone()
        return row["n"] if row else 0

    # --- переписка: всё, что писали боту ---

    def save_message(
        self, user_id: int, text: str, photo_id: str = "",
        username: str = "", name: str = "",
    ) -> None:
        """Каждое личное сообщение боту. По ним видно, кто чего просил."""
        self.conn.execute(
            "INSERT INTO inbox(user_id, username, name, text, photo_id, created_at)"
            " VALUES (?,?,?,?,?,?)",
            (user_id, username or "", name or "", (text or "")[:2000], photo_id,
             _iso(_utcnow())),
        )
        self.conn.commit()

    def inbox(self, limit: int = 30) -> list[dict]:
        """Последние сообщения боту, свежие первыми."""
        rows = self.conn.execute(
            "SELECT * FROM inbox ORDER BY created_at DESC, id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]

    def inbox_of(self, user_id: int, limit: int = 20) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM inbox WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
        return [dict(row) for row in rows]

    def inbox_people(self, limit: int = 50) -> list[dict]:
        """Кто писал боту: по одной строке на человека, с последним текстом."""
        rows = self.conn.execute(
            "SELECT user_id, username, name, text, MAX(created_at) AS at,"
            " COUNT(*) AS n FROM inbox GROUP BY user_id"
            " ORDER BY at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]

    def inbox_count(self) -> int:
        row = self.conn.execute("SELECT COUNT(*) AS n FROM inbox").fetchone()
        return row["n"] if row else 0

    # --- чего ждём от человека ---

    def set_pending(self, user_id: int, kind: str, payload: str = "") -> None:
        """Запомнить, что человек сейчас пишет ответ на кнопку."""
        self.conn.execute(
            "INSERT INTO pending(user_id, kind, payload, created_at) VALUES (?,?,?,?)"
            " ON CONFLICT(user_id) DO UPDATE SET kind = excluded.kind,"
            " payload = excluded.payload, created_at = excluded.created_at",
            (user_id, kind, payload, _iso(_utcnow())),
        )
        self.conn.commit()

    def get_pending(self, user_id: int) -> tuple[str, str]:
        """(вид, довесок). Пусто — ничего не ждём."""
        row = self.conn.execute(
            "SELECT kind, payload FROM pending WHERE user_id = ?", (user_id,)
        ).fetchone()
        return (row["kind"], row["payload"]) if row else ("", "")

    def clear_pending(self, user_id: int) -> None:
        self.conn.execute("DELETE FROM pending WHERE user_id = ?", (user_id,))
        self.conn.commit()

    # --- топ тима ---

    def team_request(self, user_id: int, note: str = "", username: str = "") -> TeamMember:
        """Заявка в тиму. Повторная переписывает старую, статус — снова review."""
        now = _utcnow()
        self.conn.execute(
            "INSERT INTO team(user_id, username, note, status, created_at)"
            " VALUES (?,?,?,'review',?)"
            " ON CONFLICT(user_id) DO UPDATE SET username = excluded.username,"
            " note = excluded.note, status = 'review', created_at = excluded.created_at,"
            " decided_at = NULL, idle_at = NULL",
            (user_id, username or "", note, _iso(now)),
        )
        self.conn.commit()
        return TeamMember(user_id, username or "", note, "review", now)

    def team_member(self, user_id: int) -> TeamMember | None:
        row = self.conn.execute(
            "SELECT * FROM team WHERE user_id = ?", (user_id,)
        ).fetchone()
        return _to_team(row) if row else None

    def team_list(self, status: str = "review", limit: int = 30) -> list[TeamMember]:
        rows = self.conn.execute(
            "SELECT * FROM team WHERE status = ? ORDER BY created_at LIMIT ?",
            (status, limit),
        ).fetchall()
        return [_to_team(row) for row in rows]

    def set_team_status(self, user_id: int, status: str) -> bool:
        cursor = self.conn.execute(
            "UPDATE team SET status = ?, decided_at = ?, idle_at = NULL"
            " WHERE user_id = ? AND status != ?",
            (status, _iso(_utcnow()), user_id, status),
        )
        self.conn.commit()
        return cursor.rowcount > 0

    def mark_team_idle(self, user_id: int) -> bool:
        """Отметка «не работает»: с этого дня идёт отсчёт до исключения."""
        cursor = self.conn.execute(
            "UPDATE team SET idle_at = ? WHERE user_id = ? AND status = 'member'",
            (_iso(_utcnow()), user_id),
        )
        self.conn.commit()
        return cursor.rowcount > 0

    def team_count(self) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT status, COUNT(*) AS n FROM team GROUP BY status"
        ).fetchall()
        return {row["status"]: row["n"] for row in rows}

    # --- реклама ---

    def create_ad(self, user_id: int, plan: str, method: str, username: str = "") -> Ad:
        """Оплата прошла — место забронировано, ждём текст от заказчика."""
        now = _utcnow()
        cursor = self.conn.execute(
            "INSERT INTO ads(user_id, username, plan, method, status, created_at)"
            " VALUES (?,?,?,?,'paid',?)",
            (user_id, username or "", plan, method, _iso(now)),
        )
        self.conn.commit()
        return Ad(cursor.lastrowid, user_id, username or "", plan, method, "", "paid", now)

    def ad(self, ad_id: int) -> Ad | None:
        row = self.conn.execute("SELECT * FROM ads WHERE id = ?", (ad_id,)).fetchone()
        return _to_ad(row) if row else None

    def ad_awaiting_text(self, user_id: int) -> Ad | None:
        """Оплаченное размещение, для которого человек ещё не прислал текст."""
        row = self.conn.execute(
            "SELECT * FROM ads WHERE user_id = ? AND status = 'paid'"
            " ORDER BY created_at LIMIT 1",
            (user_id,),
        ).fetchone()
        return _to_ad(row) if row else None

    def set_ad_text(self, ad_id: int, text: str, photo_id: str = "") -> bool:
        """Текст (и картинка) пришли — размещение уходит на модерацию."""
        cursor = self.conn.execute(
            "UPDATE ads SET text = ?, photo_id = ?, status = 'review'"
            " WHERE id = ? AND status = 'paid'",
            (text, photo_id, ad_id),
        )
        self.conn.commit()
        return cursor.rowcount > 0

    def set_ad_status(self, ad_id: int, status: str) -> bool:
        published = _iso(_utcnow()) if status == "published" else None
        cursor = self.conn.execute(
            "UPDATE ads SET status = ?, published_at = ? WHERE id = ? AND status = 'review'",
            (status, published, ad_id),
        )
        self.conn.commit()
        return cursor.rowcount > 0

    def ads(self, status: str = "review", limit: int = 20) -> list[Ad]:
        rows = self.conn.execute(
            "SELECT * FROM ads WHERE status = ? ORDER BY created_at LIMIT ?",
            (status, limit),
        ).fetchall()
        return [_to_ad(row) for row in rows]

    def ads_count(self) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT status, COUNT(*) AS n FROM ads GROUP BY status"
        ).fetchall()
        return {row["status"]: row["n"] for row in rows}

    # --- свой текст первого сообщения ---

    def set_pitch(self, user_id: int, text: str) -> None:
        """Сохранить свой текст. Пустой — вернуться к общему."""
        text = (text or "").strip()
        if not text:
            self.clear_pitch(user_id)
            return
        self.conn.execute(
            "INSERT INTO pitch_text(user_id, text, updated_at) VALUES (?,?,?)"
            " ON CONFLICT(user_id) DO UPDATE SET text = excluded.text,"
            " updated_at = excluded.updated_at",
            (user_id, text, _iso(_utcnow())),
        )
        self.conn.commit()

    def get_pitch(self, user_id: int) -> str:
        """Свой текст подписчика. Пусто — пользуется общим."""
        row = self.conn.execute(
            "SELECT text FROM pitch_text WHERE user_id = ?", (user_id,)
        ).fetchone()
        return row["text"] if row else ""

    def clear_pitch(self, user_id: int) -> bool:
        cursor = self.conn.execute(
            "DELETE FROM pitch_text WHERE user_id = ?", (user_id,)
        )
        self.conn.commit()
        return cursor.rowcount > 0

    # --- копия на случай редеплоя ---

    def export_rows(self, users_limit: int = 40) -> dict:
        """Что нужно пережить редеплой: подписки, VIP и ники знакомых.

        Заказы не берём: неоплаченный час живёт, а оплаченный уже превратился
        в подписку. Ключи короткие — выписка целиком идёт одним сообщением.
        """
        subs = [
            {
                "u": sub.user_id,
                "e": sub.expires_at.isoformat() if sub.expires_at else None,
                "t": sub.tariff,
                "n": sub.username,
            }
            for sub in self.active_subscriptions()
        ]
        vips = [
            {
                "u": vip.user_id,
                "e": vip.expires_at.isoformat() if vip.expires_at else None,
                "s": vip.source,
                "n": vip.username,
            }
            for vip in self.vip_holders()
        ]
        users = [
            {"u": user.user_id, "n": user.username, "m": user.name}
            for user in self.known_users(users_limit)
        ]
        return {"subs": subs, "vips": vips, "users": users}

    def import_rows(self, data: dict) -> tuple[int, int]:
        """Развернуть выписку. Отдаёт, сколько подписок и VIP восстановлено.

        Живую запись не трогаем: у неё срок точнее, чем в копии.
        """
        now = _utcnow()
        subs = vips = 0

        for row in data.get("subs") or []:
            user_id = _as_id(row.get("u"))
            expires = _parse(row.get("e"))
            if user_id is None or (expires is not None and expires <= now):
                continue
            if self.get(user_id) is not None:
                continue
            self.conn.execute(
                "INSERT INTO subscriptions(user_id, username, tariff, expires_at,"
                " created_at, updated_at, kicked, warned) VALUES (?,?,?,?,?,?,0,0)",
                (
                    user_id, str(row.get("n") or ""), str(row.get("t") or "manual"),
                    expires.isoformat() if expires else None, _iso(now), _iso(now),
                ),
            )
            subs += 1

        for row in data.get("vips") or []:
            user_id = _as_id(row.get("u"))
            expires = _parse(row.get("e"))
            if user_id is None or (expires is not None and expires <= now):
                continue
            if self.get_vip(user_id) is not None:
                continue
            self.conn.execute(
                "INSERT INTO vip(user_id, username, source, expires_at, granted_at,"
                " notified) VALUES (?,?,?,?,?,0)",
                (
                    user_id, str(row.get("n") or ""), str(row.get("s") or "admin"),
                    expires.isoformat() if expires else None, _iso(now),
                ),
            )
            vips += 1

        for row in data.get("users") or []:
            user_id = _as_id(row.get("u"))
            if user_id is None or self.known_user(user_id) is not None:
                continue
            self.remember(user_id, str(row.get("n") or ""), str(row.get("m") or ""))

        self.conn.commit()
        return subs, vips

    def has_subscribers(self) -> bool:
        """Есть ли кого терять. Пустая база после редеплоя — повод развернуть копию."""
        row = self.conn.execute(
            "SELECT COUNT(*) AS n FROM subscriptions"
        ).fetchone()
        return bool(row["n"])

    # --- заказы ---

    def create_order(
        self, user_id: int, tariff: str, method: str, amount: float
    ) -> Order:
        code = _order_code()
        now = _utcnow()
        self.conn.execute(
            "INSERT INTO orders(code, user_id, tariff, method, amount, status, created_at)"
            " VALUES (?,?,?,?,?,'pending',?)",
            (code, user_id, tariff, method, amount, _iso(now)),
        )
        self.conn.commit()
        return Order(code, user_id, tariff, method, amount, "pending", now)

    def pending_orders(self, method: str = "ton", max_age_minutes: int = 60) -> list[Order]:
        edge = _utcnow() - timedelta(minutes=max_age_minutes)
        rows = self.conn.execute(
            "SELECT * FROM orders WHERE status = 'pending' AND method = ?"
            " AND created_at > ?",
            (method, _iso(edge)),
        ).fetchall()
        return [_to_order(row) for row in rows]

    def mark_paid(self, code: str) -> bool:
        """True — заказ закрыт этим вызовом. False — уже был оплачен."""
        cursor = self.conn.execute(
            "UPDATE orders SET status = 'paid', paid_at = ?"
            " WHERE code = ? AND status = 'pending'",
            (_iso(_utcnow()), code),
        )
        self.conn.commit()
        return cursor.rowcount > 0

    def expire_orders(self, max_age_minutes: int = 60) -> int:
        edge = _utcnow() - timedelta(minutes=max_age_minutes)
        cursor = self.conn.execute(
            "UPDATE orders SET status = 'expired'"
            " WHERE status = 'pending' AND created_at <= ?",
            (_iso(edge),),
        )
        self.conn.commit()
        return cursor.rowcount

    def revenue(self) -> dict[str, float]:
        rows = self.conn.execute(
            "SELECT method, COALESCE(SUM(amount), 0) AS total FROM orders"
            " WHERE status = 'paid' GROUP BY method"
        ).fetchall()
        return {row["method"]: row["total"] for row in rows}


def _order_code() -> str:
    return f"L{secrets.token_hex(3).upper()}"


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def _as_id(value) -> int | None:
    """id из копии: чужой мусор в базу пускать нельзя."""
    try:
        user_id = int(value)
    except (TypeError, ValueError):
        return None
    return user_id or None


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    moment = datetime.fromisoformat(value)
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _to_subscription(row: sqlite3.Row) -> Subscription:
    return Subscription(
        user_id=row["user_id"],
        username=row["username"],
        tariff=row["tariff"],
        expires_at=_parse(row["expires_at"]),
        kicked=bool(row["kicked"]),
    )


def _to_vip(row: sqlite3.Row) -> Vip:
    return Vip(
        user_id=row["user_id"],
        username=row["username"],
        source=row["source"],
        expires_at=_parse(row["expires_at"]),
    )


def _to_task(row: sqlite3.Row) -> Task:
    return Task(
        id=row["id"],
        user_id=row["user_id"],
        username=row["username"],
        tier=row["tier"],
        proof=row["proof"],
        photo_id=row["photo_id"],
        status=row["status"],
        created_at=_parse(row["created_at"]),
    )


def _to_team(row: sqlite3.Row) -> TeamMember:
    return TeamMember(
        user_id=row["user_id"],
        username=row["username"],
        note=row["note"],
        status=row["status"],
        created_at=_parse(row["created_at"]),
        idle_at=_parse(row["idle_at"]),
    )


def _to_ad(row: sqlite3.Row) -> Ad:
    return Ad(
        photo_id=row["photo_id"] if "photo_id" in row.keys() else "",
        id=row["id"],
        user_id=row["user_id"],
        username=row["username"],
        plan=row["plan"],
        method=row["method"],
        text=row["text"],
        status=row["status"],
        created_at=_parse(row["created_at"]),
    )


def _to_order(row: sqlite3.Row) -> Order:
    return Order(
        code=row["code"],
        user_id=row["user_id"],
        tariff=row["tariff"],
        method=row["method"],
        amount=row["amount"],
        status=row["status"],
        created_at=_parse(row["created_at"]),
    )
