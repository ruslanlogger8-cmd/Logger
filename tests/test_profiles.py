"""Тесты профилей: у каждого свои фильтры и свой адрес доставки."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from market_watcher import (  # noqa: E402
    COLD_SLICES,
    FULL_EVERY,
    MarketWatcher,
    _to_listing,
)
from owner_filter import OwnerProfile  # noqa: E402
from profiles import load_profiles, profile_from_dict  # noqa: E402
from storage import Storage  # noqa: E402
from test_market import NEW_ACCOUNT_ID, FakeOwnerChecker, raw_gift  # noqa: E402
from test_watcher import make_config  # noqa: E402


class RecordingNotifier:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []  # (профиль, слаг)

    async def send_listing(self, listing, owner=None, floor_ton=None, profile=None,
                           price_ton=None, floor_stars=None) -> None:
        self.sent.append((getattr(profile, "name", ""), listing.slug))


class ProfileParsingTest(unittest.TestCase):
    def test_defaults_are_permissive(self) -> None:
        profile = profile_from_dict({"name": "Все"}, 1)
        self.assertTrue(profile.matches_price(1))
        self.assertTrue(profile.matches_price(10**9))
        self.assertTrue(profile.matches_floor(None))
        self.assertTrue(profile.matches_owner(None))
        self.assertFalse(profile.wants_owner_check())

    def test_reads_filters(self) -> None:
        profile = profile_from_dict(
            {
                "name": "Новички",
                "thread_id": 5,
                "min_price": 500,
                "max_price": 3000,
                "min_floor_ton": 7,
                "backdrop": "black,onyx",
                "owner_gifts": [1, 4],
                "owner_level": [0, 1],
            },
            1,
        )
        self.assertEqual(profile.thread_id, 5)
        self.assertTrue(profile.matches_price(500))
        self.assertFalse(profile.matches_price(499))
        self.assertFalse(profile.matches_price(3001))
        self.assertTrue(profile.matches_floor(7.5))
        self.assertFalse(profile.matches_floor(6.9))
        self.assertTrue(profile.matches_text(profile.backdrop_keywords, "Onyx Black"))
        self.assertFalse(profile.matches_text(profile.backdrop_keywords, "Ivory"))
        self.assertTrue(profile.wants_owner_check())
        self.assertTrue(profile.matches_owner(OwnerProfile("x", 2, 1)))
        self.assertFalse(profile.matches_owner(OwnerProfile("x", 40, 9)))

    def test_number_range(self) -> None:
        profile = profile_from_dict({"name": "Средние", "num": [10000, 49999]}, 1)
        self.assertFalse(profile.matches_num(9999))
        self.assertTrue(profile.matches_num(10000))
        self.assertTrue(profile.matches_num(49999))
        self.assertFalse(profile.matches_num(50000))

    def test_number_range_without_upper_bound(self) -> None:
        profile = profile_from_dict({"name": "Крупные", "min_num": 100000}, 1)
        self.assertFalse(profile.matches_num(99999))
        self.assertTrue(profile.matches_num(10**9))

    def test_price_ton_range(self) -> None:
        profile = profile_from_dict({"name": "Девочки", "price_ton": [1, 15]}, 1)
        self.assertEqual((profile.min_price_ton, profile.max_price_ton), (1.0, 15.0))
        self.assertFalse(profile.matches_price_ton(0.5))
        self.assertTrue(profile.matches_price_ton(1.0))
        self.assertTrue(profile.matches_price_ton(14.9))
        self.assertFalse(profile.matches_price_ton(20.0))
        self.assertFalse(profile.matches_price_ton(None), "цена в TON неизвестна")

    def test_price_ton_is_optional(self) -> None:
        profile = profile_from_dict({"name": "Все"}, 1)
        self.assertTrue(profile.matches_price_ton(None))
        self.assertTrue(profile.matches_price_ton(999.0))

    def test_value_ton_range(self) -> None:
        """Тема делится по настоящей цене подарка, а не по ценнику продавца."""
        profile = profile_from_dict({"name": "5 – 10 TON", "value_ton": [5, 10]}, 1)
        self.assertTrue(profile.wants_value_ton())
        self.assertFalse(profile.matches_value_ton(4.9))
        self.assertTrue(profile.matches_value_ton(5.0))
        self.assertTrue(profile.matches_value_ton(10.0))
        self.assertFalse(profile.matches_value_ton(10.1))
        self.assertFalse(profile.matches_value_ton(None), "цену подарка не знаем")

    def test_value_ton_lower_bucket_has_no_floor(self) -> None:
        profile = profile_from_dict({"name": "0 – 5 TON", "value_ton": [0, 5]}, 1)
        self.assertTrue(profile.matches_value_ton(0.3))
        self.assertFalse(profile.matches_value_ton(5.5))

    def test_value_ton_is_optional(self) -> None:
        profile = profile_from_dict({"name": "Все"}, 1)
        self.assertFalse(profile.wants_value_ton())
        self.assertTrue(profile.matches_value_ton(None))
        self.assertTrue(profile.matches_value_ton(999.0))

    def test_female_only_flag(self) -> None:
        girls = profile_from_dict({"name": "Девочки", "female_only": True}, 1)
        self.assertTrue(girls.wants_owner_check())

        self.assertTrue(girls.matches_owner(OwnerProfile("nastya_1", 2, 1)))
        self.assertTrue(
            girls.matches_owner(OwnerProfile("cryptoshop", 2, 1, first_name="Дарья"))
        )
        self.assertFalse(girls.matches_owner(OwnerProfile("ivan_petrov", 2, 1)))
        # Профиль закрыт — проверять нечем, лот мимо даже с женским именем в лоте
        self.assertFalse(girls.matches_owner(None, "Алина"))
        self.assertFalse(girls.matches_owner(None, ""))

    def test_only_stars_flag(self) -> None:
        stars = profile_from_dict({"name": "Звёзды", "only_stars": True}, 1)
        self.assertTrue(stars.matches_currency(True))
        self.assertFalse(stars.matches_currency(False))

        any_currency = profile_from_dict({"name": "Любые"}, 1)
        self.assertTrue(any_currency.matches_currency(False))

    def test_load_from_json_string(self) -> None:
        raw = json.dumps([{"name": "A"}, {"name": "B"}])
        profiles = load_profiles(Path("/nonexistent.json"), raw)
        self.assertEqual([p.name for p in profiles], ["A", "B"])

    def test_broken_json_is_reported(self) -> None:
        with self.assertRaises(RuntimeError):
            load_profiles(Path("/nonexistent.json"), "{не json")


class ProfileRoutingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "profiles.db"
        self.storage = Storage(self.db)
        self.notifier = RecordingNotifier()

    def tearDown(self) -> None:
        self.storage.close()
        self.tmp.cleanup()

    def _watcher(self, profiles, floors=None, checker=None):
        return MarketWatcher(
            None, make_config(self.db), self.storage, self.notifier,
            checker or FakeOwnerChecker(
                {1: (2, 1), 2: (40, 9), 3: (2, 1)},
                {1: "nastya_kotik", 2: "ivan", 3: "ivan_petrov"},
            ),
            floors, profiles,
        )

    def test_lot_goes_to_the_first_matching_profile(self) -> None:
        """Один NFT — одна карточка: побеждает первая подошедшая тема."""
        profiles = load_profiles(Path("/nonexistent.json"), json.dumps([
            {"name": "Дорогие", "min_price": 5000},
            {"name": "Чёрные", "backdrop": "black"},
            {"name": "Дешёвые", "max_price": 1000},
        ]))
        watcher = self._watcher(profiles)

        cheap = _to_listing(raw_gift("A-1", 800, 1), gift_id=1)
        asyncio.run(watcher._handle_profiles(cheap))

        # 800 ⭐ с фоном Onyx Black подходит «Чёрным» и «Дешёвым» — уйдёт к первым
        self.assertEqual([name for name, _ in self.notifier.sent], ["Чёрные"])

    def test_lot_never_repeats_in_another_topic(self) -> None:
        profiles = load_profiles(Path("/nonexistent.json"), json.dumps([
            {"name": "Чёрные", "backdrop": "black"},
            {"name": "Все"},
        ]))
        watcher = self._watcher(profiles)
        listing = _to_listing(raw_gift("A-2", 800, 1), gift_id=1)

        asyncio.run(watcher._handle_profiles(listing))
        self.storage.conn.execute("DELETE FROM listings")  # как будто увидели заново
        asyncio.run(watcher._handle_profiles(listing))

        self.assertEqual([name for name, _ in self.notifier.sent], ["Чёрные"])

    def test_same_owner_never_twice(self) -> None:
        """Второй лот того же продавца не уходит, даже если база потерялась."""
        profiles = load_profiles(Path("/nonexistent.json"), json.dumps([
            {"name": "Новички", "new_seller": True},
        ]))
        watcher = self._watcher(profiles)

        asyncio.run(watcher._handle_profiles(_to_listing(raw_gift("C-1", 800, 1), 1)))
        # Том не подключён — историю стёрло, но продавца процесс помнит
        self.storage.conn.execute("DELETE FROM lot_signals")
        self.storage.conn.execute("DELETE FROM listings")
        asyncio.run(watcher._handle_profiles(_to_listing(raw_gift("C-2", 850, 1), 1)))

        self.assertEqual(len(self.notifier.sent), 1, "второй лот того же продавца")

    def test_owner_filter_per_profile(self) -> None:
        profiles = load_profiles(Path("/nonexistent.json"), json.dumps([
            {"name": "Новички", "owner_gifts": [1, 4], "owner_level": [0, 1]},
            {"name": "Все подряд"},
        ]))
        watcher = self._watcher(profiles)

        whale = _to_listing(raw_gift("B-2", 900, 2), gift_id=1)  # 40 подарков, лвл 9
        asyncio.run(watcher._handle_profiles(whale))

        self.assertEqual([name for name, _ in self.notifier.sent], ["Все подряд"])

    def test_value_ranges_do_not_overlap(self) -> None:
        """Реальный конфиг: подарок попадает ровно в одну ценовую тему."""
        profiles = load_profiles(Path(__file__).resolve().parents[1] / "profiles.json")
        price_topics = {p.name for p in profiles if p.wants_value_ton()}
        self.assertEqual(len(price_topics), 3)

        class FakeFloors:
            """Флор задаём лоту: по нему и считается настоящая цена подарка."""

            def __init__(self) -> None:
                self.stars = 0

            async def floor_stars_by_id(self, gift_id):
                return self.stars

        floors = FakeFloors()
        # Каждый лот — свой продавец: одного и того же логгер показывает раз
        owners = {owner: (2, 1) for owner in (11, 12, 13, 14)}
        # Ник мужской: иначе лот заберёт тема «Девочки» — она первая
        nicks = {owner: f"ivan{owner}" for owner in owners}
        watcher = self._watcher(
            profiles, floors=floors, checker=FakeOwnerChecker(owners, nicks)
        )
        watcher.ton_rate.observe(1400, 10.0)  # курс 140 звёзд за TON

        for index, (ton, expected) in enumerate((
            (3.0, "1 – 5 TON"),
            (7.0, "5 – 10 TON"),
            (12.0, "10 – 20 TON"),
        )):
            self.notifier.sent.clear()
            floors.stars = int(ton * 140)
            watcher._lots_by_owner.clear()
            # Фон не чёрный, иначе лот заберёт тема чёрного фона — она первая
            # Цена по флору, иначе лот срежет потолок «не дороже +30%»
            listing = _to_listing(
                raw_gift(f"Gift-{index}", floors.stars, 11 + index, "Ivory"),
                gift_id=1,
            )
            asyncio.run(watcher._handle_profiles(listing))
            hits = [n for n, _ in self.notifier.sent if n in price_topics]
            self.assertEqual(hits, [expected], f"{ton} TON")

        # Верхняя граница жёсткая: дороже 20 TON ценовых тем нет
        self.notifier.sent.clear()
        floors.stars = 140 * 40
        watcher._lots_by_owner.clear()
        asyncio.run(watcher._handle_profiles(
            _to_listing(
                raw_gift("Gift-99", int(floors.stars * 0.8), 14, "Ivory"), gift_id=1
            )
        ))
        self.assertEqual(
            [n for n, _ in self.notifier.sent if n in price_topics], []
        )

    def test_topic_follows_the_estimate_not_the_market(self) -> None:
        """Тему выбирает оценка подарка, а не ценник и не флор коллекции."""
        from dataclasses import replace

        profiles = load_profiles(Path(__file__).resolve().parents[1] / "profiles.json")

        class FakeFloors:
            async def floor_stars_by_id(self, gift_id):
                return 9000  # коллекция дорогая — 64 TON при курсе 140

        watcher = self._watcher(profiles, floors=FakeFloors())
        watcher.ton_rate.observe(1400, 10.0)

        # Коллекция дорогая, но сам подарок Telegram оценил в 3 TON, а просят
        # за него 2 TON — тема выбирается по оценке, а не по флору
        listing = replace(
            _to_listing(raw_gift("Gift-77", 280, 3, "Ivory"), gift_id=1),
            value_ton=3.0,
        )
        asyncio.run(watcher._handle_profiles(listing))
        self.assertIn("1 – 5 TON", [name for name, _ in self.notifier.sent])

    def test_topics_point_at_the_right_threads(self) -> None:
        profiles = load_profiles(Path(__file__).resolve().parents[1] / "profiles.json")
        threads = {p.name: (p.chat_id, p.thread_id) for p in profiles}
        group = "-1004403025562"
        self.assertEqual(threads["Девочки"], (group, 138))
        self.assertEqual(threads["1 – 5 TON"], (group, 3))
        self.assertEqual(threads["5 – 10 TON"], (group, 4))
        self.assertEqual(threads["10 – 20 TON"], (group, 5))

    def test_stale_topic_is_only_an_address(self) -> None:
        """Тема долгожителей не участвует в обычной раздаче.

        Иначе она, стоя последней и без фильтров, забирала бы каждый лот,
        который не подошёл ценовым темам.
        """
        profiles = load_profiles(Path("/nonexistent.json"), json.dumps([
            {"name": "Долго висят", "stale": True, "thread_id": 2},
        ]))
        stale = next(p for p in profiles if p.stale)
        self.assertEqual((stale.name, stale.thread_id), ("Долго висят", 2))

        watcher = self._watcher(profiles)
        listing = _to_listing(raw_gift("Gift-2500", 900, 2, "Onyx Black"), gift_id=1)
        asyncio.run(watcher._handle_profiles(listing))
        self.assertEqual(self.notifier.sent, [], "обычный лот туда не идёт")

    def test_free_messages_filter(self) -> None:
        profiles = load_profiles(Path("/nonexistent.json"), json.dumps([
            {"name": "Только бесплатные", "free_messages": True},
            {"name": "Любые"},
        ]))
        free, any_seller = profiles

        self.assertTrue(free.wants_owner_check())
        self.assertTrue(free.matches_owner(OwnerProfile("a", 2, 1, paid_message_stars=0)))
        self.assertFalse(free.matches_owner(OwnerProfile("b", 2, 1, paid_message_stars=15)))
        # Закрытый профиль отсеиваем: проверить платность сообщений нечем
        self.assertFalse(free.matches_owner(None))

        self.assertTrue(any_seller.matches_owner(OwnerProfile("b", 2, 1, paid_message_stars=15)))
        self.assertTrue(any_seller.matches_owner(None), "тема без отбора берёт любого")


    def test_repo_topics_take_any_price(self) -> None:
        """Цена лота не важна — покупка идёт напрямую, а не через маркет."""
        profiles = load_profiles(Path(__file__).resolve().parents[1] / "profiles.json")
        for profile in profiles:
            self.assertEqual(profile.min_price, 0, profile.name)
            self.assertTrue(profile.matches_price(1), profile.name)
            self.assertTrue(profile.matches_price(10 ** 6), profile.name)

    def test_ton_price_bracket(self) -> None:
        """«Девочки»: только лоты ценой 1–15 TON, курс берётся из настроек."""
        profiles = load_profiles(Path("/nonexistent.json"), json.dumps([
            {"name": "Девочки", "price_ton": [1, 15]},
        ]))
        watcher = self._watcher(profiles)  # курс 200 звёзд за TON

        cheap = _to_listing(raw_gift("Gift-1", 100, 1), gift_id=1)      # 0.5 TON
        good = _to_listing(raw_gift("Gift-2", 1000, 1), gift_id=1)      # 5 TON
        pricey = _to_listing(raw_gift("Gift-3", 4000, 1), gift_id=1)    # 20 TON

        for listing in (cheap, good, pricey):
            asyncio.run(watcher._handle_profiles(listing))

        self.assertEqual([slug for _, slug in self.notifier.sent], ["Gift-2"])

    def test_ton_lots_are_skipped(self) -> None:
        """При only_stars лот, выставленный за TON, в тему не идёт."""
        from types import SimpleNamespace

        class TonAmount(SimpleNamespace):
            pass

        profiles = load_profiles(Path("/nonexistent.json"), json.dumps([
            {"name": "Только звёзды", "only_stars": True},
            {"name": "Любые"},
        ]))
        watcher = self._watcher(profiles)

        raw = raw_gift("Gift-7", 900, 1)
        raw.resell_amount = [TonAmount(amount=5_000_000_000)]
        listing = _to_listing(raw, gift_id=1)
        self.assertFalse(listing.stars_native)

        asyncio.run(watcher._handle_profiles(listing))
        self.assertEqual([name for name, _ in self.notifier.sent], ["Любые"])

    def test_three_filters_everywhere(self) -> None:
        """Покупатель оставил три фильтра: русский, 1–3 подарка, лвл 0–1."""
        profiles = load_profiles(Path(__file__).resolve().parents[1] / "profiles.json")
        picky = [p for p in profiles if not p.stale]

        for topic in picky:
            self.assertEqual(topic.owner_gifts_range, (1, 3), topic.name)
            self.assertEqual(topic.owner_level_range, (0, 1), topic.name)
            self.assertTrue(topic.only_stars, f"{topic.name}: за TON не покупаем")
            # Всё остальное снято: каждый лишний фильтр резал поток
            self.assertTrue(topic.no_traders, f"{topic.name}: трейдеров не берём")
            self.assertFalse(topic.first_sale, topic.name)
            # Русский продавец: хоть одна кириллическая буква в нике, имени,
            # фамилии или «о себе» — либо русское имя транслитом
            self.assertFalse(topic.russian_only, topic.name)
            # Платные сообщения вернули: писать тому, кто берёт звёзды за
            # каждое сообщение, всё равно никто не станет
            self.assertTrue(topic.free_messages, topic.name)
            self.assertFalse(topic.has_photo, topic.name)
            self.assertFalse(topic.has_username, topic.name)
            self.assertFalse(topic.new_account, topic.name)
            self.assertFalse(topic.online_now, topic.name)
            self.assertEqual(topic.max_seen_days, 0, topic.name)
            self.assertEqual(topic.max_floor_ratio, 0, topic.name)


    def test_girls_topic(self) -> None:
        """Тема девушек: отбор по имени продавца, цена значения не имеет."""
        profiles = load_profiles(Path(__file__).resolve().parents[1] / "profiles.json")
        girls = next(p for p in profiles if p.name == "Девочки")

        self.assertEqual((girls.chat_id, girls.thread_id), ("-1004403025562", 138))
        self.assertFalse(girls.max_num, "по номеру не отбираем")
        self.assertEqual(girls.backdrop_keywords, [], "коллекции любые")
        self.assertTrue(girls.female_only, "тема только для продавцов-девушек")
        self.assertFalse(girls.wants_value_ton(), "цена подарка тут не важна")
        self.assertTrue(all(p.only_stars for p in profiles))

    def test_girls_topic_takes_only_women(self) -> None:
        profiles = load_profiles(Path(__file__).resolve().parents[1] / "profiles.json")

        for owner_id, expected in ((1, True), (2, False)):  # nastya_kotik / ivan
            self.notifier.sent.clear()
            checker = FakeOwnerChecker(
                {owner_id: (2, 1)}, {1: "nastya_kotik", 2: "ivan"}
            )
            watcher = self._watcher(profiles, checker=checker)
            listing = _to_listing(
                raw_gift(f"Gift-{owner_id}00", 1000, owner_id, "Ivory"), 1
            )
            asyncio.run(watcher._handle_profiles(listing))

            hit = "Девочки" in [name for name, _ in self.notifier.sent]
            self.assertEqual(hit, expected, f"владелец {owner_id} → {hit}")


    def test_hidden_owner_is_resolved_by_slug(self) -> None:
        """На витрине владелец часто скрыт — тогда тянем профиль по слагу."""
        class BySlugChecker(FakeOwnerChecker):
            async def profile_by_slug(self, slug):
                return await self.profile(1)

        profiles = load_profiles(Path("/nonexistent.json"), json.dumps([
            {"name": "Девочки", "female_only": True},
        ]))
        checker = BySlugChecker({1: (2, 1)}, {1: "nastya_kotik"})
        watcher = self._watcher(profiles, checker=checker)

        raw = raw_gift("Gift-11", 900, 1)
        raw.owner_id = None  # владелец скрыт
        asyncio.run(watcher._handle_profiles(_to_listing(raw, gift_id=1)))

        self.assertEqual([name for name, _ in self.notifier.sent], ["Девочки"])

    def test_hidden_seller_is_looked_up_for_every_filtering_topic(self) -> None:
        """Скрытый продавец пробивается по слагу — иначе фильтры не работают."""
        class Counting(FakeOwnerChecker):
            calls = 0

            async def profile_by_slug(self, slug):
                Counting.calls += 1
                return None

        profiles = load_profiles(Path("/nonexistent.json"), json.dumps([
            {"name": "Новички", "owner_gifts": [1, 3], "owner_level": [0, 1]},
        ]))
        watcher = self._watcher(profiles, checker=Counting({}))

        raw = raw_gift("Gift-14", 900, 1)
        raw.owner_id = None
        asyncio.run(watcher._handle_profiles(_to_listing(raw, gift_id=1)))

        self.assertEqual(Counting.calls, 1)
        self.assertEqual(self.notifier.sent, [], "профиль не отдался — лот мимо")

    def test_topic_without_owner_filters_takes_anyone(self) -> None:
        profiles = load_profiles(Path("/nonexistent.json"), json.dumps([
            {"name": "Все подряд"},
        ]))
        watcher = self._watcher(profiles, checker=FakeOwnerChecker({}))

        raw = raw_gift("Gift-16", 900, 1)
        raw.owner_id = None
        asyncio.run(watcher._handle_profiles(_to_listing(raw, gift_id=1)))

        self.assertEqual([name for name, _ in self.notifier.sent], ["Все подряд"])

    def test_slug_lookups_are_capped_per_round(self) -> None:
        class Counting(FakeOwnerChecker):
            calls = 0

            async def profile_by_slug(self, slug):
                Counting.calls += 1
                return None

        profiles = load_profiles(Path("/nonexistent.json"), json.dumps([
            {"name": "Девочки", "female_only": True},
        ]))
        watcher = self._watcher(profiles, checker=Counting({}))
        watcher._slug_budget = 1

        for num in (21, 22, 23):
            raw = raw_gift(f"Gift-{num}", 900, 1)
            raw.owner_id = None
            asyncio.run(watcher._handle_profiles(_to_listing(raw, gift_id=1)))

        self.assertEqual(Counting.calls, 1)

    def test_owner_lookup_error_does_not_break_the_scan(self) -> None:
        from market_watcher import RPCError

        class Broken(FakeOwnerChecker):
            async def profile(self, user):
                raise RPCError("FLOOD_WAIT_X")

        profiles = load_profiles(Path("/nonexistent.json"), json.dumps([
            {"name": "Новички", "owner_gifts": [1, 3], "owner_level": [0, 1]},
        ]))
        watcher = self._watcher(profiles, checker=Broken({1: (2, 1)}))
        listing = _to_listing(raw_gift("Gift-15", 900, 1), gift_id=1)

        asyncio.run(watcher._handle_profiles(listing))  # не должно упасть
        self.assertEqual(self.notifier.sent, [], "профиль недоступен — лот мимо")

    def test_unresolved_owner_is_retried_once(self) -> None:
        class Silent(FakeOwnerChecker):
            async def profile(self, user):
                return None

        profiles = load_profiles(Path("/nonexistent.json"), json.dumps([
            {"name": "Девочки", "female_only": True},
        ]))
        watcher = self._watcher(profiles, checker=Silent({}))
        listing = _to_listing(raw_gift("Gift-12", 900, 1), gift_id=1)

        asyncio.run(watcher._handle_profiles(listing))
        self.assertEqual(watcher.stats.retry, 1)
        self.assertFalse(self.storage.listing_seen("Gift-12"), "лот не сожжён")

        asyncio.run(watcher._handle_profiles(listing))
        self.assertTrue(self.storage.listing_seen("Gift-12"), "вторая попытка — итог")

    def test_stats_show_where_lots_die(self) -> None:
        profiles = load_profiles(Path("/nonexistent.json"), json.dumps([
            {"name": "Дорогие", "min_price": 5000},
        ]))
        watcher = self._watcher(profiles)

        asyncio.run(
            watcher._handle_profiles(_to_listing(raw_gift("Gift-13", 900, 1), 1))
        )
        self.assertEqual(watcher.stats.filtered, 1)
        self.assertEqual(watcher.stats.sent, 0)
        self.assertIn("мимо фильтров 1", watcher.stats.line())



    def test_reject_reason_names_the_filter(self) -> None:
        """Фильтров по продавцу девять — нужно видеть, какой именно съел лот."""
        topic = profile_from_dict({
            "name": "Тест", "owner_gifts": [1, 3], "owner_level": [0, 1],
            "free_messages": True, "russian_only": True, "first_sale": True,
            "has_username": True, "online_now": True,
        }, 1)

        def seller(**fields):
            base = dict(username="nastya", nft_gifts=2, level=1, first_name="Настя",
                        on_sale=1, online=True, seen_days=0)
            base.update(fields)
            return OwnerProfile(**base)

        self.assertIsNone(topic.reject_reason(seller()), "этот проходит")
        self.assertEqual(topic.reject_reason(None), "профиль закрыт")
        self.assertEqual(
            topic.reject_reason(seller(username="", first_name="Настя")), "нет @ника"
        )
        self.assertEqual(topic.reject_reason(seller(online=False)), "не в сети")
        self.assertEqual(
            topic.reject_reason(seller(paid_message_stars=15)), "сообщения платные"
        )
        self.assertEqual(topic.reject_reason(seller(on_sale=4)), "уже торгует")
        self.assertEqual(topic.reject_reason(seller(nft_gifts=9)), "подарков не столько")
        self.assertEqual(topic.reject_reason(seller(level=5)), "уровень не тот")
        self.assertEqual(topic.reject_reason(seller(hidden=True)), "витрина закрыта")
        self.assertEqual(
            topic.reject_reason(seller(username="john", first_name="John")),
            "не русскоязычный",
        )

    def test_reason_and_verdict_never_disagree(self) -> None:
        topic = profile_from_dict(
            {"name": "Тест", "online_now": True, "owner_gifts": [1, 3]}, 1
        )
        for seller in (
            None,
            OwnerProfile("a", 2, 1, online=True),
            OwnerProfile("a", 2, 1, online=False),
            OwnerProfile("a", 9, 1, online=True),
        ):
            self.assertEqual(
                topic.matches_owner(seller),
                topic.reject_reason(seller) is None,
                seller,
            )

    def test_only_underpriced_lots(self) -> None:
        """Нужен продавец, который не знает цену: минимум 10% ниже оценки."""
        profiles = load_profiles(Path(__file__).resolve().parents[1] / "profiles.json")
        for topic in profiles:
            # Цену подарка по отношению к оценке больше не режем: оценка почти
            # всегда равна флору, а лот по флору и стоит — не проходил никто
            self.assertEqual(topic.max_value_ratio, 0, topic.name)
            self.assertTrue(topic.matches_value_ratio(14.0, 10.0), topic.name)
            # Оценки нет — не отсеиваем: её половина коллекций не отдаёт
            self.assertTrue(topic.matches_value_ratio(9.5, None), topic.name)
            # По флору коллекции цену больше не режем — судим по оценке
            self.assertEqual(topic.max_floor_ratio, 0, topic.name)
            self.assertTrue(topic.matches_price(50), "дешёвый лот — тоже")



    def test_seen_labels(self) -> None:
        for days, label in ((0, "сегодня"), (1, "недавно"), (5, "на этой неделе"),
                            (20, "в этом месяце"), (100, "давно"), (None, "скрыто")):
            self.assertEqual(OwnerProfile("a", 1, 1, seen_days=days).seen_label, label)

        online = OwnerProfile("a", 1, 1, seen_days=0, online=True)
        self.assertEqual(online.seen_label, "в сети")

    def test_online_only_for_the_real_status(self) -> None:
        """Вышел из сети двадцать часов назад — дней ноль, но он не в сети."""
        from datetime import datetime, timedelta, timezone
        from types import SimpleNamespace

        from owner_filter import _online, _seen_days

        def user(status):
            return SimpleNamespace(status=status)

        now = datetime.now(timezone.utc)
        online = type("UserStatusOnline", (SimpleNamespace,), {})()
        self.assertTrue(_online(user(online)))

        offline = type("UserStatusOffline", (SimpleNamespace,), {})
        long_ago = user(offline(was_online=now - timedelta(hours=20)))
        self.assertEqual(_seen_days(long_ago), 0, "дней действительно ноль")
        self.assertFalse(_online(long_ago), "но в сети его нет")

        just_left = user(offline(was_online=now - timedelta(seconds=30)))
        self.assertTrue(_online(just_left), "вышел только что — ещё в телефоне")

        recently = type("UserStatusRecently", (SimpleNamespace,), {})()
        self.assertFalse(_online(user(recently)), "точного времени нет")

    def test_hot_collections_are_scanned_every_round(self) -> None:
        """Лоты идут из десятка коллекций — их и обходим каждый круг."""
        profiles = load_profiles(Path("/nonexistent.json"), json.dumps([{"name": "Все"}]))
        watcher = self._watcher(profiles)
        watcher._gift_ids = list(range(1, 101))

        # Без истории обходим всё подряд
        self.assertEqual(len(watcher._scan_order()), 100)

        self.storage.save_collection_hit(7)
        self.storage.save_collection_hit(42)

        first = watcher._scan_order()
        self.assertEqual(first[:2], [7, 42], "горячие идут первыми")
        self.assertLess(len(first), 100, "холодные берём частями")

        # Быстрые круги идут по живым, но полные круги добирают холодные —
        # за несколько десятков кругов обходится всё
        seen = set(first)
        for _ in range(FULL_EVERY * COLD_SLICES + FULL_EVERY):
            seen.update(watcher._scan_order())
        self.assertEqual(seen, set(range(1, 101)))

    def test_hot_collection_is_recorded_on_delivery(self) -> None:
        profiles = load_profiles(Path("/nonexistent.json"), json.dumps([{"name": "Все"}]))
        watcher = self._watcher(profiles)

        asyncio.run(
            watcher._handle_profiles(_to_listing(raw_gift("Gift-50", 900, 1), 77))
        )
        self.assertEqual(self.storage.hot_collections(), {77})

    def test_signals_are_saved_with_the_card(self) -> None:
        profiles = load_profiles(Path("/nonexistent.json"), json.dumps([{"name": "Все"}]))
        watcher = self._watcher(profiles)

        asyncio.run(
            watcher._handle_profiles(_to_listing(raw_gift("Gift-51", 900, 1), 1))
        )
        row = self.storage.signals_of(["Gift-51"]).get("Gift-51")
        self.assertIsNotNone(row, "признаки лота не записались")
        self.assertEqual(row["profile"], "Все")
        self.assertEqual(row["price_stars"], 900)

    def test_market_lots_add_to_the_visible_gifts(self) -> None:
        """Лот с маркета в витрине не виден — прибавляем, но не задваиваем."""
        class Checker(FakeOwnerChecker):
            async def profile(self, user):
                # В витрине один NFT, ничего не помечено как выставленное
                return OwnerProfile("nastya", nft_gifts=1, level=1, user_id=user,
                                    on_sale=0, seen_days=0, online=True)

        profiles = load_profiles(Path("/nonexistent.json"), json.dumps([
            {"name": "Все", "owner_gifts": [1, 3]},
        ]))
        watcher = self._watcher(profiles, checker=Checker({}))

        owner = asyncio.run(watcher._owner(_to_listing(raw_gift("Gift-41", 900, 1), 1)))
        first = watcher._with_lot_count(owner)
        self.assertEqual((first.nft_gifts, first.on_sale), (2, 1), "один с маркета")

        second = watcher._with_lot_count(owner)
        self.assertEqual((second.nft_gifts, second.on_sale), (3, 2), "второй лот")

    def test_showcase_listing_is_not_counted_twice(self) -> None:
        class Checker(FakeOwnerChecker):
            async def profile(self, user):
                # Витрина уже показала два NFT, один из них выставлен
                return OwnerProfile("nastya", nft_gifts=2, level=1, user_id=user,
                                    on_sale=1, seen_days=0, online=True)

        profiles = load_profiles(Path("/nonexistent.json"), json.dumps([
            {"name": "Все", "owner_gifts": [1, 3]},
        ]))
        watcher = self._watcher(profiles, checker=Checker({}))

        owner = asyncio.run(watcher._owner(_to_listing(raw_gift("Gift-42", 900, 1), 1)))
        counted = watcher._with_lot_count(owner)
        self.assertEqual((counted.nft_gifts, counted.on_sale), (2, 1), "тот же лот")

    def test_lots_of_one_seller_are_counted_over_the_round(self) -> None:
        """Витрина профиля выставленные подарки не показывает — считаем сами."""
        profiles = load_profiles(Path("/nonexistent.json"), json.dumps([
            {"name": "Все", "owner_gifts": [1, 3]},
        ]))
        watcher = self._watcher(profiles)

        for slug in ("Gift-31", "Gift-32", "Gift-33"):
            asyncio.run(
                watcher._handle_profiles(_to_listing(raw_gift(slug, 900, 1), 1))
            )

        self.assertEqual(watcher._lots_by_owner[NEW_ACCOUNT_ID + 1], 3)

    def test_first_sale_counts_listed_gifts(self) -> None:
        self.assertTrue(OwnerProfile("a", 2, 1, on_sale=1, user_id=NEW_ACCOUNT_ID).first_sale)
        self.assertTrue(OwnerProfile("a", 2, 1, on_sale=0).first_sale)
        self.assertFalse(OwnerProfile("a", 2, 1, on_sale=2).first_sale)

    def test_no_duplicate_per_profile(self) -> None:
        profiles = load_profiles(Path("/nonexistent.json"), json.dumps([{"name": "Все"}]))
        watcher = self._watcher(profiles)
        listing = _to_listing(raw_gift("C-3", 700, 1), gift_id=1)

        asyncio.run(watcher._handle_profiles(listing))
        asyncio.run(watcher._handle_profiles(listing))

        self.assertEqual(len(self.notifier.sent), 1)


class EmojiBadgeTest(unittest.TestCase):
    """Премиум-эмодзи оборачиваются в тег, обычные идут как есть."""

    def test_plain_emoji(self) -> None:
        from notifier import profile_badge

        profile = profile_from_dict({"name": "T", "emoji": "🖤"}, 1)
        self.assertEqual(profile_badge(profile), "🖤 ")

    def test_premium_emoji_is_tagged(self) -> None:
        from notifier import profile_badge

        profile = profile_from_dict(
            {"name": "T", "emoji": "🖤", "emoji_id": "5368324170671202286"}, 1
        )
        badge = profile_badge(profile)
        self.assertIn('<tg-emoji emoji-id="5368324170671202286">🖤</tg-emoji>', badge)

    def test_fallback_strips_tags(self) -> None:
        from notifier import strip_custom_emoji

        text = '<tg-emoji emoji-id="123">🖤</tg-emoji> <b>Тема</b>'
        self.assertEqual(strip_custom_emoji(text), "🖤 <b>Тема</b>")


if __name__ == "__main__":
    unittest.main()
