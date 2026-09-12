"""Userbot держится на связи: реконнект, бесконечные повторы, тревога о сессии."""
from __future__ import annotations

import asyncio
import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main  # noqa: E402


class FakeNotifier:
    def __init__(self) -> None:
        self.texts: list[str] = []

    async def send_text(self, text, **fields):
        self.texts.append(text)
        return True


class FakeEmoji:
    def render(self, key: str) -> str:
        return ""


class FakeUserbot:
    """Клиент, который отвечает по сценарию: строка — ошибка, None — успех."""

    def __init__(self, script: list, connected: bool = True) -> None:
        self.script = list(script)
        self.connected = connected
        self.connects = 0
        self.pings = 0

    def is_connected(self) -> bool:
        return self.connected

    async def connect(self):
        self.connects += 1
        self.connected = True

    async def get_me(self):
        self.pings += 1
        if not self.script:
            raise asyncio.CancelledError
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return SimpleNamespace(username="nastya")


class AuthKeyDuplicatedError(Exception):
    pass


def run(userbot, notifier) -> None:
    with mock.patch.object(main, "KEEPALIVE_INTERVAL", 0):
        with self_suppress():
            asyncio.run(main._keepalive(userbot, notifier, FakeEmoji()))


class self_suppress:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return exc_type is asyncio.CancelledError


class SettingsTest(unittest.TestCase):
    def test_client_never_gives_up(self) -> None:
        self.assertIsNone(main.CLIENT_SETTINGS["connection_retries"], "без предела")
        self.assertTrue(main.CLIENT_SETTINGS["auto_reconnect"])
        self.assertGreaterEqual(main.CLIENT_SETTINGS["request_retries"], 5)

    def test_device_is_named(self) -> None:
        """Случайная подпись устройства — повод для Telegram оборвать сессию."""
        self.assertTrue(main.CLIENT_SETTINGS["device_model"])
        self.assertTrue(main.CLIENT_SETTINGS["app_version"])


class KeepaliveTest(unittest.TestCase):
    def test_pings_while_alive(self) -> None:
        userbot = FakeUserbot([None, None])
        notifier = FakeNotifier()
        run(userbot, notifier)

        self.assertEqual(userbot.pings, 3, "два успешных и третий — конец сценария")
        self.assertEqual(notifier.texts, [], "молчим, пока всё хорошо")

    def test_reconnects_when_the_link_dropped(self) -> None:
        userbot = FakeUserbot([None], connected=False)
        run(userbot, FakeNotifier())
        self.assertEqual(userbot.connects, 1, "подняли связь сами")

    def test_revoked_session_is_reported_once(self) -> None:
        userbot = FakeUserbot(
            [AuthKeyDuplicatedError("dup"), AuthKeyDuplicatedError("dup")]
        )
        notifier = FakeNotifier()
        run(userbot, notifier)

        self.assertEqual(len(notifier.texts), 1, "тревога одна, а не на каждый круг")
        self.assertIn("SESSION_STRING", notifier.texts[0])

    def test_network_hiccup_is_not_reported(self) -> None:
        """Обрыв сети — обычное дело, тревожить хозяина незачем."""
        userbot = FakeUserbot([ConnectionError("сеть"), None])
        notifier = FakeNotifier()
        run(userbot, notifier)
        self.assertEqual(notifier.texts, [])


if __name__ == "__main__":
    unittest.main()
