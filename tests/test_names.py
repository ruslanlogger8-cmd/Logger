"""Женское имя в нике и в имени профиля."""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from names import has_cyrillic, is_female, is_russian, tokens  # noqa: E402


class TokensTest(unittest.TestCase):
    def test_splits_on_digits_and_separators(self) -> None:
        self.assertEqual(tokens("nastya_1234"), ["nastya"])
        self.assertEqual(tokens("anna.kot-77"), ["anna", "kot"])

    def test_splits_camel_case(self) -> None:
        self.assertEqual(tokens("AnnaMalik"), ["anna", "malik"])

    def test_yo_is_normalised(self) -> None:
        self.assertEqual(tokens("Алёна"), ["алена"])


class FemaleNameTest(unittest.TestCase):
    def test_latin_nicknames(self) -> None:
        for nick in ("nastya_kotik", "anna1234", "Katya_Sale", "sofiya", "milena_x"):
            self.assertTrue(is_female(nick), nick)

    def test_male_names_starting_like_female_ones(self) -> None:
        """«Владим» ловился как основа «Влада» — в тему летели мужчины."""
        for nick in (
            "Владим", "Vladim", "Владимир", "Вадим", "Максим", "Милан",
            "Динар", "Наставник", "Валера", "Веранда", "Романтик",
        ):
            self.assertFalse(is_female(nick), nick)

    def test_glued_nickname(self) -> None:
        self.assertTrue(is_female("annamalik"))
        self.assertTrue(is_female("nastyushka"))

    def test_cyrillic_profile_name(self) -> None:
        self.assertTrue(is_female("", "", "Настя", "Иванова"))
        self.assertTrue(is_female("Алёна"))
        self.assertTrue(is_female("Мария Петрова"))

    def test_male_and_neutral_are_skipped(self) -> None:
        for nick in ("ivan_petrov", "cryptoking", "dmitry", "nft_seller", "maxim88"):
            self.assertFalse(is_female(nick), nick)

    def test_unisex_short_names_are_not_taken(self) -> None:
        """Саша и Женя бывают мужскими — в тему они не идут."""
        for nick in ("sasha", "zhenya", "Саша", "Женя", "Валя"):
            self.assertFalse(is_female(nick), nick)

    def test_any_of_the_fields_is_enough(self) -> None:
        self.assertTrue(is_female("cryptoshop", "seller777", "Дарья", ""))
        self.assertFalse(is_female("", "", "", ""))

    def test_direct_words(self) -> None:
        self.assertTrue(is_female("girl_nft"))
        self.assertTrue(is_female("Девочка"))


class RussianSellerTest(unittest.TestCase):
    """Русскоязычный продавец: по нику, имени и «о себе»."""

    def test_real_examples(self) -> None:
        # Профиль с описанием на португальском и адресом в Нигере — мимо
        self.assertFalse(is_russian(
            "PLcxrlusha", "Carlusha", "",
            "Cavaleiros nao nascem herois, eles sao forjados pela guerra.",
        ))
        # Имя кириллицей — берём
        self.assertTrue(is_russian("vvaarrkiss", "варя", "", ""))

    def test_cyrillic_anywhere_is_enough(self) -> None:
        self.assertTrue(is_russian("shop777", "Store", "", "Продаю подарки"))
        self.assertTrue(has_cyrillic("Привет"))
        self.assertFalse(has_cyrillic("Hello"))

    def test_translit_names_pass(self) -> None:
        for nick in ("nastya_kotik", "ivan_petrov", "dmitry88", "SergeyM"):
            self.assertTrue(is_russian(nick, "", "", ""), nick)

    def test_foreigners_are_skipped(self) -> None:
        for nick, name, about in (
            ("john_smith", "John", "Just a guy"),
            ("mehmet", "Mehmet", "Merhaba"),
            ("cryptoking", "Mike", "NFT trader"),
            ("carlusha", "Carlusha", ""),
        ):
            self.assertFalse(is_russian(nick, name, "", about), nick)


if __name__ == "__main__":
    unittest.main()
