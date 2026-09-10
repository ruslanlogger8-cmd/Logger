"""Продавец: русскоязычный и не в теме подарков — иначе лот не берём."""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from names import is_russian  # noqa: E402
from profiles import Profile, load_profiles  # noqa: E402
from traders import looks_like_trader  # noqa: E402


def seller(**fields):
    base = dict(
        username="nastya_kotik", first_name="Настя", last_name="", about="",
        nft_gifts=2, level=1, hidden=False, has_photo=True, on_sale=1,
        first_sale=True,
    )
    base.update(fields)
    profile = SimpleNamespace(**base)
    profile.fits = lambda gifts, level: True
    return profile


class RussianTest(unittest.TestCase):
    def test_cyrillic_anywhere_is_enough(self) -> None:
        for value in ("Настя", "продаю мишку", "Соколова", "Аня"):
            self.assertTrue(is_russian(value), value)

    def test_translit_names_count(self) -> None:
        for value in ("nastya_kotik", "ivan", "sergey1990", "masha_lala"):
            self.assertTrue(is_russian(value), value)

    def test_foreigners_stay_out(self) -> None:
        for value in ("john_smith", "carlos", "mehmet", "nguyen"):
            self.assertFalse(is_russian(value), value)

    def test_topic_rejects_a_foreigner(self) -> None:
        topic = Profile(name="Тест", russian_only=True)
        self.assertEqual(
            topic.reject_reason(seller(username="john_smith", first_name="John")),
            "не русскоязычный",
        )
        self.assertIsNone(topic.reject_reason(seller()))


class NewbieTest(unittest.TestCase):
    """Нужен человек с ненужным подарком, а не коллекционер."""

    def test_gift_words_give_away_the_trade(self) -> None:
        for value in (
            "nft_shop", "скупка подарков", "гарант сделок", "giftmarket",
            "otc trade", "wts nft", "перепродажа", "флиппер",
        ):
            self.assertTrue(looks_like_trader(value), value)

    def test_gift_lovers_are_not_traders(self) -> None:
        """Просто «gift» или «nft» в нике — это ещё не ремесло."""
        for value in ("gift_lover", "nft_fan", "люблю подарки", "Аня | подарки"):
            self.assertFalse(looks_like_trader(value), value)

    def test_ordinary_people_pass(self) -> None:
        for value in (
            "Seller", "Buyan", "Настя", "люблю котов", "Кристина Иванова",
            "student", "Аня",
        ):
            self.assertFalse(looks_like_trader(value), value)

    def test_topic_rejects_a_trader(self) -> None:
        topic = Profile(name="Тест", no_traders=True)
        self.assertEqual(
            topic.reject_reason(seller(about="куплю нфт подарки")),
            "торгует подарками",
        )

    def test_second_lot_is_not_the_first_sale(self) -> None:
        topic = Profile(name="Тест", first_sale=True)
        self.assertIsNone(topic.reject_reason(seller(first_sale=True)))
        self.assertEqual(
            topic.reject_reason(seller(first_sale=False)), "уже торгует",
        )


class SeenBeforeTest(unittest.TestCase):
    """Продавца, которого логгер уже показывал, второй раз не носим."""

    def setUp(self) -> None:
        import tempfile

        from storage import Storage

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "market.db"
        self.storage = Storage(self.db)
        self.addCleanup(self.storage.close)

    def _watcher(self, profiles):
        import sys as _sys

        _sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from market_watcher import MarketWatcher
        from test_market import FakeOwnerChecker
        from test_profiles import RecordingNotifier
        from test_watcher import make_config

        self.notifier = RecordingNotifier()
        return MarketWatcher(
            None, make_config(self.db), self.storage, self.notifier,
            FakeOwnerChecker({1: (2, 1)}, {1: "nastya_kotik"}), None, profiles,
        )

    def _topics(self, new_seller: bool):
        return load_profiles(Path("/nonexistent.json"), json.dumps([
            {"name": "Все", "new_seller": new_seller},
        ]))

    def _sell(self, watcher, slug: str) -> list[str]:
        import asyncio

        from market_watcher import _to_listing
        from test_market import raw_gift

        self.notifier.sent.clear()
        watcher._lots_by_owner.clear()
        listing = _to_listing(raw_gift(slug, 1000, 1), gift_id=1)
        asyncio.run(watcher._handle_profiles(listing))
        return [name for name, _ in self.notifier.sent]

    def test_second_lot_of_the_same_seller_is_skipped(self) -> None:
        watcher = self._watcher(self._topics(True))
        self.assertEqual(self._sell(watcher, "A-1"), ["Все"], "первый лот идёт")
        self.assertEqual(self._sell(watcher, "A-2"), [], "второй — уже нет")

    def test_hidden_id_does_not_open_the_door(self) -> None:
        """Витрина скрыла id продавца — узнаём его по нику и второй раз не шлём."""
        watcher = self._watcher(self._topics(True))
        self.assertEqual(self._sell(watcher, "C-1"), ["Все"])

        # id того же человека в следующий раз не пришёл
        self.storage.conn.execute("UPDATE lot_signals SET owner_id = NULL")
        self.storage.conn.commit()
        self.assertEqual(self._sell(watcher, "C-2"), [], "ник его выдаёт")

    def test_without_the_flag_the_seller_comes_back(self) -> None:
        watcher = self._watcher(self._topics(False))
        self.assertEqual(self._sell(watcher, "B-1"), ["Все"])
        self.assertEqual(self._sell(watcher, "B-2"), ["Все"])


class UnderpricedTest(unittest.TestCase):
    """Продавец, который не знает цену: просит меньше, чем подарок стоит."""

    def _topic(self):
        return Profile(name="Тест", max_value_ratio=0.9)

    def test_discount_passes(self) -> None:
        topic = self._topic()
        self.assertTrue(topic.matches_value_ratio(7.0, 10.0), "−30%")
        self.assertTrue(topic.matches_value_ratio(9.0, 10.0), "−10% ровно")

    def test_market_price_is_not_interesting(self) -> None:
        topic = self._topic()
        self.assertFalse(topic.matches_value_ratio(10.0, 10.0), "в цену — мимо")
        self.assertFalse(topic.matches_value_ratio(9.9, 10.0), "−1% — мимо")

    def test_unknown_estimate_is_not_a_reason_to_drop(self) -> None:
        topic = self._topic()
        self.assertTrue(topic.matches_value_ratio(9.9, None))
        self.assertTrue(topic.matches_value_ratio(None, 10.0))

    def test_topic_without_the_flag_takes_everything(self) -> None:
        self.assertTrue(Profile(name="Все").matches_value_ratio(50.0, 10.0))


class RepoConfigTest(unittest.TestCase):
    def test_every_topic_wants_a_newbie(self) -> None:
        """Набор фильтров тот же, с каким логгер начинал работать."""
        profiles = load_profiles(Path(__file__).resolve().parents[1] / "profiles.json")
        self.assertTrue(profiles)
        for topic in profiles:
            self.assertTrue(topic.only_stars, topic.name)
            self.assertTrue(topic.free_messages, topic.name)
            self.assertTrue(topic.no_traders, topic.name)
            self.assertTrue(topic.first_sale, topic.name)
            # Язык продавца и повторные показы поток не режут
            self.assertFalse(topic.russian_only, topic.name)
            self.assertFalse(topic.new_seller, topic.name)
            self.assertEqual(topic.owner_gifts_range, (1, 3), topic.name)
            self.assertEqual(topic.owner_level_range, (0, 1), topic.name)


if __name__ == "__main__":
    unittest.main()
