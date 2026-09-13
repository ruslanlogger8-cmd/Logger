"""Тесты захвата лотов: занял навсегда, лимит по окну, ссылка убирается."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from card import TIME_LINE_RE, build_keyboard, claimed_keyboard  # noqa: E402
from sales.claims import ClaimStore, strip_links  # noqa: E402
from test_card import make_listing  # noqa: E402

WINDOW = 300
LIMIT = 3


class ClaimKeyboardTest(unittest.TestCase):
    """Под карточкой занятого лота: подарок и диалог с продавцом."""

    def _rows(self, seller: str = "") -> list:
        from sales.bot import claim_keyboard

        return claim_keyboard(None, "Gift-1", seller=seller)["inline_keyboard"]

    def test_gift_link_is_always_there(self) -> None:
        for rows in (self._rows(), self._rows("nastya")):
            self.assertEqual(rows[0][0]["url"], "https://t.me/nft/Gift-1")

    def test_seller_button_opens_the_chat_with_text(self) -> None:
        row = self._rows("nastya")[0]
        url = row[1]["url"]
        self.assertTrue(url.startswith("https://t.me/nastya?text="), url)
        self.assertIn("%D0%9F%D1%80%D0%B8%D0%B2%D0%B5%D1%82", url, "текст вписан")
        self.assertIn("@nastya", row[1]["text"])

    def test_no_username_no_write_button(self) -> None:
        rows = self._rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(rows[0]), 1, "ника нет — писать некуда")


class WriteButtonTest(unittest.TestCase):
    """Под занятым лотом в группе — кнопка «Написать продавцу»."""

    class _Claim:
        slug = "Gift-1"
        mention = "@nastya"

    def test_button_carries_the_slug(self) -> None:
        from card import claimed_keyboard

        rows = claimed_keyboard(self._Claim())["inline_keyboard"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1][0]["callback_data"], "write:Gift-1")

    def test_seller_nick_is_not_in_the_group(self) -> None:
        from card import claimed_keyboard

        rows = claimed_keyboard(self._Claim())["inline_keyboard"]
        text = " ".join(b["text"] for row in rows for b in row)
        self.assertNotIn("@prodavec", text)


class SellerFromCardTest(unittest.TestCase):
    """Ник для кнопки «Написать» берём из карточки, когда база молчит."""

    def test_nick_from_the_card(self) -> None:
        from card import seller_from_card

        card = (
            "\U0001f381 <b>PlushPepe #3</b>\n"
            "\U0001f464 @nastya_top\n"
            "https://t.me/nft/PlushPepe-3"
        )
        self.assertEqual(seller_from_card(card), "nastya_top")

    def test_card_without_a_nick(self) -> None:
        from card import seller_from_card

        self.assertEqual(seller_from_card("\U0001f381 <b>PlushPepe #3</b>"), "")
        self.assertEqual(seller_from_card(""), "")


class UnmarkedTest(unittest.TestCase):
    """Занял лот и не отметил исход — такой разговор для статистики потерян."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ClaimStore(Path(self.tmp.name) / "unmarked.db")

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def _age(self, slug: str, minutes: int) -> None:
        old = datetime.now(timezone.utc) - timedelta(minutes=minutes)
        self.store.conn.execute(
            "UPDATE claims SET claimed_at = ? WHERE slug = ?",
            (old.isoformat(timespec="seconds"), slug),
        )
        self.store.conn.commit()

    def test_old_claim_without_outcome(self) -> None:
        self.store.claim("Gift-1", 100, "vasya")
        self._age("Gift-1", 180)
        self.assertEqual([c.slug for c in self.store.unmarked(120)], ["Gift-1"])

    def test_fresh_claim_is_left_alone(self) -> None:
        self.store.claim("Gift-2", 100, "vasya")
        self.assertEqual(self.store.unmarked(120), [])

    def test_marked_claim_is_not_returned(self) -> None:
        self.store.claim("Gift-3", 100, "vasya")
        self._age("Gift-3", 180)
        self.store.mark_outcome("Gift-3", 100, "no")
        self.assertEqual(self.store.unmarked(120), [])

    def test_reminder_goes_out_once(self) -> None:
        self.store.claim("Gift-4", 100, "vasya")
        self._age("Gift-4", 180)
        self.store.mark_reminded("Gift-4")
        self.assertEqual(self.store.unmarked(120), [])


