"""Слежка за новыми апгрейдами: держим курсор по коллекции и щупаем следующие номера."""
from __future__ import annotations

import asyncio
import logging
import time

from config import Config
from gift_parser import Gift, GiftClient
from notifier import Notifier
from storage import Storage

logger = logging.getLogger(__name__)

PROBE_LIMIT = 1_000_000
MAX_PER_ROUND = 50  # сколько новых подарков забирать за один круг, чтобы не залипнуть


class GiftWatcher:
    def __init__(
        self,
        config: Config,
        client: GiftClient,
        storage: Storage,
        notifier: Notifier,
        owner_checker=None,
        floor_prices=None,
    ) -> None:
        self.config = config
        self.client = client
        self.storage = storage
        self.notifier = notifier
        self.owner_checker = owner_checker
        self.floor_prices = floor_prices
        self.semaphore = asyncio.Semaphore(config.concurrency)
        # Счётчики для сводки: на каком фильтре отсеиваются подарки
        self.counters = {
            "seen": 0, "backdrop": 0, "floor": 0,
            "owner": 0, "owner_unknown": 0, "matched": 0,
        }
        # Сколько первых подарков разобрать в чат по косточкам
        self.diagnose_left = config.diagnose

    def _badge(self, key: str, fallback: str) -> str:
        """Значок из набора эмодзи, если он подключён к отправителю."""
        emoji = getattr(self.notifier, "emoji", None)
        return emoji.render(key) if emoji is not None else fallback

    async def _explain(self, gift: Gift, matched: bool, reasons: list[str]) -> None:
        """Разбор одной карточки: что за подарок и почему прошёл или нет."""
        verdict = "прошёл" if matched else "отсеян"
        text = (
            f"{self._badge('diagnose', '🔬')} Разбор: {verdict}\n\n"
            f"<a href=\"{gift.url}\">{gift.title}</a>\n"
            f"Фон: {gift.backdrop or '—'}\n"
            f"Модель: {gift.model or '—'}\n"
            f"Владелец на странице: {gift.owner_username or 'скрыт'}\n"
        )
        if reasons:
            text += "\nПричины отсева:\n" + "\n".join(f"• {r}" for r in reasons)
        await self.notifier.send_text(text)

    async def run(self) -> None:
        await self._bootstrap_all()
        alive = sum(
            1 for name in self.config.collections
            if (self.storage.get_cursor(name) or 0) > 0
        )
        logger.info(
            "Слежу за %s коллекциями (живых %s), фильтр фона: %s",
            len(self.config.collections), alive,
            ", ".join(self.config.backdrop_keywords) or "любой",
        )
        await self.notifier.send_text(
            f"{self._badge('search', '🔎')} Бутстрап готов: {alive} из "
            f"{len(self.config.collections)} коллекций на слежке"
        )

        last_report = time.monotonic()
        failed = 0
        while True:
            try:
                found = await self._poll_round()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # сеть отвалилась — круг пропускаем, но живём
                failed += 1
                logger.exception("Круг сорвался (%s подряд): %s", failed, exc)
                await asyncio.sleep(min(30 * failed, 300))
                continue
            failed = 0
            if found:
                total, matched = self.storage.stats()
                logger.info("Круг: +%s новых. Всего в базе %s, под фильтр %s", found, total, matched)

            if self.config.stats_interval > 0 and (
                time.monotonic() - last_report >= self.config.stats_interval
            ):
                try:
                    await self._report()
                except Exception as exc:  # сводка не повод останавливать опрос
                    logger.warning("Сводку не отправил: %s", exc)
                last_report = time.monotonic()

            await asyncio.sleep(self.config.poll_interval)

    async def _report(self) -> None:
        """Сводка в чат: видно, работает ли опрос и какой фильтр всё режет."""
        counters = self.counters
        logger.info("Сводка: %s", counters)
        badge = self._badge("stats", "📊")
        await self.notifier.send_text(
            f"{badge} Сводка за период\n"
            f"Новых апгрейдов: <b>{counters['seen']}</b>\n"
            f"Отсеяно по фону: {counters['backdrop']}\n"
            f"Отсеяно по цене коллекции: {counters['floor']}\n"
            f"Отсеяно по владельцу: {counters['owner']}\n"
            f"Профиль закрыт: {counters['owner_unknown']}\n"
            f"Прошло все фильтры: <b>{counters['matched']}</b>"
        )
        for key in counters:
            counters[key] = 0

    # --- старт ---

    async def _bootstrap_all(self) -> None:
        tasks = [self._bootstrap(name) for name in self.config.collections]
        await asyncio.gather(*tasks)

    async def _bootstrap(self, collection: str) -> None:
        if self.storage.get_cursor(collection) is not None:
            return
        async with self.semaphore:
            last = await self._find_last_num(collection)
        self.storage.set_cursor(collection, last)
        if last == 0:
            logger.warning("%s: апгрейдов не найдено (проверь слаг)", collection)
        else:
            logger.info("%s: старт с #%s", collection, last)

    async def _find_last_num(self, collection: str) -> int:
        """Экспоненциальный поиск вверх + бинарный — находим текущий максимум."""
        if not await self._exists(collection, 1):
            return 0

        low, step = 1, 1
        high = 2
        while high < PROBE_LIMIT and await self._exists(collection, high):
            low = high
            step *= 2
            high = low + step
        # low существует, high — нет
        while low + 1 < high:
            mid = (low + high) // 2
            if await self._exists(collection, mid):
                low = mid
            else:
                high = mid
        return low

    async def _exists(self, collection: str, num: int) -> bool:
        return await self.client.fetch_gift(collection, num) is not None

    # --- опрос ---

    async def _poll_round(self) -> int:
        results = await asyncio.gather(
            *(self._poll_collection(name) for name in self.config.collections),
            return_exceptions=True,
        )
        found = 0
        for collection, result in zip(self.config.collections, results):
            if isinstance(result, Exception):
                logger.exception("%s: ошибка опроса: %s", collection, result)
            else:
                found += result
        return found

    async def _poll_collection(self, collection: str) -> int:
        cursor = self.storage.get_cursor(collection)
        if cursor is None:
            return 0

        found = 0
        async with self.semaphore:
            while found < MAX_PER_ROUND:
                gift = await self._next_gift(collection, cursor)
                if gift is None:
                    break
                await self._handle(gift)
                cursor = gift.num
                self.storage.set_cursor(collection, cursor)
                found += 1
        return found

    async def _next_gift(self, collection: str, cursor: int) -> Gift | None:
        """Ищем следующий номер, перепрыгивая дыры до gap_tolerance."""
        for offset in range(1, self.config.gap_tolerance + 1):
            gift = await self.client.fetch_gift(collection, cursor + offset)
            if gift is not None:
                return gift
        return None

    async def _handle(self, gift: Gift) -> None:
        self.counters["seen"] += 1
        reasons: list[str] = []  # что отсекло — для режима диагностики

        matched = gift.matches_backdrop(self.config.backdrop_keywords)
        if not matched:
            self.counters["backdrop"] += 1
            reasons.append(f"фон «{gift.backdrop}» не в фильтре")

        # Коллекция должна стоить не меньше порога — дешёвые не интересны
        if matched and self.floor_prices is not None:
            matched = await self.floor_prices.is_worth(
                gift.collection, self.config.min_floor_ton
            )
            if not matched:
                self.counters["floor"] += 1
                if self.diagnose_left > 0:  # цену тянем только для разбора
                    ton = await self.floor_prices.floor_ton(gift.collection)
                    reasons.append(
                        f"коллекция стоит {ton:.1f} TON < {self.config.min_floor_ton:g}"
                        if ton is not None else "коллекция дешевле порога"
                    )
                else:
                    reasons.append("коллекция дешевле порога")

        profile = None

        # Профиль владельца тянем только для тех, кто уже прошёл по фону
        if matched and self.owner_checker is not None:
            if gift.owner_username:
                profile = await self.owner_checker.profile(gift.owner_username)
            else:
                # Владелец скрыт на странице — спрашиваем у MTProto по слагу
                by_slug = getattr(self.owner_checker, "profile_by_slug", None)
                if by_slug is not None:
                    profile = await by_slug(f"{gift.collection}-{gift.num}")

            if profile is None:
                # Профиль закрыт приватностью. По умолчанию не режем — иначе
                # отсеиваются почти все, у кого скрыт профиль
                self.counters["owner_unknown"] += 1
                if self.config.strict_owner:
                    matched = False
                    reasons.append("профиль владельца закрыт, STRICT_OWNER=1")
            elif not profile.fits(
                self.config.owner_gifts_range, self.config.owner_level_range
            ):
                matched = False
                self.counters["owner"] += 1
                level = profile.level if profile.level is not None else "?"
                reasons.append(
                    f"владелец: подарков {profile.nft_gifts}, уровень {level} — "
                    f"вне {self.config.owner_gifts_range} / {self.config.owner_level_range}"
                )

        if matched and not (gift.owner_username or getattr(profile, "username", "")):
            # Ника нет — написать продавцу нечем, карточка бесполезна
            matched = False
            self.counters["owner_unknown"] += 1
            reasons.append("у продавца нет @ника")

        if matched:
            self.counters["matched"] += 1

        if self.diagnose_left > 0:
            self.diagnose_left -= 1
            await self._explain(gift, matched, reasons)

        is_new = self.storage.save_gift(
            gift,
            matched,
            owner_gifts=profile.nft_gifts if profile else None,
            owner_level=profile.level if profile else None,
        )
        if not is_new:
            return
        if matched:
            logger.info(
                "🎯 %s #%s — фон %s, владелец @%s (подарков %s, лвл %s)",
                gift.collection, gift.num, gift.backdrop, gift.owner_username,
                profile.nft_gifts if profile else "?",
                profile.level if profile else "?",
            )
        if matched or self.config.notify_all:
            await self.notifier.send_gift(gift, matched, profile)
