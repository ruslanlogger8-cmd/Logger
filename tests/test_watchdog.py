"""Сторож: обход встал — перезапускаемся, а не стоим часами."""
from __future__ import annotations

import asyncio
import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main  # noqa: E402

from time import monotonic  # noqa: E402


class FakeEmoji:
    def render(self, key: str) -> str:
        return ""


class FakeNotifier:
    def __init__(self) -> None:
        self.texts = []

    async def send_text(self, text: str) -> None:
        self.texts.append(text)


def run_watchdog(market, notifier, sleeps: int = 1):
    """Гоняем сторожа несколько кругов с мгновенными паузами."""
    calls = {"n": 0}

    async def fast_sleep(_seconds):
        calls["n"] += 1
        if calls["n"] > sleeps:
            raise asyncio.CancelledError

    original = asyncio.sleep
    asyncio.sleep = fast_sleep
    try:
        asyncio.run(main._watchdog(market, notifier, FakeEmoji()))
    finally:
        asyncio.sleep = original


class WatchdogTest(unittest.TestCase):
    def test_stuck_round_restarts_the_process(self) -> None:
        # Круг начался давно и не двигается: round_done стоит на месте
        market = SimpleNamespace(
            round_done=5, last_round_at=0.0,
            round_started_at=monotonic() - main.STUCK_MINUTES * 60 * 2,
        )
        notifier = FakeNotifier()

        with self.assertRaises(SystemExit):
            run_watchdog(market, notifier, sleeps=2)
        self.assertTrue(notifier.texts, "о перезапуске сказали в чат")

    def test_moving_round_is_left_alone(self) -> None:
        market = SimpleNamespace(
            round_done=5, last_round_at=0.0,
            round_started_at=monotonic() - main.STUCK_MINUTES * 60 * 2,
        )
        notifier = FakeNotifier()

        def advance(_seconds):
            market.round_done += 1  # обход идёт

        calls = {"n": 0}
        original = asyncio.sleep

        async def fast_sleep(_seconds):
            calls["n"] += 1
            advance(_seconds)
            if calls["n"] > 3:
                raise asyncio.CancelledError

        asyncio.sleep = fast_sleep
        try:
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(main._watchdog(market, notifier, FakeEmoji()))
        finally:
            asyncio.sleep = original
        self.assertFalse(notifier.texts, "живой обход не трогаем")

    def test_young_silence_is_not_a_hang(self) -> None:
        """Круг только начался — ждать рано."""
        market = SimpleNamespace(
            round_done=0, last_round_at=0.0, round_started_at=monotonic(),
        )
        notifier = FakeNotifier()

        with self.assertRaises(asyncio.CancelledError):
            run_watchdog(market, notifier, sleeps=2)
        self.assertFalse(notifier.texts)


if __name__ == "__main__":
    unittest.main()


class WatchdogReconnectTest(unittest.TestCase):
    """С событием сторож не роняет процесс, а зовёт переподключение."""

    def test_stuck_round_asks_for_a_reconnect(self) -> None:
        market = SimpleNamespace(
            round_done=5, last_round_at=0.0,
            round_started_at=monotonic() - main.STUCK_MINUTES * 60 * 2,
        )
        notifier = FakeNotifier()
        calls = {"n": 0}
        original = asyncio.sleep

        async def fast_sleep(_seconds):
            calls["n"] += 1
            if calls["n"] > 3:
                raise asyncio.CancelledError

        async def go():
            dead = asyncio.Event()
            await main._watchdog(market, notifier, FakeEmoji(), dead)
            return dead.is_set()

        asyncio.sleep = fast_sleep
        try:
            woken = asyncio.run(go())
        finally:
            asyncio.sleep = original

        self.assertTrue(woken, "переподключение запрошено")
        self.assertIn("переподключаюсь", notifier.texts[0])
