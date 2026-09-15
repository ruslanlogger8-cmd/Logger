"""Логгер помнит переписку: по ней видно, кто просился в тиму."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sales.bot import _wants_team  # noqa: E402
from sales.store import SalesStore  # noqa: E402


class InboxTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = SalesStore(Path(self.tmp.name) / "sales.db")
        self.addCleanup(self.store.close)

    def test_every_message_is_kept(self) -> None:
        self.store.save_message(7, "хочу в тиму", username="vasya")
        self.store.save_message(7, "ну что там")

        self.assertEqual(self.store.inbox_count(), 2)
        self.assertEqual([m["text"] for m in self.store.inbox_of(7)][-1], "хочу в тиму")

    def test_people_are_grouped(self) -> None:
        self.store.save_message(7, "первое", username="vasya")
        self.store.save_message(7, "второе")
        self.store.save_message(9, "я тоже")

        people = {p["user_id"]: p for p in self.store.inbox_people()}
        self.assertEqual(people[7]["n"], 2)
        self.assertEqual(people[9]["n"], 1)

    def test_photo_without_text_is_kept_too(self) -> None:
        self.store.save_message(7, "", photo_id="photo-1")
        self.assertEqual(self.store.inbox_of(7)[0]["photo_id"], "photo-1")

    def test_application_words_are_spotted(self) -> None:
        self.assertTrue(_wants_team("хочу в тиму"))
        self.assertTrue(_wants_team("Примите заявку пожалуйста"))
        self.assertTrue(_wants_team("готов работать"))
        self.assertFalse(_wants_team("а сколько стоит подписка"))
        self.assertFalse(_wants_team(""))

    def test_journal_keeps_every_action(self) -> None:
        self.store.save_event(7, "button", "team", "vasya")
        self.store.save_event(7, "team", "заявка: работал с подарками")
        self.store.save_event(7, "team", "принят в тиму")

        self.assertEqual(self.store.events_count(), 3)
        self.assertEqual(
            [e["detail"] for e in self.store.events_of(7)][0], "принят в тиму",
            "свежее — первым",
        )
        self.assertEqual(len(self.store.events(kind="team")), 2)

    def test_application_history_is_not_lost(self) -> None:
        """Заявку переписали, но журнал помнит обе."""
        self.store.team_request(7, "первая попытка", "vasya")
        self.store.save_event(7, "team", "заявка: первая попытка", "vasya")
        self.store.set_team_status(7, "declined")
        self.store.save_event(7, "team", "заявка отклонена", "vasya")
        self.store.team_request(7, "вторая попытка", "vasya")
        self.store.save_event(7, "team", "заявка: вторая попытка", "vasya")

        history = [e["detail"] for e in self.store.events_of(7)]
        self.assertIn("заявка: первая попытка", history)
        self.assertIn("заявка отклонена", history)
        self.assertIn("заявка: вторая попытка", history)

    def test_manual_admission_makes_a_member(self) -> None:
        """Заявка потерялась — админ берёт человека в тиму руками."""
        self.store.team_request(7, "взят вручную", "vasya")
        self.store.set_team_status(7, "member")

        member = self.store.team_member(7)
        self.assertEqual(member.status, "member")
        self.assertEqual(member.mention, "@vasya")


if __name__ == "__main__":
    unittest.main()
