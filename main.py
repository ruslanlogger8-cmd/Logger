"""Логгер NFT-подарков Telegram: ловит новые апгрейды и фильтрует по фону.

Запуск: python main.py
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
from contextlib import suppress
from pathlib import Path

import aiohttp

from config import load_config
from gift_parser import GiftClient
from notifier import Notifier
from storage import Storage
from watcher import GiftWatcher

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("main")

# Метка сборки: по ней в логе и в чате видно, какой код реально задеплоен
VERSION = "05.10 v114 (темы по номеру экземпляра вместо TON)"


# Проверки при старте шлют сообщения в чат. При перезапуске раз в минуту это
# превращается в спам, поэтому повторяем их не чаще раза в несколько часов
STARTUP_CHECK_HOURS = 6


def _due(storage, key: str, hours: int = STARTUP_CHECK_HOURS) -> bool:
    """Пора ли снова гонять проверку. Метку храним там же, где курсоры."""
    import time

    now = int(time.time())
    last = storage.get_cursor(key) or 0
    if now - last < hours * 3600:
        logger.info("Проверка «%s» уже была недавно, пропускаю", key)
        return False
    storage.set_cursor(key, now)
    return True



async def run() -> None:
    logger.info("Сборка: %s", VERSION)
    config = load_config()
    storage = Storage(config.db_path)
    seen, sent = storage.listing_counts()
    logger.info(
        "База: %s (лотов известно %s, разослано %s)", config.db_path, seen, sent
    )
    if not seen and not sent:
        logger.warning(
            "База пустая. Если это не первый запуск — том не подключён, "
            "и логгер зальёт старые NFT заново"
        )
    timeout = aiohttp.ClientTimeout(total=30)

    async with aiohttp.ClientSession(timeout=timeout) as session:
        client = GiftClient(session, request_delay=config.request_delay)
        from button_style import STYLE
        from card import EmojiSet

        if config.button_style and config.button_style.lower() not in ("off", "0"):
            STYLE.enable("" if config.button_style == "auto" else config.button_style)
        else:
            logger.info("BUTTON_STYLE=%s — цветные кнопки выключены", config.button_style)

        emoji = EmojiSet.load(raw_json=config.emoji_json)
        notifier = Notifier(
            session, config.bot_token, config.chat_id,
            emoji=emoji, brand=config.brand,
            button_text=config.button_text, timezone=config.timezone,
            claim_mode=config.claim_mode, silent=config.silent,
            offer_discount=config.offer_discount,
        )

        # Личные темы уходят владельцу в личку, а не в группу
        private_chat = config.private_chat_id or (
            str(config.admin_ids[0]) if config.admin_ids else ""
        )
        notifier.attach_private(private_chat)
        if private_chat:
            logger.info("Личные темы шлю в чат %s", private_chat)

        # Служебные сообщения — хозяину в личку. В группе они только мешают:
        # там ждут карточки, а не «запущен», «сорвалось» и отчёты
        service_chat = config.service_chat_id or private_chat
        notifier.attach_service(service_chat)
        if service_chat:
            logger.info("Служебные сообщения шлю в чат %s", service_chat)

        try:
            username = await notifier.check()
        except (RuntimeError, aiohttp.ClientError) as exc:
            storage.close()
            raise RuntimeError(f"Telegram недоступен: {exc}") from exc
        logger.info("Бот @%s на связи, чат %s доступен", username, config.chat_id)
        if _due(storage, "check:decoration"):
            await _check_decoration(notifier, emoji)

        # Юзербот поднимается отдельной работой: ожидание метки прошлого
        # контейнера и вход в аккаунт занимают минуты, а бот, админка и
        # заявки должны отвечать сразу. Раньше всё это ждало на старте —
        # и логгер выглядел спящим
        session_lock = None
        # Живой юзербот, поднятый в фоне: при остановке его закрываем раньше,
        # чем отпускаем метку, иначе новый контейнер подключится поверх
        live: dict = {}
        if config.owner_filter or config.market_mode:
            from session_lock import SessionLock

            # Метку кладём рядом с базой: на хостинге это volume, общий для
            # старого и нового контейнера при редеплое
            session_lock = SessionLock(config.db_path.parent / "session.lock")

        if _due(storage, "check:startup", 1):
            await notifier.send_text(_startup_text(config, emoji, (seen, sent)))

        from profiles import load_profiles

        profiles = load_profiles(
            config.db_path.parent / "profiles.json"
            if (config.db_path.parent / "profiles.json").exists()
            else Path(__file__).resolve().parent / "profiles.json",
            config.profiles_json,
        )
        if profiles and _due(storage, "check:topics"):
            await notifier.send_text(
                f"{emoji.render('topics')} Профили: "
                + ", ".join(p.name for p in profiles)
            )
            await _check_topics(notifier, profiles, config, emoji)

        # Пары «имя — как запустить»: упавшую работу поднимаем заново, а не
        # роняем весь логгер из-за одной
        jobs: list[tuple[str, object]] = []
        if config.upgrades_mode:
            watcher = GiftWatcher(config, client, storage, notifier, None, None)
            jobs.append(("апгрейды", watcher.run))

        sales = None
        if config.sales_mode or config.claim_mode:
            from sales.bot import SalesBot

            sales = SalesBot(config, config.db_path, session)
            sales.attach_emoji(emoji)
            # Какие темы VIP не забирает — знают профили
            sales.attach_profiles(profiles)
            # Пока VIP-место занято, карточки в группе идут без ника и ссылки
            notifier.attach_vip(sales.store)
            jobs.append(("бот продаж", sales.run))

        if config.market_mode:
            # Юзербот и обход поднимутся, как только освободится метка и
            # найдётся живая строка: бот в это время уже отвечает
            jobs.append((
                "подключение userbot",
                lambda: _bring_up_userbot(
                    config, storage, notifier, emoji, profiles, sales, session_lock,
                    live,
                ),
            ))

        try:
            await asyncio.gather(*(
                _supervise(name, factory, notifier, emoji) for name, factory in jobs
            ))
        finally:
            # Порядок важен: сперва закрываем ключ, потом отпускаем метку.
            # Наоборот — и новый контейнер успеет подключиться, пока старый
            # ещё держит соединение: два IP на одном ключе, сессия отозвана
            userbot = live.get("userbot")
            if userbot is not None:
                with suppress(Exception):
                    await asyncio.wait_for(userbot.disconnect(), timeout=10)
            storage.close()
            if session_lock is not None:
                await session_lock.release()


def _market_jobs(
    userbot, config, storage, notifier, emoji, owner_checker, floor_prices, profiles,
    dead=None,
):
    """Обход маркета со всей обвязкой: очередь, сторож, отчёты."""
    from dispatcher import SendQueue
    from market_watcher import MarketWatcher

    send_queue = SendQueue(notifier, config.send_batch, config.send_interval)
    market = MarketWatcher(
        userbot, config, storage, notifier, owner_checker,
        floor_prices, profiles, send_queue,
    )
    jobs = [
        ("очередь отправки", send_queue.run),
        ("обход маркета", market.run),
        ("сторож обхода", lambda: _watchdog(market, notifier, emoji, dead)),
    ]
    if config.heartbeat_minutes > 0:
        jobs.append(("отчёты", lambda: _heartbeat(market, notifier, emoji, config)))
    return market, jobs


SESSION_WAIT_INTERVAL = 20


async def _bring_up_userbot(
    config, storage, notifier, emoji, profiles, sales, session_lock=None, live=None
):
    """Поднять юзербот и обход — в стороне от старта.

    Ждать тут приходится долго: метку прошлого контейнера, паузу редеплоя, а
    то и живую строку сессии, которую добудут через бота. Раньше всё это
    висело на старте, и логгер выглядел спящим — молчал и бот, и админка.
    Теперь ждём здесь, а бот отвечает с первой секунды.
    """
    from sales.session_setup import sessions_for

    if session_lock is not None and getattr(session_lock, "_task", None) is None:
        # Второй раз метку не берём: она уже наша, и ждать пришлось бы самого себя
        await session_lock.acquire()
    if config.startup_delay > 0:
        logger.info(
            "Жду %.0fs перед подключением userbot, чтобы разойтись со старым "
            "контейнером", config.startup_delay,
        )
        await asyncio.sleep(config.startup_delay)

    if os.environ.get("LOGOUT_SESSIONS", "").strip() not in ("", "0"):
        # Хозяина выкинуло с телефона, а код входа Telegram шлёт на сеанс
        # логгера. Закрываем сеансы логгера — код пойдёт по SMS. Обход не
        # поднимаем, пока переменную не уберут
        closed = await _logout_all(config)
        logger.warning("LOGOUT_SESSIONS: закрыл сеансов логгера: %s", closed)
        return

    told = ""
    while True:
        userbot = None
        while userbot is None:
            userbot, problem = await _try_sessions(config, sessions_for(config))
            if userbot is not None:
                break

            # Причину говорим хозяину в личку бота: в группу он может и не
            # смотреть, а без этого «логгер не работает» — и непонятно почему
            if problem != told:
                told = problem
                logger.error("Живой сессии нет (%s): логи выключены", problem)
                await _tell_admins(
                    sales, config, notifier,
                    f"{emoji.render('warn')} <b>Логи выключены</b>\n\n"
                    f"{emoji.render('info')} {problem}\n"
                    f"{emoji.render('note')} Жми кнопку — и логи вернутся.",
                    login=True,
                )
            await asyncio.sleep(SESSION_WAIT_INTERVAL)

        told = ""
        if live is not None:
            live["userbot"] = userbot
        dead = asyncio.Event()
        tasks = await _start_market(
            userbot, config, storage, notifier, emoji, profiles, sales, dead
        )

        # Пока сессия жива, делать тут нечего. Умерла — гасим обход и идём
        # искать живую строку: процесс при этом не умирает, бот отвечает
        await dead.wait()
        logger.warning("Обход встал — переподключаю юзербот")
        for task in tasks:
            task.cancel()
        with suppress(Exception):
            await userbot.disconnect()
        if live is not None:
            live.pop("userbot", None)
        if sales is not None:
            # Мёртвый клиент боту не нужен: ни для поиска по нику, ни для панели
            sales.attach_market(None)
            sales.attach_resolver(None)
        await asyncio.sleep(SESSION_WAIT_INTERVAL)


async def _start_market(
    userbot, config, storage, notifier, emoji, profiles, sales, dead
) -> list:
    """Поднять обход на живой сессии. Отдаём задачи, чтобы их можно было снять."""
    me = await userbot.get_me()
    logger.info("Userbot: @%s", me.username or me.id)
    from session_guard import keep_sessions

    await keep_sessions(userbot)

    from owner_filter import OwnerChecker

    owner_checker = OwnerChecker(userbot)
    floor_prices = None
    if any(p.min_floor_ton > 0 or p.wants_value_ton() for p in profiles) or (
        config.min_floor_ton > 0 or config.min_floor_stars > 0
    ):
        from floor_price import FloorPrices

        floor_prices = FloorPrices(userbot, config.stars_per_ton)
        await floor_prices.load_catalog()

    market, jobs = _market_jobs(
        userbot, config, storage, notifier, emoji, owner_checker,
        floor_prices, profiles, dead,
    )
    if sales is not None:
        # Искать людей по @нику умеет только userbot — боту Telegram нельзя
        sales.attach_resolver(userbot)
        sales.attach_market(market)
    jobs.append((
        "связь userbot",
        lambda: _keepalive(userbot, notifier, emoji, config, dead),
    ))
    jobs.append((
        "сеансы аккаунта",
        lambda: _watch_devices(userbot, notifier, emoji, sales, config),
    ))
    tasks = [
        asyncio.create_task(_supervise(name, factory, notifier, emoji))
        for name, factory in jobs
    ]

    nick = f"@{me.username}" if getattr(me, "username", "") else str(me.id)
    await _tell_admins(
        sales, config, notifier,
        f"{emoji.render('ok')} <b>Сессия принята</b> — логи пошли ({nick})",
    )
    return tasks


async def _tell_admins(sales, config, notifier, text: str, login: bool = False):
    """Сообщение хозяину: в личку бота, а если некуда — в группу.

    `login` добавляет кнопку входа: когда сессия умерла, лечится это одним
    нажатием, а не поиском команды в переписке.
    """
    admins = list(getattr(config, "admin_ids", None) or [])
    markup = None
    if login and sales is not None:
        with suppress(Exception):
            from sales.bot import login_markup

            markup = login_markup(sales)

    sent = False
    if sales is not None and admins:
        for admin in admins:
            with suppress(Exception):
                await sales._safe_send(
                    admin, text, parse_mode="HTML", reply_markup=markup
                )
                sent = True
    if not sent:
        with suppress(Exception):
            await notifier.send_text(text)


async def _logout_all(config) -> int:
    """Выйти из аккаунта всеми строками логгера и стереть их с диска."""
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    from sales.session_setup import drop, sessions_for

    closed = 0
    for raw in sessions_for(config):
        client = TelegramClient(StringSession(raw), config.api_id, config.api_hash)
        try:
            await asyncio.wait_for(client.connect(), timeout=30)
            if await client.is_user_authorized():
                await client.log_out()
                closed += 1
        except Exception as exc:
            logger.warning("Сеанс не закрыл: %s", exc)
        finally:
            with suppress(Exception):
                await client.disconnect()
        drop(config.db_path, raw)
    return closed


async def _try_sessions(config, strings):
    """(клиент, причина). Клиент None — ни одна строка не живая."""
    if not strings:
        return None, "строки сессии нет — вход ещё не делали"

    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
    except Exception as exc:  # без telethon обход невозможен, но ждать не мешает
        logger.warning("Нет telethon: %s", exc)
        return None, f"нет telethon: {exc}"

    problem = "строки сессии нет"
    for index, raw in enumerate(strings, 1):
        userbot = TelegramClient(
            StringSession(raw), config.api_id, config.api_hash, **CLIENT_SETTINGS
        )
        try:
            problem = await _connect_userbot(userbot)
        except Exception as exc:
            problem = f"{type(exc).__name__}: {exc}"
            logger.warning("Строка №%s не поднялась: %s", index, problem)
            with suppress(Exception):
                await userbot.disconnect()
            continue

        if problem is None:
            if index > 1:
                logger.warning("Основная строка мертва, работаю на запасной №%s", index)
            return userbot, ""

        logger.warning("Строка №%s: %s", index, problem)
        with suppress(Exception):
            await userbot.disconnect()
        if "отозван" in problem or "не авторизован" in problem:
            # Такую строку уже не оживить: убираем с диска, чтобы не долбить
            # Telegram ею каждые двадцать секунд (переменную не трогаем)
            from sales.session_setup import drop

            drop(config.db_path, raw)
    return None, problem or "строка не подошла"


SESSION_WATCH_INTERVAL = 1800


async def _watch_devices(userbot, notifier, emoji, sales, config) -> None:
    """Следим за списком устройств аккаунта.

    Сессию логгера убивает не код, а Telegram или чужая рука в «Устройствах».
    Понять, что именно случилось и когда, из логов нельзя — поэтому смотрим
    сами и говорим хозяину в личку: стало ли устройств меньше, появилось ли
    новое, не сбросился ли срок авто-выхода.
    """
    from session_guard import describe

    known = None
    while True:
        try:
            state = await describe(userbot)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("Сеансы не прочитал: %s", exc)
            await asyncio.sleep(SESSION_WATCH_INTERVAL)
            continue

        names = sorted(state.get("names") or [])
        if known is not None and names != known:
            left = [name for name in known if name not in names]
            came = [name for name in names if name not in known]
            logger.warning(
                "Устройства аккаунта изменились: ушли %s, пришли %s",
                left or "никто", came or "никто",
            )
            lines = [f"{emoji.render('warn')} <b>Сеансы аккаунта изменились</b>"]
            if left:
                lines.append(
                    f"{emoji.render('revoke')} Пропали: {', '.join(left)}"
                )
            if came:
                lines.append(
                    f"{emoji.render('user')} Появились: {', '.join(came)}"
                )
            lines.append(
                f"{emoji.render('info')} Сеансов сейчас: {state.get('count')}, "
                f"авто-выход через {state.get('ttl_days')} дн."
            )
            await _tell_admins(sales, config, notifier, "\n".join(lines))
        known = names
        await asyncio.sleep(SESSION_WATCH_INTERVAL)


# Пауза перед повторным запуском упавшей работы: растёт, но не бесконечно
RETRY_START = 10
RETRY_MAX = 300


async def _supervise(name: str, factory, notifier, emoji) -> None:
    """Держим работу живой: упала — подняли, и так пока жив процесс.

    Раньше любая упавшая задача роняла весь логгер: хостинг поднимал его
    заново, но каждое такое падение — минуты молчания и лишний повод
    отозвать сессию. Теперь падение чинится на месте.
    """
    delay = RETRY_START
    told = False
    while True:
        try:
            await factory()
            logger.warning("«%s» завершилась сама — поднимаю заново", name)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("«%s» упала: %s", name, exc)
            if not told:
                told = True
                with suppress(Exception):
                    await notifier.send_text(
                        f"{emoji.render('warn')} <b>{name}</b> сорвалась: "
                        f"<code>{type(exc).__name__}: {exc}</code>\n"
                        "Поднимаю сам, логгер работает дальше."
                    )
        await asyncio.sleep(delay)
        delay = min(delay * 2, RETRY_MAX)


async def _check_decoration(notifier, emoji) -> None:
    """Спрашиваем у Telegram, что боту можно, и настраиваемся по ответу."""
    from button_style import STYLE

    report = await notifier.probe()
    notifier.premium_emoji = report["emoji"]
    STYLE.icons = report["icon"]
    if not report["style"]:
        # Telegram сказал «нельзя» — это не разовый сбой, пробовать снова нечего
        STYLE.disable("Telegram не принял style у этого бота")

    logger.info(
        "Оформление: премиум-эмодзи %s, цвет кнопок %s, иконки в кнопках %s",
        *("да" if report[key] else "нет" for key in ("emoji", "style", "icon")),
    )

    def mark(key: str) -> str:
        return "да" if report[key] else "нет"

    premium = sum(1 for _, emoji_id in emoji.mapping.values() if emoji_id)
    text = (
        f"{emoji.render('info')} <b>Что Telegram разрешил боту</b>\n"
        f"Премиум-эмодзи в тексте: <b>{mark('emoji')}</b>\n"
        f"Цветные кнопки: <b>{mark('style')}</b>\n"
        f"Премиум-иконки в кнопках: <b>{mark('icon')}</b>\n"
        f"Значков из пака: <b>{premium}</b> из {len(emoji.mapping)}"
    )
    if not report["emoji"]:
        text += (
            "\n\nПремиум-эмодзи в сообщениях Telegram даёт только ботам "
            "с NFT-юзернеймом с Fragment. Без него они показываются обычными — "
            "это ограничение Telegram, а не настройка."
        )
    await notifier.send_text(text)


async def _check_topics(notifier, profiles, config, emoji) -> None:
    """Пробное сообщение в каждую тему: сразу видно, куда бот писать не может."""
    broken = []
    for profile in profiles:
        chat_id = profile.chat_id or config.chat_id
        if getattr(profile, "private", False):
            continue  # личная тема в группу не пишет вообще ничего
        ok = await notifier.send_text(
            f"{emoji.render('ok')} <b>{profile.name}</b> — тема на связи",
            chat_id=chat_id,
            thread_id=profile.thread_id,
        )
        if not ok:
            broken.append(f"{profile.name} ({chat_id}/{profile.thread_id})")

    if broken:
        logger.error("Темы недоступны: %s", ", ".join(broken))
        await notifier.send_text(
            f"{emoji.render('warn')} Не пишется в темы: {', '.join(broken)}.\n"
            "Проверь chat_id и thread_id, и что бот админ с правом писать."
        )


# Сколько ждать движения обхода, прежде чем считать логгер зависшим
STUCK_MINUTES = 45
WATCHDOG_INTERVAL = 300


async def _watchdog(market, notifier, emoji, dead=None) -> None:
    """Обход встал — перезапускаемся, а не стоим до утра.

    Круг ограничен по времени, но зависнуть можно и внутри одного запроса:
    telethon ждёт ответа, ответа нет, и логгер молчит часами. Сторож смотрит,
    двигается ли обход вообще, и выходит — хостинг поднимет процесс заново.
    """
    from time import monotonic

    seen = (-1, -1.0)
    while True:
        await asyncio.sleep(WATCHDOG_INTERVAL)

        done = getattr(market, "round_done", 0)
        finished = getattr(market, "last_round_at", 0.0)
        now = (done, finished)
        if now != seen:  # обход двигается — всё хорошо
            seen = now
            continue

        started = getattr(market, "round_started_at", 0.0)
        marks = [mark for mark in (started, finished) if mark]
        if not marks:  # ни один круг ещё не начинался — сторожить нечего
            continue
        idle = (monotonic() - max(marks)) / 60
        if idle < STUCK_MINUTES:
            continue

        logger.error(
            "Обход не двигается %.0f мин (коллекций пройдено %s) — перезапускаюсь",
            idle, done,
        )
        with suppress(Exception):
            await notifier.send_text(
                f"{emoji.render('warn')} Обход завис на {idle:.0f} мин — "
                "переподключаюсь сам. Логи вернутся через минуту."
            )
        if dead is not None:
            # Переподключаем юзербот на той же строке: процесс не трогаем
            dead.set()
            return
        raise SystemExit(1)


async def _heartbeat(market, notifier, emoji, config) -> None:
    """Если карточек нет, канал должен узнать почему, а не молчать."""
    interval = config.heartbeat_minutes * 60
    delivered = market.sent_total
    while True:
        await asyncio.sleep(interval)
        if market.sent_total > delivered:
            delivered = market.sent_total
            continue

        stats = market.last_round
        details = stats.line() if stats is not None else "круг ещё не закончился"
        logger.warning("Карточек нет %s мин: %s", config.heartbeat_minutes, details)

        text = (
            f"{emoji.render('warn')} Карточек нет {config.heartbeat_minutes} мин.\n"
            f"Последний круг: {details}"
        )
        # Главная строка — какой фильтр съел поток. Без неё непонятно, что чинить
        top = stats.reasons_line() if stats is not None else ""
        if top:
            text += (
                f"\n\n{emoji.render('info')} Чаще всего лоты режет первый пункт "
                "в списке отсева. Скажи — ослаблю именно его."
            )
        text += f"\n{emoji.render('button')} Цвет кнопок: {_style_state()}"
        await notifier.send_text(text)


def _style_state() -> str:
    """Цветные ли сейчас кнопки — видно без редеплоя, прямо в отчёте."""
    from button_style import STYLE

    if STYLE.active:
        return f"есть ({STYLE.active})"
    return "нет — Telegram не принял"


# Как клиент держится за связь. По умолчанию telethon сдаётся после пяти
# неудачных попыток и молча умирает — на хостинге сеть моргает чаще, и логгер
# из-за этого «терял сессию». Здесь он ждёт столько, сколько нужно.
#
# Подпись устройства НЕ трогаем. Она задаётся при логине и хранится в сессии;
# если подключиться с другой, Telegram считает это входом с нового устройства
# и может оборвать ключ — именно так сессия и начала отваливаться.
CLIENT_SETTINGS = {
    "connection_retries": None,   # без предела: сеть вернётся — вернёмся и мы
    "retry_delay": 5,
    "request_retries": 10,
    "timeout": 30,
    "auto_reconnect": True,
}


KEEPALIVE_INTERVAL = 240  # раз в четыре минуты дёргаем связь, чтобы не засыпала


async def _keepalive(userbot, notifier, emoji, config=None, dead=None) -> None:
    """Держим userbot на связи и замечаем, когда сессия умерла.

    Молчащее соединение Telegram закрывает сам, а обход маркета в тихий час
    может не сделать ни одного запроса. Поэтому раз в несколько минут спрашиваем
    у него, кто мы: дёшево и возвращает связь.

    Связь поднимает сам telethon (auto_reconnect). Руками сюда лезть нельзя:
    второй connect() поверх идущего реконнекта — это второе соединение с тем же
    ключом, а за это Telegram ключ и отзывает.
    """
    told = False
    while True:
        await asyncio.sleep(KEEPALIVE_INTERVAL)
        try:
            await userbot.get_me()
            if told:  # связь вернулась — снимаем тревогу
                told = False
                logger.info("Userbot снова на связи")
        except (asyncio.CancelledError, SystemExit):
            raise
        except Exception as exc:
            name = type(exc).__name__
            logger.warning("Userbot не отвечает (%s: %s)", name, exc)
            if told:
                continue
            told = True
            if name in {
                "AuthKeyDuplicatedError", "AuthKeyUnregisteredError",
                "SessionRevokedError", "UserDeactivatedError",
            }:
                # Эту сессию уже не оживить. Но в SESSION_STRING можно держать
                # несколько строк через запятую — перезапуск возьмёт следующую
                # живую. Хостинг поднимает процесс сам, поэтому просто выходим
                with suppress(Exception):
                    await notifier.send_text(
                        f"{emoji.render('warn')} Сессия userbot отозвана "
                        f"({name}).\n\n"
                        "Беру запасную строку. Если запасной нет — войди "
                        "заново: /session"
                    )
                logger.error("Сессия отозвана (%s), ищу другую строку", name)
                _drop_dead_session(userbot, config)
                if dead is not None:
                    # Процесс не роняем: обход поднимут заново на живой строке
                    dead.set()
                    return
                raise SystemExit(1)


def _drop_dead_session(userbot, config) -> None:
    """Отозванную строку убираем с тома: иначе она мешает и после входа."""
    if config is None:
        return

    from sales.session_setup import drop

    try:
        current = userbot.session.save()
    except Exception:  # файловая сессия строку не отдаёт — и не надо
        return
    if current:
        # Запасные строки остаются: перезапуск встанет на следующую живую
        drop(config.db_path, current)


async def _connect_userbot(userbot) -> str | None:
    """None — подключились. Иначе текст проблемы для лога и чата."""
    try:
        await userbot.connect()
    except Exception as exc:
        name = type(exc).__name__
        if name == "AuthKeyDuplicatedError":
            return (
                "сессия использовалась с двух IP сразу и была отозвана. "
                "Получи новую SESSION_STRING и запускай её только в одном месте"
            )
        if name in {"AuthKeyUnregisteredError", "SessionRevokedError", "UserDeactivatedError"}:
            return "сессия отозвана — получи новую SESSION_STRING"
        return f"{name}: {exc}"

    if not await userbot.is_user_authorized():
        # Строка сессии привязана к api_id: сделал её с одними ключами, а
        # запустил с другими — и вот такое «не авторизован» на живой сессии
        return (
            "не авторизован. Проверь, что API_ID и API_HASH те же, с которыми "
            "получена SESSION_STRING, и что строка вставлена целиком (она "
            "длинная, около 350 символов). Иначе сделай новую"
        )
    return None


def _storage_line(config, counts=None, emoji=None) -> str:
    """Где база и жива ли она — по этой строке видно, подключён ли том.

    Без тома диск контейнера пересоздаётся при каждом деплое: подписки спасает
    копия, а история разосланных лотов теряется, и старые NFT уходят в чат
    заново. Спрашивать об этом логи неудобно — пишем прямо в чат.
    """
    import os

    volume = os.environ.get("RAILWAY_VOLUME_MOUNT_PATH", "")
    seen = counts[0] if counts else 0
    mark = emoji.render("ok" if volume else "warn") if emoji else ""

    where = f"том {volume}" if volume else "диск контейнера (пропадёт при деплое)"
    line = f"{mark} База: {where}, лотов известно {seen}".strip()
    if not volume:
        line += "\nПодключи Volume на /data, иначе старые лоты зальются заново"
    return line


def _startup_text(config, emoji=None, counts=None) -> str:
    from card import EmojiSet

    emoji = emoji or EmojiSet.load()
    backdrop = ", ".join(config.backdrop_keywords) if config.backdrop_keywords else "любой"
    modes = []
    star = emoji.render("star")
    if config.upgrades_mode:
        modes.append(f"новые апгрейды ({len(config.collections)} коллекций)")
    if config.market_mode:
        modes.append(f"маркет до {config.market_max_price} {star}")

    badge = emoji.render("ok")
    text = (
        f"{badge} Логгер запущен (сборка {VERSION})\n"
        "Режимы: " + ", ".join(modes) + f"\nФильтр фона: {backdrop}"
    )
    if config.market_mode and config.min_floor_stars > 0:
        text += f"\nКоллекция от {config.min_floor_stars} {star} (floor)"
    elif config.min_floor_ton > 0:
        text += f"\nКоллекция от {config.min_floor_ton:g} TON"
    text += "\n" + _storage_line(config, counts, emoji)
    if config.owner_filter or config.market_mode:
        gifts_min, gifts_max = config.owner_gifts_range
        level_min, level_max = config.owner_level_range
        text += (
            f"\nВладелец: подарков {gifts_min}-{gifts_max}, "
            f"уровень {level_min}-{level_max}"
        )
    return text


async def _run_until_stopped() -> None:
    """Запуск с аккуратной остановкой по SIGTERM.

    Хостинг при редеплое шлёт SIGTERM. Без обработчика процесс обрывается на
    полуслове: метка сессии остаётся и новый контейнер ждёт лишние полминуты.
    С обработчиком срабатывает finally — ключ закрывается, метка снимается.
    """
    import signal

    task = asyncio.current_task()
    loop = asyncio.get_running_loop()
    with suppress(NotImplementedError, RuntimeError):
        loop.add_signal_handler(signal.SIGTERM, task.cancel)
    try:
        await run()
    except asyncio.CancelledError:
        logger.info("Остановка по сигналу хостинга")


def main() -> None:
    try:
        asyncio.run(_run_until_stopped())
    except KeyboardInterrupt:
        logger.info("Остановлено")
    except RuntimeError as exc:
        logger.error("%s", exc)
        sys.exit(1)


if __name__ == "__main__":
    main()
