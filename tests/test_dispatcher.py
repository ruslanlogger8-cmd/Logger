"""Очередь отправки: одиночная находка сразу, залп — пачками."""
from __future__ import annotations

import asyncio
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dispatcher import SendQueue  # noqa: E402


class FakeNotifier:
    def __init__(self, broken: set[str] | None = None) -> None:
        self.sent: list[str] = []
        self.broken = broken or set()

    async def send_listing(self, listing, owner=None, floor_ton=None, profile=None,
                           price_ton=None, floor_stars=None):
        if listing.slug in self.broken:
            raise RuntimeError("Telegram отказал")
        self.sent.append(listing.slug)


class Listing:
    def __init__(self, slug: str) -> None:
        self.slug = slug


class Owner:
    """Продавец: seen_days=0 значит «в сети прямо сейчас»."""

    def __init__(self, seen_days: int | None) -> None:
        self.seen_days = seen_days


def enqueue_many(queue: SendQueue, count: int, owner=None) -> None:
    for index in range(count):
        queue.enqueue(Listing(f"Gift-{index}"), owner, None, None, None, None)


async def drain(queue: SendQueue) -> None:
    """Крутим воркер, пока очередь не опустеет."""
    worker = asyncio.create_task(queue.run())
    for _ in range(200):
        if not queue.pending:
            break
        await asyncio.sleep(0)
    worker.cancel()


class SendQueueTest(unittest.TestCase):
    def test_sends_one_batch_per_tick(self) -> None:
        notifier = FakeNotifier()
        queue = SendQueue(notifier, batch=5, interval=20)
        enqueue_many(queue, 12)

        async def scenario() -> None:
            worker = asyncio.create_task(queue.run())
            await asyncio.sleep(0)  # даём воркеру разобрать первую пачку
            await asyncio.sleep(0)
            worker.cancel()

        asyncio.run(scenario())

        self.assertEqual(len(notifier.sent), 5)
        self.assertEqual(queue.pending, 7)

    def test_drains_over_several_ticks(self) -> None:
        notifier = FakeNotifier()
        queue = SendQueue(notifier, batch=5, interval=0)
        enqueue_many(queue, 12)

        asyncio.run(drain(queue))

        self.assertEqual(len(notifier.sent), 12)
        self.assertEqual(queue.pending, 0)

    def test_one_failure_does_not_stop_the_queue(self) -> None:
        notifier = FakeNotifier(broken={"Gift-1"})
        queue = SendQueue(notifier, batch=5, interval=0)
        enqueue_many(queue, 4)

        asyncio.run(drain(queue))

        self.assertEqual(notifier.sent, ["Gift-0", "Gift-2", "Gift-3"])

    def test_single_card_goes_out_without_waiting(self) -> None:
        """Одна находка не ждёт паузы: продавцу пишет тот, кто успел первым."""
        notifier = FakeNotifier()
        queue = SendQueue(notifier, batch=5, interval=999)
        enqueue_many(queue, 1)

        asyncio.run(drain(queue))

        self.assertEqual(notifier.sent, ["Gift-0"])

    def test_seller_online_jumps_the_queue(self) -> None:
        notifier = FakeNotifier()
        queue = SendQueue(notifier, batch=2, interval=0)

        queue.enqueue(Listing("Gift-old"), Owner(seen_days=3), None, None, None)
        queue.enqueue(Listing("Gift-live"), Owner(seen_days=0), None, None, None)

        self.assertEqual([card[0].slug for card in queue.take()],
                         ["Gift-live", "Gift-old"])

    def test_unknown_status_is_not_urgent(self) -> None:
        queue = SendQueue(FakeNotifier(), batch=5, interval=0)
        queue.enqueue(Listing("Gift-1"), Owner(seen_days=None), None, None, None)
        queue.enqueue(Listing("Gift-2"), None, None, None, None)

        self.assertEqual(queue.urgent, [])
        self.assertEqual(len(queue.normal), 2)

    def test_batch_is_never_zero(self) -> None:
        queue = SendQueue(FakeNotifier(), batch=0, interval=-5)
        self.assertEqual(queue.batch, 1)
        self.assertEqual(queue.interval, 0)


if __name__ == "__main__":
    unittest.main()
