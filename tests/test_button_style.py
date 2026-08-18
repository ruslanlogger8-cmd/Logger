"""Цвета кнопок Bot API 9.4: primary/success/danger и откат на обычные."""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import button_style  # noqa: E402
from button_style import ButtonStyle, style_rejected  # noqa: E402
from card import build_keyboard, claimed_keyboard  # noqa: E402
from notifier import _retry_markup  # noqa: E402
from test_card import make_listing  # noqa: E402


class StyleTest(unittest.TestCase):
    def setUp(self) -> None:
        self.original = button_style.STYLE
        button_style.STYLE = ButtonStyle()
        button_style.STYLE.enable()

    def tearDown(self) -> None:
        button_style.STYLE = self.original

    def test_disabled_by_default(self) -> None:
        fresh = ButtonStyle()
        self.assertEqual((fresh.link, fresh.active, fresh.taken), ("", "", ""))
        self.assertTrue(fresh.exhausted, "без включения перебирать нечего")

    def test_official_colours(self) -> None:
        """Ссылка синяя, занять зелёная, занято красная — как в Bot API 9.4."""
        style = button_style.STYLE
        self.assertEqual(style.link, "primary")
        self.assertEqual(style.active, "success")
        self.assertEqual(style.taken, "danger")

    def test_legacy_names_map_to_official(self) -> None:
        style = ButtonStyle()
        style.enable("green")
        self.assertEqual(style.active, "success")

        style.enable("destructive")
        self.assertEqual(style.active, "danger")

        style.enable("что-то своё")
        self.assertEqual(style.active, "success", "незнакомое имя не шлём")

    def test_fallback_is_no_style(self) -> None:
        self.assertTrue(button_style.STYLE.next_variant())
        self.assertEqual(button_style.STYLE.active, "")
        self.assertFalse(button_style.STYLE.next_variant())

    def test_colour_returns_after_the_timeout(self) -> None:
        """Разовый сбой не должен гасить цвет до перезапуска — а раньше гасил."""
        style = button_style.STYLE
        style.next_variant()
        self.assertEqual(style.active, "")

        style.fell_back_at -= button_style.RETRY_SECONDS
        self.assertEqual(style.active, "success")
        self.assertEqual(style.index, 0)

    def test_colour_stays_off_until_the_timeout(self) -> None:
        style = button_style.STYLE
        style.next_variant()
        style.fell_back_at -= button_style.RETRY_SECONDS / 2
        self.assertEqual(style.active, "")

    def test_disable_is_forever(self) -> None:
        """Проверка на старте сказала «нельзя» — пробовать снова нечего."""
        style = button_style.STYLE
        style.disable("проверка не прошла")

        self.assertEqual(style.active, "")
        self.assertTrue(style.exhausted)
        self.assertEqual(style.fell_back_at, 0.0)

    def test_enable_forgets_the_fallback(self) -> None:
        style = button_style.STYLE
        style.next_variant()
        style.enable()

        self.assertEqual(style.active, "success")
        self.assertEqual(style.fell_back_at, 0.0)

    def test_recognises_telegram_complaint(self) -> None:
        real = "Bad Request: can't parse InlineKeyboardButton: invalid button style specified"
        self.assertTrue(style_rejected(real))
        self.assertFalse(style_rejected("Bad Request: chat not found"))


class RetryMarkupTest(unittest.TestCase):
    def setUp(self) -> None:
        self.original = button_style.STYLE
        button_style.STYLE = ButtonStyle()
        button_style.STYLE.enable()

    def tearDown(self) -> None:
        button_style.STYLE = self.original

    def test_full_colour_set_on_the_card(self) -> None:
        gift, take = build_keyboard(make_listing(), claim=True)["inline_keyboard"][0]
        self.assertEqual(gift["style"], "primary")
        self.assertEqual(take["style"], "success")

    def test_style_error_drops_to_plain(self) -> None:
        markup = build_keyboard(make_listing(), claim=True)
        retried = _retry_markup(markup, "invalid button style specified")

        gift, take = retried["inline_keyboard"][0]
        self.assertNotIn("style", gift)
        self.assertNotIn("style", take)
        self.assertEqual(take["callback_data"], "claim:GingerCookie-78700")
        self.assertEqual(gift["url"], "https://t.me/nft/GingerCookie-78700")

    def test_taken_button_is_red(self) -> None:
        class Claim:
            slug = "Gift-1"
            mention = "@vasya"

        button = claimed_keyboard(Claim())["inline_keyboard"][0][0]
        self.assertEqual(button["style"], "danger")

    def test_other_button_errors_strip_decoration(self) -> None:
        markup = build_keyboard(make_listing(), claim=True)
        retried = _retry_markup(markup, "BUTTON_TYPE_INVALID")

        for button in retried["inline_keyboard"][0]:
            self.assertNotIn("style", button)
            self.assertNotIn("icon_custom_emoji_id", button)


if __name__ == "__main__":
    unittest.main()
