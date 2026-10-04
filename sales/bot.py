"""Бот продажи доступа: тарифы, оплата звёздами и TON, выдача инвайта."""
from __future__ import annotations

import asyncio
import html
import logging
import re
from contextlib import suppress
from time import monotonic

from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    CallbackQuery,
    ErrorEvent,
    LabeledPrice,
    Message,
    PreCheckoutQuery,
)

from sales.access import AccessManager
from sales.claims import ClaimStore
from sales.store import SalesStore
from sales.tariffs import MAX_CUSTOM_DAYS, Tariff, custom_tariff, find_tariff, load_tariffs
from sales.ton import TonWatcher

logger = logging.getLogger(__name__)

router = Router()
TON_POLL_INTERVAL = 30
VIP_POLL_INTERVAL = 60  # VIP берут на час — сроки проверяем чаще подписок
BACKUP_INTERVAL = 600   # копия подписок: чаще незачем, реже — жалко потерять
CAST_DELAY = 0.05       # пауза между сообщениями рассылки: ~20 в секунду
# Метка диплинка: t.me/bot?start=team открывает сразу экран тимы
TEAM_START = "team"
# Как часто напоминать админу о заявках в тиму, которые ждут ответа
TEAM_REMIND_INTERVAL = 3600
# Слаг в карточке идёт отдельной строкой в <code>…</code>
SLUG_RE = re.compile(r"<code>([A-Za-z0-9]+-\d+)</code>")


class Journal(BaseMiddleware):
    """Пишет в базу каждое действие в боте: нажатие кнопки и сообщение.

    Логгер должен помнить всё: кто что просил, на что жал и чем это кончилось.
    Журнал ведётся до обработчика, поэтому не теряется даже если тот упадёт.
    """

    def __init__(self, sales: "SalesBot") -> None:
        self.sales = sales

    async def __call__(self, handler, event, data):
        try:
            user = getattr(event, "from_user", None)
            if user is not None:
                if isinstance(event, CallbackQuery):
                    kind, detail = "button", event.data or ""
                else:
                    detail = (getattr(event, "text", "") or
                              getattr(event, "caption", "") or "")
                    kind = "message"
                self.sales.store.save_event(
                    user.id, kind, detail, user.username or ""
                )
        except Exception as exc:  # журнал не имеет права мешать работе
            logger.debug("Журнал не записал: %s", exc)
        return await handler(event, data)


class SalesBot:
    def __init__(self, config, storage_path, http_session) -> None:
        self.config = config
        self.bot = Bot(token=config.sales_bot_token or config.bot_token)
        self.dispatcher = Dispatcher()
        self.storage_path = storage_path  # там же лежат признаки показанных лотов
        self.store = SalesStore(storage_path)
        self.claims = ClaimStore(storage_path)
        self.username = ""  # заполняется на старте, нужен для подсказок
        self.awaiting_days: set[int] = set()  # кто вводит свой срок
        self.awaiting_text: set[int] = set()  # кто меняет текст продавцу
        self.awaiting_ad: set[int] = set()    # кто прислал оплату и пишет рекламу
        self.awaiting_team: set[int] = set()  # кто пишет заявку в тиму
        self.awaiting_deal: set[int] = set()  # админ вводит ник продавца, который продал
        # Вход в аккаунт логгера прямо из бота: id админа -> шаг входа
        self.pending_login: dict[int, dict] = {}
        # Кто выполняет задание: id -> выбранный уровень (task:week и прочие)
        self.awaiting_task: dict[int, str] = {}
        # Админ набирает рассылку: id админа -> текст, ждущий подтверждения
        self.pending_cast: dict[int, tuple[str, str]] = {}
        # Админ набирает пост в группу: id админа -> текст
        self.pending_post: dict[int, tuple[str, str]] = {}
        # Каким себя видит админ: admin | user (подписчик) | guest (без подписки).
        # Нужно, чтобы хозяин бота посмотрел на меню глазами покупателя
        self.admin_view: dict[int, str] = {}
        self.awaiting_admin: dict[int, str] = {}  # админ вводит данные для действия
        # Кому админ сейчас выдаёт доступ: id админа -> (user_id, ник)
        self.pending_grant: dict[int, tuple[int, str]] = {}
        # Кому админ сейчас выдаёт VIP: id админа -> (user_id, ник)
        self.pending_vip: dict[int, tuple[int, str]] = {}
        self.resolver = None  # userbot: только он умеет находить людей по нику
        self.market = None    # обход маркета: из него берём счётчики для панели
        self.vip_free_topics: set[str] = set()  # темы, которые VIP не забирает
        self.last_backup = ""  # последняя сохранённая выписка подписок
        self.tariffs = load_tariffs(raw_json=config.tariffs_json)
        self.access = AccessManager(self.bot, config.invite_chat_id, self.store)
        self.ton = TonWatcher(
            http_session,
            wallet=config.ton_wallet,
            api_url=config.ton_api_url,
            api_key=config.ton_api_key,
        )
        self.dispatcher["sales"] = self
        self.dispatcher.include_router(router)
        # Журнал вешаем на вход: он пишет всё, что вообще пришло боту
        journal = Journal(self)
        self.dispatcher.message.outer_middleware(journal)
        self.dispatcher.callback_query.outer_middleware(journal)
        # Синие кнопки с премиум-иконками; после отказа — обычные, но не навсегда
        self._fancy_off_at = 0.0

    @property
    def fancy_menu(self) -> bool:
        """Оформлять ли кнопки меню. Откат после отказа сам сходит на нет.

        Разовый отказ Telegram раньше гасил оформление до перезапуска — и цвет
        пропадал у всего бота из-за одной неудачной отправки.
        """
        from button_style import RETRY_SECONDS

        if self._fancy_off_at and monotonic() - self._fancy_off_at >= RETRY_SECONDS:
            self._fancy_off_at = 0.0
        return not self._fancy_off_at

    @fancy_menu.setter
    def fancy_menu(self, value: bool) -> None:
        self._fancy_off_at = 0.0 if value else monotonic()

    @property
    def emoji(self):
        return getattr(self, "_emoji", None)

    def attach_emoji(self, emoji) -> None:
        self._emoji = emoji

    def attach_profiles(self, profiles) -> None:
        """Темы логгера: из них берём те, что доступны всем даже при VIP."""
        self.vip_free_topics = {
            p.name for p in profiles or [] if getattr(p, "vip_free", False)
        }
        if self.vip_free_topics:
            logger.info(
                "VIP не забирает темы: %s", ", ".join(sorted(self.vip_free_topics))
            )

    def attach_market(self, market) -> None:
        """Обход маркета: по его счётчикам панель объясняет, почему логов нет."""
        self.market = market

    def attach_resolver(self, client) -> None:
        """Userbot для поиска по @нику: боту такое Telegram не разрешает."""
        self.resolver = client

    async def find_user(self, raw: str) -> tuple[int, str] | None:
        """Из @ника или числового id — (user_id, ник). None — не нашли."""
        raw = raw.strip()
        if raw.lstrip("-").isdigit():
            return int(raw), ""

        name = raw.lstrip("@").split("/")[-1]
        if not name or self.resolver is None:
            return None
        try:
            entity = await self.resolver.get_entity(name)
        except Exception as exc:
            logger.info("Ник %s не нашёлся: %s", name, exc)
            return None
        user_id = getattr(entity, "id", None)
        if not isinstance(user_id, int):
            return None
        return user_id, getattr(entity, "username", "") or name

    async def send_claim_card(self, user_id: int, slug: str, source) -> bool:
        """Карточка занятого лота в личку. False — бот не может писать этому человеку."""
        from card import EmojiSet

        emoji = self.emoji or EmojiSet.load()
        head = f"{emoji.render('ok')} <b>Вы успешно заняли лот</b>\n\n"
        tail = f"\n\nhttps://t.me/nft/{slug}\n\n"

        from pitch import pitch_block

        signals = self._signals(slug)
        template = self.store.get_pitch(user_id)
        # Ник берём из базы, а если её нет — из самой карточки: кнопка
        # «Написать» должна быть у занявшего в любом случае
        from card import seller_from_card

        seller = (signals or {}).get("seller") or seller_from_card(source.html_text)
        tail += (
            f"{emoji.render('info')} <b>Что написать продавцу</b> "
            "<i>(нажми, чтобы скопировать)</i>\n"
            f"{pitch_block(slug, template)}\n\n"
        )
        try:
            await self.bot.send_message(
                user_id,
                head + source.html_text + tail.rstrip(),
                parse_mode="HTML",
                reply_markup=_as_markup(claim_keyboard(
                    self, slug, seller=seller, template=template,
                )),
            )
        except Exception as exc:
            logger.info("Не написал %s в личку: %s", user_id, exc)
            return False
        return True

    async def send_seller_link(self, user_id: int, slug: str) -> bool:
        """Данные продавца тому, кто занял лот: текст и кнопка «Написать»."""
        from card import EmojiSet

        emoji = self.emoji or EmojiSet.load()
        signals = self._signals(slug) or {}
        seller = signals.get("seller") or ""
        template = self.store.get_pitch(user_id)

        from pitch import pitch_block

        text = (
            f"{emoji.render('gift')} <b>Ваш лот</b>\n\n"
            f"https://t.me/nft/{slug}\n\n"
            f"{emoji.render('info')} <b>Что написать продавцу</b> "
            "<i>(нажми, чтобы скопировать)</i>\n"
            f"{pitch_block(slug, template)}"
        )
        try:
            await self.bot.send_message(
                user_id, text, parse_mode="HTML",
                reply_markup=_as_markup(
                    claim_keyboard(self, slug, seller=seller, template=template)
                ),
            )
        except Exception as exc:
            logger.info("Данные по %s не отправил %s: %s", slug, user_id, exc)
            return False
        return True

    def _signals(self, slug: str) -> dict | None:
        """Признаки лота из базы: из них собираются текст и кнопка на продавца."""
        from storage import Storage

        try:
            storage = Storage(self.storage_path)
        except Exception as exc:  # база занята или ещё не создана — не мешаем
            logger.info("Признаки лота не прочитал: %s", exc)
            return None
        try:
            return storage.signals_of([slug]).get(slug)
        finally:
            storage.close()

    def is_admin(self, user_id: int) -> bool:
        return user_id in self.config.admin_ids

    def view_mode(self, user_id: int) -> str:
        """Каким себя видит админ: admin, user или guest. Остальные — user."""
        if not self.is_admin(user_id):
            return "user"
        return self.admin_view.get(user_id, "admin")

    def acts_as_admin(self, user_id: int) -> bool:
        """Права админа прямо сейчас. В режиме покупателя он их складывает."""
        return self.view_mode(user_id) == "admin" and self.is_admin(user_id)

    def has_access(self, user_id: int) -> bool:
        """Администратору подписка не нужна — доступ у него по определению.

        Кроме случая, когда он сам переключился в режим гостя: тогда бот ведёт
        себя с ним как с человеком без подписки, иначе проверить витрину нечем.
        """
        if self.is_admin(user_id):
            mode = self.view_mode(user_id)
            if mode != "guest":
                return True
        subscription = self.store.get(user_id)
        return bool(subscription and subscription.active())

    def tariff_by_id(self, tariff_id: str) -> Tariff | None:
        """Обычный тариф либо свой срок вида custom14."""
        found = find_tariff(self.tariffs, tariff_id)
        if found is not None:
            return found
        if tariff_id.startswith("custom"):
            days = tariff_id[len("custom"):]
            if days.isdigit():
                return custom_tariff(int(days), self.tariffs)
        return None

    # --- копия подписок ---

    @property
    def backup_chat(self) -> int | str:
        """Куда класть копию: заданный чат либо личка первого админа."""
        # getattr, а не точка: config со старой сборки этого поля не знает,
        # и падать из-за него логгеру незачем
        chat = getattr(self.config, "backup_chat_id", "")
        if chat:
            return chat
        admins = getattr(self.config, "admin_ids", None) or []
        return admins[0] if admins else 0

    async def save_backup(self, force: bool = False) -> bool:
        """Закрепить свежую выписку. False — сохранять было нечего или некуда."""
        try:
            from sales.backup import dump
        except ImportError:  # файл не залили — это не повод ронять логгер
            logger.warning("Нет sales/backup.py — копия подписок не делается")
            return False

        chat = self.backup_chat
        if not chat:
            return False

        if not hasattr(self.store, "export_rows"):
            logger.warning("Старый sales/store.py — копия подписок не делается")
            return False

        data = self.store.export_rows()
        if not data["subs"] and not data["vips"]:
            return False

        text = dump(data)
        if not force and text == self.last_backup:
            return False  # ничего не изменилось — не мусорим сообщениями

        try:
            sent = await self.bot.send_message(
                chat, text, parse_mode="HTML", disable_notification=True
            )
            await self.bot.pin_chat_message(
                chat, sent.message_id, disable_notification=True
            )
        except Exception as exc:
            logger.warning("Копию подписок не сохранил: %s", exc)
            return False

        self.last_backup = text
        logger.info(
            "Копия подписок закреплена: %s подписок, %s VIP",
            len(data["subs"]), len(data["vips"]),
        )
        return True

    async def load_backup(self, force: bool = False) -> tuple[int, int]:
        """Развернуть копию из закреплённого сообщения. (подписок, VIP)."""
        try:
            from sales.backup import parse
        except ImportError:
            logger.warning("Нет sales/backup.py — копию подписок не читаю")
            return 0, 0

        chat = self.backup_chat
        if not chat:
            return 0, 0
        if not hasattr(self.store, "has_subscribers"):
            logger.warning("Старый sales/store.py — копию подписок не читаю")
            return 0, 0
        if not force and self.store.has_subscribers():
            return 0, 0  # база жива, копию трогать незачем

        try:
            info = await self.bot.get_chat(chat)
        except Exception as exc:
            logger.warning("Копию подписок не прочитал: %s", exc)
            return 0, 0

        pinned = getattr(info, "pinned_message", None)
        data = parse(getattr(pinned, "text", "") or "") if pinned else None
        if not data:
            logger.info("Копии подписок нет — начинаем с чистой базы")
            return 0, 0

        subs, vips = self.store.import_rows(data)
        logger.info("Из копии восстановлено: подписок %s, VIP %s", subs, vips)
        if subs or vips:
            self.notify_admins(
                f"После обновления восстановил подписки: {subs}, VIP: {vips}"
            )
        return subs, vips

    def schedule_backup(self) -> None:
        """Сохранить копию, не задерживая ответ человеку."""
        asyncio.create_task(self._safe_backup())

    async def _safe_backup(self) -> None:
        try:
            await self.save_backup()
        except Exception as exc:
            logger.warning("Копию подписок не сохранил: %s", exc)

    async def _watch_backup(self) -> None:
        """Копия подписок обновляется сама — вспоминать о ней не нужно."""
        while True:
            try:
                await self.save_backup()
            except Exception as exc:
                logger.exception("Сохранение подписок сорвалось: %s", exc)
            await asyncio.sleep(BACKUP_INTERVAL)

    async def run(self) -> None:
        me = await self.bot.get_me()
        self.username = me.username or ""
        logger.info(
            "Бот продаж @%s: тарифов %s, кошелёк %s",
            me.username, len(self.tariffs), self.config.ton_wallet or "не задан",
        )
        try:
            await self.load_backup()
        except Exception as exc:
            # Копия подписок — удобство, а не условие работы. Что бы с ней ни
            # случилось (нет файла, старая база, нет метода), бот идёт дальше
            logger.warning("Копию подписок не развернул: %s", exc)
        await asyncio.gather(
            self.dispatcher.start_polling(self.bot, handle_signals=False),
            self.access.run(),
            self._watch_ton(),
            self._watch_vip(),
            self._watch_backup(),
            self._watch_team(),
        )

    async def _watch_team(self) -> None:
        """Напоминаем про заявки в тиму, пока на них не ответили.

        Заявка лежит в базе и никуда не денется, но человек ждёт ответа —
        поэтому о непрочитанных напоминаем, а не молчим.
        """
        from card import EmojiSet

        while True:
            await asyncio.sleep(TEAM_REMIND_INTERVAL)
            try:
                waiting = self.store.team_list("review")
            except Exception as exc:
                logger.warning("Заявки в тиму не прочитал: %s", exc)
                continue
            if not waiting:
                continue

            emoji = self.emoji or EmojiSet.load()
            names = ", ".join(member.mention for member in waiting[:5])
            for admin in self.config.admin_ids:
                await self._safe_send(
                    admin,
                    f"{emoji.render('users')} <b>Заявки в тиму ждут ответа: "
                    f"{len(waiting)}</b>\n\n"
                    f"{emoji.render('user')} {html.escape(names)}\n"
                    f"{emoji.render('info')} Открой /admin, раздел «Топ тима», "
                    "и нажми «Принять» или «Отклонить».",
                    parse_mode="HTML",
                )

    async def _watch_ton(self) -> None:
        """Ищем оплаченные TON-заказы и выдаём доступ."""
        if not self.config.ton_wallet:
            logger.info("TON-кошелёк не задан, приём TON выключен")
            return

        while True:
            try:
                for order in self.store.pending_orders("ton"):
                    payment = await self.ton.find(order.code, order.amount)
                    if payment is None:
                        continue
                    if not self.store.mark_paid(order.code):
                        continue  # кто-то уже закрыл заказ
                    from sales.ads import is_ad_plan
                    from sales.vip import is_vip_plan

                    if is_vip_plan(order.tariff):
                        await self._deliver_vip(order.user_id, order.tariff, "TON")
                    elif is_ad_plan(order.tariff):
                        await self._deliver_ad(order.user_id, order.tariff, "TON")
                    else:
                        await self._deliver(order.user_id, order.tariff, "TON")
            except Exception as exc:
                logger.exception("Проверка TON сорвалась: %s", exc)
            await asyncio.sleep(TON_POLL_INTERVAL)

    async def _watch_vip(self) -> None:
        """Сроки VIP короткие, поэтому смотрим их отдельно от подписок."""
        while True:
            try:
                for vip in self.store.expired_vip():
                    self.store.mark_vip_notified(vip.user_id)
                    logger.info("VIP закончился у %s", vip.user_id)
                    await self._safe_send(
                        vip.user_id,
                        "VIP-место освободилось — твоё время вышло. "
                        "Взять снова: /start",
                    )
            except Exception as exc:
                logger.exception("Проверка VIP сорвалась: %s", exc)
            await asyncio.sleep(VIP_POLL_INTERVAL)

    async def _deliver_vip(self, user_id: int, plan_id: str, method: str) -> None:
        """Оплачен VIP: выдаём место и говорим, до какого времени оно занято."""
        from sales.vip import plan_by_id

        plan = plan_by_id(plan_id)
        if plan is None:
            logger.error("Оплачен неизвестный VIP %s", plan_id)
            return

        # Место одно, но за деньги его никому не отдаём обратно: если пока шла
        # оплата место занял другой, VIP всё равно выдаём — звёзды не вернуть
        busy = [vip for vip in self.store.vip_holders() if vip.user_id != user_id]
        known = self.store.known_user(user_id)
        username = known.username if known else ""

        vip = self.store.grant_vip(
            user_id, plan.hours, username=username, source=method.lower()
        )
        until = vip.until_label(self.config.timezone)

        from card import EmojiSet

        emoji = self.emoji or EmojiSet.load()
        await self._safe_send(
            user_id,
            f"{emoji.render('taken')} <b>VIP-место твоё {until}</b>\n\n"
            f"{emoji.render('ok')} Логи в группе идут без ника и без ссылки\n"
            f"{emoji.render('ok')} Занять лот можешь только ты\n"
            f"{emoji.render('ok')} Данные продавца придут сюда, в личку",
            parse_mode="HTML",
        )
        logger.info("VIP %s: %s (%s)", user_id, plan.id, method)
        self.schedule_backup()
        note = " (место было занято другим!)" if busy else ""
        self.notify_admins(f"VIP {method}: {user_id}, {plan.name}, {until}{note}")

    async def _deliver(self, user_id: int, tariff_id: str, method: str) -> None:
        """Продлеваем подписку и шлём ссылку на вход."""
        tariff = self.tariff_by_id(tariff_id)
        if tariff is None:
            logger.error("Оплачен неизвестный тариф %s", tariff_id)
            return

        subscription = self.store.grant(user_id, tariff.id, tariff.days)
        try:
            invite = await self.access.issue_invite()
        except Exception as exc:
            logger.exception("Не выдал инвайт %s: %s", user_id, exc)
            await self.bot.send_message(
                user_id,
                "Оплата принята, но ссылку выдать не вышло. Напиши администратору.",
            )
            self.notify_admins(f"Не выдал инвайт {user_id}: {exc}")
            return

        from card import EmojiSet

        emoji = self.emoji or EmojiSet.load()
        # Покупать больше нечего — вместо тарифов даём вход и кабинет
        await _reply(
            lambda text, **kw: self.bot.send_message(user_id, text, **kw), self,
            f"{emoji.render('party')} <b>Оплата получена</b> ({method})\n\n"
            f"{emoji.render('gift')} Тариф: <b>{html.escape(tariff.name)}</b>\n"
            f"{emoji.render('clock')} Доступ: <b>{subscription.left_label()}</b>\n\n"
            f"{emoji.render('link')} Ссылка на вход (одноразовая, живёт час):\n{invite}\n\n"
            f"{emoji.render('info')} Дальше всё в меню: свой текст продавцу, "
            "занятые лоты, VIP-место.",
            {"inline_keyboard": [
                [_button(self, "link", "Ссылка для входа", callback_data="join")],
                [_button(self, "note", "Мой текст", callback_data="text")],
                [_button(self, "back", "В меню", callback_data="menu")],
            ]},
        )
        logger.info("Выдал доступ %s по тарифу %s (%s)", user_id, tariff.id, method)
        self.schedule_backup()
        self.notify_admins(
            f"Оплата {method}: {user_id}, тариф {tariff.name}"
        )

    async def _deliver_ad(self, user_id: int, plan_id: str, method: str) -> None:
        """Реклама оплачена: бронируем место и просим текст поста."""
        from card import EmojiSet
        from sales.ads import MAX_AD_LEN, plan_by_id

        plan = plan_by_id(plan_id)
        if plan is None:
            logger.error("Оплачено неизвестное размещение %s", plan_id)
            return

        known = self.store.known_user(user_id)
        ad = self.store.create_ad(
            user_id, plan.id, method.lower(), known.username if known else ""
        )
        self.awaiting_ad.add(user_id)
        self.store.set_pending(user_id, "ad")

        emoji = self.emoji or EmojiSet.load()
        await self._safe_send(
            user_id,
            f"{emoji.render('party')} <b>Оплата получена</b> ({method})\n\n"
            f"{emoji.render('messages')} Размещение: <b>{html.escape(plan.name)}</b>, "
            f"{plan.term}\n\n"
            f"{emoji.render('note')} Пришли пост одним сообщением "
            f"(до {MAX_AD_LEN} символов). Можно картинку с подписью, "
            "ссылки и эмодзи.",
            parse_mode="HTML",
        )
        logger.info("Реклама %s оплачена: %s (%s)", ad.id, plan.id, method)
        self.notify_admins(f"Реклама {method}: {user_id}, {plan.name} — ждём текст")

    async def publish_ad(self, ad) -> tuple[int, int]:
        """Рассылаем пост всем, кто писал боту. Вернём: дошло, не дошло.

        В личке рекламу читают, в ленте группы она тонет между карточками —
        поэтому размещение идёт именно в бота.
        """
        from sales.ads import plan_by_id

        plan = plan_by_id(ad.plan)
        return await broadcast(
            self, ad.text, pin=bool(plan and plan.pin),
            photo_id=getattr(ad, "photo_id", ""),
        )

    def notify_admins(self, text: str) -> None:
        for admin in self.config.admin_ids:
            asyncio.create_task(self._safe_send(admin, text))

    async def _safe_send(self, chat_id: int, text: str, **fields) -> None:
        try:
            await self.bot.send_message(chat_id, text, **fields)
        except Exception:
            pass


