"""Сканер маркета NFT-подарков: новые листинги, отсортированные по дате.

Работает через MTProto (userbot), потому что маркет перепродажи в Bot API не отдаётся.
Фильтры: цена в звёздах, уровень владельца, количество NFT-подарков у владельца.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field, replace
from time import monotonic

try:
    from telethon import functions
    from telethon.errors import RPCError
except ImportError:  # pragma: no cover
    functions = None
    RPCError = Exception

from card import seller_username

logger = logging.getLogger(__name__)

PAGE_SIZE = 50
PROGRESS_EVERY = 50  # через сколько коллекций отчитываться о ходе круга
COLD_SLICES = 5      # за сколько кругов полностью обходятся «холодные»
FULL_EVERY = 8       # каждый восьмой круг — полный, остальные по живым
# Столько часов один и тот же подарок в тему не повторяется. Сутки оказались
# перебором: ходовых подарков на маркете десяток, и лента почти вставала
GIFT_REPEAT = 3

# Дольше этого круг идти не должен: значит обход душат флудвейты
SLOW_ROUND_MINUTES = 60
# Столько обрывов подряд — и круг прерываем: дальше идти бессмысленно, связь
# сначала надо вернуть, а сто строк «disconnected» в логе ничему не помогают
BROKEN_LIMIT = 3
MIN_FAST = 1         # хоть одна живая коллекция — обходим её, и лот виден сразу
RETRY_DELAY = 30     # пауза после сорванного круга, растёт с каждым подряд
MAX_RETRY_DELAY = 300
# Telegram отвечает флудвейтом, когда витрину просят слишком часто. Telethon
# пережидает его сам, но молча — и круг растягивается на минуты. Поэтому паузу
# между коллекциями подбираем на ходу: поймали флуд — замедлились, тихо —
# потихоньку разгоняемся обратно
FLOOD_SIGN = 2.0     # запрос дольше этого — значит внутри был флудвейт
SLOW_DOWN = 1.6      # во столько раз увеличиваем паузу после флуда
SPEED_UP = 0.9       # и во столько уменьшаем, когда всё спокойно
CALM_ROUND = 25      # столько чистых запросов подряд — можно разгоняться
MAX_SCAN_DELAY = 3.0


def retry_delay(failures: int) -> float:
    """Пауза после сорванного круга: растёт с каждым подряд, но не бесконечно."""
    return min(RETRY_DELAY * max(1, failures), MAX_RETRY_DELAY)
STALE_PROFILE = "__stale__"  # метка, что о долгожителе уже сообщали


@dataclass
class ScanStats:
    """Счётчики круга: видно, на каком фильтре лоты заканчиваются."""

    seen: int = 0
    known: int = 0
    ton: int = 0
    unknown_currency: int = 0
    filtered: int = 0
    floor: int = 0
    owner: int = 0
    no_username: int = 0
    repeats: int = 0
    retry: int = 0
    sent: int = 0
    # На каком именно фильтре по продавцу лот умер: «не в сети» — 40 и так далее
    reasons: dict = field(default_factory=dict)

    def drop(self, reason: str) -> None:
        self.reasons[reason] = self.reasons.get(reason, 0) + 1

    def reasons_line(self) -> str:
        """Топ причин отсева по продавцу — по ним и видно, что душит поток."""
        if not self.reasons:
            return ""
        top = sorted(self.reasons.items(), key=lambda item: -item[1])
        return ", ".join(f"{reason} {count}" for reason, count in top[:6])

    def line(self) -> str:
        text = (
            f"лотов {self.seen}, уже знаем {self.known}, за TON {self.ton}, "
            f"мимо фильтров {self.filtered}, по флору {self.floor}, "
            f"по продавцу {self.owner}, без ника {self.no_username}, "
            f"повторы {self.repeats}, "
            f"отложено {self.retry}, отправлено {self.sent}"
        )
        reasons = self.reasons_line()
        return f"{text}\nПродавцы отсеялись: {reasons}" if reasons else text


@dataclass(frozen=True)
class Listing:
    gift_id: int
    slug: str
    num: int
    title: str
    price_stars: int
    price_ton: float | None
    owner_id: int | None
    owner_name: str
    model: str
    model_rarity: str
    backdrop: str
    backdrop_rarity: str
    symbol: str
    symbol_rarity: str
    stars_native: bool = True  # лот выставлен за звёзды, а не только за TON
    offer_min_stars: int | None = None  # минимальный оффер, который примут
    value_stars: int | None = None      # оценка подарка Telegram, в звёздах
    value_ton: float | None = None      # она же в TON, если считают так
    value_usd: float | None = None      # она же в долларах
    require_premium: bool = False       # подарок только для Premium-аккаунтов
    # Редкость атрибутов в промилле: 5 — это 0.5%
    model_permille: int = 0
    backdrop_permille: int = 0
    symbol_permille: int = 0
    floor_trend_pct: float | None = None  # куда ушёл флор коллекции за сутки
    seen_at: float | None = None          # monotonic-время находки лота
    sale_chance: float | None = None      # доля продаж у похожих продавцов
    chance_note: str = ""                 # чем этот продавец похож на продавших
    priority: float = 0.5                 # порядок в очереди, пока отметок мало
    seller_lots: int = 0                  # сколько лотов этого продавца уже показывали
    seller_result: str = ""               # чем кончился прошлый разговор с ним
    listed_days: int = 0                  # сколько суток лот висит на маркете
    naive: int = 0                        # 0-100: насколько продавец не в теме

    @property
    def url(self) -> str:
        return f"https://t.me/nft/{self.slug}" if self.slug else ""

    @property
    def rarest(self) -> tuple[str, str, int]:
        """Самый редкий атрибут: он и задаёт цену на вторичке.

        Отдаёт (что это, название, промилле). Нули значат, что редкость
        неизвестна — тогда судить не по чему.
        """
        known = [
            ("Модель", self.model, self.model_permille),
            ("Фон", self.backdrop, self.backdrop_permille),
            ("Узор", self.symbol, self.symbol_permille),
        ]
        known = [item for item in known if item[2] > 0]
        return min(known, key=lambda item: item[2]) if known else ("", "", 0)

    @property
    def combo_permille(self) -> float:
        """Шанс собрать такое сочетание целиком, в промилле.

        Грааль — это редкая связка: модель 5% × фон 0.5% даёт 0.025%. Такие
        лоты стоят кратно выше флора, ради них логгер и нужен.
        """
        chance = 1.0
        for permille in (self.model_permille, self.backdrop_permille, self.symbol_permille):
            if permille > 0:
                chance *= permille / 1000
        return chance * 1000 if chance < 1 else 0.0

    def matches_backdrop(self, keywords: list[str]) -> bool:
        if not keywords:
            return True
        backdrop = self.backdrop.lower()
        return any(kw in backdrop for kw in keywords)


class MarketWatcher:
    """Опрашивает витрину перепродажи по каждой коллекции и ловит новые лоты."""

    def __init__(
        self, client, config, storage, notifier, owner_checker,
        floor_prices=None, profiles=None, send_queue=None,
    ) -> None:
        self.client = client
        self.config = config
        self.storage = storage
        self.notifier = notifier
        self.owner_checker = owner_checker
        self.floor_prices = floor_prices
        self.ton_rate = TonRate(config.stars_per_ton)
        self.profiles = list(profiles or [])
        self.send_queue = send_queue
        self.stats = ScanStats()
        self.last_round: ScanStats | None = None  # итог прошлого круга
        self.last_round_at = 0.0   # когда круг закончился: monotonic()
        self.round_started_at = 0.0  # когда начался тот, что идёт сейчас
        self.round_done = 0          # сколько коллекций уже обошли
        self.round_total = 0         # сколько их в этом круге
        self.sent_total = 0
        self._gift_ids: list[int] = []
        self._retried: set[str] = set()  # слаги, где владелец не отозвался
        self._stale: list[Listing] = []  # лоты, которые висят давно
        self._cold_slice = 0  # какую часть «холодных» коллекций берём в этот круг
        # Хвост круга, обрезанного по времени: его обойдёт следующий круг
        self._tail: list[int] = []
        self._slug_budget = config.owner_lookup_limit
        self._budget_hit = False
        self._shape_logged = False
        # Умеет ли установленный telethon просить только звёздные лоты:
        # None — ещё не проверяли, False — не умеет
        self._stars_only: bool | None = None
        # Сколько лотов этого продавца встретилось за круг: витрина профиля
        # выставленные подарки не показывает, а обход маркета — показывает
        self._lots_by_owner: dict[int, int] = {}
        # Кого уже показывали за время работы процесса: страховка на случай,
        # когда база не сохранилась (том не подключён) и история пуста
        self._shown_owners: set[int] = set()
        self._shown_nicks: set[str] = set()
        # Оценка шансов по отметкам «Продал» / «Не продал». Пока отметок мало,
        # она пустая и ни на что не влияет
        from scoring import Scorer

        self.scorer = Scorer()
        self._failed_rounds = 0  # сорванные круги подряд: пауза растёт от них
        self._round_no = 0       # номер круга: каждый восьмой — полный обход
        # Пауза между коллекциями: стартуем с настроенной и правим по флудвейтам
        self._scan_delay = max(0.1, float(config.market_request_delay))
        self._calm = 0           # запросов подряд без флуда
        self._floods = 0         # сколько флудвейтов поймали за круг

    async def run(self) -> None:
        self._gift_ids = await self._load_gift_ids_stubborn()
        logger.info(
            "Маркет: %s коллекций, цена %s-%s ⭐, коллекция от %s TON, "
            "продавец — подарков %s-%s, уровень %s-%s",
            len(self._gift_ids),
            self.config.market_min_price, self.config.market_max_price,
            self.config.min_floor_ton,
            *self.config.owner_gifts_range, *self.config.owner_level_range,
        )
        if self.config.only_stars:
            logger.info("Маркет: беру только лоты за звёзды, TON-лоты пропускаю")
        while True:
            try:
                await self._round()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # Связь с Telegram рвётся, и telethon отдаёт это как ValueError
                # («Request was unsuccessful N time(s)»). Логгеру из-за этого
                # падать нельзя: подождём и пойдём на следующий круг
                self._failed_rounds += 1
                logger.exception(
                    "Круг сорвался (%s подряд): %s", self._failed_rounds, exc
                )
                await asyncio.sleep(retry_delay(self._failed_rounds))
                continue
            self._failed_rounds = 0
            await asyncio.sleep(self.config.market_interval)

    async def _ensure_connected(self) -> bool:
        """Есть ли связь прямо сейчас.

        Поднимает её сам telethon: он умеет переподключаться и делает это
        аккуратно. Свой connect() поверх его реконнекта создаёт второе
        соединение с тем же ключом, и Telegram за это ключ отзывает — так что
        здесь только смотрим и ждём.
        """
        if self.client is None:
            return False
        if self.client.is_connected():
            return True
        logger.warning("Связь с Telegram потеряна, жду, пока telethon поднимет")
        return False

    async def _round(self) -> None:
        """Один обход маркета: коллекция за коллекцией."""
        self.stats = ScanStats()
        self._slug_budget = self.config.owner_lookup_limit
        self._lots_by_owner.clear()
        self._reload_scorer()

        order = self._scan_order()
        tail = getattr(self, "_tail", [])
        if tail:
            # Прошлый круг обрезали по времени — не теряем недосмотренное
            known = set(order)
            order = order + [gift_id for gift_id in tail if gift_id not in known]
        self._tail = []
        self._floods = 0
        broken = 0
        self.round_started_at = monotonic()
        self.round_done = 0
        self.round_total = len(order)
        slow_told = False
        if not await self._ensure_connected():
            raise RuntimeError("нет связи с Telegram")

        for index, gift_id in enumerate(order, 1):
            try:
                await self._scan(gift_id)
                broken = 0
            except asyncio.CancelledError:
                raise
            except RPCError as exc:
                logger.warning("Маркет %s: %s", gift_id, exc)
            except Exception as exc:  # обрыв связи на одной коллекции — не конец круга
                if "disconnected" in str(exc).lower():
                    # Клиент отвалился: без связи остальные коллекции дадут ту
                    # же ошибку. Прерываем круг — внешний цикл подождёт, а
                    # telethon за это время поднимет соединение сам
                    broken += 1
                    if broken >= BROKEN_LIMIT or not await self._ensure_connected():
                        raise RuntimeError(
                            f"связь потеряна ({broken} подряд), жду восстановления"
                        ) from exc
                    continue
                logger.warning("Маркет %s сорвался: %s", gift_id, exc)
            self.round_done = index
            # Круг идёт минутами — показываем, что обход не завис
            if index % PROGRESS_EVERY == 0:
                logger.info("Обход %s/%s: %s", index, len(order), self.stats.line())
            # Флудвейты растягивают круг, а живые коллекции ждут его конца.
            # Поэтому круг ограничен по времени, а хвост уходит в следующий
            spent = (monotonic() - self.round_started_at) / 60
            if spent > SLOW_ROUND_MINUTES and not slow_told:
                slow_told = True
                logger.warning(
                    "Круг идёт %.0f мин: пройдено %s из %s, флудвейтов %s, "
                    "пауза %.2f сек", spent, index, len(order), self._floods,
                    self._scan_delay,
                )
            budget = float(getattr(self.config, "market_round_minutes", 0) or 0)
            if budget > 0 and spent > budget and index < len(order):
                self._tail = list(order[index:])
                logger.warning(
                    "Круг идёт %.0f мин — закругляюсь: прошли %s из %s, "
                    "остальные %s коллекций обойду следующим кругом "
                    "(флудвейтов %s)",
                    spent, index, len(order), len(self._tail), self._floods,
                )
                break
            await asyncio.sleep(self._scan_delay)

        self.last_round = self.stats
        self.last_round_at = monotonic()
        logger.info(
            "Круг (%s коллекций, пауза %.2f сек, флудвейтов %s): %s",
            len(order), self._scan_delay, self._floods, self.stats.line(),
        )
        if self.stats.seen and self.stats.unknown_currency == self.stats.seen:
            logger.warning(
                "Валюта лотов не видна — обнови telethon (pip install -U telethon), "
                "иначе лоты за TON не отличить от звёздных"
            )

    def _gift_repeat_hours(self) -> float:
        """Через сколько часов тот же подарок снова можно. 0 — никогда."""
        return float(getattr(self.config, "gift_repeat_hours", GIFT_REPEAT) or 0)

    def _tune_delay(self, spent: float) -> None:
        """Подбираем паузу между коллекциями по времени последнего запроса.

        Внутри долгого запроса сидит флудвейт: telethon пережидает его сам, и
        обход из-за этого встаёт. Замедлиться на полсекунды дешевле, чем ждать
        полминуты штрафа, поэтому реагируем сразу, а разгоняемся осторожно.
        """
        if spent >= FLOOD_SIGN:
            self._floods += 1
            self._calm = 0
            self._scan_delay = min(MAX_SCAN_DELAY, self._scan_delay * SLOW_DOWN)
            if self._floods in (1, 10, 50):
                logger.info(
                    "Telegram просит не частить: пауза между коллекциями %.2f сек",
                    self._scan_delay,
                )
            return

        self._calm += 1
        if self._calm >= CALM_ROUND:
            self._calm = 0
            floor = max(0.1, float(self.config.market_request_delay))
            self._scan_delay = max(floor, self._scan_delay * SPEED_UP)

    def _reload_scorer(self) -> None:
        """Пересобираем оценку каждый круг: отметки приходят по ходу работы."""
        from scoring import load_scorer

        try:
            scorer = load_scorer(self.storage)
        except Exception as exc:  # оценка не критична — круг важнее
            logger.info("Оценку шансов не собрал: %s", exc)
            return

        was = self.scorer.ready
        self.scorer = scorer
        if scorer.ready and not was:
            logger.info(
                "Оценка шансов включена: %s отметок, продают %.0f%%",
                scorer.total, scorer.base * 100,
            )

    def _scan_order(self) -> list[int]:
        """Что обходим в этом круге.

        Полный обход полутора сотен коллекций идёт минуты, и к его концу
        продавцу уже написали другие. Но новые лоты появляются далеко не везде:
        живых коллекций обычно десяток-полтора. Поэтому круги чередуются —
        быстрый по живым (секунды) и раз в FULL_EVERY кругов полный, чтобы
        не пропустить оживший маркет.
        """
        self._round_no += 1
        hot = self.storage.hot_collections() | self.storage.active_collections()
        full = self._round_no % FULL_EVERY == 0 or len(hot) < MIN_FAST

        if not full and hot:
            # Быстрый круг: только там, где лоты реально появляются
            return [gift_id for gift_id in self._gift_ids if gift_id in hot]

        if not hot:
            return list(self._gift_ids)

        cold = [gift_id for gift_id in self._gift_ids if gift_id not in hot]
        if cold:
            size = max(1, len(cold) // COLD_SLICES)
            start = (self._cold_slice * size) % len(cold)
            self._cold_slice += 1
            chunk = cold[start:start + size]
            if len(chunk) < size:
                # Хвост списка короче куска — добираем с начала, иначе
                # последние коллекции не обходятся никогда
                chunk += cold[: size - len(chunk)]
            cold = chunk

        # Живые первыми: свежий лот важнее полноты обхода
        return [gift_id for gift_id in self._gift_ids if gift_id in hot] + cold

    async def _load_gift_ids(self) -> list[int]:
        if functions is None:
            raise RuntimeError("Нужен telethon: pip install telethon")
        request = getattr(functions.payments, "GetStarGiftsRequest", None)
        if request is None:
            raise RuntimeError("Обнови telethon: pip install -U telethon")
        result = await self.client(request(hash=0))
        ids = []
        for gift in getattr(result, "gifts", []):
            gift_id = getattr(gift, "id", None)
            if isinstance(gift_id, int):
                ids.append(gift_id)
        if not ids:
            raise RuntimeError("Каталог подарков пуст — проверь версию telethon")
        return ids

    async def _load_gift_ids_stubborn(self) -> list[int]:
        """Каталог на старте: связи может не быть, ждём её, а не падаем."""
        attempt = 0
        while True:
            try:
                return await self._load_gift_ids()
            except asyncio.CancelledError:
                raise
            except RuntimeError:  # старый telethon — ждать бессмысленно
                raise
            except Exception as exc:
                attempt += 1
                delay = retry_delay(attempt)
                logger.warning(
                    "Каталог подарков не пришёл (%s попытка): %s. Жду %.0f сек",
                    attempt, exc, delay,
                )
                await asyncio.sleep(delay)

    async def _scan(self, gift_id: int) -> int:
        """Первая страница витрины: сортировка по дате, новые лоты сверху."""
        request = getattr(functions.payments, "GetResaleStarGiftsRequest", None)
        if request is None:
            raise RuntimeError("Обнови telethon: нет payments.getResaleStarGifts")

        # Без sort_by_price/sort_by_num маркет отдаёт лоты по дате последнего
        # изменения цены, новые сверху — это и есть нужная нам сортировка
        fields = {"gift_id": gift_id, "offset": "", "limit": PAGE_SIZE}
        if self.config.only_stars and self._stars_only is not False:
            # Свежий параметр слоя: просим у Telegram сразу только звёздные лоты,
            # иначе половина страницы уходит в мусор на нашей стороне
            fields["stars_only"] = True

        started = monotonic()
        try:
            result = await self.client(request(**fields))
            # Меряем только сам запрос к витрине: разбор лотов и профили
            # продавцов идут секундами и к флудвейту отношения не имеют
            self._tune_delay(monotonic() - started)
        except TypeError:
            # Telethon старее нужного слоя — работаем как раньше, фильтруя сами
            if self._stars_only is None:
                logger.info(
                    "Обнови telethon: без stars_only приходится выгребать и TON-лоты"
                )
            self._stars_only = False
            fields.pop("stars_only", None)
            started = monotonic()
            result = await self.client(request(**fields))
            self._tune_delay(monotonic() - started)
        else:
            self._stars_only = "stars_only" in fields

        # Первый обход коллекции: вся страница — старые лоты, продавцам уже
        # написали до нас. Запоминаем их молча и шлём только то, что появится
        # дальше. Иначе после чистой базы логи забиты отработанными людьми
        warming = self.storage.collection_known(gift_id) == 0

        found = 0
        for raw in getattr(result, "gifts", []):
            listing = self._accept(raw, gift_id)
            if listing is None:
                continue
            if warming:
                self.storage.save_listing(listing, False)
                self.stats.drop("первый обход коллекции")
                continue
            # Сбой на одном лоте не должен обрывать обход коллекции
            try:
                if self.profiles:
                    found += await self._handle_profiles(listing)
                elif await self._handle(listing):
                    found += 1
            except asyncio.CancelledError:
                raise
            except RPCError as exc:
                logger.warning("Лот %s: %s", listing.slug, exc)
            except Exception as exc:  # обрыв связи — пропускаем лот, идём дальше
                logger.warning("Лот %s сорвался: %s", listing.slug, exc)

        await self._send_stale()
        return found

    def _accept(self, raw, gift_id: int) -> Listing | None:
        """Лот, который вообще стоит разбирать: новый и выставленный за звёзды."""
        # Курс уточняем по каждому лоту, где есть обе цены
        self.ton_rate.observe(_price_stars(raw), _price_ton(raw))

        self._log_shape(raw)
        listing = _to_listing(raw, gift_id)
        if listing is None:
            return None
        # Момент находки: карточка сама посчитает, сколько лот пролежал в
        # очереди, — по свежести видно, стоит ли ещё писать продавцу
        listing = replace(listing, seen_at=monotonic())

        self.stats.seen += 1
        if not getattr(raw, "resell_amount", None):
            self.stats.unknown_currency += 1  # старый слой: валюту не отличить
        if not self.storage.listing_seen(listing.slug):
            # Коллекция шевелится — в быстрых кругах смотрим прежде всего её
            self.storage.mark_collection_active(gift_id)
        if self.storage.listing_seen(listing.slug):
            self.stats.known += 1
            self._check_stale(listing)
            return None
        if self.config.only_stars and not listing.stars_native:
            self.stats.ton += 1
            return None
        return listing

    async def _handle_profiles(self, listing: Listing) -> int:
        """Прогон лота через все профили: каждый со своими фильтрами и темой."""
        price_ton = _listing_ton(listing, self.ton_rate)
        candidates = [
            profile for profile in self.profiles
            # Тема долгожителей — только адрес доставки, обычные лоты в неё
            # не попадают, иначе она забирала бы всё подряд
            if not profile.stale
            and profile.matches_num(listing.num)
            and profile.matches_price(listing.price_stars)
            and profile.matches_price_ton(price_ton)
            and profile.matches_currency(listing.stars_native)
            and profile.matches_offer(listing.offer_min_stars)
            and profile.matches_rarity(listing.rarest[2])
            and profile.matches_text(profile.backdrop_keywords, listing.backdrop)
            and profile.matches_text(profile.model_keywords, listing.model)
        ]
        if not candidates:
            self.stats.filtered += 1
            self.storage.save_listing(listing, False)
            return 0

        floor_ton = None
        floor_stars = None
        if self.floor_prices is not None:
            floor_stars = await self.floor_prices.floor_stars_by_id(listing.gift_id)
            if floor_stars is not None:
                floor_ton = self.ton_rate.to_ton(floor_stars)
                self.storage.save_floor(listing.gift_id, floor_stars)
        value_ton = _value_in_ton(listing, self.ton_rate, floor_ton)
        by_floor = [p for p in candidates if p.matches_floor(floor_ton)]
        by_price = [
            p for p in by_floor
            if p.matches_discount(listing.price_stars, floor_stars)
            and p.matches_value_ratio(price_ton, value_ton)
        ]
        candidates = [p for p in by_price if p.matches_value_ton(value_ton)]
        if not candidates:
            self.stats.floor += 1
            # Видно, что именно срезало: дешёвая коллекция, дорогой ценник или
            # цена подарка вне вилки темы. Иначе поиск причины — гадание
            if not by_floor:
                self.stats.drop("коллекция дешевле порога")
            elif not by_price:
                self.stats.drop("цена лота выше нужной")
            else:
                self.stats.drop(
                    "цена подарка вне вилок" if value_ton else "оценки подарка нет"
                )
            self.storage.save_listing(listing, False)
            return 0

        # Профиль владельца тянем один раз на лот — он нужен всегда, даже когда
        # ни один фильтр по нему не отбирает: без него в карточке нет ни ника,
        # ни уровня, ни кнопки «Написать», а это половина её пользы.
        # Обязателен он только там, где без имени продавца решать нечего.
        mandatory = any(p.requires_owner() for p in candidates)
        self._budget_hit = False
        owner = await self._owner(listing, by_slug=mandatory)
        if owner is None and self._budget_hit and mandatory:
            # Кончился лимит запросов за круг — лот вернём, он не виноват
            self.stats.retry += 1
            return 0
        if owner is None and mandatory and self._postpone(listing.slug):
            # Профиль не отозвался — не сжигаем лот, посмотрим на следующем круге
            self.stats.retry += 1
            return 0
        owner = self._with_lot_count(owner)

        if not seller_username(listing, owner):
            # Ника нет — написать продавцу нечем, карточка бесполезна
            self.stats.no_username += 1
            self.storage.save_listing(listing, False)
            return 0

        rejected = {
            p.name: p.reject_reason(owner, listing.owner_name) for p in candidates
        }
        candidates = [p for p in candidates if rejected[p.name] is None]

        # «Первая продажа» в том виде, в каком её вообще можно узнать: историю
        # сделок Telegram не отдаёт, но логгер помнит, кого уже показывал.
        # Продавец, чей лот уже уходил в темы, первый раз не продаёт
        seller_id = getattr(owner, "user_id", None) or listing.owner_id
        nick = seller_username(listing, owner).lower()
        seen_lots, last_result = self.storage.seller_history(seller_id)
        # id витрина отдаёт не всегда, а ник продавец меняет — поэтому считаем
        # продавца знакомым, если совпало хоть что-то из трёх
        seen_lots = max(seen_lots, self.storage.seller_seen_by_name(nick))
        if not seen_lots and (
            (isinstance(seller_id, int) and seller_id in self._shown_owners)
            or (nick and nick in self._shown_nicks)
        ):
            seen_lots = 1
        if seen_lots and candidates:
            # Одному продавцу — одно сообщение, в любой теме и навсегда
            self.stats.repeats += 1
            self.stats.drop("уже показывали этого продавца")
            candidates = []

        # Тот же подарок в ленте — это спам: слаги разные, а на вид одно и то
        # же. Правило общее для всех тем, но считается по каждой отдельно:
        # в соседней теме этот подарок никому глаза не мозолит
        if candidates:
            fresh = [
                p for p in candidates
                if not self.storage.gift_shown_recently(
                    listing.title, self._gift_repeat_hours(), p.name
                )
            ]
            if not fresh:
                self.stats.repeats += 1
                self.stats.drop("такой подарок уже показывали")
            candidates = fresh

        # Насколько продавец не разбирается в подарках. Темы с порогом берут
        # только совсем зелёных, остальным оценка задаёт лишь место в очереди
        from naive import score as naive_score

        naive = naive_score(owner, listing, floor_stars)
        if candidates:
            green = [p for p in candidates if naive >= p.min_naive]
            if not green:
                self.stats.drop("продавец слишком опытный")
            candidates = green
        if not candidates:
            self.stats.owner += 1
            # Лот подходил темам по цене и виду — значит его срезал продавец.
            # Записываем, какой именно фильтр, иначе поток душит непонятно что
            for reason in dict.fromkeys(r for r in rejected.values() if r):
                self.stats.drop(reason)

        self.storage.save_listing(
            listing,
            bool(candidates),
            owner_gifts=owner.nft_gifts if owner else None,
            owner_level=owner.level if owner else None,
        )

        # Один NFT — одна карточка навсегда: берём первую подошедшую тему
        if not candidates or self.storage.slug_delivered(listing.slug):
            return 0

        profile = candidates[0]
        if floor_stars:
            # Падающая коллекция — плохая покупка даже по цене ниже флора
            listing = replace(
                listing,
                floor_trend_pct=self.storage.floor_change(listing.gift_id, floor_stars),
            )
        from storage import signals_row

        row = signals_row(listing.slug, profile.name, listing, owner, floor_stars)
        listing = replace(
            listing,
            naive=naive,
            sale_chance=self.scorer.score(row),
            chance_note=self.scorer.explain(row),
            # Пока отметок мало, порядок в очереди задаёт грубый приоритет:
            # новичка показываем раньше, но никого не выбрасываем
            priority=self.scorer.priority(row),
            seller_lots=seen_lots,
            seller_result=last_result,
        )

        if isinstance(seller_id, int) and seller_id > 0:
            self._shown_owners.add(seller_id)
        if nick:
            self._shown_nicks.add(nick)

        self.storage.save_hit(listing.slug, profile.name)
        self.storage.save_collection_hit(listing.gift_id)
        self.storage.save_signals(listing.slug, profile.name, listing, owner, floor_stars)
        logger.info(
            "💎 [%s] %s — %s ⭐ (флор %s TON, новичок %s%%)",
            profile.name, listing.title, listing.price_stars,
            f"{floor_ton:.1f}" if floor_ton else "?", listing.naive,
        )
        await self._deliver(listing, owner, floor_ton, profile, price_ton, floor_stars)
        self.stats.sent += 1
        self.sent_total += 1
        return 1

    def _log_shape(self, raw) -> None:
        """Один раз показываем, какие поля цены пришли: по ним ловим TON-лоты."""
        if self._shape_logged:
            return
        self._shape_logged = True

        fields = sorted((getattr(raw, "__dict__", None) or {}).keys())
        amounts = [type(a).__name__ for a in getattr(raw, "resell_amount", None) or []]
        logger.info("Формат лота: поля %s, суммы %s", fields, amounts or "нет")
        # Оценку показываем в карточке — сверим единицы по живому ответу
        logger.info(
            "Оценка лота: value_amount=%s, value_currency=%s, value_usd_amount=%s, "
            "offer_min_stars=%s",
            getattr(raw, "value_amount", None), getattr(raw, "value_currency", None),
            getattr(raw, "value_usd_amount", None), getattr(raw, "offer_min_stars", None),
        )

    async def _owner(self, listing: Listing, by_slug: bool = False):
        """Профиль продавца. Ошибка здесь не должна ронять обход маркета.

        Когда владелец на витрине скрыт, его можно достать по слагу, но это
        лишний запрос на каждый лот — поэтому только там, где без профиля не
        обойтись, и не больше `owner_lookup_limit` раз за круг.
        """
        if self.owner_checker is None:
            return None

        try:
            if listing.owner_id is not None:
                return await self.owner_checker.profile(listing.owner_id)

            lookup = getattr(self.owner_checker, "profile_by_slug", None)
            if not by_slug or lookup is None:
                return None
            if self._slug_budget <= 0:
                self._budget_hit = True  # не отказ продавца, а наш лимит
                return None
            self._slug_budget -= 1
            return await lookup(listing.slug)
        except RPCError as exc:
            logger.debug("Продавец %s недоступен: %s", listing.slug, exc)
            return None

    def _check_stale(self, listing: Listing) -> None:
        """Лот висит давно и всё ещё не продан — продавец созрел уступать.

        В первый день работы логгер выгреб такие лоты пачкой, и конверсия была
        совсем другой: человек, чей подарок не купили за две недели, готов
        разговаривать. Дальше остались только свежие лоты, где продавец цену
        только что назначил. Возвращаем долгожителей — по одному разу каждый.
        """
        days = self.config.stale_days
        if days <= 0 or self.storage.has_hit(listing.slug, STALE_PROFILE):
            return

        age = self.storage.listing_days(listing.slug)
        if age is None or age < days:
            return
        if not self.storage.slug_delivered(listing.slug):
            return  # лот к нам вообще не подходил — незачем и сейчас

        self._stale.append(replace(listing, listed_days=age))

    async def _send_stale(self) -> None:
        from card import stale_card

        while self._stale:
            listing = self._stale.pop()
            # Отдельная тема под долгожителей, если она заведена; иначе лот
            # вернётся туда же, откуда пришёл
            profile = self._stale_profile() or self._profile_of(listing.slug)
            row = self.storage.signals_of([listing.slug]).get(listing.slug) or {}
            text, markup = stale_card(
                listing, self.notifier.emoji,
                brand=self.notifier.brand, timezone=self.notifier.timezone,
                seller=row.get("seller") or "",
            )
            await self.notifier.send_text(
                text,
                chat_id=getattr(profile, "chat_id", "") or "",
                thread_id=getattr(profile, "thread_id", None),
                reply_markup=markup,
            )
            self.storage.save_hit(listing.slug, STALE_PROFILE)
            self.stats.sent += 1
            self.sent_total += 1
            logger.info("🕰 %s висит %s дней", listing.slug, listing.listed_days)

    def _stale_profile(self):
        """Тема, куда уходят долгожители. None — такой темы не заведено."""
        for profile in self.profiles:
            if profile.stale:
                return profile
        return None

    def _profile_of(self, slug: str):
        """Тема, куда лот уходил изначально — туда шлём и снижение цены."""
        name = self.storage.hit_profile(slug)
        for profile in self.profiles:
            if profile.name == name:
                return profile
        return None

    def _with_lot_count(self, owner):
        """Добавляем к профилю лоты, которые видно только с маркета.

        Выставленный подарок пропадает из витрины профиля, поэтому в чужом
        списке его нет. Считаем такие по самому обходу: сколько раз продавец
        встретился за круг. Что уже посчитано по витрине, второй раз не берём.
        """
        user_id = getattr(owner, "user_id", None)
        if owner is None or user_id is None:
            return owner

        seen = self._lots_by_owner.get(user_id, 0) + 1
        self._lots_by_owner[user_id] = seen

        from_showcase = getattr(owner, "on_sale", 0)
        missing = max(0, seen - from_showcase)  # лоты, которых в витрине нет
        return replace(
            owner,
            nft_gifts=getattr(owner, "nft_gifts", 0) + missing,
            on_sale=max(from_showcase, seen),
        )

    def _postpone(self, slug: str) -> bool:
        """True — откладываем лот до следующего круга. Даём ровно одну попытку."""
        if slug in self._retried:
            return False
        if len(self._retried) > 5000:
            self._retried.clear()
        self._retried.add(slug)
        return True

    async def _handle(self, listing: Listing) -> bool:
        cap = self.config.market_max_price or listing.price_stars  # 0 — без потолка
        matched = (
            self.config.market_min_price <= listing.price_stars <= cap
            and listing.matches_backdrop(self.config.market_backdrop_keywords)
        )

        # Коллекция целиком должна стоить не меньше порога — мелочь не нужна
        floor_ton = None
        floor_stars = None
        if matched and self.floor_prices is not None:
            floor_stars = await self.floor_prices.floor_stars_by_id(listing.gift_id)
            if floor_stars is not None:
                floor_ton = self.ton_rate.to_ton(floor_stars)
                if self.config.min_floor_ton > 0 and floor_ton < self.config.min_floor_ton:
                    matched = False
                elif floor_stars < self.config.min_floor_stars:
                    matched = False

        profile = None
        if matched and self.owner_checker is not None and listing.owner_id is not None:
            profile = await self.owner_checker.profile(listing.owner_id)
            if profile is None or not profile.fits(
                self.config.owner_gifts_range, self.config.owner_level_range
            ):
                matched = False

        if matched and not seller_username(listing, profile):
            # Ника нет — написать продавцу нечем, карточка бесполезна
            self.stats.no_username += 1
            matched = False

        self.storage.save_listing(
            listing,
            matched,
            owner_gifts=profile.nft_gifts if profile else None,
            owner_level=profile.level if profile else None,
        )
        if not matched:
            return False

        logger.info(
            "💎 %s — %s звёзд (floor %s TON), продавец %s (подарков %s, лвл %s)",
            listing.title, listing.price_stars,
            f"{floor_ton:.1f}" if floor_ton else "?", listing.owner_name,
            profile.nft_gifts if profile else "?", profile.level if profile else "?",
        )
        await self._deliver(
            listing, profile, floor_ton, None,
            _listing_ton(listing, self.ton_rate), floor_stars,
        )
        return True

    async def _deliver(
        self, listing, owner, floor_ton, profile, price_ton, floor_stars=None
    ) -> None:
        """Через очередь, если она есть — иначе сразу."""
        if self.send_queue is not None:
            self.send_queue.enqueue(
                listing, owner, floor_ton, profile, price_ton, floor_stars
            )
            return
        await self.notifier.send_listing(
            listing, owner, floor_ton, profile, price_ton, floor_stars
        )


def _to_listing(raw, gift_id: int) -> Listing | None:
    slug = getattr(raw, "slug", "")
    price = _price_stars(raw)
    if not slug or price is None:
        return None

    attrs = _attributes(raw)
    model, model_rarity, model_permille = attrs.get("model", ("", "", 0))
    backdrop, backdrop_rarity, backdrop_permille = attrs.get("backdrop", ("", "", 0))
    symbol, symbol_rarity, symbol_permille = attrs.get("symbol", ("", "", 0))

    return Listing(
        gift_id=gift_id,
        slug=slug,
        num=getattr(raw, "num", 0) or 0,
        title=getattr(raw, "title", "") or slug,
        price_stars=price,
        price_ton=_price_ton(raw),
        owner_id=_owner_id(raw),
        owner_name=getattr(raw, "owner_name", "") or "",
        model=model, model_rarity=model_rarity,
        backdrop=backdrop, backdrop_rarity=backdrop_rarity,
        symbol=symbol, symbol_rarity=symbol_rarity,
        stars_native=_stars_native(raw),
        offer_min_stars=_offer_min(raw),
        value_stars=_value_stars(raw),
        value_ton=_value_ton(raw),
        value_usd=_value_usd(raw),
        require_premium=bool(getattr(raw, "require_premium", False)),
        model_permille=model_permille,
        backdrop_permille=backdrop_permille,
        symbol_permille=symbol_permille,
    )


class TonRate:
    """Курс звёзд к TON, вычисленный из лотов, где Telegram отдал обе цены."""

    def __init__(self, fallback: float) -> None:
        self.fallback = fallback
        self._samples: list[float] = []

    def observe(self, stars: int | None, ton: float | None) -> None:
        if not stars or not ton or ton <= 0:
            return
        self._samples.append(stars / ton)
        if len(self._samples) > 50:
            self._samples.pop(0)

    @property
    def stars_per_ton(self) -> float:
        if not self._samples:
            return self.fallback
        ordered = sorted(self._samples)
        return ordered[len(ordered) // 2]  # медиана: устойчива к выбросам

    def to_ton(self, stars: int) -> float:
        rate = self.stars_per_ton
        return stars / rate if rate > 0 else 0.0


def _listing_ton(listing, ton_rate) -> float | None:
    """Цена лота в TON: из ответа API, иначе пересчётом по курсу."""
    if listing.price_ton:
        return listing.price_ton
    ton = ton_rate.to_ton(listing.price_stars)
    return ton or None


def _value_in_ton(listing, ton_rate, floor_ton: float | None) -> float | None:
    """Настоящая цена подарка в TON — по ней темы и делятся.

    Порядок: оценка Telegram (она же в карточке), потом флор коллекции. Ценник
    продавца сюда не идёт вовсе: он может просить хоть вдвое дороже.
    """
    if listing.value_ton:
        return listing.value_ton
    if listing.value_stars:
        return ton_rate.to_ton(listing.value_stars) or None
    return floor_ton or None


def _price_ton(raw) -> float | None:
    """Цена лота в TON, если она есть в ответе (суммы приходят в нанотонах)."""
    for amount in getattr(raw, "resell_amount", None) or []:
        if not _is_ton(amount):
            continue
        value = getattr(amount, "amount", None)
        if isinstance(value, int) and value > 0:
            return value / 1e9
    return None


def _price_stars(raw) -> int | None:
    stars = getattr(raw, "resell_stars", None)
    if isinstance(stars, int):
        return stars
    # Новые слои отдают список сумм (звёзды и TON) — берём звёздную
    for amount in getattr(raw, "resell_amount", None) or []:
        value = getattr(amount, "amount", None)
        if isinstance(value, int) and not _is_ton(amount):
            return value
    return None


def _is_ton(amount) -> bool:
    """Сумма назначена в TON. Тип суммы называется по-разному, смотрим и поле."""
    if "ton" in type(amount).__name__.lower():
        return True
    currency = str(getattr(amount, "currency", "") or "").lower()
    return currency == "ton"


def _offer_min(raw) -> int | None:
    """Минимальный оффер в звёздах, который продавец согласен рассмотреть."""
    value = getattr(raw, "offer_min_stars", None)
    return value if isinstance(value, int) and value > 0 else None


def _value_stars(raw) -> int | None:
    """Оценка подарка от Telegram, если она в звёздах (value_currency = XTR)."""
    amount = getattr(raw, "value_amount", None)
    if not isinstance(amount, int) or amount <= 0:
        return None
    currency = str(getattr(raw, "value_currency", "") or "").upper()
    return amount if currency in ("", "XTR", "STARS") else None


def _value_ton(raw) -> float | None:
    """Та же оценка, когда Telegram считает её в TON (суммы в нанотонах)."""
    amount = getattr(raw, "value_amount", None)
    if not isinstance(amount, int) or amount <= 0:
        return None
    currency = str(getattr(raw, "value_currency", "") or "").upper()
    return amount / 1e9 if currency == "TON" else None


def _value_usd(raw) -> float | None:
    """Та же оценка в долларах. Приходит в центах."""
    amount = getattr(raw, "value_usd_amount", None)
    if not isinstance(amount, int) or amount <= 0:
        return None
    return amount / 100


def _stars_native(raw) -> bool:
    """Выставлен ли лот за звёзды.

    Главный признак — флаг `resale_ton_only` из ответа маркета: лот продаётся
    только за TON. Сам список сумм не показатель: Telegram кладёт пересчёт в
    TON (StarsTonAmount) в цену каждого лота, даже чисто звёздного.
    """
    ton_only = getattr(raw, "resale_ton_only", None)
    if ton_only is not None:
        return not bool(ton_only)

    # Старые слои без флага: судим по списку сумм
    amounts = list(getattr(raw, "resell_amount", None) or [])
    if amounts:
        return any(not _is_ton(amount) for amount in amounts)
    return isinstance(getattr(raw, "resell_stars", None), int)


def _owner_id(raw) -> int | None:
    owner = getattr(raw, "owner_id", None)
    if isinstance(owner, int):
        return owner
    user_id = getattr(owner, "user_id", None)  # PeerUser
    return user_id if isinstance(user_id, int) else None


def _attributes(raw) -> dict[str, tuple[str, str, int]]:
    """Модель, фон и узор: название, редкость строкой и она же числом.

    Число нужно для отбора: цену подарка задаёт самый редкий из атрибутов.
    """
    result: dict[str, tuple[str, str, int]] = {}
    for attr in getattr(raw, "attributes", None) or []:
        name = getattr(attr, "name", "")
        permille = getattr(attr, "rarity_permille", None)
        if not isinstance(permille, int) or permille < 0:
            permille = 0
        rarity = f"{permille / 10:.1f}%" if permille else ""
        cls = type(attr).__name__.lower()
        if "model" in cls:
            result["model"] = (name, rarity, permille)
        elif "backdrop" in cls:
            result["backdrop"] = (name, rarity, permille)
        elif "pattern" in cls or "symbol" in cls:
            result["symbol"] = (name, rarity, permille)
    return result
