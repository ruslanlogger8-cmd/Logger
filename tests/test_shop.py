"""Кабинет после покупки, реклама в боте и рассылка админа."""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sales.ads import PLANS, is_ad_plan, plan_by_id  # noqa: E402
from sales.bot import (  # noqa: E402
    SalesBot,
    ads_keyboard,
    broadcast,
    main_screen,
    menu_keyboard,
    tariffs_keyboard,
)
from sales.store import SalesStore  # noqa: E402
from sales.tariffs import load_tariffs  # noqa: E402


def buttons(payload: dict) -> list[dict]:
    return [b for row in payload["inline_keyboard"] for b in row]


def actions(payload: dict) -> list[str]:
    return [b.get("callback_data", "") for b in buttons(payload)]


class FakeBot:
    def __init__(self, blocked: set[int] | None = None) -> None:
        self.sent: list[tuple[int, str]] = []
        self.pinned: list[tuple[int, int]] = []
        self.blocked = blocked or set()

    async def send_message(self, chat_id, text, **fields):
        if chat_id in self.blocked:
            raise RuntimeError("bot was blocked by the user")
        self.sent.append((chat_id, text))
        return SimpleNamespace(message_id=len(self.sent))

    async def pin_chat_message(self, chat_id, message_id, **fields):
        self.pinned.append((chat_id, message_id))


class FakeSales(SimpleNamespace):
    """Ровно то, что нужно экранам: хранилище, тарифы, конфиг."""


def make_sales(store: SalesStore, admin: int = 1) -> FakeSales:
    sales = FakeSales(
        store=store,
        tariffs=load_tariffs(),
        config=SimpleNamespace(timezone="UTC", admin_ids=[admin], chat_id="-100777"),
        bot=FakeBot(),
        emoji=None,
        _emoji=None,
    )
    sales.is_admin = lambda user_id: user_id in sales.config.admin_ids
    sales.admin_view = {}
    sales.view_mode = SalesBot.view_mode.__get__(sales)
    sales.acts_as_admin = SalesBot.acts_as_admin.__get__(sales)
    sales.has_access = SalesBot.has_access.__get__(sales)
    return sales


class ScreenTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = SalesStore(Path(self.tmp.name) / "sales.db")
        self.addCleanup(self.store.close)
        self.sales = make_sales(self.store)

    def test_stranger_sees_the_price_list(self) -> None:
        text, markup = main_screen(self.sales, 7)
        self.assertIn("Выбери тариф", text)
        self.assertTrue([a for a in actions(markup) if a.startswith("buy:")])

    def test_buyer_sees_no_buy_buttons(self) -> None:
        self.store.grant(7, "month", 30)
        text, markup = main_screen(self.sales, 7)

        self.assertIn("Подписка активна", text)
        self.assertEqual(
            [a for a in actions(markup) if a.startswith("buy:")], [],
            "оплатившему кнопки покупки не нужны",
        )
        self.assertIn("join", actions(markup), "должна быть ссылка для входа")

    def test_expired_subscription_is_back_to_the_shop(self) -> None:
        self.store.grant(7, "day", 1)
        past = datetime.now(timezone.utc) - timedelta(days=2)
        self.store.conn.execute(
            "UPDATE subscriptions SET expires_at = ? WHERE user_id = 7",
            (past.isoformat(),),
        )
        text, markup = main_screen(self.sales, 7)
        self.assertIn("Выбери тариф", text)

    def test_admin_gets_the_cabinet(self) -> None:
        text, markup = main_screen(self.sales, 1)
        self.assertIn("администратор", text)
        self.assertIn("join", actions(markup))

    def test_ads_are_offered_everywhere(self) -> None:
        self.assertIn("ads", actions(tariffs_keyboard(self.sales.tariffs, None)))
        self.assertIn("ads", actions(menu_keyboard(None)))


class AdsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = SalesStore(Path(self.tmp.name) / "sales.db")
        self.addCleanup(self.store.close)


    def test_plans_are_ad_plans(self) -> None:
        for plan in PLANS:
            self.assertTrue(is_ad_plan(plan.id), plan.id)
            self.assertIs(plan_by_id(plan.id), plan)
        self.assertFalse(is_ad_plan("month"), "подписка не реклама")

    def test_every_plan_has_a_button(self) -> None:
        self.assertEqual(
            [a for a in actions(ads_keyboard(None)) if a.startswith("adbuy:")],
            [f"adbuy:{plan.id}" for plan in PLANS],
        )

    def test_admin_places_ads_without_paying(self) -> None:
        sales = make_sales(self.store, admin=1)
        self.assertIn("a:post", actions(ads_keyboard(sales, 1)))
        self.assertNotIn("a:post", actions(ads_keyboard(sales, 7)))

    def test_order_goes_paid_review_published(self) -> None:
        ad = self.store.create_ad(7, "ad:pin", "stars", "nastya")
        self.assertEqual(self.store.ad_awaiting_text(7).id, ad.id)

        self.assertTrue(self.store.set_ad_text(ad.id, "Продаю подарки"))
        self.assertIsNone(self.store.ad_awaiting_text(7), "текст уже прислан")
        self.assertEqual([a.id for a in self.store.ads("review")], [ad.id])

        self.assertTrue(self.store.set_ad_status(ad.id, "published"))
        self.assertEqual(self.store.ads("review"), [])
        self.assertEqual(self.store.ads_count()["published"], 1)

    def test_status_changes_only_once(self) -> None:
        ad = self.store.create_ad(7, "ad:post", "ton")
        self.store.set_ad_text(ad.id, "Текст")
        self.assertTrue(self.store.set_ad_status(ad.id, "declined"))
        self.assertFalse(
            self.store.set_ad_status(ad.id, "published"),
            "закрытую заявку второй раз не трогаем",
        )


class BroadcastTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = SalesStore(Path(self.tmp.name) / "sales.db")
        self.addCleanup(self.store.close)

    def test_goes_to_everyone_who_wrote(self) -> None:
        for user_id in (7, 8, 9):
            self.store.remember(user_id)
        sales = make_sales(self.store)

        sent, failed = asyncio.run(broadcast(sales, "Привет"))

        self.assertEqual((sent, failed), (3, 0))
        self.assertEqual(sorted(chat for chat, _ in sales.bot.sent), [7, 8, 9])

    def test_blocked_user_does_not_stop_the_rest(self) -> None:
        for user_id in (7, 8, 9):
            self.store.remember(user_id)
        sales = make_sales(self.store)
        sales.bot.blocked = {8}

        sent, failed = asyncio.run(broadcast(sales, "Привет"))

        self.assertEqual((sent, failed), (2, 1))


