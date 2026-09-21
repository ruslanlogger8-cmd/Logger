"""Один и тот же подарок не повторяется в теме — даже без флага у темы."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dataclasses import replace  # noqa: E402

from market_watcher import MarketWatcher, _to_listing  # noqa: E402
from profiles import load_profiles  # noqa: E402
from storage import Storage  # noqa: E402
from test_market import FakeOwnerChecker, make_config, raw_gift  # noqa: E402
from test_profiles import RecordingNotifier  # noqa: E402


class GiftRepeatTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "stars.db"
        self.storage = Storage(self.db)
        self.addCleanup(self.storage.close)
        self.notifier = RecordingNotifier()

    def _watcher(self, raw_profiles: str) -> MarketWatcher:
        profiles = load_profiles(Path("/nonexistent.json"), raw_profiles)
        return MarketWatcher(
            None, make_config(self.db), self.storage, self.notifier,
            FakeOwnerChecker({1: (2, 1), 2: (2, 1), 3: (2, 1)}),
            None, profiles,
        )

    def _send(self, watcher, slug: str, owner: int, title: str = "Plush Pepe"):
        """Один и тот же подарок — это одинаковое название при разных слагах."""
        listing = replace(_to_listing(raw_gift(slug, 900, owner), 1), title=title)
        watcher._lots_by_owner.clear()
        asyncio.run(watcher._handle_profiles(listing))
        return [name for name, _ in self.notifier.sent]

    def test_same_gift_is_not_repeated_in_one_topic(self) -> None:
        watcher = self._watcher(json.dumps([{"name": "Все"}]))

        self._send(watcher, "PlushPepe-1", 1)
        sent = self._send(watcher, "PlushPepe-2", 2)

        self.assertEqual(sent, ["Все"], "второй такой же подарок не идёт")

    def test_another_topic_still_takes_it(self) -> None:
        """Соседней теме тот же подарок не мешает — там его ещё не видели."""
        watcher = self._watcher(json.dumps([
            {"name": "Дешёвые", "max_price": 1000},
            {"name": "Все"},
        ]))

        first = self._send(watcher, "PlushPepe-1", 1)
        self.assertEqual(first, ["Дешёвые"])

        # Первая тема этот подарок уже показывала — забираем во вторую
        self.storage.conn.execute("DELETE FROM listings")
        self.storage.conn.commit()
        watcher._shown_owners.clear()
        watcher._shown_nicks.clear()
        sent = self._send(watcher, "PlushPepe-2", 2)
        self.assertEqual(sent, ["Дешёвые", "Все"])

    def test_gift_never_comes_back(self) -> None:
        """По умолчанию повтор не вернётся и через сутки — подарок один раз."""
        watcher = self._watcher(json.dumps([{"name": "Все"}]))
        self._send(watcher, "PlushPepe-1", 1)

        # Отматываем историю на неделю назад — правило всё равно держит
        self.storage.conn.execute(
            "UPDATE lot_signals SET created_at = '2020-01-01T00:00:00+00:00'"
        )
        self.storage.conn.commit()
        sent = self._send(watcher, "PlushPepe-9", 9)

        self.assertEqual(sent, ["Все"], "тот же подарок больше не приходит")

    def test_hours_setting_lets_it_return(self) -> None:
        """GIFT_REPEAT_HOURS возвращает повторы, когда поток станет узким."""
        from dataclasses import replace as replace_config

        watcher = self._watcher(json.dumps([{"name": "Все"}]))
        watcher.config = replace_config(watcher.config, gift_repeat_hours=6)
        self._send(watcher, "PlushPepe-1", 1)

        self.storage.conn.execute(
            "UPDATE lot_signals SET created_at = '2020-01-01T00:00:00+00:00'"
        )
        self.storage.conn.commit()
        sent = self._send(watcher, "PlushPepe-9", 9)

        self.assertEqual(sent, ["Все", "Все"], "через шесть часов уже можно")

    def test_other_gift_goes_out_as_usual(self) -> None:
        watcher = self._watcher(json.dumps([{"name": "Все"}]))

        self._send(watcher, "PlushPepe-1", 1)
        self._send(watcher, "Other-1", 3, title="Другой подарок")

        self.assertEqual(len(self.notifier.sent), 2, "другой подарок идёт")


if __name__ == "__main__":
    unittest.main()
