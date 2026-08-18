"""Тарифы: срок и цена в звёздах и TON. Правятся в tariffs.json без кода."""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Tariff:
    id: str
    name: str
    days: int        # 0 — бессрочно
    stars: int       # 0 — оплата звёздами отключена
    ton: float       # 0 — оплата в TON отключена

    @property
    def forever(self) -> bool:
        return self.days <= 0

    @property
    def period(self) -> str:
        if self.forever:
            return "навсегда"
        if self.days % 30 == 0:
            months = self.days // 30
            return f"{months} мес." if months > 1 else "1 месяц"
        return f"{self.days} дн."

    def price_label(self, emoji=None) -> str:
        """Цена тарифа. С набором значки уходят премиум-эмодзи, без него — текстом."""
        parts = []
        if self.stars:
            parts.append(emoji.stars(self.stars) if emoji else f"{self.stars} ⭐")
        if self.ton:
            ton = f"{self.ton:g}"
            parts.append(f"<b>{ton}</b> {emoji.render('ton')}" if emoji else f"{ton} TON")
        return " / ".join(parts) or "бесплатно"


def find_tariff(tariffs: list[Tariff], tariff_id: str) -> Tariff | None:
    return next((t for t in tariffs if t.id == tariff_id), None)


DEFAULT_TARIFFS = [
    Tariff("day", "1 день", 1, 100, 1),
    Tariff("month", "Месяц", 30, 300, 3),
    Tariff("forever", "Навсегда", 0, 500, 5),
]

MAX_CUSTOM_DAYS = 365


def custom_tariff(days: int, tariffs: list[Tariff]) -> Tariff | None:
    """Свой срок: цена по дневной ставке, но не дороже бессрочного тарифа."""
    if days < 1 or days > MAX_CUSTOM_DAYS:
        return None

    daily = find_tariff(tariffs, "day") or (tariffs[0] if tariffs else None)
    if daily is None or daily.days < 1:
        return None

    stars = daily.stars * days
    ton = round(daily.ton * days, 4)

    forever = find_tariff(tariffs, "forever")
    if forever is not None:
        # Дороже вечного смысла не имеет — упираемся в его цену
        if forever.stars:
            stars = min(stars, forever.stars)
        if forever.ton:
            ton = min(ton, forever.ton)

    return Tariff(f"custom{days}", f"{days} дн.", days, stars, ton)


def tariff_from_dict(data: dict) -> Tariff:
    return Tariff(
        id=str(data.get("id") or data.get("name", "")).strip().lower().replace(" ", "_"),
        name=str(data.get("name") or data.get("id", "Тариф")),
        days=int(data.get("days", 0)),
        stars=int(data.get("stars", 0)),
        ton=float(data.get("ton", 0)),
    )


def load_tariffs(path: Path | None = None, raw_json: str = "") -> list[Tariff]:
    payload = raw_json.strip()
    if not payload:
        path = path or BASE_DIR / "tariffs.json"
        payload = path.read_text(encoding="utf-8") if path.exists() else ""
    if not payload.strip():
        return list(DEFAULT_TARIFFS)

    try:
        data = json.loads(payload)
    except json.JSONDecodeError as exc:
        logger.error("tariffs.json: битый JSON (%s), беру тарифы по умолчанию", exc)
        return list(DEFAULT_TARIFFS)

    if isinstance(data, dict):
        data = data.get("tariffs", [])
    tariffs = [tariff_from_dict(item) for item in data if isinstance(item, dict)]
    tariffs = [t for t in tariffs if t.id]
    if not tariffs:
        logger.warning("В tariffs.json нет тарифов, беру значения по умолчанию")
        return list(DEFAULT_TARIFFS)
    return tariffs

