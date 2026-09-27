"""Успешные сделки: хозяин пишет ник, лоты продавца становятся «продал»."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sales.store import SalesStore  # noqa: E402


class DealsStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = SalesStore(Path(self.tmp.name) / "sales.db")
        self.addCleanup(self.store.close)

    def test_nick_is_normalised(self) -> None:
        self.store.add_deal("@RubChi666", 1)
        self.assertEqual(self.store.deals()[0]["seller"], "rubchi666")

    def test_deals_accumulate_per_seller(self) -> None:
        self.assertEqual(self.store.add_deal("nick", 1), 1)
        self.assertEqual(self.store.add_deal("@nick", 1), 2, "вторая сделка с ним же")
        self.assertEqual(self.store.deals_count(), 2)

    def test_recent_window(self) -> None:
        self.store.add_deal("nick", 1)
        self.assertEqual(self.store.deals_count(24), 1)

    def test_admin_panel_has_the_button(self) -> None:
        from sales.bot import admin_keyboard

        first = admin_keyboard(None)["inline_keyboard"][0][0]
        self.assertEqual(first["callback_data"], "a:deal")


if __name__ == "__main__":
    unittest.main()
