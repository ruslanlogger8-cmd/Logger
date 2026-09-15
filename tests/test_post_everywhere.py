"""Пост хозяина: одно нажатие — группа, личка, закреп и вход в тиму."""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sales.bot import TEAM_START, _post_to_chat, broadcast, post_keyboard  # noqa: E402
from sales.store import SalesStore  # noqa: E402


class FakeBot:
    def __init__(self) -> None:
        self.messages = []
        self.pins = []

    async def send_message(self, chat_id, text, **kw):
        self.messages.append((chat_id, text, kw.get("reply_markup")))
        return type("Msg", (), {"message_id": 1})()

    async def send_photo(self, chat_id, photo_id, caption="", **kw):
        self.messages.append((chat_id, caption, kw.get("reply_markup")))
        return type("Msg", (), {"message_id": 1})()

    async def pin_chat_message(self, chat_id, message_id, **kw):
        self.pins.append(chat_id)


class FakeSales:
    def __init__(self, store: SalesStore) -> None:
        self.store = store
        self.bot = FakeBot()
        self.username = "Logger100bot"
        self.emoji = None
        self.config = type("Cfg", (), {"chat_id": "-100500"})()


class PostTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = SalesStore(Path(self.tmp.name) / "sales.db")
        self.addCleanup(self.store.close)
        self.store.remember(7, "vasya", "Вася")
        self.sales = FakeSales(self.store)

    def test_team_button_leads_into_the_bot(self) -> None:
        markup = post_keyboard(self.sales, with_team=True)
        button = markup["inline_keyboard"][0][0]

        self.assertIn("ТОП ТИМА", button["text"])
        self.assertEqual(
            button["url"], f"https://t.me/Logger100bot?start={TEAM_START}"
        )

    def test_no_button_when_not_asked(self) -> None:
        self.assertIsNone(post_keyboard(self.sales, with_team=False))

    def test_group_post_is_pinned_with_the_button(self) -> None:
        markup = post_keyboard(self.sales, with_team=True)
        posted = asyncio.run(_post_to_chat(self.sales, "текст", "", markup, pin=True))

        self.assertTrue(posted)
        chat, text, buttons = self.sales.bot.messages[0]
        self.assertEqual((chat, text), ("-100500", "текст"))
        self.assertIsNotNone(buttons, "кнопка тимы под постом")
        self.assertEqual(self.sales.bot.pins, ["-100500"])

    def test_broadcast_carries_the_button_and_pins(self) -> None:
        markup = post_keyboard(self.sales, with_team=True)
        sent, failed = asyncio.run(
            broadcast(self.sales, "текст", pin=True, markup=markup)
        )

        self.assertEqual((sent, failed), (1, 0))
        self.assertIsNotNone(self.sales.bot.messages[0][2])
        self.assertEqual(self.sales.bot.pins, [7])


if __name__ == "__main__":
    unittest.main()
