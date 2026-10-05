"""VIP-место: цены, сроки, карточка без данных и запрет захвата."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sales.store import SalesStore  # noqa: E402
from sales.vip import (  # noqa: E402
    PLANS,
    custom_plan,
    hours_label,
    is_vip_plan,
    plan_by_id,
    price,
)


class PriceTest(unittest.TestCase):
    """Цена заказана такая: 500 ⭐ / 5 TON за час, дальше линейно."""

    def test_hour(self) -> None:
        self.assertEqual(price(1), (500, 5))

    def test_two_hours(self) -> None:
        self.assertEqual(price(2), (1000, 10))

    def test_three_hours(self) -> None:
        self.assertEqual(price(3), (1500, 15))

    def test_plans_match_the_price_list(self) -> None:
        self.assertEqual(
            [(p.name, p.stars, p.ton) for p in PLANS],
            [("1 час", 500, 5), ("2 часа", 1000, 10), ("3 часа", 1500, 15)],
        )

    def test_longer_than_three_hours_is_not_sold(self) -> None:
        """Место должно освобождаться — на сутки его не отдаём."""
        self.assertTrue(all(plan.hours <= 3 for plan in PLANS))


class PlanTest(unittest.TestCase):
    def test_known_plan(self) -> None:
        self.assertEqual(plan_by_id("vip3h").hours, 3)

    def test_custom_plan_by_id(self) -> None:
        plan = plan_by_id("vipc2")
        self.assertEqual(plan.hours, 2)
        self.assertEqual(plan.stars, price(2)[0])

    def test_unknown_plan(self) -> None:
        self.assertIsNone(plan_by_id("month"))
        self.assertIsNone(plan_by_id("vipc0"))

    def test_custom_limits(self) -> None:
        self.assertIsNone(custom_plan(0))
        self.assertIsNone(custom_plan(4), "дольше трёх часов не продаём")
        self.assertIsNotNone(custom_plan(3))

    def test_vip_orders_are_recognised(self) -> None:
        """TON-заказ отличает VIP от подписки по имени тарифа."""
        self.assertTrue(is_vip_plan("vip1h"))
        self.assertTrue(is_vip_plan("vipc2"))
        self.assertFalse(is_vip_plan("month"))

    def test_hours_label(self) -> None:
        self.assertEqual(hours_label(1), "1 час")
        self.assertEqual(hours_label(3), "3 часа")
        self.assertEqual(hours_label(24), "1 день")
        self.assertEqual(hours_label(51), "2 дня 3 часа")


class StoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SalesStore(Path(self.tmp.name) / "sales.db")

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def test_grant_and_read(self) -> None:
        vip = self.store.grant_vip(7, 3, "nastya", "stars")

        self.assertTrue(vip.active())
        self.assertTrue(self.store.is_vip(7))
        self.assertFalse(self.store.is_vip(8))
        self.assertEqual(vip.left_label(), "3 ч.")

    def test_extends_from_the_end(self) -> None:
        first = self.store.grant_vip(7, 2)
        second = self.store.grant_vip(7, 2)
        self.assertGreater(second.expires_at, first.expires_at)

    def test_extension_keeps_the_nick(self) -> None:
        self.store.grant_vip(7, 1, "nastya", "stars")
        self.assertEqual(self.store.grant_vip(7, 1).username, "nastya")

    def test_zero_is_forever(self) -> None:
        vip = self.store.grant_vip(7, 0, source="admin")
        self.assertTrue(vip.forever)
        self.assertEqual(self.store.vip_until(), "бессрочно")

    def test_expired_is_not_a_holder(self) -> None:
        self._grant_expired(7)

        self.assertEqual(self.store.vip_holders(), [])
        self.assertFalse(self.store.is_vip(7))
        self.assertEqual(self.store.vip_until(), "")

    def test_expired_is_reported_once(self) -> None:
        self._grant_expired(7)

        self.assertEqual([v.user_id for v in self.store.expired_vip()], [7])
        self.store.mark_vip_notified(7)
        self.assertEqual(self.store.expired_vip(), [])

    def test_revoke(self) -> None:
        self.store.grant_vip(7, 1)
        self.assertTrue(self.store.revoke_vip(7))
        self.assertFalse(self.store.revoke_vip(7))
        self.assertEqual(self.store.vip_holders(), [])

    def test_until_shows_the_latest_holder(self) -> None:
        """Место освободится, когда выйдет последний из держателей."""
        self.store.grant_vip(7, 1)
        self.store.grant_vip(8, 5)

        latest = max(self.store.vip_holders(), key=lambda v: v.expires_at)
        self.assertEqual(latest.user_id, 8)
        self.assertEqual(self.store.vip_until(), latest.until_label())

    def test_until_label_is_moscow_time(self) -> None:
        self.store.grant_vip(7, 1)
        label = self.store.vip_until("Europe/Moscow")
        self.assertTrue(label.startswith("до "), label)
        self.assertTrue(label.endswith("МСК"), label)

    def _grant_expired(self, user_id: int) -> None:
        self.store.grant_vip(user_id, 1)
        past = datetime.now(timezone.utc) - timedelta(hours=1)
        self.store.conn.execute(
            "UPDATE vip SET expires_at = ? WHERE user_id = ?",
            (past.isoformat(), user_id),
        )
        self.store.conn.commit()


class CardTest(unittest.TestCase):
    """Пока место занято, наружу не уходит ничего о продавце."""

    def setUp(self) -> None:
        self.listing = SimpleNamespace(
            title="PlushPepe #4821",
            slug="PlushPepe-4821",
            url="https://t.me/nft/PlushPepe-4821",
            price_stars=1200,
        )
        self.owner = SimpleNamespace(username="nastya")

    def _card(self, vip_until: str = "") -> str:
        from card import format_card

        return format_card(
            self.listing, self.owner, floor_stars=1200, vip_until=vip_until
        )

    def test_normal_card_shows_the_seller(self) -> None:
        text = self._card()
        self.assertIn("@nastya", text)
        self.assertIn(self.listing.url, text)

    def test_vip_card_hides_the_seller(self) -> None:
        text = self._card("до 10:00 МСК")

        self.assertNotIn("nastya", text)
        self.assertNotIn("t.me/nft", text)
        self.assertIn("ЛОГ ДЛЯ VIP", text)
        self.assertIn("до 10:00 МСК", text)

    def test_vip_card_keeps_gift_and_price(self) -> None:
        text = self._card("до 10:00 МСК")
        self.assertIn("PlushPepe #4821", text)
        self.assertIn("1200", text)

    def test_vip_keyboard_has_no_links(self) -> None:
        from card import build_keyboard

        rows = build_keyboard(
            self.listing, claim=True, seller="nastya", vip=True
        )["inline_keyboard"]
        buttons = [b for row in rows for b in row]

        self.assertEqual(len(buttons), 1, "остаётся только «Занять лот»")
        self.assertNotIn("url", buttons[0])
        self.assertEqual(buttons[0]["callback_data"], "claim:PlushPepe-4821")

    def test_normal_keyboard_still_has_them(self) -> None:
        from card import build_keyboard

        rows = build_keyboard(
            self.listing, claim=True, seller="nastya"
        )["inline_keyboard"]
        urls = [b for row in rows for b in row if "url" in b]
        self.assertEqual(len(urls), 2, "подарок и диалог с продавцом")


class ClaimGateTest(unittest.TestCase):
    """Занять лот, пока место занято, может только VIP."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SalesStore(Path(self.tmp.name) / "sales.db")

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def _sales(self, admins=()) -> SimpleNamespace:
        from sales.bot import SalesBot

        sales = SimpleNamespace(store=self.store, config=SimpleNamespace(
            admin_ids=list(admins), timezone="Europe/Moscow",
        ))
        sales.is_admin = lambda user_id: SalesBot.is_admin(sales, user_id)
        return sales

    def test_nobody_is_blocked_while_the_seat_is_free(self) -> None:
        from sales.bot import vip_blocks

        self.assertFalse(vip_blocks(self._sales(), 5))

    def test_stranger_is_blocked(self) -> None:
        from sales.bot import vip_blocks

        self.store.grant_vip(7, 1)
        self.assertTrue(vip_blocks(self._sales(), 5))

    def test_holder_is_not_blocked(self) -> None:
        from sales.bot import vip_blocks

        self.store.grant_vip(7, 1)
        self.assertFalse(vip_blocks(self._sales(), 7))

    def test_admin_is_never_blocked(self) -> None:
        from sales.bot import vip_blocks

        self.store.grant_vip(7, 1)
        self.assertFalse(vip_blocks(self._sales(admins=[5]), 5))

    def test_expired_vip_unblocks_everyone(self) -> None:
        from sales.bot import vip_blocks

        self.store.grant_vip(7, 1)
        past = datetime.now(timezone.utc) - timedelta(minutes=1)
        self.store.conn.execute(
            "UPDATE vip SET expires_at = ?", (past.isoformat(),)
        )
        self.store.conn.commit()

        self.assertFalse(vip_blocks(self._sales(), 5))