class AdminViewTest(unittest.TestCase):
    """Хозяин смотрит на бота своими глазами, подписчика или гостя."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = SalesStore(Path(self.tmp.name) / "sales.db")
        self.addCleanup(self.store.close)
        self.sales = make_sales(self.store, admin=1)

    def test_admin_mode_is_the_default(self) -> None:
        self.assertEqual(self.sales.view_mode(1), "admin")
        self.assertTrue(self.sales.acts_as_admin(1))
        self.assertTrue(self.sales.has_access(1))

        text, markup = main_screen(self.sales, 1)
        self.assertIn("администратор", text)
        self.assertIn("view", actions(markup), "кнопка смены режима на месте")

    def test_subscriber_view_hides_the_price_list(self) -> None:
        self.sales.admin_view[1] = "user"
        text, markup = main_screen(self.sales, 1)

        self.assertIn("подписчик", text)
        self.assertTrue(self.sales.has_access(1), "доступ остаётся")
        self.assertFalse(self.sales.acts_as_admin(1), "льгот админа тут нет")
        self.assertEqual([a for a in actions(markup) if a.startswith("buy:")], [])
        self.assertIn("view:admin", actions(markup), "вернуться в админы можно")

    def test_guest_view_is_a_real_stranger(self) -> None:
        self.sales.admin_view[1] = "guest"
        text, markup = main_screen(self.sales, 1)

        self.assertIn("гость", text)
        self.assertFalse(self.sales.has_access(1), "гостю доступ закрыт")
        self.assertTrue([a for a in actions(markup) if a.startswith("buy:")])

    def test_guest_with_a_real_subscription_keeps_it(self) -> None:
        self.store.grant(1, "month", 30)
        self.sales.admin_view[1] = "guest"
        self.assertTrue(self.sales.has_access(1), "подписка настоящая")

    def test_ordinary_user_has_no_modes(self) -> None:
        self.assertEqual(self.sales.view_mode(7), "user")
        self.assertFalse(self.sales.acts_as_admin(7))


class AdDeliveryTest(unittest.TestCase):
    """Реклама уходит в личку каждому, а не в группу."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = SalesStore(Path(self.tmp.name) / "sales.db")
        self.addCleanup(self.store.close)
        for user_id in (7, 8):
            self.store.remember(user_id)
        self.sales = make_sales(self.store)
        self.sales.publish_ad = SalesBot.publish_ad.__get__(self.sales)

    def test_post_goes_to_every_user(self) -> None:
        ad = self.store.create_ad(9, "ad:post", "stars")
        self.store.set_ad_text(ad.id, "Куплю подарки")

        delivered, failed = asyncio.run(self.sales.publish_ad(self.store.ad(ad.id)))

        self.assertEqual((delivered, failed), (2, 0))
        self.assertEqual(
            sorted(chat for chat, _ in self.sales.bot.sent), [7, 8],
        )
        self.assertNotIn(
            self.sales.config.chat_id,
            [chat for chat, _ in self.sales.bot.sent],
            "в группу реклама больше не идёт",
        )
        self.assertEqual(self.sales.bot.pinned, [], "этот план без закрепа")

    def test_pin_plan_pins_in_every_chat(self) -> None:
        ad = self.store.create_ad(9, "ad:pin", "ton")
        self.store.set_ad_text(ad.id, "Куплю подарки")

        asyncio.run(self.sales.publish_ad(self.store.ad(ad.id)))

        self.assertEqual(sorted(chat for chat, _ in self.sales.bot.pinned), [7, 8])


if __name__ == "__main__":
    unittest.main()


class UsersCountTest(unittest.TestCase):
    """Сколько людей в боте: всего, новых и заходивших."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = SalesStore(Path(self.tmp.name) / "sales.db")
        self.addCleanup(self.store.close)

    def _seen_long_ago(self, user_id: int, days: int) -> None:
        moment = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        self.store.conn.execute(
            "UPDATE known_users SET first_seen = ?, last_seen = ? WHERE user_id = ?",
            (moment, moment, user_id),
        )
        self.store.conn.commit()

    def test_empty_bot(self) -> None:
        self.assertEqual(self.store.users_count(), 0)
        self.assertEqual(self.store.users_joined(24), 0)

    def test_counts_everyone_who_pressed_start(self) -> None:
        for user_id in (1, 2, 3):
            self.store.remember(user_id)
        self.assertEqual(self.store.users_count(), 3)
        self.assertEqual(self.store.users_joined(24), 3)
        self.assertEqual(self.store.users_active(24), 3)

    def test_second_start_does_not_double(self) -> None:
        self.store.remember(7, "nastya")
        self.store.remember(7, "nastya_new")
        self.assertEqual(self.store.users_count(), 1)

    def test_old_users_are_not_new(self) -> None:
        self.store.remember(1)
        self.store.remember(2)
        self._seen_long_ago(1, days=10)

        self.assertEqual(self.store.users_count(), 2, "в боте всё равно двое")
        self.assertEqual(self.store.users_joined(24), 1, "новый только один")
        self.assertEqual(self.store.users_joined(24 * 30), 2, "за месяц — оба")
        self.assertEqual(self.store.users_active(24), 1, "заходил один")