def emoji_set(sales: "SalesBot" = None):
    from card import EmojiSet

    return (sales.emoji if sales else None) or EmojiSet.load()


def badge(sales: "SalesBot", key: str) -> str:
    """Премиум-значок из набора."""
    return emoji_set(sales).render(key)


def plain_badge(sales: "SalesBot", key: str) -> str:
    """Обычный символ — для кнопок, где разметка не работает."""
    return emoji_set(sales).plain(key)


def _button(sales: "SalesBot", key: str, text: str, **fields) -> dict:
    """Кнопка меню: синяя (primary), с премиум-иконкой из набора.

    Без премиум-id значок уходит обычным символом в текст. Отказ Telegram от
    оформления обрабатывает `_reply` — там же откат на простые кнопки.
    """
    from button_style import STYLE

    emoji = emoji_set(sales)
    button = {"text": text, **fields}
    symbol, emoji_id = emoji.mapping.get(key, ("", ""))
    if emoji_id and STYLE.icons:
        button["icon_custom_emoji_id"] = emoji_id
    elif symbol:
        button["text"] = f"{symbol} {text}".strip()
    if STYLE.link:
        button["style"] = STYLE.link
    return button


async def _reply(sender, sales: "SalesBot", text: str, payload: dict) -> None:
    """Отправка меню: сперва с оформлением, при отказе кнопок — без него."""
    from card import plain_keyboard
    from notifier import _button_rejected

    attempts = [payload] if sales.fancy_menu else []
    attempts.append(plain_keyboard(payload))

    last = None
    for variant in attempts:
        try:
            await sender(text, reply_markup=_as_markup(variant), parse_mode="HTML")
            return
        except Exception as exc:
            last = exc
            if not _button_rejected(str(exc)):
                raise
            if sales.fancy_menu:
                sales.fancy_menu = False
                logger.warning("Оформление кнопок не принято (%s), шлю обычные", exc)
    raise last


def claim_keyboard(
    sales: "SalesBot", slug: str, seller: str = "", template: str = ""
) -> dict:
    """Кнопки под карточкой занятого лота: подарок и диалог с продавцом."""
    from pitch import chat_url

    # Ссылка на подарок: по ней сразу видно, о каком лоте речь
    row = [_button(sales, "gift", "Подарок", url=f"https://t.me/nft/{slug}")]
    if seller:
        # Ник знаем — открываем диалог в один тап, с уже вписанным сообщением
        row.append(_button(
            sales, "messages", f"Написать @{seller}",
            url=chat_url(seller, slug, template),
        ))
    return {"inline_keyboard": [row]}


def team_link_button(sales: "SalesBot") -> dict | None:
    """Кнопка «ТОП ТИМА — вход» под постом: и в группе, и в личке.

    Ведёт ссылкой в бота с меткой, поэтому работает откуда угодно — в группе
    callback чужому боту не нажать.
    """
    if not getattr(sales, "username", ""):
        return None

    from button_style import STYLE

    button = _button(
        sales, "party", "ТОП ТИМА — вход",
        url=f"https://t.me/{sales.username}?start={TEAM_START}",
    )
    if STYLE.active:
        button["style"] = STYLE.active
    return button


def post_keyboard(sales: "SalesBot", with_team: bool) -> dict | None:
    """Клавиатура под постом хозяина: только вход в тиму, если он нужен."""
    if not with_team:
        return None
    button = team_link_button(sales)
    return {"inline_keyboard": [[button]]} if button else None


def team_button(sales: "SalesBot") -> dict:
    """Тима — главное предложение бота, поэтому кнопка зелёная и первая."""
    from button_style import STYLE

    button = _button(sales, "party", "ТОП ТИМА — вход", callback_data="team")
    if STYLE.active:
        button["style"] = STYLE.active
    return button


def tariffs_keyboard(tariffs: list[Tariff], sales: "SalesBot" = None) -> dict:
    rows = [[team_button(sales)]]
    rows += [
        [_button(sales, "star", f"{tariff.name} — {tariff.price_label()}",
                 callback_data=f"buy:{tariff.id}")]
        for tariff in tariffs
    ]
    rows.append([_button(sales, "clock", "Свой срок", callback_data="custom")])
    rows.append([_button(sales, "taken", "VIP-место", callback_data="vip")])
    rows.append([_button(sales, "note", "Мой текст", callback_data="text")])
    rows.append([_button(sales, "grant", "Вход за задание", callback_data="task")])
    rows.append([_button(sales, "messages", "Реклама в боте", callback_data="ads")])
    rows.append([_button(sales, "ok", "Тест", callback_data="test")])
    return {"inline_keyboard": rows}


def menu_keyboard(sales: "SalesBot") -> dict:
    """Кабинет оплатившего: покупать больше нечего, кнопок продажи нет."""
    return {"inline_keyboard": [
        [team_button(sales)],
        [_button(sales, "link", "Ссылка для входа", callback_data="join")],
        [
            _button(sales, "clock", "Продлить", callback_data="shop"),
            _button(sales, "taken", "VIP-место", callback_data="vip"),
        ],
        [
            _button(sales, "note", "Мой текст", callback_data="text"),
            _button(sales, "gift", "Мои лоты", callback_data="my"),
        ],
        [
            _button(sales, "grant", "Вход за задание", callback_data="task"),
            _button(sales, "messages", "Реклама", callback_data="ads"),
        ],
        [_button(sales, "ok", "Тест", callback_data="test")],
    ]}


VIEW_NAMES = {
    "admin": "администратор",
    "user": "подписчик",
    "guest": "гость без подписки",
}


def view_keyboard(sales: "SalesBot", user_id: int) -> dict:
    """Чем смотреть на бота — только хозяину."""
    mode = sales.view_mode(user_id)
    rows = [
        [_button(
            sales, "ok" if mode == key else "user",
            f"{name.capitalize()}{' — сейчас' if mode == key else ''}",
            callback_data=f"view:{key}",
        )]
        for key, name in VIEW_NAMES.items()
    ]
    rows.append([_button(sales, "back", "В меню", callback_data="menu")])
    return {"inline_keyboard": rows}


def main_screen(sales: "SalesBot", user_id: int) -> tuple[str, dict]:
    """Что показать на /start: кабинет оплатившему, витрину — остальным."""
    head = f"{badge(sales, 'gift')} <b>Логгер NFT-подарков</b>\n\n"
    subscription = sales.store.get(user_id)

    if sales.is_admin(user_id):
        mode = sales.view_mode(user_id) if hasattr(sales, "view_mode") else "admin"
        if mode == "admin":
            keyboard = menu_keyboard(sales)
            keyboard["inline_keyboard"].append([
                _button(sales, "admin", "Панель управления", callback_data="a:menu"),
                _button(sales, "user", "Сменить режим", callback_data="view"),
            ])
            return (
                head
                + f"{badge(sales, 'admin')} Ты администратор — доступ без подписки\n"
                + f"{badge(sales, 'ok')} Лимиты, VIP и оплата тебя не касаются\n"
                + f"{badge(sales, 'info')} Панель управления: /admin",
                keyboard,
            )

        note = (
            f"{badge(sales, 'user')} Смотришь глазами: "
            f"<b>{VIEW_NAMES[mode]}</b>\n"
        )
        if mode == "user":
            keyboard = menu_keyboard(sales)
        else:
            keyboard = tariffs_keyboard(sales.tariffs, sales)
        keyboard["inline_keyboard"].append(
            [_button(sales, "admin", "Вернуться в админы", callback_data="view:admin")]
        )
        tail = (
            f"{badge(sales, 'link')} Забирай ссылку на вход и лови лоты первым."
            if mode == "user"
            else f"{badge(sales, 'price')} Выбери тариф:"
        )
        return head + note + "\n" + tail, keyboard

    if subscription and subscription.active():
        vip = sales.store.get_vip(user_id)
        text = (
            head
            + f"{badge(sales, 'ok')} Подписка активна: "
            f"<b>{subscription.left_label()}</b>\n"
        )
        if vip and vip.active():
            text += (
                f"{badge(sales, 'taken')} VIP-место твоё "
                f"{vip.until_label(sales.config.timezone)}\n"
            )
        text += (
            f"\n{badge(sales, 'link')} Забирай ссылку на вход и лови лоты первым."
        )
        return text, menu_keyboard(sales)

    return head + f"{badge(sales, 'price')} Выбери тариф:", tariffs_keyboard(
        sales.tariffs, sales
    )


def methods_keyboard(tariff: Tariff, sales: "SalesBot" = None) -> dict:
    rows = []
    if tariff.stars:
        rows.append([_button(sales, "star", f"{tariff.stars} Stars",
                             callback_data=f"stars:{tariff.id}")])
    if tariff.ton:
        rows.append([_button(sales, "ton", f"{tariff.ton:g} TON",
                             callback_data=f"ton:{tariff.id}")])
    rows.append([_button(sales, "back", "Назад", callback_data="back")])
    return {"inline_keyboard": rows}


@router.errors()
async def on_error(event: ErrorEvent, sales: SalesBot) -> None:
    """Упавший обработчик не должен выглядеть как «бот не работает».

    Пишем причину в лог и админам, а человеку — короткое «попробуй ещё раз».
    """
    logger.exception("Обработчик упал: %s", event.exception)
    sales.notify_admins(f"Ошибка бота: {type(event.exception).__name__}: {event.exception}")

    update = event.update
    if update.callback_query is not None:
        with suppress(Exception):
            await update.callback_query.answer("Что-то пошло не так, попробуй ещё раз")
    elif update.message is not None:
        with suppress(Exception):
            await update.message.answer("Что-то пошло не так, попробуй ещё раз")


@router.message(CommandStart())
async def start(message: Message, sales: SalesBot) -> None:
    # Нажавших /start запоминаем: из них админ и выбирает, кому выдать доступ
    user = message.from_user
    sales.store.remember(
        user.id, user.username or "",
        " ".join(filter(None, [user.first_name, user.last_name])),
    )
    # Кнопка под рекламой ведёт сюда с меткой: человек сразу видит тиму,
    # а не общее меню, из которого ещё надо её найти
    payload = (message.text or "").partition(" ")[2].strip()
    if payload == TEAM_START:
        text, markup = team_screen(sales, user.id)
    else:
        text, markup = main_screen(sales, user.id)
    await _reply(message.answer, sales, text, markup)


@router.message(Command("status"))
async def status(message: Message, sales: SalesBot) -> None:
    if sales.is_admin(message.from_user.id):
        await message.answer(
            f"{badge(sales, 'admin')} Ты администратор — доступ без подписки",
            parse_mode="HTML",
        )
        return

    subscription = sales.store.get(message.from_user.id)
    if subscription and subscription.active():
        await message.answer(
            f"{badge(sales, 'ok')} Подписка активна: <b>{subscription.left_label()}</b>",
            parse_mode="HTML",
        )
    else:
        await message.answer(
            f"{badge(sales, 'warn')} Активной подписки нет. /start — оформить",
            parse_mode="HTML",
        )


def test_text(sales: "SalesBot") -> str:
    """Ответ на «Тест»: отвечает ли бот и крутится ли обход маркета."""
    from sales.health import STALE_MINUTES, ago, check

    health = check(sales.storage_path)
    lines = [
        f"{badge(sales, 'ok')} <b>Бот на связи — хост работает</b>",
        "",
        f"{badge(sales, 'search')} Последний лот с маркета: "
        f"<b>{ago(health.minutes(health.last_found))}</b>",
        f"{badge(sales, 'gift')} Последняя карточка в группу: "
        f"<b>{ago(health.minutes(health.last_sent))}</b>",
        "",
    ]
    if health.market_alive:
        lines.append(f"{badge(sales, 'ok')} Логгер работает, переезжать не надо")
    else:
        lines.append(
            f"{badge(sales, 'warn')} Маркет не опрашивается больше "
            f"{STALE_MINUTES} мин — логгер встал. Перезапусти его на хосте; "
            "если не поможет — переносить на другой хост"
        )
    return "\n".join(lines)


@router.message(Command("test"))
@router.message(F.text.lower().in_({"тест", "test"}))
async def test_command(message: Message, sales: SalesBot) -> None:
    """И /test, и просто «тест» — в личке и в группе, где бот админ."""
    await message.answer(test_text(sales), parse_mode="HTML")


@router.callback_query(F.data == "test")
async def test_button(callback: CallbackQuery, sales: SalesBot) -> None:
    await callback.message.answer(test_text(sales), parse_mode="HTML")
    await callback.answer()


@router.callback_query(F.data == "back")
async def go_back(callback: CallbackQuery, sales: SalesBot) -> None:
    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'price')} Выбери тариф:",
        tariffs_keyboard(sales.tariffs, sales),
    )
    await callback.answer()


@router.callback_query(F.data == "menu")
async def show_menu(callback: CallbackQuery, sales: SalesBot) -> None:
    """Кабинет: то же, что видно по /start. Начатый диалог здесь и обрывается."""
    _forget_step(sales, callback.from_user.id)
    text, markup = main_screen(sales, callback.from_user.id)
    await _reply(callback.message.edit_text, sales, text, markup)
    await callback.answer()


@router.callback_query(F.data == "view")
async def choose_view(callback: CallbackQuery, sales: SalesBot) -> None:
    """Хозяин выбирает, каким себя видеть: админом, подписчиком или гостем."""
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'user')} <b>Каким войти</b>\n\n"
        f"{badge(sales, 'admin')} <b>Администратор</b> — всё без ограничений\n"
        f"{badge(sales, 'ok')} <b>Подписчик</b> — как у оплатившего\n"
        f"{badge(sales, 'price')} <b>Гость</b> — как у человека без подписки: "
        "витрина, лимиты и VIP работают по-настоящему\n\n"
        f"{badge(sales, 'info')} Панель управления остаётся доступной в любом режиме.",
        view_keyboard(sales, callback.from_user.id),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("view:"))
async def set_view(callback: CallbackQuery, sales: SalesBot) -> None:
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    mode = callback.data.split(":", 1)[1]
    if mode not in VIEW_NAMES:
        await callback.answer("Такого режима нет", show_alert=True)
        return

    sales.admin_view[callback.from_user.id] = mode
    text, markup = main_screen(sales, callback.from_user.id)
    await _reply(callback.message.edit_text, sales, text, markup)
    await callback.answer(f"Режим: {VIEW_NAMES[mode]}")


@router.callback_query(F.data == "shop")
async def show_shop(callback: CallbackQuery, sales: SalesBot) -> None:
    """Витрина тарифов — отдельной кнопкой, чтобы продлить подписку."""
    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'price')} Продлить доступ:",
        tariffs_keyboard(sales.tariffs, sales),
    )
    await callback.answer()


@router.callback_query(F.data == "join")
async def send_invite_link(callback: CallbackQuery, sales: SalesBot) -> None:
    """Одноразовая ссылка на вход — оплатившим и админу."""
    user_id = callback.from_user.id
    if not sales.has_access(user_id):
        await callback.answer(
            "Ссылка выдаётся с активной подпиской", show_alert=True
        )
        return

    try:
        invite = await sales.access.issue_invite()
    except Exception as exc:
        logger.warning("Не выдал инвайт %s: %s", user_id, exc)
        await callback.answer(
            "Ссылку выдать не вышло, напиши администратору", show_alert=True
        )
        return

    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'link')} <b>Ссылка на вход</b>\n\n{invite}\n\n"
        f"{badge(sales, 'clock')} Одноразовая, живёт час — заходи сразу.",
        {"inline_keyboard": [[
            _button(sales, "back", "В меню", callback_data="menu")
        ]]},
    )
    await callback.answer()


@router.callback_query(F.data == "my")
async def my_claims_button(callback: CallbackQuery, sales: SalesBot) -> None:
    claims = sales.claims.by_user(callback.from_user.id, limit=15)
    lines = "\n".join(
        f'<a href="https://t.me/nft/{c.slug}">{html.escape(c.slug)}</a>'
        for c in claims
    ) or "пока пусто"
    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'gift')} <b>Твои лоты</b>\n\n{lines}",
        {"inline_keyboard": [[
            _button(sales, "back", "В меню", callback_data="menu")
        ]]},
    )
    await callback.answer()


@router.callback_query(F.data == "custom")
async def ask_days(callback: CallbackQuery, sales: SalesBot) -> None:
    daily = find_tariff(sales.tariffs, "day")
    rate = f" по {daily.price_label(emoji_set(sales))} за день" if daily else ""
    sales.awaiting_days.add(callback.from_user.id)
    sales.store.set_pending(callback.from_user.id, "days")
    await callback.message.edit_text(
        f"{badge(sales, 'clock')} На сколько дней берёшь?\n\n"
        f"Пришли число от 1 до {MAX_CUSTOM_DAYS}{rate}.\n"
        f"{badge(sales, 'info')} Дороже бессрочного не выйдет — цена упрётся в него.",
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("buy:"))
async def choose_method(callback: CallbackQuery, sales: SalesBot) -> None:
    tariff = sales.tariff_by_id(callback.data.split(":", 1)[1])
    if tariff is None:
        await callback.answer("Тариф не найден", show_alert=True)
        return

    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'gift')} <b>{html.escape(tariff.name)}</b> — {tariff.period}\n"
        f"{badge(sales, 'price')} Цена: {tariff.price_label(emoji_set(sales))}\n\n"
        f"{badge(sales, 'wallet')} Чем платишь?",
        methods_keyboard(tariff, sales),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("stars:"))
