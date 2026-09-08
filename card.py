"""Карточка лота: разметка, эмодзи и кнопка.

Эмодзи настраиваются в emoji.json — каждому месту в карточке своё. Если задан
`id`, эмодзи уходит премиум-тегом; когда Telegram такое боту не разрешает,
`Notifier.send_text` повторяет отправку с обычным символом.
"""
from __future__ import annotations

import html
import json
import logging
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent

# Строка со временем в карточке: 31.07.2026 10:18:18
TIME_LINE_RE = re.compile(r"\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}:\d{2}")

# Строка со слагом лота: <code>JellyBunny-49841</code> (id продавца — только цифры)
SLUG_LINE_RE = re.compile(r"<code>[A-Za-z][\w]*-\d+</code>")

# Строка продавца: после захвата юзернейма в канале быть не должно, иначе лот
# уведут в обход захвата. В карточке она выглядит как значок и @ник
SELLER_LINE_RE = re.compile(r"Продавец\s*:|@[A-Za-z][\w]{3,}")

# Ссылка на подарок отдельной строкой: t.me/nft/Slug-123
GIFT_LINK_RE = re.compile(r"https?://t\.me/nft/\S+", re.IGNORECASE)

# Значок для каждой строки: ключ -> (эмодзи, id премиум-эмодзи)
DEFAULT_EMOJI: dict[str, tuple[str, str]] = {
    "header": ("🎉", ""),
    "gift": ("🎁", ""),
    "price": ("💰", ""),
    "ton": ("💎", ""),
    "model": ("📝", ""),
    "backdrop": ("🖼", ""),
    "symbol": ("⭐", ""),
    "seller": ("👤", ""),
    "level": ("📈", ""),
    "gifts_count": ("🎁", ""),
    "messages": ("📢", ""),
    "status": ("⭐", ""),
    "slug": ("▶️", ""),
    "time": ("⏰", ""),
    "button": ("🟢", ""),
    "taken": ("🔒", ""),
    "offer": ("🤝", ""),
    "star": ("⭐", ""),
    # Служебные сообщения
    "ok": ("✅", ""),
    "warn": ("⚠️", ""),
    "stats": ("📊", ""),
    "search": ("🔎", ""),
    "topics": ("🗂", ""),
    "diagnose": ("🔬", ""),
    "queue": ("⏳", ""),
    # Бот продаж и админка
    "wallet": ("👛", ""),
    "back": ("👈", ""),
    "clock": ("⏰", ""),
    "user": ("👤", ""),
    "users": ("👥", ""),
    "admin": ("💼", ""),
    "grant": ("➕", ""),
    "revoke": ("❌", ""),
    "money": ("💵", ""),
    "link": ("🔗", ""),
    "note": ("📝", ""),
    "party": ("🥳", ""),
    "info": ("💡", ""),
}


class EmojiSet:
    def __init__(self, mapping: dict[str, tuple[str, str]]) -> None:
        self.mapping = mapping

    @classmethod
    def load(cls, path: Path | None = None, raw_json: str = "") -> "EmojiSet":
        """Значки по умолчанию, поверх — emoji.json, поверх — переменная EMOJI.

        Файл читается всегда: раньше заданная переменная отменяла его целиком,
        и старый набор из окружения молча побеждал новый пак в репозитории.
        """
        mapping = dict(DEFAULT_EMOJI)
        path = path or BASE_DIR / "emoji.json"

        sources = []
        if path.exists():
            sources.append((path.name, path.read_text(encoding="utf-8")))
        if raw_json.strip():
            sources.append(("EMOJI", raw_json))

        for name, payload in sources:
            try:
                data = json.loads(payload)
            except json.JSONDecodeError as exc:
                logger.error("%s: битый JSON (%s), пропускаю", name, exc)
                continue
            for key, value in data.items():
                if isinstance(value, str):
                    mapping[key] = (value, "")
                elif isinstance(value, dict):
                    mapping[key] = (
                        str(value.get("emoji", mapping.get(key, ("", ""))[0])),
                        str(value.get("id", "")),
                    )

        premium = sum(1 for _, emoji_id in mapping.values() if emoji_id)
        logger.info(
            "Значки: %s из %s премиум, источники: %s",
            premium, len(mapping),
            ", ".join(name for name, _ in sources) or "только по умолчанию",
        )
        if sources and premium < len(mapping):
            plain = [k for k, (s, i) in mapping.items() if s and not i]
            logger.warning("Без премиум-id остались: %s", ", ".join(plain))
        return cls(mapping)

    def render(self, key: str) -> str:
        """Готовый HTML значка: премиум-тег либо обычный символ."""
        emoji, emoji_id = self.mapping.get(key, ("", ""))
        if not emoji:
            return ""
        if emoji_id:
            return f'<tg-emoji emoji-id="{html.escape(emoji_id)}">{emoji}</tg-emoji>'
        return emoji

    def plain(self, key: str) -> str:
        return self.mapping.get(key, ("", ""))[0]

    def stars(self, count) -> str:
        """Цена в звёздах: значок берём из набора, а не пишем ⭐ текстом."""
        return f"<b>{count}</b> {self.render('star')}".strip()


