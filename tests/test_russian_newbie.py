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
            "nft_shop", "гифты куплю", "Аня | подарки", "giftmarket",
            "crypto_max", "wts nft", "коллекционер", "флиппер",
        ):
            self.assertTrue(looks_like_trader(value), value)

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


class RepoConfigTest(unittest.TestCase):
    def test_every_topic_wants_a_russian_newbie(self) -> None:
        profiles = load_profiles(Path(__file__).resolve().parents[1] / "profiles.json")
        self.assertTrue(profiles)
        for topic in profiles:
            self.assertTrue(topic.russian_only, topic.name)
            self.assertTrue(topic.no_traders, topic.name)
            self.assertTrue(topic.first_sale, topic.name)
            self.assertEqual(topic.owner_gifts_range, (1, 3), topic.name)
            self.assertEqual(topic.owner_level_range, (0, 1), topic.name)


if __name__ == "__main__":
    unittest.main()
