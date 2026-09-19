"""Блокировка сессии: не даём двум процессам подключить один ключ.

При редеплое хостинг на несколько секунд держит старый и новый контейнер сразу.
Если оба подключат одну сессию, Telegram увидит два IP и отзовёт ключ
(AuthKeyDuplicatedError). Поэтому пишем на диск метку с временем жизни: новый
процесс ждёт, пока старый перестанет её обновлять.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import Path

logger = logging.getLogger(__name__)

HEARTBEAT = 10  # как часто освежаем метку
STALE_AFTER = 30  # метка старше этого считается брошенной
# Ждём долго: живой сосед обновляет метку, и подключиться поверх него — это
# два IP на одном ключе, то есть отозванная сессия. Брошенная метка стареет
# за STALE_AFTER, так что зря висеть тут не придётся
WAIT_LIMIT = 1800


class SessionLock:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._task: asyncio.Task | None = None

    async def acquire(self) -> None:
        """Ждём, пока сессию отпустит предыдущий процесс."""
        waited = 0.0
        while self._held_by_other() and waited < WAIT_LIMIT:
            if waited == 0:
                logger.warning(
                    "Сессия занята другим процессом (обычно это старый контейнер "
                    "после редеплоя) — жду освобождения"
                )
            elif waited % 60 == 0:
                logger.info("Жду чужую сессию: %.0f сек", waited)
            await asyncio.sleep(5)
            waited += 5

        if waited >= WAIT_LIMIT:
            logger.warning("Ждал %.0fs, метка не обновляется — считаю её брошенной", waited)
        elif waited:
            logger.info("Сессия освободилась через %.0fs", waited)

        self._touch()
        self._task = asyncio.create_task(self._keep_alive())

    async def release(self) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass

    def _held_by_other(self) -> bool:
        try:
            age = time.time() - self.path.stat().st_mtime
        except FileNotFoundError:
            return False
        except OSError:
            return False
        return age < STALE_AFTER

    def _touch(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(str(os.getpid()), encoding="utf-8")
        except OSError as exc:
            logger.debug("Не смог обновить метку сессии: %s", exc)

    async def _keep_alive(self) -> None:
        while True:
            await asyncio.sleep(HEARTBEAT)
            self._touch()
