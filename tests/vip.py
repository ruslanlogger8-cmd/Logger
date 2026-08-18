"""VIP-место: тарифы и цены.

Место одно. Пока оно занято, логи в группе идут без ника продавца и без ссылки
на подарок, и занять лот может только держатель VIP — остальным видно, что лот
есть, но забрать его нельзя.

Срок у VIP считается часами, а не днями, поэтому обычный `Tariff` не подошёл:
у него `days` и «навсегда», а часовой VIP в эту рамку не ложится.
"""
from __future__ import annotations

from dataclasses import dataclass

# Ставка за час. Дольше трёх часов место не продаём: чем чаще оно
# освобождается, тем чаще его покупают заново
HOUR_STARS = 500
HOUR_TON = 5.0

MAX_BUY_HOURS = 3


@dataclass(frozen=True)
class VipPlan:
    id: str          # vip1h, vip3h, vip1d, vipc<часы>
    name: str
    hours: float
    stars: int
    ton: float

    def price_label(self, emoji=None) -> str:
        """Цена одной строкой — как у обычных тарифов."""
        parts = []
        if self.stars:
            parts.append(emoji.stars(self.stars) if emoji else f"{self.stars} ⭐")
        if self.ton:
            ton = f"{self.ton:g}"
            parts.append(f"<b>{ton}</b> {emoji.render('ton')}" if emoji else f"{ton} TON")
        return " / ".join(parts) or "бесплатно"


def price(hours: float) -> tuple[int, float]:
    """Цена за срок: 500 ⭐ / 5 TON за час, без скидок за объём."""
    hours = max(0.0, float(hours))
    return int(round(hours * HOUR_STARS)), round(hours * HOUR_TON, 4)


PLANS: tuple[VipPlan, ...] = (
    VipPlan("vip1h", "1 час", 1, *price(1)),
    VipPlan("vip2h", "2 часа", 2, *price(2)),
    VipPlan("vip3h", "3 часа", 3, *price(3)),
)


def hours_label(hours: float) -> str:
    """«2 дня 3 часа» — срок словами, для подписи кнопки и сообщения."""
    days, rest = divmod(round(float(hours)), 24)
    parts = []
    if days:
        parts.append(f"{days} {_plural(days, 'день', 'дня', 'дней')}")
    if rest or not days:
        parts.append(f"{rest} {_plural(rest, 'час', 'часа', 'часов')}")
    return " ".join(parts)


def _plural(count: int, one: str, few: str, many: str) -> str:
    if 11 <= count % 100 <= 14:
        return many
    tail = count % 10
    if tail == 1:
        return one
    if 2 <= tail <= 4:
        return few
    return many


def plan_by_id(plan_id: str) -> VipPlan | None:
    """Готовый тариф либо свой срок вида vipc12."""
    found = next((plan for plan in PLANS if plan.id == plan_id), None)
    if found is not None:
        return found
    if plan_id.startswith("vipc"):
        hours = plan_id[len("vipc"):]
        if hours.replace(".", "", 1).isdigit():
            return custom_plan(float(hours))
    return None


def custom_plan(hours: float) -> VipPlan | None:
    """Свой срок. None — дольше, чем место вообще продаётся."""
    if hours < 1 or hours > MAX_BUY_HOURS:
        return None
    stars, ton = price(hours)
    return VipPlan(f"vipc{hours:g}", hours_label(hours), hours, stars, ton)


def is_vip_plan(plan_id: str) -> bool:
    """Заказ на VIP отличается от подписки по имени тарифа."""
    return plan_id.startswith("vip")
