"""Первый обход коллекции — молча: те лоты давно висят и уже отработаны."""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from market_watcher import MarketWatcher  # noqa: E402
from storage import Storage  # noqa: E402
from test_market import FakeNotifier, make_config, raw_gift  # noqa: E402


class WarmUpTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "stars.db"
        self.storage = Storage(self.db)
        self.addCleanup(self.storage.close)
        self.notifier = FakeNotifier()
        self.handled: list[str] = []

    def _api(self):
        """Фейковый telethon: запрос — просто словарь полей."""
        return SimpleNamespace(payments=SimpleNamespace(
            GetResaleStarGiftsRequest=lambda **fields: fields
        ))

    def _scan(self, watcher, gift_id: int = 77) -> None:
        with mock.patch("market_watcher.functions", self._api()):
            asyncio.run(watcher._scan(gift_id))

    def _watcher(self, lots) -> MarketWatcher:
        client = FakeClient(lots)
        watcher = MarketWatcher(
            client, make_config(self.db), self.storage, self.notifier, None
        )
        watcher.client = client

        async def handle(listing):
            self.handled.append(listing.slug)
            return True

        watcher._handle = handle
        return watcher

    def test_first_pass_is_silent_but_remembered(self) -> None:
        watcher = self._watcher([raw_gift("A-1", 900, 1), raw_gift("A-2", 950, 2)])
        self._scan(watcher)

        self.assertEqual(self.handled, [], "старые лоты в логи не идут")
        self.assertEqual(self.storage.collection_known(77), 2, "но запомнены")

    def test_new_lot_after_warm_up_goes_out(self) -> None:
        watcher = self._watcher([raw_gift("A-1", 900, 1)])
        self._scan(watcher)  # прогрев

        watcher = self._watcher([raw_gift("A-1", 900, 1), raw_gift("A-9", 990, 3)])
        self._scan(watcher)

        self.assertIn("A-9", self.handled, "свежий лот уходит")

    def test_known_collection_is_not_warmed_again(self) -> None:
        """У старой базы коллекции уже известны — молчать не надо."""
        watcher = self._watcher([raw_gift("B-1", 900, 1)])
        self.storage.save_listing(
            SimpleNamespace(
                slug="B-0", gift_id=77, num=1, title="Old", price_stars=900,
                owner_id=1, owner_name="x", model="", backdrop="", symbol="",
            ),
            False,
        )
        self._scan(watcher)

        self.assertEqual(self.handled, ["B-1"])


class FakeClient:
    """Отдаёт страницу витрины и собирает поля запроса."""

    def __init__(self, lots) -> None:
        self.lots = lots

    async def __call__(self, fields):
        return SimpleNamespace(gifts=self.lots)


if __name__ == "__main__":
    unittest.main()