async def pay_stars(callback: CallbackQuery, sales: SalesBot) -> None:
    tariff = sales.tariff_by_id(callback.data.split(":", 1)[1])
    if tariff is None or not tariff.stars:
        await callback.answer("Оплата звёздами недоступна", show_alert=True)
        return

    await callback.message.answer_invoice(
        title=f"Доступ: {tariff.name}",
        description=f"Логгер NFT-подарков, {tariff.period}",
        payload=f"{tariff.id}:{callback.from_user.id}",
        currency="XTR",
        prices=[LabeledPrice(label=tariff.name, amount=tariff.stars)],
        provider_token="",  # для Stars токен провайдера не нужен
    )
    await callback.answer()


@router.callback_query(F.data.startswith("ton:"))
async def pay_ton(callback: CallbackQuery, sales: SalesBot) -> None:
    tariff = sales.tariff_by_id(callback.data.split(":", 1)[1])
    if tariff is None or not tariff.ton:
        await callback.answer("Оплата в TON недоступна", show_alert=True)
        return
    if not sales.config.ton_wallet:
        await callback.answer("Кошелёк не настроен", show_alert=True)
        return

    order = sales.store.create_order(
        callback.from_user.id, tariff.id, "ton", tariff.ton
    )
    await callback.message.edit_text(
        f"{badge(sales, 'ton')} <b>{html.escape(tariff.name)}</b> — {tariff.ton:g} TON\n\n"
        f"{badge(sales, 'wallet')} Кошелёк:\n"
        f"<code>{html.escape(sales.config.ton_wallet)}</code>\n\n"
        f"{badge(sales, 'note')} Комментарий к переводу (обязательно):\n"
        f"<code>{order.code}</code>\n\n"
        f"{badge(sales, 'warn')} Без комментария платёж не найдётся.\n"
        f"{badge(sales, 'clock')} Проверяю каждые 30 секунд, заказ действует час.",
        parse_mode="HTML",
    )
    await callback.answer()


# --- вход за задание ---


def task_pitch(sales: "SalesBot") -> str:
    """Что нужно сделать и что за это будет."""
    from sales.tasks import AD_TEXT, TIERS

    lines = [
        f"{badge(sales, 'grant')} <b>Вход за задание</b>\n",
        f"{badge(sales, 'note')} Разошли этот текст по чатам:\n",
        f"<pre>{html.escape(AD_TEXT)}</pre>",
        f"\n{badge(sales, 'price')} Что получишь:",
    ]
    for tier in TIERS:
        lines.append(f"{badge(sales, 'star')} {tier.name} — доступ на {tier.term}")
    lines.append(
        f"\n{badge(sales, 'info')} Разослал — жми свой вариант и пришли "
        "скриншот и ссылки на сообщения. Проверю и выдам доступ."
    )
    return "\n".join(lines)


def task_keyboard(sales: "SalesBot") -> dict:
    from sales.tasks import TIERS

    rows = [
        [_button(sales, "star", f"{tier.name} — доступ на {tier.term}",
                 callback_data=f"taskgo:{tier.id}")]
        for tier in TIERS
    ]
    rows.append([_button(sales, "back", "Назад", callback_data="menu")])
    return {"inline_keyboard": rows}


@router.callback_query(F.data == "task")
async def task_menu(callback: CallbackQuery, sales: SalesBot) -> None:
    await _reply(
        callback.message.edit_text, sales, task_pitch(sales), task_keyboard(sales)
    )
    await callback.answer()


@router.callback_query(F.data.startswith("taskgo:"))
async def task_start(callback: CallbackQuery, sales: SalesBot) -> None:
    """Уровень выбран — ждём пруфы."""
    from sales.tasks import MAX_PROOF_LEN, tier_by_id

    tier = tier_by_id(callback.data.split(":", 1)[1])
    if tier is None:
        await callback.answer("Такого задания нет", show_alert=True)
        return

    waiting = sales.store.task_waiting(callback.from_user.id)
    if waiting is not None:
        await callback.answer(
            f"Заявка #{waiting.id} уже на проверке — дождись ответа",
            show_alert=True,
        )
        return

    sales.awaiting_task[callback.from_user.id] = tier.id
    sales.store.set_pending(callback.from_user.id, "task", tier.id)
    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'grant')} <b>{html.escape(tier.name)}</b>: "
        f"доступ на {tier.term}\n\n"
        f"{badge(sales, 'note')} Пришли <b>одним сообщением</b>: скриншот "
        "размещения, а в подписи — ссылки на сообщения в чатах.\n"
        f"{badge(sales, 'info')} Можно и без фото, одними ссылками "
        f"(до {MAX_PROOF_LEN} символов).",
        {"inline_keyboard": [[
            _button(sales, "back", "Отмена", callback_data="task")
        ]]},
    )
    await callback.answer()


def task_review_keyboard(sales: "SalesBot", task_id: int) -> dict:
    return {"inline_keyboard": [[
        _button(sales, "ok", "Выдать доступ", callback_data=f"a:taskok:{task_id}"),
        _button(sales, "revoke", "Отклонить", callback_data=f"a:taskno:{task_id}"),
    ]]}


async def _save_task_proof(
    message: Message, sales: SalesBot, proof: str, photo_id: str = ""
) -> None:
    """Пруфы приняты — заявка уходит админу."""
    from sales.tasks import MAX_PROOF_LEN, tier_by_id

    user_id = message.from_user.id
    tier = tier_by_id(sales.awaiting_task.get(user_id, ""))
    if tier is None:
        sales.awaiting_task.pop(user_id, None)
        sales.store.clear_pending(user_id)
        return

    proof = (proof or "").strip()
    if not proof and not photo_id:
        await message.answer(
            f"{badge(sales, 'warn')} Нужен скриншот или ссылки", parse_mode="HTML"
        )
        return
    if len(proof) > MAX_PROOF_LEN:
        await message.answer(
            f"{badge(sales, 'warn')} Длинновато: {len(proof)} символов, "
            f"можно до {MAX_PROOF_LEN}",
            parse_mode="HTML",
        )
        return

    task = sales.store.create_task(
        user_id, tier.id, proof, photo_id, message.from_user.username or ""
    )
    sales.awaiting_task.pop(user_id, None)
    sales.store.clear_pending(user_id)

    await _reply(
        message.answer, sales,
        f"{badge(sales, 'ok')} <b>Заявка #{task.id} принята</b>\n\n"
        f"{badge(sales, 'clock')} Проверю размещение и отвечу сюда же.",
        {"inline_keyboard": [[
            _button(sales, "back", "В меню", callback_data="menu")
        ]]},
    )

    head = (
        f"{badge(sales, 'grant')} <b>Задание на проверку</b> #{task.id}\n"
        f"{badge(sales, 'user')} От: {task.mention}\n"
        f"{badge(sales, 'price')} {tier.name}, доступ на {tier.term}\n\n"
        f"{html.escape(proof) or '—'}"
    )
    for admin in sales.config.admin_ids:
        try:
            if photo_id:
                await sales.bot.send_photo(
                    admin, photo_id, caption=head, parse_mode="HTML",
                    reply_markup=_as_markup(task_review_keyboard(sales, task.id)),
                )
            else:
                await _reply(
                    lambda text_, **kw: sales.bot.send_message(admin, text_, **kw),
                    sales, head, task_review_keyboard(sales, task.id),
                )
        except Exception as exc:
            logger.warning("Заявку %s админу %s не отнёс: %s", task.id, admin, exc)


@router.message(F.photo)
async def task_photo(message: Message, sales: SalesBot) -> None:
    """Скриншот размещения: он же пруф. Заявке в тиму хватает подписи."""
    _remember_message(
        sales, message, message.caption or "", message.photo[-1].file_id
    )
    _restore_step(sales, message.from_user.id)

    if message.from_user.id in sales.awaiting_task:
        await _save_task_proof(
            message, sales, message.caption or "", message.photo[-1].file_id
        )
        return
    if message.from_user.id in sales.awaiting_team:
        await _save_team_note(message, sales, message.caption or "")
        return
    if sales.is_admin(message.from_user.id):
        action = sales.awaiting_admin.get(message.from_user.id)
        if action == "cast":
            await _preview_cast(
                message, sales, message.html_text or message.caption or "",
                message.photo[-1].file_id,
            )
            return
        if action == "post":
            await _preview_post(
                message, sales, message.html_text or message.caption or "",
                message.photo[-1].file_id,
            )
            return

    # Реклама с картинкой: подпись — текст поста
    if (
        message.from_user.id in sales.awaiting_ad
        or sales.store.ad_awaiting_text(message.from_user.id) is not None
    ):
        await _save_ad_text(
            message, sales, message.html_text or message.caption or "",
            message.photo[-1].file_id,
        )


# --- топ тима ---


def team_screen(sales: "SalesBot", user_id: int) -> tuple[str, dict]:
    """Что видит человек: витрину тимы, ожидание ответа или уже доступы."""
    from sales.team import IDLE_DAYS, PERKS, RULE, TEAM_LINK, bot_line

    member = sales.store.team_member(user_id)

    if member is not None and member.status == "member":
        lines = [
            f"{badge(sales, 'party')} <b>Ты в топ тиме</b>\n",
            f"{badge(sales, 'link')} Группа работы — кнопкой ниже",
            f"{badge(sales, 'gift')} Бот для работы: {html.escape(bot_line())}",
            f"\n{badge(sales, 'warn')} {RULE}",
        ]
        rows = [[_button(sales, "link", "Войти в группу", url=TEAM_LINK)]]
        rows.append([_button(sales, "back", "В меню", callback_data="menu")])
        return "\n".join(lines), {"inline_keyboard": rows}

    if member is not None and member.status == "review":
        text = (
            f"{badge(sales, 'clock')} <b>Заявка на проверке</b>\n\n"
            f"{badge(sales, 'info')} Смотрю заявки сам, отвечу сюда же. "
            "Как приму — придёт ссылка на группу и бот для работы."
        )
        return text, {"inline_keyboard": [[
            _button(sales, "back", "В меню", callback_data="menu")
        ]]}

    lines = [f"{badge(sales, 'users')} <b>Вход в топ тиму</b>\n"]
    lines.append(f"{badge(sales, 'note')} Что есть в тиме:")
    for perk in PERKS:
        lines.append(f"{badge(sales, 'ok')} {perk}")
    lines.append(
        f"\n{badge(sales, 'warn')} Правило одно: не работаешь {IDLE_DAYS} дня — "
        "вылетаешь. Логгер даётся под работу."
    )
    if member is not None and member.status == "declined":
        lines.append(
            f"\n{badge(sales, 'info')} Прошлую заявку я отклонил — можно подать заново."
        )
    lines.append(f"\n{badge(sales, 'info')} Заявку принимаю я, вручную.")
    return "\n".join(lines), {"inline_keyboard": [
        [_button(sales, "grant", "Подать заявку", callback_data="teamgo")],
        [_button(sales, "back", "В меню", callback_data="menu")],
    ]}


@router.callback_query(F.data == "team")
async def team_menu(callback: CallbackQuery, sales: SalesBot) -> None:
    sales.awaiting_team.discard(callback.from_user.id)
    sales.store.clear_pending(callback.from_user.id)
    text, markup = team_screen(sales, callback.from_user.id)
    await _reply(callback.message.edit_text, sales, text, markup)
    await callback.answer()


@router.callback_query(F.data == "teamgo")
async def team_apply(callback: CallbackQuery, sales: SalesBot) -> None:
    """Ждём пару слов о себе — по ним и решаю."""
    from sales.team import MAX_NOTE_LEN

    member = sales.store.team_member(callback.from_user.id)
    if member is not None and member.status == "member":
        await callback.answer("Ты уже в тиме", show_alert=True)
        return
    if member is not None and member.status == "review":
        await callback.answer("Заявка уже на проверке", show_alert=True)
        return

    sales.awaiting_team.add(callback.from_user.id)
    sales.store.set_pending(callback.from_user.id, "team")
    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'note')} <b>Расскажи о себе одним сообщением</b>\n\n"
        f"{badge(sales, 'info')} Работал ли с подарками, сколько времени готов "
        f"уделять, чем занимался раньше. До {MAX_NOTE_LEN} символов.",
        {"inline_keyboard": [[
            _button(sales, "back", "Отмена", callback_data="team")
        ]]},
    )
    await callback.answer()


def team_review_keyboard(sales: "SalesBot", user_id: int) -> dict:
    return {"inline_keyboard": [[
        _button(sales, "ok", "Принять", callback_data=f"a:teamok:{user_id}"),
        _button(sales, "revoke", "Отклонить", callback_data=f"a:teamno:{user_id}"),
    ]]}


async def _save_team_note(message: Message, sales: SalesBot, raw: str) -> None:
    """Заявка в тиму уходит админу."""
    from sales.team import MAX_NOTE_LEN

    note = (raw or "").strip()
    if not note:
        await message.answer(
            f"{badge(sales, 'warn')} Напиши пару слов о себе", parse_mode="HTML"
        )
        return
    if len(note) > MAX_NOTE_LEN:
        await message.answer(
            f"{badge(sales, 'warn')} Длинновато: {len(note)} символов, "
            f"можно до {MAX_NOTE_LEN}",
            parse_mode="HTML",
        )
        return

    user = message.from_user
    member = sales.store.team_request(user.id, note, user.username or "")
    sales.store.save_event(user.id, "team", f"заявка: {note}", user.username or "")
    sales.awaiting_team.discard(user.id)
    sales.store.clear_pending(user.id)

    await _reply(
        message.answer, sales,
        f"{badge(sales, 'ok')} <b>Заявка в тиму принята</b>\n\n"
        f"{badge(sales, 'clock')} Посмотрю и отвечу сюда же.",
        {"inline_keyboard": [[
            _button(sales, "back", "В меню", callback_data="menu")
        ]]},
    )

    head = (
        f"{badge(sales, 'users')} <b>Заявка в топ тиму</b>\n"
        f"{badge(sales, 'user')} От: {member.mention} (<code>{user.id}</code>)\n\n"
        f"{html.escape(note)}"
    )
    for admin in sales.config.admin_ids:
        try:
            await _reply(
                lambda text_, **kw: sales.bot.send_message(admin, text_, **kw),
                sales, head, team_review_keyboard(sales, user.id),
            )
        except Exception as exc:
            logger.warning("Заявку в тиму админу %s не отнёс: %s", admin, exc)


# --- реклама в боте ---


def ads_pitch(sales: "SalesBot") -> str:
    """Что покупает рекламодатель — коротко, без воды."""
    return (
        f"{badge(sales, 'messages')} <b>Реклама в боте</b>\n\n"
        f"{badge(sales, 'users')} Твой пост уйдёт в личку каждому, кто "
        "пользуется логгером, — там его прочитают, а не пролистают.\n"
        f"{badge(sales, 'ok')} Картинка с текстом, ссылки и эмодзи — как "
        "пришлёшь, так и опубликуем.\n"
        f"{badge(sales, 'clock')} Публикуем после проверки, обычно в течение часа.\n\n"
        f"{badge(sales, 'price')} Выбери размещение:"
    )


def ads_keyboard(sales: "SalesBot", user_id: int | None = None) -> dict:
    from sales.ads import PLANS

    rows = [
        [_button(sales, "star", f"{plan.name} — {plan.price_label()}",
                 callback_data=f"adbuy:{plan.id}")]
        for plan in PLANS
    ]
    # Хозяин размещает без оплаты — он же и получает деньги
    if user_id is not None and sales is not None and sales.is_admin(user_id):
        rows.append([
            _button(sales, "admin", "Разместить бесплатно", callback_data="a:post")
        ])
    rows.append([_button(sales, "back", "Назад", callback_data="menu")])
    return {"inline_keyboard": rows}


def ad_methods_keyboard(plan, sales: "SalesBot" = None) -> dict:
    rows = []
    if plan.stars:
        rows.append([_button(sales, "star", f"{plan.stars} Stars",
                             callback_data=f"adstars:{plan.id}")])
    if plan.ton:
        rows.append([_button(sales, "ton", f"{plan.ton:g} TON",
                             callback_data=f"adton:{plan.id}")])
    rows.append([_button(sales, "back", "Назад", callback_data="ads")])
    return {"inline_keyboard": rows}


@router.callback_query(F.data == "ads")
async def ads_menu(callback: CallbackQuery, sales: SalesBot) -> None:
    await _reply(
        callback.message.edit_text, sales, ads_pitch(sales),
        ads_keyboard(sales, callback.from_user.id),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("adbuy:"))
async def ad_choose_method(callback: CallbackQuery, sales: SalesBot) -> None:
    from sales.ads import plan_by_id

    plan = plan_by_id(callback.data.split(":", 1)[1])
    if plan is None:
        await callback.answer("Размещение не найдено", show_alert=True)
        return

    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'messages')} <b>{html.escape(plan.name)}</b> — {plan.term}\n"
        f"{badge(sales, 'price')} Цена: {plan.price_label(emoji_set(sales))}\n\n"
        f"{badge(sales, 'wallet')} Чем платишь?",
        ad_methods_keyboard(plan, sales),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("adstars:"))
async def ad_pay_stars(callback: CallbackQuery, sales: SalesBot) -> None:
    from sales.ads import plan_by_id

    plan = plan_by_id(callback.data.split(":", 1)[1])
    if plan is None or not plan.stars:
        await callback.answer("Оплата звёздами недоступна", show_alert=True)
        return

    await callback.message.answer_invoice(
        title=f"Реклама: {plan.name}",
        description=f"Пост в группе логгера, {plan.term}",
        payload=f"{plan.id}:{callback.from_user.id}",
        currency="XTR",
        prices=[LabeledPrice(label=plan.name, amount=plan.stars)],
        provider_token="",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("adton:"))
async def ad_pay_ton(callback: CallbackQuery, sales: SalesBot) -> None:
    from sales.ads import plan_by_id

    plan = plan_by_id(callback.data.split(":", 1)[1])
    if plan is None or not plan.ton:
        await callback.answer("Оплата в TON недоступна", show_alert=True)
        return
    if not sales.config.ton_wallet:
        await callback.answer("Кошелёк не настроен", show_alert=True)
        return

    order = sales.store.create_order(
        callback.from_user.id, plan.id, "ton", plan.ton
    )
    await callback.message.edit_text(
        f"{badge(sales, 'ton')} <b>{html.escape(plan.name)}</b> — {plan.ton:g} TON\n\n"
        f"{badge(sales, 'wallet')} Кошелёк:\n"
        f"<code>{html.escape(sales.config.ton_wallet)}</code>\n\n"
        f"{badge(sales, 'note')} Комментарий к переводу (обязательно):\n"
        f"<code>{order.code}</code>\n\n"
        f"{badge(sales, 'warn')} Без комментария платёж не найдётся.\n"
        f"{badge(sales, 'clock')} Проверяю каждые 30 секунд, заказ действует час.",
        parse_mode="HTML",
    )
    await callback.answer()


# --- VIP-место ---


def vip_pitch(sales: "SalesBot") -> str:
    """Чем VIP отличается от обычной подписки — коротко и по делу."""
    from sales.vip import MAX_BUY_HOURS

    return (
        f"{badge(sales, 'taken')} <b>VIP-место</b>\n\n"
        f"{badge(sales, 'ok')} Логи в группе идут <b>без ника продавца "
        f"и без ссылки</b>\n"
        f"{badge(sales, 'ok')} Занять лот может <b>только VIP</b>\n"
        f"{badge(sales, 'ok')} Ссылка, @ник и кнопка «Написать» приходят "
        f"тебе в личку\n\n"
        f"{badge(sales, 'info')} Место одно, дольше {MAX_BUY_HOURS} часов не сдаётся."
    )


def vip_keyboard(sales: "SalesBot") -> dict:
    """Сроки VIP кнопками с ценой."""
    from sales.vip import PLANS

    rows = [
        [_button(sales, "star", f"{plan.name} — {plan.price_label()}",
                 callback_data=f"vipbuy:{plan.id}")]
        for plan in PLANS
    ]
    rows.append([_button(sales, "back", "Назад", callback_data="back")])
    return {"inline_keyboard": rows}


def vip_methods_keyboard(plan, sales: "SalesBot" = None) -> dict:
    rows = []
    if plan.stars:
        rows.append([_button(sales, "star", f"{plan.stars} Stars",
                             callback_data=f"vipstars:{plan.id}")])
    if plan.ton:
        rows.append([_button(sales, "ton", f"{plan.ton:g} TON",
                             callback_data=f"vipton:{plan.id}")])
    rows.append([_button(sales, "back", "Назад", callback_data="vip")])
    return {"inline_keyboard": rows}


