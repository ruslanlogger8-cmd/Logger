"""Первое сообщение продавцу.

Коротко и по делу: приветствие, ссылка на его же подарок и вопрос о цене.
Ссылка нужна, чтобы продавец сразу понял, о каком лоте речь, — у него их может
быть несколько. Всё остальное покупатель дописывает сам.

Текст меняется переменной PITCH_TEXT; `{link}` в ней подставляется ссылкой
на подарок.
"""
from __future__ import annotations

import os
from html import escape

DEFAULT_TEXT = "Привет\n\n{link}\n\nКакая край цена?"


def gift_url(slug: str) -> str:
    slug = (slug or "").strip()
    return f"https://t.me/nft/{slug}" if slug else ""


def first_message(slug: str = "") -> str:
    """Текст первого сообщения продавцу по конкретному лоту."""
    import re

    template = os.environ.get("PITCH_TEXT", DEFAULT_TEXT).strip() or DEFAULT_TEXT
    text = template.replace("{link}", gift_url(slug))
    # Слага нет — на месте ссылки осталась дыра, схлопываем пустые строки
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def chat_url(username: str, slug: str = "") -> str:
    """Ссылка на диалог с продавцом с уже вписанным сообщением.

    Параметр ?text= подставляет текст в поле ввода. Клиенты, которые его не
    понимают, просто откроют диалог — хуже от него не становится.
    """
    from urllib.parse import quote

    username = (username or "").lstrip("@").strip()
    if not username:
        return ""
    return f"https://t.me/{username}?text={quote(first_message(slug))}"


def pitch_block(slug: str = "") -> str:
    """Тот же текст, готовый к вставке в сообщение бота.

    Оборачиваем в <pre>: Telegram даёт по нему кнопку «копировать», текст уходит
    продавцу ровно таким, каким мы его собрали.
    """
    return f"<pre>{escape(first_message(slug))}</pre>"
