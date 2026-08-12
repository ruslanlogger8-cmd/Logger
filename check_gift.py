"""Разовая проверка одного подарка: python check_gift.py PlushPepe 1"""
from __future__ import annotations

import asyncio
import json
import sys

import aiohttp

from gift_parser import GiftClient


async def main() -> None:
    if len(sys.argv) != 3:
        print("Использование: python check_gift.py <Collection> <num>")
        sys.exit(1)

    collection, num = sys.argv[1], int(sys.argv[2])
    timeout = aiohttp.ClientTimeout(total=30)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        gift = await GiftClient(session).fetch_gift(collection, num)

    if gift is None:
        print("Не найдено (номер не выпущен или слаг неверный)")
        sys.exit(2)
    print(json.dumps(gift.as_dict(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
