"""Строка сессии на диске: её кладёт вход через бота, её же берёт логгер."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sales.session_setup import (  # noqa: E402
    clean_code,
    clear,
    load_saved,
    save,
    sessions_for,
    session_path,
)


class FakeConfig:
    def __init__(self, db_path: Path, strings: list[str]) -> None:
        self.db_path = db_path
        self.session_strings = strings


class FileTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "gifts.db"

    def test_saved_string_comes_back(self) -> None:
        save(self.db, "1Ab" + "x" * 50)
        self.assertEqual(load_saved(self.db), "1Ab" + "x" * 50)
        self.assertEqual(session_path(self.db).parent, self.db.parent)

    def test_missing_file_is_not_an_error(self) -> None:
        self.assertEqual(load_saved(self.db), "")
        self.assertFalse(clear(self.db))

    def test_saved_goes_first(self) -> None:
        """Свежая строка с диска важнее той, что в переменной."""
        save(self.db, "fresh")
        config = FakeConfig(self.db, ["old", "older"])
        self.assertEqual(sessions_for(config), ["fresh", "old", "older"])

    def test_no_duplicates_with_the_variable(self) -> None:
        save(self.db, "same")
        config = FakeConfig(self.db, ["same", "other"])
        self.assertEqual(sessions_for(config), ["same", "other"])

    def test_without_a_file_only_the_variable(self) -> None:
        config = FakeConfig(self.db, ["only"])
        self.assertEqual(sessions_for(config), ["only"])

    def test_clear_removes_the_dead_string(self) -> None:
        save(self.db, "dead")
        self.assertTrue(clear(self.db))
        self.assertEqual(load_saved(self.db), "")


class PhoneTest(unittest.TestCase):
    def test_number_in_any_written_form(self) -> None:
        from sales.bot import looks_like_phone

        self.assertEqual(looks_like_phone("+79603522624"), "+79603522624")
        self.assertEqual(looks_like_phone("+7 960 352-26-24"), "+79603522624")

    def test_not_a_number(self) -> None:
        from sales.bot import looks_like_phone

        self.assertEqual(looks_like_phone("79603522624"), "", "без плюса — не номер")
        self.assertEqual(looks_like_phone("+7960"), "", "коротко")
        self.assertEqual(looks_like_phone("+доступ на 7 дней"), "")


class CodeTest(unittest.TestCase):
    def test_separators_are_stripped(self) -> None:
        self.assertEqual(clean_code("1-2-3-4-5"), "12345")
        self.assertEqual(clean_code("1 2 3 4 5"), "12345")
        self.assertEqual(clean_code("код: 54321"), "54321")

    def test_text_without_digits_is_empty(self) -> None:
        self.assertEqual(clean_code("не пришёл"), "")


if __name__ == "__main__":
    unittest.main()
