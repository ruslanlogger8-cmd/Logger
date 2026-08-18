"""Копия подписок: редеплой не должен стирать оплаченный доступ."""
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

from sales.backup import HEADER, MAX_TEXT, dump, parse  # noqa: E402
from sales.store import SalesStore  # noqa: E402


class TextTest(unittest.TestCase):
    def test_round_trip(self) -> None:
        data = {"subs": [{"u": 7, "e": None, "t": "manual", "n": "nastya"}],
                "vips": [], "users": []}
        self.assertEqual(parse(dump(data))["subs"], data["subs"])

    def test_header_is_there(self) -> None:
        self.assertIn(HEADER, dump({"subs": [], "vips": [], "users": []}))

    def test_foreign_text_is_ignored(self) -> None:
        self.assertIsNone(parse("Привет, как дела"))
        self.assertIsNone(parse(""))
        self.assertIsNone(parse(f"{HEADER}\nне json"))

    def test_long_list_is_trimmed_to_fit(self) -> None:
        """В сообщение влезает не всё — подписки уходят последними."""
        data = {
            "subs": [{"u": i, "e": None, "t": "manual", "n": f"user{i}"}
                     for i in range(200)],
            "vips": [{"u": 1, "e": None, "s": "admin", "n": "vip"}],
            "users": [{"u": i, "n": f"user{i}", "m": "Имя"} for i in range(200)],
        }
        text = dump(data)
        self.assertLessEqual(len(text), MAX_TEXT + 100)

        restored = parse(text)
        self.assertEqual(restored["users"], [], "ники знакомых жертвуем первыми")
        self.assertTrue(restored["subs"], "подписки остаются")


class StoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.old = SalesStore(Path(self.tmp.name) / "old.db")
        self.new = SalesStore(Path(self.tmp.name) / "new.db")

    def tearDown(self) -> None:
        self.old.close()
        self.new.close()
        self.tmp.cleanup()

    def _move(self) -> tuple[int, int]:
        return self.new.import_rows(parse(dump(self.old.export_rows())))

    def test_subscription_survives(self) -> None:
        self.old.grant(7, "month", days=30, username="nastya")

        self.assertEqual(self._move(), (1, 0))
        moved = self.new.get(7)
        self.assertEqual(moved.username, "nastya")
        self.assertEqual(moved.tariff, "month")
        self.assertEqual(moved.left_label(), "30 дн.")

    def test_forever_survives(self) -> None:
        self.old.grant(7, "forever", days=0)
        self._move()
        self.assertTrue(self.new.get(7).forever)

    def test_vip_survives(self) -> None:
        self.old.grant_vip(7, 5, "nastya", "stars")

        self.assertEqual(self._move(), (0, 1))
        self.assertTrue(self.new.is_vip(7))
        self.assertEqual(self.new.get_vip(7).source, "stars")

    def test_known_users_survive(self) -> None:
        self.old.remember(7, "nastya", "Настя")
        self.old.grant(7, "month", days=1)
        self._move()
        self.assertEqual(self.new.known_user(7).label(), "@nastya")

    def test_expired_is_not_restored(self) -> None:
        self.old.grant(7, "month", days=1)
        data = self.old.export_rows()
        past = datetime.now(timezone.utc) - timedelta(days=1)
        data["subs"][0]["e"] = past.isoformat()

        self.assertEqual(self.new.import_rows(data), (0, 0))
        self.assertIsNone(self.new.get(7))

    def test_live_record_is_not_overwritten(self) -> None:
        """У живой записи срок точнее, чем в копии."""
        self.old.grant(7, "month", days=1)
        self.new.grant(7, "forever", days=0)

        self.assertEqual(self._move(), (0, 0))
        self.assertTrue(self.new.get(7).forever)

    def test_garbage_is_skipped(self) -> None:
        broken = {"subs": [{"u": "нет", "e": None}, {"e": None}], "vips": [{}]}
        self.assertEqual(self.new.import_rows(broken), (0, 0))

    def test_empty_base_is_visible(self) -> None:
        self.assertFalse(self.new.has_subscribers())
        self.new.grant(7, "month", days=1)
        self.assertTrue(self.new.has_subscribers())


