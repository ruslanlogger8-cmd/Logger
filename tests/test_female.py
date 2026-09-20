"""Отбор девушек: ловим женщин, не пропускаем мужчин."""
from __future__ import annotations

import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from names import female_surname, is_female, is_male  # noqa: E402
from profiles import Profile  # noqa: E402


class FemaleTest(unittest.TestCase):
    def test_names_and_nicknames(self) -> None:
        for value in (
            "nastya_kotik", "Настя", "Ксюша", "Алиса", "Vika", "Кристина",
            "mashenka", "Настюша", "Айгуль", "gulnara", "Айжан", "Нилуфар",
            "Мариам", "Nikol", "sofie", "Ева",
        ):
            self.assertTrue(is_female(value), value)

    def test_female_surnames(self) -> None:
        """Фамилию разбираем только там, где её ищут — в нике и имени."""
        for value in ("Иванова Мария", "Соколова", "ivanova", "Донская", "Ильина"):
            self.assertTrue(is_female(value, surnames=True), value)

    def test_male_surname_is_not_female(self) -> None:
        for value in ("Иванов", "Соколов", "Донской"):
            self.assertFalse(is_female(value, surnames=True), value)

    def test_ordinary_words_are_not_surnames(self) -> None:
        """«Я мужчина» и «витрина» кончаются как фамилия, но ею не являются."""
        for value in ("я мужчина", "витрина", "машина", "Украина", "картина"):
            self.assertFalse(is_female(value, surnames=True), value)

    def test_about_never_gives_a_surname(self) -> None:
        """В «о себе» фамилии не ищем вовсе — там слишком много похожих слов."""
        self.assertFalse(is_female("моя витрина подарков"), "витрина")

    def test_men_never_pass(self) -> None:
        for value in (
            "ivan", "Иван", "vlad", "Влад", "dmitry", "Никита", "Мурат",
            "antonio", "Ярослав", "Владислав", "Тимур",
        ):
            self.assertFalse(is_female(value), value)
            self.assertTrue(is_male(value), value)

    def test_male_next_to_female_wins(self) -> None:
        """«Дима и Настя» — это магазин или пара, в тему девушек не надо."""
        for value in ("ivan_nastya_shop", "Дима и Настя", "Ева и Дима", "dima_nastya"):
            self.assertFalse(is_female(value), value)

    def test_unisex_stays_out(self) -> None:
        for value in ("sasha", "Женя", "Валя", "nft_shop"):
            self.assertFalse(is_female(value), value)

    def test_surname_needs_length(self) -> None:
        self.assertFalse(female_surname("дина"), "короткое имя — не фамилия")
        self.assertFalse(female_surname("мужчина"), "обычное слово — не фамилия")
        self.assertTrue(female_surname("иванова"))


class PhotoFilterTest(unittest.TestCase):
    """Пол по фото не определить, но пустой профиль — обычно магазин."""

    def _seller(self, **fields):
        base = dict(
            username="nastya", first_name="Настя", last_name="", about="",
            nft_gifts=2, level=1, hidden=False, has_photo=True,
        )
        base.update(fields)
        profile = SimpleNamespace(**base)
        profile.fits = lambda gifts, level: True
        return profile

    def _topic(self) -> Profile:
        return Profile(name="Девочки", female_only=True, has_photo=True)

    def test_seller_with_photo_passes(self) -> None:
        self.assertIsNone(self._topic().reject_reason(self._seller()))

    def test_seller_without_photo_is_dropped(self) -> None:
        self.assertEqual(
            self._topic().reject_reason(self._seller(has_photo=False)),
            "нет аватарки",
        )

    def test_man_with_photo_is_still_a_man(self) -> None:
        self.assertEqual(
            self._topic().reject_reason(
                self._seller(username="ivan", first_name="Иван")
            ),
            "не женское имя",
        )

    def test_topic_without_the_flag_ignores_photos(self) -> None:
        topic = Profile(name="Все", female_only=True)
        self.assertIsNone(topic.reject_reason(self._seller(has_photo=False)))


if __name__ == "__main__":
    unittest.main()


class StrictGirlsTest(unittest.TestCase):
    """Тема «Девочки» — только девушки: мужское слово всё отменяет."""

    def test_male_word_beats_female_name(self) -> None:
        from names import is_female

        self.assertFalse(is_female("Настя", "я парень, продаю подарки"))
        self.assertFalse(is_female("bro_nastya"))
        self.assertFalse(is_female("Алина", "мой муж подарил"))

    def test_plain_male_words_are_male(self) -> None:
        from names import is_male

        for value in ("мужик", "пацан", "boy", "husband", "дядя"):
            self.assertTrue(is_male(value), value)

    def test_female_emoji_counts_as_a_sign(self) -> None:
        from names import is_female

        self.assertTrue(is_female("🌸"), "цветочек в имени ставят девушки")
        self.assertTrue(is_female("👑 kris"))
        self.assertFalse(is_female("🌸", "я парень"), "но мужское слово сильнее")

    def test_ordinary_nicks_are_not_girls(self) -> None:
        from names import is_female

        for value in ("nftshop", "trader777", "Sasha", "Kris"):
            self.assertFalse(is_female(value), value)
