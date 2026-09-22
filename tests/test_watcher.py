"""Тесты слежки на фейковом клиенте (без сети)."""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import Config  # noqa: E402
from gift_parser import Gift  # noqa: E402
from owner_filter import OwnerProfile  # noqa: E402
from storage import Storage  # noqa: E402
from watcher import GiftWatcher  # noqa: E402


def make_gift(collection: str, num: int, backdrop: str, owner: str = "somebody") -> Gift:
    return Gift(
        collection=collection, num=num, title=f"{collection} #{num}",
        model="Model", model_rarity="1%", backdrop=backdrop, backdrop_rarity="2%",
        symbol="Sym", symbol_rarity="3%", owner=owner.title(), owner_username=owner,
        quantity="", url=f"https://t.me/nft/{collection}-{num}",
    )


class FakeClient:
    """{номер: 'Фон'} или {номер: ('Фон', 'owner_username')}."""

    def __init__(self, backdrops: dict[int, str | tuple[str, str]]) -> None:
        self.backdrops = backdrops
        self.calls = 0

    async def fetch_gift(self, collection: str, num: int) -> Gift | None:
        self.calls += 1
        entry = self.backdrops.get(num)
        if entry is None:
            return None
        if isinstance(entry, tuple):
            return make_gift(collection, num, entry[0], entry[1])
        return make_gift(collection, num, entry)


class FakeNotifier:
    def __init__(self) -> None:
        self.sent: list[Gift] = []

    async def send_gift(self, gift: Gift, matched: bool, owner=None) -> None:
        self.sent.append(gift)


class FakeOwnerChecker:
    """Профили владельцев: username -> (кол-во NFT, уровень)."""

    def __init__(self, profiles: dict[str, tuple[int, int]]) -> None:
        self.profiles = profiles

    async def profile(self, username: str):
        data = self.profiles.get(username)
        if data is None:
            return None
        return OwnerProfile(username=username, nft_gifts=data[0], level=data[1])


def make_config(db_path: Path, owner_filter: bool = False) -> Config:
    return Config(
        bot_token="t", chat_id="1", collections=["PlushPepe"],
        backdrop_keywords=["black"], notify_all=False, poll_interval=0,
        request_delay=0, concurrency=2, gap_tolerance=3, db_path=db_path,
        owner_filter=owner_filter, strict_owner=True, owner_gifts_range=(1, 3), owner_level_range=(0, 1),
        claim_mode=False, claim_limit=3, claim_window=300, sales_mode=False, sales_bot_token="", tariffs_json="", invite_chat_id="1",
        admin_ids=[], backup_chat_id="", private_chat_id="", service_chat_id="", ton_wallet="", ton_api_url="", ton_api_key="",
        api_id=0, api_hash="", session_name="test", session_string="", session_strings=[],
        profiles_json="", emoji_json="", brand="", button_text="Занять лот", timezone="UTC", silent=True, offer_discount=10, button_style="", startup_delay=0, stats_interval=0, diagnose=0, min_floor_stars=0, min_floor_ton=0, stars_per_ton=200, market_mode=False, market_backdrop_keywords=["black"], market_min_price=0, market_max_price=3000, market_interval=0, market_round_minutes=0, gift_repeat_hours=0, send_batch=5, send_interval=0,
        market_request_delay=0, upgrades_mode=True, only_stars=True, owner_lookup_limit=40, heartbeat_minutes=0, stale_days=3,
    )


class WatcherTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.storage = Storage(Path(self.tmp.name) / "test.db")
        self.config = make_config(Path(self.tmp.name) / "test.db")

    def tearDown(self) -> None:
        self.storage.close()
        self.tmp.cleanup()

    def test_bootstrap_finds_last_num(self) -> None:
        client = FakeClient({n: "Ivory" for n in range(1, 138)})
        watcher = GiftWatcher(self.config, client, self.storage, FakeNotifier())
        asyncio.run(watcher._bootstrap("PlushPepe"))
        self.assertEqual(self.storage.get_cursor("PlushPepe"), 137)

    def test_empty_collection(self) -> None:
        watcher = GiftWatcher(self.config, FakeClient({}), self.storage, FakeNotifier())
        asyncio.run(watcher._bootstrap("PlushPepe"))
        self.assertEqual(self.storage.get_cursor("PlushPepe"), 0)

    def test_notifies_only_black(self) -> None:
        client = FakeClient({1: "Ivory", 2: "Onyx Black", 3: "Mint"})
        notifier = FakeNotifier()
        watcher = GiftWatcher(self.config, client, self.storage, notifier)
        self.storage.set_cursor("PlushPepe", 0)
        found = asyncio.run(watcher._poll_collection("PlushPepe"))

        self.assertEqual(found, 3)
        self.assertEqual(self.storage.get_cursor("PlushPepe"), 3)
        self.assertEqual([g.num for g in notifier.sent], [2])
        self.assertEqual(self.storage.stats(), (3, 1))

    def test_skips_gap_and_no_duplicates(self) -> None:
        client = FakeClient({1: "Black", 3: "Black"})  # дыра на 2
        notifier = FakeNotifier()
        watcher = GiftWatcher(self.config, client, self.storage, notifier)
        self.storage.set_cursor("PlushPepe", 0)

        asyncio.run(watcher._poll_collection("PlushPepe"))
        self.assertEqual(self.storage.get_cursor("PlushPepe"), 3)

        # второй круг: новых нет, повторных уведомлений нет
        found = asyncio.run(watcher._poll_collection("PlushPepe"))
        self.assertEqual(found, 0)
        self.assertEqual(len(notifier.sent), 2)


class OwnerFilterTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        db = Path(self.tmp.name) / "test.db"
        self.storage = Storage(db)
        self.config = make_config(db, owner_filter=True)

    def tearDown(self) -> None:
        self.storage.close()
        self.tmp.cleanup()

    def test_hidden_owner_resolved_by_slug(self) -> None:
        class SlugChecker(FakeOwnerChecker):
            async def profile_by_slug(self, slug):
                return OwnerProfile(username=slug, nft_gifts=2, level=1)

        client = FakeClient({1: ("Onyx Black", "")})  # владелец скрыт
        notifier = FakeNotifier()
        watcher = GiftWatcher(
            self.config, client, self.storage, notifier, SlugChecker({})
        )
        self.storage.set_cursor("PlushPepe", 0)
        asyncio.run(watcher._poll_collection("PlushPepe"))
        self.assertEqual(len(notifier.sent), 1)

    def test_only_small_low_level_owners_pass(self) -> None:
        client = FakeClient({
            1: ("Onyx Black", "newbie"),   # 2 подарка, лвл 1 — подходит
            2: ("Onyx Black", "whale"),    # 40 подарков, лвл 12 — нет
            3: ("Onyx Black", "midlevel"), # 2 подарка, но лвл 5 — нет
            4: ("Onyx Black", "hidden"),   # профиль не резолвится — нет
            5: ("Ivory", "newbie"),        # владелец ок, но фон не тот — нет
        })
        checker = FakeOwnerChecker({
            "newbie": (2, 1),
            "whale": (40, 12),
            "midlevel": (2, 5),
        })
        notifier = FakeNotifier()
        watcher = GiftWatcher(self.config, client, self.storage, notifier, checker)
        self.storage.set_cursor("PlushPepe", 0)

        asyncio.run(watcher._poll_collection("PlushPepe"))

        self.assertEqual([g.num for g in notifier.sent], [1])
        self.assertEqual(self.storage.stats(), (5, 1))

    def test_any_backdrop_passes_when_filter_is_off(self) -> None:
        config = make_config(Path(self.tmp.name) / "test.db")
        object.__setattr__(config, "backdrop_keywords", [])
        notifier = FakeNotifier()
        watcher = GiftWatcher(
            config, FakeClient({1: "Ivory", 2: "Mint"}), self.storage, notifier
        )
        self.storage.set_cursor("PlushPepe", 0)
        asyncio.run(watcher._poll_collection("PlushPepe"))
        self.assertEqual(len(notifier.sent), 2)

    def test_unknown_level_fails_the_level_filter(self) -> None:
        """Уровень не прочитался — фильтр по уровню считаем непройденным.

        Раньше такой продавец проходил, и отбор по уровню молча не работал.
        """
        unknown = OwnerProfile(username="x", nft_gifts=2, level=None)
        self.assertFalse(unknown.fits((1, 3), (0, 1)))
        self.assertTrue(unknown.fits((1, 3), (0, 10_000)), "уровень не спрашивали")
        self.assertFalse(OwnerProfile("x", 9, None).fits((1, 3), (0, 10_000)))


if __name__ == "__main__":
    unittest.main()
