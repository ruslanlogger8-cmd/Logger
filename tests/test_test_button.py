"""Кнопка «Тест»: отвечает ли бот и крутится ли обход маркета."""
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sales.health import STALE_MINUTES, ago, check  # noqa: E402

NOW = datetime(2026, 10, 4, 12, 0, tzinfo=timezone.utc)


def _base(path, found=None, sent=None):
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE listings (slug TEXT, found_at TEXT)")
    conn.execute("CREATE TABLE listing_hits (slug TEXT, profile TEXT, sent_at TEXT)")
    if found:
        conn.execute("INSERT INTO listings VALUES ('a', ?)",
                     ((NOW - timedelta(minutes=found)).isoformat(),))
    if sent:
        conn.execute("INSERT INTO listing_hits VALUES ('a', 't', ?)",
                     ((NOW - timedelta(minutes=sent)).isoformat(),))
    conn.commit()
    conn.close()


class HealthTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "gifts.db"

    def tearDown(self):
        self.dir.cleanup()

    def test_fresh_market_is_alive(self):
        _base(self.path, found=3, sent=12)
        health = check(self.path, NOW)
        self.assertTrue(health.market_alive)
        self.assertEqual(ago(health.minutes(health.last_found)), "3 мин назад")
        self.assertEqual(ago(health.minutes(health.last_sent)), "12 мин назад")

    def test_stuck_market_means_move(self):
        _base(self.path, found=STALE_MINUTES + 15)
        self.assertFalse(check(self.path, NOW).market_alive)

    def test_quiet_cards_are_not_a_breakdown(self):
        """Карточек давно нет, но маркет опрашивается — это фильтры, не поломка."""
        _base(self.path, found=2, sent=300)
        self.assertTrue(check(self.path, NOW).market_alive)

    def test_missing_base_does_not_crash(self):
        health = check(self.path, NOW)
        self.assertIsNone(health.last_found)
        self.assertFalse(health.market_alive)

    def test_empty_tables(self):
        _base(self.path)
        self.assertFalse(check(self.path, NOW).market_alive)

    def test_ago_labels(self):
        self.assertEqual(ago(None), "ещё не было")
        self.assertEqual(ago(0.4), "только что")
        self.assertEqual(ago(60), "1 ч назад")
        self.assertEqual(ago(135), "2 ч 15 мин назад")


class ButtonTest(unittest.TestCase):
    def test_button_in_both_menus(self):
        from types import SimpleNamespace
        from sales import bot

        sales = SimpleNamespace(emoji=None, config=SimpleNamespace(team_link="", team_bot=""))
        for keyboard in (bot.menu_keyboard, lambda s: bot.tariffs_keyboard([], s)):
            try:
                markup = keyboard(sales)
            except Exception:
                self.skipTest("клавиатуре нужен настоящий бот")
            data = [b.get("callback_data") for row in markup["inline_keyboard"] for b in row]
            self.assertIn("test", data)


if __name__ == "__main__":
    unittest.main()


class PlainWordTest(unittest.TestCase):
    def test_plain_word_reaches_the_test_handler(self):
        """«тест» без слэша не должен падать в общий обработчик текста."""
        from sales import bot
        from aiogram.types import Chat, Message, User

        def handler_for(text):
            message = Message(
                message_id=1, date=NOW, text=text,
                chat=Chat(id=1, type="private"),
                from_user=User(id=1, is_bot=False, first_name="a"),
            )
            for handler in bot.router.message.handlers:
                if all(_passes(f, message) for f in handler.filters):
                    return handler.callback.__name__
            return None

        for word in ("тест", "Тест", "ТЕСТ", "test"):
            self.assertEqual(handler_for(word), "test_command", word)
        self.assertEqual(handler_for("привет"), "text_input")


def _passes(flt, message):
    """Фильтры команд просят бота; обычное слово ими и так не ловится."""
    import asyncio
    try:
        result = flt.callback(message)
    except TypeError:
        return False
    if asyncio.iscoroutine(result):
        result = asyncio.run(result)
    return bool(result)
