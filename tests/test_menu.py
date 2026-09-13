"""Кнопки меню бота: синие, с премиум-иконкой, с откатом на обычные."""
from __future__ import annotations

import asyncio
import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import button_style  # noqa: E402
from button_style import ButtonStyle  # noqa: E402
from sales.bot import _reply, admin_keyboard, tariffs_keyboard  # noqa: E402
from sales.tariffs import load_tariffs  # noqa: E402


class MenuKeyboardTest(unittest.TestCase):
    def setUp(self) -> None:
        self.original = button_style.STYLE
        button_style.STYLE = ButtonStyle()
        button_style.STYLE.enable()

    def tearDown(self) -> None:
        button_style.STYLE = self.original

    def test_buttons_are_blue_with_premium_icons(self) -> None:
        payload = tariffs_keyboard(load_tariffs(), None)
        buttons = [b for row in payload["inline_keyboard"] for b in row]

        self.assertTrue(buttons)
        for button in buttons:
            if button.get("callback_data") == "team":
                continue  # тима нарочно зелёная — её должно быть видно
            self.assertEqual(button["style"], "primary", button["text"])
            self.assertTrue(button["icon_custom_emoji_id"], button["text"])

    def test_team_button_stands_out_and_goes_first(self) -> None:
        payload = tariffs_keyboard(load_tariffs(), None)
        first = payload["inline_keyboard"][0][0]

        self.assertEqual(first["callback_data"], "team")
        self.assertEqual(first["style"], "success", "зелёная, а не как все")

    def test_admin_keyboard_too(self) -> None:
        payload = admin_keyboard(None)
        for row in payload["inline_keyboard"]:
            for button in row:
                self.assertEqual(button["style"], "primary")
                self.assertTrue(button["icon_custom_emoji_id"])

    def test_no_decoration_when_disabled(self) -> None:
        button_style.STYLE = ButtonStyle()  # выключено
        payload = tariffs_keyboard(load_tariffs(), None)
        for row in payload["inline_keyboard"]:
            for button in row:
                self.assertNotIn("style", button)


class ReplyFallbackTest(unittest.TestCase):
    def setUp(self) -> None:
        self.original = button_style.STYLE
        button_style.STYLE = ButtonStyle()
        button_style.STYLE.enable()

    def tearDown(self) -> None:
        button_style.STYLE = self.original

    def test_falls_back_to_plain_buttons(self) -> None:
        sales = SimpleNamespace(fancy_menu=True, emoji=None)
        calls = []

        async def sender(text, reply_markup=None, parse_mode=None):
            calls.append(reply_markup)
            if len(calls) == 1:
                raise RuntimeError("can't parse InlineKeyboardButton: invalid button style specified")

        payload = tariffs_keyboard(load_tariffs(), None)
        asyncio.run(_reply(sender, sales, "текст", payload))

        self.assertEqual(len(calls), 2)
        self.assertFalse(sales.fancy_menu)
        for row in calls[1].inline_keyboard:
            for button in row:
                dumped = button.model_dump(exclude_none=True)
                self.assertNotIn("style", dumped)
                self.assertNotIn("icon_custom_emoji_id", dumped)

    def test_other_errors_bubble_up(self) -> None:
        sales = SimpleNamespace(fancy_menu=True, emoji=None)

        async def sender(text, reply_markup=None, parse_mode=None):
            raise RuntimeError("chat not found")

        with self.assertRaises(RuntimeError):
            asyncio.run(_reply(sender, sales, "текст", admin_keyboard(None)))
        self.assertTrue(sales.fancy_menu, "дело не в кнопках — флаг не трогаем")


class ErrorHandlerTest(unittest.TestCase):
    """Упавший обработчик виден админу, а не выглядит как «бот молчит»."""

    def test_error_reaches_admins_and_user(self) -> None:
        from sales.bot import on_error

        notified = []
        answered = []

        async def answer(text, **kwargs):
            answered.append(text)

        sales = SimpleNamespace(notify_admins=notified.append)
        event = SimpleNamespace(
            exception=ValueError("сломалось"),
            update=SimpleNamespace(
                callback_query=None, message=SimpleNamespace(answer=answer)
            ),
        )
        asyncio.run(on_error(event, sales))

        self.assertIn("ValueError: сломалось", notified[0])
        self.assertTrue(answered, "человеку тоже отвечаем")

    def test_callback_gets_an_alert(self) -> None:
        from sales.bot import on_error

        alerts = []

        async def cb_answer(text, **kwargs):
            alerts.append(text)

        sales = SimpleNamespace(notify_admins=lambda text: None)
        event = SimpleNamespace(
            exception=RuntimeError("бум"),
            update=SimpleNamespace(
                callback_query=SimpleNamespace(answer=cb_answer), message=None
            ),
        )
        asyncio.run(on_error(event, sales))
        self.assertTrue(alerts)


if __name__ == "__main__":
    unittest.main()