class DeliveryTest(unittest.TestCase):
    """Оплата дошла — место выдаётся, и покупателю говорят, до какого часа."""

    def setUp(self) -> None:
        import asyncio

        self.run = asyncio.run
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SalesStore(Path(self.tmp.name) / "sales.db")
        self.sent, self.admins = [], []

        from card import EmojiSet

        async def safe_send(chat_id, text, **fields):
            self.sent.append((chat_id, text))

        self.backups = []
        self.sales = SimpleNamespace(
            store=self.store,
            schedule_backup=lambda: self.backups.append(True),
            emoji=EmojiSet.load(),
            config=SimpleNamespace(timezone="Europe/Moscow"),
            _safe_send=safe_send,
            notify_admins=self.admins.append,
        )

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def _deliver(self, plan_id: str, user_id: int = 7, method: str = "Stars") -> None:
        from sales.bot import SalesBot

        self.run(SalesBot._deliver_vip(self.sales, user_id, plan_id, method))

    def test_paid_plan_grants_the_seat(self) -> None:
        self.store.remember(7, "nastya")
        self._deliver("vip1h")

        vip = self.store.get_vip(7)
        self.assertTrue(vip.active())
        self.assertEqual(vip.username, "nastya", "ник берём из нажавших /start")
        self.assertEqual(vip.source, "stars")

    def test_buyer_is_told_until_when(self) -> None:
        self._deliver("vip3h")

        chat_id, text = self.sent[-1]
        self.assertEqual(chat_id, 7)
        self.assertIn("VIP-место твоё", text)
        self.assertIn("МСК", text)

    def test_seat_is_backed_up(self) -> None:
        """Оплаченное место должно пережить обновление логгера."""
        self._deliver("vip1h")
        self.assertTrue(self.backups)

    def test_custom_plan_works(self) -> None:
        self._deliver("vipc2")
        self.assertTrue(self.store.is_vip(7))

    def test_unknown_plan_grants_nothing(self) -> None:
        self._deliver("month")
        self.assertFalse(self.store.is_vip(7))

    def test_payment_into_a_busy_seat_is_still_honoured(self) -> None:
        """Звёзды назад не вернуть — место выдаём и предупреждаем админа."""
        self.store.grant_vip(9, 5, "первый")
        self._deliver("vip1h", user_id=7)

        self.assertTrue(self.store.is_vip(7))
        self.assertIn("занято другим", self.admins[-1])


