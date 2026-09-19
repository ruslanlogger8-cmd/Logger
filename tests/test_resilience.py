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


class ScanDelayTest(unittest.TestCase):
    """Флудвейт от Telegram замедляет обход, тишина — разгоняет обратно."""

    def _watcher(self, base: float = 0.5) -> MarketWatcher:
        watcher = object.__new__(MarketWatcher)
        watcher.config = SimpleNamespace(market_request_delay=base)
        watcher._scan_delay = base
        watcher._calm = 0
        watcher._floods = 0
        return watcher

    def test_flood_slows_the_scan_down(self) -> None:
        watcher = self._watcher()
        watcher._tune_delay(market_watcher.FLOOD_SIGN + 1)
        self.assertGreater(watcher._scan_delay, 0.5)
        self.assertEqual(watcher._floods, 1)

    def test_delay_never_grows_forever(self) -> None:
        watcher = self._watcher()
        for _ in range(100):
            watcher._tune_delay(market_watcher.FLOOD_SIGN + 1)
        self.assertEqual(watcher._scan_delay, market_watcher.MAX_SCAN_DELAY)

    def test_calm_scan_speeds_back_up(self) -> None:
        watcher = self._watcher()
        watcher._tune_delay(market_watcher.FLOOD_SIGN + 1)
        slowed = watcher._scan_delay

        for _ in range(market_watcher.CALM_ROUND):
            watcher._tune_delay(0.2)

        self.assertLess(watcher._scan_delay, slowed)

    def test_never_faster_than_configured(self) -> None:
        watcher = self._watcher(base=0.5)
        for _ in range(10 * market_watcher.CALM_ROUND):
            watcher._tune_delay(0.1)
        self.assertEqual(watcher._scan_delay, 0.5)


class ScanOrderTest(unittest.TestCase):
    """Быстрые круги идут по живым коллекциям, полный — каждый восьмой."""

    def _watcher(self, active: set[int], hot: set[int] | None = None):
        watcher = object.__new__(MarketWatcher)
        watcher._gift_ids = list(range(1, 101))
        watcher._round_no = 0
        watcher._cold_slice = 0
        watcher.storage = SimpleNamespace(
            active_collections=lambda hours=6: set(active),
            hot_collections=lambda hours=24: set(hot or ()),
        )
        return watcher

    def test_fast_round_takes_only_live_ones(self) -> None:
        watcher = self._watcher(active={3, 7, 11, 42, 90, 91})
        self.assertEqual(watcher._scan_order(), [3, 7, 11, 42, 90, 91])

    def test_every_eighth_round_is_full(self) -> None:
        watcher = self._watcher(active={3, 7, 11, 42, 90, 91})
        sizes = [len(watcher._scan_order()) for _ in range(market_watcher.FULL_EVERY)]
        self.assertEqual(sizes[0], 6, "первый круг быстрый")
        self.assertGreater(sizes[-1], 6, "восьмой — полный")

    def test_without_live_collections_everything_is_scanned(self) -> None:
        watcher = self._watcher(active=set())
        self.assertEqual(len(watcher._scan_order()), 100)

    def test_even_one_live_collection_is_enough_for_a_fast_round(self) -> None:
        """Выставили лот — коллекция живая, и обойти надо её, а не все сто."""
        watcher = self._watcher(active={3})
        self.assertEqual(watcher._scan_order(), [3])


class DisconnectTest(unittest.TestCase):
    """Оборвалась связь — поднимаем её, а не долбим все коллекции подряд."""

    def _watcher(self, client):
        watcher = object.__new__(MarketWatcher)
        watcher.client = client
        return watcher

    def test_connected_client_is_left_alone(self) -> None:
        client = SimpleNamespace(is_connected=lambda: True)
        watcher = self._watcher(client)
        self.assertTrue(asyncio.run(watcher._ensure_connected()))

    def test_dropped_link_is_reported_not_repaired(self) -> None:
        """Своими руками не подключаемся: telethon сделает это аккуратнее, а
        второй connect() поверх его реконнекта отзывает ключ сессии."""
        connects = []

        async def connect():
            connects.append(1)

        client = SimpleNamespace(is_connected=lambda: False, connect=connect)
        watcher = self._watcher(client)

        self.assertFalse(asyncio.run(watcher._ensure_connected()))
        self.assertEqual(connects, [], "connect() руками не звали")

    def test_no_client_no_connection(self) -> None:
        self.assertFalse(asyncio.run(self._watcher(None)._ensure_connected()))

    def test_long_round_is_cut_and_continues_next_time(self) -> None:
        """Флудвейты растянули круг — хвост уходит в следующий, а не теряется."""
        watcher = object.__new__(MarketWatcher)
        watcher.client = SimpleNamespace(is_connected=lambda: True)
        watcher.stats = None
        watcher.config = SimpleNamespace(
            owner_lookup_limit=10, market_request_delay=0,
            market_round_minutes=0.001,  # ~0,06 секунды: круг обрежется сразу
        )
        watcher._lots_by_owner = {}
        watcher._reload_scorer = lambda: None
        watcher._scan_order = lambda: [1, 2, 3, 4]
        watcher._scan_delay = 0.05
        watcher._floods = 0

        scanned = []

        async def scan(gift_id):
            scanned.append(gift_id)

        watcher._scan = scan
        asyncio.run(watcher._round())

        self.assertLess(len(scanned), 4, "круг обрезали по времени")
        self.assertEqual(
            watcher._tail, [g for g in (1, 2, 3, 4) if g not in scanned],
            "недосмотренное запомнили",
        )

    def test_round_stops_without_a_link(self) -> None:
        """Круг не начинается вслепую: внешний цикл подождёт и повторит."""
        watcher = object.__new__(MarketWatcher)
        watcher.client = SimpleNamespace(is_connected=lambda: False)
        watcher.stats = None
        watcher.config = SimpleNamespace(
            owner_lookup_limit=10, market_request_delay=0.1
        )
        watcher._lots_by_owner = {}
        watcher._reload_scorer = lambda: None
        watcher._scan_order = lambda: [1, 2, 3]
        watcher._scan_delay = 0.1
        watcher._floods = 0

        with self.assertRaises(RuntimeError):
            asyncio.run(watcher._round())
