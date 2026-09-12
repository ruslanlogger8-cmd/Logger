"""Вход за задание: уровни, заявка, проверка админом."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sales.bot import task_keyboard, task_pitch  # noqa: E402
from sales.store import SalesStore  # noqa: E402
from sales.tasks import AD_TEXT, TIERS, is_task, tier_by_id  # noqa: E402


def actions(payload: dict) -> list[str]:
    return [
        button.get("callback_data", "")
        for row in payload["inline_keyboard"]
        for button in row
    ]


class TiersTest(unittest.TestCase):
    def test_three_levels_with_growing_term(self) -> None:
        self.assertEqual([tier.id for tier in TIERS],
                         ["task:week", "task:month", "task:forever"])
        self.assertEqual([tier.days for tier in TIERS], [7, 30, 0])
        self.assertEqual([tier.term for tier in TIERS],
                         ["7 дней", "месяц", "навсегда"])

    def test_lookup(self) -> None:
        for tier in TIERS:
            self.assertIs(tier_by_id(tier.id), tier)
            self.assertTrue(is_task(tier.id))
        self.assertIsNone(tier_by_id("month"))
        self.assertFalse(is_task("month"), "обычный тариф — не задание")

    def test_ad_text_names_the_bot(self) -> None:
        self.assertIn("@logger100bot", AD_TEXT)


class ScreenTest(unittest.TestCase):
    def test_pitch_shows_the_text_and_terms(self) -> None:
        text = task_pitch(None)
        self.assertIn("@logger100bot", text)
        for tier in TIERS:
            self.assertIn(tier.name, text)
            self.assertIn(tier.term, text)

    def test_every_tier_has_a_button(self) -> None:
        self.assertEqual(
            [a for a in actions(task_keyboard(None)) if a.startswith("taskgo:")],
            [f"taskgo:{tier.id}" for tier in TIERS],
        )


class ApplicationTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = SalesStore(Path(self.tmp.name) / "sales.db")
        self.addCleanup(self.store.close)

    def test_application_waits_for_review(self) -> None:
        task = self.store.create_task(7, "task:week", "ссылки", "photo1", "nastya")

        self.assertEqual(task.status, "review")
        self.assertEqual(self.store.task_waiting(7).id, task.id)
        self.assertEqual([t.id for t in self.store.tasks("review")], [task.id])
        self.assertEqual(self.store.tasks_count()["review"], 1)

    def test_second_application_is_visible_to_the_bot(self) -> None:
        """Пока первая на проверке, вторую слать незачем — бот это видит."""
        self.store.create_task(7, "task:week", "ссылки")
        self.assertIsNotNone(self.store.task_waiting(7))

    def test_accepting_closes_it(self) -> None:
        task = self.store.create_task(7, "task:month", "ссылки")
        self.assertTrue(self.store.set_task_status(task.id, "done"))
        self.assertIsNone(self.store.task_waiting(7), "заявка закрыта")
        self.assertFalse(
            self.store.set_task_status(task.id, "declined"),
            "закрытую второй раз не трогаем",
        )

    def test_forever_tier_grants_endless_access(self) -> None:
        tier = tier_by_id("task:forever")
        subscription = self.store.grant(7, tier.id, tier.days)
        self.assertTrue(subscription.forever)

    def test_week_tier_grants_a_week(self) -> None:
        tier = tier_by_id("task:week")
        subscription = self.store.grant(7, tier.id, tier.days)
        self.assertFalse(subscription.forever)
        self.assertIn("7", subscription.left_label())


if __name__ == "__main__":
    unittest.main()