def vip_taken_keyboard(sales: "SalesBot") -> dict:
    return {"inline_keyboard": [
        [_button(sales, "clock", "Обновить", callback_data="vip")],
        [_button(sales, "back", "Назад", callback_data="back")],
    ]}


@router.callback_query(F.data == "vip")
async def vip_menu(callback: CallbackQuery, sales: SalesBot) -> None:
    await _show_vip_menu(callback, sales)
    await callback.answer()


async def _show_vip_menu(callback: CallbackQuery, sales: SalesBot) -> None:
    """Место свободно — показываем цены. Занято — до какого времени."""
    user_id = callback.from_user.id
    mine = sales.store.get_vip(user_id)
    text = vip_pitch(sales)

    if mine is not None and mine.active():
        text += (
            f"\n\n{badge(sales, 'party')} <b>Место твоё "
            f"{mine.until_label(sales.config.timezone)}</b>\n"
            "Можно продлить — время сложится."
        )
        markup = vip_keyboard(sales)
    elif sales.store.vip_holders():
        text += (
            f"\n\n{badge(sales, 'warn')} <b>Занято "
            f"{sales.store.vip_until(sales.config.timezone)}</b>\n"
            "Освободится — сможешь взять."
        )
        markup = vip_taken_keyboard(sales)
    else:
        text += f" Сейчас <b>свободно</b>.\n\n{badge(sales, 'price')} Выбери срок:"
        markup = vip_keyboard(sales)

    await _reply(callback.message.edit_text, sales, text, markup)


@router.callback_query(F.data.startswith("vipbuy:"))
async def vip_choose_method(callback: CallbackQuery, sales: SalesBot) -> None:
    from sales.vip import plan_by_id

    plan = plan_by_id(callback.data.split(":", 1)[1])
    if plan is None:
        await callback.answer("Такого срока нет", show_alert=True)
        return

    busy = await _vip_busy(callback, sales)
    if busy:
        return

    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'taken')} <b>VIP — {html.escape(plan.name)}</b>\n"
        f"{badge(sales, 'price')} Цена: {plan.price_label(emoji_set(sales))}\n\n"
        f"{badge(sales, 'wallet')} Чем платишь?",
        vip_methods_keyboard(plan, sales),
    )
    await callback.answer()


async def _vip_busy(callback: CallbackQuery, sales: SalesBot) -> bool:
    """Место занято кем-то другим — покупать нечего. True — показали отказ."""
    if sales.store.is_vip(callback.from_user.id):
        return False  # свой VIP можно продлевать
    if not sales.store.vip_holders():
        return False
    await callback.answer(
        f"VIP-место занято {sales.store.vip_until(sales.config.timezone)}",
        show_alert=True,
    )
    await _show_vip_menu(callback, sales)
    return True


@router.callback_query(F.data.startswith("vipstars:"))
async def vip_pay_stars(callback: CallbackQuery, sales: SalesBot) -> None:
    from sales.vip import plan_by_id

    plan = plan_by_id(callback.data.split(":", 1)[1])
    if plan is None or not plan.stars:
        await callback.answer("Оплата звёздами недоступна", show_alert=True)
        return
    if await _vip_busy(callback, sales):
        return

    await callback.message.answer_invoice(
        title=f"VIP-место: {plan.name}",
        description="Логи только для тебя: ник и ссылка на продавца — в личке",
        payload=f"vip:{plan.id}:{callback.from_user.id}",
        currency="XTR",
        prices=[LabeledPrice(label=f"VIP {plan.name}", amount=plan.stars)],
        provider_token="",  # для Stars токен провайдера не нужен
    )
    await callback.answer()


@router.callback_query(F.data.startswith("vipton:"))
async def vip_pay_ton(callback: CallbackQuery, sales: SalesBot) -> None:
    from sales.vip import plan_by_id

    plan = plan_by_id(callback.data.split(":", 1)[1])
    if plan is None or not plan.ton:
        await callback.answer("Оплата в TON недоступна", show_alert=True)
        return
    if not sales.config.ton_wallet:
        await callback.answer("Кошелёк не настроен", show_alert=True)
        return
    if await _vip_busy(callback, sales):
        return

    order = sales.store.create_order(
        callback.from_user.id, plan.id, "ton", plan.ton
    )
    await callback.message.edit_text(
        f"{badge(sales, 'ton')} <b>VIP — {html.escape(plan.name)}</b>"
        f" — {plan.ton:g} TON\n\n"
        f"{badge(sales, 'wallet')} Кошелёк:\n"
        f"<code>{html.escape(sales.config.ton_wallet)}</code>\n\n"
        f"{badge(sales, 'note')} Комментарий к переводу (обязательно):\n"
        f"<code>{order.code}</code>\n\n"
        f"{badge(sales, 'warn')} Без комментария платёж не найдётся.\n"
        f"{badge(sales, 'clock')} Проверяю каждые 30 секунд, заказ действует час.",
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data == "taken")
async def already_taken(callback: CallbackQuery, sales: SalesBot) -> None:
    claim = sales.claims.get(_slug_from_text(callback.message))
    who = claim.mention if claim else "другим"
    await callback.answer(f"Лот уже занят: {who}", show_alert=True)


@router.callback_query(F.data.startswith("write:"))
async def write_seller(callback: CallbackQuery, sales: SalesBot) -> None:
    """«Написать продавцу» под занятым лотом — только для того, кто занял."""
    slug = callback.data.split(":", 1)[1]
    claim = sales.claims.get(slug)
    if claim is None:
        await callback.answer("Лот свободен — займи его", show_alert=True)
        return
    if claim.user_id != callback.from_user.id:
        await callback.answer(f"Лот занял {claim.mention}", show_alert=True)
        return

    sent = await sales.send_seller_link(callback.from_user.id, slug)
    if sent:
        await callback.answer("Продавец у тебя в личке")
    else:
        await callback.answer(
            f"Напиши мне в личку @{sales.username}, я туда всё пришлю",
            show_alert=True,
        )


@router.callback_query(F.data.startswith("claim:"))
async def claim_lot(callback: CallbackQuery, sales: SalesBot) -> None:
    slug = callback.data.split(":", 1)[1]
    user = callback.from_user

    taken = sales.claims.get(slug)
    if taken is not None:
        await callback.answer(f"Уже занят: {taken.mention}", show_alert=True)
        await _mark_taken(callback, sales, taken)
        return

    topic = (sales._signals(slug) or {}).get("profile") or ""
    if vip_blocks(sales, user.id, topic):
        await callback.answer(
            f"Сейчас лоты только для VIP ({sales.store.vip_until(sales.config.timezone)}).\n"
            f"Взять VIP: @{sales.username}, кнопка «VIP-место»",
            show_alert=True,
        )
        return

    wait = claim_wait(sales, user.id)
    if wait:
        await callback.answer(
            f"Лимит: {sales.config.claim_limit} лота за "
            f"{sales.config.claim_window // 60} мин.\n"
            f"Следующий можно через {wait // 60} мин {wait % 60} сек.",
            show_alert=True,
        )
        return

    claim = sales.claims.claim(
        slug,
        user.id,
        user.username or "",
        chat_id=str(callback.message.chat.id),
        message_id=callback.message.message_id,
    )
    if claim is None:  # успели перехватить между проверкой и записью
        taken = sales.claims.get(slug)
        await callback.answer(
            f"Уже занят: {taken.mention if taken else 'другим'}", show_alert=True
        )
        await _mark_taken(callback, sales, taken)
        return

    sent = await sales.send_claim_card(user.id, slug, callback.message)
    if not sent:
        sales.claims.release(slug)  # не смогли написать — лот снова свободен
        await callback.answer(
            f"Сначала напиши боту @{sales.username} и нажми ещё раз",
            show_alert=True,
        )
        return

    await _mark_taken(callback, sales, claim)
    await callback.answer("Лот твой, карточка в личке")


async def _mark_taken(callback: CallbackQuery, sales: SalesBot, claim) -> bool:
    """В канале: кнопка «Лот занят», ссылка на подарок убирается.

    Перебираем варианты, пока Telegram не примет: текст без ссылки, то же без
    премиум-эмодзи, кнопка с другим названием цвета, кнопка без цвета.
    """
    from card import mark_card_taken
    from notifier import strip_custom_emoji

    slug = getattr(claim, "slug", "?")

    try:
        original = callback.message.html_text or ""
    except Exception as exc:  # редкие сообщения без текста
        logger.warning("Не прочитал карточку %s: %s", slug, exc)
        original = ""

    texts = []
    if original:
        taken_card = mark_card_taken(
            original, claim, sales.emoji, sales.config.timezone
        )
        texts.append(taken_card)
        if "tg-emoji" in taken_card:
            texts.append(strip_custom_emoji(taken_card))

    problem = None
    for text in texts or [None]:
        for markup in _markup_variants(claim, sales):
            try:
                if text is None:
                    await callback.message.edit_reply_markup(reply_markup=markup)
                else:
                    await callback.message.edit_text(
                        text, parse_mode="HTML", reply_markup=markup
                    )
                return True
            except Exception as exc:
                problem = exc
                if not _style_problem(exc):
                    break  # дело не в кнопке — пробуем другой текст
                logger.info("Стиль кнопки не подошёл (%s), беру следующий", exc)

    # Ни один текст не зашёл — меняем хотя бы кнопку
    for markup in _markup_variants(claim, sales):
        try:
            await callback.message.edit_reply_markup(reply_markup=markup)
            logger.info("Карточка %s: обновил только кнопку", slug)
            return True
        except Exception as exc:
            problem = exc

    logger.error("Карточка %s не обновилась: %s", slug, problem)
    sales.notify_admins(f"Не пометил лот {slug} занятым: {problem}")
    return False


def _markup_variants(claim, sales: SalesBot):
    """Клавиатуры по убыванию оформления: текущий цвет, следующие, без цвета."""
    from button_style import STYLE
    from card import claimed_keyboard, plain_keyboard

    seen = set()
    while True:
        payload = claimed_keyboard(claim, sales.emoji)
        key = STYLE.active + "|" + STYLE.taken
        if key not in seen:
            seen.add(key)
            markup = _as_markup(payload)
            if markup is not None:
                yield markup
        if not STYLE.next_variant():
            break

    plain = _as_markup(plain_keyboard(claimed_keyboard(claim, sales.emoji)))
    if plain is not None:
        yield plain


def _style_problem(exc: Exception) -> bool:
    from button_style import style_rejected

    return style_rejected(str(exc))


def _as_markup(payload: dict):
    """Разметка для aiogram. Не знает про цвет кнопок — тогда шлём без него."""
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    from card import plain_keyboard

    for variant in (payload, plain_keyboard(payload)):
        try:
            rows = [
                [InlineKeyboardButton(**button) for button in row]
                for row in variant["inline_keyboard"]
            ]
            return InlineKeyboardMarkup(inline_keyboard=rows)
        except Exception as exc:
            logger.debug("Кнопка с оформлением не собралась: %s", exc)
    return None


def _slug_from_text(message) -> str:
    """Слаг лежит в карточке отдельной строкой в <code>…</code>."""
    match = SLUG_RE.search(message.html_text or "")
    return match.group(1) if match else ""


@router.message(Command("my"))
async def my_claims(message: Message, sales: SalesBot) -> None:
    claims = sales.claims.by_user(message.from_user.id, limit=15)
    if not claims:
        await message.answer("Ты пока не занял ни одного лота")
        return
    lines = [
        f"<a href=\"https://t.me/nft/{c.slug}\">{html.escape(c.slug)}</a>"
        for c in claims
    ]
    await message.answer(
        "Твои лоты:\n" + "\n".join(lines), parse_mode="HTML",
        disable_web_page_preview=True,
    )


@router.pre_checkout_query()
async def pre_checkout(query: PreCheckoutQuery) -> None:
    await query.answer(ok=True)


@router.message(F.successful_payment)
async def paid_with_stars(message: Message, sales: SalesBot) -> None:
    from sales.ads import is_ad_plan

    payload = message.successful_payment.invoice_payload
    parts = payload.split(":")
    if parts[0] == "vip":
        await sales._deliver_vip(message.from_user.id, parts[1], "Stars")
        return
    if is_ad_plan(payload):
        await sales._deliver_ad(message.from_user.id, ":".join(parts[:2]), "Stars")
        return
    await sales._deliver(message.from_user.id, parts[0], "Stars")


# --- свой текст первого сообщения ---

MAX_PITCH_LEN = 600


def text_keyboard(sales: "SalesBot", custom: bool) -> dict:
    rows = [[_button(sales, "note", "Изменить текст", callback_data="text:edit")]]
    if custom:
        rows.append([_button(sales, "revoke", "Вернуть стандартный",
                             callback_data="text:reset")])
    rows.append([_button(sales, "back", "Назад", callback_data="back")])
    return {"inline_keyboard": rows}


def text_screen(sales: "SalesBot", user_id: int) -> tuple[str, dict]:
    """Что бот покажет в разделе «Мой текст»."""
    from pitch import first_message

    custom = sales.store.get_pitch(user_id)
    # Показываем текст так, как его увидит продавец: со ссылкой на лот
    body = first_message("Slug-123", custom)
    head = "Твой текст" if custom else "Сейчас стоит общий текст"
    return (
        f"{badge(sales, 'note')} <b>Сообщение продавцу</b>\n\n"
        f"{head}:\n<pre>{html.escape(body)}</pre>\n"
        f"{badge(sales, 'info')} <code>{{link}}</code> заменяется ссылкой на подарок",
        text_keyboard(sales, bool(custom)),
    )


@router.callback_query(F.data == "text")
async def my_text(callback: CallbackQuery, sales: SalesBot) -> None:
    """Свой текст первого сообщения — у каждого подписчика свой."""
    sales.awaiting_text.discard(callback.from_user.id)
    sales.store.clear_pending(callback.from_user.id)
    text, markup = text_screen(sales, callback.from_user.id)
    await _reply(callback.message.edit_text, sales, text, markup)
    await callback.answer()


@router.callback_query(F.data == "text:edit")
async def my_text_edit(callback: CallbackQuery, sales: SalesBot) -> None:
    sales.awaiting_text.add(callback.from_user.id)
    sales.store.set_pending(callback.from_user.id, "pitch")
    await callback.message.edit_text(
        f"{badge(sales, 'note')} <b>Пришли свой текст</b>\n\n"
        f"Где нужна ссылка на подарок — поставь <code>{{link}}</code>.\n"
        f"До {MAX_PITCH_LEN} символов.\n\n"
        "Например:\n"
        "<pre>Привет\n\n{link}\n\nКакая край цена?</pre>",
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data == "text:reset")
async def my_text_reset(callback: CallbackQuery, sales: SalesBot) -> None:
    sales.awaiting_text.discard(callback.from_user.id)
    sales.store.clear_pending(callback.from_user.id)
    sales.store.clear_pitch(callback.from_user.id)
    text, markup = text_screen(sales, callback.from_user.id)
    await _reply(callback.message.edit_text, sales, text, markup)
    await callback.answer("Вернул стандартный")


async def _save_pitch(message: Message, sales: SalesBot, raw: str) -> None:
    """Сохранить присланный текст. Слишком длинный не берём."""
    if len(raw) > MAX_PITCH_LEN:
        await message.answer(
            f"{badge(sales, 'warn')} Слишком длинно: {len(raw)} символов, "
            f"можно до {MAX_PITCH_LEN}",
            parse_mode="HTML",
        )
        return

    sales.awaiting_text.discard(message.from_user.id)
    sales.store.clear_pending(message.from_user.id)
    sales.store.set_pitch(message.from_user.id, raw)

    note = ""
    if "{link}" not in raw:
        note = (
            f"\n{badge(sales, 'warn')} Ссылки на подарок в тексте нет — "
            f"продавец не поймёт, о каком лоте речь. Добавь <code>{{link}}</code>"
        )
    text, markup = text_screen(sales, message.from_user.id)
    await _reply(message.answer, sales, text + note, markup)



# --- админка ---


def admin_keyboard(sales: "SalesBot") -> dict:
    return {"inline_keyboard": [
        [_button(sales, "party", "Отметить сделку", callback_data="a:deal")],
        [
            _button(sales, "stats", "Статистика", callback_data="a:stats"),
            _button(sales, "users", "Подписчики", callback_data="a:users"),
        ],
        [
            _button(sales, "grant", "Выдать доступ", callback_data="a:grant"),
            _button(sales, "revoke", "Забрать доступ", callback_data="a:revoke"),
        ],
        [
            _button(sales, "gift", "Занятые лоты", callback_data="a:claims"),
            _button(sales, "taken", "VIP-место", callback_data="a:vip"),
        ],
        [
            _button(sales, "messages", "Рассылка", callback_data="a:cast"),
            _button(sales, "star", "Реклама", callback_data="a:ads"),
        ],
        [
            _button(sales, "grant", "Задания", callback_data="a:tasks"),
            _button(sales, "user", "Аккаунт логгера", callback_data="a:userbot"),
        ],
        [
            _button(sales, "users", "Топ тима", callback_data="a:team"),
            _button(sales, "diagnose", "Почему нет логов", callback_data="a:why"),
        ],
        [
            _button(sales, "messages", "Кто писал боту", callback_data="a:inbox"),
            _button(sales, "stats", "Журнал", callback_data="a:log"),
        ],
        [
            _button(sales, "note", "Пост в боте", callback_data="a:post"),
            _button(sales, "user", "Сменить режим", callback_data="view"),
        ],
        [_button(sales, "note", "Копия подписок", callback_data="a:backup")],
    ]}


@router.message(Command("admin"))
async def admin_panel(message: Message, sales: SalesBot) -> None:
    if not sales.is_admin(message.from_user.id):
        return
    await _reply(
        message.answer, sales,
        f"{badge(sales, 'admin')} <b>Панель управления</b>",
        admin_keyboard(sales),
    )


@router.callback_query(F.data == "a:deal")
async def admin_deal(callback: CallbackQuery, sales: SalesBot) -> None:
    """Отметить успешную сделку: хозяин пишет ник продавца, который продал."""
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    sales.awaiting_deal.add(callback.from_user.id)
    lines = [
        f"{badge(sales, 'party')} <b>Успешная сделка</b>\n",
        f"{badge(sales, 'note')} Пришли ник продавца, который продал: "
        "<code>@nick</code>. Можно несколько через пробел.\n",
        f"{badge(sales, 'stats')} Сделок всего: <b>{sales.store.deals_count()}</b>, "
        f"за сутки: {sales.store.deals_count(24)}",
    ]
    recent = sales.store.deals(limit=5)
    if recent:
        lines.append("")
        for row in recent:
            stamp = (row["created_at"] or "")[5:16].replace("T", " ")
            lines.append(f"{badge(sales, 'ok')} {stamp} @{html.escape(row['seller'])}")
    await _reply(
        callback.message.edit_text, sales, "\n".join(lines),
        {"inline_keyboard": [[
            _button(sales, "back", "Готово", callback_data="a:menu")
        ]]},
    )
    await callback.answer()


def _seller_lots(sales: "SalesBot", nick: str) -> list[str]:
    """Лоты этого продавца, которые логгер показывал."""
    try:
        rows = sales.claims.conn.execute(
            "SELECT slug FROM lot_signals WHERE lower(seller) = ?", (nick,)
        ).fetchall()
    except Exception:  # таблицы ещё нет — логгер ничего не показывал
        return []
    return [row["slug"] for row in rows]


async def _save_deals(message: Message, sales: SalesBot, raw: str) -> None:
    """Ники продавцов — в сделки, их лоты — в отметки «продал» для оценки."""
    nicks = [
        part.strip().lstrip("@").lower()
        for part in re.split(r"[\s,]+", raw or "")
        if part.strip().lstrip("@")
    ]
    if not nicks:
        await message.answer(
            f"{badge(sales, 'warn')} Пришли ник: <code>@nick</code>",
            parse_mode="HTML",
        )
        return

    lines = []
    for nick in nicks:
        lots = _seller_lots(sales, nick)
        for slug in lots:
            # Оценка шансов учится на этих отметках: похожих продавцов
            # логгер начнёт ставить в очередь первыми
            sales.claims.mark_outcome(slug, message.from_user.id, "sold")
        total = sales.store.add_deal(nick, message.from_user.id, len(lots))
        sales.store.save_event(
            message.from_user.id, "deal", f"продал: @{nick}",
            message.from_user.username or "",
        )
        where = (
            f"лотов из логов: {len(lots)}" if lots
            else "в логах его не было — записал только сделку"
        )
        again = f", сделок с ним: {total}" if total > 1 else ""
        lines.append(
            f"{badge(sales, 'ok')} @{html.escape(nick)} — {where}{again}"
        )

    await _reply(
        message.answer, sales,
        f"{badge(sales, 'party')} <b>Записал</b>\n\n" + "\n".join(lines)
        + f"\n\n{badge(sales, 'stats')} Сделок всего: "
        f"<b>{sales.store.deals_count()}</b>\n"
        f"{badge(sales, 'info')} Можешь сразу прислать следующий ник.",
        {"inline_keyboard": [[
            _button(sales, "back", "Готово", callback_data="a:menu")
        ]]},
    )


