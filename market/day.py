"""Дневное состояние счёта: счёт на утро, результат дня, даты тейка и выхода.

Зачем
-----
Решение 0066, Р7: перезапуск программы в тот же день не обнуляет день.
Движок держит четыре дневные величины — счёт на утро и результат дня
(`engine.DayMoney`), дату последнего тейка и дату последнего выхода
(`EngineState.take_profit_date`, `last_exit_date`), — и все четыре живут
в памяти. Без восстановления перезапуск после утреннего тейка снимает
«стоп после тейка»: робот входит второй раз в день, когда входить нельзя.
Значения отдаются движку при старте **значением**, как `on_funds`; правило
«стоп после тейка» остаётся в движке.

Хранится одно, остальное считается
----------------------------------
Отдельной таблицы дня **нет**, и это выбор, а не экономия.

* **Два источника правды для одной сделки.** Исполнение ложится одной
  транзакцией (`CandleStore.record_broker_execution`), строка дня легла бы
  другой. Падение между ними оставляет день без сделки, и после перезапуска
  «стоп после тейка» молчит — ровно тот дефект, ради которого Р7.
* **Сделки «закрыть всё» идут мимо движка** (0066, сверка 0020). С таблицей
  дня их обязан не забыть дописать каждый путь, подающий заявку; расчёт
  по исполнениям берёт их по построению — у них такие же строки.
* **Исполнения — факт биржи под сторожами**: не правятся и не удаляются.
  День, посчитанный из них, после перезапуска тот же по построению.

Цена — проход по исполнениям счёта на каждый запрос. Строк единицы в день,
а спрашивают день при старте и после «Возобновить», не на каждой свече.

Вывести не из чего только **счёт на утро**: это снимок портфеля у брокера,
а не сделка. Он хранится — первый снимок даты, один раз (`OpeningFunds`,
таблица `account_opening`).

Счёт ведётся так же, как его ведёт движок
-----------------------------------------
Движок (`engine/pipeline.py`, `_day_after`) прибавляет к результату даты
**сделки** (по времени сделки, МСК):

* у входа — минус комиссия входа;
* у выхода — пункты × рублей за пункт минус комиссия выхода.

Здесь то же самое, по событиям (`DayEvent`). Источников два, путь один:

* **бой** — исполнения брокера (`execution_events`): сторона и тикер берутся
  из команды, по которой исполнение пришло, вход и выход различает проигрыш
  позиции робота по каждому тикеру (`_Replay`: вход начинает позицию заново,
  выход через ноль не переходит, решение 0073). Исполнения одной заявки
  движок видит одной сделкой со средней ценой (Р6); сумма по исполнениям
  совпадает с ней, потому что результат линеен по объёму;
* **симуляция** — журнал сделок её прогона (`trade_events`): у сделки вход
  и выход уже разделены, валовый результат записан, комиссия обеих сторон
  делится пополам — у модели исполнения она одна на сторону при равном
  объёме (`backtest.execution`, `costs.commission(order.volume)`).

Комиссия `None` — не известна. Движок считает её нулём
(`fill.commission or 0.0`), и здесь так же, но число таких событий даты
отдаётся отдельно (`TradingDay.unknown_commissions`): результат без комиссии
в этом проекте результатом не считается (правило 4), и окно обязано это
сказать.

Чего не делает
--------------
* Не знает имён заявок движка. Тейк от прочего выхода отличает
  предикат `is_take`, его передаёт `app/`: имя `take:…` — соглашение
  `engine/`, импортировать который слою данных нельзя (ARCHITECTURE.md §2).
  Так же приходит `closes_day` — «заявка закрыла день для входов»
  (`entries_closed_date`). Он спрашивается у **команд**, а не у исполнений
  (решение 0067, Р-10 Н5): день закрывает решение движка, а не сделка.
  Выход мог не исполниться, а позицию владелец счёта закрыл руками —
  исполнение тогда чужое, и по исполнениям запрет пропал бы.
* Исполнение без команды (заявка подана руками из приложения брокера)
  не учитывается: стороны у него нет, и вход ли это или выход, не сказать.
  Такие исполнения даты названы поимённо (`TradingDay.foreign`) — не пусто
  означает, что результат дня неполон.
* Не открывает позицию, которой нет в исполнениях. Позиция, открытая
  до появления журнала команд, для прохода — чужая.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime

from market.account_trades import AccountTrade
from market.candles import ensure_msk
from market.commands import BrokerExecution, CommandSide
from market.journal import TradeRecord

__all__ = [
    "AccountOrder",
    "AttributedExecution",
    "DayEvent",
    "OpeningFunds",
    "OrderNames",
    "RobotHolding",
    "TradingDay",
    "account_orders",
    "day_of",
    "entries_closed_date",
    "execution_events",
    "robot_holding",
    "trade_events",
]


def _finite(value: float, what: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ValueError(f"{what}: {value!r} — не конечное число")


@dataclass(frozen=True, slots=True)
class OpeningFunds:
    """Первый снимок счёта календарной даты — «счёт на утро».

    Повторяет `engine.AccountFunds` полем в поле, плюс счёт: деньги разных
    счетов не смешиваются (в `userdata/` бывает два токена, находка `/risk`).

    ⚠️ «Первый снимок даты» — не всегда утро: программу могли запустить
    в середине дня. Время снимка хранится, чтобы окно называло его,
    а не слово «утро» (`engine.DayMoney`).

    :param account: номер договора у брокера (`agreementId`).
    :param at: момент снимка; дата — его дата по МСК.
    :param margin_per_contract: ГО под контракт; `None` — не сообщено,
        это не ноль.
    """

    account: str
    at: datetime
    equity: float
    free: float
    margin_per_contract: float | None = None

    def __post_init__(self) -> None:
        if not self.account.strip():
            raise ValueError("снимок счёта без номера счёта: чей это день, не сказать")
        ensure_msk(self.at)
        _finite(self.equity, "размер счёта")
        _finite(self.free, "свободные средства")
        if self.margin_per_contract is not None:
            _finite(self.margin_per_contract, "ГО под контракт")
            if self.margin_per_contract <= 0:
                raise ValueError(
                    f"ГО под контракт {self.margin_per_contract!r}: ноль означал бы, "
                    "что свободных средств хватает на любой объём"
                )

    @property
    def day(self) -> date:
        """Календарная дата снимка по МСК."""
        return ensure_msk(self.at).date()


@dataclass(frozen=True, slots=True)
class DayEvent:
    """Сделка глазами дня: когда, сколько зафиксировано, какая комиссия.

    :param gross: рубли, зафиксированные этим событием. У входа ноль.
    :param commission: комиссия события; `None` — не известна.
    :param exit: событие закрыло позицию (целиком или частью).
    :param take: это выход по уровню тейка (`is_take` по имени заявки).
    """

    at: datetime
    gross: float
    commission: float | None
    exit: bool
    take: bool


@dataclass(frozen=True, slots=True)
class TradingDay:
    """День счёта, восстановленный из базы: то, что движок держал в памяти.

    :param account: чей это день; `None` — день прогона симуляции, у которого
        счёт не назвали (`CandleStore.journal_day`).
    :param opening: первый снимок счёта этой даты; `None` — снимка не было.
    :param gross: валовый результат сделок, закрытых в эту дату, в рублях.
    :param commission: известная комиссия сделок этой даты, обеих сторон.
    :param unknown_commissions: сколько сделок даты без комиссии. Не ноль —
        `realized` выше настоящего, и окно обязано это сказать.
    :param take_profit_date: дата последнего выхода по тейку не позже `day`.
    :param last_exit_date: дата последнего выхода не позже `day`, включая
        «закрыть всё».
    :param foreign: исполнения даты без команды — не учтены. Не пусто —
        результат дня неполон.
    :param entries_closed_date: дата последней команды не позже `day`, которой
        движок закрыл день для входов (`entries_closed_date` ниже).
    :param take_profit_at: момент того же последнего выхода по тейку, в МСК.
        По нему движок узнаёт окно, которое закрыл тейк (решение 0075, п. 6):
        утренний тейк до перезапуска вечер не закрывает. `None` — тейка
        не было или день собран без моментов.
    """

    account: str | None
    day: date
    opening: OpeningFunds | None
    gross: float
    commission: float
    unknown_commissions: int
    take_profit_date: date | None
    last_exit_date: date | None
    foreign: tuple[str, ...] = ()
    entries_closed_date: date | None = None
    take_profit_at: datetime | None = None

    @property
    def realized(self) -> float:
        """Зафиксированный результат даты, комиссия вычтена (`DayMoney.realized`)."""
        return self.gross - self.commission


def day_of(
    events: Iterable[DayEvent],
    *,
    account: str | None,
    day: date,
    opening: OpeningFunds | None = None,
    foreign: tuple[str, ...] = (),
) -> TradingDay:
    """Собрать день из событий. Общий путь боя и симуляции.

    События позже `day` не учитываются вовсе: день, спрошенный задним числом,
    не знает завтрашнего тейка.
    """
    gross = commission = 0.0
    unknown = 0
    took: datetime | None = None
    left: date | None = None
    for event in events:
        moment = ensure_msk(event.at)
        when = moment.date()
        if when > day:
            continue
        if event.exit:
            left = when if left is None else max(left, when)
        if event.take:
            took = moment if took is None else max(took, moment)
        if when != day:
            continue
        gross += event.gross
        if event.commission is None:
            unknown += 1
        else:
            commission += event.commission
    return TradingDay(
        account=account,
        day=day,
        opening=opening,
        gross=gross,
        commission=commission,
        unknown_commissions=unknown,
        take_profit_date=None if took is None else took.date(),
        last_exit_date=left,
        foreign=foreign,
        take_profit_at=took,
    )


def entries_closed_date(
    commands: Iterable[tuple[str, datetime]],
    *,
    day: date,
    closes_day: Callable[[str], bool],
) -> date | None:
    """Дата последней команды не позже `day`, закрывшей день для входов.

    Решение 0067, Р-10 п. 6: выход после неисполненного уровня «в убытке»
    при выключенной настройке «Заходить заново при обрыве связи» закрывает
    день **с момента решения**. Решение оставляет в базе команду брокеру —
    её имя и время подачи; по ним дата и восстанавливается. Исполнение
    сюда не смотрит нарочно (Н5): DAY-заявка по планке могла не исполниться,
    позицию закрыл владелец счёта руками, и запрет обязан пережить
    перезапуск и «Возобновить» в тот же день.

    Дата — по МСК, как у тейка (`day_of`): команда в 01:30 МСК — это уже
    следующий торговый день, хотя по UTC ещё вчерашний.

    :param commands: (имя заявки движка, время команды) — команды подачи
        одного счёта; порядок не важен.
    :param closes_day: имя → закрывает ли заявка день. Формат имени знает
        движок (`engine.closes_entries_day`), сюда он приходит предикатом.
    """
    closed: date | None = None
    for order_id, at in commands:
        when = ensure_msk(at).date()
        if when <= day and closes_day(order_id):
            closed = when if closed is None else max(closed, when)
    return closed



@dataclass(frozen=True, slots=True)
class AttributedExecution:
    """Исполнение вместе с тем, что о нём знает журнал команд.

    :param side: сторона сделки из команды, по которой исполнение пришло.
    :param symbol: тикер команды.
    :param order_id: имя заявки у движка; по нему `is_take` узнаёт тейк.
        У «закрыть всё» — имя, данное ей `app/`, и тейком оно не будет.
    """

    execution: BrokerExecution
    side: CommandSide
    symbol: str
    order_id: str


@dataclass(slots=True)
class _Lot:
    """Открытая часть позиции: сторона (+1 лонг, −1 шорт), объём, цена входа."""

    sign: int
    volume: int
    price: float


def _close_against(book: list[_Lot], sign: int, volume: int, price: float) -> tuple[int, float]:
    """Закрыть встречные части позиции. Возвращает (закрытый объём, пункты × объём).

    «Первым вошёл — первым вышел»: у движка позиция одна, и порядок частей
    на результат не влияет, а у позиции из нескольких входов он хотя бы
    определён.
    """
    closed = 0
    points = 0.0
    while volume and book and book[0].sign != sign:
        lot = book[0]
        matched = min(volume, lot.volume)
        points += (price - lot.price) * lot.sign * matched
        closed += matched
        volume -= matched
        lot.volume -= matched
        if not lot.volume:
            book.pop(0)
    return closed, points


@dataclass(frozen=True, slots=True)
class AccountOrder:
    """Заявка на счёте у брокера — её исполнения вместе (решение 0076, 26.12.2026).

    Владелец счёта: «одна заявка — одна строка — одна метка». До того каждое
    исполнение шло своей сделкой, а позиция делилась на пары «первым вошёл —
    первым вышел»: одна продажа 11 стояла тремя строками (9 + 1 + 1),
    а в таблице было 91 сделка вместо 31 заявки.

    :param fills: исполнения заявки по времени; первое — время заявки.
    :param sign: +1 покупка, −1 продажа.
    :param volume: сумма исполнений.
    :param price: средняя цена исполнений, взвешенная по объёму.
    :param before: позиция по тикеру до заявки, со знаком.
    :param after: позиция после.
    :param closed: сколько контрактов прежней позиции заявка закрыла.
    :param basis: средняя цена закрытой позиции; `None` — неизвестна: позиция
        открыта до первой загруженной сделки, цены её входа программа не знает.
    :param commission: что взяли за **эту** заявку, ₽: настоящая комиссия
        (у заявки робота — из его исполнений), иначе тариф на сторону × объём;
        `None` — ни того ни другого.
    :param from_broker: комиссия — число брокера, а не тариф из настроек.
    :param opening_fee: комиссия открывавших заявок, приходящаяся на закрытые
        контракты, — средняя комиссия на открытый контракт × `closed`, как
        средняя цена; `None` — закрытия нет или комиссия открытия неизвестна.
    """

    fills: tuple[AccountTrade, ...]
    sign: int
    volume: int
    price: float
    before: int
    after: int
    closed: int
    basis: float | None
    commission: float | None = None
    from_broker: bool = False
    opening_fee: float | None = None

    @property
    def at(self) -> datetime:
        """Время заявки — первое исполнение."""
        return self.fills[0].at

    @property
    def ticker(self) -> str:
        """Тикер заявки."""
        return self.fills[0].ticker

    @property
    def points(self) -> float | None:
        """Движение цены в пользу закрытой части за контракт; `None` — нечего или не от чего."""
        if not self.closed or self.basis is None:
            return None
        return (self.price - self.basis) * (1 if self.before > 0 else -1)

    @property
    def closing_fee(self) -> float | None:
        """Комиссия закрытых контрактов: доля этой заявки и доля открывавших.

        Вычитается из результата закрытой части. `None` — одна из долей
        неизвестна: результат тогда валовый, и строка это говорит.
        """
        if not self.closed or self.commission is None or self.opening_fee is None:
            return None
        return self.commission * self.closed / self.volume + self.opening_fee

    @property
    def margin(self) -> float | None:
        """ГО брокера на момент заявки, ₽: сумма ГО её сделок (`AccountTrade.go`).

        Хоть у одной сделки ГО нет — `None`, а не неполная сумма.
        """
        values = [fill.go for fill in self.fills]
        known = [value for value in values if value is not None]
        return sum(known) if len(known) == len(values) else None


def _order_key(trade: AccountTrade) -> tuple[object, ...]:
    """Чьё это исполнение: номер заявки и сторона; без номера — сама сделка биржи."""
    if trade.order_num is None:
        return ("trade", trade.trade_num)
    return ("order", trade.order_num, trade.side)


def account_orders(
    trades: Iterable[AccountTrade],
    *,
    start: int = 0,
    commissions: Mapping[int, float] | None = None,
    per_side: float | None = None,
) -> tuple[AccountOrder, ...]:
    """Сделки счёта по **одному** тикеру → заявки с позицией до и после. Порядок — время заявки.

    Исполнения одной заявки (номер заявки у брокера и сторона) складываются:
    объём — сумма, цена — средняя взвешенная, время — первое исполнение.
    Позиция ведётся по средней цене: доливка в ту же сторону меняет среднюю,
    частичное закрытие её не трогает, переворот (продажа 11 при лонге 3)
    закрывает 3 от средней и открывает шорт 8 по цене заявки.

    Комиссия на открытый контракт ведётся так же, как средняя цена: открытая
    часть заявки несёт свою долю её комиссии, закрытие забирает среднюю ×
    закрытый объём (`AccountOrder.opening_fee`). Поэтому у позиции, прошедшей
    от нуля до нуля, сумма результатов закрывавших заявок — валовый минус
    комиссии **всех** её заявок, открывавших тоже.

    :param start: позиция до первой сделки, со знаком. Её цена неизвестна:
        закрытие такой позиции — без результата (`basis` пуст), пока позиция
        не пройдёт через ноль или не перевернётся. Комиссия её входа тоже.
    :param commissions: настоящая комиссия по номеру заявки, ₽, — только известные
        (`app.account_trades.robot_commissions`).
    :param per_side: тариф на контракт на сторону — для заявки, комиссию
        которой брокер не сообщил; `None` — тариф не задан.
    """
    known = commissions or {}
    groups: dict[tuple[object, ...], list[AccountTrade]] = {}
    for trade in sorted(trades, key=lambda one: (one.at, one.trade_num)):
        groups.setdefault(_order_key(trade), []).append(trade)
    position, average = start, (None if start else 0.0)
    fee: float | None = None if start else 0.0
    orders: list[AccountOrder] = []
    for fills in sorted(groups.values(), key=lambda one: (one[0].at, one[0].trade_num)):
        sign = 1 if fills[0].side is CommandSide.BUY else -1
        volume = sum(fill.volume for fill in fills)
        price = sum(fill.price * fill.volume for fill in fills) / volume
        closed = min(volume, abs(position)) if position * sign < 0 else 0
        basis = average if closed else None
        opening_fee = None if not closed or fee is None else fee * closed
        after = position + sign * volume
        number = fills[0].order_num
        from_broker = number is not None and number in known
        commission = (
            known[number] if from_broker and number is not None
            else None if per_side is None else per_side * volume
        )
        if closed < volume:
            # Доливка или переворот: открытая часть встаёт по цене заявки,
            # доливка — средней со старой частью. Комиссия на контракт — так же.
            kept = abs(position) - closed
            opened = volume - closed
            average = (
                None if kept and average is None
                else ((average or 0.0) * kept + price * opened) / (kept + opened)
            )
            fee = (
                None if commission is None or (kept and fee is None)
                else ((fee or 0.0) * kept + commission * opened / volume) / (kept + opened)
            )
        elif not after:
            average, fee = 0.0, 0.0
        orders.append(AccountOrder(
            tuple(fills), sign, volume, price, position, after, closed, basis,
            commission=commission, from_broker=from_broker, opening_fee=opening_fee,
        ))
        position = after
    return tuple(orders)


@dataclass(frozen=True, slots=True)
class OrderNames:
    """Что значат имена заявок движка — три предиката от сборки (`app/`).

    Формат имён знает только движок (`engine.is_take_order`,
    `closes_entries_day`, `is_entry_order`); слой данных получает их
    значением и формат не повторяет. Предикаты исполняются **в потоке
    базы** — обязаны быть чистыми функциями имени. Умолчаний нет нарочно:
    забытый предикат — отказ вызова, а не тихо снятый запрет после перезапуска.

    :param is_take: заявка — выход по уровню тейка.
    :param closes_day: заявка закрыла день для входов.
    :param is_entry: заявка — вход: с него позиция робота начинается заново (0073).
    """

    is_take: Callable[[str], bool]
    closes_day: Callable[[str], bool]
    is_entry: Callable[[str], bool]


@dataclass(frozen=True, slots=True)
class RobotHolding:
    """Позиция робота по инструменту — проигрыш журнала команд (решение 0073, `B-119`).

    :param signed: со знаком; 0 — позиции нет.
    :param price: средняя цена входа по исполнениям; `None` — позиции нет.
    :param clear: журнал разобрался; `False` — выход в сторону позиции робота,
        и какая у него позиция, не сказать.
    :param since: момент последнего входа робота; `None` — входов не было.
    """

    signed: int = 0
    price: float | None = None
    clear: bool = True
    since: datetime | None = None


class _Replay:
    """Проигрыш позиции робота по его исполнениям — **не сумма** (решение 0073, `B-119`).

    Простая сумма исполнений робота врёт, проверено на базе владельца
    08.12.2026: +10 при настоящем нуле. Позицию робота 13.11 закрыли мимо
    программы (лишний лонг 1 с тех пор), а 07.12 выход робота купил 9 чужих
    (подхват чужой позиции по 0070). Поэтому:

    * **вход** робота (`is_entry`) начинает позицию заново: перед входом
      брокер подтвердил, что позиции робота нет (`_admit(expected=0)`);
      исполнения одного входа складываются;
    * **выход** только уменьшает позицию и через ноль не переходит: остаток
      сверх позиции робота у брокера — не робота;
    * выход в сторону позиции — «не разобрать» до следующего входа.
    """

    def __init__(self, is_entry: Callable[[str], bool]) -> None:
        self._is_entry = is_entry
        self.books: dict[str, list[_Lot]] = {}
        self.unclear: set[str] = set()
        self.since: dict[str, datetime] = {}
        self._entry_key: dict[str, str] = {}

    def step(self, row: AttributedExecution) -> tuple[int, float]:
        """Одно исполнение. Возврат — закрытый объём и пункты × объём."""
        fill = row.execution
        sign = 1 if CommandSide(row.side) is CommandSide.BUY else -1
        book = self.books.setdefault(row.symbol, [])
        if self._is_entry(row.order_id):
            if self._entry_key.get(row.symbol) != fill.client_order_id:
                book.clear()
                self.unclear.discard(row.symbol)
                self._entry_key[row.symbol] = fill.client_order_id
                self.since[row.symbol] = fill.at
            book.append(_Lot(sign, fill.volume, fill.price))
            return 0, 0.0
        self._entry_key.pop(row.symbol, None)
        if book and book[0].sign == sign:
            self.unclear.add(row.symbol)
            return 0, 0.0
        return _close_against(book, sign, fill.volume, fill.price)

    def holding(self, symbol: str) -> RobotHolding:
        book = self.books.get(symbol, [])
        signed = sum(lot.sign * lot.volume for lot in book)
        volume = sum(lot.volume for lot in book)
        price = sum(lot.price * lot.volume for lot in book) / volume if volume else None
        return RobotHolding(
            signed=signed, price=price, clear=symbol not in self.unclear,
            since=self.since.get(symbol),
        )


def robot_holding(
    rows: Iterable[AttributedExecution], symbol: str, *, is_entry: Callable[[str], bool]
) -> RobotHolding:
    """Позиция робота по `symbol` — проигрыш его исполнений (`_Replay`). Порядок — исполнений."""
    replay = _Replay(is_entry)
    for row in rows:
        replay.step(row)
    return replay.holding(symbol)


def execution_events(
    rows: Iterable[AttributedExecution],
    *,
    ruble_per_point: Mapping[str, float],
    is_take: Callable[[str], bool],
    is_entry: Callable[[str], bool],
    day: date | None = None,
) -> tuple[DayEvent, ...]:
    """Исполнения счёта → события дня. Порядок строк — порядок исполнений.

    Вход и выход различает проигрыш позиции робота (`_Replay`, решение 0073):
    до 08.12.2026 здесь было «первым вошёл — первым вышел» через всю историю
    счёта, и лишний лонг 13.11 превратил бы первую продажу-вход робота
    в выход с выдуманным результатом (−21 000 пунктов на базе владельца).
    Выход сверх позиции робота считается только на закрытый объём.

    :param ruble_per_point: рублей за пункт по тикеру. Нужен тикеру,
        у которого был выход в `day`; нет его — отказ, а не единица: результат
        в пунктах, выданный за рубли, ошибается в десятки раз.
    :param is_entry: имя заявки движка → это вход (имя знает только движок).
    :param day: день, рубли которого нужны. Выход **другого** дня без веса
        пункта получает рубли ноль: в сумму дня он не входит (`day_of`),
        а от него нужны только даты выхода и тейка. Без этого бой после
        смены контракта не включался: история счёта держит выходы по MXZ6,
        а вес пункта назван только для MXH7 (21.12.2026). `None` — вес нужен
        каждому выходу.
    :raises ValueError: у тикера с выходом в `day` не назван вес пункта.
    """
    replay = _Replay(is_entry)
    events: list[DayEvent] = []
    for row in rows:
        fill = row.execution
        closed, points = replay.step(row)
        gross = 0.0
        if closed:
            weight = ruble_per_point.get(row.symbol)
            if weight is None and day is not None and ensure_msk(fill.at).date() != day:
                weight = 0.0
            if weight is None:
                raise ValueError(
                    f"исполнение {fill.execution_id} закрыло позицию по {row.symbol}, "
                    "а рублей за пункт этого тикера не назвали: результат дня "
                    "в пунктах, выданный за рубли, был бы неверен"
                )
            gross = points * weight
        events.append(DayEvent(
            at=fill.at,
            gross=gross,
            commission=fill.commission,
            exit=closed > 0,
            take=closed > 0 and is_take(row.order_id),
        ))
    return tuple(events)


def trade_events(
    trades: Iterable[TradeRecord], *, is_take: Callable[[str], bool]
) -> tuple[DayEvent, ...]:
    """Сделки журнала прогона → события дня: вход и выход каждой.

    Валовый результат берётся записанным, а не пересчитывается: журнал —
    свидетельство того, что было посчитано тем весом пункта
    (`market.journal.TradeRecord`). Комиссия обеих сторон делится пополам
    (шапка модуля); `None` остаётся `None` у обеих.
    """
    events: list[DayEvent] = []
    for trade in trades:
        half = None if trade.commission is None else trade.commission / 2
        events.append(DayEvent(trade.entry_time, 0.0, half, exit=False, take=False))
        events.append(DayEvent(
            trade.exit_time, trade.gross, half, exit=True, take=is_take(trade.exit_order_id)
        ))
    return tuple(events)