class ClaimWaitTest(unittest.TestCase):
    """Кому лимит захватов вообще применяется."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ClaimStore(Path(self.tmp.name) / "wait.db")
        for index in range(LIMIT):
            self.store.claim(f"Gift-{index}", 100, "sub")
            self.store.claim(f"Boss-{index}", 1, "boss")

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def _sales(self, limit: int = LIMIT):
        from types import SimpleNamespace

        from sales.bot import SalesBot

        sales = SimpleNamespace(
            claims=self.store,
            config=SimpleNamespace(
                claim_limit=limit, claim_window=WINDOW, admin_ids=[1]
            ),
        )
        sales.is_admin = lambda user_id: SalesBot.is_admin(sales, user_id)
        return sales

    def test_subscriber_waits(self) -> None:
        from sales.bot import claim_wait

        self.assertGreater(claim_wait(self._sales(), 100), 0)

    def test_admin_never_waits(self) -> None:
        from sales.bot import claim_wait

        self.assertEqual(claim_wait(self._sales(), 1), 0)

    def test_zero_limit_turns_it_off(self) -> None:
        from sales.bot import claim_wait

        self.assertEqual(claim_wait(self._sales(limit=0), 100), 0)


class ClaimStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ClaimStore(Path(self.tmp.name) / "claims.db")

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def test_lot_is_claimed_once_and_forever(self) -> None:
        first = self.store.claim("Gift-1", 100, "vasya")
        self.assertIsNotNone(first)
        self.assertEqual(first.mention, "@vasya")

        second = self.store.claim("Gift-1", 200, "petya")
        self.assertIsNone(second, "занятый лот не достаётся второму")

        self.assertEqual(self.store.get("Gift-1").user_id, 100)

    def test_mention_falls_back_to_id(self) -> None:
        claim = self.store.claim("Gift-2", 777, "")
        self.assertEqual(claim.mention, "777")

    def test_limit_three_per_window(self) -> None:
        for index in range(LIMIT):
            self.assertEqual(self.store.wait_seconds(1, WINDOW, LIMIT), 0)
            self.store.claim(f"Gift-1{index}", 1, "u")

        wait = self.store.wait_seconds(1, WINDOW, LIMIT)
        self.assertGreater(wait, 0)
        self.assertLessEqual(wait, WINDOW + 1)

    def test_window_slides(self) -> None:
        for index in range(LIMIT):
            self.store.claim(f"Gift-2{index}", 2, "u")
        self.assertGreater(self.store.wait_seconds(2, WINDOW, LIMIT), 0)

        # Сдвигаем самый старый захват за пределы окна
        old = (datetime.now(timezone.utc) - timedelta(seconds=WINDOW + 10)).isoformat()
        self.store.conn.execute(
            "UPDATE claims SET claimed_at = ? WHERE slug = 'Gift-20'", (old,)
        )
        self.store.conn.commit()

        self.assertEqual(self.store.wait_seconds(2, WINDOW, LIMIT), 0)

    def test_limit_is_per_user(self) -> None:
        for index in range(LIMIT):
            self.store.claim(f"Gift-3{index}", 3, "u")
        self.assertGreater(self.store.wait_seconds(3, WINDOW, LIMIT), 0)
        self.assertEqual(self.store.wait_seconds(4, WINDOW, LIMIT), 0)

    def test_release_frees_the_lot(self) -> None:
        self.store.claim("Gift-4", 5, "u")
        self.assertTrue(self.store.release("Gift-4"))
        self.assertIsNotNone(self.store.claim("Gift-4", 6, "other"))

    def test_by_user(self) -> None:
        self.store.claim("Gift-5", 9, "u")
        self.store.claim("Gift-6", 9, "u")
        self.assertEqual({c.slug for c in self.store.by_user(9)}, {"Gift-5", "Gift-6"})


class KeyboardTest(unittest.TestCase):
    def test_two_buttons_in_claim_mode(self) -> None:
        row = build_keyboard(make_listing(), claim=True)["inline_keyboard"][0]
        self.assertEqual(len(row), 2)

        gift, take = row
        self.assertEqual(gift["url"], "https://t.me/nft/GingerCookie-78700")
        self.assertIn("Подарок", gift["text"])
        self.assertEqual(take["callback_data"], "claim:GingerCookie-78700")
        self.assertNotIn("url", take)

    def test_write_button_in_the_channel_card(self) -> None:
        """Ник продавца в карточке виден — кнопка открывает диалог отсюда же."""
        rows = build_keyboard(
            make_listing(), claim=True, seller="nastya"
        )["inline_keyboard"]
        self.assertEqual(len(rows), 2)

        write = rows[1][0]
        self.assertIn("@nastya", write["text"])
        self.assertTrue(write["url"].startswith("https://t.me/nastya?text="))

    def test_no_write_button_without_username(self) -> None:
        rows = build_keyboard(make_listing(), claim=True)["inline_keyboard"]
        self.assertEqual(len(rows), 1, "ника нет — писать некому")

    def test_link_button_only_without_claim(self) -> None:
        row = build_keyboard(make_listing())["inline_keyboard"][0]
        self.assertEqual(len(row), 1)
        self.assertIn("url", row[0])

    def test_taken_row_has_no_gift_link(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        store = ClaimStore(Path(tmp.name) / "c.db")
        claim = store.claim("Gift-8", 1, "vasya")

        row = claimed_keyboard(claim)["inline_keyboard"][0]
        self.assertEqual(len(row), 1)
        self.assertNotIn("url", row[0])

        store.close()
        tmp.cleanup()

    def test_buttons_have_premium_emoji(self) -> None:
        """Премиум-иконка кнопки — поле icon_custom_emoji_id из Bot API 9.4."""
        from card import EmojiSet

        emoji = EmojiSet.load(Path(__file__).resolve().parents[1] / "emoji.json")
        gift, take = build_keyboard(make_listing(), emoji, claim=True)["inline_keyboard"][0]
        self.assertTrue(gift["icon_custom_emoji_id"])
        self.assertTrue(take["icon_custom_emoji_id"])

    def test_no_style_until_enabled(self) -> None:
        """По умолчанию цвет не шлём — Telegram отвергает незнакомые названия."""
        from card import EmojiSet

        emoji = EmojiSet.load(Path(__file__).resolve().parents[1] / "emoji.json")
        row = build_keyboard(make_listing(), emoji, claim=True)["inline_keyboard"][0]
        for button in row:
            self.assertNotIn("style", button)

    def test_style_appears_when_enabled(self) -> None:
        import button_style
        from button_style import ButtonStyle
        from card import EmojiSet

        original = button_style.STYLE
        button_style.STYLE = ButtonStyle()
        button_style.STYLE.enable()
        try:
            emoji = EmojiSet.load(Path(__file__).resolve().parents[1] / "emoji.json")
            gift, take = build_keyboard(
                make_listing(), emoji, claim=True
            )["inline_keyboard"][0]
            self.assertEqual(gift["style"], "primary")
            self.assertEqual(take["style"], "success")

            tmp = tempfile.TemporaryDirectory()
            store = ClaimStore(Path(tmp.name) / "c.db")
            claim = store.claim("Gift-77", 1, "vasya")
            taken = claimed_keyboard(claim, emoji)
            self.assertEqual(taken["inline_keyboard"][0][0]["style"], "danger")
            store.close()
            tmp.cleanup()
        finally:
            button_style.STYLE = original

    def test_plain_keyboard_drops_decoration(self) -> None:
        from card import EmojiSet, plain_keyboard

        emoji = EmojiSet.load(Path(__file__).resolve().parents[1] / "emoji.json")
        fancy = build_keyboard(make_listing(), emoji, claim=True)
        gift, take = plain_keyboard(fancy)["inline_keyboard"][0]

        for button in (gift, take):
            self.assertNotIn("style", button)
            self.assertNotIn("custom_emoji_id", button)
        self.assertEqual(take["callback_data"], "claim:GingerCookie-78700")
        self.assertEqual(gift["url"], "https://t.me/nft/GingerCookie-78700")

    def test_taken_button_has_no_link(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        store = ClaimStore(Path(tmp.name) / "c.db")
        claim = store.claim("Gift-9", 1, "vasya")

        button = claimed_keyboard(claim)["inline_keyboard"][0][0]
        self.assertIn("Лот занят", button["text"])
        self.assertIn("@vasya", button["text"])
        self.assertNotIn("url", button)

        store.close()
        tmp.cleanup()


class TakenCardTest(unittest.TestCase):
    """Карточка после захвата: заголовок, кто занял, ссылок нет."""

    def setUp(self) -> None:
        from card import EmojiSet

        self.emoji = EmojiSet.load(Path(__file__).resolve().parents[1] / "emoji.json")

        class Claim:
            slug = "JellyBunny-49841"
            mention = "@malot"

        self.claim = Claim()
        self.card = (
            "🎉 <b>НОВЫЙ ЛИСТИНГ</b>\n\n"
            "🎁 Гифт: <b>Jelly Bunny</b>\n"
            '<a href="https://t.me/nft/JellyBunny-49841">открыть</a>\n'
            "🔗 <code>JellyBunny-49841</code>\n"
            "⏰ 31.07.2026 10:00:00\n\n"
            "<i>Creator By @MalotMM</i>"
        )

    def test_header_and_claimer(self) -> None:
        from card import mark_card_taken

        result = mark_card_taken(self.card, self.claim, self.emoji, "UTC")
        self.assertIn("ЛОТ ЗАНЯТ", result)
        self.assertNotIn("НОВЫЙ ЛИСТИНГ", result)
        self.assertIn("Занял:", result)
        self.assertIn("@malot", result)

    def test_links_are_gone(self) -> None:
        from card import mark_card_taken

        result = mark_card_taken(self.card, self.claim, self.emoji, "UTC")
        self.assertNotIn("<a href", result)
        self.assertIn("открыть", result, "текст ссылки остаётся")

    def test_signature_stays_last(self) -> None:
        from card import mark_card_taken

        result = mark_card_taken(self.card, self.claim, self.emoji, "UTC")
        self.assertTrue(result.rstrip().endswith("<i>Creator By @MalotMM</i>"))

    def test_slug_line_is_dropped(self) -> None:
        from card import mark_card_taken

        result = mark_card_taken(self.card, self.claim, self.emoji, "UTC")
        self.assertNotIn("<code>JellyBunny-49841</code>", result)
        self.assertNotIn("🔗", result)

    def test_real_card_loses_link_and_username(self) -> None:
        """Занятый лот не должен уводиться в обход захвата.

        Карточка теперь короткая: ник продавца идёт без слова «Продавец», а
        ссылка на подарок — голой строкой. И то и другое обязано исчезнуть.
        """
        from card import format_card, mark_card_taken
        from owner_filter import OwnerProfile
        from test_card import make_listing

        card = format_card(
            make_listing(), OwnerProfile("nastya_kotik", 2, 1, user_id=79),
            emoji=self.emoji, floor_stars=697, brand="Creator By @MalotMM",
        )
        self.assertIn("@nastya_kotik", card)
        self.assertIn("t.me/nft/", card)

        taken = mark_card_taken(card, self.claim, self.emoji, "UTC")
        self.assertNotIn("@nastya_kotik", taken, "ник продавца остался")
        self.assertNotIn("t.me/nft/", taken, "ссылка на подарок осталась")
        self.assertIn("Занял:", taken)
        self.assertTrue(taken.rstrip().endswith("<i>Creator By @MalotMM</i>"),
                        "подпись с ником автора трогать нельзя")

    def test_seller_is_hidden(self) -> None:
        """Занятый лот в канале: ни юзернейма продавца, ни его id."""
        from card import mark_card_taken

        card = self.card.replace(
            "🔗 <code>JellyBunny-49841</code>",
            "👤 Продавец: @milewx (<code>6500380698</code>)\n"
            "📈 Level: 1\n"
            "🔗 <code>JellyBunny-49841</code>",
        )
        result = mark_card_taken(card, self.claim, self.emoji, "UTC")

        self.assertNotIn("@milewx", result)
        self.assertNotIn("6500380698", result)
        self.assertNotIn("Продавец", result)
        self.assertIn("Level: 1", result, "остальные данные остаются")
        self.assertIn("@malot", result, "кто занял — видно")

    def test_slug_check_ignores_plain_numbers(self) -> None:
        """<code> с одними цифрами — это id, а не слаг."""
        from card import _is_slug_line

        self.assertTrue(_is_slug_line("🔗 <code>JellyBunny-49841</code>"))
        self.assertFalse(_is_slug_line("(<code>6500380698</code>)"))

    def test_time_is_refreshed_once(self) -> None:
        from card import mark_card_taken

        result = mark_card_taken(self.card, self.claim, self.emoji, "UTC")
        self.assertNotIn("31.07.2026 10:00:00", result, "старое время убрано")
        stamps = [line for line in result.split("\n") if TIME_LINE_RE.search(line)]
        self.assertEqual(len(stamps), 1)


class StripLinksTest(unittest.TestCase):
    def test_link_becomes_plain_text(self) -> None:
        html_text = 'Гифт: <a href="https://t.me/nft/Gift-1">Ginger Cookie</a> ок'
        self.assertEqual(strip_links(html_text), "Гифт: Ginger Cookie ок")

    def test_other_markup_survives(self) -> None:
        html_text = '<b>Цена</b> <a href="https://x">875</a> <i>⭐</i>'
        self.assertEqual(strip_links(html_text), "<b>Цена</b> 875 <i>⭐</i>")

    def test_text_without_links(self) -> None:
        self.assertEqual(strip_links("просто текст"), "просто текст")


if __name__ == "__main__":
    unittest.main()
