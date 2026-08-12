"""Возраст аккаунта по user_id: приблизительный год, надёжный порядок."""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from account_age import ANCHORS, NEW_SINCE, is_new, label, year  # noqa: E402


class YearTest(unittest.TestCase):
    def test_anchors_are_sorted(self) -> None:
        ids = [anchor[0] for anchor in ANCHORS]
        years = [anchor[1] for anchor in ANCHORS]
        self.assertEqual(ids, sorted(ids), "таблица обязана возрастать по id")
        self.assertEqual(years, sorted(years))

    def test_known_point(self) -> None:
        self.assertAlmostEqual(year(7_320_978_699), 2025.0)

    def test_order_is_reliable(self) -> None:
        """Точный год приблизителен, но кто новее — видно всегда."""
        self.assertLess(year(300_000_000), year(1_500_000_000))
        self.assertLess(year(1_500_000_000), year(7_900_000_000))

    def test_between_anchors(self) -> None:
        middle = year(6_000_000_000)
        self.assertGreater(middle, 2023.5)
        self.assertLess(middle, 2024.5)

    def test_unknown_ids(self) -> None:
        for value in (None, 0, -5, "нет", 10**12):
            self.assertIsNone(year(value), value)


class NewAccountTest(unittest.TestCase):
    def test_new_and_old(self) -> None:
        self.assertTrue(is_new(7_900_000_000))
        self.assertFalse(is_new(400_000_000))

    def test_unknown_is_not_new(self) -> None:
        """Не знаем возраст — значит не утверждаем, что аккаунт новый."""
        self.assertFalse(is_new(None))
        self.assertFalse(is_new(10**12))

    def test_boundary(self) -> None:
        boundary = next(a for a in ANCHORS if a[1] == NEW_SINCE)
        self.assertTrue(is_new(boundary[0]))
        self.assertFalse(is_new(boundary[0] - 1_000_000_000))


class LabelTest(unittest.TestCase):
    def test_label_says_it_is_approximate(self) -> None:
        text = label(7_900_000_000)
        self.assertIn("примерно", text)
        self.assertIn("новый", text)

    def test_old_account_without_the_mark(self) -> None:
        text = label(300_000_000)
        self.assertIn("примерно", text)
        self.assertNotIn("новый", text)

    def test_no_label_without_id(self) -> None:
        self.assertEqual(label(None), "")


class FilterTest(unittest.TestCase):
    def test_new_account_filter_is_optional(self) -> None:
        from owner_filter import OwnerProfile
        from profiles import profile_from_dict

        off = profile_from_dict({"name": "Все"}, 1)
        self.assertFalse(off.new_account)
        self.assertTrue(off.matches_owner(OwnerProfile("a", 2, 1, user_id=300_000_000)))

        on = profile_from_dict({"name": "Новички", "new_account": True}, 1)
        self.assertTrue(on.wants_owner_check())
        self.assertTrue(on.matches_owner(OwnerProfile("a", 2, 1, user_id=7_900_000_000)))
        self.assertEqual(
            on.reject_reason(OwnerProfile("a", 2, 1, user_id=300_000_000)),
            "аккаунт не новый",
        )


if __name__ == "__main__":
    unittest.main()
