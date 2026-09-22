"""Логгер обязан объяснять молчание: проверка тем, падений и простоя."""
from __future__ import annotations

import asyncio
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from card import EmojiSet  # noqa: E402
from main import _check_decoration, _check_topics, _heartbeat, _supervise  # noqa: E402
from market_watcher import ScanStats  # noqa: E402
from profiles import profile_from_dict  # noqa: E402
from test_watcher import make_config  # noqa: E402

EMOJI = EmojiSet.load(Path(__file__).resolve().parents[1] / "emoji.json")


class FakeNotifier:
    """Темы из `broken` Telegram не принимает."""

    def __init__(self, broken: set[int] | None = None) -> None:
        self.broken = broken or set()
        self.sent: list[tuple[str, int | None]] = []

    async def send_text(self, text, chat_id="", thread_id=None, reply_markup=None):
        self.sent.append((text, thread_id))
        return thread_id not in self.broken


class CheckTopicsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.config = make_config(Path("/tmp/x.db"))
        self.profiles = [
            profile_from_dict({"name": "Чёрный фон", "thread_id": 2}, 1),
            profile_from_dict({"name": "Девочки", "thread_id": 714}, 2),
        ]

    def test_every_topic_is_pinged(self) -> None:
        notifier = FakeNotifier()
        asyncio.run(_check_topics(notifier, self.profiles, self.config, EMOJI))

        self.assertEqual([thread for _, thread in notifier.sent], [2, 714])

    def test_broken_topic_is_reported(self) -> None:
        notifier = FakeNotifier(broken={714})
        asyncio.run(_check_topics(notifier, self.profiles, self.config, EMOJI))

        complaint = notifier.sent[-1][0]
        self.assertIn("Не пишется в темы", complaint)
        self.assertIn("Девочки", complaint)
        self.assertNotIn("Чёрный фон", complaint)

    def test_silence_when_all_topics_work(self) -> None:
        notifier = FakeNotifier()
        asyncio.run(_check_topics(notifier, self.profiles, self.config, EMOJI))
        self.assertNotIn("Не пишется", " ".join(t for t, _ in notifier.sent))


class DecorationProbeTest(unittest.TestCase):
    """Оформление настраивается по ответу Telegram, а не наугад."""

    def setUp(self) -> None:
        import button_style
        from button_style import ButtonStyle

        self.original = button_style.STYLE
        button_style.STYLE = ButtonStyle()
        button_style.STYLE.enable()
        self.style = button_style.STYLE
        self.module = button_style

    def tearDown(self) -> None:
        self.module.STYLE = self.original

    def _notifier(self, report):
        class Probing(FakeNotifier):
            premium_emoji = True

            async def probe(self_inner):
                return report

        return Probing()

    def test_everything_allowed(self) -> None:
        notifier = self._notifier({"emoji": True, "style": True, "icon": True})
        asyncio.run(_check_decoration(notifier, EMOJI))

        self.assertTrue(notifier.premium_emoji)
        self.assertTrue(self.style.icons)
        self.assertEqual(self.style.link, "primary")
        self.assertIn("Премиум-эмодзи в тексте: <b>да</b>", notifier.sent[0][0])

    def test_nothing_allowed(self) -> None:
        notifier = self._notifier({"emoji": False, "style": False, "icon": False})
        asyncio.run(_check_decoration(notifier, EMOJI))

        self.assertFalse(notifier.premium_emoji)
        self.assertFalse(self.style.icons)
        self.assertEqual(self.style.link, "", "цвет выключен по ответу Telegram")

        report = notifier.sent[0][0]
        self.assertIn("Цветные кнопки: <b>нет</b>", report)
        self.assertIn("NFT-юзернеймом", report, "объясняем причину")

    def test_colours_kept_when_only_emoji_is_refused(self) -> None:
        notifier = self._notifier({"emoji": False, "style": True, "icon": False})
        asyncio.run(_check_decoration(notifier, EMOJI))

        self.assertEqual(self.style.link, "primary", "цвет не трогаем")
        self.assertFalse(self.style.icons)


class SuperviseTest(unittest.TestCase):
    """Упавшую работу поднимают заново, а не роняют из-за неё весь логгер."""

    def _run(self, factory, notifier, rounds: int = 3):
        calls = {"n": 0}
        original = asyncio.sleep

        async def fast_sleep(_seconds):
            calls["n"] += 1
            if calls["n"] > rounds:
                raise asyncio.CancelledError

        asyncio.sleep = fast_sleep
        try:
            with self.assertRaises(asyncio.CancelledError):
                asyncio.run(_supervise("обход маркета", factory, notifier, EMOJI))
        finally:
            asyncio.sleep = original
        return calls["n"]

    def test_crashed_job_is_restarted(self) -> None:
        notifier = FakeNotifier()
        starts = {"n": 0}

        async def boom():
            starts["n"] += 1
            raise ValueError("маркет отвалился")

        self._run(boom, notifier)
        self.assertGreater(starts["n"], 1, "подняли заново")

    def test_crash_is_told_once(self) -> None:
        notifier = FakeNotifier()

        async def boom():
            raise ValueError("маркет отвалился")

        self._run(boom, notifier)
        self.assertEqual(len(notifier.sent), 1, "о падении говорим один раз")
        self.assertIn("маркет отвалился", notifier.sent[0][0])

    def test_finished_job_is_started_again_quietly(self) -> None:
        notifier = FakeNotifier()
        starts = {"n": 0}

        async def fine():
            starts["n"] += 1

        self._run(fine, notifier)
        self.assertGreater(starts["n"], 1)
        self.assertEqual(notifier.sent, [], "тут ругаться не на что")


class HeartbeatTest(unittest.TestCase):
    class Market:
        def __init__(self, sent_total: int) -> None:
            self.sent_total = sent_total
            self.last_round = ScanStats(seen=812, filtered=60, sent=0)

    def _run_once(self, market, config, notifier) -> None:
        """Один тик: даём сработать и снимаем задачу."""
        async def once():
            task = asyncio.ensure_future(_heartbeat(market, notifier, EMOJI, config))
            await asyncio.sleep(0.05)
            task.cancel()

        asyncio.run(once())

    def test_reports_when_nothing_was_sent(self) -> None:
        config = make_config(Path("/tmp/x.db"))
        object.__setattr__(config, "heartbeat_minutes", 0)  # тик сразу
        notifier = FakeNotifier()

        self._run_once(self.Market(sent_total=0), config, notifier)

        self.assertTrue(notifier.sent, "молчание должно быть объяснено")
        self.assertIn("Карточек нет", notifier.sent[0][0])
        self.assertIn("мимо фильтров 60", notifier.sent[0][0])


if __name__ == "__main__":
    unittest.main()


class ServiceChatTest(unittest.TestCase):
    """Служебные сообщения идут хозяину в личку, а не в группу."""

    def _notifier(self):
        from notifier import Notifier

        return Notifier(None, "123:abc", "-100500")

    def test_service_chat_wins_over_the_group(self) -> None:
        notifier = self._notifier()
        notifier.attach_service(8135785574)

        self.assertEqual(notifier.service_chat_id, "8135785574")

    def test_without_it_everything_goes_to_the_group(self) -> None:
        notifier = self._notifier()
        self.assertEqual(notifier.service_chat_id, "")

    def test_cards_still_go_where_asked(self) -> None:
        """Карточку в тему шлют с явным chat_id — его перебивать нельзя."""
        import inspect

        from notifier import Notifier

        source = inspect.getsource(Notifier.send_text)
        self.assertIn("chat_id or self.service_chat_id or self.chat_id", source)
