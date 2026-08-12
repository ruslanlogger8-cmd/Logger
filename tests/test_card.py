"""Тесты карточки лота: разметка, эмодзи, кнопка."""
from __future__ import annotations

import json
import os
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from card import EmojiSet, build_keyboard, format_card  # noqa: E402
from market_watcher import _to_listing  # noqa: E402
from owner_filter import OwnerProfile  # noqa: E402
from test_market import raw_gift  # noqa: E402


def make_listing(slug: str = "GingerCookie-78700", price: int = 875):
    raw = raw_gift(slug, price, 6500380698, "Battleship Grey")
    raw.title = "Ginger Cookie"
    return _to_listing(raw, gift_id=1)


OWNER = OwnerProfile(
    username="milewx", nft_gifts=47, level=1,
    user_id=6500380698, is_premium=True, paid_message_stars=0,
)


class CardTest(unittest.TestCase):


    def test_brand_line(self) -> None:
        text = format_card(make_listing(), OWNER, brand="Creator By @MalotMM", timezone="UTC")
        self.assertIn("Creator By @MalotMM", text)


    def test_seller_is_a_username_or_nothing(self) -> None:
        """Числовой id в карточке не нужен: по нему не написать."""
        text = format_card(make_listing(), OWNER, timezone="UTC")
        self.assertIn("@milewx", text)
        self.assertNotIn("6500380698", text, "id продавца в карточке не место")

        faceless = OwnerProfile(username="303775784", nft_gifts=1, level=1,
                                user_id=303775784)
        text = format_card(make_listing(), faceless, timezone="UTC")
        self.assertNotIn("303775784", text)
        self.assertNotIn("@", text.split("\n")[2], "строки продавца быть не должно")

    def test_html_is_escaped(self) -> None:
        listing = make_listing()
        object.__setattr__(listing, "title", "<script>alert(1)</script>")
        text = format_card(listing, None, timezone="UTC")
        self.assertNotIn("<script>", text)
        self.assertIn("&lt;script&gt;", text)





class EmojiSetTest(unittest.TestCase):
    def test_premium_emoji_is_tagged(self) -> None:
        emoji = EmojiSet.load(raw_json=json.dumps({
            "gift": {"emoji": "🎁", "id": "5368324170671202286"}
        }))
        self.assertEqual(
            emoji.render("gift"),
            '<tg-emoji emoji-id="5368324170671202286">🎁</tg-emoji>',
        )
        self.assertEqual(emoji.plain("gift"), "🎁")

    def test_plain_emoji_without_id(self) -> None:
        emoji = EmojiSet.load(raw_json=json.dumps({"gift": "🍪"}))
        self.assertEqual(emoji.render("gift"), "🍪")

    def test_defaults_survive_broken_json(self) -> None:
        emoji = EmojiSet.load(raw_json="{битый")
        self.assertEqual(emoji.plain("gift"), "🎁")

    def test_repo_emoji_file_parses(self) -> None:
        path = Path(__file__).resolve().parents[1] / "emoji.json"
        emoji = EmojiSet.load(path)
        self.assertTrue(emoji.plain("button"))
        self.assertTrue(emoji.plain("taken"))

    def test_every_glyph_is_premium(self) -> None:
        """Премиум-id должен быть у всех значков, включая кнопки."""
        path = Path(__file__).resolve().parents[1] / "emoji.json"
        emoji = EmojiSet.load(path)

        plain = [
            key for key, (symbol, emoji_id) in emoji.mapping.items()
            if symbol and not emoji_id
        ]
        self.assertEqual(plain, [], f"без премиум-id остались: {plain}")

    def test_ids_come_from_the_supplied_pack(self) -> None:
        """Разрешён только присланный набор — чужие паки (в т.ч. Playerok) нельзя."""
        root = Path(__file__).resolve().parents[1]
        pack = json.loads((root / "emoji_pack.json").read_text(encoding="utf-8"))
        allowed = {
            item["id"] for group in pack for item in group.get("emojis", [])
            if item.get("id")
        }

        emoji = EmojiSet.load(root / "emoji.json")
        used = {emoji_id for _, emoji_id in emoji.mapping.values() if emoji_id}

        self.assertTrue(used)
        self.assertEqual(used - allowed, set(), "есть id не из присланного пака")

    def test_glyphs_come_from_the_expressive_groups(self) -> None:
        """Группа Animated Emoji — это обычные значки, они выглядят как всегда.

        Пак интересен группами Kawaii и Finance: только они видно отличаются
        от стандартных, ради них набор и менялся.
        """
        root = Path(__file__).resolve().parents[1]
        pack = json.loads((root / "emoji_pack.json").read_text(encoding="utf-8"))
        group_of = {
            item["id"]: group.get("title", "")
            for group in pack for item in group.get("emojis", [])
        }

        emoji = EmojiSet.load(root / "emoji.json")
        dull = [
            key for key, (_, emoji_id) in emoji.mapping.items()
            if emoji_id and group_of.get(emoji_id) == "Animated Emoji"
        ]
        self.assertEqual(dull, [], f"стандартные значки у ключей: {dull}")


