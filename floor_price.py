"""Floor-цена коллекции: самый дешёвый активный лот на витрине перепродажи.

Внешние площадки (Portals, Tonnel, MRKT) считают floor по своим листингам, но
цифра везде примерно совпадает со встроенным маркетом, а он доступен по MTProto
без ключей. Звёзды переводим в TON по курсу из STARS_PER_TON.
"""
from __future__ import annotations

import logging
import time

try:
    from telethon import functions
except ImportError:  # pragma: no cover
    functions = None

logger = logging.getLogger(__name__)

CACHE_TTL = 600  # floor меняется небыстро, 10 минут кэша хватает


def normalize(name: str) -> str:
    """'Plush Pepe' и 'PlushPepe' — одна и та же коллекция."""
    return "".join(ch for ch in name.lower() if ch.isalnum())


class FloorPrices:
    def __init__(self, client, stars_per_ton: float) -> None:
        self.client = client
        self.stars_per_ton = stars_per_ton
        self._gift_ids: dict[str, int] = {}
        self._cache: dict[str, tuple[float, int | None]] = {}

    async def load_catalog(self) -> int:
        """Слаг коллекции -> gift_id. Без этого floor не посчитать."""
        if functions is None:
            raise RuntimeError("Нужен telethon: pip install telethon")
        request = getattr(functions.payments, "GetStarGiftsRequest", None)
        if request is None:
            raise RuntimeError("Обнови telethon: pip install -U telethon")

        result = await self.client(request(hash=0))
        for gift in getattr(result, "gifts", []):
            gift_id = getattr(gift, "id", None)
            title = getattr(gift, "title", "") or ""
            if isinstance(gift_id, int) and title:
                self._gift_ids[normalize(title)] = gift_id
        logger.info("Каталог: %s коллекций", len(self._gift_ids))
        return len(self._gift_ids)

    async def floor_stars(self, collection: str) -> int | None:
        """Минимальная цена активного лота в звёздах. None — лотов нет."""
        key = normalize(collection)
        cached = self._cache.get(key)
        if cached and time.monotonic() - cached[0] < CACHE_TTL:
            return cached[1]

        gift_id = self._gift_ids.get(key)
        if gift_id is None:
            return None

        request = getattr(functions.payments, "GetResaleStarGiftsRequest", None)
        if request is None:
            return None

        try:
            result = await self.client(
                request(gift_id=gift_id, offset="", limit=1, sort_by_price=True)
            )
        except Exception as exc:  # RPC-ошибка не должна ронять опрос
            logger.debug("Floor %s: %s", collection, exc)
            return None

        from market_watcher import _price_stars

        prices = [
            price
            for price in (_price_stars(raw) for raw in getattr(result, "gifts", []))
            if price is not None
        ]
        floor = min(prices) if prices else None
        self._cache[key] = (time.monotonic(), floor)
        return floor

    async def floor_stars_by_id(self, gift_id: int) -> int | None:
        """Floor по id коллекции — для маркета, где slug не нужен."""
        key = f"id:{gift_id}"
        cached = self._cache.get(key)
        if cached and time.monotonic() - cached[0] < CACHE_TTL:
            return cached[1]

        request = getattr(functions.payments, "GetResaleStarGiftsRequest", None)
        if request is None:
            return None

        try:
            result = await self.client(
                request(gift_id=gift_id, offset="", limit=1, sort_by_price=True)
            )
        except Exception as exc:
            logger.debug("Floor id=%s: %s", gift_id, exc)
            return None

        from market_watcher import _price_stars

        prices = [
            price
            for price in (_price_stars(raw) for raw in getattr(result, "gifts", []))
            if price is not None
        ]
        floor = min(prices) if prices else None
        self._cache[key] = (time.monotonic(), floor)
        return floor

    async def is_worth_stars(self, gift_id: int, min_stars: int) -> bool:
        """Коллекция дороже порога в звёздах? Неизвестный floor не отсеиваем."""
        if min_stars <= 0:
            return True
        floor = await self.floor_stars_by_id(gift_id)
        return True if floor is None else floor >= min_stars

    async def floor_ton(self, collection: str) -> float | None:
        stars = await self.floor_stars(collection)
        if stars is None or self.stars_per_ton <= 0:
            return None
        return stars / self.stars_per_ton

    async def is_worth(self, collection: str, min_ton: float) -> bool:
        """Дороже порога? Неизвестный floor не отсеиваем — лучше лишнее уведомление."""
        if min_ton <= 0:
            return True
        ton = await self.floor_ton(collection)
        if ton is None:
            return True
        return ton >= min_ton
