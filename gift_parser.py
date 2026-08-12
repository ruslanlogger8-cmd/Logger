"""Парсер страницы NFT-подарка Telegram: https://t.me/nft/<Slug>-<num>."""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass, asdict

import aiohttp
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

GIFT_URL = "https://t.me/nft/{slug}-{num}"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en",
}
OWNER_LINK_RE = re.compile(r"(?:t\.me/|https?://t\.me/)@?([A-Za-z0-9_]{4,32})")
ATTR_RE = re.compile(
    r"(Model|Backdrop|Symbol|Pattern)\s*:\s*([^,()]+?)\s*\(\s*([\d.,]+%)\s*\)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Gift:
    collection: str
    num: int
    title: str
    model: str
    model_rarity: str
    backdrop: str
    backdrop_rarity: str
    symbol: str
    symbol_rarity: str
    owner: str
    owner_username: str
    quantity: str
    url: str

    def as_dict(self) -> dict:
        return asdict(self)

    def matches_backdrop(self, keywords: list[str]) -> bool:
        if not keywords:  # фильтр отключён — подходит любой фон
            return True
        backdrop = self.backdrop.lower()
        return any(kw in backdrop for kw in keywords)


class GiftClient:
    """HTTP-клиент с ретраями и мягким троттлингом."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        request_delay: float = 0.35,
        max_retries: int = 4,
    ) -> None:
        self.session = session
        self.request_delay = request_delay
        self.max_retries = max_retries

    async def fetch_gift(self, collection: str, num: int) -> Gift | None:
        """Вернуть подарок или None, если такого номера ещё нет."""
        url = GIFT_URL.format(slug=collection, num=num)
        html = await self._get(url)
        if html is None:
            return None
        return parse_gift_page(html, collection, num, url)

    async def exists(self, collection: str, num: int) -> bool:
        return await self.fetch_gift(collection, num) is not None

    async def _get(self, url: str) -> str | None:
        delay = 1.0
        for attempt in range(1, self.max_retries + 1):
            try:
                async with self.session.get(
                    url, headers=HEADERS, allow_redirects=True
                ) as resp:
                    if resp.status == 404:
                        return None
                    if resp.status == 429 or resp.status >= 500:
                        retry_after = float(resp.headers.get("Retry-After", delay))
                        logger.warning("HTTP %s на %s, пауза %.1fs", resp.status, url, retry_after)
                        await asyncio.sleep(retry_after)
                        delay = min(delay * 2, 30)
                        continue
                    if resp.status != 200:
                        logger.warning("HTTP %s на %s", resp.status, url)
                        return None
                    return await resp.text()
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                logger.warning("Сеть упала на %s (%s/%s): %s", url, attempt, self.max_retries, exc)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 30)
            finally:
                await asyncio.sleep(self.request_delay)
        logger.error("Не смог получить %s после %s попыток", url, self.max_retries)
        return None


def _parse_table(soup: BeautifulSoup) -> dict[str, tuple[str, str]]:
    """{'model': ('Name', '0.5%'), ...} из таблицы атрибутов."""
    result: dict[str, tuple[str, str]] = {}
    table = soup.find("table", class_="tgme_gift_table")
    if table is None:
        return result
    for row in table.find_all("tr"):
        header = row.find("th")
        cell = row.find("td")
        if header is None or cell is None:
            continue
        rarity = ""
        mark = cell.find("mark")
        if mark is not None:
            rarity = mark.get_text(strip=True)
            mark.extract()
        result[header.get_text(strip=True).lower()] = (cell.get_text(" ", strip=True), rarity)
    return result


def _parse_meta(soup: BeautifulSoup) -> dict[str, tuple[str, str]]:
    """Фолбэк: атрибуты из og:description."""
    meta = soup.find("meta", attrs={"property": "og:description"}) or soup.find(
        "meta", attrs={"name": "description"}
    )
    if meta is None:
        return {}
    text = meta.get("content", "")
    result: dict[str, tuple[str, str]] = {}
    for key, value, rarity in ATTR_RE.findall(text):
        key = key.lower()
        if key == "pattern":
            key = "symbol"
        result[key] = (value.strip(), rarity)
    return result


def _title(soup: BeautifulSoup, collection: str, num: int) -> str:
    meta = soup.find("meta", attrs={"property": "og:title"})
    if meta is not None and meta.get("content"):
        return meta["content"].strip()
    tag = soup.find("div", class_="tgme_gift_title") or soup.find("title")
    if tag is not None:
        return tag.get_text(strip=True)
    return f"{collection} #{num}"


def parse_gift_page(html: str, collection: str, num: int, url: str) -> Gift | None:
    soup = BeautifulSoup(html, "html.parser")

    attrs = _parse_table(soup)
    meta_attrs = _parse_meta(soup)
    for key, value in meta_attrs.items():
        attrs.setdefault(key, value)

    # Нет ни модели, ни бэкдропа — значит подарок ещё не заапгрейжен/страницы нет.
    if not attrs.get("model") and not attrs.get("backdrop"):
        return None

    model, model_rarity = attrs.get("model", ("", ""))
    backdrop, backdrop_rarity = attrs.get("backdrop", ("", ""))
    symbol, symbol_rarity = attrs.get("symbol", attrs.get("pattern", ("", "")))
    owner = attrs.get("owner", ("", ""))[0]
    quantity = attrs.get("quantity", ("", ""))[0]
    owner_username = _owner_username(soup)

    return Gift(
        collection=collection,
        num=num,
        title=_title(soup, collection, num),
        model=model,
        model_rarity=model_rarity,
        backdrop=backdrop,
        backdrop_rarity=backdrop_rarity,
        symbol=symbol,
        symbol_rarity=symbol_rarity,
        owner=owner,
        owner_username=owner_username,
        quantity=quantity,
        url=url,
    )


def _owner_username(soup: BeautifulSoup) -> str:
    """@username владельца из ссылки в строке Owner (пусто, если владелец скрыт)."""
    table = soup.find("table", class_="tgme_gift_table")
    if table is None:
        return ""
    for row in table.find_all("tr"):
        header = row.find("th")
        if header is None or header.get_text(strip=True).lower() != "owner":
            continue
        link = row.find("a", href=True)
        if link is None:
            return ""
        match = OWNER_LINK_RE.search(link["href"])
        return match.group(1) if match else ""
    return ""
