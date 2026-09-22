"""Отправка находок в Telegram через Bot API."""
from __future__ import annotations

import asyncio
import html
import logging
import re

import aiohttp

from gift_parser import Gift

logger = logging.getLogger(__name__)

API_URL = "https://api.telegram.org/bot{token}/{method}"
CUSTOM_EMOJI_RE = re.compile(r'<tg-emoji emoji-id="[^"]*">(.*?)</tg-emoji>', re.DOTALL)
EMOJI_ERRORS = ("custom emoji", "custom_emoji", "emoji is invalid")
# Цвет и премиум-эмодзи кнопок поддерживают не все версии Bot API, а иконка в
# кнопке требует Premium у владельца бота — на отказ отвечаем простыми кнопками
BUTTON_ERRORS = ("button", "keyboard", "unknown field", "style", "icon")


def _emoji_rejected(description: str) -> bool:
    lowered = description.lower()
    return any(marker in lowered for marker in EMOJI_ERRORS)


def _button_rejected(description: str) -> bool:
    lowered = description.lower()
    return any(marker in lowered for marker in BUTTON_ERRORS)


def _retry_markup(reply_markup: dict, description: str, notifier=None) -> dict:
    """Клавиатура для повторной попытки после отказа Telegram.

    Если дело в названии цвета — берём следующий вариант, иначе снимаем
    оформление совсем.
    """
    from button_style import STYLE, style_rejected
    from card import plain_keyboard

    if style_rejected(description) and STYLE.next_variant():
        return _restyle(reply_markup, STYLE)

    logger.warning("Bot API не принял оформление кнопки (%s), шлю обычные", description)
    if notifier is not None:
        notifier.fancy_buttons = False
    return plain_keyboard(reply_markup)


def _restyle(reply_markup: dict, style) -> dict:
    """Проставляем текущий вариант цвета, не трогая остальное."""
    rows = []
    for row in reply_markup.get("inline_keyboard", []):
        buttons = []
        for button in row:
            updated = dict(button)
            if "style" in updated:
                if updated.get("callback_data") == "taken":
                    value = style.taken
                elif "url" in updated:
                    value = style.link
                else:
                    value = style.active
                if value:
                    updated["style"] = value
                else:
                    updated.pop("style", None)
            buttons.append(updated)
        rows.append(buttons)
    return {"inline_keyboard": rows}


