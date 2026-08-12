"""Хранилище: один NFT рассылается один раз, база живёт на томе."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import _db_path  # noqa: E402
from storage import Storage  # noqa: E402


class HitsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.storage = Storage(Path(self.tmp.name) / "hits.db")

    def tearDown(self) -> None:
        self.storage.close()
        self.tmp.cleanup()

    def test_slug_is_delivered_once(self) -> None:
        self.assertFalse(self.storage.slug_delivered("Gift-1"))

        self.storage.save_hit("Gift-1", "Чёрный фон")
        self.assertTrue(self.storage.slug_delivered("Gift-1"))
        self.assertFalse(self.storage.slug_delivered("Gift-2"))

    def test_counts(self) -> None:
        self.storage.save_hit("Gift-1", "Чёрный фон")
        self.storage.save_hit("Gift-1", "Чёрный фон")  # повтор не считается
        self.storage.save_hit("Gift-2", "Девочки")

        seen, sent = self.storage.listing_counts()
        self.assertEqual((seen, sent), (0, 2))


class DbPathTest(unittest.TestCase):
    """История лотов должна лежать на томе, иначе редеплой сотрёт её."""

    def test_volume_wins_over_db_path(self) -> None:
        env = {"DB_PATH": "/data/gifts.db", "RAILWAY_VOLUME_MOUNT_PATH": "/mnt/disk"}
        with mock.patch.dict(os.environ, env, clear=False):
            self.assertEqual(_db_path(), Path("/mnt/disk/gifts.db"))

    def test_db_path_on_the_volume_is_kept(self) -> None:
        env = {"DB_PATH": "/mnt/disk/my.db", "RAILWAY_VOLUME_MOUNT_PATH": "/mnt/disk"}
        with mock.patch.dict(os.environ, env, clear=False):
            self.assertEqual(_db_path(), Path("/mnt/disk/my.db"))

    def test_without_volume(self) -> None:
        env = {"DB_PATH": "/data/gifts.db"}
        with mock.patch.dict(os.environ, env, clear=False):
            os.environ.pop("RAILWAY_VOLUME_MOUNT_PATH", None)
            self.assertEqual(_db_path(), Path("/data/gifts.db"))


if __name__ == "__main__":
    unittest.main()
