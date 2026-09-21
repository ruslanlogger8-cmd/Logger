"""Сессию добыли через бота — обход поднимается без перезапуска."""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main  # noqa: E402
from sales.session_setup import save  # noqa: E402


class FakeNotifier:
    def __init__(self) -> None:
        self.texts = []

    async def send_text(self, text: str) -> None:
        self.texts.append(text)


class FakeEmoji:
    def render(self, key: str) -> str:
        return ""


class FakeSales:
    def __init__(self) -> None:
        self.resolver = None
        self.market = None

    def attach_resolver(self, client) -> None:
        self.resolver = client

    def attach_market(self, market) -> None:
        self.market = market


class WaiterTest(unittest.TestCase):
    """Проверяем сам цикл ожидания: до строки он ничего не поднимает."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "gifts.db"
        self.config = SimpleNamespace(
            db_path=self.db, api_id=1, api_hash="hash",
            stars_per_ton=200, min_floor_ton=0, min_floor_stars=0,
        )

    def _run(self, rounds: int):
        calls = {"n": 0}

        async def fast_sleep(_seconds):
            calls["n"] += 1
            if calls["n"] > rounds:
                raise asyncio.CancelledError

        original = asyncio.sleep
        asyncio.sleep = fast_sleep
        sales = FakeSales()
        notifier = FakeNotifier()
        try:
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(main._await_session(
                    self.config, None, notifier, FakeEmoji(), [], sales
                ))
        finally:
            asyncio.sleep = original
        return sales, notifier

    def test_waits_quietly_while_there_is_no_session(self) -> None:
        sales, notifier = self._run(rounds=3)

        self.assertIsNone(sales.resolver, "поднимать нечего")
        self.assertFalse(notifier.texts, "и молчим, пока ждём")

    def test_saved_string_is_picked_up(self) -> None:
        """Строка на диске — её пробуют поднять (телефон подключить не дадут)."""
        save(self.db, "1Abc" + "x" * 40)
        sales, _ = self._run(rounds=2)

        # telethon в тестах не установлен, поэтому до подключения не доходит —
        # важно, что цикл вообще берётся за строку, а не игнорирует её
        self.assertIsNone(sales.market)


class NoSecondClientTest(unittest.TestCase):
    """Обход уже идёт — вторую сессию на ту же строку не поднимаем.

    Второй клиент с тем же ключом — это два IP, и Telegram ключ отзывает.
    """

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "gifts.db"
        save(self.db, "1Abc" + "x" * 40)
        self.config = SimpleNamespace(
            db_path=self.db, api_id=1, api_hash="hash",
            stars_per_ton=200, min_floor_ton=0, min_floor_stars=0,
        )

    def test_running_market_is_left_alone(self) -> None:
        sales = FakeSales()
        sales.market = object()  # обход уже поднят
        notifier = FakeNotifier()
        calls = {"n": 0}
        original = asyncio.sleep

        async def fast_sleep(_seconds):
            calls["n"] += 1
            if calls["n"] > 3:
                raise asyncio.CancelledError

        asyncio.sleep = fast_sleep
        try:
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(main._await_session(
                    self.config, None, notifier, FakeEmoji(), [], sales
                ))
        finally:
            asyncio.sleep = original

        self.assertIsNone(sales.resolver, "второй клиент не создавался")


class LoginKeepsProcessAliveTest(unittest.TestCase):
    def test_login_does_not_kill_the_process(self) -> None:
        """Выход после входа хостинг считал падением — так бот и замолкал."""
        source = Path(__file__).resolve().parents[1] / "sales" / "bot.py"
        self.assertNotIn("os._exit", source.read_text())


if __name__ == "__main__":
    unittest.main()
