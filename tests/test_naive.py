"""Оценка «не в теме»: кого логгер поднимает наверх ленты."""
from __future__ import annotations

import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import naive  # noqa: E402
from dispatcher import _chance  # noqa: E402

NEW_ACCOUNT = 7_900_000_000
OLD_ACCOUNT = 100_000_000


def owner(**fields):
    base = dict(
        username="nastya", first_name="Настя", last_name="", about="",
        is_premium=False, level=0, nft_gifts=1, on_sale=1,
        user_id=NEW_ACCOUNT, has_photo=True,
        has_channel=False, has_business=False, has_birthday=False,
    )
    base.update(fields)
    return SimpleNamespace(**base)


def lot(price: int = 700):
    return SimpleNamespace(price_stars=price)


class ScoreTest(unittest.TestCase):
    def test_green_seller_scores_high(self) -> None:
        value = naive.score(owner(), lot(700), floor_stars=1000)
        self.assertGreaterEqual(value, naive.HIGH)
        self.assertEqual(naive.label(value), "совсем не в теме")

    def test_trader_falls_to_the_bottom(self) -> None:
        pro = owner(
            username="nft_shop", about="скупка подарков, гарант",
            is_premium=True, level=8, nft_gifts=40, on_sale=6,
            user_id=OLD_ACCOUNT,
        )
        value = naive.score(pro, lot(1000), floor_stars=1000)
        self.assertEqual(value, 0)
        self.assertEqual(naive.label(value), "")

    def test_discount_lifts_the_score(self) -> None:
        cheap = naive.score(owner(), lot(500), floor_stars=1000)
        market = naive.score(owner(), lot(1000), floor_stars=1000)
        self.assertGreater(cheap, market, "дешевле флора — интереснее")

    def test_price_above_the_floor_is_not_punished(self) -> None:
        """Дорогой ценник — не признак опыта: новичок тоже мажет мимо."""
        expensive = naive.score(owner(), lot(3000), floor_stars=1000)
        self.assertGreater(expensive, 0)

    def test_unknown_floor_still_scores(self) -> None:
        self.assertGreater(naive.score(owner(), lot(700), floor_stars=None), 0)

    def test_no_owner_no_score(self) -> None:
        self.assertEqual(naive.score(None), 0)

    def test_score_stays_in_range(self) -> None:
        for profile in (owner(), owner(is_premium=True, level=9, nft_gifts=99)):
            value = naive.score(profile, lot(100), floor_stars=1000)
            self.assertGreaterEqual(value, 0)
            self.assertLessEqual(value, 100)

    def test_shop_without_a_photo_loses_points(self) -> None:
        with_photo = naive.score(owner(), lot(700), floor_stars=1000)
        without = naive.score(owner(has_photo=False), lot(700), floor_stars=1000)
        self.assertLess(without, with_photo)


class ProfileDepthTest(unittest.TestCase):
    """Оформленный профиль выдаёт человека, который телеграм знает хорошо."""

    def test_own_channel_drops_the_score(self) -> None:
        plain = naive.score(owner(), lot(700), floor_stars=1000)
        with_channel = naive.score(
            owner(has_channel=True), lot(700), floor_stars=1000
        )
        self.assertLess(with_channel, plain)

    def test_business_hours_drop_it_too(self) -> None:
        plain = naive.score(owner(), lot(700), floor_stars=1000)
        business = naive.score(
            owner(has_business=True), lot(700), floor_stars=1000
        )
        self.assertLess(business, plain)

    def test_dressed_up_profile_falls_under_the_bar(self) -> None:
        """Канал, часы работы, день рождения и био — это не случайный человек."""
        active = owner(
            level=1, about="Эгоцентрист", has_channel=True,
            has_business=True, has_birthday=True, user_id=5_000_000_000,
        )
        self.assertLess(naive.score(active, lot(520), floor_stars=600), naive.HIGH)

    def test_missing_fields_are_not_punished(self) -> None:
        """Старая база профилей этих полей не знает — оценка не должна падать."""
        from types import SimpleNamespace

        old = SimpleNamespace(
            username="nastya", first_name="Настя", last_name="", about="",
            is_premium=False, level=0, nft_gifts=1, on_sale=1,
            user_id=NEW_ACCOUNT, has_photo=True,
        )
        self.assertGreaterEqual(naive.score(old, lot(700), floor_stars=1000), naive.HIGH)


class ThresholdTest(unittest.TestCase):
    """Тема с порогом берёт только тех, кто в подарках совсем не разбирается."""

    def test_repo_config_keeps_the_threshold(self) -> None:
        import json as _json
        from pathlib import Path

        from profiles import load_profiles

        profiles = load_profiles(Path(__file__).resolve().parents[1] / "profiles.json")
        self.assertTrue(profiles)
        for topic in profiles:
            # Порога нет: оценка поднимает лучших в очереди, но лот не выбрасывает
            self.assertEqual(topic.min_naive, 0, topic.name)

        # Порог читается из конфига, а не зашит в код
        loose = load_profiles(Path("/nonexistent.json"), _json.dumps([{"name": "Все"}]))
        self.assertEqual(loose[0].min_naive, 0)

    def test_green_seller_clears_the_bar(self) -> None:
        value = naive.score(owner(), lot(700), floor_stars=1000)
        self.assertGreaterEqual(value, naive.HIGH)
        self.assertTrue(naive.hopeless(value))

    def test_experienced_seller_does_not(self) -> None:
        pro = owner(is_premium=True, level=5, nft_gifts=30, on_sale=4,
                    user_id=OLD_ACCOUNT, about="коллекционирую подарки")
        self.assertLess(naive.score(pro, lot(1000), floor_stars=1000), naive.HIGH)


class QueueOrderTest(unittest.TestCase):
    """Очередь отправки: зелёный продавец уходит раньше опытного."""

    def _card(self, naive_score: int, chance: float | None = None):
        return (SimpleNamespace(naive=naive_score, sale_chance=chance, priority=0.5),)

    def test_green_goes_first(self) -> None:
        cards = [self._card(10), self._card(90), self._card(50)]
        cards.sort(key=_chance, reverse=True)
        self.assertEqual([card[0].naive for card in cards], [90, 50, 10])

    def test_chance_still_matters(self) -> None:
        """При равной наивности вперёд идёт тот, у кого выше шанс сделки."""
        low = self._card(50, chance=0.1)
        high = self._card(50, chance=0.9)
        self.assertGreater(_chance(high), _chance(low))

    def test_card_without_the_field_does_not_break(self) -> None:
        self.assertIsInstance(_chance((SimpleNamespace(),)), float)


if __name__ == "__main__":
    unittest.main()