def format_card(
    listing,
    owner=None,
    price_ton: float | None = None,  # нужен фильтрам, в карточке не показывается
    profile=None,
    emoji: EmojiSet | None = None,
    brand: str = "",
    timezone: str = "Europe/Moscow",
    floor_stars: int | None = None,
    floor_ton: float | None = None,
    offer_discount: float = 0,
    vip_until: str = "",
) -> str:
    """Карточка нарочно короткая: ссылка, ник продавца и минимальная цена.

    Всё остальное покупатель выясняет в разговоре, а длинная карточка только
    прячет эти три строки среди двадцати других.

    `vip_until` — VIP-место занято до этого времени. Тогда ни ника, ни ссылки
    в карточке нет: продавец достаётся только тому, кто занял лот, и получает
    его данные в личке бота.
    """
    emoji = emoji or EmojiSet(dict(DEFAULT_EMOJI))
    lines: list[str] = []

    if vip_until:
        lines.append(f"{emoji.render('taken')} <b>ЛОГ ДЛЯ VIP</b> · {vip_until}")
    else:
        title = getattr(profile, "name", "") if profile is not None else "НОВЫЙ ЛИСТИНГ"
        lines.append(f"{emoji.render('header')} <b>{html.escape(title)}</b>")
    lines.append("")

    lines.append(f"{emoji.render('gift')} <b>{html.escape(listing.title)}</b>")

    seller = "" if vip_until else _seller_line(listing, owner)
    if seller:
        lines.append(f"{emoji.render('seller')} {seller}")

    # Настоящая минимальная цена подарка — флор коллекции, а не ценник продавца
    if floor_stars:
        lines.append(
            f"{emoji.render('price')} Минимальная цена: {emoji.stars(floor_stars)}"
        )

    if not vip_until:
        lines.append(listing.url)

    if brand:
        lines.append("")
        lines.append(f"<i>{html.escape(brand)}</i>")
    return "\n".join(lines)


def _decorate(button: dict, emoji: EmojiSet, key: str, style: str) -> dict:
    """Цвет и премиум-эмодзи кнопки (Bot API 9.4).

    Есть премиум-id — значок уходит полем `icon_custom_emoji_id`, и обычный
    символ в текст не дублируем. Если Telegram оформление не примет, Notifier
    повторит отправку без этих полей.
    """
    from button_style import STYLE

    symbol, emoji_id = emoji.mapping.get(key, ("", ""))
    if emoji_id and STYLE.icons:
        button["icon_custom_emoji_id"] = emoji_id
    elif symbol:
        button["text"] = f"{symbol} {button['text']}".strip()
    if style:
        button["style"] = style
    return button


