"""Реклама в боте: тарифы размещения и их цены.

Пост уходит в ту же группу, куда логгер шлёт находки. Платят звёздами или
TON — как за подписку, поэтому и устроено всё так же: план, цена, срок.
Закреп меряем часами: сутки в шапке группы стоят дороже одиночного поста.
"""
from __future__ import annotations

from dataclasses import dataclass

AD_PREFIX = "ad"  # так помечаем рекламные заказы среди обычных


@dataclass(frozen=True)
class AdPlan:
    id: str            # ad:post, ad:day, ad:week
    name: str
    pin_hours: int     # 0 — пост без закрепа
    stars: int
    ton: float

    @property
    def term(self) -> str:
        if not self.pin_hours:
            return "без закрепа"
        if self.pin_hours % 24 == 0:
            days = self.pin_hours // 24
            return f"закреп {days} дн." if days > 1 else "закреп на сутки"
        return f"закреп {self.pin_hours} ч."

    def price_label(self, emoji=None) -> str:
        """Цена одной строкой — как у тарифов подписки."""
        parts = []
        if self.stars:
            parts.append(emoji.stars(self.stars) if emoji else f"{self.stars} ⭐")
        if self.ton:
            ton = f"{self.ton:g}"
            parts.append(f"<b>{ton}</b> {emoji.render('ton')}" if emoji else f"{ton} TON")
        return " / ".join(parts) or "бесплатно"


PLANS: tuple[AdPlan, ...] = (
    AdPlan(f"{AD_PREFIX}:post", "Пост в группе", 0, 300, 3),
    AdPlan(f"{AD_PREFIX}:day", "Пост + закреп на сутки", 24, 900, 9),
    AdPlan(f"{AD_PREFIX}:week", "Пост + закреп на неделю", 168, 3000, 30),
)

MAX_AD_LEN = 700


def is_ad_plan(plan_id: str) -> bool:
    return (plan_id or "").startswith(f"{AD_PREFIX}:")


def plan_by_id(plan_id: str) -> AdPlan | None:
    return next((plan for plan in PLANS if plan.id == plan_id), None)
