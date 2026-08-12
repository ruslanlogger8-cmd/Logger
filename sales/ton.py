"""Проверка входящих переводов TON.

Клиент отправляет сумму на кошелёк и пишет в комментарий код заказа. Здесь
читаем последние входящие транзакции и ищем совпадение по коду и сумме.
Формат ответа у toncenter и tonapi разный, поэтому разбираем защитно.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

import aiohttp

logger = logging.getLogger(__name__)

NANO = 1_000_000_000
DEFAULT_API = "https://toncenter.com/api/v2/getTransactions"


@dataclass(frozen=True)
class Payment:
    comment: str
    amount_ton: float
    source: str = ""


class TonWatcher:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        wallet: str,
        api_url: str = DEFAULT_API,
        api_key: str = "",
        limit: int = 50,
    ) -> None:
        self.session = session
        self.wallet = wallet
        self.api_url = api_url or DEFAULT_API
        self.api_key = api_key
        self.limit = limit

    async def incoming(self) -> list[Payment]:
        """Последние входящие переводы. Пустой список — не смогли прочитать."""
        params = {"address": self.wallet, "limit": str(self.limit)}
        headers = {"X-API-Key": self.api_key} if self.api_key else {}

        try:
            async with self.session.get(
                self.api_url, params=params, headers=headers
            ) as resp:
                if resp.status != 200:
                    logger.warning("TON API ответил %s", resp.status)
                    return []
                body = await resp.json(content_type=None)
        except (aiohttp.ClientError, ValueError) as exc:
            logger.warning("TON API недоступен: %s", exc)
            return []

        return parse_payments(body)

    async def find(self, code: str, min_amount: float) -> Payment | None:
        """Перевод с нужным комментарием и суммой не меньше требуемой."""
        for payment in await self.incoming():
            if payment.comment.strip().upper() == code.upper():
                if payment.amount_ton + 1e-9 >= min_amount:
                    return payment
                logger.info(
                    "Заказ %s: пришло %.4f TON, нужно %.4f",
                    code, payment.amount_ton, min_amount,
                )
        return None


def parse_payments(body) -> list[Payment]:
    """Достаём входящие переводы из ответа toncenter или tonapi."""
    if not isinstance(body, dict):
        return []

    items = body.get("result")
    if isinstance(items, dict):  # tonapi отдаёт объект со списком
        items = items.get("transactions", [])
    if not isinstance(items, list):
        items = body.get("transactions", [])
    if not isinstance(items, list):
        return []

    payments: list[Payment] = []
    for item in items:
        payment = _to_payment(item)
        if payment is not None:
            payments.append(payment)
    return payments


def _to_payment(item) -> Payment | None:
    if not isinstance(item, dict):
        return None

    incoming = item.get("in_msg")
    if not isinstance(incoming, dict):
        return None

    amount = _amount_ton(incoming)
    if amount is None or amount <= 0:
        return None

    comment = _comment(incoming)
    source = incoming.get("source")
    if isinstance(source, dict):
        source = source.get("address", "")
    return Payment(comment=comment or "", amount_ton=amount, source=str(source or ""))


def _amount_ton(message: dict) -> float | None:
    value = message.get("value")
    if isinstance(value, dict):  # некоторые API кладут сумму объектом
        value = value.get("value") or value.get("amount")
    try:
        nanotons = int(value)
    except (TypeError, ValueError):
        return None
    return nanotons / NANO


def _comment(message: dict) -> str:
    """Комментарий лежит в message, decoded_body.text или decoded_op_name."""
    for key in ("message", "comment", "text"):
        value = message.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()

    decoded = message.get("decoded_body")
    if isinstance(decoded, dict):
        text = decoded.get("text") or decoded.get("comment")
        if isinstance(text, str):
            return text.strip()

    body = message.get("msg_data")
    if isinstance(body, dict):
        text = body.get("text")
        if isinstance(text, str):
            return text.strip()
    return ""
