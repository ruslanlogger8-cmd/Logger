"""Юзербот поднимается в стороне от старта: бот отвечает сразу."""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main  # noqa: E402
from sales.session_setup import save  # noqa: E402


class FakeNotifier:
    def __init__(self) -> None:
        self.texts = []

    async def send_text(self, text: str) -> None:
        self.texts.append(text)


class FakeEmoji:
    def render(self, key: str) -> str:
        return ""


class FakeSales:
    def __init__(self) -> None:
        self.resolver = None
        self.market = None

    def attach_resolver(self, client) -> None:
        self.resolver = client

    def attach_market(self, market) -> None:
        self.market = market


class FakeLock:
    def __init__(self) -> None:
        self.taken = False
        self._task = None

    async def acquire(self) -> None:
        self.taken = True


class BringUpTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "gifts.db"
        self.config = SimpleNamespace(
            db_path=self.db, api_id=1, api_hash="hash", session_strings=[],
            startup_delay=0, stars_per_ton=200, min_floor_ton=0, min_floor_stars=0,
        )
        self.notifier = FakeNotifier()
        self.sales = FakeSales()
        self.lock = FakeLock()

    def _run(self, rounds: int = 2):
        calls = {"n": 0}
        original = asyncio.sleep

        async def fast_sleep(_seconds):
            calls["n"] += 1
            if calls["n"] > rounds:
                raise asyncio.CancelledError

        asyncio.sleep = fast_sleep
        try:
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(main._bring_up_userbot(
                    self.config, None, self.notifier, FakeEmoji(), [], self.sales,
                    self.lock,
                ))
        finally:
            asyncio.sleep = original

    def test_lock_is_taken_here_not_on_startup(self) -> None:
        self._run()
        self.assertTrue(self.lock.taken, "метку берём в этой работе")

    def test_without_a_session_it_waits_and_says_so_once(self) -> None:
        self._run(rounds=3)

        self.assertIsNone(self.sales.market, "обход не поднимали")
        self.assertEqual(len(self.notifier.texts), 1, "сказали один раз")
        self.assertIn("Логи выключены", self.notifier.texts[0])

    def test_saved_string_is_tried(self) -> None:
        """Строка на диске идёт в дело — до подключения в тестах не доходит."""
        save(self.db, "1Abc" + "x" * 40)
        self._run()

        self.assertIsNone(self.sales.resolver, "telethon в тестах нет")


class LoginButtonTest(unittest.TestCase):
    """К сообщению о мёртвой сессии цепляется кнопка входа: одно нажатие."""

    def test_button_opens_the_login(self) -> None:
        from sales.bot import login_markup

        markup = login_markup(None)
        button = markup.inline_keyboard[0][0]

        self.assertEqual(button.callback_data, "a:login")
        self.assertIn("Войти", button.text)


class LockTakenOnceTest(unittest.TestCase):
    """Работа перезапустилась — метку заново не берём: ждали бы самих себя."""

    def test_second_run_does_not_wait_for_itself(self) -> None:
        lock = FakeLock()
        lock._task = object()  # метка уже наша
        config = SimpleNamespace(
            db_path=Path("/nonexistent/gifts.db"), api_id=1, api_hash="x",
            session_strings=[], startup_delay=0, stars_per_ton=200,
            min_floor_ton=0, min_floor_stars=0,
        )
        calls = {"n": 0}
        original = asyncio.sleep

        async def fast_sleep(_seconds):
            calls["n"] += 1
            raise asyncio.CancelledError

        asyncio.sleep = fast_sleep
        try:
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(main._bring_up_userbot(
                    config, None, FakeNotifier(), FakeEmoji(), [], FakeSales(), lock
                ))
        finally:
            asyncio.sleep = original

        self.assertFalse(lock.taken, "повторно метку не брали")


class TrySessionsTest(unittest.TestCase):
    def test_nothing_to_try_says_why(self) -> None:
        config = SimpleNamespace(api_id=1, api_hash="x")
        userbot, problem = asyncio.run(main._try_sessions(config, []))

        self.assertIsNone(userbot)
        self.assertIn("вход", problem, "причину говорим словами")


class AdminIsToldTest(unittest.TestCase):
    """Почему логов нет — хозяин узнаёт в личке бота, а не из логов хостинга."""

    def test_reason_goes_to_the_admin(self) -> None:
        sent = []

        class Sales:
            async def _safe_send(self, chat_id, text, **kw):
                sent.append((chat_id, text))

        config = SimpleNamespace(admin_ids=[7])
        asyncio.run(main._tell_admins(Sales(), config, FakeNotifier(), "текст"))

        self.assertEqual(sent, [(7, "текст")])

    def test_without_admins_it_goes_to_the_chat(self) -> None:
        notifier = FakeNotifier()
        config = SimpleNamespace(admin_ids=[])
        asyncio.run(main._tell_admins(None, config, notifier, "текст"))

        self.assertEqual(notifier.texts, ["текст"])


class LoginKeepsProcessAliveTest(unittest.TestCase):
    def test_login_does_not_kill_the_process(self) -> None:
        """Выход после входа хостинг считал падением — так бот и замолкал."""
        source = Path(__file__).resolve().parents[1] / "sales" / "bot.py"
        self.assertNotIn("os._exit", source.read_text())


if __name__ == "__main__":
    unittest.main()


class ShutdownOrderTest(unittest.TestCase):
    """Сперва закрываем ключ, потом отпускаем метку — иначе два IP на ключе."""

    def test_disconnect_comes_before_the_lock_release(self) -> None:
        source = (Path(__file__).resolve().parents[1] / "main.py").read_text()
        finally_block = source.split("        finally:\n", 1)[1][:900]

        self.assertLess(
            finally_block.index("userbot.disconnect()"),
            finally_block.index("session_lock.release()"),
        )

    def test_sigterm_is_handled(self) -> None:
        source = (Path(__file__).resolve().parents[1] / "main.py").read_text()
        self.assertIn("signal.SIGTERM", source)
