"""Реклама в боте: тарифы размещения и их цены.

Пост уходит в личку каждому, кто писал боту, — там его точно прочитают, в
отличие от ленты группы. Платят звёздами или TON, как за подписку, поэтому и
устроено всё так же: план и цена. Закреп поднимает пост в шапку диалога.
"""
from __future__ import annotations

from dataclasses import dataclass

AD_PREFIX = "ad"  # так помечаем рекламные заказы среди обычных


@dataclass(frozen=True)
class AdPlan:
    id: str        # ad:post, ad:pin
    name: str
    pin: bool      # закреплять ли пост в диалоге у каждого
    stars: int
    ton: float

    @property
    def term(self) -> str:
        return "с закрепом в диалоге" if self.pin else "без закрепа"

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
    AdPlan(f"{AD_PREFIX}:post", "Пост всем в боте", False, 300, 3),
    AdPlan(f"{AD_PREFIX}:pin", "Пост всем + закреп", True, 900, 9),
)

MAX_AD_LEN = 700


def is_ad_plan(plan_id: str) -> bool:
    return (plan_id or "").startswith(f"{AD_PREFIX}:")


def plan_by_id(plan_id: str) -> AdPlan | None:
    return next((plan for plan in PLANS if plan.id == plan_id), None)