class Notifier:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        token: str,
        chat_id: str,
        emoji=None,
        brand: str = "",
        button_text: str = "Занять лот",
        timezone: str = "Europe/Moscow",
        claim_mode: bool = False,
        silent: bool = True,
        offer_discount: float = 0,
    ) -> None:
        self.session = session
        self.token = token
        self.url = API_URL.format(token=token, method="sendMessage")
        self.chat_id = chat_id
        self.emoji = emoji
        self.brand = brand
        self.button_text = button_text
        self.timezone = timezone
        self.claim_mode = claim_mode
        self.silent = silent
        self.offer_discount = offer_discount
        # Узнаём на первой же ошибке, умеет ли бот цветные кнопки
        self.fancy_buttons = True
        self.premium_emoji = True  # уточняется probe() на старте
        self.vip_source = None  # база продаж: занято ли VIP-место
        self.private_chat_id = ""  # куда уходят лоты личных тем
        # Служебные сообщения (запуск, сбои, отчёты) — хозяину в личку:
        # в группе их читают все, а нужны они одному
        self.service_chat_id = ""

    def attach_service(self, chat_id) -> None:
        """Куда слать служебные сообщения. Пусто — как раньше, в группу."""
        self.service_chat_id = str(chat_id or "")

    def attach_private(self, chat_id) -> None:
        """Личка владельца: туда идут темы с пометкой private."""
        self.private_chat_id = str(chat_id or "")

    def attach_vip(self, store) -> None:
        """База VIP. Пока место занято, карточка идёт без данных продавца."""
        self.vip_source = store

    def vip_until(self) -> str:
        """До какого времени VIP-место занято. Пусто — свободно."""
        if self.vip_source is None:
            return ""
        try:
            return self.vip_source.vip_until(self.timezone)
        except Exception as exc:  # база занята — карточка важнее
            logger.warning("Состояние VIP не прочитал: %s", exc)
            return ""

    async def check(self) -> str:
        """Проверка токена и доступа к чату. Кидает RuntimeError с внятной причиной."""
        me = await self._call("getMe", {})
        username = me.get("username", "?")

        try:
            await self._call("getChat", {"chat_id": self.chat_id})
        except RuntimeError as exc:
            raise RuntimeError(
                f"Чат {self.chat_id} недоступен ({exc}). "
                "Добавь бота в группу/канал и дай права на отправку сообщений."
            ) from exc
        return username

    async def probe(self) -> dict:
        """Что Telegram реально разрешает этому боту.

        Премиум-эмодзи в тексте доступны только ботам с NFT-юзернеймом
        с Fragment, иконка в кнопке — ещё и при Premium у владельца, а цвет
        кнопки без условий. Проверяем настоящими сообщениями и сразу удаляем:
        так в логе видно правду, а не догадки, и не нужно ловить отказ на
        каждой карточке.
        """
        symbol, emoji_id = ("", "")
        if self.emoji is not None:
            symbol, emoji_id = self.emoji.mapping.get("ok", ("", ""))

        button = {"text": "тест", "callback_data": "probe"}
        checks = {
            "emoji": {"text": f'<tg-emoji emoji-id="{emoji_id}">{symbol}</tg-emoji>'}
            if emoji_id else None,
            "style": {
                "text": "тест",
                "reply_markup": {"inline_keyboard": [[{**button, "style": "primary"}]]},
            },
            "icon": {
                "text": "тест",
                "reply_markup": {
                    "inline_keyboard": [[{**button, "icon_custom_emoji_id": emoji_id}]]
                },
            } if emoji_id else None,
        }

        result = {}
        for name, extra in checks.items():
            if extra is None:
                result[name] = False
                continue
            payload = {
                "chat_id": self.chat_id,
                "parse_mode": "HTML",
                "disable_notification": True,
                **extra,
            }
            try:
                sent = await self._call("sendMessage", payload)
                result[name] = True
                await self._delete(sent.get("message_id"))
            except (RuntimeError, aiohttp.ClientError) as exc:
                logger.info("Проверка «%s» не прошла: %s", name, exc)
                result[name] = False
        return result

    async def _delete(self, message_id) -> None:
        if not message_id:
            return
        try:
            await self._call(
                "deleteMessage", {"chat_id": self.chat_id, "message_id": message_id}
            )
        except (RuntimeError, aiohttp.ClientError):
            pass  # не удалилось — не беда, это одно служебное сообщение

    async def _call(self, method: str, payload: dict) -> dict:
        url = API_URL.format(token=self.token, method=method)
        async with self.session.post(url, json=payload) as resp:
            body = await resp.json(content_type=None)
            if not body.get("ok"):
                raise RuntimeError(body.get("description", f"HTTP {resp.status}"))
            return body.get("result", {})

    async def send_gift(self, gift: Gift, matched: bool, owner=None) -> None:
        await self.send_text(format_gift(gift, matched, owner, self.emoji))

    async def send_listing(
        self, listing, owner=None, floor_ton=None, profile=None, price_ton=None,
        floor_stars=None,
    ) -> None:
        from card import build_keyboard, format_card

        # Личная тема: карточка уходит владельцу в личку, а в группу — нет.
        # Там она полная: ни прятать продавца, ни занимать лот не от кого
        private = bool(getattr(profile, "private", False)) and self.private_chat_id
        if getattr(profile, "private", False) and not self.private_chat_id:
            logger.warning(
                "Тема «%s» помечена личной, но некуда слать — отправляю в группу",
                getattr(profile, "name", "?"),
            )

        # Темы, которые VIP не забирает, идут полными всегда
        free = bool(getattr(profile, "vip_free", False))
        vip_until = "" if private or free else self.vip_until()
        text = format_card(
            listing, owner, price_ton, profile,
            emoji=self.emoji, brand=self.brand, timezone=self.timezone,
            floor_stars=floor_stars, floor_ton=floor_ton,
            offer_discount=self.offer_discount, vip_until=vip_until,
        )
        chat_id = getattr(profile, "chat_id", "") or self.chat_id
        thread_id = getattr(profile, "thread_id", None)
        if private:
            chat_id, thread_id = self.private_chat_id, None

        markup = build_keyboard(
            listing, self.emoji, self.button_text,
            claim=self.claim_mode and not private,
            seller=getattr(owner, "username", "") or "",
            vip=bool(vip_until),
        )
        await self.send_text(
            text, chat_id=chat_id, thread_id=thread_id, reply_markup=markup
        )

        # Копии в другие чаты: та же находка и та же кнопка захвата. Лот один,
        # и займёт его тот, кто нажал первым: второму бот ответит «уже занят»
        for extra_chat, extra_thread in getattr(profile, "mirror", ()) or ():
            await self.send_text(
                text, chat_id=extra_chat, thread_id=extra_thread, reply_markup=markup
            )

    async def send_text(
        self,
        text: str,
        chat_id: str = "",
        thread_id: int | None = None,
        reply_markup: dict | None = None,
    ) -> bool:
        """True — Telegram принял сообщение."""
        if not self.premium_emoji:
            text = strip_custom_emoji(text)  # боту их слать нельзя, знаем со старта
        payload = {
            # Служебное уходит хозяину, карточки — туда, куда просят явно
            "chat_id": chat_id or self.service_chat_id or self.chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": False,
            # Без звука: карточек много, каждая не должна дёргать уведомлением
            "disable_notification": self.silent,
        }
        if thread_id is not None:
            payload["message_thread_id"] = thread_id
        if not (reply_markup or {}).get("inline_keyboard"):
            reply_markup = None  # пустую клавиатуру Telegram слать незачем
        if reply_markup is not None:
            from card import plain_keyboard

            payload["reply_markup"] = (
                reply_markup if self.fancy_buttons else plain_keyboard(reply_markup)
            )
        delay = 1.0
        for attempt in range(1, 5):
            try:
                async with self.session.post(self.url, json=payload) as resp:
                    body = await resp.json(content_type=None)
                    if resp.status == 200 and body.get("ok"):
                        return True
                    if resp.status == 429:
                        retry_after = float(
                            body.get("parameters", {}).get("retry_after", delay)
                        )
                        await asyncio.sleep(retry_after)
                        continue
                    description = str(body.get("description", ""))
                    if reply_markup is not None and _button_rejected(description):
                        payload["reply_markup"] = _retry_markup(
                            reply_markup, description, self
                        )
                        continue
                    if _emoji_rejected(description) and "tg-emoji" in payload["text"]:
                        # Премиум-эмодзи доступны не каждому боту — шлём без них
                        logger.warning(
                            "Премиум-эмодзи не разрешены боту (%s), отправляю обычными",
                            description,
                        )
                        payload["text"] = strip_custom_emoji(payload["text"])
                        continue
                    logger.error("Telegram отказал: %s %s", resp.status, body)
                    if resp.status < 500:
                        return False
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                logger.warning("Не отправил уведомление (%s/4): %s", attempt, exc)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30)
        return False