class KeyboardTest(unittest.TestCase):
    def test_gift_button_points_at_the_lot(self) -> None:
        button = build_keyboard(make_listing())["inline_keyboard"][0][0]

        self.assertEqual(button["url"], "https://t.me/nft/GingerCookie-78700")
        self.assertIn("Подарок", button["text"])

    def test_custom_claim_text(self) -> None:
        row = build_keyboard(make_listing(), text="Купить", claim=True)["inline_keyboard"][0]
        self.assertIn("Подарок", row[0]["text"])
        self.assertIn("Купить", row[1]["text"])


class BotEmojiTest(unittest.TestCase):
    """Ключи, которыми пользуется бот, должны быть в наборе и с премиум-id."""

    def test_all_keys_used_by_the_bot_exist(self) -> None:
        import re

        root = Path(__file__).resolve().parents[1]
        emoji = EmojiSet.load(root / "emoji.json")

        source = (root / "sales" / "bot.py").read_text(encoding="utf-8")
        used = set(re.findall(r"(?:badge|plain_badge)\(sales, ['\"](\w+)['\"]\)", source))
        used |= set(re.findall(r"emoji\.render\(['\"](\w+)['\"]\)", source))

        self.assertTrue(used, "не нашёл значков в боте")
        for key in sorted(used):
            symbol, emoji_id = emoji.mapping.get(key, ("", ""))
            self.assertTrue(symbol, f"нет значка для ключа {key}")
            self.assertTrue(emoji_id, f"ключ {key} без премиум-id")


class NoPlainEmojiTest(unittest.TestCase):
    """Значки только из набора: обычных эмодзи в текстах остаться не должно."""

    SYMBOLS = re.compile("[\U0001F300-\U0001FAFF\u2190-\u21FF\u2300-\u27BF]")
    # Разбор ответа маркета и логи пользователю не показываются
    SKIP = {"names.py", "market_watcher.py", "watcher.py"}

    def test_sources_have_no_hardcoded_emoji(self) -> None:
        root = Path(__file__).resolve().parents[1]
        files = list(root.glob("*.py")) + list((root / "sales").glob("*.py"))

        found = []
        for path in files:
            if path.name in self.SKIP:
                continue
            inside_defaults = False
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if "DEFAULT_EMOJI" in line:
                    inside_defaults = True
                elif inside_defaults and line.startswith("}"):
                    inside_defaults = False
                if inside_defaults or line.lstrip().startswith("#"):
                    continue
                if self.SYMBOLS.search(line):
                    found.append(f"{path.name}:{number}: {line.strip()[:60]}")

        self.assertEqual(found, [], "обычные эмодзи в коде: " + "; ".join(found))


if __name__ == "__main__":
    unittest.main()
