"""Тесты фильтров маркета на фейковых объектах MTProto (без сети)."""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from market_watcher import MarketWatcher, _to_listing  # noqa: E402
from owner_filter import OwnerProfile  # noqa: E402
from storage import Storage  # noqa: E402
from test_watcher import make_config  # noqa: E402


class Model(SimpleNamespace):
    pass


class Backdrop(SimpleNamespace):
    pass


class Pattern(SimpleNamespace):
    pass


def raw_gift(slug: str, price: int, owner_id: int, backdrop: str = "Onyx Black"):
    return SimpleNamespace(
        slug=slug,
        num=int(slug.split("-")[-1]),
        title=slug.replace("-", " #"),
        resell_stars=price,
        owner_id=SimpleNamespace(user_id=owner_id),
        owner_name="Seller",
        attributes=[
            Model(name="Aqua", rarity_permille=5),
            Backdrop(name=backdrop, rarity_permille=20),
            Pattern(name="Bow", rarity_permille=4),
        ],
    )


class FakeNotifier:
    def __init__(self) -> None:
        self.sent: list = []

    async def send_listing(self, listing, owner=None, floor_ton=None, profile=None,
                           price_ton=None, floor_stars=None) -> None:
        self.sent.append(listing)


NEW_ACCOUNT_ID = 7_900_000_000  # регистрация 2025 года: фильтр новичков пропускает


class FakeOwnerChecker:
    def __init__(
        self,
        profiles: dict[int, tuple[int, int]],
        usernames: dict[int, str] | None = None,
    ) -> None:
        self.profiles = profiles
        self.usernames = usernames or {}

    async def profile(self, user):
        data = self.profiles.get(user)
        if data is None:
            return None
        # Продавец по умолчанию проходит отбор: в сети, с единственным лотом,
        # аккаунт свежий (id из диапазона регистраций 2025 года)
        return OwnerProfile(
            # По умолчанию продавец русскоязычный: темы берут только таких
            username=self.usernames.get(user, f"ivan{user}"),
            nft_gifts=data[0], level=data[1], user_id=NEW_ACCOUNT_ID + user,
            on_sale=1, seen_days=0, online=True, has_photo=True,
        )


class StarsOnlyRequestTest(unittest.TestCase):
    """Просим у Telegram только звёздные лоты — TON не выгребаем зря."""

    def _watcher(self, client):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        storage = Storage(Path(tmp.name) / "stars.db")
        self.addCleanup(storage.close)
        config = make_config(Path(tmp.name) / "stars.db")
        return MarketWatcher(client, config, storage, FakeNotifier(), None)

    def _api(self, knows_flag: bool):
        """Фейковый telethon: запрос собирается в словарь полей."""
        def build(**fields):
            if not knows_flag and "stars_only" in fields:
                raise TypeError("unexpected keyword argument 'stars_only'")
            return fields

        return SimpleNamespace(
            payments=SimpleNamespace(GetResaleStarGiftsRequest=build)
        )

    def test_flag_is_sent(self) -> None:
        from unittest import mock

        seen = []

        class Client:
            async def __call__(self, request):
                seen.append(request)
                return SimpleNamespace(gifts=[])

        watcher = self._watcher(Client())
        with mock.patch("market_watcher.functions", self._api(knows_flag=True)):
            asyncio.run(watcher._scan(1))

        self.assertTrue(seen[0].get("stars_only"), seen[0])
        self.assertTrue(watcher._stars_only)

    def test_old_telethon_falls_back(self) -> None:
        """Библиотека старее слоя — работаем как раньше, фильтруя сами."""
        from unittest import mock

        seen = []

        class Client:
            async def __call__(self, request):
                seen.append(request)
                return SimpleNamespace(gifts=[])

        watcher = self._watcher(Client())
        with mock.patch("market_watcher.functions", self._api(knows_flag=False)):
            asyncio.run(watcher._scan(1))
            self.assertEqual(len(seen), 1, "до клиента дошёл только запрос без флага")
            self.assertNotIn("stars_only", seen[0])
            self.assertFalse(watcher._stars_only)

            # Второй круг флаг уже не пробует
            asyncio.run(watcher._scan(1))
            self.assertNotIn("stars_only", seen[1])


