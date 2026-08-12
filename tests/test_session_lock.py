"""Тесты блокировки сессии (без сети)."""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import session_lock  # noqa: E402
from session_lock import SessionLock  # noqa: E402


class SessionLockTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "session.lock"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_acquires_when_free(self) -> None:
        lock = SessionLock(self.path)

        async def scenario() -> None:
            await lock.acquire()
            self.assertTrue(self.path.exists())
            await lock.release()

        asyncio.run(scenario())
        self.assertFalse(self.path.exists())

    def test_waits_for_a_fresh_lock(self) -> None:
        self.path.write_text("999")  # чужой процесс только что отметился
        lock = SessionLock(self.path)

        original_sleep = asyncio.sleep
        slept: list[float] = []

        async def fake_sleep(seconds: float) -> None:
            slept.append(seconds)
            # После первого ожидания делаем метку протухшей
            os.utime(self.path, (time.time() - 120, time.time() - 120))
            await original_sleep(0)

        async def scenario() -> None:
            session_lock.asyncio.sleep = fake_sleep
            try:
                await lock.acquire()
            finally:
                session_lock.asyncio.sleep = original_sleep
                await lock.release()

        asyncio.run(scenario())
        self.assertTrue(slept, "должен был подождать занятую сессию")

    def test_ignores_stale_lock(self) -> None:
        self.path.write_text("999")
        old = time.time() - 3600
        os.utime(self.path, (old, old))
        lock = SessionLock(self.path)

        async def scenario() -> None:
            await asyncio.wait_for(lock.acquire(), timeout=1)
            await lock.release()

        asyncio.run(scenario())  # не должен зависнуть на брошенной метке


if __name__ == "__main__":
    unittest.main()
