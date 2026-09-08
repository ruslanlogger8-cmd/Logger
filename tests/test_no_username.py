"""Без @ника продавца лот в темы не уходит: писать всё равно некому."""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from card import seller_username  # noqa: E402
from market_watcher import MarketWatcher, _to_listing  # noqa: E402
from storage import Storage  # noqa: E402
from test_market import FakeNotifier, FakeOwnerChecker, raw_gift  # noqa: E402
from test_watcher import make_config  # noqa: E402


class UsernameTest(unittest.TestCase):
    def test_nick_from_owner(self) -> None:
        listing = SimpleNamespace(owner_name="")
        owner = SimpleNamespace(username="@nastya")
        self.assertEqual(seller_username(listing, owner), "nastya")

    def test_nick_from_listing_when_owner_hides_it(self) -> None:
        listing = SimpleNamespace(owner_name="kyrokov1")
        self.assertEqual(seller_username(listing, SimpleNamespace(username="")), "kyrokov1")

    def test_digits_are_not_a_nick(self) -> None:
        listing = SimpleNamespace(owner_name="123456789")
        self.assertEqual(seller_username(listing, None), "")

    def test_nothing_at_all(self) -> None:
        self.assertEqual(seller_username(SimpleNamespace(owner_name=""), None), "")


class SkipsLotsWithoutNickTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.storage = Storage(Path(self.tmp.name) / "market.db")
        self.addCleanup(self.storage.close)
        self.notifier = FakeNotifier()
        self.config = make_config(Path(self.tmp.name) / "market.db")

    def _listing(self, slug: str, owner_name: str):
        raw = raw_gift(slug, 2500, 1)
        raw.owner_name = owner_name
        return _to_listing(raw, gift_id=1)

    def _watcher(self, usernames: dict[int, str]):
        checker = FakeOwnerChecker({1: (3, 1)}, usernames)
        return MarketWatcher(None, self.config, self.storage, self.notifier, checker)

    def test_lot_with_nick_goes_out(self) -> None:
        watcher = self._watcher({1: "kyrokov1"})
        self.assertTrue(asyncio.run(watcher._handle(self._listing("A-1", ""))))
        self.assertEqual([lot.slug for lot in self.notifier.sent], ["A-1"])

    def test_lot_without_nick_is_dropped(self) -> None:
        watcher = self._watcher({1: ""})
        self.assertFalse(asyncio.run(watcher._handle(self._listing("B-2", ""))))
        self.assertEqual(self.notifier.sent, [])
        self.assertEqual(watcher.stats.no_username, 1)

    def test_numeric_id_is_not_a_nick(self) -> None:
        watcher = self._watcher({1: "483920104"})
        self.assertFalse(asyncio.run(watcher._handle(self._listing("C-3", ""))))
        self.assertEqual(self.notifier.sent, [])


if __name__ == "__main__":
    unittest.main()
