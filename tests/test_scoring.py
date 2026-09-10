"""Оценка шансов: считается по отметкам, молчит пока данных мало."""
from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scoring import MIN_TOTAL, Scorer  # noqa: E402


def signals(**fields) -> dict:
    base = {
        "profile": "5 – 10 TON", "price_stars": 900, "floor_stars": 1000,
        "level": 1, "gifts": 1, "on_sale": 1, "seen_days": 0,
        "is_premium": 0, "rarity": 5, "hour": 12,
    }
    base.update(fields)
    return base


def dataset(sold_level_zero: int, failed_level_one: int) -> tuple[dict, dict]:
    outcomes, rows = {}, {}
    for index in range(sold_level_zero):
        slug = f"A-{index}"
        outcomes[slug], rows[slug] = "sold", signals(level=0)
    for index in range(failed_level_one):
        slug = f"B-{index}"
        outcomes[slug], rows[slug] = "no", signals(level=1)
    return outcomes, rows


class ReadinessTest(unittest.TestCase):
    def test_silent_until_enough_marks(self) -> None:
        scorer = Scorer.build(*dataset(3, 3))
        self.assertFalse(scorer.ready)
        self.assertIsNone(scorer.score(signals()))
        self.assertEqual(scorer.explain(signals()), "")

    def test_ready_after_enough_marks(self) -> None:
        scorer = Scorer.build(*dataset(MIN_TOTAL // 2, MIN_TOTAL // 2))
        self.assertTrue(scorer.ready)
        self.assertEqual(scorer.total, MIN_TOTAL)
        self.assertAlmostEqual(scorer.base, 0.5)

    def test_lot_without_signals_is_ignored(self) -> None:
        outcomes, rows = dataset(10, 10)
        outcomes["нет-признаков"] = "sold"
        self.assertEqual(Scorer.build(outcomes, rows).total, 20)


class ScoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.scorer = Scorer.build(*dataset(12, 12))

    def test_good_signals_score_higher(self) -> None:
        good = self.scorer.score(signals(level=0))
        bad = self.scorer.score(signals(level=1))
        self.assertGreater(good, bad)

    def test_smoothing_keeps_it_off_the_extremes(self) -> None:
        """12 из 12 — это ещё не 100%: на таком объёме крайностей не бывает."""
        self.assertLess(self.scorer.score(signals(level=0)), 1.0)
        self.assertGreater(self.scorer.score(signals(level=1)), 0.0)

    def test_unknown_signals_fall_back_to_base(self) -> None:
        score = self.scorer.score({"level": 7, "gifts": None, "hour": None})
        self.assertAlmostEqual(score, self.scorer.base)

    def test_difference_is_visible_not_diluted(self) -> None:
        """Признак, по которому продали все, должен заметно двигать оценку."""
        good = self.scorer.score(signals(level=0))
        bad = self.scorer.score(signals(level=1))
        self.assertGreater(good - bad, 0.2, "иначе оценка бесполезна")

    def test_explain_names_the_loudest_group(self) -> None:
        note = self.scorer.explain(signals(level=0))
        self.assertIn("уровень 0", note)
        self.assertIn("12 из 12", note)


class LoadTest(unittest.TestCase):
    """Оценка собирается по той же базе, что уже открыта у логгера."""

    def test_no_outcomes_no_scorer(self) -> None:
        import tempfile
        from pathlib import Path

        from scoring import load_scorer
        from storage import Storage

        with tempfile.TemporaryDirectory() as tmp:
            storage = Storage(Path(tmp) / "empty.db")
            try:
                self.assertEqual(storage.outcomes(), {}, "таблицы ещё нет")
                self.assertFalse(load_scorer(storage).ready)
            finally:
                storage.close()

    def test_reads_marks_left_by_the_claim_bot(self) -> None:
        import tempfile
        from pathlib import Path

        from sales.claims import ClaimStore
        from scoring import load_scorer
        from storage import Storage

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "shared.db"
            claims = ClaimStore(path)
            claims.mark_outcome("Gift-1", 1, "sold")
            claims.close()

            storage = Storage(path)
            try:
                self.assertEqual(storage.outcomes(), {"Gift-1": "sold"})
                # Признаков нет — считать нечего, но и падать не должно
                self.assertFalse(load_scorer(storage).ready)
            finally:
                storage.close()


class PriorityTest(unittest.TestCase):
    """Пока отметок мало, новичок идёт раньше опытного — но не вместо него."""

    def setUp(self) -> None:
        self.scorer = Scorer()

    def test_new_account_goes_first(self) -> None:
        fresh = self.scorer.priority(signals(account_year=2025.5))
        old = self.scorer.priority(signals(account_year=2019.0))
        self.assertGreater(fresh, old)

    def test_newbie_signals_add_up(self) -> None:
        newbie = self.scorer.priority(signals(
            account_year=2025.5, gifts=1, on_sale=1, level=0, seen_days=0,
        ))
        veteran = self.scorer.priority(signals(
            account_year=2018.0, gifts=40, on_sale=9, level=7, seen_days=30,
        ))
        self.assertGreater(newbie, veteran)
        self.assertLessEqual(newbie, 1.0)
        self.assertGreaterEqual(veteran, 0.0)

    def test_unknown_signals_are_neutral(self) -> None:
        self.assertAlmostEqual(self.scorer.priority({}), 0.5 + 0.1 + 0.1 + 0.1)

    def test_priority_works_without_marks(self) -> None:
        """Оценки ещё нет, а порядок уже нужен."""
        self.assertFalse(self.scorer.ready)
        self.assertIsNone(self.scorer.score(signals()))
        self.assertGreater(self.scorer.priority(signals()), 0)


class QueueOrderTest(unittest.TestCase):
    """Карточка с лучшим шансом уходит первой."""

    def _queue(self):
        from dispatcher import SendQueue

        return SendQueue(notifier=None, batch=5, interval=0)

    def _listing(self, slug: str, chance, seen_at: float = 0.0):
        from types import SimpleNamespace

        return SimpleNamespace(slug=slug, sale_chance=chance, seen_at=seen_at)

    def test_oldest_find_goes_first(self) -> None:
        """Порядок — по дате находки: шанс сделки очередь больше не решает."""
        queue = self._queue()
        for slug, chance, seen in (
            ("second", 0.2, 200.0), ("first", 0.8, 100.0), ("third", 0.5, 300.0)
        ):
            queue.enqueue(self._listing(slug, chance, seen), None, None, None, None)

        order = [card[0].slug for card in queue.take()]
        self.assertEqual(order, ["first", "second", "third"])

    def test_online_seller_still_wins(self) -> None:
        from types import SimpleNamespace

        queue = self._queue()
        queue.enqueue(self._listing("strong", 0.9), None, None, None, None)
        queue.enqueue(
            self._listing("online", 0.1), SimpleNamespace(seen_days=0),
            None, None, None,
        )

        order = [card[0].slug for card in queue.take()]
        self.assertEqual(order, ["online", "strong"], "в сети важнее оценки")

    def test_unscored_cards_keep_working(self) -> None:
        queue = self._queue()
        queue.enqueue(self._listing("a", None), None, None, None, None)
        queue.enqueue(self._listing("b", None), None, None, None, None)
        self.assertEqual(len(queue.take()), 2)


if __name__ == "__main__":
    unittest.main()
