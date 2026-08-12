"""Разовая проверка владельца: python check_owner.py durov

Первый запуск попросит номер телефона и код — создастся файл сессии userbot.session.
"""
from __future__ import annotations

import asyncio
import os
import sys

from dotenv import load_dotenv
from telethon import TelegramClient

from owner_filter import OwnerChecker

load_dotenv()


async def main() -> None:
    if len(sys.argv) != 2:
        print("Использование: python check_owner.py <username>")
        sys.exit(1)

    api_id = os.environ.get("API_ID")
    api_hash = os.environ.get("API_HASH")
    if not api_id or not api_hash:
        print("Заполни API_ID и API_HASH в .env (взять на my.telegram.org)")
        sys.exit(1)

    username = sys.argv[1].lstrip("@")
    async with TelegramClient(
        os.environ.get("SESSION_NAME", "userbot"), int(api_id), api_hash
    ) as client:
        profile = await OwnerChecker(client).profile(username)

    if profile is None:
        print("Профиль недоступен")
        sys.exit(2)

    print(f"@{profile.username}")
    print(f"  NFT-подарков: {profile.nft_gifts}")
    print(f"  Уровень: {profile.level if profile.level is not None else 'нет в схеме'}")
    print(f"  Витрина скрыта: {'да' if profile.hidden else 'нет'}")
    print(f"  Под фильтр 1-3 подарка / 0-1 уровень: {profile.fits((1, 3), (0, 1))}")


if __name__ == "__main__":
    asyncio.run(main())
