"""Разовый логин userbot: python make_session.py

Спросит телефон и код, напечатает SESSION_STRING — её вставляешь в переменные
окружения на хосте. Строка = полный доступ к аккаунту, в git не клади.
"""
from __future__ import annotations

import asyncio
import os

from dotenv import load_dotenv
from telethon import TelegramClient
from telethon.sessions import StringSession

load_dotenv()


async def main() -> None:
    api_id = os.environ.get("API_ID")
    api_hash = os.environ.get("API_HASH")
    if not api_id or not api_hash:
        print("Заполни API_ID и API_HASH в .env (взять на my.telegram.org)")
        return

    async with TelegramClient(StringSession(), int(api_id), api_hash) as client:
        me = await client.get_me()
        print(f"\nВошёл как @{me.username or me.id}\n")
        print("SESSION_STRING (вставь в переменные окружения, никому не показывай):\n")
        print(client.session.save())


if __name__ == "__main__":
    asyncio.run(main())
