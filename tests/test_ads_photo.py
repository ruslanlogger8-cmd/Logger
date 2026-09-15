"""Реклама с картинкой: фото и текст уходят одним постом."""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sales.bot import broadcast  # noqa: E402
from sales.store import SalesStore  # noqa: E402


class FakeBot:
    def __init__(self) -> None:
        self.photos = []
        self.texts = []

    async def send_photo(self, user_id, photo_id, caption="", **kw):
        self.photos.append((user_id, photo_id, caption))
        return type("Msg", (), {"message_id": 1})()

    async def send_message(self, user_id, text, **kw):
        self.texts.append((user_id, text))
        return type("Msg", (), {"message_id": 1})()

    async def pin_chat_message(self, *a, **kw):
        return True


class FakeSales:
    def __init__(self, store: SalesStore) -> None:
        self.store = store
        self.bot = FakeBot()


class AdPhotoTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = SalesStore(Path(self.tmp.name) / "sales.db")
        self.addCleanup(self.store.close)
        self.store.remember(7, "vasya", "Вася")
        self.sales = FakeSales(self.store)

    def test_photo_goes_with_the_text_as_a_caption(self) -> None:
        sent, failed = asyncio.run(
            broadcast(self.sales, "купи слона", photo_id="photo-1")
        )

        self.assertEqual((sent, failed), (1, 0))
        self.assertEqual(self.sales.bot.photos, [(7, "photo-1", "купи слона")])
        self.assertFalse(self.sales.bot.texts, "вторым сообщением текст не шлём")

    def test_without_a_photo_it_is_still_a_message(self) -> None:
        asyncio.run(broadcast(self.sales, "просто текст"))

        self.assertEqual(self.sales.bot.texts, [(7, "просто текст")])
        self.assertFalse(self.sales.bot.photos)

    def test_ad_keeps_the_photo(self) -> None:
        ad = self.store.create_ad(7, "ad:post", "stars", "vasya")
        self.store.set_ad_text(ad.id, "текст", "photo-9")

        saved = self.store.ad(ad.id)
        self.assertEqual(saved.photo_id, "photo-9")
        self.assertEqual(saved.status, "review")


if __name__ == "__main__":
    unittest.main()