class ListingParseTest(unittest.TestCase):
    def test_reads_price_and_attributes(self) -> None:
        listing = _to_listing(raw_gift("PlushPepe-7", 1500, 42), gift_id=1)
        self.assertEqual(listing.price_stars, 1500)
        self.assertEqual(listing.owner_id, 42)
        self.assertEqual(listing.backdrop, "Onyx Black")
        self.assertEqual(listing.backdrop_rarity, "2.0%")
        self.assertEqual(listing.model, "Aqua")
        self.assertEqual(listing.url, "https://t.me/nft/PlushPepe-7")

    def test_price_from_amount_list(self) -> None:
        raw = raw_gift("PlushPepe-8", 0, 42)
        del raw.resell_stars
        raw.resell_amount = [SimpleNamespace(amount=900)]
        self.assertEqual(_to_listing(raw, 1).price_stars, 900)

    def test_rarest_attribute_and_combo(self) -> None:
        """Цену задаёт самый редкий атрибут, а связка редких — это грааль."""
        raw = raw_gift("A-20", 900, 1)
        raw.attributes = [
            Model(name="Gold", rarity_permille=50),        # 5%
            Backdrop(name="Black Hole", rarity_permille=5),  # 0.5%
            Pattern(name="Bow", rarity_permille=40),       # 4%
        ]
        listing = _to_listing(raw, 1)

        self.assertEqual(listing.rarest, ("Фон", "Black Hole", 5))
        self.assertEqual(listing.backdrop_rarity, "0.5%")
        # 0.05 × 0.005 × 0.04 = 0.00001 → 0.01‰
        self.assertAlmostEqual(listing.combo_permille, 0.01, places=4)

    def test_rarity_missing(self) -> None:
        raw = raw_gift("A-21", 900, 1)
        raw.attributes = [Model(name="Aqua", rarity_permille=None)]
        listing = _to_listing(raw, 1)
        self.assertEqual(listing.rarest, ("", "", 0))
        self.assertEqual(listing.combo_permille, 0.0)

    def test_offer_minimum(self) -> None:
        """Порог оффера продавца — по нему видно, примут ли низкое предложение."""
        raw = raw_gift("A-9", 900, 1)
        raw.offer_min_stars = 125
        self.assertEqual(_to_listing(raw, 1).offer_min_stars, 125)

        # Поля нет или оно пустое — порог неизвестен
        self.assertIsNone(_to_listing(raw_gift("A-10", 900, 1), 1).offer_min_stars)
        raw.offer_min_stars = 0
        self.assertIsNone(_to_listing(raw, 1).offer_min_stars)

    def test_telegram_valuation(self) -> None:
        """Оценка подарка: звёзды из value_amount, доллары — из центов."""
        raw = raw_gift("A-11", 900, 1)
        raw.value_amount = 1200
        raw.value_currency = "XTR"
        raw.value_usd_amount = 1450

        listing = _to_listing(raw, 1)
        self.assertEqual(listing.value_stars, 1200)
        self.assertAlmostEqual(listing.value_usd, 14.5)

        # Оценка не в звёздах — в звёздную строку её не тащим
        raw.value_currency = "TON"
        self.assertIsNone(_to_listing(raw, 1).value_stars)
        self.assertAlmostEqual(_to_listing(raw, 1).value_usd, 14.5)

        plain = _to_listing(raw_gift("A-12", 900, 1), 1)
        self.assertIsNone(plain.value_stars)
        self.assertIsNone(plain.value_usd)

    def test_valuation_in_ton(self) -> None:
        """Оценку Telegram считает и в TON — тогда сумма приходит в нанотонах."""
        raw = raw_gift("A-13", 900, 1)
        raw.value_amount = 5_200_000_000
        raw.value_currency = "TON"
        raw.value_usd_amount = 1700

        listing = _to_listing(raw, 1)
        self.assertIsNone(listing.value_stars)
        self.assertAlmostEqual(listing.value_ton, 5.2)
        self.assertAlmostEqual(listing.value_usd, 17.0)

    def test_require_premium_flag(self) -> None:
        raw = raw_gift("A-14", 900, 1)
        raw.require_premium = True
        self.assertTrue(_to_listing(raw, 1).require_premium)
        self.assertFalse(_to_listing(raw_gift("A-15", 900, 1), 1).require_premium)

    def test_currency_by_the_ton_only_flag(self) -> None:
        """Реальный формат: у каждого лота StarsTonAmount-пересчёт, решает флаг.

        Живой ответ маркета показал: в `resell_amount` даже звёздного лота
        лежат StarsAmount и StarsTonAmount, а тоновость лота отдаётся флагом
        `resale_ton_only`. Ловить TON по типу суммы нельзя — так режется всё.
        """
        class StarsAmount(SimpleNamespace):
            pass

        class StarsTonAmount(SimpleNamespace):
            pass

        amounts = [StarsAmount(amount=900), StarsTonAmount(amount=5_000_000_000)]

        stars = raw_gift("A-1", 900, 1)
        stars.resell_amount = list(amounts)
        stars.resale_ton_only = False
        self.assertTrue(_to_listing(stars, 1).stars_native)

        ton = raw_gift("A-2", 900, 1)
        ton.resell_amount = list(amounts)
        ton.resale_ton_only = True
        self.assertFalse(_to_listing(ton, 1).stars_native)

    def test_currency_without_the_flag(self) -> None:
        """Старый слой без resale_ton_only: судим по списку сумм."""
        class TonAmount(SimpleNamespace):
            pass

        class StarsAmount(SimpleNamespace):
            pass

        # Прямое поле без списка сумм — лот звёздный
        self.assertTrue(_to_listing(raw_gift("A-3", 900, 1), 1).stars_native)

        ton_only = raw_gift("A-4", 900, 1)
        ton_only.resell_amount = [TonAmount(amount=5_000_000_000)]
        self.assertFalse(_to_listing(ton_only, 1).stars_native)

        with_stars = raw_gift("A-5", 900, 1)
        with_stars.resell_amount = [StarsAmount(amount=900)]
        self.assertTrue(_to_listing(with_stars, 1).stars_native)

    def test_currency_from_the_field(self) -> None:
        """Тип суммы может называться иначе — тогда смотрим поле currency."""
        raw = raw_gift("A-6", 900, 1)
        raw.resell_amount = [SimpleNamespace(amount=5_000_000_000, currency="TON")]
        self.assertFalse(_to_listing(raw, 1).stars_native)

    def test_skips_gift_without_price(self) -> None:
        raw = raw_gift("PlushPepe-9", 0, 42)
        del raw.resell_stars
        self.assertIsNone(_to_listing(raw, 1))


class MarketFilterTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        db = Path(self.tmp.name) / "market.db"
        self.storage = Storage(db)
        self.config = make_config(db)
        self.notifier = FakeNotifier()

    def tearDown(self) -> None:
        self.storage.close()
        self.tmp.cleanup()

    def _watcher(self, checker) -> MarketWatcher:
        return MarketWatcher(None, self.config, self.storage, self.notifier, checker)

    def test_price_and_owner_filters(self) -> None:
        checker = FakeOwnerChecker({
            1: (3, 1),    # подходит
            2: (3, 1),    # подходит по владельцу, но лот дорогой
            3: (20, 8),   # владелец крупный
        })
        watcher = self._watcher(checker)

        cases = [
            (raw_gift("A-1", 2500, 1), True),    # цена ок, владелец ок
            (raw_gift("B-2", 9000, 2), False),   # дороже потолка 3000
            (raw_gift("C-3", 1000, 3), False),   # владелец не подходит
            (raw_gift("D-4", 500, 99), False),   # профиль не резолвится
            (raw_gift("E-5", 500, 1, "Ivory"), False),  # фон не чёрный
        ]
        for raw, expected in cases:
            listing = _to_listing(raw, gift_id=1)
            got = asyncio.run(watcher._handle(listing))
            self.assertEqual(got, expected, f"{listing.slug} → {got}")

        self.assertEqual([listing.slug for listing in self.notifier.sent], ["A-1"])

    def test_price_range_has_a_floor(self) -> None:
        config = make_config(Path(self.tmp.name) / "market.db")
        object.__setattr__(config, "market_min_price", 1500)
        watcher = MarketWatcher(
            None, config, self.storage, self.notifier, FakeOwnerChecker({1: (3, 1)})
        )

        cheap = _to_listing(raw_gift("A-1", 900, 1), gift_id=1)
        good = _to_listing(raw_gift("B-2", 1500, 1), gift_id=1)

        self.assertFalse(asyncio.run(watcher._handle(cheap)))
        self.assertTrue(asyncio.run(watcher._handle(good)))

    def test_collection_floor_filter(self) -> None:
        class FakeFloors:
            def __init__(self, floors):
                self.floors = floors

            async def floor_stars_by_id(self, gift_id):
                return self.floors.get(gift_id)

        config = make_config(Path(self.tmp.name) / "market.db")
        object.__setattr__(config, "min_floor_stars", 700)
        object.__setattr__(config, "min_floor_ton", 0)
        floors = FakeFloors({1: 300, 2: 1200})  # коллекция 1 дешёвая, 2 дорогая

        watcher = MarketWatcher(
            None, config, self.storage, self.notifier,
            FakeOwnerChecker({1: (3, 1)}), floors,
        )

        cheap = _to_listing(raw_gift("A-1", 800, 1), gift_id=1)
        rich = _to_listing(raw_gift("B-2", 800, 1), gift_id=2)

        self.assertFalse(asyncio.run(watcher._handle(cheap)))
        self.assertTrue(asyncio.run(watcher._handle(rich)))

    def test_listing_is_not_reported_twice(self) -> None:
        watcher = self._watcher(FakeOwnerChecker({1: (3, 1)}))
        listing = _to_listing(raw_gift("A-1", 2500, 1), gift_id=1)

        asyncio.run(watcher._handle(listing))
        self.assertTrue(self.storage.listing_seen("A-1"))
        self.assertEqual(len(self.notifier.sent), 1)