class PayloadTest(unittest.TestCase):
    """Оплата звёздами: подписка и VIP приходят одним и тем же событием."""

    def _pay(self, payload: str) -> list:
        import asyncio

        from sales.bot import paid_with_stars

        calls = []

        async def deliver(user_id, plan_id, method):
            calls.append(("sub", plan_id))

        async def deliver_vip(user_id, plan_id, method):
            calls.append(("vip", plan_id))

        sales = SimpleNamespace(_deliver=deliver, _deliver_vip=deliver_vip)
        message = SimpleNamespace(
            successful_payment=SimpleNamespace(invoice_payload=payload),
            from_user=SimpleNamespace(id=7),
        )
        asyncio.run(paid_with_stars(message, sales))
        return calls

    def test_vip_payload(self) -> None:
        self.assertEqual(self._pay("vip:vip1h:7"), [("vip", "vip1h")])

    def test_subscription_payload_untouched(self) -> None:
        self.assertEqual(self._pay("month:7"), [("sub", "month")])


class NotifierTest(unittest.TestCase):
    """Логгер спрашивает состояние VIP у базы продаж — процесс общий."""

    def setUp(self) -> None:
        import asyncio

        from notifier import Notifier

        self.run = asyncio.run
        self.notifier = Notifier(None, "token", "-100500")
        self.sent = []

        async def capture(text, chat_id="", thread_id=None, reply_markup=None):
            self.sent.append((text, reply_markup))
            return True

        self.notifier.send_text = capture
        self.listing = SimpleNamespace(
            title="PlushPepe #4821",
            slug="PlushPepe-4821",
            url="https://t.me/nft/PlushPepe-4821",
            price_stars=1200,
        )

    def _send(self) -> tuple[str, dict]:
        self.run(self.notifier.send_listing(
            self.listing, SimpleNamespace(username="nastya"), floor_stars=1200
        ))
        return self.sent[-1]

    def test_without_source_nothing_changes(self) -> None:
        text, markup = self._send()

        self.assertEqual(self.notifier.vip_until(), "")
        self.assertIn("@nastya", text)
        self.assertTrue(any("url" in b for row in markup["inline_keyboard"] for b in row))

    def test_busy_seat_strips_the_card(self) -> None:
        self.notifier.attach_vip(SimpleNamespace(
            vip_until=lambda timezone_name: "до 10:00 МСК"
        ))
        text, markup = self._send()

        self.assertIn("ЛОГ ДЛЯ VIP", text)
        self.assertNotIn("nastya", text)
        self.assertEqual(
            markup["inline_keyboard"], [], "без claim-режима кнопок не остаётся"
        )

    def test_broken_base_does_not_break_the_card(self) -> None:
        class Broken:
            def vip_until(self, timezone_name):
                raise RuntimeError("база занята")

        self.notifier.attach_vip(Broken())
        self.assertEqual(self.notifier.vip_until(), "")
        self.assertIn("@nastya", self._send()[0])


