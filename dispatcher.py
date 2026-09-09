"""Очередь отправки: карточка уходит сразу, залп — пачками.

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


def _chance(card: tuple) -> float:
    """Чем выше, тем раньше уходит карточка.

    Первым делом смотрим, насколько продавец не разбирается в подарках: с ним
    сделка и быстрее, и дешевле, а лента живёт секундами. Дальше — посчитанный
    по отметкам шанс сделки, и уже потом грубый приоритет.
    """
    listing = card[0]
    naive = getattr(listing, "naive", 0) / 100
    chance = getattr(listing, "sale_chance", None)
    if chance is None:
        chance = getattr(listing, "priority", 0.5)
    # Наивность весит больше: она видна сразу, а шанс сделки — оценка задним числом
    return naive * 2 + chance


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
            queue.sort(key=_chance, reverse=True)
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
