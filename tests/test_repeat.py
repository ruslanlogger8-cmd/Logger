"""Одному продавцу — одно холодное сообщение."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from market_watcher import _to_listing  # noqa: E402
from owner_filter import OwnerProfile  # noqa: E402
from sales.claims import ClaimStore  # noqa: E402
from storage import Storage  # noqa: E402
from test_market import raw_gift  # noqa: E402


class HistoryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "history.db"
        self.storage = Storage(self.path)

    def tearDown(self) -> None:
        self.storage.close()
        self.tmp.cleanup()

    def _save(self, slug: str, owner_id: int = 500) -> None:
        listing = _to_listing(raw_gift(slug, 900, owner_id), 1)
        owner = OwnerProfile("nastya", nft_gifts=2, level=1, user_id=owner_id, on_sale=1)
        self.storage.save_signals(slug, "Девочки", listing, owner, 1000)

    def test_unknown_seller(self) -> None:
        self.assertEqual(self.storage.seller_history(500), (0, ""))
        self.assertEqual(self.storage.seller_history(None), (0, ""))
        self.assertEqual(self.storage.seller_history(0), (0, ""))

    def test_counts_lots_of_the_same_seller(self) -> None:
        self._save("Gift-1")
        self._save("Gift-2")
        self.assertEqual(self.storage.seller_history(500), (2, ""))

    def test_different_sellers_do_not_mix(self) -> None:
        self._save("Gift-1", owner_id=500)
        self._save("Gift-2", owner_id=777)
        self.assertEqual(self.storage.seller_history(500)[0], 1)
        self.assertEqual(self.storage.seller_history(777)[0], 1)

    def test_last_outcome_comes_back(self) -> None:
        self._save("Gift-1")
        self._save("Gift-2")

        claims = ClaimStore(self.path)
        claims.mark_outcome("Gift-1", 100, "no")
        claims.close()

        self.assertEqual(self.storage.seller_history(500), (2, "no"))



if __name__ == "__main__":
    unittest.main()
