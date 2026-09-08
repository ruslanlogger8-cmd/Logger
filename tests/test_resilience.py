"""Обрыв связи с Telegram не должен останавливать логгер."""
from __future__ import annotations

import asyncio
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import market_watcher  # noqa: E402
from market_watcher import MarketWatcher  # noqa: E402


class RoundSurvivesTest(unittest.TestCase):
    """telethon отдаёт разрыв как ValueError('Request was unsuccessful N time(s)')."""

    def _watcher(self, rounds: list) -> MarketWatcher:
        watcher = object.__new__(MarketWatcher)
        watcher.config = SimpleNamespace(
            market_interval=0, market_min_price=0, market_max_price=0,
            min_floor_ton=0, owner_gifts_range=(1, 3), owner_level_range=(0, 1),
            only_stars=False,
        )
        watcher._failed_rounds = 0
        watcher._gift_ids = []
        self.calls = 0

        async def fake_round():
            self.calls += 1
            outcome = rounds.pop(0)
            if isinstance(outcome, BaseException):  # CancelledError — не Exception
                raise outcome

        async def fake_catalog():
            return [1, 2]

        watcher._round = fake_round
        watcher._load_gift_ids_stubborn = fake_catalog
        return watcher

    def test_broken_round_does_not_stop_the_logger(self) -> None:
        rounds = [
            ValueError("Request was unsuccessful 6 time(s)"),
            ValueError("Request was unsuccessful 6 time(s)"),
            None,
            asyncio.CancelledError(),
        ]
        watcher = self._watcher(rounds)

        with mock.patch.object(market_watcher, "RETRY_DELAY", 0):
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(watcher.run())

        self.assertEqual(self.calls, 4, "после сбоя круги продолжились")
        self.assertEqual(watcher._failed_rounds, 0, "удачный круг обнулил счётчик")

    def test_pause_grows_with_failures(self) -> None:
        from market_watcher import MAX_RETRY_DELAY, RETRY_DELAY, retry_delay

        self.assertEqual(retry_delay(1), RETRY_DELAY)
        self.assertEqual(retry_delay(3), RETRY_DELAY * 3)
        self.assertEqual(retry_delay(1000), MAX_RETRY_DELAY, "пауза не растёт вечно")


class CatalogWaitsTest(unittest.TestCase):
    def test_catalog_retries_until_it_comes(self) -> None:
        watcher = object.__new__(MarketWatcher)
        answers = [ValueError("Request was unsuccessful 6 time(s)"), [7, 8]]

        async def fake_load():
            answer = answers.pop(0)
            if isinstance(answer, BaseException):
                raise answer
            return answer

        watcher._load_gift_ids = fake_load

        with mock.patch.object(market_watcher, "RETRY_DELAY", 0):
            ids = asyncio.run(watcher._load_gift_ids_stubborn())

        self.assertEqual(ids, [7, 8])

    def test_old_telethon_is_not_worth_waiting(self) -> None:
        watcher = object.__new__(MarketWatcher)

        async def fake_load():
            raise RuntimeError("Обнови telethon")

        watcher._load_gift_ids = fake_load
        with self.assertRaises(RuntimeError):
            asyncio.run(watcher._load_gift_ids_stubborn())


if __name__ == "__main__":
    unittest.main()
