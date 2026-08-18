"""Копия подписок и VIP в закреплённом сообщении бота.

База лежит на диске контейнера, и при редеплое диск пересоздаётся — подписки
пропадают. Правильное лечение — том хостинга (RAILWAY_VOLUME_MOUNT_PATH его
подхватывает сам), но том можно забыть подключить, а деньги за подписку люди
уже отдали.

Поэтому бот кладёт короткую выписку в закреплённое сообщение в личке админа:
историю бот читать не умеет, а закреплённое — умеет, `getChat` отдаёт его
целиком. На пустой базе выписка разворачивается обратно.
"""
from __future__ import annotations

import json
import logging

logger = logging.getLogger(__name__)

HEADER = "LOGGER-BACKUP"
# Запас до предела сообщения в 4096 символов: заголовок, разметка, хвост
MAX_TEXT = 3500


def dump(data: dict) -> str:
    """Выписка одним сообщением. Не влезло — режем, о чём честно пишем."""
    subs = list(data.get("subs", []))
    vips = list(data.get("vips", []))
    users = list(data.get("users", []))

    while True:
        payload = {"subs": subs, "vips": vips, "users": users}
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(body) <= MAX_TEXT:
            break
        # Ник в списке знакомых — приятная мелочь, подписка — деньги
        if users:
            users = users[:-1]
            continue
        if vips:
            vips = vips[:-1]
            continue
        if len(subs) > 1:
            subs = subs[:-1]
            continue
        break

    dropped = (
        len(data.get("subs", [])) - len(subs)
        + len(data.get("vips", [])) - len(vips)
    )
    if dropped:
        logger.warning("Копия не вместила %s записей", dropped)
    return f"{HEADER}\n<code>{body}</code>"


def parse(text: str) -> dict | None:
    """Разобрать закреплённое сообщение. None — это не наша выписка."""
    if not text or HEADER not in text:
        return None

    body = text.split(HEADER, 1)[1].strip()
    start, end = body.find("{"), body.rfind("}")
    if start < 0 or end < start:
        return None
    try:
        data = json.loads(body[start:end + 1])
    except json.JSONDecodeError as exc:
        logger.warning("Копия не разобралась: %s", exc)
        return None
    return data if isinstance(data, dict) else None
