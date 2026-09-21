"""SQLite: лог всех найденных апгрейдов + позиция по каждой коллекции."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from gift_parser import Gift

SCHEMA = """
CREATE TABLE IF NOT EXISTS gifts (
    collection      TEXT NOT NULL,
    num             INTEGER NOT NULL,
    title           TEXT NOT NULL DEFAULT '',
    model           TEXT NOT NULL DEFAULT '',
    model_rarity    TEXT NOT NULL DEFAULT '',
    backdrop        TEXT NOT NULL DEFAULT '',
    backdrop_rarity TEXT NOT NULL DEFAULT '',
    symbol          TEXT NOT NULL DEFAULT '',
    symbol_rarity   TEXT NOT NULL DEFAULT '',
    owner           TEXT NOT NULL DEFAULT '',
    owner_username  TEXT NOT NULL DEFAULT '',
    owner_gifts     INTEGER,
    owner_level     INTEGER,
    quantity        TEXT NOT NULL DEFAULT '',
    url             TEXT NOT NULL DEFAULT '',
    matched         INTEGER NOT NULL DEFAULT 0,
    found_at        TEXT NOT NULL,
    PRIMARY KEY (collection, num)
);

CREATE INDEX IF NOT EXISTS idx_gifts_matched ON gifts(matched, found_at);
CREATE INDEX IF NOT EXISTS idx_gifts_backdrop ON gifts(backdrop);

