"""Кто может занять лот: подписчик, админ и любой участник группы логгера."""
from __future__ import annotations

import asyncio
import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sales.bot import SalesBot  # noqa: E402

GROUP = "-1003996152294"


class FakeBot:
    """get_chat_member: словарь статусов, либо ошибка сети."""

    def __init__(self, members: dict[int, str], fail: bool = False) -> None:
        self.members = members
        self.fail = fail

    async def get_chat_member(self, chat_id, user_id):
        if self.fail:
            raise RuntimeError("Telegram недоступен")
        status = self.members.get(user_id, "left")
        return SimpleNamespace(status=status, is_member=status == "restricted")


def make_sales(members: dict[int, str], fail: bool = False, access: bool = False):
    sales = SimpleNamespace(
        bot=FakeBot(members, fail),
        claim_chats={GROUP},
        has_access=lambda user_id: access,
    )
    sales.is_chat_member = SalesBot.is_chat_member.__get__(sales)
    sales.can_claim = SalesBot.can_claim.__get__(sales)
    return sales


class ClaimAccessTest(unittest.TestCase):
    def test_member_claims_without_subscription(self) -> None:
        sales = make_sales({7: "member"})
        self.assertTrue(asyncio.run(sales.can_claim(7, GROUP)))

    def test_admin_of_the_group_claims(self) -> None:
        sales = make_sales({7: "administrator"})
        self.assertTrue(asyncio.run(sales.can_claim(7, GROUP)))

    def test_restricted_but_still_in_the_group(self) -> None:
        sales = make_sales({7: "restricted"})
        self.assertTrue(asyncio.run(sales.can_claim(7, GROUP)))

    def test_left_the_group_and_no_subscription(self) -> None:
        sales = make_sales({7: "left"})
        self.assertFalse(asyncio.run(sales.can_claim(7, GROUP)))

    def test_subscriber_claims_from_any_chat(self) -> None:
        sales = make_sales({}, access=True)
        self.assertTrue(asyncio.run(sales.can_claim(7, "-100999")))

    def test_stranger_chat_needs_subscription(self) -> None:
        """Карточку переслали в чужой чат — там по-прежнему нужна подписка."""
        sales = make_sales({7: "member"})
        self.assertFalse(asyncio.run(sales.can_claim(7, "-100999")))

    def test_telegram_down_does_not_block_the_group(self) -> None:
        sales = make_sales({}, fail=True)
        self.assertTrue(asyncio.run(sales.can_claim(7, GROUP)))


class ClaimChatsTest(unittest.TestCase):
    def test_profiles_add_their_chats(self) -> None:
        from profiles import Profile

        sales = SimpleNamespace(vip_free_topics=set(), claim_chats={"-100111"})
        SalesBot.attach_profiles(
            sales,
            [
                Profile(name="1 – 20 TON", chat_id=GROUP),
                Profile(name="Зеркало", chat_id="", mirror=(("-100222", 5),)),
            ],
        )
        self.assertEqual(sales.claim_chats, {"-100111", GROUP, "-100222"})


if __name__ == "__main__":
    unittest.main()
