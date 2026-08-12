"""Тесты парсера на фикстурах разметки t.me/nft. Запуск: python -m unittest discover tests"""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gift_parser import parse_gift_page  # noqa: E402

FULL_PAGE = """
<html><head>
<meta property="og:title" content="Plush Pepe #1">
<meta property="og:description" content="Model: Aqua Green (0.5%), Backdrop: Onyx Black (2%), Symbol: Bow Tie (0.4%)">
</head><body>
<table class="tgme_gift_table">
<tr><th>Owner</th><td><a href="https://t.me/durov">Pavel Durov</a></td></tr>
<tr><th>Model</th><td>Aqua Green<mark>0.5%</mark></td></tr>
<tr><th>Backdrop</th><td>Onyx Black<mark>2%</mark></td></tr>
<tr><th>Symbol</th><td>Bow Tie<mark>0.4%</mark></td></tr>
<tr><th>Quantity</th><td>2000 issued</td></tr>
</table>
</body></html>
"""

META_ONLY_PAGE = """
<html><head>
<meta property="og:title" content="Desk Calendar #77">
<meta property="og:description" content="Model: Ruby (1.2%) Backdrop: Black Dawn (1%) Pattern: Star (0.8%)">
</head><body></body></html>
"""

EMPTY_PAGE = "<html><head><title>Telegram</title></head><body>Not found</body></html>"


class ParseGiftPageTest(unittest.TestCase):
    def test_table_parsing(self) -> None:
        gift = parse_gift_page(FULL_PAGE, "PlushPepe", 1, "https://t.me/nft/PlushPepe-1")
        self.assertIsNotNone(gift)
        self.assertEqual(gift.title, "Plush Pepe #1")
        self.assertEqual(gift.model, "Aqua Green")
        self.assertEqual(gift.model_rarity, "0.5%")
        self.assertEqual(gift.backdrop, "Onyx Black")
        self.assertEqual(gift.backdrop_rarity, "2%")
        self.assertEqual(gift.symbol, "Bow Tie")
        self.assertEqual(gift.owner, "Pavel Durov")
        self.assertEqual(gift.owner_username, "durov")
        self.assertEqual(gift.quantity, "2000 issued")

    def test_hidden_owner_has_no_username(self) -> None:
        gift = parse_gift_page(META_ONLY_PAGE, "DeskCalendar", 77, "u")
        self.assertEqual(gift.owner_username, "")

    def test_meta_fallback(self) -> None:
        gift = parse_gift_page(META_ONLY_PAGE, "DeskCalendar", 77, "u")
        self.assertIsNotNone(gift)
        self.assertEqual(gift.model, "Ruby")
        self.assertEqual(gift.backdrop, "Black Dawn")
        self.assertEqual(gift.backdrop_rarity, "1%")
        self.assertEqual(gift.symbol, "Star")

    def test_missing_gift(self) -> None:
        self.assertIsNone(parse_gift_page(EMPTY_PAGE, "PlushPepe", 999999, "u"))

    def test_backdrop_filter(self) -> None:
        black = parse_gift_page(FULL_PAGE, "PlushPepe", 1, "u")
        self.assertTrue(black.matches_backdrop(["black"]))
        self.assertFalse(black.matches_backdrop(["ivory", "mint"]))


if __name__ == "__main__":
    unittest.main()
