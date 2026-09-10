"""Тишина в ленте: рамки по продавцу временно раздвигаются."""
from __future__ import annotations

import os
import sys
import unittest
from time import monotonic
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import market_watcher  # noqa: E402
from market_watcher import MarketWatcher  # noqa: E402
from profiles import RELAX_GIFTS, RELAX_LEVEL, Profile  # noqa: E402


def seller(gifts: int, level: int):
    profile = SimpleNamespace(
        username="nastya", first_name="Настя", last_name="", about="",
        nft_gifts=gifts, level=level, hidden=False, has_photo=True,
        first_sale=True, on_sale=1,
    )
    profile.fits = lambda gifts_range, level_range: (
        gifts_range[0] <= gifts <= gifts_range[1]
        and level_range[0] <= level <= level_range[1]
    )
    return profile


class RelaxedProfileTest(unittest.TestCase):
    def _topic(self) -> Profile:
        return Profile(
            name="Тест", owner_gifts_range=(1, 3), owner_level_range=(0, 1)
        )

    def test_bounds_grow(self) -> None:
        relaxed = self._topic().relaxed()
        self.assertEqual(relaxed.owner_gifts_range, (1, 3 + RELAX_GIFTS))
        self.assertEqual(relaxed.owner_level_range, (0, 1 + RELAX_LEVEL))

    def test_everything_else_stays(self) -> None:
        topic = Profile(
            name="Тест", russian_only=True, no_traders=True, new_seller=True,
            female_only=True, thread_id=7,
        )
        relaxed = topic.relaxed()
        for field in ("russian_only", "no_traders", "new_seller", "female_only",
                      "thread_id", "name"):
            self.assertEqual(
                getattr(relaxed, field), getattr(topic, field), field
            )

    def test_seller_just_outside_the_bounds_passes(self) -> None:
        topic = self._topic()
        borderline = seller(gifts=6, level=2)
        self.assertIsNotNone(topic.reject_reason(borderline), "обычно не проходит")
        self.assertIsNone(topic.relaxed().reject_reason(borderline), "в тишину — да")

    def test_a_trader_is_still_a_trader(self) -> None:
        topic = Profile(name="Тест", no_traders=True)
        pro = seller(gifts=2, level=1)
        pro.about = "скупка подарков, гарант"
        self.assertEqual(
            topic.relaxed().reject_reason(pro), "торгует подарками",
        )


class QuietWatcherTest(unittest.TestCase):
    def _watcher(self) -> MarketWatcher:
        watcher = object.__new__(MarketWatcher)
        watcher._last_sent = monotonic()
        watcher._relaxed = False
        return watcher

    def test_fresh_feed_is_not_quiet(self) -> None:
        self.assertFalse(self._watcher()._quiet())

    def test_long_silence_turns_relaxing_on(self) -> None:
        watcher = self._watcher()
        watcher._last_sent = monotonic() - market_watcher.RELAX_AFTER - 1
        self.assertTrue(watcher._quiet())
        self.assertTrue(watcher._relaxed)

    def test_a_card_brings_the_bounds_back(self) -> None:
        watcher = self._watcher()
        watcher._last_sent = monotonic() - market_watcher.RELAX_AFTER - 1
        watcher._quiet()

        watcher._last_sent = monotonic()  # ушла карточка
        self.assertFalse(watcher._quiet())


if __name__ == "__main__":
    unittest.main()