@router.callback_query(F.data == "a:stats")
async def admin_stats(callback: CallbackQuery, sales: SalesBot) -> None:
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    active = sales.store.active_subscriptions()
    revenue = sales.store.revenue()
    forever = sum(1 for s in active if s.forever)
    money = ", ".join(f"{value:g} {key}" for key, value in revenue.items()) or "пока нет"

    people = sales.store.users_count()
    today = sales.store.users_joined(24)
    week = sales.store.users_joined(24 * 7)
    live = sales.store.users_active(24)

    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'stats')} <b>Статистика</b>\n\n"
        f"{badge(sales, 'user')} В боте: <b>{people}</b> чел.\n"
        f"{badge(sales, 'ok')} Новых: за сутки <b>{today}</b>, за неделю {week}\n"
        f"{badge(sales, 'clock')} Заходили за сутки: {live}\n\n"
        f"{badge(sales, 'users')} Активных подписок: <b>{len(active)}</b>"
        f" (бессрочных {forever})\n"
        f"{badge(sales, 'money')} Выручка: <b>{money}</b>\n"
        f"{badge(sales, 'gift')} Занято лотов: <b>{sales.claims.total()}</b>",
        admin_keyboard(sales),
    )
    await callback.answer()


@router.callback_query(F.data == "a:users")
async def admin_users(callback: CallbackQuery, sales: SalesBot) -> None:
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    active = sales.store.active_subscriptions()
    if not active:
        body = "Активных подписок нет"
    else:
        rows = [
            f"<code>{s.user_id}</code>"
            + (f" @{html.escape(s.username)}" if s.username else "")
            + f" — {s.tariff}, {s.left_label()}"
            for s in active[:40]
        ]
        body = "\n".join(rows)
        if len(active) > 40:
            body += f"\n… и ещё {len(active) - 40}"

    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'users')} <b>Подписчики</b>\n\n{body}",
        admin_keyboard(sales),
    )
    await callback.answer()


@router.callback_query(F.data == "a:claims")
async def admin_claims(callback: CallbackQuery, sales: SalesBot) -> None:
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    rows = sales.claims.conn.execute(
        "SELECT slug, user_id, username, claimed_at FROM claims"
        " ORDER BY claimed_at DESC LIMIT 20"
    ).fetchall()
    if not rows:
        body = "Лоты пока никто не занимал"
    else:
        body = "\n".join(
            f"<code>{html.escape(row['slug'])}</code> — "
            + (f"@{html.escape(row['username'])}" if row["username"] else str(row["user_id"]))
            for row in rows
        )

    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'gift')} <b>Занятые лоты</b> (всего {sales.claims.total()})\n\n{body}",
        admin_keyboard(sales),
    )
    await callback.answer()


def vip_blocks(sales: SalesBot, user_id: int, topic: str = "") -> bool:
    """Место занято, а этот человек не VIP — занимать лоты ему нельзя.

    Дешёвые темы VIP не забирает: они остаются общими всегда, иначе обычная
    подписка на время VIP превращается в пустышку.

    Админ занимает всегда: логгер его, и запирать хозяина снаружи бессмысленно.
    """
    if getattr(sales, "acts_as_admin", sales.is_admin)(user_id):
        return False
    if topic and topic in getattr(sales, "vip_free_topics", set()):
        return False
    if not sales.store.vip_holders():
        return False
    return not sales.store.is_vip(user_id)


def backup_keyboard(sales: "SalesBot") -> dict:
    return {"inline_keyboard": [
        [
            _button(sales, "ok", "Сохранить сейчас", callback_data="a:backup:save"),
            _button(sales, "grant", "Восстановить", callback_data="a:backup:load"),
        ],
        [_button(sales, "back", "Назад", callback_data="a:menu")],
    ]}


@router.callback_query(F.data.startswith("a:backup"))
async def admin_backup(callback: CallbackQuery, sales: SalesBot) -> None:
    """Копия подписок: она и разворачивается после обновления логгера."""
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    what = callback.data.split(":")[2] if callback.data.count(":") > 1 else ""
    note = ""
    if what == "save":
        saved = await sales.save_backup(force=True)
        note = "\n\nСохранил" if saved else "\n\nСохранять нечего"
    elif what == "load":
        subs, vips = await sales.load_backup(force=True)
        note = f"\n\nВосстановил: подписок {subs}, VIP {vips}"

    data = sales.store.export_rows()
    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'note')} <b>Копия подписок</b>\n\n"
        f"{badge(sales, 'users')} Подписок: <b>{len(data['subs'])}</b>\n"
        f"{badge(sales, 'taken')} VIP: <b>{len(data['vips'])}</b>\n\n"
        f"{badge(sales, 'info')} Копия лежит закреплённым сообщением и "
        f"разворачивается сама, если после обновления база оказалась пустой."
        f"{note}",
        backup_keyboard(sales),
    )
    await callback.answer()


def claim_wait(sales: SalesBot, user_id: int) -> int:
    """Сколько секунд ждать до следующего захвата. 0 — можно сейчас.

    Лимит держит подписчиков, чтобы один не выгреб всю ленту. Хозяину логгера он
    ни к чему: лоты и так его, а лишние пять минут — упущенный продавец.
    CLAIM_LIMIT=0 снимает лимит вообще.
    """
    admin_now = getattr(sales, "acts_as_admin", sales.is_admin)
    if sales.config.claim_limit <= 0 or admin_now(user_id):
        return 0
    return sales.claims.wait_seconds(
        user_id, sales.config.claim_window, sales.config.claim_limit
    )


# Сроки для кнопок: подпись и длительность в часах. 0 — навсегда
TERMS: tuple[tuple[str, float], ...] = (
    ("1 час", 1), ("3 часа", 3), ("12 часов", 12),
    ("1 день", 24), ("3 дня", 72), ("7 дней", 168),
    ("14 дней", 336), ("30 дней", 720), ("Навсегда", 0),
)


def terms_keyboard(sales: "SalesBot", prefix: str = "a:term") -> dict:
    """Сроки кнопками — по три в ряд. Те же сроки годятся и подписке, и VIP."""
    buttons = [
        _button(sales, "clock", label, callback_data=f"{prefix}:{hours:g}")
        for label, hours in TERMS
    ]
    rows = [buttons[index:index + 3] for index in range(0, len(buttons), 3)]
    rows.append([_button(sales, "back", "Отмена", callback_data="a:menu")])
    return {"inline_keyboard": rows}


def ad_review_keyboard(sales: "SalesBot", ad_id: int) -> dict:
    return {"inline_keyboard": [[
        _button(sales, "ok", "Опубликовать", callback_data=f"a:adok:{ad_id}"),
        _button(sales, "revoke", "Отклонить", callback_data=f"a:adno:{ad_id}"),
    ]]}


def login_markup(sales: "SalesBot"):
    """Кнопка «Войти в аккаунт логгера» для сообщения о мёртвой сессии."""
    return _as_markup({"inline_keyboard": [[
        _button(sales, "link", "Войти в аккаунт логгера", callback_data="a:login")
    ]]})


def userbot_keyboard(sales: "SalesBot") -> dict:
    """Под экраном аккаунта: вход в него и возврат в панель."""
    return {"inline_keyboard": [
        [_button(sales, "link", "Войти в аккаунт логгера", callback_data="a:login")],
        [_button(sales, "back", "Назад", callback_data="a:menu")],
    ]}


LOGIN_HINT = (
    "Код Telegram пришлёт в сам аккаунт. Присылай его сюда "
    "<b>через дефис</b>: <code>1-2-3-4-5</code> — код, написанный подряд, "
    "Telegram гасит сам."
)


def looks_like_phone(raw: str) -> str:
    """Номер телефона из текста: «+7 900 123-45-67» — тоже номер."""
    digits = "".join(ch for ch in raw if ch.isdigit())
    if not raw.strip().startswith("+") or not 8 <= len(digits) <= 15:
        return ""
    if any(ch.isalpha() for ch in raw):
        return ""
    return "+" + digits


async def _login_cancel(sales: "SalesBot", user_id: int) -> None:
    """Бросаем начатый вход: клиент закрываем, чтобы не висел на связи."""
    state = sales.pending_login.pop(user_id, None)
    if state is None:
        return
    client = state.get("client")
    if client is not None:
        with suppress(Exception):
            await client.disconnect()


@router.callback_query(F.data == "a:login")
async def admin_login(callback: CallbackQuery, sales: SalesBot) -> None:
    """Вход в аккаунт логгера из бота: телефон, код, при нужде пароль."""
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    if not (sales.config.api_id and sales.config.api_hash):
        await callback.answer(
            "Нет API_ID и API_HASH — без них вход невозможен", show_alert=True
        )
        return

    await _login_cancel(sales, callback.from_user.id)
    sales.pending_login[callback.from_user.id] = {"step": "phone"}
    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'user')} <b>Вход в аккаунт логгера</b>\n\n"
        f"{badge(sales, 'note')} Пришли номер аккаунта логгера "
        "в формате <code>+79001234567</code>.\n"
        f"{badge(sales, 'info')} {LOGIN_HINT}",
        {"inline_keyboard": [[
            _button(sales, "back", "Отмена", callback_data="a:userbot")
        ]]},
    )
    await callback.answer()


async def _login_input(message: Message, sales: SalesBot, raw: str) -> None:
    """Шаги входа. Сообщения с кодом и паролем удаляем сразу после приёма."""
    from sales.session_setup import clean_code

    user_id = message.from_user.id
    state = sales.pending_login.get(user_id, {})
    step = state.get("step")

    if step == "phone":
        await _login_send_code(message, sales, raw)
        return

    with suppress(Exception):  # код и пароль в переписке не держим
        await message.delete()

    if step == "code":
        await _login_sign_in(message, sales, code=clean_code(raw))
    elif step == "password":
        await _login_sign_in(message, sales, password=raw)


async def _login_send_code(message: Message, sales: SalesBot, raw: str) -> None:
    """Запрашиваем код на номер аккаунта логгера."""
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    phone = looks_like_phone(raw)
    if not phone:
        await message.answer(
            f"{badge(sales, 'warn')} Не похоже на номер. Пример: "
            "<code>+79001234567</code>",
            parse_mode="HTML",
        )
        return

    from session_guard import DEVICE

    # Сеанс подписываем: в «Устройствах» его видно как Logger и его не
    # завершают заодно с чужими
    client = TelegramClient(
        StringSession(), sales.config.api_id, sales.config.api_hash, **DEVICE
    )
    note = await message.answer(
        f"{badge(sales, 'clock')} Запрашиваю код…", parse_mode="HTML"
    )
    try:
        logger.info("Вход: запрашиваю код на %s", phone)
        await asyncio.wait_for(client.connect(), timeout=30)
        sent = await asyncio.wait_for(client.send_code_request(phone), timeout=60)
    except Exception as exc:
        with suppress(Exception):
            await client.disconnect()
        sales.pending_login.pop(message.from_user.id, None)
        reason = str(exc) or type(exc).__name__
        logger.warning("Вход: код не ушёл (%s)", reason)
        with suppress(Exception):
            await note.delete()
        await message.answer(
            f"{badge(sales, 'warn')} Код не ушёл: {html.escape(reason)}",
            parse_mode="HTML",
        )
        return

    with suppress(Exception):
        await note.delete()

    sales.pending_login[message.from_user.id] = {
        "step": "code", "client": client, "phone": phone,
        "hash": sent.phone_code_hash,
    }
    await _reply(
        message.answer, sales,
        f"{badge(sales, 'clock')} <b>Код отправлен на {html.escape(phone)}</b>\n\n"
        f"{badge(sales, 'note')} {LOGIN_HINT}",
        {"inline_keyboard": [[
            _button(sales, "back", "Отмена", callback_data="a:userbot")
        ]]},
    )


async def _login_sign_in(
    message: Message, sales: SalesBot, code: str = "", password: str = ""
) -> None:
    """Код или пароль приняты — если вошли, строку кладём на диск."""
    state = sales.pending_login.get(message.from_user.id)
    if state is None:
        return

    client = state["client"]
    try:
        if password:
            await client.sign_in(password=password)
        else:
            if not code:
                await message.answer(
                    f"{badge(sales, 'warn')} В сообщении нет цифр кода",
                    parse_mode="HTML",
                )
                return
            await client.sign_in(
                state["phone"], code, phone_code_hash=state["hash"]
            )
    except Exception as exc:
        name = type(exc).__name__
        if name == "SessionPasswordNeededError":
            state["step"] = "password"
            await _reply(
                message.answer, sales,
                f"{badge(sales, 'warn')} <b>На аккаунте облачный пароль</b>\n\n"
                f"{badge(sales, 'note')} Пришли его сюда — сообщение сразу удалю.",
                {"inline_keyboard": [[
                    _button(sales, "back", "Отмена", callback_data="a:userbot")
                ]]},
            )
            return
        if name in {"PhoneCodeInvalidError", "PhoneCodeExpiredError"}:
            await message.answer(
                f"{badge(sales, 'warn')} Код не подошёл — пришли ещё раз "
                "или начни вход заново.",
                parse_mode="HTML",
            )
            return
        await _login_cancel(sales, message.from_user.id)
        await message.answer(
            f"{badge(sales, 'warn')} Вход не вышел: {html.escape(str(exc))}",
            parse_mode="HTML",
        )
        return

    await _login_done(message, sales, client)


async def _login_done(message: Message, sales: SalesBot, client) -> None:
    """Вошли: кладём строку на том, логгер подхватит её сам."""
    from sales.session_setup import save

    session_string = client.session.save()
    try:
        me = await client.get_me()
        nick = f"@{me.username}" if me.username else str(me.id)
    except Exception:
        nick = "аккаунт"
    with suppress(Exception):
        await client.disconnect()
    sales.pending_login.pop(message.from_user.id, None)

    path = save(sales.storage_path, session_string)
    logger.warning("Вошли в %s через бота, строка легла в %s", nick, path)

    from sales.session_setup import load_all

    spare = len(load_all(sales.storage_path)) - 1
    tail = (
        f"\n{badge(sales, 'star')} Запасных строк: {spare} — если эту "
        "отзовут, логгер встанет на запасную сам."
        if spare > 0 else
        f"\n{badge(sales, 'warn')} Запасной строки нет. Войди ещё раз с "
        "другого аккаунта — тогда отзыв этой логгер переживёт молча."
    )
    rows = [[_button(sales, "back", "В панель", callback_data="a:menu")]]
    if spare <= 0:
        rows.insert(0, [_button(
            sales, "link", "Добавить запасную", callback_data="a:login"
        )])

    await _reply(
        message.answer, sales,
        f"{badge(sales, 'ok')} <b>Вошли: {html.escape(nick)}</b>\n\n"
        f"{badge(sales, 'note')} Строка сохранена на диске — переживёт "
        "перезапуск, вписывать её никуда не надо.\n"
        f"{badge(sales, 'clock')} Логи пойдут сами в течение минуты, "
        "перезапускать ничего не нужно.\n"
        + tail + "\n\n"
        f"{badge(sales, 'info')} Сидеть в аккаунте с телефона можно. Главное — "
        "не завершай сеанс логгера в «Устройствах» и не запускай эту же "
        "строку где-то ещё.",
        {"inline_keyboard": rows},
    )
    # Процесс не трогаем: обход поднимется сам, как только увидит строку.
    # Раньше здесь был выход, и хостинг считал его падением — после нескольких
    # таких «падений» он переставал поднимать логгер, и бот замолкал совсем


@router.message(Command("logout"))
async def logout_command(message: Message, sales: SalesBot) -> None:
    """Закрыть сеансы логгера в аккаунте.

    Когда хозяина выкидывает с телефона, Telegram шлёт код входа на другое
    устройство — на сеанс логгера, куда хозяину не заглянуть. Закрыли сеансы
    логгера — других устройств нет, и код приходит по SMS.
    """
    if not sales.is_admin(message.from_user.id):
        return
    from sales.session_setup import drop, sessions_for

    closed = 0
    live = sales.resolver
    if live is not None:
        with suppress(Exception):
            await live.log_out()
            closed += 1
    sales.attach_resolver(None)
    sales.attach_market(None)

    for raw in sessions_for(sales.config):
        with suppress(Exception):
            from telethon import TelegramClient
            from telethon.sessions import StringSession

            client = TelegramClient(
                StringSession(raw), sales.config.api_id, sales.config.api_hash
            )
            await asyncio.wait_for(client.connect(), timeout=30)
            if await client.is_user_authorized():
                await client.log_out()
                closed += 1
            else:
                await client.disconnect()
        drop(sales.config.db_path, raw)

    await message.answer(
        f"{badge(sales, 'ok')} Сеансов логгера закрыто: {closed}\n\n"
        f"{badge(sales, 'info')} Входи на телефоне — код придёт по SMS. "
        "Логгер включишь потом через /session.",
        parse_mode="HTML",
    )


@router.message(Command("session"))
async def session_command(message: Message, sales: SalesBot) -> None:
    """Короткий путь ко входу, когда панель открывать некогда."""
    if not sales.is_admin(message.from_user.id):
        return
    if not (sales.config.api_id and sales.config.api_hash):
        await message.answer(
            f"{badge(sales, 'warn')} Нет API_ID и API_HASH — вход невозможен",
            parse_mode="HTML",
        )
        return

    await _login_cancel(sales, message.from_user.id)
    sales.pending_login[message.from_user.id] = {"step": "phone"}
    await _reply(
        message.answer, sales,
        f"{badge(sales, 'user')} <b>Вход в аккаунт логгера</b>\n\n"
        f"{badge(sales, 'note')} Пришли номер в формате "
        "<code>+79001234567</code>.\n"
        f"{badge(sales, 'info')} {LOGIN_HINT}",
        {"inline_keyboard": [[
            _button(sales, "back", "Отмена", callback_data="a:userbot")
        ]]},
    )


@router.callback_query(F.data == "a:userbot")
async def admin_userbot(callback: CallbackQuery, sales: SalesBot) -> None:
    """Что сейчас с аккаунтом логгера — чтобы не заходить в него самому.

    Каждый вход в аккаунт со стороны Telegram выглядит подозрительно и однажды
    кончается отозванной сессией. Поэтому всё нужное показываем здесь.
    """
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    await _login_cancel(sales, callback.from_user.id)  # «Отмена» ведёт сюда

    client = sales.resolver
    if client is None:
        await _reply(
            callback.message.edit_text, sales,
            f"{badge(sales, 'warn')} <b>Аккаунт логгера</b>\n\n"
            f"{badge(sales, 'info')} Userbot не подключён — логов нет.\n"
            f"{badge(sales, 'note')} Войди в аккаунт логгера прямо здесь, "
            "строка сессии сохранится на диске.",
            userbot_keyboard(sales),
        )
        await callback.answer()
        return

    lines = [f"{badge(sales, 'user')} <b>Аккаунт логгера</b>\n"]
    try:
        me = await client.get_me()
        nick = f"@{me.username}" if me.username else str(me.id)
        lines.append(f"{badge(sales, 'ok')} {html.escape(nick)} — на связи")
        lines.append(f"{badge(sales, 'info')} id: <code>{me.id}</code>")
        if getattr(me, "premium", False):
            lines.append(f"{badge(sales, 'star')} Premium: есть")
    except Exception as exc:
        lines.append(f"{badge(sales, 'warn')} Не отвечает: {html.escape(str(exc))}")
        lines.append("")
        lines.append(
            f"{badge(sales, 'note')} Если сессия отозвана — логгер сам "
            "перезапустится и возьмёт запасную строку из SESSION_STRING."
        )

    from sales.session_setup import load_all

    saved = load_all(sales.storage_path)
    if saved:
        spare = len(saved) - 1
        lines.append(
            f"{badge(sales, 'note')} Строка сессии на диске"
            + (f", запасных ещё {spare}" if spare > 0 else "")
        )

    try:
        from session_guard import describe

        state = await describe(client)
        lines.append(
            f"{badge(sales, 'status')} Сеансов на аккаунте: {state['count']}, "
            f"авто-выход через {state['ttl_days']} дн."
        )
        if state["names"]:
            lines.append(
                f"{badge(sales, 'info')} Устройства: "
                f"{html.escape(', '.join(state['names'][:6]))}"
            )
    except Exception as exc:  # сеансы не прочитались — не беда
        logger.info("Сеансы не показал: %s", exc)

    lines.append("")
    lines.append(
        f"{badge(sales, 'info')} Сидеть на аккаунте с телефона можно — логгеру "
        "это не мешает. Нельзя одно: завершать сеанс <b>Logger</b> в "
        "«Устройствах» и запускать ту же строку где-то ещё."
    )
    await _reply(
        callback.message.edit_text, sales, "\n".join(lines), userbot_keyboard(sales)
    )
    await callback.answer()


