"""Профессиональные торговцы подарками — их покупателю показывать незачем."""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from owner_filter import OwnerProfile  # noqa: E402
from profiles import load_profiles, profile_from_dict  # noqa: E402
from traders import looks_like_trader  # noqa: E402


class DetectTest(unittest.TestCase):
    def test_trade_words_in_the_bio(self) -> None:
        for text in (
            "Скупка NFT подарков 24/7",
            "ОТС сделки, гарант обязателен",
            "Куплю подарки дорого",
            "P2P обмен, пишите в лс",
            "Продам звёзды оптом",
            "gift shop, прайс в закрепе",
            "Перекуп, работаю только через гаранта",
        ):
            self.assertTrue(looks_like_trader(text), text)

    def test_trade_words_in_the_username(self) -> None:
        self.assertTrue(looks_like_trader("nft_skupka"))
        self.assertTrue(looks_like_trader("giftmarket_ru"))
        self.assertTrue(looks_like_trader("", "", "", "TradeGifts"))

    def test_ordinary_people_pass(self) -> None:
        for text in (
            "",
            "Настя",
            "you wrote «don't forget» on your arm",
            "люблю котов и аниме",
            "студент, Москва",
            "AgashaMII #пуЛьс",
        ):
            self.assertFalse(looks_like_trader(text), text)

    def test_short_words_need_to_stand_alone(self) -> None:
        self.assertTrue(looks_like_trader("ОТС / гарант"))
        self.assertFalse(looks_like_trader("фотосессия"), "«отс» внутри слова")
        self.assertFalse(looks_like_trader("Коммунар"), "«мм» внутри слова")

    def test_case_and_yo_do_not_matter(self) -> None:
        self.assertTrue(looks_like_trader("СКУПКА"))
        self.assertTrue(looks_like_trader("Скупщик подарков"))


class GirlsTopicTest(unittest.TestCase):
    """«Девочки» — основная тема клиента, она обязана забирать лот первой."""

    def _profiles(self):
        return load_profiles(Path(__file__).resolve().parents[1] / "profiles.json")

    def test_girls_come_first(self) -> None:
        """Стоя шестой, тема получала бы только подарки дороже 30 TON.

        Лот забирает первая подошедшая тема, поэтому любая девушка с обычным
        подарком уходила в ценовую тему и до «Девочек» не доходила.
        """
        self.assertTrue(self._profiles()[0].female_only)

    def test_dictionary_covers_the_usual_names(self) -> None:
        from names import is_female

        for name in (
            "Аришка", "Викуля", "Ясмина", "Гузель", "Диляра", "Чулпан",
            "sofi", "kitty_bunny", "barbie_doll", "Малышка", "Пелагея",
            "Симона", "Эвелина", "янчик", "лерочка", "маруся", "тонька",
        ):
            self.assertTrue(is_female(name), name)

    def test_men_still_do_not_pass(self) -> None:
        from names import is_female

        for name in (
            "Влад", "ivan_petrov", "Ярослав", "Наставник", "Карен",
            "Виталик", "Роман", "AgashaMII", "112", "Andrey",
        ):
            self.assertFalse(is_female(name), name)


class FilterTest(unittest.TestCase):
    def _seller(self, **fields):
        base = dict(username="nastya", nft_gifts=2, level=1, on_sale=1)
        base.update(fields)
        return OwnerProfile(**base)

    def test_off_by_default(self) -> None:
        topic = profile_from_dict({"name": "Все"}, 1)
        self.assertFalse(topic.no_traders)
        self.assertTrue(topic.matches_owner(self._seller(about="Скупка NFT")))

    def test_rejects_with_a_reason(self) -> None:
        topic = profile_from_dict({"name": "Новички", "no_traders": True}, 1)
        self.assertTrue(topic.wants_owner_check())
        self.assertEqual(
            topic.reject_reason(self._seller(about="ОТС, гарант")),
            "торгует подарками",
        )
        self.assertIsNone(topic.reject_reason(self._seller(about="люблю котов")))

    def test_enabled_in_the_repo_config(self) -> None:
        """Продавец, объявивший себя скупщиком, цены знает — такие не нужны."""
        profiles = load_profiles(Path(__file__).resolve().parents[1] / "profiles.json")
        for topic in profiles:
            self.assertFalse(topic.no_traders, topic.name)



class OperatorTest(unittest.TestCase):
    """«Оператор» — витрина магазина: продаёт по цене листинга и первым не идёт."""

    def test_operator_is_a_trader(self) -> None:
        self.assertTrue(looks_like_trader("Оператор"))
        self.assertTrue(looks_like_trader("nft_operator"))

    def test_ordinary_names_survive(self) -> None:
        for name in ("Настя", "Владимир", "Опера", "Оперативник"):
            self.assertFalse(looks_like_trader(name), name)

if __name__ == "__main__":
    unittest.main()
