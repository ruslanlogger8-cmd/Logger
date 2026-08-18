"""Выдача доступа из админки: по @нику и кнопками сроков."""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sales.bot import TERMS, SalesBot, terms_keyboard  # noqa: E402
from sales.store import SalesStore  # noqa: E402


class HoursTest(unittest.TestCase):
    """Срок можно задавать часами, а не только днями."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SalesStore(Path(self.tmp.name) / "sales.db")

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def test_one_hour(self) -> None:
        sub = self.store.grant(1, "manual", hours=1)
        self.assertFalse(sub.forever)
        self.assertTrue(sub.active())
        self.assertEqual(sub.left_label(), "1 ч.")

    def test_twelve_hours(self) -> None:
        self.assertEqual(self.store.grant(2, "manual", hours=12).left_label(), "12 ч.")

    def test_days_still_work(self) -> None:
        self.assertEqual(self.store.grant(3, "manual", days=7).left_label(), "7 дн.")

    def test_zero_is_forever(self) -> None:
        """Нулевой срок означал «навсегда» с самого начала — так и осталось."""
        self.assertTrue(self.store.grant(4, "manual", hours=0).forever)
        self.assertTrue(self.store.grant(5, "manual", days=0).forever)

    def test_hours_extend_an_active_subscription(self) -> None:
        first = self.store.grant(6, "manual", hours=2)
        second = self.store.grant(6, "manual", hours=2)
        self.assertGreater(second.expires_at, first.expires_at)


class TermsKeyboardTest(unittest.TestCase):
    def test_every_term_has_a_button(self) -> None:
        rows = terms_keyboard(None)["inline_keyboard"]
        buttons = [button for row in rows for button in row]

        self.assertEqual(len(buttons), len(TERMS) + 1, "плюс кнопка отмены")
        for label, hours in TERMS:
            self.assertTrue(
                any(label in b["text"] and b.get("callback_data") == f"a:term:{hours:g}"
                    for b in buttons),
                label,
            )

    def test_three_in_a_row(self) -> None:
        rows = terms_keyboard(None)["inline_keyboard"]
        for row in rows[:-1]:
            self.assertLessEqual(len(row), 3)

    def test_cancel_is_last(self) -> None:
        rows = terms_keyboard(None)["inline_keyboard"]
        self.assertEqual(rows[-1][0]["callback_data"], "a:menu")

    def test_forever_is_zero(self) -> None:
        self.assertIn(("Навсегда", 0), TERMS)


class PickerTest(unittest.TestCase):
    """Кнопка «выбрать человека»: id присылает сам Telegram."""

    def test_grant_and_revoke_differ(self) -> None:
        from sales.bot import REQUEST_GRANT, REQUEST_REVOKE

        self.assertNotEqual(REQUEST_GRANT, REQUEST_REVOKE)

    def test_button_asks_for_one_person(self) -> None:
        from sales.bot import REQUEST_GRANT, picker_keyboard

        button = picker_keyboard("grant").keyboard[0][0]
        request = button.request_users

        self.assertEqual(request.request_id, REQUEST_GRANT)
        self.assertEqual(request.max_quantity, 1)
        self.assertFalse(request.user_is_bot, "боты в подписчики не годятся")
        self.assertTrue(request.request_username, "ник нужен для подписи")

    def test_revoke_button_has_its_own_id(self) -> None:
        from sales.bot import REQUEST_REVOKE, picker_keyboard

        button = picker_keyboard("revoke").keyboard[0][0]
        self.assertEqual(button.request_users.request_id, REQUEST_REVOKE)


class KnownUsersTest(unittest.TestCase):
    """Кому выдавать — выбираем из нажавших /start."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SalesStore(Path(self.tmp.name) / "sales.db")

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def test_start_is_remembered(self) -> None:
        self.store.remember(7, "nastya", "Настя")
        users = self.store.known_users()

        self.assertEqual([u.user_id for u in users], [7])
        self.assertEqual(users[0].label(), "@nastya")

    def test_no_username_shows_the_name(self) -> None:
        self.store.remember(8, "", "Маша")
        self.assertEqual(self.store.known_users()[0].label(), "Маша")

    def test_nameless_shows_the_id(self) -> None:
        self.store.remember(9)
        self.assertEqual(self.store.known_users()[0].label(), "9")

    def test_username_is_refreshed(self) -> None:
        self.store.remember(10, "old", "Кто-то")
        self.store.remember(10, "new", "Кто-то")

        users = self.store.known_users()
        self.assertEqual(len(users), 1, "один человек — одна запись")
        self.assertEqual(users[0].username, "new")

    def test_fresh_first(self) -> None:
        self.store.remember(1, "first")
        self.store.remember(2, "second")
        self.store.conn.execute(
            "UPDATE known_users SET last_seen = '2020-01-01T00:00:00+00:00'"
            " WHERE user_id = 1"
        )
        self.assertEqual([u.user_id for u in self.store.known_users()], [2, 1])