WHY_NAMES = {
    "seen": "лотов просмотрено",
    "known": "уже знаем",
    "ton": "за TON",
    "filtered": "мимо фильтров темы",
    "floor": "по цене и флору",
    "owner": "по продавцу",
    "no_username": "без ника",
    "repeats": "повторы",
    "retry": "отложено",
    "sent": "отправлено",
}


@router.callback_query(F.data == "a:why")
async def admin_why(callback: CallbackQuery, sales: SalesBot) -> None:
    """Где обход теряет лоты: счётчики прошлого круга без лазанья в логи."""
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    market = sales.market
    if market is None:
        await _reply(
            callback.message.edit_text, sales,
            f"{badge(sales, 'warn')} <b>Почему нет логов</b>\n\n"
            f"{badge(sales, 'info')} Обход маркета не запущен — значит нет "
            "живой сессии. Войди в аккаунт логгера: /session",
            admin_keyboard(sales),
        )
        await callback.answer()
        return

    stats = market.last_round or market.stats
    lines = [f"{badge(sales, 'diagnose')} <b>Почему нет логов</b>\n"]

    from time import monotonic

    if getattr(market, "last_round_at", 0):
        mins = (monotonic() - market.last_round_at) / 60
        lines.append(f"{badge(sales, 'clock')} Прошлый круг кончился: {mins:.0f} мин назад")

    started = getattr(market, "round_started_at", 0)
    if started:
        going = (monotonic() - started) / 60
        lines.append(
            f"{badge(sales, 'search')} Сейчас идёт круг: коллекций "
            f"{market.round_done} из {market.round_total}, {going:.0f} мин"
        )
    floods = getattr(market, "_floods", 0)
    lines.append(
        f"{badge(sales, 'queue')} Флудвейтов за круг: {floods}, "
        f"пауза {getattr(market, '_scan_delay', 0):.2f} сек"
    )
    if floods:
        lines.append(
            f"{badge(sales, 'warn')} Telegram придерживает запросы — круг идёт "
            "дольше, логи реже. Это не поломка, само разойдётся."
        )
    lines.append("")

    for key, name in WHY_NAMES.items():
        value = getattr(stats, key, 0)
        if value:
            lines.append(f"{badge(sales, 'ok' if key == 'sent' else 'info')} "
                         f"{name}: <b>{value}</b>")

    reasons = stats.reasons_line()
    if reasons:
        lines.append("")
        lines.append(f"{badge(sales, 'warn')} Продавцы отсеялись: {html.escape(reasons)}")

    if not stats.sent:
        lines.append("")
        lines.append(
            f"{badge(sales, 'note')} Отправлено ноль: смотри, на какой строке "
            "лоты кончились — это и есть фильтр, который душит поток."
        )

    await _reply(
        callback.message.edit_text, sales, "\n".join(lines), admin_keyboard(sales)
    )
    await callback.answer()


@router.callback_query(F.data == "a:tasks")
async def admin_tasks(callback: CallbackQuery, sales: SalesBot) -> None:
    """Очередь заданий, ждущих проверки."""
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    from sales.tasks import tier_by_id

    waiting = sales.store.tasks("review")
    counts = sales.store.tasks_count()
    head = (
        f"{badge(sales, 'grant')} <b>Задания</b>\n\n"
        f"{badge(sales, 'clock')} На проверке: {counts.get('review', 0)}\n"
        f"{badge(sales, 'ok')} Одобрено: {counts.get('done', 0)}\n"
        f"{badge(sales, 'warn')} Отклонено: {counts.get('declined', 0)}"
    )
    rows = []
    for task in waiting:
        tier = tier_by_id(task.tier)
        rows.append([_button(
            sales, "star",
            f"#{task.id} {task.mention} — {tier.term if tier else task.tier}",
            callback_data=f"a:taskshow:{task.id}",
        )])
    rows.append([_button(sales, "back", "Назад", callback_data="a:menu")])
    await _reply(callback.message.edit_text, sales, head, {"inline_keyboard": rows})
    await callback.answer()


@router.callback_query(F.data == "a:team")
async def admin_team(callback: CallbackQuery, sales: SalesBot) -> None:
    """Заявки в тиму и те, кто уже работает."""
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    counts = sales.store.team_count()
    waiting = sales.store.team_list("review")
    members = sales.store.team_list("member")
    head = (
        f"{badge(sales, 'users')} <b>Топ тима</b>\n\n"
        f"{badge(sales, 'clock')} Заявок: {counts.get('review', 0)}\n"
        f"{badge(sales, 'ok')} В тиме: {counts.get('member', 0)}\n"
        f"{badge(sales, 'warn')} Отклонено: {counts.get('declined', 0)}"
    )
    rows = []
    for member in waiting:
        rows.append([_button(
            sales, "grant", f"Заявка: {member.mention}",
            callback_data=f"a:teamshow:{member.user_id}",
        )])
    for member in members:
        mark = " — не работает" if member.idle_at else ""
        rows.append([_button(
            sales, "user", f"{member.mention}{mark}",
            callback_data=f"a:teamshow:{member.user_id}",
        )])
    rows.append([_button(
        sales, "messages", "Кто писал боту", callback_data="a:inbox"
    )])
    rows.append([_button(sales, "back", "Назад", callback_data="a:menu")])
    await _reply(callback.message.edit_text, sales, head, {"inline_keyboard": rows})
    await callback.answer()


# Слова, по которым видно: человек просился в тиму
TEAM_WORDS = ("тим", "заявк", "работ", "хочу", "прим", "вступ")


def _wants_team(text: str) -> bool:
    """Похоже ли сообщение на заявку — такие в списке помечаем."""
    lowered = (text or "").lower()
    return any(word in lowered for word in TEAM_WORDS)


@router.callback_query(F.data == "a:inbox")
async def admin_inbox(callback: CallbackQuery, sales: SalesBot) -> None:
    """Кто писал боту: из этого списка человека можно сразу взять в тиму."""
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    people = sales.store.inbox_people(limit=40)
    head = (
        f"{badge(sales, 'messages')} <b>Кто писал боту</b>\n\n"
        f"{badge(sales, 'note')} Сообщений всего: {sales.store.inbox_count()}\n"
        f"{badge(sales, 'info')} Жми человека — увидишь, что он писал, "
        "и сможешь взять его в тиму."
    )
    if not people:
        head += (
            f"\n\n{badge(sales, 'warn')} Пока пусто. Переписку логгер помнит "
            "с этого обновления: то, что писали раньше, Telegram боту уже "
            "не отдаст."
        )

    rows = []
    for person in people:
        who = f"@{person['username']}" if person["username"] else (
            person["name"] or str(person["user_id"])
        )
        # Просился в тиму — такого показываем значком «заявка»
        key = "grant" if _wants_team(person["text"]) else "user"
        rows.append([_button(
            sales, key, f"{who} — {person['n']} сообщ.",
            callback_data=f"a:inboxshow:{person['user_id']}",
        )])
    rows.append([_button(sales, "back", "К тиме", callback_data="a:team")])
    await _reply(callback.message.edit_text, sales, head, {"inline_keyboard": rows})
    await callback.answer()


@router.callback_query(F.data == "a:log")
async def admin_log(callback: CallbackQuery, sales: SalesBot) -> None:
    """Журнал: что вообще происходило в боте. Логгер помнит всё."""
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    rows = sales.store.events(limit=25)
    lines = [
        f"{badge(sales, 'stats')} <b>Журнал</b>\n",
        f"{badge(sales, 'note')} Записей всего: {sales.store.events_count()}\n",
    ]
    for row in rows:
        stamp = (row["created_at"] or "")[5:16].replace("T", " ")
        who = f"@{row['username']}" if row["username"] else str(row["user_id"])
        detail = html.escape((row["detail"] or "")[:60]) or row["kind"]
        lines.append(f"{badge(sales, 'info')} {stamp} {html.escape(who)} — {detail}")
    if not rows:
        lines.append(f"{badge(sales, 'warn')} Пока пусто")

    await _reply(
        callback.message.edit_text, sales, "\n".join(lines),
        {"inline_keyboard": [
            [_button(sales, "messages", "Кто писал боту", callback_data="a:inbox")],
            [_button(sales, "back", "Назад", callback_data="a:menu")],
        ]},
    )
    await callback.answer()


@router.callback_query(F.data.startswith("a:inboxshow:"))
async def admin_inbox_show(callback: CallbackQuery, sales: SalesBot) -> None:
    """Вся переписка с человеком и кнопка «Взять в тиму»."""
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    user_id = int(callback.data.rsplit(":", 1)[1])
    messages = sales.store.inbox_of(user_id, limit=15)
    known = sales.store.known_user(user_id)
    who = f"@{known.username}" if known and known.username else str(user_id)

    lines = [
        f"{badge(sales, 'user')} <b>{html.escape(who)}</b> "
        f"(<code>{user_id}</code>)\n"
    ]
    member = sales.store.team_member(user_id)
    if member is not None:
        lines.append(f"{badge(sales, 'status')} В тиме: {member.status}\n")
    for row in reversed(messages):
        stamp = (row["created_at"] or "")[11:16]
        body = html.escape(row["text"]) or "<i>фото</i>"
        lines.append(f"{badge(sales, 'note')} {stamp} — {body}")
    if not messages:
        lines.append(f"{badge(sales, 'warn')} Сообщений не сохранилось")

    events = [e for e in sales.store.events_of(user_id, limit=12)
              if e["kind"] != "message"]
    if events:
        lines.append("")
        lines.append(f"{badge(sales, 'stats')} <b>Что делал</b>")
        for row in events:
            stamp = (row["created_at"] or "")[11:16]
            lines.append(
                f"{badge(sales, 'info')} {stamp} — "
                f"{html.escape(row['detail'] or row['kind'])}"
            )

    rows = []
    if member is None or member.status != "member":
        rows.append([_button(
            sales, "ok", "Взять в тиму", callback_data=f"a:teamadd:{user_id}"
        )])
    rows.append([_button(sales, "messages", "К переписке", callback_data="a:inbox")])
    rows.append([_button(sales, "back", "К тиме", callback_data="a:team")])
    await _reply(
        callback.message.edit_text, sales, "\n".join(lines),
        {"inline_keyboard": rows},
    )
    await callback.answer()


@router.callback_query(F.data.startswith("a:teamadd:"))
async def admin_team_add(callback: CallbackQuery, sales: SalesBot) -> None:
    """Взять человека в тиму без заявки: он просил, а заявка не сохранилась."""
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    from sales.team import RULE, TEAM_LINK, bot_line

    user_id = int(callback.data.rsplit(":", 1)[1])
    known = sales.store.known_user(user_id)
    sales.store.team_request(
        user_id, "взят вручную", known.username if known else ""
    )
    sales.store.set_team_status(user_id, "member")
    sales.store.save_event(
        user_id, "team", "взят в тиму вручную", known.username if known else ""
    )

    await sales._safe_send(
        user_id,
        f"{badge(sales, 'party')} <b>Тебя приняли в топ тиму</b>\n\n"
        f"{badge(sales, 'link')} Группа работы: {TEAM_LINK}\n"
        f"{badge(sales, 'gift')} Бот для работы: {html.escape(bot_line())}\n\n"
        f"{badge(sales, 'warn')} {RULE}",
        parse_mode="HTML",
    )
    who = f"@{known.username}" if known and known.username else str(user_id)
    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'ok')} <b>{html.escape(who)} в тиме</b>\n"
        f"{badge(sales, 'link')} Ссылку и бота отправил ему в личку",
        {"inline_keyboard": [
            [_button(sales, "messages", "К переписке", callback_data="a:inbox")],
            [_button(sales, "back", "К тиме", callback_data="a:team")],
        ]},
    )
    await callback.answer("Принят")


@router.callback_query(F.data.startswith("a:teamshow:"))
async def admin_team_show(callback: CallbackQuery, sales: SalesBot) -> None:
    """Карточка человека: заявку — принять, работника — отметить или выгнать."""
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    user_id = int(callback.data.rsplit(":", 1)[1])
    member = sales.store.team_member(user_id)
    if member is None:
        await callback.answer("Не найден", show_alert=True)
        return

    head = (
        f"{badge(sales, 'users')} <b>Топ тима</b>\n"
        f"{badge(sales, 'user')} {member.mention} (<code>{member.user_id}</code>)\n"
        f"{badge(sales, 'status')} Статус: {member.status}"
    )
    if member.idle_at:
        head += f"\n{badge(sales, 'warn')} Отмечен как не работающий"
    head += f"\n\n{html.escape(member.note) or '—'}"

    if member.status == "member":
        rows = [
            [_button(sales, "warn", "Не работает", callback_data=f"a:teamidle:{user_id}")],
            [_button(sales, "revoke", "Исключить", callback_data=f"a:teamno:{user_id}")],
            [_button(sales, "back", "К тиме", callback_data="a:team")],
        ]
    else:
        rows = team_review_keyboard(sales, user_id)["inline_keyboard"] + [
            [_button(sales, "back", "К тиме", callback_data="a:team")]
        ]
    await _reply(callback.message.edit_text, sales, head, {"inline_keyboard": rows})
    await callback.answer()


@router.callback_query(F.data.startswith("a:teamok:"))
async def admin_team_accept(callback: CallbackQuery, sales: SalesBot) -> None:
    """Принят: шлём ссылку на группу, бота для работы и правило про 2 дня."""
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    from sales.team import RULE, TEAM_LINK, bot_line

    user_id = int(callback.data.rsplit(":", 1)[1])
    member = sales.store.team_member(user_id)
    if member is None:
        await callback.answer("Не найден", show_alert=True)
        return
    if not sales.store.set_team_status(user_id, "member"):
        await callback.answer("Уже в тиме", show_alert=True)
        return
    sales.store.save_event(user_id, "team", "принят в тиму", member.username)

    await sales._safe_send(
        user_id,
        f"{badge(sales, 'party')} <b>Тебя приняли в топ тиму</b>\n\n"
        f"{badge(sales, 'link')} Группа работы: {TEAM_LINK}\n"
        f"{badge(sales, 'gift')} Бот для работы: {html.escape(bot_line())}\n\n"
        f"{badge(sales, 'warn')} {RULE}",
        parse_mode="HTML",
    )
    await _reply(
        callback.message.answer, sales,
        f"{badge(sales, 'ok')} <b>{member.mention} в тиме</b> — ссылку отправил",
        {"inline_keyboard": [[
            _button(sales, "back", "К тиме", callback_data="a:team")
        ]]},
    )
    await callback.answer("Принят")


@router.callback_query(F.data.startswith("a:teamno:"))
async def admin_team_decline(callback: CallbackQuery, sales: SalesBot) -> None:
    """Отказ по заявке или исключение из тимы."""
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    user_id = int(callback.data.rsplit(":", 1)[1])
    member = sales.store.team_member(user_id)
    if member is None:
        await callback.answer("Не найден", show_alert=True)
        return

    was_member = member.status == "member"
    if not sales.store.set_team_status(user_id, "declined"):
        await callback.answer("Заявка уже закрыта", show_alert=True)
        return
    sales.store.save_event(
        user_id, "team", "исключён" if was_member else "заявка отклонена",
        member.username,
    )

    await sales._safe_send(
        user_id,
        f"{badge(sales, 'warn')} Ты вне тимы — не работал."
        if was_member else
        f"{badge(sales, 'warn')} Заявку в тиму не принял. "
        "Можно подать заново, когда будет что показать.",
        parse_mode="HTML",
    )
    await _reply(
        callback.message.answer, sales,
        f"{badge(sales, 'warn')} <b>{member.mention}</b> — "
        + ("исключён" if was_member else "заявка отклонена"),
        {"inline_keyboard": [[
            _button(sales, "back", "К тиме", callback_data="a:team")
        ]]},
    )
    await callback.answer("Готово")


@router.callback_query(F.data.startswith("a:teamidle:"))
async def admin_team_idle(callback: CallbackQuery, sales: SalesBot) -> None:
    """Отметка «не работает»: человеку уходит предупреждение об исключении."""
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    from sales.team import IDLE_DAYS

    user_id = int(callback.data.rsplit(":", 1)[1])
    member = sales.store.team_member(user_id)
    if member is None or not sales.store.mark_team_idle(user_id):
        await callback.answer("Он не в тиме", show_alert=True)
        return
    sales.store.save_event(user_id, "team", "отмечен: не работает", member.username)

    await sales._safe_send(
        user_id,
        f"{badge(sales, 'warn')} <b>Ты не работаешь</b>\n\n"
        f"{badge(sales, 'clock')} Кто не работает {IDLE_DAYS} дня — "
        "исключается из тимы. Логгер даётся под работу, а не просто так.\n"
        f"{badge(sales, 'info')} Возьмись за лоты — и отметку снимут.",
        parse_mode="HTML",
    )
    await _reply(
        callback.message.answer, sales,
        f"{badge(sales, 'warn')} <b>{member.mention}</b> отмечен — "
        f"предупреждение отправил",
        {"inline_keyboard": [[
            _button(sales, "back", "К тиме", callback_data="a:team")
        ]]},
    )
    await callback.answer("Отметил")


@router.callback_query(F.data.startswith("a:taskshow:"))
async def admin_task_show(callback: CallbackQuery, sales: SalesBot) -> None:
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    from sales.tasks import tier_by_id

    task = sales.store.task(int(callback.data.rsplit(":", 1)[1]))
    if task is None:
        await callback.answer("Заявка не найдена", show_alert=True)
        return

    tier = tier_by_id(task.tier)
    head = (
        f"{badge(sales, 'grant')} <b>Задание #{task.id}</b>\n"
        f"{badge(sales, 'user')} От: {task.mention}\n"
        f"{badge(sales, 'price')} {tier.name if tier else task.tier}, "
        f"доступ на {tier.term if tier else '?'}\n\n"
        f"{html.escape(task.proof) or '—'}"
    )
    if task.photo_id:
        await callback.message.answer_photo(
            task.photo_id, caption=head, parse_mode="HTML",
            reply_markup=_as_markup(task_review_keyboard(sales, task.id)),
        )
    else:
        await _reply(
            callback.message.edit_text, sales, head,
            task_review_keyboard(sales, task.id),
        )
    await callback.answer()


@router.callback_query(F.data.startswith("a:taskok:"))
async def admin_task_accept(callback: CallbackQuery, sales: SalesBot) -> None:
    """Задание засчитано — выдаём подписку на срок уровня."""
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    from sales.tasks import tier_by_id

    task = sales.store.task(int(callback.data.rsplit(":", 1)[1]))
    if task is None or task.status != "review":
        await callback.answer("Заявка уже закрыта", show_alert=True)
        return

    tier = tier_by_id(task.tier)
    if tier is None:
        await callback.answer("Неизвестный уровень задания", show_alert=True)
        return

    subscription = sales.store.grant(
        task.user_id, task.tier, tier.days, username=task.username
    )
    sales.store.set_task_status(task.id, "done")
    note = await _send_invite(sales, task.user_id, subscription)
    sales.schedule_backup()

    await _reply(
        callback.message.answer, sales,
        f"{badge(sales, 'ok')} <b>Задание #{task.id} засчитано</b>\n"
        f"{badge(sales, 'user')} {task.mention} — доступ на {tier.term}{note}",
        {"inline_keyboard": [[
            _button(sales, "back", "К заданиям", callback_data="a:tasks")
        ]]},
    )
    await callback.answer("Доступ выдан")


