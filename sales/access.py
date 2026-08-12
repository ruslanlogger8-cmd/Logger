"""Выдача доступа в группу и снятие его по истечении подписки."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

INVITE_TTL_MINUTES = 60
CHECK_INTERVAL = 3600  # раз в час проверяем истёкшие


class AccessManager:
    def __init__(self, bot, chat_id: str, store) -> None:
        self.bot = bot
        self.chat_id = chat_id
        self.store = store

    async def issue_invite(self) -> str:
        """Одноразовая ссылка: один вход, короткий срок жизни."""
        expire = datetime.now(timezone.utc) + timedelta(minutes=INVITE_TTL_MINUTES)
        link = await self.bot.create_chat_invite_link(
            chat_id=self.chat_id,
            member_limit=1,
            expire_date=expire,
            name=f"sub-{int(expire.timestamp())}",
        )
        return link.invite_link

    async def kick(self, user_id: int) -> bool:
        """Убираем из группы, но не в бан — чтобы мог вернуться после оплаты."""
        try:
            await self.bot.ban_chat_member(chat_id=self.chat_id, user_id=user_id)
            await self.bot.unban_chat_member(
                chat_id=self.chat_id, user_id=user_id, only_if_banned=True
            )
        except Exception as exc:
            logger.warning("Не выгнал %s: %s", user_id, exc)
            return False
        return True

    async def run(self, remind_hours: int = 24) -> None:
        """Фоновая уборка: напоминания и снятие доступа."""
        logger.info("Слежу за сроками подписок")
        while True:
            try:
                await self._remind(remind_hours)
                await self._evict()
                self.store.expire_orders()
            except Exception as exc:  # цикл не должен умирать
                logger.exception("Проверка подписок сорвалась: %s", exc)
            await asyncio.sleep(CHECK_INTERVAL)

    async def _remind(self, hours: int) -> None:
        for sub in self.store.expiring_soon(hours):
            try:
                await self.bot.send_message(
                    sub.user_id,
                    f"Подписка заканчивается через {sub.left_label()}.\n"
                    "Продлить — /start",
                )
                self.store.mark_warned(sub.user_id)
            except Exception as exc:
                logger.debug("Не напомнил %s: %s", sub.user_id, exc)
                self.store.mark_warned(sub.user_id)  # не долбим повторно

    async def _evict(self) -> None:
        for sub in self.store.expired_subscriptions():
            if await self.kick(sub.user_id):
                logger.info("Подписка истекла, выгнал %s", sub.user_id)
            self.store.mark_kicked(sub.user_id)
            try:
                await self.bot.send_message(
                    sub.user_id, "Подписка закончилась. Продлить — /start"
                )
            except Exception:
                pass  # заблокировал бота — не наша забота
