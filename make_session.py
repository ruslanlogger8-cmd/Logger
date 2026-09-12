"""Разовый логин userbot: python make_session.py

Спросит телефон и код, напечатает SESSION_STRING — её вставляешь в переменные
окружения на хосте. Строка = полный доступ к аккаунту, в git не клади.

Код Telegram присылает не в SMS, а в сам Telegram — в чат «Telegram» на том
устройстве, где ты уже вошёл. На новом номере без единого входа код придёт
сообщением, и только если приложение нигде не открыто — тогда SMS.
"""
from __future__ import annotations

import asyncio
import os
import sys
from getpass import getpass

from dotenv import load_dotenv
from telethon import TelegramClient
from telethon.sessions import StringSession

load_dotenv()

HINT = """
Как это работает:
  1. Спросит НОМЕР ТЕЛЕФОНА — не юзернейм. С плюсом: +79991234567
  2. Telegram шлёт код в приложение — ищи чат «Telegram» на телефоне
     или в десктопе, где уже вошёл. SMS приходит редко, только если
     Telegram нигде не открыт.
  3. Код вводи БЕЗ пробелов. Если включена двухфакторка, спросит пароль.
  4. В конце скрипт напечатает длинную строку — это SESSION_STRING.
"""


async def main() -> None:
    api_id = os.environ.get("API_ID")
    api_hash = os.environ.get("API_HASH")
    if not api_id or not api_hash:
        print("Заполни API_ID и API_HASH в .env (взять на my.telegram.org)")
        return
    if not api_id.strip().isdigit():
        print(f"API_ID должен быть числом, а не «{api_id}»")
        return

    print(HINT)
    try:
        client = TelegramClient(StringSession(), int(api_id), api_hash)
        # Свои подсказки вместо английских: «phone (or bot token)» пугает и
        # люди вводят туда юзернейм, а нужен номер телефона
        async with client:
            await client.start(
                phone=lambda: input("Номер телефона с плюсом (+79991234567): "),
                code_callback=lambda: input("Код из чата «Telegram» (без пробелов): "),
                password=lambda: getpass("Облачный пароль (если включён): "),
            )
            me = await client.get_me()
            print(f"\nВошёл как @{me.username or me.id}\n")
            print("SESSION_STRING (вставь в переменные окружения, никому не показывай):\n")
            print(client.session.save())
    except Exception as exc:
        print(f"\nНе вышло: {type(exc).__name__}: {exc}\n")
        name = type(exc).__name__
        if "PhoneCodeInvalid" in name:
            print("Код введён неверно — запусти скрипт заново и введи свежий.")
        elif "PhoneCodeExpired" in name:
            print("Код протух: между запросом и вводом прошло много времени.")
        elif "SessionPasswordNeeded" in name:
            print("У аккаунта включён облачный пароль — введи его, когда спросят.")
        elif "FloodWait" in name:
            print("Слишком много попыток входа. Подожди столько секунд, сколько"
                  " написано выше, и повтори.")
        elif "ApiIdInvalid" in name:
            print("API_ID и API_HASH не подходят друг другу — возьми их заново"
                  " на my.telegram.org, раздел API development tools.")
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
