"""Вход за задание: реклама бота вместо оплаты.

Человек постит объявление в чаты, присылает пруфы — скриншоты и ссылки, — и
после проверки админом получает подписку. Чем больше чатов, тем длиннее срок.

Пруфы проверяет человек, а не код: ссылку и скриншот подделать несложно, и
единственная надёжная проверка — глазами.
"""
from __future__ import annotations

from dataclasses import dataclass

AD_TEXT = (
    "@logger100bot самый лучший бот для поиска владельцев с нфт подарков, "
    "очень легко делать профиты"
)

MAX_PROOF_LEN = 1000


@dataclass(frozen=True)
class Tier:
    id: str        # task:week, task:month, task:forever
    name: str
    chats: str     # сколько чатов нужно
    days: int      # 0 — бессрочно

    @property
    def term(self) -> str:
        if self.days <= 0:
            return "навсегда"
        if self.days >= 30:
            return "месяц"
        return f"{self.days} дней"


TIERS: tuple[Tier, ...] = (
    Tier("task:week", "1–5 чатов", "от 1 до 5", 7),
    Tier("task:month", "5–10 чатов", "от 5 до 10", 30),
    Tier("task:forever", "10–20 чатов", "от 10 до 20", 0),
)


def tier_by_id(tier_id: str) -> Tier | None:
    return next((tier for tier in TIERS if tier.id == tier_id), None)


def is_task(tier_id: str) -> bool:
    return (tier_id or "").startswith("task:")