@router.callback_query(F.data.startswith("a:taskno:"))
async def admin_task_decline(callback: CallbackQuery, sales: SalesBot) -> None:
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    task = sales.store.task(int(callback.data.rsplit(":", 1)[1]))
    if task is None or task.status != "review":
        await callback.answer("Заявка уже закрыта", show_alert=True)
        return

    sales.store.set_task_status(task.id, "declined")
    await sales._safe_send(
        task.user_id,
        f"{badge(sales, 'warn')} Задание не засчитали. Пришли пруфы получше: "
        "скриншот размещения и ссылки на сами сообщения.",
        parse_mode="HTML",
    )
    await _reply(
        callback.message.answer, sales,
        f"{badge(sales, 'warn')} <b>Задание #{task.id} отклонено</b>",
        {"inline_keyboard": [[
            _button(sales, "back", "К заданиям", callback_data="a:tasks")
        ]]},
    )
    await callback.answer("Отклонено")


@router.callback_query(F.data == "a:ads")
async def admin_ads(callback: CallbackQuery, sales: SalesBot) -> None:
    """Очередь реклам, ждущих проверки."""
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    from sales.ads import plan_by_id

    waiting = sales.store.ads("review")
    counts = sales.store.ads_count()
    head = (
        f"{badge(sales, 'messages')} <b>Реклама</b>\n\n"
        f"{badge(sales, 'clock')} На проверке: {counts.get('review', 0)}\n"
        f"{badge(sales, 'ok')} Опубликовано: {counts.get('published', 0)}\n"
        f"{badge(sales, 'warn')} Отклонено: {counts.get('declined', 0)}\n"
        f"{badge(sales, 'note')} Ждут текста: {counts.get('paid', 0)}"
    )
    rows = [
        [_button(
            sales, "star",
            f"#{ad.id} {ad.mention} — {(plan_by_id(ad.plan).name if plan_by_id(ad.plan) else ad.plan)}",
            callback_data=f"a:adshow:{ad.id}",
        )]
        for ad in waiting
    ]
    rows.append([
        _button(sales, "note", "Разместить самому", callback_data="a:post")
    ])
    rows.append([_button(sales, "back", "Назад", callback_data="a:menu")])
    await _reply(callback.message.edit_text, sales, head, {"inline_keyboard": rows})
    await callback.answer()


@router.callback_query(F.data.startswith("a:adshow:"))
async def admin_ad_show(callback: CallbackQuery, sales: SalesBot) -> None:
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    from sales.ads import plan_by_id

    ad = sales.store.ad(int(callback.data.rsplit(":", 1)[1]))
    if ad is None:
        await callback.answer("Заявка не найдена", show_alert=True)
        return

    plan = plan_by_id(ad.plan)
    head = (
        f"{badge(sales, 'messages')} <b>Реклама #{ad.id}</b>\n"
        f"{badge(sales, 'user')} От: {ad.mention}\n"
        f"{badge(sales, 'price')} {plan.name if plan else ad.plan}"
        f" ({plan.term if plan else '—'})\n\n{ad.text}"
    )
    if getattr(ad, "photo_id", ""):
        await callback.message.answer_photo(
            ad.photo_id, caption=head, parse_mode="HTML",
            reply_markup=_as_markup(ad_review_keyboard(sales, ad.id)),
        )
    else:
        await _reply(
            callback.message.edit_text, sales, head,
            ad_review_keyboard(sales, ad.id),
        )
    await callback.answer()


@router.callback_query(F.data.startswith("a:adok:"))
async def admin_ad_publish(callback: CallbackQuery, sales: SalesBot) -> None:
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    ad = sales.store.ad(int(callback.data.rsplit(":", 1)[1]))
    if ad is None or ad.status != "review":
        await callback.answer("Заявка уже закрыта", show_alert=True)
        return

    await callback.answer("Рассылаю")
    delivered, failed = await sales.publish_ad(ad)
    if not delivered:
        await callback.answer("Никому не дошло, смотри логи", show_alert=True)
        return

    sales.store.set_ad_status(ad.id, "published")
    await sales._safe_send(
        ad.user_id,
        f"{badge(sales, 'party')} Твоя реклама разослана в боте: "
        f"{delivered} чел. Спасибо!",
        parse_mode="HTML",
    )
    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'ok')} <b>Реклама #{ad.id} разослана</b>\n\n"
        f"{badge(sales, 'users')} Доставлено: <b>{delivered}</b>\n"
        f"{badge(sales, 'warn')} Не дошло: {failed}",
        {"inline_keyboard": [[
            _button(sales, "back", "К заявкам", callback_data="a:ads")
        ]]},
    )


@router.callback_query(F.data.startswith("a:adno:"))
async def admin_ad_decline(callback: CallbackQuery, sales: SalesBot) -> None:
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    ad = sales.store.ad(int(callback.data.rsplit(":", 1)[1]))
    if ad is None or ad.status != "review":
        await callback.answer("Заявка уже закрыта", show_alert=True)
        return

    sales.store.set_ad_status(ad.id, "declined")
    await sales._safe_send(
        ad.user_id,
        f"{badge(sales, 'warn')} Рекламу не пропустили. "
        "Напиши администратору — вернём оплату или поправим текст.",
        parse_mode="HTML",
    )
    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'warn')} <b>Реклама #{ad.id} отклонена</b>",
        {"inline_keyboard": [[
            _button(sales, "back", "К заявкам", callback_data="a:ads")
        ]]},
    )
    await callback.answer("Отклонено")


@router.callback_query(F.data == "a:post")
async def admin_post(callback: CallbackQuery, sales: SalesBot) -> None:
    """Пост в группу от имени бота — реклама себе или объявление."""
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    sales.awaiting_admin[callback.from_user.id] = "post"
    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'note')} <b>Своя реклама</b>\n\n"
        f"{badge(sales, 'info')} Пришли текст или картинку с подписью — покажу и "
        "спрошу, куда отправить: всем в личку, с закрепом или в группу.\n"
        f"{badge(sales, 'ok')} Тебе это бесплатно.",
        {"inline_keyboard": [[
            _button(sales, "back", "Отмена", callback_data="a:menu")
        ]]},
    )
    await callback.answer()


@router.callback_query(F.data.startswith("a:postgo:"))
async def admin_post_send(callback: CallbackQuery, sales: SalesBot) -> None:
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    text, photo_id = sales.pending_post.pop(callback.from_user.id, ("", ""))
    if not text and not photo_id:
        await callback.answer("Текст потерялся, набери заново", show_alert=True)
        return

    where = callback.data.rsplit(":", 1)[1]
    # «Везде» — и в группу с закрепом, и всем в боте с закрепом, за одно нажатие
    everywhere = where == "all"
    markup = post_keyboard(sales, with_team=True)

    if where in {"chat", "all"}:
        posted = await _post_to_chat(sales, text, photo_id, markup, pin=everywhere)
        if not posted:
            await callback.answer("В группу не ушло, смотри логи", show_alert=True)
            if not everywhere:
                return

        if not everywhere:
            await _reply(
                callback.message.edit_text, sales,
                f"{badge(sales, 'ok')} <b>Опубликовано в группе</b>",
                admin_keyboard(sales),
            )
            await callback.answer("Готово")
            return

    await callback.answer("Рассылаю")
    delivered, failed = await broadcast(
        sales, text, pin=where in {"botpin", "all"}, photo_id=photo_id,
        markup=markup,
    )
    where_line = (
        f"{badge(sales, 'messages')} В группе: закреплено\n" if everywhere else ""
    )
    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'ok')} <b>Пост ушёл</b>\n\n"
        + where_line
        + f"{badge(sales, 'users')} Доставлено в боте: <b>{delivered}</b>\n"
        f"{badge(sales, 'warn')} Не дошло: {failed}",
        admin_keyboard(sales),
    )


async def _post_to_chat(
    sales: "SalesBot", text: str, photo_id: str, markup: dict | None,
    pin: bool = False,
) -> bool:
    """Пост в группу логгера. False — Telegram не дал, причина в логе."""
    try:
        if photo_id:
            message = await sales.bot.send_photo(
                sales.config.chat_id, photo_id, caption=text, parse_mode="HTML",
                reply_markup=_as_markup(markup) if markup else None,
            )
        else:
            message = await sales.bot.send_message(
                sales.config.chat_id, text, parse_mode="HTML",
                reply_markup=_as_markup(markup) if markup else None,
            )
    except Exception as exc:
        logger.warning("Пост в группу не ушёл: %s", exc)
        return False

    if pin:
        try:
            await sales.bot.pin_chat_message(
                sales.config.chat_id, message.message_id, disable_notification=True
            )
        except Exception as exc:  # без прав на закреп пост всё равно стоит
            logger.warning("В группе не закрепил: %s", exc)
    return True


@router.callback_query(F.data == "a:cast")
async def admin_cast(callback: CallbackQuery, sales: SalesBot) -> None:
    """Рассылка: сначала текст, потом подтверждение."""
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    sales.awaiting_admin[callback.from_user.id] = "cast"
    people = len(sales.store.all_user_ids())
    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'messages')} <b>Рассылка</b>\n\n"
        f"{badge(sales, 'users')} Получателей: <b>{people}</b>\n"
        f"{badge(sales, 'note')} Пришли текст или картинку с подписью — покажу, "
        "как это будет выглядеть, и спрошу подтверждение.",
        {"inline_keyboard": [[
            _button(sales, "back", "Отмена", callback_data="a:menu")
        ]]},
    )
    await callback.answer()


@router.callback_query(F.data == "a:castgo")
async def admin_cast_send(callback: CallbackQuery, sales: SalesBot) -> None:
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    text, photo_id = sales.pending_cast.pop(callback.from_user.id, ("", ""))
    if not text and not photo_id:
        await callback.answer("Текст потерялся, набери заново", show_alert=True)
        return

    await callback.answer("Рассылаю")
    sent, failed = await broadcast(sales, text, photo_id=photo_id)
    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'ok')} <b>Рассылка ушла</b>\n\n"
        f"{badge(sales, 'users')} Доставлено: <b>{sent}</b>\n"
        f"{badge(sales, 'warn')} Не дошло: {failed}",
        admin_keyboard(sales),
    )


async def broadcast(
    sales: "SalesBot", text: str, pin: bool = False, photo_id: str = "",
    markup: dict | None = None,
) -> tuple[int, int]:
    """Шлём всем, кто писал боту. Заблокировавшие — просто не в счёт.

    С картинкой пост уходит фотографией, а текст становится подписью: так его
    видно целиком, без отдельного сообщения под картинкой.
    """
    sent = failed = 0
    for user_id in sales.store.all_user_ids():
        try:
            buttons = _as_markup(markup) if markup else None
            if photo_id:
                message = await sales.bot.send_photo(
                    user_id, photo_id, caption=text, parse_mode="HTML",
                    reply_markup=buttons,
                )
            else:
                message = await sales.bot.send_message(
                    user_id, text, parse_mode="HTML", reply_markup=buttons,
                )
            sent += 1
            if pin:
                try:
                    await sales.bot.pin_chat_message(
                        user_id, message.message_id, disable_notification=True
                    )
                except Exception as exc:  # без закрепа сообщение всё равно дошло
                    logger.debug("Не закрепил у %s: %s", user_id, exc)
        except Exception as exc:
            failed += 1
            logger.debug("Рассылка не дошла %s: %s", user_id, exc)
        # Telegram не любит больше ~30 сообщений в секунду
        await asyncio.sleep(CAST_DELAY)
    logger.info("Рассылка: доставлено %s, не дошло %s", sent, failed)
    return sent, failed


@router.callback_query(F.data == "a:menu")
async def admin_menu(callback: CallbackQuery, sales: SalesBot) -> None:
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    sales.awaiting_admin.pop(callback.from_user.id, None)
    sales.awaiting_deal.discard(callback.from_user.id)
    sales.pending_grant.pop(callback.from_user.id, None)
    sales.pending_vip.pop(callback.from_user.id, None)
    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'admin')} <b>Панель управления</b>",
        admin_keyboard(sales),
    )
    await callback.answer()


# Кнопка «выбрать человека» отдаёт его id самим Telegram — ни ника, ни цифр
# вводить не нужно. Номер запроса свой у каждого действия, чтобы не путать
REQUEST_GRANT = 1
REQUEST_REVOKE = 2
REQUEST_VIP = 3

REQUEST_IDS = {"grant": REQUEST_GRANT, "revoke": REQUEST_REVOKE,
               "vipgive": REQUEST_VIP}
PICKER_LABELS = {"grant": "Выбрать человека", "revoke": "Выбрать, у кого забрать",
                 "vipgive": "Выбрать, кому VIP"}


def picker_keyboard(action: str):
    """Клавиатура с выбором пользователя из своих чатов."""
    from aiogram.types import (
        KeyboardButton,
        KeyboardButtonRequestUsers,
        ReplyKeyboardMarkup,
    )

    request_id = REQUEST_IDS.get(action, REQUEST_REVOKE)
    label = PICKER_LABELS.get(action, "Выбрать человека")
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(
            text=label,
            request_users=KeyboardButtonRequestUsers(
                request_id=request_id,
                user_is_bot=False,
                max_quantity=1,
                request_username=True,
                request_name=True,
            ),
        )]],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


# Сколько человек показывать на одной странице списка
PAGE_SIZE = 8

# Какой кнопкой отзовётся выбранный человек — своя для каждого действия
PICK_PREFIX = {
    "grant": "a:who",
    "revoke": "a:unwho",
    "vipgive": "a:vipwho",
    "viptake": "a:vipunwho",
}


def people_keyboard(sales: "SalesBot", people: list, action: str, page: int = 0) -> dict:
    """Список людей кнопками: на кнопке ник, id никто не набирает.

    Выдаём тем, кто уже нажал /start, — только им бот может написать ссылку.
    """
    pick = PICK_PREFIX.get(action, "a:who")
    start = max(0, page) * PAGE_SIZE
    rows = [
        [_button(sales, "user", label, callback_data=f"{pick}:{user_id}")]
        for user_id, label in people[start:start + PAGE_SIZE]
    ]

    nav = []
    if start:
        nav.append(_button(sales, "back", "Назад",
                           callback_data=f"a:{action}:{page - 1}"))
    if start + PAGE_SIZE < len(people):
        nav.append(_button(sales, "search", "Ещё",
                           callback_data=f"a:{action}:{page + 1}"))
    if nav:
        rows.append(nav)

    if action in ("grant", "vipgive"):
        # Забрать можно только у того, кто есть в списке, а выдать — кому угодно
        rows.append([_button(sales, "search", "Другой человек",
                             callback_data=f"a:find:{action}")])
    rows.append([_button(sales, "back", "Отмена", callback_data="a:menu")])
    return {"inline_keyboard": rows}


def _page(data: str) -> int:
    """Номер страницы из a:grant:2. Без номера — первая."""
    parts = data.split(":")
    return int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0


def grant_candidates(sales: "SalesBot") -> list[tuple[int, str]]:
    """Кому можно выдать: нажавшие /start, свежие первыми."""
    return [(user.user_id, user.label()) for user in sales.store.known_users()]


def revoke_candidates(sales: "SalesBot") -> list[tuple[int, str]]:
    """У кого забрать: действующие подписчики."""
    names = {user.user_id: user.label() for user in sales.store.known_users()}
    out = []
    for sub in sales.store.active_subscriptions():
        label = f"@{sub.username}" if sub.username else names.get(sub.user_id, "")
        out.append((sub.user_id, f"{label or sub.user_id} — {sub.left_label()}"))
    return out


@router.callback_query(F.data.startswith("a:grant"))
async def admin_ask_grant(callback: CallbackQuery, sales: SalesBot) -> None:
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    sales.awaiting_admin.pop(callback.from_user.id, None)
    people = grant_candidates(sales)
    if not people:
        await _reply(
            callback.message.edit_text, sales,
            f"{badge(sales, 'grant')} <b>Кому выдать доступ?</b>\n\n"
            "Боту ещё никто не писал. Пусть человек нажмёт /start — "
            "и появится в списке.",
            {"inline_keyboard": [
                [_button(sales, "search", "Другой человек",
                         callback_data="a:find:grant")],
                [_button(sales, "back", "Отмена", callback_data="a:menu")],
            ]},
        )
        await callback.answer()
        return

    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'grant')} <b>Кому выдать доступ?</b>\n\n"
        f"Нажимали /start: <b>{len(people)}</b>",
        people_keyboard(sales, people, "grant", _page(callback.data)),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("a:who:"))
async def admin_pick_person(callback: CallbackQuery, sales: SalesBot) -> None:
    """Человек выбран из списка — спрашиваем срок."""
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    user_id = int(callback.data.rsplit(":", 1)[1])
    username = next(
        (u.username for u in sales.store.known_users() if u.user_id == user_id), ""
    )
    sales.pending_grant[callback.from_user.id] = (user_id, username)

    who = f"@{html.escape(username)}" if username else f"<code>{user_id}</code>"
    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'grant')} <b>{who}</b>\n\nНа сколько выдать доступ?",
        terms_keyboard(sales),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("a:unwho:"))
async def admin_pick_revoke(callback: CallbackQuery, sales: SalesBot) -> None:
    """Подписчик выбран из списка — забираем доступ."""
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    user_id = int(callback.data.rsplit(":", 1)[1])
    removed = sales.store.revoke(user_id)
    sales.schedule_backup()
    await sales.access.kick(user_id)
    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'ok' if removed else 'warn')} <code>{user_id}</code> — "
        + ("доступ забран" if removed else "такой подписки не было"),
        admin_keyboard(sales),
    )
    await callback.answer("Готово")


def vip_candidates(sales: "SalesBot") -> list[tuple[int, str]]:
    """У кого забрать VIP: действующие держатели."""
    return [
        (vip.user_id, f"{vip.mention} — {vip.left_label()}")
        for vip in sales.store.vip_holders()
    ]


def admin_vip_keyboard(sales: "SalesBot") -> dict:
    return {"inline_keyboard": [
        [
            _button(sales, "grant", "Выдать VIP", callback_data="a:vipgive"),
            _button(sales, "revoke", "Забрать VIP", callback_data="a:viptake"),
        ],
        [_button(sales, "back", "Назад", callback_data="a:menu")],
    ]}


@router.callback_query(F.data == "a:vip")
async def admin_vip(callback: CallbackQuery, sales: SalesBot) -> None:
    """Кто держит VIP-место и до какого времени."""
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    holders = sales.store.vip_holders()
    if holders:
        body = "\n".join(
            f"{html.escape(vip.mention)} — "
            f"{vip.until_label(sales.config.timezone)} ({vip.left_label()})"
            for vip in holders
        )
    else:
        body = "Место свободно"

    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'taken')} <b>VIP-место</b>\n\n{body}",
        admin_vip_keyboard(sales),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("a:vipgive"))
async def admin_ask_vip(callback: CallbackQuery, sales: SalesBot) -> None:
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    sales.awaiting_admin.pop(callback.from_user.id, None)
    people = grant_candidates(sales)
    if not people:
        await _reply(
            callback.message.edit_text, sales,
            f"{badge(sales, 'taken')} <b>Кому выдать VIP?</b>\n\n"
            "Боту ещё никто не писал. Пусть человек нажмёт /start.",
            {"inline_keyboard": [
                [_button(sales, "search", "Другой человек",
                         callback_data="a:find:vipgive")],
                [_button(sales, "back", "Отмена", callback_data="a:menu")],
            ]},
        )
        await callback.answer()
        return

    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'taken')} <b>Кому выдать VIP?</b>",
        people_keyboard(sales, people, "vipgive", _page(callback.data)),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("a:viptake"))
async def admin_ask_vip_revoke(callback: CallbackQuery, sales: SalesBot) -> None:
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    people = vip_candidates(sales)
    if not people:
        await _reply(
            callback.message.edit_text, sales,
            f"{badge(sales, 'taken')} <b>VIP-место свободно</b>",
            admin_vip_keyboard(sales),
        )
        await callback.answer()
        return

    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'revoke')} <b>У кого забрать VIP?</b>",
        people_keyboard(sales, people, "viptake", _page(callback.data)),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("a:vipwho:"))
async def admin_pick_vip(callback: CallbackQuery, sales: SalesBot) -> None:
    """Человек выбран — спрашиваем, на сколько давать VIP."""
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    user_id = int(callback.data.rsplit(":", 1)[1])
    known = sales.store.known_user(user_id)
    username = known.username if known else ""
    sales.pending_vip[callback.from_user.id] = (user_id, username)

    who = f"@{html.escape(username)}" if username else f"<code>{user_id}</code>"
    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'taken')} <b>{who}</b>\n\nНа сколько выдать VIP?",
        terms_keyboard(sales, "a:vipterm"),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("a:vipunwho:"))
