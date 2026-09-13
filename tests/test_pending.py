"""Шаг диалога переживает перезапуск: бот не молчит на присланный ответ."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sales.bot import _forget_step, _restore_step  # noqa: E402
from sales.store import SalesStore  # noqa: E402


class FakeSales:
    """Только то, из чего состоит шаг диалога."""

    def __init__(self, store: SalesStore) -> None:
        self.store = store
        self.awaiting_team: set[int] = set()
        self.awaiting_task: dict[int, str] = {}
        self.awaiting_ad: set[int] = set()
        self.awaiting_text: set[int] = set()
        self.awaiting_days: set[int] = set()


class RestoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = SalesStore(Path(self.tmp.name) / "sales.db")
        self.addCleanup(self.store.close)
        self.sales = FakeSales(self.store)

    def test_team_application_survives_a_restart(self) -> None:
        self.store.set_pending(7, "team")
        _restore_step(self.sales, 7)  # как будто бот только что поднялся
        self.assertIn(7, self.sales.awaiting_team)

    def test_task_keeps_its_tier(self) -> None:
        self.store.set_pending(7, "task", "task:month")
        _restore_step(self.sales, 7)
        self.assertEqual(self.sales.awaiting_task[7], "task:month")

    def test_nothing_pending_nothing_restored(self) -> None:
        _restore_step(self.sales, 7)
        self.assertFalse(self.sales.awaiting_team)
        self.assertFalse(self.sales.awaiting_task)

    def test_memory_wins_over_the_base(self) -> None:
        """Шаг уже в памяти — из базы ничего не поднимаем."""
        self.sales.awaiting_text.add(7)
        self.store.set_pending(7, "team")
        _restore_step(self.sales, 7)
        self.assertNotIn(7, self.sales.awaiting_team)

    def test_menu_cancels_the_dialog(self) -> None:
        self.store.set_pending(7, "team")
        _restore_step(self.sales, 7)
        _forget_step(self.sales, 7)

        self.assertFalse(self.sales.awaiting_team)
        self.assertEqual(self.store.get_pending(7), ("", ""))

    def test_paid_ad_is_not_forgotten(self) -> None:
        """За рекламу заплачено — шаг остаётся, даже если человек ушёл в меню."""
        self.sales.awaiting_ad.add(7)
        self.store.set_pending(7, "ad")
        _forget_step(self.sales, 7)

        self.assertEqual(self.store.get_pending(7), ("ad", ""))


if __name__ == "__main__":
    unittest.main()