class PeopleKeyboardTest(unittest.TestCase):
    """Список людей кнопками: ник на кнопке, id — в callback."""

    def setUp(self) -> None:
        from sales.bot import PAGE_SIZE

        self.page = PAGE_SIZE
        self.people = [(index, f"@user{index}") for index in range(1, 21)]

    def _rows(self, action: str = "grant", page: int = 0) -> list:
        from sales.bot import people_keyboard

        return people_keyboard(None, self.people, action, page)["inline_keyboard"]

    def test_first_page_is_limited(self) -> None:
        rows = self._rows()
        people = [r[0] for r in rows if r[0]["callback_data"].startswith("a:who:")]

        self.assertEqual(len(people), self.page)
        self.assertIn("@user1", people[0]["text"])
        self.assertEqual(people[0]["callback_data"], "a:who:1")

    def test_second_page_continues(self) -> None:
        rows = self._rows(page=1)
        first = next(r[0] for r in rows if r[0]["callback_data"].startswith("a:who:"))

        self.assertEqual(first["callback_data"], f"a:who:{self.page + 1}")

    def test_paging_buttons(self) -> None:
        labels = {b["callback_data"] for row in self._rows() for b in row}
        self.assertIn("a:grant:1", labels, "должна быть кнопка «Ещё»")
        self.assertNotIn("a:grant:-1", labels)

        labels = {b["callback_data"] for row in self._rows(page=1) for b in row}
        self.assertIn("a:grant:0", labels, "должна быть кнопка «Назад»")

    def test_revoke_uses_its_own_prefix(self) -> None:
        rows = self._rows("revoke")
        self.assertTrue(rows[0][0]["callback_data"].startswith("a:unwho:"))

    def test_manual_search_and_cancel_are_last(self) -> None:
        rows = self._rows()
        self.assertEqual(rows[-2][0]["callback_data"], "a:find:grant")
        self.assertEqual(rows[-1][0]["callback_data"], "a:menu")

    def test_page_number_parsed(self) -> None:
        from sales.bot import _page

        self.assertEqual(_page("a:grant"), 0)
        self.assertEqual(_page("a:grant:3"), 3)
        self.assertEqual(_page("a:revoke:x"), 0)


class CandidatesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SalesStore(Path(self.tmp.name) / "sales.db")
        self.sales = SimpleNamespace(store=self.store)

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def test_grant_lists_everyone_who_started(self) -> None:
        from sales.bot import grant_candidates

        self.store.remember(11, "vasya", "Вася")
        self.assertEqual(grant_candidates(self.sales), [(11, "@vasya")])

    def test_revoke_lists_only_subscribers(self) -> None:
        from sales.bot import revoke_candidates

        self.store.remember(11, "vasya")
        self.store.remember(12, "petya")
        self.store.grant(12, "manual", days=7, username="petya")

        people = revoke_candidates(self.sales)
        self.assertEqual([user_id for user_id, _ in people], [12])
        self.assertIn("@petya", people[0][1])
        self.assertIn("7 дн.", people[0][1], "видно, сколько осталось")

    def test_revoke_finds_the_nick_of_a_manual_grant(self) -> None:
        """Выдали по id — ник берём из тех, кто нажимал /start."""
        from sales.bot import revoke_candidates

        self.store.remember(13, "olya")
        self.store.grant(13, "manual", days=1)

        self.assertIn("@olya", revoke_candidates(self.sales)[0][1])


class FindUserTest(unittest.TestCase):
    """Ник ищет userbot: боту Telegram такого не разрешает."""

    def _bot(self, resolver=None) -> SimpleNamespace:
        sales = SimpleNamespace(resolver=resolver)
        sales.find_user = lambda raw: SalesBot.find_user(sales, raw)
        return sales

    def test_numeric_id(self) -> None:
        sales = self._bot()
        self.assertEqual(asyncio.run(sales.find_user("7320978699")), (7320978699, ""))

    def test_username_needs_the_userbot(self) -> None:
        self.assertIsNone(asyncio.run(self._bot().find_user("@nastya")))

    def test_username_resolved(self) -> None:
        class Resolver:
            async def get_entity(self, name):
                assert name == "nastya"
                return SimpleNamespace(id=555, username="nastya")

        sales = self._bot(Resolver())
        self.assertEqual(asyncio.run(sales.find_user("@nastya")), (555, "nastya"))

    def test_link_form(self) -> None:
        class Resolver:
            async def get_entity(self, name):
                return SimpleNamespace(id=777, username=name)

        sales = self._bot(Resolver())
        self.assertEqual(
            asyncio.run(sales.find_user("https://t.me/vasya")), (777, "vasya")
        )

    def test_unknown_username(self) -> None:
        class Resolver:
            async def get_entity(self, name):
                raise ValueError("нет такого")

        self.assertIsNone(asyncio.run(self._bot(Resolver()).find_user("@неттакого")))

    def test_empty_input(self) -> None:
        self.assertIsNone(asyncio.run(self._bot().find_user("   ")))


if __name__ == "__main__":
    unittest.main()