async def admin_take_vip(callback: CallbackQuery, sales: SalesBot) -> None:
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    user_id = int(callback.data.rsplit(":", 1)[1])
    removed = sales.store.revoke_vip(user_id)
    sales.schedule_backup()
    if removed:
        await sales._safe_send(user_id, "VIP-место забрали.")
    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'ok' if removed else 'warn')} <code>{user_id}</code> — "
        + ("VIP забран" if removed else "VIP у него и не было"),
        admin_vip_keyboard(sales),
    )
    await callback.answer("Готово")


@router.callback_query(F.data.startswith("a:vipterm:"))
async def admin_vip_term(callback: CallbackQuery, sales: SalesBot) -> None:
    """Срок выбран — выдаём VIP. Занятость места админа не держит."""
    admin = callback.from_user.id
    if not sales.is_admin(admin):
        await callback.answer()
        return

    target = sales.pending_vip.pop(admin, None)
    if target is None:
        await callback.answer("Кому выдавать — забылось, начни заново", show_alert=True)
        return

    hours = float(callback.data.rsplit(":", 1)[1])
    user_id, username = target
    vip = sales.store.grant_vip(user_id, hours, username=username, source="admin")
    sales.schedule_backup()
    until = vip.until_label(sales.config.timezone)

    who = f"@{username}" if username else f"<code>{user_id}</code>"
    await sales._safe_send(
        user_id,
        f"{badge(sales, 'taken')} <b>VIP-место твоё {until}</b>\n\n"
        f"{badge(sales, 'ok')} Логи в группе идут без ника и без ссылки\n"
        f"{badge(sales, 'ok')} Занять лот можешь только ты",
        parse_mode="HTML",
    )
    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'ok')} {who} — VIP <b>{until}</b>",
        admin_vip_keyboard(sales),
    )
    await callback.answer("Выдано")


@router.callback_query(F.data.startswith("a:find:"))
async def admin_find_person(callback: CallbackQuery, sales: SalesBot) -> None:
    """Человека нет в списке — ищем кнопкой выбора из чатов, ником или id."""
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    action = callback.data.rsplit(":", 1)[1]
    sales.awaiting_admin[callback.from_user.id] = action
    await callback.message.answer(
        f"{badge(sales, 'search')} <b>Кого ищем?</b>\n\n"
        "Нажми кнопку внизу и выбери человека из чатов.\n"
        "Можно прислать <b>@ник</b>, id или переслать его сообщение.",
        parse_mode="HTML",
        reply_markup=picker_keyboard(action),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("a:term:"))
async def admin_pick_term(callback: CallbackQuery, sales: SalesBot) -> None:
    """Срок выбран кнопкой — выдаём доступ."""
    admin = callback.from_user.id
    if not sales.is_admin(admin):
        await callback.answer()
        return

    target = sales.pending_grant.pop(admin, None)
    if target is None:
        await callback.answer("Кому выдавать — забылось, начни заново", show_alert=True)
        return

    hours = float(callback.data.rsplit(":", 1)[1])
    user_id, username = target
    subscription = sales.store.grant(
        user_id, "manual", username=username, hours=hours
    )

    sales.schedule_backup()
    who = f"@{username}" if username else f"<code>{user_id}</code>"
    note = await _send_invite(sales, user_id, subscription)
    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'ok')} {who} — доступ на "
        f"<b>{subscription.left_label()}</b>{note}",
        admin_keyboard(sales),
    )
    await callback.answer("Выдано")


async def _send_invite(sales: "SalesBot", user_id: int, subscription) -> str:
    """Шлём человеку ссылку на вход. Вернёт пометку об ошибке, если не вышло."""
    try:
        invite = await sales.access.issue_invite()
        await sales.bot.send_message(
            user_id,
            f"{badge(sales, 'party')} <b>Доступ выдан</b>: "
            f"{subscription.left_label()}\n\n{badge(sales, 'link')} {invite}",
            parse_mode="HTML",
        )
    except Exception as exc:
        return f"\n{badge(sales, 'warn')} Ссылку не отправил: {html.escape(str(exc))}"
    return ""


@router.callback_query(F.data.startswith("a:revoke"))
async def admin_ask_revoke(callback: CallbackQuery, sales: SalesBot) -> None:
    if not sales.is_admin(callback.from_user.id):
        await callback.answer()
        return

    sales.awaiting_admin.pop(callback.from_user.id, None)
    people = revoke_candidates(sales)
    if not people:
        await _reply(
            callback.message.edit_text, sales,
            f"{badge(sales, 'revoke')} <b>У кого забрать доступ?</b>\n\n"
            "Активных подписок нет.",
            admin_keyboard(sales),
        )
        await callback.answer()
        return

    await _reply(
        callback.message.edit_text, sales,
        f"{badge(sales, 'revoke')} <b>У кого забрать доступ?</b>\n\n"
        "Человек будет удалён из группы.",
        people_keyboard(sales, people, "revoke", _page(callback.data)),
    )
    await callback.answer()


@router.message(Command("stats"))
async def stats(message: Message, sales: SalesBot) -> None:
    if not sales.is_admin(message.from_user.id):
        return
    active = sales.store.active_subscriptions()
    revenue = sales.store.revenue()
    money = ", ".join(f"{value:g} {key}" for key, value in revenue.items()) or "пока нет"
    await message.answer(
        f"{badge(sales, 'user')} В боте: <b>{sales.store.users_count()}</b> чел."
        f" (+{sales.store.users_joined(24)} за сутки)\n"
        f"{badge(sales, 'stats')} Активных подписок: <b>{len(active)}</b>\n"
        f"{badge(sales, 'money')} Выручка: <b>{money}</b>",
        parse_mode="HTML",
    )


@router.message(Command("grant"))
async def grant(message: Message, sales: SalesBot) -> None:
    if not sales.is_admin(message.from_user.id):
        return
    parts = (message.text or "").split()
    if len(parts) < 3:
        await message.answer("Формат: /grant <user_id> <дней>  (0 — навсегда)")
        return
    try:
        user_id, days = int(parts[1]), int(parts[2])
    except ValueError:
        await message.answer("user_id и дни — числами")
        return

    subscription = sales.store.grant(user_id, "manual", days)
    try:
        invite = await sales.access.issue_invite()
        await sales.bot.send_message(
            user_id,
            f"{badge(sales, 'party')} Доступ выдан: {subscription.left_label()}\n\n{invite}",
            parse_mode="HTML",
        )
    except Exception as exc:
        await message.answer(f"Подписка записана, но ссылку не отправил: {exc}")
        return
    await message.answer(
        f"{badge(sales, 'ok')} Выдал {user_id}: {subscription.left_label()}",
        parse_mode="HTML",
    )


@router.message(Command("revoke"))
async def revoke(message: Message, sales: SalesBot) -> None:
    if not sales.is_admin(message.from_user.id):
        return
    parts = (message.text or "").split()
    if len(parts) < 2 or not parts[1].lstrip("-").isdigit():
        await message.answer("Формат: /revoke <user_id>")
        return

    user_id = int(parts[1])
    removed = sales.store.revoke(user_id)
    await sales.access.kick(user_id)
    await message.answer(
        f"{badge(sales, 'ok' if removed else 'warn')} "
        + ("Отозвал" if removed else "Такой подписки не было"),
        parse_mode="HTML",
    )


def _remember_message(
    sales: "SalesBot", message: Message, text: str, photo_id: str = ""
) -> None:
    """Всё, что пишут боту в личку, ложится в базу.

    Раньше сообщение без начатого шага просто пропадало, и вместе с ним
    пропадали заявки: человек написал, а у хозяина бота ни следа.
    """
    if getattr(message.chat, "type", "private") != "private":
        return

    user = message.from_user
    try:
        sales.store.remember(
            user.id, user.username or "",
            " ".join(filter(None, [user.first_name, user.last_name])),
        )
        sales.store.save_message(
            user.id, text, photo_id, user.username or "",
            " ".join(filter(None, [user.first_name, user.last_name])),
        )
    except Exception as exc:  # память не должна мешать ответу
        logger.warning("Сообщение от %s не запомнил: %s", user.id, exc)


def _forget_step(sales: "SalesBot", user_id: int) -> None:
    """Человек ушёл в меню — значит отвечать ему больше не на что."""
    sales.awaiting_team.discard(user_id)
    sales.awaiting_task.pop(user_id, None)
    sales.awaiting_text.discard(user_id)
    sales.awaiting_days.discard(user_id)
    # Оплаченную рекламу не забываем: место куплено, текст ещё ждём
    if user_id not in sales.awaiting_ad:
        sales.store.clear_pending(user_id)


def _restore_step(sales: "SalesBot", user_id: int) -> None:
    """Шаг диалога живёт в памяти, а бот перезапускается. Поднимаем из базы.

    Раньше после перезапуска человек писал заявку, а бот молчал: он уже не
    помнил, что чего-то ждёт.
    """
    if (
        user_id in sales.awaiting_team
        or user_id in sales.awaiting_task
        or user_id in sales.awaiting_ad
        or user_id in sales.awaiting_text
        or user_id in sales.awaiting_days
    ):
        return

    kind, payload = sales.store.get_pending(user_id)
    if kind == "team":
        sales.awaiting_team.add(user_id)
    elif kind == "task" and payload:
        sales.awaiting_task[user_id] = payload
    elif kind == "ad":
        sales.awaiting_ad.add(user_id)
    elif kind == "pitch":
        sales.awaiting_text.add(user_id)
    elif kind == "days":
        sales.awaiting_days.add(user_id)
    if kind:
        logger.info("Шаг «%s» для %s поднял из базы", kind, user_id)


@router.message(F.text & ~F.text.startswith("/"))
async def text_input(message: Message, sales: SalesBot) -> None:
    """Ввод для диалогов: свой срок у покупателя и данные для админ-панели."""
    user_id = message.from_user.id
    raw = (message.text or "").strip()
    _remember_message(sales, message, raw)
    _restore_step(sales, user_id)

    if user_id in sales.pending_login and sales.is_admin(user_id):
        await _login_input(message, sales, raw)
        return

    if user_id in sales.awaiting_days:
        if not raw.isdigit():
            await message.answer(
                f"{badge(sales, 'warn')} Нужно число дней от 1 до {MAX_CUSTOM_DAYS}",
                parse_mode="HTML",
            )
            return

        tariff = custom_tariff(int(raw), sales.tariffs)
        if tariff is None:
            await message.answer(
                f"{badge(sales, 'warn')} Число должно быть от 1 до {MAX_CUSTOM_DAYS}",
                parse_mode="HTML",
            )
            return

        sales.awaiting_days.discard(user_id)
        sales.store.clear_pending(user_id)
        await _reply(
            message.answer, sales,
            f"{badge(sales, 'clock')} <b>{html.escape(tariff.name)}</b>\n"
            f"{badge(sales, 'price')} Цена: {tariff.price_label(emoji_set(sales))}\n\n"
            f"{badge(sales, 'wallet')} Чем платишь?",
            methods_keyboard(tariff, sales),
        )
        return

    if user_id in sales.awaiting_text:
        await _save_pitch(message, sales, (message.text or "").strip())
        return

    if user_id in sales.awaiting_task:
        await _save_task_proof(message, sales, message.text or raw)
        return

    if user_id in sales.awaiting_deal and sales.is_admin(user_id):
        await _save_deals(message, sales, raw)
        return

    if user_id in sales.awaiting_team:
        await _save_team_note(message, sales, raw)
        return

    if user_id in sales.awaiting_ad:
        await _save_ad_text(message, sales, message.html_text or raw)
        return

    if sales.is_admin(user_id) and sales.awaiting_admin.get(user_id) == "cast":
        await _preview_cast(message, sales, message.html_text or raw)
        return

    if sales.is_admin(user_id) and sales.awaiting_admin.get(user_id) == "post":
        await _preview_post(message, sales, message.html_text or raw)
        return

    action = sales.awaiting_admin.get(user_id)
    if action and sales.is_admin(user_id):
        await _handle_admin_input(message, sales, action, raw)
        return

    if sales.is_admin(user_id) and looks_like_phone(raw):
        # Шаг входа живёт в памяти: перезапуск его теряет, и номер повисал
        # без ответа. Раз это номер от админа — начинаем вход заново
        logger.info("Номер от админа без начатого входа — начинаю вход")
        sales.pending_login[user_id] = {"step": "phone"}
        await _login_send_code(message, sales, raw)
        return

    # Оплаченная реклама ждёт текста — принимаем его, даже если шаг потерялся
    if sales.store.ad_awaiting_text(user_id) is not None:
        await _save_ad_text(message, sales, message.html_text or raw)
        return

    # Ничего не ждали — но молчать нельзя: человек решает, что бот сломан
    if message.chat.type == "private":
        text, markup = main_screen(sales, user_id)
        await _reply(
            message.answer, sales,
            f"{badge(sales, 'info')} Жми кнопку — так я пойму, что нужно.\n\n"
            + text,
            markup,
        )


async def _save_ad_text(
    message: Message, sales: SalesBot, raw: str, photo_id: str = ""
) -> None:
    """Текст рекламы (и картинка) принят — уходит админу на проверку."""
    from sales.ads import MAX_AD_LEN, plan_by_id

    text = (raw or "").strip()
    if not text and not photo_id:
        await message.answer(
            f"{badge(sales, 'warn')} Пустой пост: нужен текст или картинка",
            parse_mode="HTML",
        )
        return
    if len(text) > MAX_AD_LEN:
        await message.answer(
            f"{badge(sales, 'warn')} Длинновато: {len(text)} символов, "
            f"можно до {MAX_AD_LEN}",
            parse_mode="HTML",
        )
        return

    ad = sales.store.ad_awaiting_text(message.from_user.id)
    if ad is None:
        sales.awaiting_ad.discard(message.from_user.id)
        sales.store.clear_pending(message.from_user.id)
        await message.answer(
            f"{badge(sales, 'warn')} Оплаченного размещения не нашёл",
            parse_mode="HTML",
        )
        return

    sales.store.set_ad_text(ad.id, text, photo_id)
    sales.awaiting_ad.discard(message.from_user.id)
    sales.store.clear_pending(message.from_user.id)
    plan = plan_by_id(ad.plan)

    await _reply(
        message.answer, sales,
        f"{badge(sales, 'ok')} <b>Пост принят</b>"
        + (f" {badge(sales, 'gift')} с картинкой" if photo_id else "")
        + "\n\n"
        f"{badge(sales, 'clock')} Отправил на проверку — опубликуем и напишем тебе.",
        {"inline_keyboard": [[
            _button(sales, "back", "В меню", callback_data="menu")
        ]]},
    )

    head = (
        f"{badge(sales, 'messages')} <b>Реклама на проверку</b> #{ad.id}\n"
        f"{badge(sales, 'user')} От: {ad.mention}\n"
        f"{badge(sales, 'price')} {plan.name if plan else ad.plan}"
        f" ({plan.term if plan else '—'})\n\n{text}"
    )
    for admin in sales.config.admin_ids:
        try:
            if photo_id:
                await sales.bot.send_photo(
                    admin, photo_id, caption=head, parse_mode="HTML",
                    reply_markup=_as_markup(ad_review_keyboard(sales, ad.id)),
                )
                continue
            await _reply(
                lambda text_, **kw: sales.bot.send_message(admin, text_, **kw), sales,
                head, ad_review_keyboard(sales, ad.id),
            )
        except Exception as exc:
            logger.warning("Рекламу %s админу %s не отнёс: %s", ad.id, admin, exc)


async def _preview_post(
    message: Message, sales: SalesBot, raw: str, photo_id: str = ""
) -> None:
    """Свой пост в группу: хозяину платить не за что, только подтвердить."""
    text = (raw or "").strip()
    if not text and not photo_id:
        await message.answer(f"{badge(sales, 'warn')} Пустой пост", parse_mode="HTML")
        return

    sales.awaiting_admin.pop(message.from_user.id, None)
    sales.pending_post[message.from_user.id] = (text, photo_id)
    await _reply(
        message.answer, sales,
        f"{badge(sales, 'note')} <b>Пост</b>"
        + (f" {badge(sales, 'gift')} с картинкой" if photo_id else "")
        + f"\n\n{text}",
        {"inline_keyboard": [
            # Одна кнопка на всё: группа и личка, с закрепом и входом в тиму
            [_button(sales, "party", "Опубликовать везде и закрепить",
                     callback_data="a:postgo:all")],
            [_button(sales, "users", "Всем в боте", callback_data="a:postgo:bot")],
            [_button(sales, "taken", "Всем в боте и закрепить",
                     callback_data="a:postgo:botpin")],
            [_button(sales, "messages", "В группу", callback_data="a:postgo:chat")],
            [_button(sales, "back", "Отмена", callback_data="a:menu")],
        ]},
    )


async def _preview_cast(
    message: Message, sales: SalesBot, raw: str, photo_id: str = ""
) -> None:
    """Админ набрал рассылку — показываем, как она уйдёт, и спрашиваем добро."""
    text = (raw or "").strip()
    if not text and not photo_id:
        await message.answer(f"{badge(sales, 'warn')} Пустая рассылка", parse_mode="HTML")
        return

    sales.awaiting_admin.pop(message.from_user.id, None)
    sales.pending_cast[message.from_user.id] = (text, photo_id)
    people = len(sales.store.all_user_ids())
    await _reply(
        message.answer, sales,
        f"{badge(sales, 'users')} <b>Рассылка на {people} чел.</b>"
        + (f" {badge(sales, 'gift')} с картинкой" if photo_id else "")
        + f"\n\n{text}",
        {"inline_keyboard": [
            [_button(sales, "ok", "Отправить", callback_data="a:castgo")],
            [_button(sales, "back", "Отмена", callback_data="a:menu")],
        ]},
    )


@router.message(F.users_shared)
async def admin_picked_user(message: Message, sales: SalesBot) -> None:
    """Человек выбран кнопкой — Telegram сам прислал его id."""
    admin = message.from_user.id
    if not sales.is_admin(admin):
        return

    shared = message.users_shared
    users = getattr(shared, "users", None) or []
    if not users:
        await message.answer(f"{badge(sales, 'warn')} Никого не выбрал")
        return

    picked = users[0]
    action = next(
        (name for name, request in REQUEST_IDS.items()
         if request == shared.request_id),
        "revoke",
    )
    await _apply_admin_target(
        message, sales, action,
        int(picked.user_id), getattr(picked, "username", "") or "",
    )


async def _handle_admin_input(
    message: Message, sales: SalesBot, action: str, raw: str
) -> None:
    """Админ прислал, с кем работать: @ник, id или пересланное сообщение."""
    # Пересланное сообщение — тоже надёжный способ: id приходит от Telegram
    forwarded = getattr(message, "forward_from", None)
    if forwarded is not None:
        found = (forwarded.id, getattr(forwarded, "username", "") or "")
    else:
        found = await sales.find_user(raw.split()[0] if raw.split() else "")

    if found is None:
        await _reply(
            message.answer, sales,
            f"{badge(sales, 'warn')} Не нашёл такого пользователя.\n\n"
            "Пришли <b>@ник</b>, числовой id или перешли его сообщение.",
            {"inline_keyboard": [[
                _button(sales, "back", "Отмена", callback_data="a:menu")
            ]]},
        )
        return

    user_id, username = found
    await _apply_admin_target(message, sales, action, user_id, username)


async def _apply_admin_target(
    message: Message, sales: SalesBot, action: str, user_id: int, username: str
) -> None:
    """Человек определён — забираем доступ или спрашиваем срок выдачи."""
    from aiogram.types import ReplyKeyboardRemove

    sales.awaiting_admin.pop(message.from_user.id, None)
    who = f"@{html.escape(username)}" if username else f"<code>{user_id}</code>"

    if action == "revoke":
        removed = sales.store.revoke(user_id)
        await sales.access.kick(user_id)
        await message.answer(
            f"{badge(sales, 'ok' if removed else 'warn')} {who} — "
            + ("доступ забран" if removed else "такой подписки не было"),
            parse_mode="HTML",
            reply_markup=ReplyKeyboardRemove(),
        )
        await _reply(
            message.answer, sales,
            f"{badge(sales, 'admin')} <b>Панель управления</b>",
            admin_keyboard(sales),
        )
        return

    # Срок выбирается кнопкой, а не вводится числом
    vip = action == "vipgive"
    if vip:
        sales.pending_vip[message.from_user.id] = (user_id, username)
    else:
        sales.pending_grant[message.from_user.id] = (user_id, username)
    await message.answer(
        f"{badge(sales, 'taken' if vip else 'grant')} <b>{who}</b>",
        parse_mode="HTML",
        reply_markup=ReplyKeyboardRemove(),
    )
    await _reply(
        message.answer, sales,
        "На сколько выдать VIP?" if vip else "На сколько выдать доступ?",
        terms_keyboard(sales, "a:vipterm" if vip else "a:term"),
    )
