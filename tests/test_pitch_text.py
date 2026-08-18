"""Свой текст первого сообщения: у каждого подписчика свой."""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pitch import chat_url, first_message, pitch_block  # noqa: E402
from sales.store import SalesStore  # noqa: E402


class TemplateTest(unittest.TestCase):
    def test_own_text_wins(self) -> None:
        text = first_message("Gift-1", "Хай, {link} за сколько отдашь?")
        self.assertEqual(text, "Хай, https://t.me/nft/Gift-1 за сколько отдашь?")

    def test_empty_falls_back_to_default(self) -> None:
        self.assertEqual(first_message("Gift-1"), first_message("Gift-1", "   "))
        self.assertIn("Какая край цена", first_message("Gift-1"))

    def test_text_without_link_is_allowed(self) -> None:
        self.assertEqual(first_message("Gift-1", "Продашь?"), "Продашь?")

    def test_chat_url_carries_own_text(self) -> None:
        url = chat_url("nastya", "Gift-1", "Продашь?")
        self.assertTrue(url.startswith("https://t.me/nastya?text="))
        self.assertIn("%D0%9F%D1%80%D0%BE%D0%B4%D0%B0%D1%88%D1%8C", url)

    def test_block_carries_own_text(self) -> None:
        self.assertIn("Продашь?", pitch_block("Gift-1", "Продашь?"))


class StoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SalesStore(Path(self.tmp.name) / "sales.db")

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def test_save_and_read(self) -> None:
        self.store.set_pitch(7, "Хай {link}")
        self.assertEqual(self.store.get_pitch(7), "Хай {link}")

    def test_each_user_has_his_own(self) -> None:
        self.store.set_pitch(7, "первый")
        self.store.set_pitch(8, "второй")
        self.assertEqual(self.store.get_pitch(7), "первый")
        self.assertEqual(self.store.get_pitch(8), "второй")

    def test_unknown_user_has_none(self) -> None:
        self.assertEqual(self.store.get_pitch(99), "")

    def test_rewrite(self) -> None:
        self.store.set_pitch(7, "старый")
        self.store.set_pitch(7, "новый")
        self.assertEqual(self.store.get_pitch(7), "новый")

    def test_empty_clears(self) -> None:
        self.store.set_pitch(7, "свой")
        self.store.set_pitch(7, "   ")
        self.assertEqual(self.store.get_pitch(7), "")

    def test_clear(self) -> None:
        self.store.set_pitch(7, "свой")
        self.assertTrue(self.store.clear_pitch(7))
        self.assertFalse(self.store.clear_pitch(7))


class ScreenTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SalesStore(Path(self.tmp.name) / "sales.db")
        self.sales = SimpleNamespace(store=self.store, emoji=None)

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def _screen(self, user_id: int = 7):
        from sales.bot import text_screen

        return text_screen(self.sales, user_id)

    def test_default_screen_has_no_reset(self) -> None:
        text, markup = self._screen()
        data = [b["callback_data"] for row in markup["inline_keyboard"] for b in row]

        self.assertIn("Какая край цена", text)
        self.assertIn("text:edit", data)
        self.assertNotIn("text:reset", data, "сбрасывать нечего")

    def test_own_text_screen(self) -> None:
        self.store.set_pitch(7, "Хай, {link} почём?")
        text, markup = self._screen()
        data = [b["callback_data"] for row in markup["inline_keyboard"] for b in row]

        self.assertIn("Хай, https://t.me/nft/Slug-123 почём?", text)
        self.assertIn("text:reset", data)

    def test_menu_has_the_button(self) -> None:
        from sales.bot import tariffs_keyboard
        from sales.tariffs import DEFAULT_TARIFFS

        rows = tariffs_keyboard(DEFAULT_TARIFFS)["inline_keyboard"]
        data = [b["callback_data"] for row in rows for b in row]
        self.assertIn("text", data)


class SaveTest(unittest.TestCase):
    """Приём текста от человека: длинный не берём, без ссылки — предупреждаем."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SalesStore(Path(self.tmp.name) / "sales.db")
        self.replies = []

        outer = self

        class Message:
            from_user = SimpleNamespace(id=7)

            async def answer(self, text, **fields):
                outer.replies.append(text)

        self.message = Message()
        self.sales = SimpleNamespace(
            store=self.store, emoji=None, awaiting_text={7}, fancy_menu=False,
        )

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def _save(self, raw: str) -> None:
        from sales.bot import _save_pitch

        asyncio.run(_save_pitch(self.message, self.sales, raw))

    def test_saved(self) -> None:
        self._save("Хай, {link} почём?")

        self.assertEqual(self.store.get_pitch(7), "Хай, {link} почём?")
        self.assertNotIn(7, self.sales.awaiting_text, "ввод закончен")

    def test_too_long_is_refused(self) -> None:
        from sales.bot import MAX_PITCH_LEN

        self._save("а" * (MAX_PITCH_LEN + 1))

        self.assertEqual(self.store.get_pitch(7), "")
        self.assertIn("Слишком длинно", self.replies[-1])
        self.assertIn(7, self.sales.awaiting_text, "ждём нормальный текст")

    def test_missing_link_is_warned_but_saved(self) -> None:
        self._save("Продашь?")

        self.assertEqual(self.store.get_pitch(7), "Продашь?")
        self.assertIn("Ссылки на подарок", self.replies[-1])


if __name__ == "__main__":
    unittest.main()