class FancyMenuTest(unittest.TestCase):
    """Оформление кнопок бота гасло навсегда от одного отказа Telegram."""

    def _bot(self) -> SimpleNamespace:
        return SimpleNamespace(_fancy_off_at=0.0)

    def _read(self, bot) -> bool:
        from sales.bot import SalesBot

        return SalesBot.fancy_menu.fget(bot)

    def _write(self, bot, value) -> None:
        from sales.bot import SalesBot

        SalesBot.fancy_menu.fset(bot, value)

    def test_on_by_default(self) -> None:
        self.assertTrue(self._read(self._bot()))

    def test_off_after_a_refusal(self) -> None:
        bot = self._bot()
        self._write(bot, False)
        self.assertFalse(self._read(bot))

    def test_returns_after_the_timeout(self) -> None:
        from button_style import RETRY_SECONDS

        bot = self._bot()
        self._write(bot, False)
        bot._fancy_off_at -= RETRY_SECONDS
        self.assertTrue(self._read(bot))


class MenuTest(unittest.TestCase):
    def test_vip_button_in_the_menu(self) -> None:
        from sales.bot import tariffs_keyboard
        from sales.tariffs import DEFAULT_TARIFFS

        rows = tariffs_keyboard(DEFAULT_TARIFFS)["inline_keyboard"]
        data = [b["callback_data"] for row in rows for b in row]
        self.assertIn("vip", data)

    def test_every_plan_has_a_button(self) -> None:
        from sales.bot import vip_keyboard

        rows = vip_keyboard(None)["inline_keyboard"]
        data = [b["callback_data"] for row in rows for b in row]
        for plan in PLANS:
            self.assertIn(f"vipbuy:{plan.id}", data)

    def test_prices_are_on_the_buttons(self) -> None:
        from sales.bot import vip_keyboard

        rows = vip_keyboard(None)["inline_keyboard"]
        hour = next(b for row in rows for b in row
                    if b.get("callback_data") == "vipbuy:vip1h")
        self.assertIn("500", hour["text"])
        self.assertIn("5", hour["text"])

    def test_methods_offer_stars_and_ton(self) -> None:
        from sales.bot import vip_methods_keyboard

        rows = vip_methods_keyboard(PLANS[0])["inline_keyboard"]
        data = [b["callback_data"] for row in rows for b in row]
        self.assertIn("vipstars:vip1h", data)
        self.assertIn("vipton:vip1h", data)


