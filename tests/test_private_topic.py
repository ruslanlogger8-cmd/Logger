"""Личная тема: её лоты уходят владельцу в личку, а не в группу."""
from __future__ import annotations

import asyncio
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from notifier import Notifier  # noqa: E402
from profiles import load_profiles, profile_from_dict  # noqa: E402


class FlagTest(unittest.TestCase):
    def test_flag_is_read(self) -> None:
        topic = profile_from_dict({"name": "Тест", "thread_id": 1, "private": True}, 0)
        self.assertTrue(topic.private)

    def test_default_is_public(self) -> None:
        self.assertFalse(profile_from_dict({"name": "Тест"}, 0).private)

    def test_vip_free_topics(self) -> None:
        """Дешёвые темы и Девочки VIP не забирает — они общие всегда."""
        profiles = load_profiles(Path(__file__).resolve().parents[1] / "profiles.json")
        free = [p.name for p in profiles if p.vip_free]
        self.assertEqual(free, ["Девочки", "# 100к – 500к", "# 50к – 100к", "# 10к – 20к"])

    def test_no_topic_goes_to_the_private_chat(self) -> None:
        """Личных тем в конфиге нет — всё уходит в группу."""
        profiles = load_profiles(Path(__file__).resolve().parents[1] / "profiles.json")
        self.assertEqual([p.name for p in profiles if p.private], [])


class RoutingTest(unittest.TestCase):
    def setUp(self) -> None:
        self.notifier = Notifier(None, "token", "-100500")
        self.sent = []

        async def capture(text, chat_id="", thread_id=None, reply_markup=None):
            self.sent.append(
                {"text": text, "chat_id": chat_id, "thread_id": thread_id,
                 "markup": reply_markup}
            )
            return True

        self.notifier.send_text = capture
        self.notifier.claim_mode = True
        self.listing = SimpleNamespace(
            title="PlushPepe #4821", slug="PlushPepe-4821",
            url="https://t.me/nft/PlushPepe-4821", price_stars=1200,
        )
        self.owner = SimpleNamespace(username="nastya")

    def _send(self, profile) -> dict:
        asyncio.run(self.notifier.send_listing(
            self.listing, self.owner, profile=profile, floor_stars=1200
        ))
        return self.sent[-1]

    def _topic(self, private: bool):
        return SimpleNamespace(
            name="15 – 20 TON", chat_id="-100777", thread_id=2956, private=private,
            vip_free=False,
        )

    def test_public_topic_goes_to_the_group(self) -> None:
        card = self._send(self._topic(False))
        self.assertEqual(card["chat_id"], "-100777")
        self.assertEqual(card["thread_id"], 2956)

    def test_private_topic_goes_to_the_owner(self) -> None:
        self.notifier.attach_private(7320978699)
        card = self._send(self._topic(True))

        self.assertEqual(card["chat_id"], "7320978699")
        self.assertIsNone(card["thread_id"], "в личке тем нет")

    def test_vip_free_topic_keeps_the_seller(self) -> None:
        """VIP занят, но 0–5 остаётся общей — карточка полная и с кнопкой."""
        self.notifier.attach_vip(SimpleNamespace(
            vip_until=lambda timezone_name: "до 10:00 МСК"
        ))
        topic = SimpleNamespace(
            name="0 – 5 TON", chat_id="-100777", thread_id=3,
            private=False, vip_free=True,
        )
        card = self._send(topic)

        self.assertIn("@nastya", card["text"])
        self.assertNotIn("ЛОГ ДЛЯ VIP", card["text"])

    def test_paid_topic_is_stripped_while_vip_is_on(self) -> None:
        self.notifier.attach_vip(SimpleNamespace(
            vip_until=lambda timezone_name: "до 10:00 МСК"
        ))
        card = self._send(self._topic(False))
        self.assertIn("ЛОГ ДЛЯ VIP", card["text"])

    def test_private_card_keeps_the_seller(self) -> None:
        """В личку идёт полная карточка: прятать продавца не от кого."""
        self.notifier.attach_private(7320978699)
        self.notifier.attach_vip(SimpleNamespace(
            vip_until=lambda timezone_name: "до 10:00 МСК"
        ))
        card = self._send(self._topic(True))

        self.assertIn("@nastya", card["text"])
        self.assertNotIn("ЛОГ ДЛЯ VIP", card["text"])

    def test_private_card_has_no_claim_button(self) -> None:
        self.notifier.attach_private(7320978699)
        card = self._send(self._topic(True))
        data = [b.get("callback_data", "") for row in card["markup"]["inline_keyboard"]
                for b in row]

        self.assertFalse([d for d in data if d.startswith("claim:")], "занимать не у кого")

    def test_public_card_still_has_claim(self) -> None:
        card = self._send(self._topic(False))
        data = [b.get("callback_data", "") for row in card["markup"]["inline_keyboard"]
                for b in row]
        self.assertIn("claim:PlushPepe-4821", data)

    def test_without_a_target_falls_back_to_the_group(self) -> None:
        """Некуда слать — лучше в группу, чем потерять лот."""
        card = self._send(self._topic(True))
        self.assertEqual(card["chat_id"], "-100777")


if __name__ == "__main__":
    unittest.main()
