"""Признаки того, что человек торгует подарками профессионально.

Покупателю нужен обычный владелец, который продаёт ненужную вещь, а не
перекуп. Профессионала выдаёт он сам: в нике, имени или «о себе» у него стоит
род занятий — скупка, ОТС, гарант, обмен. Это не догадка о человеке, а то,
что он о себе написал.

Ошибиться в другую сторону не страшно: если такой продавец не подписался,
он просто придёт как обычный.
"""
from __future__ import annotations

import re

# Слова ремесла. Короткие («отс», «мм») ищем отдельными словами, длинные —
# подстрокой, потому что их лепят внутрь ников: «nft_skupka», «giftmarket»
WORDS = (
    "отс", "otc", "p2p", "мм", "mm",
)
PARTS = (
    "скуп", "перекуп", "гарант", "guarant", "escrow", "middleman",
    "маркет", "market", "трейд", "trade", "обмен", "куплю", "продам",
    "прайс", "price list", "оптом", "магаз", "shop", "стор", "store",
    "биржа", "sell nft", "buy nft", "нфт куп", "gift shop", "подарки куп",
    # Те же слова латиницей: ники почти всегда пишут так
    "skup", "perekup", "garant", "obmen", "kuplu", "prodam", "birzha", "magaz",
)

_WORD_RE = re.compile(r"[a-zа-яё0-9]+")


def looks_like_trader(*texts: str) -> bool:
    """Человек сам заявил, что торгует подарками."""
    blob = " ".join(text for text in texts if text).lower().replace("ё", "е")
    if not blob.strip():
        return False

    if any(part in blob for part in PARTS):
        return True
    tokens = set(_WORD_RE.findall(blob))
    return bool(tokens & set(WORDS))
