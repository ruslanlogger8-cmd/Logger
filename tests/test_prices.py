"""Движение цен: снижение у лота и тренд флора коллекции."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from card import EmojiSet, format_card  # noqa: E402
from market_watcher import MarketWatcher, _to_listing  # noqa: E402
from profiles import load_profiles  # noqa: E402
from storage import Storage  # noqa: E402
from test_market import FakeOwnerChecker, raw_gift  # noqa: E402
from test_watcher import make_config  # noqa: E402


class RecordingNotifier:
    emoji = None
    brand = ""
    timezone = "UTC"

    def __init__(self) -> None:
        self.cards: list[str] = []
        self.texts: list[str] = []

    async def send_listing(self, listing, owner=None, floor_ton=None, profile=None,
                           price_ton=None, floor_stars=None) -> None:
        self.cards.append(listing.slug)

    async def send_text(self, text, chat_id="", thread_id=None, reply_markup=None):
        self.texts.append(text)
        return True


class FloorTrendTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.storage = Storage(Path(self.tmp.name) / "floor.db")

    def tearDown(self) -> None:
        self.storage.close()
        self.tmp.cleanup()

    def _point(self, gift_id: int, stars: int, hours_ago: int) -> None:
        at = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
        self.storage.conn.execute(
            "INSERT INTO floor_history(gift_id, stars, at) VALUES (?, ?, ?)",
            (gift_id, stars, at.isoformat(timespec="seconds")),
        )
        self.storage.conn.commit()

    def test_change_over_a_day(self) -> None:
        self._point(1, 1000, hours_ago=30)
        self.assertAlmostEqual(self.storage.floor_change(1, 800), -20.0, places=1)
        self.assertAlmostEqual(self.storage.floor_change(1, 1200), 20.0, places=1)

    def test_no_history_no_trend(self) -> None:
        self.assertIsNone(self.storage.floor_change(2, 900))

    def test_recent_points_do_not_count_as_a_day(self) -> None:
        self._point(3, 1000, hours_ago=2)
        self.assertIsNone(self.storage.floor_change(3, 800))

    def test_saved_once_per_hour(self) -> None:
        self.storage.save_floor(4, 1000)
        self.storage.save_floor(4, 900)
        rows = self.storage.conn.execute(
            "SELECT COUNT(*) FROM floor_history WHERE gift_id = 4"
        ).fetchone()[0]
        self.assertEqual(rows, 1)


    def test_flat_collection_says_nothing(self) -> None:
        listing = _to_listing(raw_gift("Gift-74", 900, 1), 1)
        object.__setattr__(listing, "floor_trend_pct", 0.4)
        self.assertNotIn("Коллекция", format_card(listing, None, timezone="UTC"))


if __name__ == "__main__":
    unittest.main()