class AdminKeyboardTest(unittest.TestCase):
    def test_vip_section_in_the_panel(self) -> None:
        from sales.bot import admin_keyboard

        rows = admin_keyboard(None)["inline_keyboard"]
        data = [b["callback_data"] for row in rows for b in row]
        self.assertIn("a:vip", data)

    def test_give_and_take(self) -> None:
        from sales.bot import admin_vip_keyboard

        rows = admin_vip_keyboard(None)["inline_keyboard"]
        data = [b["callback_data"] for row in rows for b in row]
        self.assertIn("a:vipgive", data)
        self.assertIn("a:viptake", data)

    def test_people_list_uses_vip_prefix(self) -> None:
        from sales.bot import people_keyboard

        rows = people_keyboard(None, [(7, "@nastya")], "vipgive")["inline_keyboard"]
        self.assertEqual(rows[0][0]["callback_data"], "a:vipwho:7")

        rows = people_keyboard(None, [(7, "@nastya")], "viptake")["inline_keyboard"]
        self.assertEqual(rows[0][0]["callback_data"], "a:vipunwho:7")

    def test_terms_keyboard_takes_a_prefix(self) -> None:
        from sales.bot import terms_keyboard

        rows = terms_keyboard(None, "a:vipterm")["inline_keyboard"]
        data = [b["callback_data"] for row in rows for b in row]
        self.assertIn("a:vipterm:1", data)
        self.assertNotIn("a:term:1", data)

    def test_picker_ids_are_distinct(self) -> None:
        from sales.bot import REQUEST_GRANT, REQUEST_REVOKE, REQUEST_VIP

        self.assertEqual(len({REQUEST_GRANT, REQUEST_REVOKE, REQUEST_VIP}), 3)


if __name__ == "__main__":
    unittest.main()


class VipFreeTopicTest(unittest.TestCase):
    """Дешёвые темы VIP не забирает: подписка не должна пустеть на его время."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SalesStore(Path(self.tmp.name) / "sales.db")
        self.store.grant_vip(7, 1, "держатель")

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def _sales(self, free=("0 – 5 TON", "5 – 10 TON", "Девочки")) -> SimpleNamespace:
        from sales.bot import SalesBot

        sales = SimpleNamespace(
            store=self.store, vip_free_topics=set(free),
            config=SimpleNamespace(admin_ids=[], timezone="Europe/Moscow"),
        )
        sales.is_admin = lambda user_id: SalesBot.is_admin(sales, user_id)
        return sales

    def test_cheap_topic_stays_open(self) -> None:
        from sales.bot import vip_blocks

        self.assertFalse(vip_blocks(self._sales(), 5, "0 – 5 TON"))
        self.assertFalse(vip_blocks(self._sales(), 5, "5 – 10 TON"))

    def test_girls_topic_stays_open(self) -> None:
        from sales.bot import vip_blocks

        self.assertFalse(vip_blocks(self._sales(), 5, "Девочки"))

    def test_expensive_topic_is_taken_by_vip(self) -> None:
        from sales.bot import vip_blocks

        self.assertTrue(vip_blocks(self._sales(), 5, "20 – 50 TON"))

    def test_unknown_topic_falls_under_vip(self) -> None:
        """Тему лота не прочитали — считаем платной, VIP её забирает."""
        from sales.bot import vip_blocks

        self.assertTrue(vip_blocks(self._sales(), 5, ""))

    def test_profiles_fill_the_list(self) -> None:
        from pathlib import Path as _Path

        from profiles import load_profiles
        from sales.bot import SalesBot

        sales = SimpleNamespace(vip_free_topics=set())
        profiles = load_profiles(_Path(__file__).resolve().parents[1] / "profiles.json")
        SalesBot.attach_profiles(sales, profiles)

        self.assertEqual(
            sales.vip_free_topics, {"Девочки", "# 100к – 500к", "# 50к – 100к", "# 10к – 20к"}
        )