class OnlyStarsTest(unittest.TestCase):
    """Лоты за TON отсекаются до всех фильтров и тем."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        db = Path(self.tmp.name) / "stars.db"
        self.storage = Storage(db)
        self.config = make_config(db)
        self.watcher = MarketWatcher(
            None, self.config, self.storage, FakeNotifier(), None
        )

    def tearDown(self) -> None:
        self.storage.close()
        self.tmp.cleanup()

    def _ton_lot(self, slug: str):
        class TonAmount(SimpleNamespace):
            pass

        raw = raw_gift(slug, 900, 1)
        raw.resell_amount = [TonAmount(amount=5_000_000_000)]
        return raw

    def test_ton_lot_is_dropped(self) -> None:
        self.assertIsNone(self.watcher._accept(self._ton_lot("A-1"), 1))
        self.assertEqual(self.watcher.stats.ton, 1)

    def test_star_lot_passes(self) -> None:
        listing = self.watcher._accept(raw_gift("A-2", 900, 1), 1)
        self.assertIsNotNone(listing)
        self.assertEqual(self.watcher.stats.ton, 0)

    def test_can_be_switched_off(self) -> None:
        object.__setattr__(self.config, "only_stars", False)
        self.assertIsNotNone(self.watcher._accept(self._ton_lot("A-3"), 1))

    def test_known_lot_is_dropped(self) -> None:
        self.watcher._accept(raw_gift("A-4", 900, 1), 1)
        self.storage.save_listing(_to_listing(raw_gift("A-4", 900, 1), 1), False)
        self.assertIsNone(self.watcher._accept(raw_gift("A-4", 900, 1), 1))


class TonRateTest(unittest.TestCase):
    """Курс считается из лотов, где Telegram отдал цену и в звёздах, и в TON."""

    def test_rate_from_samples(self) -> None:
        from market_watcher import TonRate

        rate = TonRate(fallback=200)
        self.assertEqual(rate.stars_per_ton, 200)  # без данных — запасной курс

        rate.observe(1400, 10.0)   # 140 звёзд за TON
        rate.observe(1420, 10.0)
        rate.observe(9999, 0)      # мусор игнорируем
        self.assertAlmostEqual(rate.stars_per_ton, 142.0, places=1)
        self.assertAlmostEqual(rate.to_ton(710), 5.0, places=1)

    def test_price_ton_from_nanotons(self) -> None:
        from market_watcher import _price_ton

        class TonAmount(SimpleNamespace):
            pass

        raw = SimpleNamespace(resell_amount=[TonAmount(amount=5_000_000_000)])
        self.assertAlmostEqual(_price_ton(raw), 5.0)

    def test_floor_filter_in_ton(self) -> None:
        class FakeFloors:
            async def floor_stars_by_id(self, gift_id):
                return {1: 280, 2: 1400}.get(gift_id)  # 2 и 10 TON при курсе 140

        tmp = tempfile.TemporaryDirectory()
        storage = Storage(Path(tmp.name) / "ton.db")
        notifier = FakeNotifier()
        config = make_config(Path(tmp.name) / "ton.db")
        object.__setattr__(config, "min_floor_ton", 5)
        object.__setattr__(config, "min_floor_stars", 0)

        watcher = MarketWatcher(
            None, config, storage, notifier, FakeOwnerChecker({1: (3, 1)}), FakeFloors()
        )
        watcher.ton_rate.observe(1400, 10.0)  # курс 140 звёзд за TON

        cheap = _to_listing(raw_gift("A-1", 800, 1), gift_id=1)
        rich = _to_listing(raw_gift("B-2", 800, 1), gift_id=2)

        self.assertFalse(asyncio.run(watcher._handle(cheap)))
        self.assertTrue(asyncio.run(watcher._handle(rich)))

        storage.close()
        tmp.cleanup()


class ValueRoutingTest(unittest.TestCase):
    """Темы делятся по настоящей цене подарка, а не по ценнику продавца."""

    def _listing(self, **fields):
        from dataclasses import replace

        return replace(_to_listing(raw_gift("V-1", 9000, 1), gift_id=1), **fields)

    def test_value_from_telegram_estimate(self) -> None:
        from market_watcher import TonRate, _value_in_ton

        rate = TonRate(fallback=140)
        listing = self._listing(value_ton=7.5)
        self.assertAlmostEqual(_value_in_ton(listing, rate, 99.0), 7.5)

    def test_value_from_stars_estimate(self) -> None:
        from market_watcher import TonRate, _value_in_ton

        rate = TonRate(fallback=140)
        listing = self._listing(value_ton=None, value_stars=1400)
        self.assertAlmostEqual(_value_in_ton(listing, rate, 99.0), 10.0)

    def test_falls_back_to_floor(self) -> None:
        from market_watcher import TonRate, _value_in_ton

        rate = TonRate(fallback=140)
        listing = self._listing(value_ton=None, value_stars=None)
        self.assertAlmostEqual(_value_in_ton(listing, rate, 12.0), 12.0)
        self.assertIsNone(_value_in_ton(listing, rate, None))

    def test_price_of_the_lot_does_not_decide(self) -> None:
        """Продавец просит 9000 ⭐ (64 TON), подарок стоит 3 — тема нижняя."""
        from profiles import profile_from_dict

        cheap = profile_from_dict({"name": "0 – 5 TON", "value_ton": [0, 5]}, 1)
        rich = profile_from_dict({"name": "20 – 30 TON", "value_ton": [20, 30]}, 2)

        self.assertTrue(cheap.matches_value_ton(3.0))
        self.assertFalse(rich.matches_value_ton(3.0))

    def test_lot_lands_in_the_bucket_of_its_value(self) -> None:
        from profiles import profile_from_dict

        class FakeFloors:
            async def floor_stars_by_id(self, gift_id):
                return 1400  # 10 TON при курсе 140

        tmp = tempfile.TemporaryDirectory()
        storage = Storage(Path(tmp.name) / "value.db")
        notifier = FakeNotifier()
        config = make_config(Path(tmp.name) / "value.db")

        profiles = [
            profile_from_dict({"name": "0 – 5 TON", "value_ton": [0, 5]}, 1),
            profile_from_dict({"name": "5 – 10 TON", "value_ton": [5, 10]}, 2),
        ]
        watcher = MarketWatcher(
            None, config, storage, notifier, None, FakeFloors(), profiles,
        )
        watcher.ton_rate.observe(1400, 10.0)

        listing = self._listing(slug="V-2", value_ton=None, value_stars=None)
        self.assertEqual(asyncio.run(watcher._handle_profiles(listing)), 1)
        self.assertEqual(storage.hit_profile("V-2"), "5 – 10 TON")

        storage.close()
        tmp.cleanup()


class LevelExtractionTest(unittest.TestCase):
    """Уровень телеграм-рейтинга лежит во вложенном stars_rating."""

    def test_level_from_stars_rating(self) -> None:
        from owner_filter import _level

        user_full = SimpleNamespace(stars_rating=SimpleNamespace(level=1))
        self.assertEqual(_level(user_full), 1)

    def test_level_flat_field(self) -> None:
        from owner_filter import _level

        self.assertEqual(_level(SimpleNamespace(level=4)), 4)

    def test_level_missing(self) -> None:
        from owner_filter import _level

        self.assertIsNone(_level(SimpleNamespace()))




class FloorFilterTest(unittest.TestCase):
    """Фильтр «коллекция стоит от N TON» на фейковом floor-провайдере."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "floor.db"
        self.storage = Storage(self.db)

    def tearDown(self) -> None:
        self.storage.close()
        self.tmp.cleanup()

    def test_cheap_collection_is_skipped(self) -> None:
        import asyncio as aio

        from test_watcher import FakeClient, FakeNotifier
        from watcher import GiftWatcher

        class FakeFloors:
            def __init__(self, ton_by_collection):
                self.ton = ton_by_collection

            async def is_worth(self, collection, min_ton):
                ton = self.ton.get(collection)
                return True if ton is None else ton >= min_ton

        config = make_config(self.db)
        object.__setattr__(config, "min_floor_ton", 5)

        notifier = FakeNotifier()
        watcher = GiftWatcher(
            config, FakeClient({1: "Onyx Black"}), self.storage, notifier,
            None, FakeFloors({"Cheap": 2.0}),
        )
        self.storage.set_cursor("Cheap", 0)
        aio.run(watcher._poll_collection("Cheap"))
        self.assertEqual(notifier.sent, [])

        watcher2 = GiftWatcher(
            config, FakeClient({1: "Onyx Black"}), self.storage, notifier,
            None, FakeFloors({"Rich": 9.0}),
        )
        self.storage.set_cursor("Rich", 0)
        aio.run(watcher2._poll_collection("Rich"))
        self.assertEqual(len(notifier.sent), 1)


if __name__ == "__main__":
    unittest.main()
