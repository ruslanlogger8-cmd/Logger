"""Долгожители: лот висит неделями, продавец созрел уступать."""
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

from card import EmojiSet, stale_card  # noqa: E402
from market_watcher import STALE_PROFILE, MarketWatcher, _to_listing  # noqa: E402
from profiles import load_profiles  # noqa: E402
from storage import Storage  # noqa: E402
from test_market import FakeOwnerChecker, raw_gift  # noqa: E402
from test_watcher import make_config  # noqa: E402


class RecordingNotifier:
    emoji = None
    brand = ""
    timezone = "Europe/Moscow"

    def __init__(self) -> None:
        self.texts: list[str] = []

    async def send_text(self, text, **kwargs) -> bool:
        self.texts.append(text)
        return True

    async def send_listing(self, *args, **kwargs) -> None:
        pass


class ListingDaysTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.storage = Storage(Path(self.tmp.name) / "stale.db")

    def tearDown(self) -> None:
        self.storage.close()
        self.tmp.cleanup()

    def _age(self, slug: str, days: int) -> None:
        moment = datetime.now(timezone.utc) - timedelta(days=days, hours=1)
        self.storage.conn.execute(
            "UPDATE listings SET found_at = ? WHERE slug = ?",
            (moment.isoformat(timespec="seconds"), slug),
        )
        self.storage.conn.commit()

    def test_fresh_lot(self) -> None:
        self.storage.save_listing(_to_listing(raw_gift("A-1", 900, 1), 1), True)
        self.assertEqual(self.storage.listing_days("A-1"), 0)

    def test_old_lot(self) -> None:
        self.storage.save_listing(_to_listing(raw_gift("A-2", 900, 1), 1), True)
        self._age("A-2", 12)
        self.assertEqual(self.storage.listing_days("A-2"), 12)

    def test_unknown_lot(self) -> None:
        self.assertIsNone(self.storage.listing_days("нет-такого"))


class StaleScanTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "stale.db"
        self.storage = Storage(self.db)
        self.notifier = RecordingNotifier()
        self.notifier.emoji = EmojiSet.load()

    def tearDown(self) -> None:
        self.storage.close()
        self.tmp.cleanup()

    def _watcher(self):
        profiles = load_profiles(Path("/nonexistent.json"), json.dumps([{"name": "Все"}]))
        return MarketWatcher(
            None, make_config(self.db), self.storage, self.notifier,
            FakeOwnerChecker({1: (2, 1)}), None, profiles,
        )

    def _known_lot(self, slug: str, days: int, delivered: bool = True):
        listing = _to_listing(raw_gift(slug, 900, 1), 1)
        self.storage.save_listing(listing, True)
        if delivered:
            self.storage.save_hit(slug, "Все")
        moment = datetime.now(timezone.utc) - timedelta(days=days, hours=1)
        self.storage.conn.execute(
            "UPDATE listings SET found_at = ? WHERE slug = ?",
            (moment.isoformat(timespec="seconds"), slug),
        )
        self.storage.conn.commit()
        return listing

    def test_stale_goes_to_its_own_topic(self) -> None:
        """Долгожители уходят в свою тему, а не туда, откуда пришли."""
        import json as _json

        from profiles import load_profiles as load_real

        profiles = load_real(Path("/nonexistent.json"), _json.dumps([
            {"name": "1 – 5 TON", "thread_id": 3, "value_ton": [1, 5]},
            {"name": "Долго висят", "stale": True, "thread_id": 2},
        ]))
        watcher = MarketWatcher(
            None, make_config(self.db), self.storage, self.notifier,
            FakeOwnerChecker({1: (2, 1)}), None, profiles,
        )
        self.assertEqual(watcher._stale_profile().thread_id, 2)

    def test_old_lot_comes_back(self) -> None:
        watcher = self._watcher()
        listing = self._known_lot("A-10", days=9)

        watcher._check_stale(listing)
        asyncio.run(watcher._send_stale())

        self.assertEqual(len(self.notifier.texts), 1)
        self.assertIn("ВИСИТ 9 ДН.", self.notifier.texts[0])

    def test_fresh_lot_stays_quiet(self) -> None:
        watcher = self._watcher()
        listing = self._known_lot("A-11", days=0)

        watcher._check_stale(listing)
        self.assertEqual(watcher._stale, [])

    def test_reported_once(self) -> None:
        watcher = self._watcher()
        listing = self._known_lot("A-12", days=20)

        watcher._check_stale(listing)
        asyncio.run(watcher._send_stale())
        watcher._check_stale(listing)

        self.assertEqual(watcher._stale, [], "второй раз о том же не пишем")
        self.assertTrue(self.storage.has_hit("A-12", STALE_PROFILE))

    def test_lot_that_never_matched_is_skipped(self) -> None:
        """Лот не подходил под фильтры — он не станет нужным оттого, что повисел."""
        watcher = self._watcher()
        listing = self._known_lot("A-13", days=30, delivered=False)

        watcher._check_stale(listing)
        self.assertEqual(watcher._stale, [])

    def test_turned_off_by_config(self) -> None:
        watcher = self._watcher()
        object.__setattr__(watcher.config, "stale_days", 0)
        listing = self._known_lot("A-14", days=30)

        watcher._check_stale(listing)
        self.assertEqual(watcher._stale, [])


class StaleCardTest(unittest.TestCase):
    def test_card_says_how_long(self) -> None:
        from dataclasses import replace

        listing = replace(
            _to_listing(raw_gift("A-20", 700, 1), 1), listed_days=14
        )
        text, markup = stale_card(listing, EmojiSet.load(), seller="nastya")

        self.assertIn("ВИСИТ 14 ДН.", text)
        self.assertIn("@nastya", text)
        rows = markup["inline_keyboard"]
        self.assertTrue(any("Написать" in b["text"] for row in rows for b in row))


if __name__ == "__main__":
    unittest.main()
