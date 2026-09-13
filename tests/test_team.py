"""Топ тима: заявка, приём админом, отметка «не работает»."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sales.bot import menu_keyboard, team_screen  # noqa: E402
from sales.store import SalesStore  # noqa: E402
from sales.team import IDLE_DAYS, PERKS, TEAM_LINK  # noqa: E402


def actions(payload: dict) -> list[str]:
    return [
        button.get("callback_data", "") or button.get("url", "")
        for row in payload["inline_keyboard"]
        for button in row
    ]


class StoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = SalesStore(Path(self.tmp.name) / "sales.db")
        self.addCleanup(self.store.close)

    def test_application_waits_for_review(self) -> None:
        member = self.store.team_request(7, "работал с подарками", "nastya")

        self.assertEqual(member.status, "review")
        self.assertEqual([m.user_id for m in self.store.team_list("review")], [7])
        self.assertEqual(self.store.team_count()["review"], 1)

    def test_accepting_makes_a_member(self) -> None:
        self.store.team_request(7, "го")
        self.assertTrue(self.store.set_team_status(7, "member"))
        self.assertEqual(self.store.team_member(7).status, "member")
        self.assertFalse(
            self.store.set_team_status(7, "member"), "второй раз не принимаем"
        )

    def test_idle_mark_only_for_members(self) -> None:
        self.store.team_request(7, "го")
        self.assertFalse(self.store.mark_team_idle(7), "заявку не отмечаем")

        self.store.set_team_status(7, "member")
        self.assertTrue(self.store.mark_team_idle(7))
        self.assertIsNotNone(self.store.team_member(7).idle_at)

    def test_exclusion_clears_the_mark(self) -> None:
        self.store.team_request(7, "го")
        self.store.set_team_status(7, "member")
        self.store.mark_team_idle(7)

        self.store.set_team_status(7, "declined")
        member = self.store.team_member(7)
        self.assertEqual(member.status, "declined")
        self.assertIsNone(member.idle_at)

    def test_declined_may_apply_again(self) -> None:
        self.store.team_request(7, "го")
        self.store.set_team_status(7, "declined")

        again = self.store.team_request(7, "теперь работаю")
        self.assertEqual(again.status, "review")
        self.assertEqual(self.store.team_member(7).note, "теперь работаю")


class FakeSales:
    def __init__(self, store: SalesStore) -> None:
        self.store = store
        self.emoji = None


class ScreenTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = SalesStore(Path(self.tmp.name) / "sales.db")
        self.addCleanup(self.store.close)
        self.sales = FakeSales(self.store)

    def test_menu_has_the_team_button(self) -> None:
        self.assertIn("team", actions(menu_keyboard(None)))

    def test_newcomer_sees_perks_and_the_rule(self) -> None:
        text, markup = team_screen(self.sales, 7)

        for perk in PERKS:
            self.assertIn(perk, text)
        self.assertIn(str(IDLE_DAYS), text)
        self.assertIn("teamgo", actions(markup))
        self.assertNotIn(TEAM_LINK, text, "ссылку до приёма не даём")

    def test_applicant_waits_without_the_link(self) -> None:
        self.store.team_request(7, "го")
        text, markup = team_screen(self.sales, 7)

        self.assertIn("проверке", text)
        self.assertNotIn(TEAM_LINK, actions(markup))

    def test_member_gets_the_link_and_the_rule(self) -> None:
        self.store.team_request(7, "го")
        self.store.set_team_status(7, "member")
        text, markup = team_screen(self.sales, 7)

        self.assertIn(TEAM_LINK, actions(markup))
        self.assertIn(str(IDLE_DAYS), text)


if __name__ == "__main__":
    unittest.main()