def profile_badge(profile) -> str:
    """Эмодзи перед названием темы: премиум, если задан id, иначе обычный."""
    emoji = getattr(profile, "emoji", "") or ""
    emoji_id = getattr(profile, "emoji_id", "") or ""
    if not emoji:
        return ""
    if emoji_id:
        # Если бот не вправе слать премиум-эмодзи, send_text повторит без тега
        return f'<tg-emoji emoji-id="{html.escape(emoji_id)}">{emoji}</tg-emoji> '
    return f"{emoji} "


def strip_custom_emoji(text: str) -> str:
    """Убираем теги премиум-эмодзи, оставляя сами символы."""
    return CUSTOM_EMOJI_RE.sub(r"\1", text)


def _attr(name: str, value: str, rarity: str) -> str:
    if not value:
        return ""
    rarity_part = f" <i>({html.escape(rarity)})</i>" if rarity else ""
    return f"{name}: <b>{html.escape(value)}</b>{rarity_part}\n"


def format_gift(gift: Gift, matched: bool, owner=None, emoji=None) -> str:
    from card import EmojiSet

    emoji = emoji or EmojiSet.load()
    key, title = ("ok", "СОВПАДЕНИЕ") if matched else ("gift", "Новый апгрейд")
    head = f"{emoji.render(key)} <b>{title}</b>\n\n"
    text = head + f"<a href=\"{gift.url}\">{html.escape(gift.title)}</a>\n\n"
    text += _attr("Модель", gift.model, gift.model_rarity)
    text += _attr("Фон", gift.backdrop, gift.backdrop_rarity)
    text += _attr("Символ", gift.symbol, gift.symbol_rarity)
    if gift.quantity:
        text += f"Выпущено: {html.escape(gift.quantity)}\n"
    if gift.owner:
        text += f"Владелец: {html.escape(gift.owner)}"
        if gift.owner_username:
            text += f" (@{html.escape(gift.owner_username)})"
        text += "\n"
    if owner is not None:
        level = owner.level if owner.level is not None else "?"
        text += f"Подарков у владельца: <b>{owner.nft_gifts}</b>, уровень: <b>{level}</b>\n"
    return text
