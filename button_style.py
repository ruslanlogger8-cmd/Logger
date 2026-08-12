"""Цвета кнопок.

Bot API 9.4 ввёл официальное поле `style` со значениями `primary` (синяя),
`success` (зелёная) и `danger` (красная). Раскладка у нас такая: ссылка на
подарок — синяя, «Занять лот» — зелёная, «Лот занят» — красная.

Если сервер всё же отверг стиль (старый Bot API), после первой ошибки уходим
на кнопки без цвета — карточка важнее оформления.
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

# (ссылка/меню, занять, занято)
CANDIDATES = [("primary", "success", "danger")]
NO_STYLE = ("", "", "")

# Народные названия и наши старые кандидаты — на официальные значения
ALIASES = {
    "blue": "primary",
    "green": "success",
    "red": "danger",
    "positive": "success",
    "negative": "danger",
    "destructive": "danger",
}
OFFICIAL = {"primary", "success", "danger"}

STYLE_ERRORS = ("button style", "style specified", "invalid style")


class ButtonStyle:
    """Общее на процесс состояние: цветные кнопки или уже без цвета."""

    def __init__(self, enabled: bool = False) -> None:
        self.variants = list(CANDIDATES) if enabled else []
        self.variants.append(NO_STYLE)
        self.index = 0
        # Иконка в кнопке — отдельная возможность: её Telegram даёт не всем
        self.icons = True

    @property
    def link(self) -> str:
        """Кнопка-ссылка (и кнопки меню бота)."""
        return self.variants[self.index][0]

    @property
    def active(self) -> str:
        """Кнопка «Занять лот»."""
        return self.variants[self.index][1]

    @property
    def taken(self) -> str:
        """Кнопка «Лот занят»."""
        return self.variants[self.index][2]

    @property
    def exhausted(self) -> bool:
        return self.index >= len(self.variants) - 1

    def next_variant(self) -> bool:
        """Перейти к следующему варианту. False — больше нечего пробовать."""
        if self.exhausted:
            return False
        self.index += 1
        if self.active:
            logger.warning("Пробую стиль кнопок «%s»", self.active)
        else:
            logger.warning("Цветные кнопки не поддерживаются, шлю обычные")
        return True

    def enable(self, first: str = "") -> None:
        """Включить цвет. `first` — цвет кнопки захвата, если хочется свой."""
        link, claim, taken = CANDIDATES[0]
        if first:
            claim = ALIASES.get(first.lower(), first.lower())
            if claim not in OFFICIAL:
                logger.warning("Неизвестный стиль «%s», беру success", first)
                claim = "success"
        self.variants = [(link, claim, taken), NO_STYLE]
        self.index = 0
        logger.info(
            "Цвет кнопок: ссылка %s, занять %s, занято %s", link, claim, taken
        )


STYLE = ButtonStyle()  # включается из main по BUTTON_STYLE (по умолчанию auto)


def style_rejected(description: str) -> bool:
    lowered = description.lower()
    return any(marker in lowered for marker in STYLE_ERRORS)
