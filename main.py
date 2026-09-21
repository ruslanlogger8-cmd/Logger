"""Логгер NFT-подарков Telegram: ловит новые апгрейды и фильтрует по фону.

Запуск: python main.py
"""
from __future__ import annotations

import asyncio
import logging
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
VERSION = "21.09 v94 (ожидание сессии больше не поднимает второй клиент)"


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

        try:
            username = await notifier.check()
        except (RuntimeError, aiohttp.ClientError) as exc:
            storage.close()
            raise RuntimeError(f"Telegram недоступен: {exc}") from exc
        logger.info("Бот @%s на связи, чат %s доступен", username, config.chat_id)
        if _due(storage, "check:decoration"):
            await _check_decoration(notifier, emoji)

        owner_checker = None
        userbot = None
        session_lock = None
        if config.owner_filter or config.market_mode:
            from telethon import TelegramClient  # импорт только когда нужен userbot

            from owner_filter import OwnerChecker

            from session_lock import SessionLock

            # Метку кладём рядом с базой: на хостинге это volume, общий для
            # старого и нового контейнера при редеплое
            session_lock = SessionLock(config.db_path.parent / "session.lock")
            await session_lock.acquire()

            # Без общего volume метку прошлого контейнера не видно, поэтому
            # просто выжидаем, пока хостинг добьёт старый процесс
            if config.startup_delay > 0:
                logger.info(
                    "Жду %.0fs перед подключением userbot, чтобы разойтись "
                    "со старым контейнером", config.startup_delay,
                )
                await asyncio.sleep(config.startup_delay)

            userbot, problem = await _open_userbot(config, TelegramClient)

            if problem is None:
                me = await userbot.get_me()
                logger.info("Userbot: @%s", me.username or me.id)
                # Telegram сам гасит сеансы, которыми давно не пользовались:
                # логгер сидит тихо и попадает под это правило
                from session_guard import keep_sessions

                await keep_sessions(userbot)
                owner_checker = OwnerChecker(userbot)
            else:
                # Userbot не поднялся — не роняем логгер, работаем без его фильтров
                logger.error("Userbot недоступен: %s", problem)
                userbot = None
                await notifier.send_text(
                    f"{emoji.render('warn')} Userbot не подключился: {problem}\n\n"
                    "Фильтры по владельцу и по цене коллекции отключены."
                )
                if config.market_mode and not config.upgrades_mode:
                    # Логов не будет, но бот продажи и админка работают: иначе
                    # из-за умершей сессии падало вообще всё
                    logger.error(
                        "Логи выключены: без userbot маркет не обойти. "
                        "Войди в аккаунт логгера через бота: /session"
                    )
                    await notifier.send_text(
                        f"{emoji.render('warn')} Логи выключены, пока нет сессии.\n"
                        "Войди в аккаунт логгера прямо здесь: /session"
                    )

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

        floor_prices = None
        needs_floor = (
            config.min_floor_ton > 0
            or config.min_floor_stars > 0
            or any(p.min_floor_ton > 0 for p in profiles)
            # Темы по настоящей цене падают на флор, когда оценки у лота нет
            or any(p.wants_value_ton() for p in profiles)
        )
        if userbot is not None and needs_floor:
            from floor_price import FloorPrices

            floor_prices = FloorPrices(userbot, config.stars_per_ton)
            await floor_prices.load_catalog()

        if userbot is None:
            owner_checker = None

        # Пары «имя — как запустить»: упавшую работу поднимаем заново, а не
        # роняем весь логгер из-за одной
        jobs: list[tuple[str, object]] = []
        market = None
        if userbot is not None:
            jobs.append((
                "связь userbot",
                lambda: _keepalive(userbot, notifier, emoji, config),
            ))
        if config.upgrades_mode:
            watcher = GiftWatcher(
                config, client, storage, notifier, owner_checker, floor_prices
            )
            jobs.append(("апгрейды", watcher.run))
        if config.market_mode and userbot is not None:
            market, market_jobs = _market_jobs(
                userbot, config, storage, notifier, emoji, owner_checker,
                floor_prices, profiles,
            )
            jobs.extend(market_jobs)

        if config.sales_mode or config.claim_mode:
            from sales.bot import SalesBot

            sales = SalesBot(config, config.db_path, session)
            sales.attach_emoji(emoji)
            # Какие темы VIP не забирает — знают профили
            sales.attach_profiles(profiles)
            # Пока VIP-место занято, карточки в группе идут без ника и ссылки
            notifier.attach_vip(sales.store)
            if userbot is not None:
                # Искать людей по @нику умеет только userbot — боту Telegram
                # такого не даёт
                sales.attach_resolver(userbot)
            if market is not None:
                # Счётчики обхода: по ним в панели видно, почему логов нет
                sales.attach_market(market)
            jobs.append(("бот продаж", sales.run))

            if config.market_mode and userbot is None:
                # Сессии нет — ждём, пока её добудут через бота, и поднимаем
                # обход прямо на ходу, без перезапуска
                jobs.append((
                    "ожидание сессии",
                    lambda: _await_session(
                        config, storage, notifier, emoji, profiles, sales
                    ),
                ))

        try:
            await asyncio.gather(*(
                _supervise(name, factory, notifier, emoji) for name, factory in jobs
            ))
        finally:
            storage.close()
            if userbot is not None:
                await userbot.disconnect()
            if session_lock is not None:
                await session_lock.release()


