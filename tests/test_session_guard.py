"""Сеанс логгера не должен умирать сам: срок жизни и имя устройства."""
from __future__ import annotations

import asyncio
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# telethon в тестах не ставим — подсовываем два запроса, которые нужны модулю
if "telethon" not in sys.modules:
    import types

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

import session_guard  # noqa: E402


class FakeAuth:
    def __init__(self, model: str) -> None:
        self.device_model = model


class FakeAuthorizations:
    def __init__(self, ttl: int, models: list[str]) -> None:
        self.authorization_ttl_days = ttl
        self.authorizations = [FakeAuth(m) for m in models]


class FakeClient:
    """Отвечает на два запроса: чтение сеансов и смену срока."""

    def __init__(self, ttl: int, models: list[str] | None = None) -> None:
        self.state = FakeAuthorizations(ttl, models or ["Logger", "iPhone"])
        self.set_to = None

    async def __call__(self, request):
        name = type(request).__name__
        if "SetAuthorizationTTL" in name:
            self.set_to = request.authorization_ttl_days
            self.state.authorization_ttl_days = self.set_to
            return True
        return self.state


class GuardTest(unittest.TestCase):
    def test_short_ttl_is_extended(self) -> None:
        client = FakeClient(ttl=30)
        note = asyncio.run(session_guard.keep_sessions(client))

        self.assertEqual(client.set_to, session_guard.MAX_TTL_DAYS)
        self.assertIn("365", note)

    def test_full_ttl_is_left_alone(self) -> None:
        client = FakeClient(ttl=365)
        asyncio.run(session_guard.keep_sessions(client))

        self.assertIsNone(client.set_to, "менять нечего")

    def test_describe_counts_devices(self) -> None:
        client = FakeClient(ttl=180, models=["Logger", "iPhone", "Desktop"])
        state = asyncio.run(session_guard.describe(client))

        self.assertEqual(state["count"], 3)
        self.assertEqual(state["ttl_days"], 180)
        self.assertIn("Logger", state["names"])

    def test_unreadable_account_does_not_break_the_start(self) -> None:
        class Broken:
            async def __call__(self, request):
                raise RuntimeError("нет связи")

        self.assertEqual(asyncio.run(session_guard.keep_sessions(Broken())), "")

    def test_login_signs_the_session_as_logger(self) -> None:
        self.assertEqual(session_guard.DEVICE["device_model"], "Logger")


if __name__ == "__main__":
    unittest.main()
