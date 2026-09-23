"""Сторож сеансов: замечает, когда сеанс логгера убирают с аккаунта."""
from __future__ import annotations

import asyncio
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# telethon в тестах не стоит — модулю хватит заглушки запроса
if "telethon" not in sys.modules:
    telethon = types.ModuleType("telethon")
    tl = types.ModuleType("telethon.tl")
    functions = types.ModuleType("telethon.tl.functions")
    account = types.ModuleType("telethon.tl.functions.account")

    class GetAuthorizationsRequest:
        pass

    class SetAuthorizationTTLRequest:
        def __init__(self, authorization_ttl_days: int) -> None:
            self.authorization_ttl_days = authorization_ttl_days

    account.GetAuthorizationsRequest = GetAuthorizationsRequest
    account.SetAuthorizationTTLRequest = SetAuthorizationTTLRequest
    functions.account = account
    tl.functions = functions
    telethon.tl = tl
    sys.modules.update({
        "telethon": telethon, "telethon.tl": tl,
        "telethon.tl.functions": functions,
        "telethon.tl.functions.account": account,
    })

import main  # noqa: E402


class FakeEmoji:
    def render(self, key: str) -> str:
        return ""


class FakeNotifier:
    def __init__(self) -> None:
        self.texts = []

    async def send_text(self, text: str) -> None:
        self.texts.append(text)


class FakeUserbot:
    """Отдаёт списки устройств по очереди, круг за кругом."""

    def __init__(self, rounds) -> None:
        self.rounds = list(rounds)
        self.last = []

    async def __call__(self, request):
        # Список кончился — отдаём прежний: менять его больше нечему
        self.last = self.rounds.pop(0) if self.rounds else self.last
        names = self.last
        return types.SimpleNamespace(
            authorization_ttl_days=365,
            authorizations=[
                types.SimpleNamespace(device_model=name) for name in names
            ],
        )


def run(rounds, notifier, limit: int = 3):
    calls = {"n": 0}
    original = asyncio.sleep

    async def fast_sleep(_seconds):
        calls["n"] += 1
        if calls["n"] >= limit:
            raise asyncio.CancelledError

    asyncio.sleep = fast_sleep
    try:
        with __import__("contextlib").suppress(asyncio.CancelledError):
            asyncio.run(main._watch_devices(
                FakeUserbot(rounds), notifier, FakeEmoji(), None,
                types.SimpleNamespace(admin_ids=[]),
            ))
    finally:
        asyncio.sleep = original


class DevicesTest(unittest.TestCase):
    def test_quiet_while_nothing_changes(self) -> None:
        notifier = FakeNotifier()
        run([["Logger", "iPhone"], ["Logger", "iPhone"]], notifier)

        self.assertEqual(notifier.texts, [], "тревожить не о чем")

    def test_lost_session_is_reported(self) -> None:
        notifier = FakeNotifier()
        run([["Logger", "iPhone"], ["iPhone"]], notifier)

        self.assertEqual(len(notifier.texts), 1)
        self.assertIn("Logger", notifier.texts[0])
        self.assertIn("Пропали", notifier.texts[0])

    def test_new_device_is_reported(self) -> None:
        notifier = FakeNotifier()
        run([["Logger"], ["Logger", "Desktop"]], notifier)

        self.assertIn("Появились", notifier.texts[0])
        self.assertIn("Desktop", notifier.texts[0])


if __name__ == "__main__":
    unittest.main()
