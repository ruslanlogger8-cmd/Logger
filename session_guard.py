"""Чтобы сеанс логгера не отваливался сам.

Telegram выключает сеансы, которыми давно не пользовались: срок стоит в
настройках аккаунта и по умолчанию бывает короткий. Логгер сидит тихо и как
раз попадает под это правило, поэтому на старте выставляем срок максимальным.

Второе — имя устройства. Сеанс логгера должно быть видно в «Устройствах» с
первого взгляда, иначе его завершают вместе с чужими, разбираясь в списке.
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

# Как называется сеанс логгера в списке устройств
DEVICE = {
    "device_model": "Logger",
    "system_version": "server",
    "app_version": "logger 1.0",
}

# Максимум, который принимает Telegram
MAX_TTL_DAYS = 365


async def describe(client) -> dict:
    """Что сейчас с сеансами: сколько их и через сколько дней авто-выход."""
    from telethon.tl import functions

    data = await client(functions.account.GetAuthorizationsRequest())
    return {
        "count": len(getattr(data, "authorizations", []) or []),
        "ttl_days": getattr(data, "authorization_ttl_days", 0) or 0,
        "names": [
            (getattr(row, "device_model", "") or "?")
            for row in (getattr(data, "authorizations", []) or [])
        ],
    }


async def keep_sessions(client) -> str:
    """Ставим максимальный срок жизни сеансов. Возвращаем, что вышло."""
    from telethon.tl import functions

    try:
        state = await describe(client)
    except Exception as exc:
        logger.warning("Сеансы аккаунта не прочитал: %s", exc)
        return ""

    if state["ttl_days"] >= MAX_TTL_DAYS:
        logger.info(
            "Сеансов на аккаунте %s, авто-выход через %s дней — менять нечего",
            state["count"], state["ttl_days"],
        )
        return f"сеансов {state['count']}, авто-выход через {state['ttl_days']} дн"

    try:
        await client(functions.account.SetAuthorizationTTLRequest(
            authorization_ttl_days=MAX_TTL_DAYS
        ))
    except Exception as exc:
        logger.warning("Срок сеансов не поменял: %s", exc)
        return f"сеансов {state['count']}, авто-выход через {state['ttl_days']} дн"

    logger.info(
        "Авто-выход был через %s дней, поставил %s — сеанс логгера сам не умрёт",
        state["ttl_days"], MAX_TTL_DAYS,
    )
    return f"сеансов {state['count']}, авто-выход продлил до {MAX_TTL_DAYS} дн"
