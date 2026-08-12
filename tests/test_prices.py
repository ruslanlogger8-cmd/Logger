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

from card import EmojiSet, format_card, price_drop_card  # noqa: E402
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


class PriceDropTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "prices.db"
        self.storage = Storage(self.db)
        self.notifier = RecordingNotifier()
        self.profiles = load_profiles(Path("/nonexistent.json"), json.dumps([
            {"name": "Все", "owner_gifts": [1, 3]},
        ]))

    def tearDown(self) -> None:
        self.storage.close()
        self.tmp.cleanup()

    def _watcher(self) -> MarketWatcher:
        return MarketWatcher(
            None, make_config(self.db), self.storage, self.notifier,
            FakeOwnerChecker({1: (2, 1)}, {1: "nastya"}), None, self.profiles,
        )

    def _see(self, watcher, price: int) -> None:
        raw = raw_gift("Gift-70", price, 1)
        listing = watcher._accept(raw, 1)
        if listing is not None:
            asyncio.run(watcher._handle_profiles(listing))
        asyncio.run(watcher._send_price_drops())

    def test_drop_after_delivery_is_reported(self) -> None:
        watcher = self._watcher()
        self._see(watcher, 1000)          # первая встреча — обычная карточка
        self.assertEqual(self.notifier.cards, ["Gift-70"])

        self._see(watcher, 800)           # −20%
        self.assertTrue(self.notifier.texts, "снижение цены не заметили")
        self.assertIn("ЦЕНА СНИЖЕНА", self.notifier.texts[0])
        self.assertIn("20%", self.notifier.texts[0])

    def test_small_drop_is_ignored(self) -> None:
        watcher = self._watcher()
        self._see(watcher, 1000)
        self._see(watcher, 960)  # −4%, порог 10%
        self.assertEqual(self.notifier.texts, [])

    def test_price_rise_is_ignored(self) -> None:
        watcher = self._watcher()
        self._see(watcher, 1000)
        self._see(watcher, 1200)
        self.assertEqual(self.notifier.texts, [])

    def test_drop_is_measured_from_the_last_seen_price(self) -> None:
        """Два снижения по 6% подряд — это те же 12%, их нельзя терять."""
        watcher = self._watcher()
        self._see(watcher, 1000)
        self._see(watcher, 940)
        self.assertEqual(self.notifier.texts, [])

        self._see(watcher, 830)  # от 940 это −12%
        self.assertTrue(self.notifier.texts)

    def test_undelivered_lot_stays_quiet(self) -> None:
        """Лот, который в темы не уходил, о снижении не сообщает."""
        watcher = self._watcher()
        self.storage.save_listing(_to_listing(raw_gift("Gift-71", 1000, 1), 1), False)

        listing = watcher._accept(raw_gift("Gift-71", 500, 1), 1)
        self.assertIsNone(listing, "лот уже известен")
        asyncio.run(watcher._send_price_drops())
        self.assertEqual(self.notifier.texts, [])


class PriceDropCardTest(unittest.TestCase):
    def test_card_shows_both_prices(self) -> None:
        listing = _to_listing(raw_gift("Gift-72", 700, 1), 1)
        text, markup = price_drop_card(listing, 1000, EmojiSet.load(), timezone="UTC")

        self.assertIn("ЦЕНА СНИЖЕНА", text)
        self.assertIn("30%", text)
        self.assertIn("<b>1000</b>", text)
        self.assertIn("<b>700</b>", text)
        self.assertEqual(
            markup["inline_keyboard"][0][0]["url"], "https://t.me/nft/Gift-72"
        )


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