def price_drop_card(
    listing,
    old_price: int,
    emoji: EmojiSet | None = None,
    brand: str = "",
    timezone: str = "Europe/Moscow",
    seller: str = "",
    talked: str = "",
) -> tuple[str, dict]:
    """Лот подешевел: продавец готов уступать — самое время предлагать.

    `talked` — чем кончился прошлый разговор с этим продавцом ('sold' / 'no').
    Отказавший, который сам скинул цену, — самый тёплый контакт из всех: он уже
    знает, кто ты, и уже подвинулся по цене.
    """
    emoji = emoji or EmojiSet(dict(DEFAULT_EMOJI))
    drop = round((1 - listing.price_stars / old_price) * 100) if old_price else 0

    head = f"{emoji.render('level')} <b>ЦЕНА СНИЖЕНА</b> на <b>{drop}%</b>"
    if talked == "no":
        head += f"\n{emoji.render('ok')} <b>Ты ему уже писал — он отказал и подвинулся</b>"
    elif talked:
        head += f"\n{emoji.render('info')} Ты ему уже писал"

    lines = [
        head,
        "",
        f"{emoji.render('gift')} Гифт: <b>{html.escape(listing.title)}</b>",
        f"{emoji.render('price')} Было {emoji.stars(old_price)} → "
        f"стало {emoji.stars(listing.price_stars)}",
    ]
    if seller:
        lines.append(f"{emoji.render('seller')} Продавец: @{html.escape(seller)}")
    lines += [
        f"{emoji.render('slug')} <code>{html.escape(listing.slug)}</code>",
        f"{emoji.render('time')} {_now(timezone)}",
    ]
    if brand:
        lines += ["", f"<i>{html.escape(brand)}</i>"]
    return "\n".join(lines), build_keyboard(listing, emoji, seller=seller)


def stale_card(
    listing,
    emoji: EmojiSet | None = None,
    brand: str = "",
    timezone: str = "Europe/Moscow",
    seller: str = "",
) -> tuple[str, dict]:
    """Лот висит давно и не продан — продавец уже устал ждать покупателя.

    Это самый сговорчивый тип: цену он назначил давно, рынок её не подтвердил,
    и прямое предложение для него — первый живой интерес за недели.
    """
    emoji = emoji or EmojiSet(dict(DEFAULT_EMOJI))
    days = getattr(listing, "listed_days", 0)

    lines = [
        f"{emoji.render('clock')} <b>ВИСИТ {days} ДН.</b> — покупателя так и нет",
        "",
        f"{emoji.render('gift')} Гифт: <b>{html.escape(listing.title)}</b>",
        f"{emoji.render('price')} Цена: {emoji.stars(listing.price_stars)}",
    ]
    if seller:
        lines.append(f"{emoji.render('seller')} Продавец: @{html.escape(seller)}")
    lines += [
        f"{emoji.render('slug')} <code>{html.escape(listing.slug)}</code>",
        f"{emoji.render('time')} {_now(timezone)}",
    ]
    if brand:
        lines += ["", f"<i>{html.escape(brand)}</i>"]
    return "\n".join(lines), build_keyboard(listing, emoji, seller=seller)


def build_keyboard(
    listing,
    emoji: EmojiSet | None = None,
    text: str = "Занять лот",
    claim: bool = False,
    seller: str = "",
    vip: bool = False,
) -> dict:
    """Кнопки под карточкой: подарок, диалог с продавцом и захват лота.

    `vip` — VIP-место занято, и наружу не уходит ничего, по чему найдут
    продавца: ни ссылки на подарок (там виден владелец), ни диалога с ником.
    Остаётся одна кнопка захвата, и нажать её сможет только держатель VIP.
    """
    from button_style import STYLE

    emoji = emoji or EmojiSet(dict(DEFAULT_EMOJI))
    rows: list[list[dict]] = [[]]
    if not vip:
        rows[0].append(_decorate(
            {"text": "Подарок", "url": listing.url}, emoji, "gift", STYLE.link,
        ))
    if claim:
        rows[0].append(_decorate(
            {"text": text, "callback_data": f"claim:{listing.slug}"},
            emoji, "button", STYLE.active,
        ))
    if not rows[0]:
        rows = []

    # Ник продавца и так виден в карточке — кнопка просто открывает диалог
    # с готовым сообщением, чтобы не искать человека вручную
    from pitch import chat_url

    url = "" if vip else chat_url(seller, listing.slug)
    if url:
        rows.append([_decorate(
            {"text": f"Написать @{seller.lstrip('@')}", "url": url},
            emoji, "messages", STYLE.link,
        )])
    return {"inline_keyboard": rows}


