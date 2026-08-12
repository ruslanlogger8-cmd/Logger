"""Оценка шансов: насколько похож продавец на тех, кто уже продал.

Никакой логгер не знает, что человек ответит. Что можно знать — это чем
согласившиеся отличались от отказавших, и то лишь когда таких случаев набралось
достаточно. Здесь по отметкам «Продал» / «Не продал» считается доля продаж в
каждой группе признаков, и новый лот получает оценку по своим группам.

Пока данных мало, оценка равна None и ни на что не влияет: лучше показать лот
без оценки, чем отсортировать поток по выдумке.
"""
from __future__ import annotations


def _bucket_level(value) -> str | None:
    return f"уровень {value}" if value is not None else None


def _bucket_gifts(value) -> str | None:
    if value is None:
        return None
    if value <= 1:
        return "подарков 1"
    if value <= 3:
        return "подарков 2-3"
    return "подарков 4+"


def _bucket_on_sale(value) -> str | None:
    if value is None:
        return None
    return "один лот на маркете" if value <= 1 else "несколько лотов"


def _bucket_seen(value) -> str | None:
    if value is None:
        return None
    if value <= 0:
        return "заходил сегодня"
    if value <= 1:
        return "заходил вчера"
    return "заходил давно"


def _bucket_premium(value) -> str | None:
    return "с Premium" if value else "без Premium"


def _bucket_account(value) -> str | None:
    """Возраст аккаунта продавца: у свежего опыта торговли просто нет."""
    if value is None:
        return None
    from account_age import NEW_SINCE

    return "аккаунт новый" if value >= NEW_SINCE else "аккаунт старый"


def _bucket_hour(value) -> str | None:
    if value is None:
        return None
    if 0 <= value < 6:
        return "ночь 00-06"
    if 6 <= value < 12:
        return "утро 06-12"
    if 12 <= value < 18:
        return "день 12-18"
    return "вечер 18-24"


def _bucket_price(signals) -> str | None:
    price, floor = signals.get("price_stars"), signals.get("floor_stars")
    if not price or not floor:
        return None
    return "дешевле флора" if price <= floor else "дороже флора"


GROUPS: list[tuple[str, callable]] = [
    ("Уровень", lambda s: _bucket_level(s.get("level"))),
    ("Подарков", lambda s: _bucket_gifts(s.get("gifts"))),
    ("Опыт продаж", lambda s: _bucket_on_sale(s.get("on_sale"))),
    ("Активность", lambda s: _bucket_seen(s.get("seen_days"))),
    ("Premium", lambda s: _bucket_premium(s.get("is_premium"))),
    ("Возраст аккаунта", lambda s: _bucket_account(s.get("account_year"))),
    ("Цена лота", _bucket_price),
    ("Время показа", lambda s: _bucket_hour(s.get("hour"))),
    ("Тема", lambda s: s.get("profile") or None),
]


MIN_TOTAL = 20        # меньше отмеченных разговоров — считать нечего
MIN_BUCKET = 3        # группа реже трёх раз — совпадение, а не признак
SMOOTHING = 2.0       # тянет редкие группы к общей доле продаж


class Scorer:
    """Доли продаж по группам признаков. Пересобирается из базы по расписанию."""

    def __init__(self, base: float | None = None, rates: dict | None = None,
                 total: int = 0) -> None:
        self.base = base          # общая доля продаж
        self.rates = rates or {}  # (группа, значение) -> (продано, всего)
        self.total = total

    @property
    def ready(self) -> bool:
        return self.base is not None

    @classmethod
    def build(cls, outcomes: dict[str, str], signals: dict[str, dict]) -> "Scorer":
        known = {slug: row for slug, row in signals.items() if slug in outcomes}
        if len(known) < MIN_TOTAL:
            return cls()

        sold_total = sum(1 for slug in known if outcomes[slug] == "sold")
        base = sold_total / len(known)

        rates: dict[tuple[str, str], list[int]] = {}
        for slug, row in known.items():
            for group, pick in GROUPS:
                value = pick(row)
                if value is None:
                    continue
                counts = rates.setdefault((group, value), [0, 0])
                counts[1] += 1
                if outcomes[slug] == "sold":
                    counts[0] += 1
        return cls(base, {key: tuple(v) for key, v in rates.items()}, len(known))

    def priority(self, row: dict) -> float:
        """Грубый приоритет, пока отметок мало: кто больше похож на новичка.

        Не отсев, а порядок в очереди. Отсеивать по недоказанному признаку
        значит терять поток, а при низкой конверсии поток и есть весь заработок:
        сделок в день ровно столько, сколько сообщений успел написать.
        """
        from account_age import NEW_SINCE

        weight = 0.5
        year = row.get("account_year")
        if year is not None:
            weight += 0.2 if year >= NEW_SINCE else -0.1
        if (row.get("gifts") or 0) <= 2:
            weight += 0.1
        if (row.get("on_sale") or 0) <= 1:
            weight += 0.1
        if row.get("level") == 0:
            weight += 0.1
        if (row.get("seen_days") or 0) <= 0:
            weight += 0.1
        return min(1.0, max(0.0, weight))

    def score(self, row: dict) -> float | None:
        """Доля от 0 до 1 — насколько лот похож на те, что продались.

        Каждая группа сглажена к общей доле продаж: «3 из 3» без сглаживания
        давало бы 100%, чего по трём случаям не бывает. Складываем группы в
        шансах и делим поправку на корень из их числа — признаки продавца
        связаны между собой, и без этого оценка вылетала бы в 0 и 100%.
        """
        if not self.ready:
            return None

        shifts = []
        for group, pick in GROUPS:
            value = pick(row)
            if value is None:
                continue
            counts = self.rates.get((group, value))
            if counts is None or counts[1] < MIN_BUCKET:
                continue
            sold, total = counts
            rate = (sold + SMOOTHING * self.base) / (total + SMOOTHING)
            shifts.append(_logit(rate) - _logit(self.base))

        if not shifts:
            return self.base
        return _sigmoid(_logit(self.base) + sum(shifts) / len(shifts) ** 0.5)

    def explain(self, row: dict) -> str:
        """Самая говорящая группа для этого лота — её и показываем в карточке."""
        if not self.ready:
            return ""

        best, gap = "", 0.0
        for group, pick in GROUPS:
            value = pick(row)
            counts = self.rates.get((group, value)) if value else None
            if counts is None or counts[1] < MIN_BUCKET:
                continue
            sold, total = counts
            distance = abs(sold / total - self.base)
            if distance > gap:
                best, gap = f"{value} — продали {sold} из {total}", distance
        return best


def _logit(rate: float) -> float:
    from math import log

    rate = min(max(rate, 1e-3), 1 - 1e-3)  # ноль и единица ломают логарифм
    return log(rate / (1 - rate))


def _sigmoid(value: float) -> float:
    from math import exp

    return 1 / (1 + exp(-value))


def load_scorer(storage) -> Scorer:
    """Собрать оценку по уже открытой базе логгера.

    Отметки исходов и признаки лотов лежат в одном файле, так что второе
    подключение не нужно — а открывать его каждый круг тем более.
    """
    outcomes = storage.outcomes()
    if not outcomes:
        return Scorer()
    return Scorer.build(outcomes, storage.signals_of(list(outcomes)))