class BotTest(unittest.TestCase):
    """Бот кладёт копию в закреплённое сообщение и читает её оттуда."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SalesStore(Path(self.tmp.name) / "sales.db")
        self.pinned = None
        self.sent = []

        outer = self

        class FakeBot:
            async def send_message(self, chat_id, text, **fields):
                outer.sent.append((chat_id, text))
                return SimpleNamespace(message_id=len(outer.sent))

            async def pin_chat_message(self, chat_id, message_id, **fields):
                outer.pinned = outer.sent[message_id - 1][1]

            async def get_chat(self, chat_id):
                if outer.pinned is None:
                    return SimpleNamespace(pinned_message=None)
                return SimpleNamespace(
                    pinned_message=SimpleNamespace(text=outer.pinned)
                )

        class FakeSales(SimpleNamespace):
            @property
            def backup_chat(self):
                from sales.bot import SalesBot

                return SalesBot.backup_chat.fget(self)

        self.sales = FakeSales(
            store=self.store,
            bot=FakeBot(),
            last_backup="",
            config=SimpleNamespace(backup_chat_id="", admin_ids=[555]),
            notify_admins=lambda text: None,
        )

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def _call(self, name: str, *args, **kwargs):
        from sales.bot import SalesBot

        return asyncio.run(getattr(SalesBot, name)(self.sales, *args, **kwargs))

    def _chat(self):
        return self.sales.backup_chat

    def test_backup_goes_to_the_first_admin(self) -> None:
        self.assertEqual(self._chat(), 555)

    def test_explicit_chat_wins(self) -> None:
        self.sales.config.backup_chat_id = "-100777"
        self.assertEqual(self._chat(), "-100777")

    def test_nothing_to_save(self) -> None:
        self.assertFalse(self._call("save_backup"))
        self.assertEqual(self.sent, [])

    def test_saved_and_pinned(self) -> None:
        self.store.grant(7, "month", days=30, username="nastya")

        self.assertTrue(self._call("save_backup"))
        self.assertEqual(self.sent[0][0], 555)
        self.assertIn(HEADER, self.pinned)

    def test_same_data_is_not_sent_twice(self) -> None:
        self.store.grant(7, "month", days=30)
        self._call("save_backup")
        self.assertFalse(self._call("save_backup"), "второй раз то же самое")
        self.assertEqual(len(self.sent), 1)

    def test_force_sends_anyway(self) -> None:
        self.store.grant(7, "month", days=30)
        self._call("save_backup")
        self.assertTrue(self._call("save_backup", force=True))

    def test_restore_into_an_empty_base(self) -> None:
        self.store.grant(7, "month", days=30, username="nastya")
        self.store.grant_vip(7, 3, "nastya", "stars")
        self._call("save_backup")

        # Редеплой: база новая, закреплённое сообщение осталось
        self.store.conn.execute("DELETE FROM subscriptions")
        self.store.conn.execute("DELETE FROM vip")
        self.store.conn.commit()

        self.assertEqual(self._call("load_backup"), (1, 1))
        self.assertEqual(self.store.get(7).username, "nastya")
        self.assertTrue(self.store.is_vip(7))

    def test_live_base_is_left_alone(self) -> None:
        self.store.grant(7, "month", days=30)
        self._call("save_backup")
        self.assertEqual(self._call("load_backup"), (0, 0), "база не пустая")

    def test_no_pinned_message(self) -> None:
        self.assertEqual(self._call("load_backup"), (0, 0))

    def test_broken_telegram_does_not_crash(self) -> None:
        class Broken:
            async def send_message(self, *args, **fields):
                raise RuntimeError("нет связи")

            async def get_chat(self, chat_id):
                raise RuntimeError("нет связи")

        self.sales.bot = Broken()
        self.store.grant(7, "month", days=30)

        self.assertFalse(self._call("save_backup"))
        self.assertEqual(self._call("load_backup"), (0, 0))


if __name__ == "__main__":
    unittest.main()
