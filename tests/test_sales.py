"""Тесты продажи доступа: тарифы, подписки, заказы, приём TON."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sales.store import SalesStore  # noqa: E402
from sales.tariffs import custom_tariff, find_tariff, load_tariffs  # noqa: E402
from sales.ton import parse_payments  # noqa: E402


class TariffTest(unittest.TestCase):
    def test_repo_tariffs(self) -> None:
        tariffs = load_tariffs(Path(__file__).resolve().parents[1] / "tariffs.json")
        self.assertEqual([t.id for t in tariffs], ["day", "month", "forever"])

        day = find_tariff(tariffs, "day")
        self.assertEqual(day.price_label(), "100 ⭐ / 1 TON")

        month = find_tariff(tariffs, "month")
        self.assertEqual(month.period, "1 месяц")
        self.assertEqual(month.price_label(), "300 ⭐ / 3 TON")

        forever = find_tariff(tariffs, "forever")
        self.assertTrue(forever.forever)
        self.assertEqual(forever.period, "навсегда")

    def test_broken_json_falls_back(self) -> None:
        tariffs = load_tariffs(Path("/nonexistent.json"), "{битый")
        self.assertTrue(tariffs)

    def test_price_label_skips_missing_methods(self) -> None:
        tariffs = load_tariffs(
            Path("/nonexistent.json"),
            json.dumps([{"id": "s", "name": "Только звёзды", "days": 1, "stars": 100}]),
        )
        self.assertEqual(tariffs[0].price_label(), "100 ⭐")


class CustomTariffTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tariffs = load_tariffs(Path(__file__).resolve().parents[1] / "tariffs.json")

    def test_price_scales_with_days(self) -> None:
        one = custom_tariff(1, self.tariffs)
        three = custom_tariff(3, self.tariffs)
        self.assertEqual(one.stars, 100)
        self.assertEqual(three.stars, 300)
        self.assertEqual(three.days, 3)
        self.assertEqual(three.name, "3 дн.")

    def test_never_costs_more_than_forever(self) -> None:
        forever = find_tariff(self.tariffs, "forever")
        long_one = custom_tariff(365, self.tariffs)
        self.assertEqual(long_one.stars, forever.stars)
        self.assertEqual(long_one.ton, forever.ton)

    def test_rejects_bad_input(self) -> None:
        self.assertIsNone(custom_tariff(0, self.tariffs))
        self.assertIsNone(custom_tariff(-5, self.tariffs))
        self.assertIsNone(custom_tariff(999, self.tariffs))


class SubscriptionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SalesStore(Path(self.tmp.name) / "sales.db")

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def test_grant_and_expiry(self) -> None:
        sub = self.store.grant(1, "week", 7)
        self.assertTrue(sub.active())
        self.assertFalse(sub.forever)
        self.assertIn("дн.", sub.left_label())

    def test_renewal_adds_to_the_tail(self) -> None:
        first = self.store.grant(1, "week", 7)
        second = self.store.grant(1, "week", 7)
        # Второй раз продлевает от конца первого, а не от сегодня
        self.assertGreater(second.expires_at, first.expires_at)
        self.assertAlmostEqual(
            (second.expires_at - first.expires_at).days, 7, delta=1
        )

    def test_forever_is_not_shortened(self) -> None:
        self.store.grant(1, "forever", 0)
        again = self.store.grant(1, "week", 7)
        self.assertTrue(again.forever)

    def test_expired_are_listed_once(self) -> None:
        self.store.grant(2, "week", 7)
        past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        self.store.conn.execute(
            "UPDATE subscriptions SET expires_at = ? WHERE user_id = 2", (past,)
        )
        self.store.conn.commit()

        self.assertEqual([s.user_id for s in self.store.expired_subscriptions()], [2])
        self.store.mark_kicked(2)
        self.assertEqual(self.store.expired_subscriptions(), [])

    def test_expiring_soon_is_warned_once(self) -> None:
        self.store.grant(3, "week", 1)
        self.assertEqual([s.user_id for s in self.store.expiring_soon(48)], [3])
        self.store.mark_warned(3)
        self.assertEqual(self.store.expiring_soon(48), [])

    def test_revoke(self) -> None:
        self.store.grant(4, "week", 7)
        self.assertTrue(self.store.revoke(4))
        self.assertIsNone(self.store.get(4))


class OrderTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SalesStore(Path(self.tmp.name) / "sales.db")

    def tearDown(self) -> None:
        self.store.close()
        self.tmp.cleanup()

    def test_order_is_paid_once(self) -> None:
        order = self.store.create_order(1, "month", "ton", 5)
        self.assertTrue(self.store.mark_paid(order.code))
        self.assertFalse(self.store.mark_paid(order.code), "повторная оплата не должна пройти")

    def test_pending_orders_and_expiry(self) -> None:
        order = self.store.create_order(1, "month", "ton", 5)
        self.assertEqual([o.code for o in self.store.pending_orders("ton")], [order.code])

        old = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
        self.store.conn.execute(
            "UPDATE orders SET created_at = ? WHERE code = ?", (old, order.code)
        )
        self.store.conn.commit()

        self.assertEqual(self.store.pending_orders("ton"), [])
        self.assertEqual(self.store.expire_orders(), 1)

    def test_revenue_by_method(self) -> None:
        first = self.store.create_order(1, "month", "ton", 5)
        second = self.store.create_order(2, "week", "stars", 500)
        self.store.mark_paid(first.code)
        self.store.mark_paid(second.code)

        self.assertEqual(self.store.revenue(), {"ton": 5.0, "stars": 500.0})

    def test_codes_are_unique(self) -> None:
        codes = {self.store.create_order(1, "week", "ton", 2).code for _ in range(20)}
        self.assertEqual(len(codes), 20)


class TonParsingTest(unittest.TestCase):
    def test_toncenter_format(self) -> None:
        body = {
            "ok": True,
            "result": [
                {
                    "in_msg": {
                        "value": "5000000000",
                        "message": "L1A2B3",
                        "source": "EQabc",
                    }
                },
                {"in_msg": {"value": "0", "message": "пусто"}},  # исходящая
            ],
        }
        payments = parse_payments(body)
        self.assertEqual(len(payments), 1)
        self.assertEqual(payments[0].comment, "L1A2B3")
        self.assertAlmostEqual(payments[0].amount_ton, 5.0)
        self.assertEqual(payments[0].source, "EQabc")

    def test_tonapi_format(self) -> None:
        body = {
            "result": {
                "transactions": [
                    {
                        "in_msg": {
                            "value": 2500000000,
                            "decoded_body": {"text": "LDEADBE"},
                            "source": {"address": "0:abc"},
                        }
                    }
                ]
            }
        }
        payments = parse_payments(body)
        self.assertEqual(payments[0].comment, "LDEADBE")
        self.assertAlmostEqual(payments[0].amount_ton, 2.5)
        self.assertEqual(payments[0].source, "0:abc")

    def test_garbage_does_not_crash(self) -> None:
        self.assertEqual(parse_payments(None), [])
        self.assertEqual(parse_payments({"result": "странно"}), [])
        self.assertEqual(parse_payments({"result": [{"in_msg": {}}]}), [])


if __name__ == "__main__":
    unittest.main()
