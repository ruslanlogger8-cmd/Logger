"""Очередь отправки: карточка уходит сразу, залп — пачками.

Порядок внутри пачки — по дате находки: что нашли раньше, то и уходит раньше.

Логгер за круг может найти сразу десятки лотов. Вывалить их подряд нельзя:
Telegram ответит 429, а канал превратится в кашу. Но и держать одиночную
находку двадцать секунд нельзя тем более — продавец в этот момент в телефоне,
и пишет ему тот, кто успел первым. Поэтому пауза только тогда, когда в очереди
что-то осталось.

Продавцы, которые прямо сейчас в сети, идут вперёд остальных.
"""
from __future__ import annotations

import asyncio
import logging

logger = logging.getLogger(__name__)


def _found_at(card: tuple) -> float:
    """Момент находки лота. По нему и идёт очередь: раньше нашли — раньше ушло.

    Оценка продавца и шанс сделки на порядок больше не влияют: в ленте важна
    дата, иначе свежий лот ждёт, пока уйдут накопленные.
    """
    listing = card[0]
    return getattr(listing, "seen_at", None) or 0.0


class SendQueue:
    def __init__(self, notifier, batch: int = 5, interval: float = 20.0) -> None:
        self.notifier = notifier
        self.batch = max(1, batch)
        self.interval = max(0.0, interval)
        self.urgent: list[tuple] = []   # продавец в сети — ждать нельзя
        self.normal: list[tuple] = []
        self._wake = asyncio.Event()
        self.sent = 0

    def enqueue(
        self, listing, owner, floor_ton, profile, price_ton, floor_stars=None
    ) -> None:
        card = (listing, owner, floor_ton, profile, price_ton, floor_stars)
        if getattr(owner, "seen_days", None) == 0:
            self.urgent.append(card)
        else:
            self.normal.append(card)
        self._wake.set()

    @property
    def pending(self) -> int:
        return len(self.urgent) + len(self.normal)

    def take(self) -> list[tuple]:
        """Пачка на отправку: сначала те, кто в сети, внутри — лучшие шансы."""
        portion = []
        for queue in (self.urgent, self.normal):
            queue.sort(key=_found_at)
            while len(portion) < self.batch and queue:
                portion.append(queue.pop(0))
        return portion

    async def run(self) -> None:
        logger.info(
            "Очередь отправки: до %s карточек за раз, пауза %.0f сек только "
            "когда есть очередь", self.batch, self.interval,
        )
        while True:
            if not self.pending:
                self._wake.clear()
                await self._wake.wait()

            for listing, owner, floor_ton, profile, price_ton, floor_stars in self.take():
                try:
                    await self.notifier.send_listing(
                        listing, owner, floor_ton, profile, price_ton, floor_stars
                    )
                    self.sent += 1
                except Exception as exc:  # одна битая карточка не рвёт очередь
                    logger.exception("Не отправил %s: %s", listing.slug, exc)

            # Очередь пуста — следующая находка уйдёт сразу, без ожидания
            if self.pending:
                logger.info("В очереди ещё %s карточек", self.pending)
                await asyncio.sleep(self.interval)