def claimed_keyboard(claim, emoji: EmojiSet | None = None) -> dict:
    """Кнопка занятого лота: без ссылки на подарок, только отметка кем занят."""
    from button_style import STYLE

    emoji = emoji or EmojiSet(dict(DEFAULT_EMOJI))
    who = getattr(claim, "mention", "") or ""
    text = "Лот занят" + (f" · {who}" if who else "")
    button = {"text": text, "callback_data": "taken"}
    return {"inline_keyboard": [[_decorate(button, emoji, "taken", STYLE.taken)]]}


def mark_card_taken(
    html_text: str,
    claim,
    emoji: EmojiSet | None = None,
    timezone: str = "Europe/Moscow",
) -> str:
    """Перерисовать карточку в канале: занято, кем и когда, ссылки убраны."""
    from sales.claims import strip_links

    emoji = emoji or EmojiSet(dict(DEFAULT_EMOJI))
    lines = strip_links(html_text).split("\n")

    # Первая строка — заголовок темы или «НОВЫЙ ЛИСТИНГ»
    if lines:
        lines[0] = f"{emoji.render('taken')} <b>ЛОТ ЗАНЯТ</b>"

    who = getattr(claim, "mention", "") or ""
    stamp = _now(timezone)
    body, tail = _split_signature(lines)

    body = [
        line for line in body
        if not _is_time_line(line)
        and not _is_slug_line(line)
        and not _is_seller_line(line)
        and not _is_gift_link(line)
    ]
    if who:
        body.append(f"{emoji.render('seller')} Занял: <b>{html.escape(who)}</b>")
    body.append(f"{emoji.render('time')} {stamp}")

    return "\n".join(body + tail)


def _split_signature(lines: list[str]) -> tuple[list[str], list[str]]:
    """Отделяем подпись внизу (пустая строка + курсив), если она есть."""
    if len(lines) >= 2 and lines[-1].startswith("<i>") and not lines[-2].strip():
        return lines[:-2], lines[-2:]
    return lines, []


def _is_time_line(line: str) -> bool:
    return bool(TIME_LINE_RE.search(line))


def _is_slug_line(line: str) -> bool:
    """Слаг лота после захвата не нужен: лот уже занят, открывать нечего."""
    return bool(SLUG_LINE_RE.search(line))


def _is_seller_line(line: str) -> bool:
    """Продавца из канала убираем: юзернейм уходит только тому, кто занял."""
    return bool(SELLER_LINE_RE.search(line))


def _is_gift_link(line: str) -> bool:
    """Ссылка на подарок после захвата тоже лишняя — по ней найдут владельца."""
    return bool(GIFT_LINK_RE.search(line))


DECOR_FIELDS = ("style", "icon_custom_emoji_id", "custom_emoji_id")


def plain_keyboard(markup: dict) -> dict:
    """Та же клавиатура без цвета и премиум-эмодзи — запасной вариант."""
    return {
        "inline_keyboard": [
            [
                {k: v for k, v in button.items() if k not in DECOR_FIELDS}
                for button in row
            ]
            for row in markup.get("inline_keyboard", [])
        ]
    }


def seller_username(listing, owner=None) -> str:
    """@ник продавца без собачки. Пусто — писать некому.

    Числовой id за ник не считаем: по нему диалог не открыть, а карточка без
    кнопки «Написать» бесполезна.
    """
    for raw in (getattr(owner, "username", ""), getattr(listing, "owner_name", "")):
        name = (raw or "").strip().lstrip("@")
        if name and not name.isdigit():
            return name
    return ""


def _seller_line(listing, owner) -> str:
    """Только @ник — по нему открывается диалог.

    Ника нет — строки нет вовсе: числовой id ни на что не кликается и в
    карточке бесполезен, продавца в таком случае видно на странице подарка.
    """
    name = seller_username(listing, owner)
    return f"@{html.escape(name)}" if name else ""


def _now(timezone: str) -> str:
    try:
        tz = ZoneInfo(timezone)
    except Exception:  # неизвестная зона не должна ломать карточку
        tz = ZoneInfo("UTC")
    return datetime.now(tz).strftime("%d.%m.%Y %H:%M:%S")
