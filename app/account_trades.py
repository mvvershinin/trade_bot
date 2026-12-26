"""Сделки счёта у брокера: загрузка и отделение сделок робота (F-004, решение 0076).

Владелец счёта хочет видеть в «Сделках», кто сделал сделку, и в том числе
сделки на счёте, сделанные **не роботом** — руками из приложения брокера.
Робот о них знает только то, что успел увидеть поток статусов, пока был
включён бой. Полный список даёт брокер (`broker-api/16`).

Здесь три вещи, и только чтение — заявок этот модуль не подаёт.

1. **Загрузка** (`load_account_trades`): страницы по 100 строк
   в порядке времени сделки, от `since` до конца, `totalPages` раз.
   Строка без обязательного поля не теряется молча: пропуск считается
   и называется (`Loaded.skipped`), а опрос говорит о нём в журнал.
2. **Откуда грузить** (`load_start`): с последней сохранённой сделки
   счёта с запасом `REREAD`, а впервые — с начала первого боевого дня
   робота (0076 п. 4), без боевых прогонов на этой машине — всё, что отдаёт
   брокер. Раньше 26.01.2026 брокер не отдаёт ничего.
3. **Чья сделка** (`split_by_robot`) — чистая функция, сверка списка счёта
   с исполнениями робота. Зовётся при чтении, а не при записи: исполнение
   робота может лечь в базу позже, чем список его покажет
   (`market/account_trades.py`).

С 26.12.2026 у свежей сделки — ГО брокера на момент сделки (`MarginMemory`):
поле `go` списка сделок живьём 0 у всех сделок и не читается. Комиссия
заявки робота — из его исполнений (`robot_commissions`), у остальных — тариф;
по биржевому номеру заявки брокер живьём отвечает 404, и этот путь убран.

Опрос (`AccountTradesWatch`) устроен как опрос счёта `app.live_feed.FundsWatch`:
задача цикла событий, заход сразу при подключении и дальше по таймеру, пока
связь есть; связь пропала — опрос снят. Слот Qt не ждёт ни одного запроса.
Отказ брокера не повторяется чаще таймера: сессия сама повторяет временные
отказы с паузой (`BrokerSession._with_retries`, 429 в том числе), а цикл
после отказа ждёт следующего захода. Одна и та же жалоба в журнал второй раз
не говорится, восстановление — говорится (правило 13).

⚠️ Чего здесь нет и почему
--------------------------
* **Сверки по `orderNum`.** Номер заявки брокера у нас не хранится нигде:
  в `broker_command` лежит наш ключ (UUID) и имя заявки движка, поток
  статусов приносит `orderNumber`, но исполнитель его не пишет.
* **Надёжного ключа «сделка списка = исполнение робота».** Документация
  брокера связи `tradeNum` (16) и `executionId` (24) не называет. Номер
  из ключа исполнения читается догадкой (`broker.orders.trade_number_of`),
  а для сделок, которые так не сошлись, есть запасная сверка по признакам —
  её цена названа в `split_by_robot`.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Final, Protocol, TypeVar

from broker.account import Holdings, Position
from broker.errors import BrokerError
from broker.orders import (
    MAX_PAGE_SIZE,
    OrderSide,
    TradeRecord,
    TradesPage,
    TradesQuery,
    trade_number_of,
)
from market import MSK, ensure_msk
from market.account_trades import AccountTrade
from market.commands import BrokerCommand, BrokerExecution, CommandAction, CommandSide
from ui.models import DecisionLevel, TradesLoad

__all__ = [
    "ANCHOR_CLEARANCE",
    "FRESH",
    "LOAD_INTERVAL",
    "REREAD",
    "TRADES_FLOOR",
    "AccountTradeBook",
    "AccountTradesWatch",
    "BookCall",
    "Loaded",
    "MarginMemory",
    "PortfolioRead",
    "TradeOwners",
    "account_trade_of",
    "load_account_trades",
    "load_start",
    "robot_commissions",
    "split_by_robot",
]

log = logging.getLogger(__name__)

_T = TypeVar("_T")

#: Раньше этой даты брокер сделок не отдаёт (16, сайт 25.12.2026).
TRADES_FLOOR: Final[datetime] = datetime(2026, 1, 26, tzinfo=MSK)

#: Как часто перечитывать список, пока связь есть. Не торговое число:
#: от него зависит только, как скоро чужая сделка появится в «Сделках».
#: Заход без новых сделок — портфель и одна страница списка. При лимите
#: брокера 10 в секунду это ничто.
LOAD_INTERVAL: Final[timedelta] = timedelta(minutes=1)

#: Насколько раньше последней сохранённой сделки начинать следующий заход.
#: Повтор той же сделки второй строки не даёт (ключ `tradeNum`), а сделка,
#: которую список показал позже соседки по времени, не теряется. Свежая
#: сделка, записанная без ГО, получает его следующим заходом (`FRESH`).
REREAD: Final[timedelta] = timedelta(minutes=10)

#: Насколько свежими должны быть сделка и ГО на контракт, чтобы ГО встало
#: в сделку: сделка не старше этого к моменту записи, ГО прочитано не раньше.
#: Не торговое число: от него зависит только, у каких сделок в «Сделках» ГО,
#: а у каких «—». Сделка, пришедшая с опозданием (программа была выключена,
#: догрузка за прошлые дни), сегодняшнего ГО не получает.
FRESH: Final[timedelta] = timedelta(minutes=10)

#: Сколько последних сделок отдаёт список (16, сайт 25.12.2026). Столько
#: и больше за период — значит, более ранние брокер мог отрезать.
BROKER_LIST_CAP: Final[int] = 1000

#: Порядок строк: по времени сделки. Новые сделки дописываются в конец,
#: и уже прочитанные страницы под ними не сдвигаются.
_SORT: Final[tuple[str, ...]] = ("tradeDateTime,asc",)

#: Предел страниц одного захода. При 1000 последних сделках и 100 на странице
#: их не больше десяти; больше — брокер ведёт себя не так, как написано.
_MAX_PAGES: Final[int] = 20

#: Запасная сверка по признакам: насколько время сделки в списке вправе
#: отличаться от времени исполнения в потоке. Время исполнения без времени
#: биржи — время соседнего исполнения или часы программы
#: (`LiveExecutor._exec_at`), секунды, а не минуты.
LIKENESS_WINDOW: Final[timedelta] = timedelta(seconds=60)

#: Насколько далеко от любой сделки счёта должно быть чтение портфеля, чтобы
#: стать позицией до первой сделки (`AccountTradesWatch._anchor`). Время
#: чтения — часы ПК, время сделки — биржи: часы Windows расходятся с биржей
#: на секунды, и сделку в эти секунды по времени не отнести ни к «до чтения»,
#: ни к «после». Не торговое число: от него зависит только, как часто
#: обновляется позиция до первой сделки. Заход раз в минуту, поэтому после
#: сделки отвергается не больше двух чтений, а прежнее остаётся верным.
#: Расхождение часов больше этого не ловится.
ANCHOR_CLEARANCE: Final[timedelta] = timedelta(seconds=60)

#: Сколько ждать снятую задачу при закрытии — как у прочих опросов `app/`.
_CLOSE_WAIT: Final[float] = 5.0


def _now_msk() -> datetime:
    """Сейчас по Москве — момент удачного захода для строки в окне."""
    return datetime.now(tz=MSK)


_SIDES: Final[Mapping[OrderSide, CommandSide]] = {
    OrderSide.BUY: CommandSide.BUY,
    OrderSide.SELL: CommandSide.SELL,
}

#: Обязательные поля строки списка и как назвать их пропуск человеку.
_REQUIRED: Final[tuple[tuple[str, str], ...]] = (
    ("trade_num", "номера сделки"),
    ("ticker", "тикера"),
    ("side", "стороны"),
    ("traded_at", "времени"),
    ("price", "цены"),
    ("quantity", "количества"),
)


# ------------------------------------------------------------------ загрузка


def account_trade_of(record: TradeRecord, account: str) -> AccountTrade | str:
    """Строка списка → сделка счёта. Не хватает поля или оно негодно — причина словами.

    ГО здесь пусто: его ставит опрос по `MarginMemory`, а не список сделок.
    """
    missing = [word for name, word in _REQUIRED if getattr(record, name) is None]
    number = "без номера" if record.trade_num is None else str(record.trade_num)
    if missing:
        return f"сделка {number}: нет {', '.join(missing)}"
    assert record.trade_num is not None and record.ticker is not None
    assert record.side is not None and record.traded_at is not None
    assert record.price is not None and record.quantity is not None
    try:
        return AccountTrade(
            trade_num=record.trade_num,
            order_num=record.order_num,
            ticker=record.ticker,
            side=_SIDES[record.side],
            volume=record.quantity,
            price=record.price,
            at=record.traded_at,
            account=account,
            class_code=record.class_code,
        )
    except ValueError as error:
        return str(error)


@dataclass(frozen=True, slots=True)
class Loaded:
    """Что дал один заход по страницам списка.

    :param skipped: причины пропущенных строк, по одной на строку.
    :param total: `totalRecords` брокера; `None` — не назван.
    :param unfinished: страниц больше предела `_MAX_PAGES`, хвост не дочитан.
    """

    trades: tuple[AccountTrade, ...]
    skipped: tuple[str, ...]
    total: int | None
    unfinished: bool = False


async def load_account_trades(
    search: Callable[[TradesQuery], Awaitable[TradesPage]],
    *,
    account: str,
    since: datetime,
    size: int = MAX_PAGE_SIZE,
) -> Loaded:
    """Все сделки счёта от `since`, по страницам, до `totalPages`.

    `totalPages` не назван — читать, пока страница полная. Отказ брокера
    на любой странице уходит наружу целиком: половина списка, записанная
    как весь, сдвинула бы `since` следующего захода мимо недочитанного.
    """
    trades: list[AccountTrade] = []
    skipped: list[str] = []
    total: int | None = None
    page = 0
    while True:
        got = await search(TradesQuery(start=since, page=page, size=size, sort=_SORT))
        for record in got.records:
            made = account_trade_of(record, account)
            if isinstance(made, str):
                skipped.append(made)
                continue
            trades.append(made)
        total = got.total_records if got.total_records is not None else total
        page += 1
        if got.total_pages is None:
            done = len(got.records) < size
        else:
            done = page >= got.total_pages
        if done or not got.records or page >= _MAX_PAGES:
            return Loaded(
                tuple(trades), tuple(skipped), total, unfinished=not done and bool(got.records)
            )


def load_start(latest: datetime | None, first_live: datetime | None) -> datetime:
    """С какого момента спрашивать список.

    Есть сохранённая сделка счёта — от неё с запасом `REREAD`. Нет —
    с начала дня (МСК) первого боевого прогона: чужая сделка утром того дня,
    до включения робота, тоже сделка этого дня (0076 п. 4). Боевого прогона
    на этой машине нет — всё, что отдаёт брокер (`TRADES_FLOOR`): робот
    может торговать этим счётом с другого компьютера, и тогда реальные
    сделки здесь видны только из списка брокера (так у владельца счёта
    25.12.2026: робот торгует у заказчика). Не раньше `TRADES_FLOOR`.
    """
    if latest is not None:
        start = latest - REREAD
    elif first_live is not None:
        start = ensure_msk(first_live).replace(hour=0, minute=0, second=0, microsecond=0)
    else:
        start = TRADES_FLOOR
    return max(start, TRADES_FLOOR)


# ------------------------------------------------------------ чья сделка


@dataclass(frozen=True, slots=True)
class TradeOwners:
    """Сделки счёта, разделённые на сделки робота и «С биржи».

    :param robot: сделки, под которыми нашлось исполнение робота.
    :param foreign: исполнения робота под сделкой нет — сделка не робота.
    :param by_likeness: номера сделок робота, сверенных **по признакам**, а не
        по номеру из ключа исполнения. Все сделки робота здесь — догадка
        `trade_number_of` неверна; пусто при сделках робота — верна.
    :param fills: номер сделки робота → исполнение робота, с которым она
        сошлась, — отсюда настоящая комиссия (`robot_commissions`).
    """

    robot: tuple[AccountTrade, ...]
    foreign: tuple[AccountTrade, ...]
    by_likeness: tuple[int, ...] = ()
    fills: Mapping[int, BrokerExecution] = field(default_factory=dict)


def split_by_robot(
    trades: Sequence[AccountTrade],
    executions: Sequence[BrokerExecution],
    commands: Mapping[str, BrokerCommand],
) -> TradeOwners:
    """Какие сделки счёта сделал робот. Каждое исполнение робота — не больше одной сделки.

    Исполнение робота — то, у которого в журнале есть команда создания
    (`commands` по `client_order_id`). Исполнения без команды — сделки
    не робота, которые поток статусов увидел за время боя
    (`LiveExecutor._foreign`), и сделку счёта они **не** делают роботовой.

    Сверка в два прохода — цепочка, а не выбор:

    1. **По номеру**: `tradeNum` сделки равен номеру из `executionId`
       (`trade_number_of`), счёт и тикер — как у команды. Догадка, см. там.
    2. **По признакам** — для исполнений, не сошедшихся по номеру: тот же
       счёт, тикер, сторона и объём, время в пределах `LIKENESS_WINDOW`;
       из нескольких — ближайшая по цене, потом по времени.

    Цена второго прохода, если догадка о номере неверна: сделка «С биржи»
    тем же счётом, тикером, стороной и объёмом в ту же минуту, что сделка
    робота, может взять ярлык «Этот робот», а сделка робота — «С биржи»;
    число сделок робота при этом верно. Исполнение, которого поток не
    принёс (обрыв в момент сделки), роботовой сделку не сделает: она
    останется «С биржи». Одно исполнение потока на несколько сделок биржи
    (объём не сойдётся) — тоже «С биржи» у каждой из них.
    """
    fills = sorted(
        (
            (execution, command)
            for execution in executions
            if (command := commands.get(execution.client_order_id)) is not None
            and command.action is CommandAction.CREATE
            and command.side is not None
        ),
        key=lambda fill: fill[0].at,
    )
    free = {trade.trade_num: trade for trade in trades}
    mine: dict[int, BrokerExecution] = {}
    unmatched: list[tuple[BrokerExecution, BrokerCommand]] = []
    for execution, command in fills:
        number = trade_number_of(execution.execution_id)
        trade = None if number is None else free.get(number)
        if trade is not None and _same_place(trade, command):
            mine[free.pop(trade.trade_num).trade_num] = execution
        else:
            unmatched.append((execution, command))
    likeness: list[int] = []
    for execution, command in unmatched:
        candidates = [trade for trade in free.values() if _alike(trade, execution, command)]
        if not candidates:
            continue
        best = min(
            candidates,
            key=lambda trade: (abs(trade.price - execution.price), abs(trade.at - execution.at)),
        )
        mine[free.pop(best.trade_num).trade_num] = execution
        likeness.append(best.trade_num)
    return TradeOwners(
        robot=tuple(trade for trade in trades if trade.trade_num in mine),
        foreign=tuple(trade for trade in trades if trade.trade_num not in mine),
        by_likeness=tuple(likeness),
        fills=mine,
    )


def robot_commissions(trades: Sequence[AccountTrade], owners: TradeOwners) -> dict[int, float]:
    """Номер заявки → настоящая комиссия: сумма комиссий исполнений робота под её сделками.

    Ответ владельца счёта 26.12.2026: «робот — факт, остальные — тариф».
    Комиссию приносит поток статусов в исполнении робота (`broker_execution`);
    другого источника настоящей комиссии у программы нет — статус заявки
    по биржевому номеру живьём 404.

    Заявка здесь, только если **каждая** её сделка сошлась с исполнением
    робота и у каждого такого исполнения комиссия есть. Иначе заявки нет,
    и показ ставит тариф с «≈»: часть комиссии под видом всей хуже тарифа
    с пометкой.
    """
    by_order: dict[int, list[AccountTrade]] = {}
    for trade in trades:
        if trade.order_num is not None:
            by_order.setdefault(trade.order_num, []).append(trade)
    found: dict[int, float] = {}
    for number, parts in by_order.items():
        charges = [
            None if (fill := owners.fills.get(part.trade_num)) is None else fill.commission
            for part in parts
        ]
        known = [charge for charge in charges if charge is not None and charge >= 0]
        if len(known) == len(charges):
            found[number] = float(sum(known))
    return found


def _same_place(trade: AccountTrade, command: BrokerCommand) -> bool:
    """Тот же счёт и тот же инструмент: номер сделки не переводит сделку на чужой счёт."""
    return trade.account == command.account and trade.ticker == command.symbol


def _alike(trade: AccountTrade, execution: BrokerExecution, command: BrokerCommand) -> bool:
    """Сделка похожа на исполнение робота: место, сторона, объём и время."""
    return (
        _same_place(trade, command)
        and trade.side is command.side
        and trade.volume == execution.volume
        and abs(trade.at - execution.at) <= LIKENESS_WINDOW
    )


# ------------------------------------------------------------ ГО сделки


class MarginMemory:
    """ГО брокера на контракт по позициям портфеля: счёт и тикер → рубли и когда прочитано.

    Брокер отдаёт ГО только позиции целиком (`lockedForFutures`); на контракт —
    делением на количество, как `broker.account.AccountSnapshot.margin_per_contract`
    (в логе — «ГО под контракт … — брокер, по открытой позиции»). Позиция
    закрылась — остаётся последнее число, прочитанное при открытой, и годится,
    пока ему не больше `FRESH`: так сделка, закрывшая позицию целиком, получает
    ГО, под которым позиция стояла. Биржевое ГО с надбавкой (`broker.margin`,
    оценка) сюда не идёт: в колонке «ГО» только число брокера. Тикер, позиции
    по которому не было, ГО не получает — серебро без позиции тоже.
    """

    def __init__(self) -> None:
        self._seen: dict[tuple[str, str], tuple[float, datetime]] = {}

    def saw(self, account: str | None, at: datetime, positions: Iterable[Position]) -> None:
        """Запомнить ГО на контракт открытых позиций портфеля, прочитанного в `at`."""
        if not account:
            return
        for position in positions:
            locked = position.locked_for_futures
            if not position.open or locked is None or locked <= 0:
                continue
            key = (account, position.ticker.strip().upper())
            self._seen[key] = (locked / abs(position.quantity), at)

    def margin_of(self, trade: AccountTrade, now: datetime) -> float | None:
        """ГО сделки: на контракт × объём. `None` — тикера не видели, ГО или сделка не свежие."""
        seen = self._seen.get((trade.account, trade.ticker.strip().upper()))
        if seen is None:
            return None
        per_contract, at = seen
        if not timedelta(0) <= now - at <= FRESH or now - trade.at > FRESH:
            return None
        return per_contract * trade.volume


# ------------------------------------------------------------------- опрос


@dataclass(frozen=True, slots=True)
class PortfolioRead:
    """Одно чтение портфеля опросом: номер договора, когда прочитан, позиции.

    :param account: номер договора; `None` — брокер его не назвал.
    :param at: момент чтения по часам ПК — не биржи (`ANCHOR_CLEARANCE`).
    :param holdings: позиции того же ответа.
    """

    account: str | None
    at: datetime
    holdings: Holdings


class AccountTradeBook(Protocol):
    """Что опросу нужно от хранилища (`market.storage.CandleStore`, 0076 п. 5)."""

    def record_account_trades(self, trades: Sequence[AccountTrade]) -> int:
        """Записать сделки; повтор `tradeNum` не пишется. Возврат — сколько новых."""
        ...

    def latest_account_trade_at(self, account: str) -> datetime | None:
        """Время последней сохранённой сделки счёта; `None` — ни одной."""
        ...

    def first_live_at(self) -> datetime | None:
        """Начало первого боевого прогона; `None` — робот в бою не торговал."""
        ...


class BookCall(Protocol):
    """Работа над хранилищем в его потоке (`market.MarketWorker.call`)."""

    def __call__(self, work: Callable[[AccountTradeBook], _T], /) -> Awaitable[_T]:
        """Выполнить `work` и вернуть её результат."""
        ...


#: Событие строк журнала этого опроса.
_EVENT: Final[str] = "Сделки счёта"


class AccountTradesWatch:
    """Загрузка сделок счёта: сразу при подключении и каждые `LOAD_INTERVAL`.

    Живёт, пока брокер отвечает: включает и снимает его звено связи
    (`app.live_feed.LiveLink._show_connection`) — на первом снимке потока
    и на ответе расписания «биржа закрыта», а не только на первом снимке,
    как опрос счёта (26.12.2026).

    Заход: номер договора из портфеля → откуда грузить (`load_start`)
    → страницы списка → номер договора ещё раз → запись → позиция до первой
    сделки (`tell_anchor_to`). Второй вопрос о договоре — не лишний: токен
    в файле меняют на ходу (`D-175`), и сделки другого счёта, записанные под
    этим, стали бы «С биржи» навсегда. Задаётся, только если есть что записать.

    Что говорится в журнал решений (правило 13): отказ — один раз на текст,
    восстановление — один раз; пропущенные строки списка; упор в предел
    брокера в 1000 сделок. Обычный заход — только строкой лога, и только
    если что-то пришло.
    """

    def __init__(
        self,
        *,
        search: Callable[[TradesQuery], Awaitable[TradesPage]],
        account_of: Callable[[], Awaitable[PortfolioRead | None]],
        books: BookCall,
        say: Callable[[str, str, DecisionLevel], None],
        every: timedelta = LOAD_INTERVAL,
    ) -> None:
        self._search = search
        self._account_of = account_of
        self._books = books
        self._say = say
        self._every = every.total_seconds()
        self._task: asyncio.Task[None] | None = None
        #: Последний сказанный текст по теме: «отказ», «пропуски», «предел».
        #: Тот же текст второй раз не говорится — заход идёт раз в минуту.
        self._told: dict[str, str] = {}
        #: Загружаются ли сделки — для строки под «Сделками» (`tell_state_to`).
        self._state = TradesLoad()
        self._heard: Callable[[TradesLoad], None] | None = None
        self._clock: Callable[[], datetime] = _now_msk
        #: ГО на контракт по портфелю (`price_with`); пустая — ГО у сделок нет.
        self._margins = MarginMemory()
        #: Кому сказать, что заход записал новое (`tell_news_to`); `None` — некому.
        self._news: Callable[[], None] | None = None
        #: Кому отдать портфель как позицию до первой сделки (`tell_anchor_to`).
        self._anchor_to: Callable[[datetime, Holdings], None] | None = None

    def price_with(self, margins: MarginMemory) -> None:
        """Брать ГО свежих сделок из `margins` — её кормит чтение портфеля звена связи.

        Отдельным вызовом, как `tell_state_to`: зовёт звено связи при сборке.
        """
        self._margins = margins

    @property
    def state(self) -> TradesLoad:
        """Последнее состояние: когда заход удался или почему нет, есть ли связь."""
        return self._state

    def tell_state_to(
        self,
        heard: Callable[[TradesLoad], None],
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        """Отдавать `heard` каждое новое состояние — строка в окне (правило 13).

        Зовёт звено связи при сборке; получатель — порт. Отдельным вызовом,
        а не доводом конструктора, — шестой довод ловит `PLR0913`.
        `clock` — подставные часы проверки; по умолчанию — сейчас по Москве.
        """
        self._heard = heard
        if clock is not None:
            self._clock = clock
        heard(self._state)

    def tell_news_to(self, news: Callable[[], None]) -> None:
        """Звать `news`, когда заход записал в базу новые сделки.

        Строки «С биржи» и итог «Сделки на бирже» собирает проход порта, а не
        этот опрос, и пока биржа закрыта, прохода нет до открытия торгов
        (26.12.2026). Зовёт звено связи при сборке. Заход без нового не зовёт:
        стык с последней сохранённой сделкой перечитывается каждую минуту,
        и это не новость.
        """
        self._news = news

    def tell_anchor_to(self, anchor: Callable[[datetime, Holdings], None]) -> None:
        """Отдавать `anchor` портфель, от которого считать позицию до первой сделки (F-004).

        Зовёт звено связи при сборке; получатель — порт (`account_holdings`).
        Отдаётся не каждое чтение, а только то, которому можно верить (`_anchor`):
        иначе у порта остаётся прежнее.
        """
        self._anchor_to = anchor

    def _change(self, state: TradesLoad) -> None:
        """Запомнить и отдать состояние, если оно другое."""
        if state == self._state:
            return
        self._state = state
        if self._heard is not None:
            self._heard(state)

    def _offline(self) -> None:
        """Опрос снят — связи нет: строка «по сохранённым», время удачи помнится."""
        self._change(replace(self._state, online=False))

    def start(self) -> None:
        """Начать опрос. На работающем ничего не делает."""
        if self._task is not None and not self._task.done():
            return
        self._task = asyncio.ensure_future(self._ride())

    def request_stop(self) -> None:
        """Снять опрос. Возврат немедленный: зовётся из слота окна."""
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
        self._offline()

    async def aclose(self) -> None:
        """Снять опрос и дождаться задачи."""
        self._offline()
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.wait({task}, timeout=_CLOSE_WAIT)

    async def _ride(self) -> None:
        """Заход сразу, потом каждые `every`. Отказ паузу не удваивает и цикл не рвёт."""
        while True:
            await self.load_once()
            await asyncio.sleep(self._every)

    async def load_once(self) -> int | None:
        """Один заход. Возврат — сколько новых сделок легло; `None` — не загружено.

        Наружу не бросает ничего, кроме снятия: отказ — строкой журнала.
        """
        try:
            return await self._load()
        except asyncio.CancelledError:
            raise
        except BrokerError as failure:
            self._complain(failure.human)
        except Exception as error:  # трассировка уходит в log.exception
            log.exception("сделки счёта не загружены", extra={"panel": False})
            self._complain(f"ошибка программы: {type(error).__name__}")
        return None

    async def _load(self) -> int | None:
        first = await self._account_of()
        account = first.account if first is not None else None
        if first is None or not account:
            self._complain("брокер не назвал номер договора в портфеле — чьи это сделки, не понять")
            return None
        latest, first_live = await self._books(
            lambda book: (book.latest_account_trade_at(account), book.first_live_at())
        )
        since = load_start(latest, first_live)
        loaded = await load_account_trades(self._search, account=account, since=since)
        fresh = priced = 0
        if loaded.trades:
            read_again = await self._account_of()
            again = read_again.account if read_again is not None else None
            if again != account:
                self._complain(
                    f"портфель прочитан по договору {again or '(не назван)'}, а сделки "
                    f"спрашивались по договору {account}: похоже, токен заменён на ходу. "
                    "Сделки не записаны"
                )
                return None
            # ГО — после второго чтения портфеля: оно и есть «на момент записи».
            now = self._clock()
            trades = tuple(
                replace(one, go=self._margins.margin_of(one, now)) for one in loaded.trades
            )
            fresh = await self._books(lambda book: book.record_account_trades(trades))
            priced = sum(1 for one in trades if one.go is not None)
        self._anchor(first, loaded)
        self._settled()
        self._report(loaded, fresh, account, priced)
        if self._news is not None and fresh:
            self._news()
        return fresh

    def _anchor(self, read: PortfolioRead, loaded: Loaded) -> None:
        """Портфель первого чтения захода — позицией до первой сделки, если ему можно верить.

        Позиция до первой сделки — портфель на `read.at` минус сделки до него
        (`app.beside_trades.Anchor`). Чтение берётся **до** списка: всё, что
        вошло в портфель, в списке уже есть и записано в базу раньше, чем порт
        получит портфель. Второе чтение захода сюда не идёт: сделка, прошедшая
        между списком и им, в портфеле уже есть, а в базе ещё нет, и позиция
        до первой сделки сдвинулась бы на её объём.

        Не отдаётся, и у порта остаётся прежнее:

        * список не дочитан (`Loaded.unfinished`) — сделок рядом с чтением
          может не быть в списке, проверить нечем;
        * рядом с чтением, ближе `ANCHOR_CLEARANCE`, есть сделка счёта любого
          тикера — по часам ПК и биржи не понять, вошла ли она в портфель.
          Иначе при часах, отстающих на 20 с, покупка 8 вошла бы в портфель,
          но не вычлась бы, и под «Сделками» стояло бы «позиция сейчас Лонг 16»
          вместо 8 с удвоенными результатами закрытий.

        Прежнего нет — строки помечены «итог примерный» (`TradeRow.guessed`).
        """
        if self._anchor_to is None or loaded.unfinished:
            return
        if any(abs(trade.at - read.at) <= ANCHOR_CLEARANCE for trade in loaded.trades):
            return
        self._anchor_to(read.at, read.holdings)

    def _report(self, loaded: Loaded, fresh: int, account: str, priced: int) -> None:
        """Пропуски и предел брокера — в журнал; итог захода — в лог, если что-то пришло."""
        if loaded.skipped:
            shown = "; ".join(loaded.skipped[:3])
            more = len(loaded.skipped) - 3
            tail = f" и ещё {more}" if more > 0 else ""
            self._once(
                "skipped",
                f"В списке сделок брокера {len(loaded.skipped)} строк(и) не прочитать, "
                f"они пропущены и в «Сделки» не попадут: {shown}{tail}.",
            )
        else:
            self._told.pop("skipped", None)
        if loaded.total is not None and loaded.total >= BROKER_LIST_CAP:
            self._once(
                "cap",
                f"Брокер отдаёт не более {BROKER_LIST_CAP} последних сделок счёта, а за "
                "загружаемый период их не меньше: более ранние сделки могли не прийти.",
            )
        if loaded.trades or loaded.skipped or loaded.unfinished:
            log.info(
                "сделки счёта %s: получено %d, новых %d, с ГО %d, пропущено %d%s",
                account, len(loaded.trades), fresh, priced, len(loaded.skipped),
                ", хвост — следующим заходом" if loaded.unfinished else "",
            )

    def _complain(self, why: str) -> None:
        self._change(replace(self._state, online=True, refusal=why))
        self._once(
            "failure",
            f"Список сделок счёта у брокера не загружен: {why.rstrip('. ')}. "
            "Программа попробует снова сама, пока есть связь.",
        )

    def _settled(self) -> None:
        """Заход удался. Была жалоба — сказать, что снова загружается."""
        self._change(TradesLoad(online=True, at=self._clock()))
        if self._told.pop("failure", None) is not None:
            self._say(
                _EVENT, "Список сделок счёта у брокера снова загружается.", DecisionLevel.INFO
            )

    def _once(self, topic: str, text: str) -> None:
        """Сказать предупреждение, если по этой теме сказано другое или ничего."""
        if self._told.get(topic) == text:
            return
        self._told[topic] = text
        self._say(_EVENT, text, DecisionLevel.WARNING)
