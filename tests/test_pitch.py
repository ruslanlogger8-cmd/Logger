"""Готовый текст первого сообщения продавцу."""
from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pitch import chat_url, first_message, pitch_block  # noqa: E402


class MessageTest(unittest.TestCase):
    def setUp(self) -> None:
        os.environ.pop("PITCH_TEXT", None)

    def test_default_text(self) -> None:
        """Стандартный текст без ссылки: ссылку покупатель добавит через {link}."""
        text = first_message("LunarSnake-123")
        self.assertEqual(text, "Привет, продаешь нфт? Предложу хорошую цену")

    def test_link_points_at_this_lot(self) -> None:
        """У продавца бывает несколько подарков — {link} снимает вопрос, о каком речь."""
        text = first_message("LunarSnake-123", "Привет\n\n{link}\n\nКакая край цена?")
        self.assertEqual(
            text, "Привет\n\nhttps://t.me/nft/LunarSnake-123\n\nКакая край цена?"
        )

    def test_no_hole_without_slug(self) -> None:
        text = first_message()
        self.assertNotIn("\n\n\n", text, "пустые строки схлопнуты")
        self.assertNotIn("t.me/nft", text)

    def test_text_can_be_changed(self) -> None:
        with mock.patch.dict(os.environ, {"PITCH_TEXT": "Здравствуй, {link}"}):
            self.assertEqual(
                first_message("A-1"), "Здравствуй, https://t.me/nft/A-1"
            )

    def test_empty_setting_falls_back(self) -> None:
        with mock.patch.dict(os.environ, {"PITCH_TEXT": "   "}):
            self.assertIn("продаешь нфт?", first_message("A-1"))

    def test_chat_url_carries_the_message(self) -> None:
        url = chat_url("@nastya", "A-1")
        self.assertTrue(url.startswith("https://t.me/nastya?text="), url)
        self.assertIn("%D0%9F%D1%80%D0%B8%D0%B2%D0%B5%D1%82", url, "текст вписан")
        self.assertNotIn(" ", url, "пробелы должны быть закодированы")

    def test_chat_url_without_username(self) -> None:
        self.assertEqual(chat_url("", "A-1"), "")
        self.assertEqual(chat_url(None), "")

    def test_block_is_copyable_and_escaped(self) -> None:
        with mock.patch.dict(os.environ, {"PITCH_TEXT": "Привет <b>"}):
            block = pitch_block("A-1")

        self.assertTrue(block.startswith("<pre>"), "Telegram даст кнопку копирования")
        self.assertIn("&lt;b&gt;", block, "разметка внутри текста экранирована")


if __name__ == "__main__":
    unittest.main()