def _market_jobs(
    userbot, config, storage, notifier, emoji, owner_checker, floor_prices, profiles,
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
        ("сторож обхода", lambda: _watchdog(market, notifier, emoji)),
    ]
    if config.heartbeat_minutes > 0:
        jobs.append(("отчёты", lambda: _heartbeat(market, notifier, emoji, config)))
    return market, jobs


SESSION_WAIT_INTERVAL = 20


async def _await_session(config, storage, notifier, emoji, profiles, sales):
    """Логи без сессии не идут — ждём, когда её добудут через бота.

    Раньше после входа процесс выходил, чтобы подняться уже с сессией. Хостинг
    считает такие выходы падениями и после нескольких перестаёт поднимать —
    бот замолкал совсем. Поэтому обход запускаем на ходу, не перезапускаясь.
    """
    from sales.session_setup import load_saved

    tried: set[str] = set()
    while True:
        await asyncio.sleep(SESSION_WAIT_INTERVAL)

        if getattr(sales, "market", None) is not None:
            continue  # обход уже идёт, второй клиент на ту же строку не нужен

        raw = load_saved(config.db_path)
        if not raw or raw in tried:
            continue
        tried.add(raw)

        logger.info("Появилась сессия — поднимаю обход без перезапуска")
        try:
            from telethon import TelegramClient
            from telethon.sessions import StringSession

            userbot = TelegramClient(
                StringSession(raw), config.api_id, config.api_hash, **CLIENT_SETTINGS
            )
            problem = await _connect_userbot(userbot)
        except Exception as exc:  # ждать дальше важнее, чем упасть здесь
            logger.warning("Сессию поднять не вышло: %s", exc)
            continue
        if problem is not None:
            logger.warning("Новая сессия не подошла: %s", problem)
            with suppress(Exception):
                await userbot.disconnect()
            continue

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
            floor_prices, profiles,
        )
        sales.attach_resolver(userbot)
        sales.attach_market(market)
        jobs.append((
            "связь userbot", lambda: _keepalive(userbot, notifier, emoji, config)
        ))
        for name, factory in jobs:
            asyncio.create_task(_supervise(name, factory, notifier, emoji))

        await notifier.send_text(
            f"{emoji.render('ok')} Сессия принята — логи пошли."
        )
        # Выходить нельзя: присмотр поднял бы ожидание заново, оно взяло бы ту
        # же строку вторым клиентом — а это два IP на одном ключе и отозванная
        # сессия. Поэтому задача остаётся жить и больше ничего не делает
        while True:
            await asyncio.sleep(SESSION_WAIT_INTERVAL * 30)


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


async def _watchdog(market, notifier, emoji) -> None:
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
                "перезапускаюсь сам. Логи вернутся через минуту."
            )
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


async def _open_userbot(config, TelegramClient):
    """Перебираем сессии из SESSION_STRING и берём первую живую.

    Одну строку нельзя гонять в двух местах сразу — Telegram убьёт ключ. Поэтому
    держи запасные: своя для ручных запусков, отдельная для логгера.
    """
    from sales.session_setup import sessions_for

    strings = sessions_for(config)  # первой идёт добытая через бота
    sessions: list = []
    if strings:
        from telethon.sessions import StringSession

        sessions = [StringSession(raw) for raw in strings]
    else:
        sessions = [config.session_name]  # файл сессии рядом с кодом

    last_problem = "нет сессий"
    for index, session in enumerate(sessions, 1):
        userbot = TelegramClient(
            session, config.api_id, config.api_hash, **CLIENT_SETTINGS
        )
        problem = await _connect_userbot(userbot)
        if problem is None:
            if index > 1:
                logger.warning("Основная сессия не поднялась, работаю на запасной №%s", index)
            return userbot, None

        logger.warning("Сессия №%s: %s", index, problem)
        last_problem = problem
        await userbot.disconnect()

    return None, last_problem


KEEPALIVE_INTERVAL = 240  # раз в четыре минуты дёргаем связь, чтобы не засыпала


async def _keepalive(userbot, notifier, emoji, config=None) -> None:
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
                await notifier.send_text(
                    f"{emoji.render('warn')} Сессия userbot отозвана "
                    f"({name}).\n\n"
                    "Перезапускаюсь: если в SESSION_STRING есть запасная "
                    "строка, продолжу на ней. Иначе вставь новую."
                )
                logger.error("Сессия отозвана (%s), перезапускаюсь", name)
                _drop_dead_session(userbot, config)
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


def main() -> None:
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        logger.info("Остановлено")
    except RuntimeError as exc:
        logger.error("%s", exc)
        sys.exit(1)


if __name__ == "__main__":
    main()