CREATE TABLE IF NOT EXISTS listings (
    slug            TEXT PRIMARY KEY,
    gift_id         INTEGER NOT NULL,
    num             INTEGER NOT NULL DEFAULT 0,
    title           TEXT NOT NULL DEFAULT '',
    price_stars     INTEGER NOT NULL,
    owner_id        INTEGER,
    owner_name      TEXT NOT NULL DEFAULT '',
    owner_gifts     INTEGER,
    owner_level     INTEGER,
    model           TEXT NOT NULL DEFAULT '',
    backdrop        TEXT NOT NULL DEFAULT '',
    symbol          TEXT NOT NULL DEFAULT '',
    matched         INTEGER NOT NULL DEFAULT 0,
    found_at        TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_listings_matched ON listings(matched, found_at);
CREATE INDEX IF NOT EXISTS idx_listings_price ON listings(price_stars);

CREATE TABLE IF NOT EXISTS listing_hits (
    slug     TEXT NOT NULL,
    profile  TEXT NOT NULL,
    sent_at  TEXT NOT NULL,
    PRIMARY KEY (slug, profile)
);

CREATE TABLE IF NOT EXISTS lot_signals (
    slug        TEXT PRIMARY KEY,
    profile     TEXT NOT NULL DEFAULT '',
    seller      TEXT NOT NULL DEFAULT '',
    owner_id    INTEGER,
    title       TEXT NOT NULL DEFAULT '',
    price_stars INTEGER,
    floor_stars INTEGER,
    level       INTEGER,
    gifts       INTEGER,
    on_sale     INTEGER,
    seen_days   INTEGER,
    is_premium  INTEGER,
    rarity      INTEGER,
    hour        INTEGER,
    -- Примерный год регистрации продавца: по нему видно новичка
    account_year REAL,
    created_at  TEXT NOT NULL
);

-- Где на маркете вообще появляются новые лоты. Не «подошли фильтрам», а
-- просто движение: по этим коллекциям и гоняем быстрые круги
CREATE TABLE IF NOT EXISTS collection_activity (
    gift_id     INTEGER PRIMARY KEY,
    last_new_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS collection_hits (
    gift_id     INTEGER PRIMARY KEY,
    hits        INTEGER NOT NULL DEFAULT 0,
    last_hit_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS floor_history (
    gift_id  INTEGER NOT NULL,
    stars    INTEGER NOT NULL,
    at       TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_floor_history ON floor_history(gift_id, at);

CREATE TABLE IF NOT EXISTS cursors (
    collection TEXT PRIMARY KEY,
    last_num   INTEGER NOT NULL,
    updated_at TEXT NOT NULL
);
"""


class Storage:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.conn.commit()

    def _migrate(self) -> None:
        """Догоняем схему для баз, созданных предыдущей версией."""
        for table, columns in (
            ("gifts", (
                ("owner_username", "TEXT NOT NULL DEFAULT ''"),
                ("owner_gifts", "INTEGER"),
                ("owner_level", "INTEGER"),
            )),
            ("lot_signals", (
                ("seller", "TEXT NOT NULL DEFAULT ''"),
                ("title", "TEXT NOT NULL DEFAULT ''"),
                ("account_year", "REAL"),
                ("owner_id", "INTEGER"),
            )),
        ):
            existing = {
                row["name"] for row in self.conn.execute(f"PRAGMA table_info({table})")
            }
            for column, ddl in columns:
                if column not in existing:
                    self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")

    def close(self) -> None:
        self.conn.close()

    # --- курсоры ---

    def get_cursor(self, collection: str) -> int | None:
        row = self.conn.execute(
            "SELECT last_num FROM cursors WHERE collection = ?", (collection,)
        ).fetchone()
        return row["last_num"] if row else None

    def set_cursor(self, collection: str, last_num: int) -> None:
        self.conn.execute(
            "INSERT INTO cursors(collection, last_num, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(collection) DO UPDATE SET last_num = excluded.last_num, "
            "updated_at = excluded.updated_at",
            (collection, last_num, _now()),
        )
        self.conn.commit()

    # --- подарки ---

    def is_logged(self, collection: str, num: int) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM gifts WHERE collection = ? AND num = ?", (collection, num)
        ).fetchone()
        return row is not None

    def save_gift(
        self,
        gift: Gift,
        matched: bool,
        owner_gifts: int | None = None,
        owner_level: int | None = None,
    ) -> bool:
        """True — записали впервые, False — уже было."""
        cursor = self.conn.execute(
            "INSERT OR IGNORE INTO gifts("
            " collection, num, title, model, model_rarity, backdrop, backdrop_rarity,"
            " symbol, symbol_rarity, owner, owner_username, owner_gifts, owner_level,"
            " quantity, url, matched, found_at"
            ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                gift.collection, gift.num, gift.title, gift.model, gift.model_rarity,
                gift.backdrop, gift.backdrop_rarity, gift.symbol, gift.symbol_rarity,
                gift.owner, gift.owner_username, owner_gifts, owner_level,
                gift.quantity, gift.url, int(matched), _now(),
            ),
        )
        self.conn.commit()
        return cursor.rowcount > 0

    # --- попадания по профилям ---

    def listing_price(self, slug: str) -> int | None:
        """Цена, по которой мы видели лот в прошлый раз."""
        row = self.conn.execute(
            "SELECT price_stars FROM listings WHERE slug = ?", (slug,)
        ).fetchone()
        return row["price_stars"] if row else None

    def update_listing_price(self, slug: str, price_stars: int) -> None:
        self.conn.execute(
            "UPDATE listings SET price_stars = ? WHERE slug = ?", (price_stars, slug)
        )
        self.conn.commit()

    def hit_profile(self, slug: str) -> str | None:
        """В какую тему лот уходил: туда же пойдёт и оповещение о снижении."""
        row = self.conn.execute(
            "SELECT profile FROM listing_hits WHERE slug = ? ORDER BY sent_at LIMIT 1",
            (slug,),
        ).fetchone()
        return row["profile"] if row else None

    def slug_delivered(self, slug: str) -> bool:
        """Уходил ли этот NFT хоть в одну тему. Второй раз он не нужен нигде."""
        row = self.conn.execute(
            "SELECT 1 FROM listing_hits WHERE slug = ? LIMIT 1", (slug,)
        ).fetchone()
        return row is not None

    def hit_seen(self, slug: str, profile: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM listing_hits WHERE slug = ? AND profile = ?", (slug, profile)
        ).fetchone()
        return row is not None

    def save_hit(self, slug: str, profile: str) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO listing_hits(slug, profile, sent_at) VALUES (?,?,?)",
            (slug, profile, _now()),
        )
        self.conn.commit()

    def has_hit(self, slug: str, profile: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM listing_hits WHERE slug = ? AND profile = ?",
            (slug, profile),
        ).fetchone()
        return row is not None

    # --- лоты маркета ---

    def listing_days(self, slug: str) -> int | None:
        """Сколько суток лот висит на маркете с тех пор, как мы его увидели.

        Продавец, чей подарок не купили третью неделю, уступает охотно, а тот,
        кто выставил лот час назад, цену только что назначил.
        """
        row = self.conn.execute(
            "SELECT found_at FROM listings WHERE slug = ?", (slug,)
        ).fetchone()
        if row is None:
            return None
        try:
            found = datetime.fromisoformat(row["found_at"])
        except (TypeError, ValueError):
            return None
        if found.tzinfo is None:
            found = found.replace(tzinfo=timezone.utc)
        return max(0, (datetime.now(timezone.utc) - found).days)

    def listing_seen(self, slug: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM listings WHERE slug = ?", (slug,)
        ).fetchone()
        return row is not None

    def collection_known(self, gift_id: int) -> int:
        """Сколько лотов этой коллекции логгер уже видел."""
        row = self.conn.execute(
            "SELECT COUNT(*) AS n FROM listings WHERE gift_id = ?", (gift_id,)
        ).fetchone()
        return row["n"] if row else 0

    def save_listing(
        self,
        listing,
        matched: bool,
        owner_gifts: int | None = None,
        owner_level: int | None = None,
    ) -> bool:
        cursor = self.conn.execute(
            "INSERT OR IGNORE INTO listings("
            " slug, gift_id, num, title, price_stars, owner_id, owner_name,"
            " owner_gifts, owner_level, model, backdrop, symbol, matched, found_at"
            ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                listing.slug, listing.gift_id, listing.num, listing.title,
                listing.price_stars, listing.owner_id, listing.owner_name,
                owner_gifts, owner_level, listing.model, listing.backdrop,
                listing.symbol, int(matched), _now(),
            ),
        )
        self.conn.commit()
        return cursor.rowcount > 0

    def listing_counts(self) -> tuple[int, int]:
        """Сколько лотов уже видели и сколько из них разослали."""
        seen = self.conn.execute("SELECT COUNT(*) FROM listings").fetchone()[0]
        sent = self.conn.execute(
            "SELECT COUNT(DISTINCT slug) FROM listing_hits"
        ).fetchone()[0]
        return seen, sent

    # --- признаки лота на момент показа ---

    def save_signals(self, slug: str, profile: str, listing, owner, floor_stars) -> None:
        """Снимок признаков: по нему потом видно, что реально приводит к сделке."""
        row = signals_row(slug, profile, listing, owner, floor_stars)
        self.conn.execute(
            "INSERT OR REPLACE INTO lot_signals(slug, profile, seller, owner_id, title,"
            " price_stars, floor_stars, level, gifts, on_sale, seen_days,"
            " is_premium, rarity, hour, account_year, created_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            tuple(row[key] for key in (
                "slug", "profile", "seller", "owner_id", "title",
                "price_stars", "floor_stars",
                "level", "gifts", "on_sale", "seen_days", "is_premium", "rarity",
                "hour", "account_year", "created_at",
            )),
        )
        self.conn.commit()

    def gift_shown_recently(
        self, title: str, hours: int = 24, profile: str = ""
    ) -> bool:
        """Уходила ли карточка такого же подарка за последние часы.

        Слаг у каждого экземпляра свой, но человеку в ленте десять одинаковых
        «Pet Snake» подряд выглядят как спам — поэтому смотрим на название.
        `profile` сужает вопрос до одной темы: в соседней тот же подарок
        никому не мозолит глаза.
        """
        title = (title or "").strip().lower()
        if not title:
            return False
        # Ноль часов — подарок не повторяется вовсе: смотрим всю историю
        cutoff = (
            (datetime.now(timezone.utc) - timedelta(hours=hours))
            .isoformat(timespec="seconds")
            if hours > 0 else "0000"
        )
        if profile:
            row = self.conn.execute(
                "SELECT 1 FROM lot_signals WHERE lower(title) = ? AND created_at > ?"
                " AND profile = ? LIMIT 1",
                (title, cutoff, profile),
            ).fetchone()
            return row is not None
        row = self.conn.execute(
            "SELECT 1 FROM lot_signals WHERE lower(title) = ? AND created_at > ?"
            " LIMIT 1",
            (title, cutoff),
        ).fetchone()
        return row is not None

    def seller_seen_by_name(self, username: str) -> int:
        """Сколько лотов этого ника уже показывали.

        Запасной ключ к истории: id продавца известен не всегда — витрина его
        скрывает, — а ник виден в карточке. Без этого один и тот же человек
        приходил снова и снова.
        """
        username = (username or "").strip().lstrip("@").lower()
        if not username:
            return 0
        row = self.conn.execute(
            "SELECT COUNT(*) AS n FROM lot_signals WHERE lower(seller) = ?",
            (username,),
        ).fetchone()
        return row["n"] if row else 0

    def seller_history(self, owner_id) -> tuple[int, str]:
        """Сколько раз этому продавцу уже показывали лот и чем кончилось.

        Отдаёт (сколько лотов, последний исход). Исход пустой — разговора не
        было или он не отмечен. Нужно, чтобы не писать одному человеку дважды:
        у продавца бывает несколько подарков, и они всплывают в разные дни.
        """
        if not isinstance(owner_id, int) or owner_id <= 0:
            return 0, ""

        rows = self.conn.execute(
            "SELECT slug FROM lot_signals WHERE owner_id = ? ORDER BY created_at DESC",
            (owner_id,),
        ).fetchall()
        if not rows:
            return 0, ""

        outcomes = self.outcomes()
        for row in rows:  # свежий отмеченный исход важнее старых
            result = outcomes.get(row["slug"])
            if result:
                return len(rows), result
        return len(rows), ""

    def outcomes(self) -> dict[str, str]:
        """Отметки «Продал» / «Не продал». Таблицу заводит бот захвата лотов.

        Без CLAIM_MODE её может не быть вовсе — тогда отметок просто нет.
        """
        try:
            rows = self.conn.execute("SELECT slug, result FROM outcomes").fetchall()
        except sqlite3.OperationalError:
            return {}
        return {row["slug"]: row["result"] for row in rows}

    def signals_of(self, slugs: list[str]) -> dict[str, dict]:
        if not slugs:
            return {}
        marks = ",".join("?" * len(slugs))
        rows = self.conn.execute(
            f"SELECT * FROM lot_signals WHERE slug IN ({marks})", slugs
        ).fetchall()
        return {row["slug"]: dict(row) for row in rows}

    # --- какие коллекции реально дают лоты ---

    def save_collection_hit(self, gift_id: int) -> None:
        self.conn.execute(
            "INSERT INTO collection_hits(gift_id, hits, last_hit_at) VALUES (?, 1, ?)"
            " ON CONFLICT(gift_id) DO UPDATE SET hits = hits + 1,"
            " last_hit_at = excluded.last_hit_at",
            (gift_id, _now()),
        )
        self.conn.commit()

    def mark_collection_active(self, gift_id: int) -> None:
        """В коллекции появился новый лот — значит она живая."""
        self.conn.execute(
            "INSERT INTO collection_activity(gift_id, last_new_at) VALUES (?, ?)"
            " ON CONFLICT(gift_id) DO UPDATE SET last_new_at = excluded.last_new_at",
            (gift_id, _now()),
        )
        self.conn.commit()

    def active_collections(self, hours: int = 6) -> set[int]:
        """Коллекции, где за последние часы был хоть один новый лот."""
        cutoff = (
            datetime.now(timezone.utc) - timedelta(hours=hours)
        ).isoformat(timespec="seconds")
        rows = self.conn.execute(
            "SELECT gift_id FROM collection_activity WHERE last_new_at > ?", (cutoff,)
        ).fetchall()
        return {row["gift_id"] for row in rows}

    def hot_collections(self, hours: int = 24) -> set[int]:
        """Коллекции, из которых за последние сутки приходили подходящие лоты."""
        cutoff = (
            datetime.now(timezone.utc) - timedelta(hours=hours)
        ).isoformat(timespec="seconds")
        rows = self.conn.execute(
            "SELECT gift_id FROM collection_hits WHERE last_hit_at > ?", (cutoff,)
        ).fetchall()
        return {row["gift_id"] for row in rows}

    # --- история флора ---

    def save_floor(self, gift_id: int, stars: int) -> None:
        """Точка истории флора. Чаще раза в час не пишем — хватает тренда."""
        last = self.conn.execute(
            "SELECT at FROM floor_history WHERE gift_id = ? ORDER BY at DESC LIMIT 1",
            (gift_id,),
        ).fetchone()
        now = datetime.now(timezone.utc)
        if last is not None:
            age = now - datetime.fromisoformat(last["at"])
            if age.total_seconds() < 3600:
                return

        self.conn.execute(
            "INSERT INTO floor_history(gift_id, stars, at) VALUES (?, ?, ?)",
            (gift_id, stars, now.isoformat(timespec="seconds")),
        )
        self.conn.execute(
            "DELETE FROM floor_history WHERE at < ?",
            ((now - timedelta(days=8)).isoformat(timespec="seconds"),),
        )
        self.conn.commit()

    def floor_change(self, gift_id: int, current: int, hours: int = 24) -> float | None:
        """На сколько процентов флор ушёл от значения ~N часов назад."""
        cutoff = (
            datetime.now(timezone.utc) - timedelta(hours=hours)
        ).isoformat(timespec="seconds")
        row = self.conn.execute(
            "SELECT stars FROM floor_history WHERE gift_id = ? AND at <= ?"
            " ORDER BY at DESC LIMIT 1",
            (gift_id, cutoff),
        ).fetchone()
        if row is None or not row["stars"] or not current:
            return None
        return (current / row["stars"] - 1) * 100

    def stats(self) -> tuple[int, int]:
        row = self.conn.execute(
            "SELECT COUNT(*) AS total, COALESCE(SUM(matched), 0) AS matched FROM gifts"
        ).fetchone()
        return row["total"], row["matched"]


def signals_row(slug: str, profile: str, listing, owner, floor_stars) -> dict:
    """Признаки лота одним словарём — в том же виде, в каком лежат в базе.

    Нужен и для записи, и для оценки шансов ещё не показанного лота: обе
    стороны обязаны видеть ровно одни и те же поля, иначе оценка врёт.
    """
    from account_age import year as account_year

    now = datetime.now(timezone.utc)
    return {
        "slug": slug,
        "profile": profile,
        "seller": getattr(owner, "username", "") or "",
        "owner_id": getattr(owner, "user_id", None) or listing.owner_id,
        "title": listing.title,
        "price_stars": listing.price_stars,
        "floor_stars": floor_stars,
        "level": getattr(owner, "level", None),
        "gifts": getattr(owner, "nft_gifts", None),
        "on_sale": getattr(owner, "on_sale", None),
        "seen_days": getattr(owner, "seen_days", None),
        "is_premium": int(bool(getattr(owner, "is_premium", False))),
        "rarity": listing.rarest[2] or None,
        "hour": now.hour,
        "account_year": account_year(getattr(owner, "user_id", None)),
        "created_at": now.isoformat(timespec="seconds"),
    }


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
