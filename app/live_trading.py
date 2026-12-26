"""Боевая сторона пары движков: исполнитель «факта», собранный после сверки.

Э4, шаг 2, под-шаг 2в (`.docs/plans/E4-live-orders.md` §7, §12; решение 0066).
Порт и живой ход брокера не знают (`app/fact.py`, шапка): исполнитель приходит
к ним параметром, и собирается он **здесь** — только по явной команде
«Включить бой» (`HistoryPort.set_live`), а не при запуске и не при связи.

Что делает сборка, по порядку
-----------------------------
1. **Права** — токен перечитывается из файла (`D-175`): на токене для чтения
   бой недоступен, причина словами (`ReadOnlyToken.human`).
2. **Счёт** — номер договора из портфеля: под ним пишется каждая команда
   журнала и считается день (в `userdata/` бывает два токена на два счёта).
3. **Позиция у брокера** — свежим запросом, **до** разбора журнала, и делится
   на робота и не робота (решение 0073, `app/ownership.py`): позиция робота —
   по журналу команд. Часть не робота исполнитель дальше вычитает из каждого
   чтения; робот её не ведёт и не закрывает. Позиция робота не ноль —
   **подхватывается** (решение 0070, `_adopt`): цена входа — средняя брокера
   (или робота по журналу, если у брокера есть и не робота), тейк движок
   поставит по настройкам от неё. Живая заявка робота прошлого включения при
   позиции — это, возможно, её тейк: снимать его нельзя (`/risk` 2в, БЛОК 1),
   ставить второй — тоже, поэтому тогда бой не включается, и ни одной команды
   брокеру. Живые заявки не робота — словами, не трогая. Не разобрать, какая
   часть робота, — отказ с `FactRefused.unsplit`.
4. **Журнал** — поток статусов открыт; незакрытые команды прошлых
   запусков разобраны по ключу у брокера (0017: живые сняты, исполненные
   и снятые закрыты в журнале), каждое снятие — фразой. Судьба хоть одной
   не выяснена, команда осталась незакрытой или позиция после разбора не
   ноль — **бой не включается** (0066).
5. **День** — из таблицы исполнений счёта (Р7): перезапуск в день с тейком
   не снимает «стоп после тейка». Не прочитался — бой не включается.

Сверка после обрыва потока статусов — `LiveDesk.relinked`: тем же
`app/reconcile.py`, позиция робота против брокера; расхождение — остановка
без единой команды брокеру (0073, было «закрыть всё» 0020). Зовёт её порт
внутри прохода, до свечей, — то есть до первой заявки после связи.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sqlite3
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from app.fact import FactPosition, FactRefused, FactRequest, day_record, position_words
from app.live_executor import (
    EventsOpener,
    Instrument,
    LiveExecutor,
    StoreBook,
    Wiring,
    hand_words,
)
from app.ownership import AdoptAsk, Split, Unsplit, split_position
from app.reconcile import reconcile
from broker.account import portfolio_account, read_holdings
from broker.errors import BrokerError
from broker.session import PORTFOLIO_PATH, BrokerSession
from broker.tokens import now_utc
from engine import (
    DayRecord,
    Side,
    closes_entries_day,
    in_moscow,
    is_entry_order,
    is_take_order,
)
from market import Candle as MarketCandle
from market import MarketWorker, OrderNames, PriceBand, RobotHolding
from market.commands import CommandAction, StoredCommand

__all__ = ["LiveDesk", "LiveDesks", "Seat"]

log = logging.getLogger(__name__)

#: Хвост каждого отказа: что стало с боем.
_NOT_ON = "Бой не включён: команд брокеру не было, позиция у брокера не тронута."


def _tail(notes: tuple[str, ...]) -> str:
    """Хвост отказа: «команд не было» — только если их правда не было."""
    if not notes:
        return _NOT_ON
    return (
        "Бой не включён. Позиция у брокера не тронута; что сверка сделала с заявками "
        "прошлых запусков — строками «Сверка с брокером»."
    )


def _command_words(row: StoredCommand) -> str:
    """Незакрытая команда журнала словами: что, ключ, в каком состоянии."""
    command = row.command
    return (
        f"{command.order_id} ({command.action.value}, ключ {command.client_order_id}, "
        f"{row.status.value})"
    )


@dataclass(frozen=True, slots=True)
class Seat:
    """Чей счёт и что на нём: сессия брокера, инструмент, номер договора."""

    session: BrokerSession
    ticker: str
    account: str


class LiveDesk:
    """Собранная боевая сторона (`app.fact.FactDesk`). Живёт вместе с ходом пары."""

    def __init__(
        self,
        executor: LiveExecutor,
        *,
        book: StoreBook,
        seat: Seat,
        day: DayRecord | None,
        notes: tuple[str, ...],
    ) -> None:
        self._executor = executor
        #: Куда сказать при закрытии, как делилась позиция (`LiveDesks.remember`,
        #: 0073); `None` — некуда. Ставит сборка, как `adopted`.
        self.remember: Callable[[str, str, int | None, int, str], None] | None = None
        #: Позиция у брокера, подхваченная включением (0070); `None` — включён
        #: при нуле. Ставит сборка (`LiveDesks.open`).
        self.adopted: FactPosition | None = None
        self._book = book
        self._seat = seat
        self._account = seat.account
        self._day = day
        self._notes = notes
        #: Открытий потока, уже сверенных. Рост — связь вернулась (`relinked`).
        self._links = executor.links

    @property
    def executor(self) -> LiveExecutor:
        """Исполнитель «факта»: порту он виден как `engine.OrderExecutor`."""
        return self._executor

    def split_now(self) -> Split | None:
        """Как исполнитель делит позицию у брокера сейчас (0073); `None` — ещё не сверял.

        Робота — по сделкам потока (`robot_held`), не робота — названное
        при включении и сдвинутое чужими сделками (`foreign_held`). Это и есть
        раздел, по которому робот сверяет позицию, — его и показывает строка
        «Счёт у брокера».
        """
        executor = self._executor
        robot, lost = executor.robot_held, executor.split_lost
        if lost:
            return Split(robot or 0, executor.foreign_held, lost_by=lost)
        return None if robot is None else Split(robot, executor.foreign_held)

    @property
    def day(self) -> DayRecord | None:
        """День счёта до запуска (Р7), прочитанный при сборке."""
        return self._day

    @property
    def notes(self) -> tuple[str, ...]:
        """Что сверка при сборке сделала с командами прошлых запусков."""
        return self._notes

    @property
    def halted(self) -> str | None:
        """Почему исполнитель стоит — его словами; `None` — не стоит."""
        return self._executor.halted

    @property
    def flat_by_hand(self) -> bool:
        """Владелец закрыл позицию кнопкой, движок «факта» ещё не принял ноль (0069)."""
        return self._executor.flat_by_hand

    def flat_taken(self) -> None:
        """Движок «факта» принял ноль — исполнитель снова подаёт заявки как обычно."""
        self._executor.flat_taken()

    @property
    def undelivered(self) -> tuple[str, ...]:
        """Имена заявок, чьи сделки у брокера есть, а движку ещё не отданы."""
        return self._executor.undelivered

    async def watch(self) -> None:
        """Записана минутка: сторожа трейлинга (`LiveExecutor.watch`)."""
        await self._executor.watch()

    async def relinked(self, expected: int) -> str | None:
        """Поток статусов переоткрылся с прошлой сверки — сверить до заявок.

        Пока поток закрыт, сверять нечем: заявки и так не подаются
        (`ExecutionRefused`), сверка будет на первом проходе после связи.
        """
        links = self._executor.links
        if links <= self._links or not self._executor.connected:
            return None
        self._reopen_orders()
        result = await reconcile(self._executor, expected)
        if result.halted is None:
            # Сверено — только теперь. Сверка, не дошедшая до конца, повторится
            # на следующем проходе (замечание `/risk` 2в).
            self._links = links
        return result.halted

    def _reopen_orders(self) -> None:
        """Перед сверкой забыть «неверный адрес» у заявок (`/risk` 26.12.2026).

        Пометку ставит и ночной опрос счёта, когда в работы брокера шлюз
        отвечает страницей 404 на статус заявки. Без снятия сверка спросила
        бы статус живого тейка у сессии, а та отказала бы по пометке, **без
        запроса**: «Сверка не закончена» — робот стоит, хотя брокер уже
        отвечает. Снятая пометка даёт сверке настоящий запрос; шлюз всё ещё
        не знает адрес — остановит та же сверка, теми же словами.

        Днём это тоже срабатывает на каждом переоткрытии потока статусов:
        если адрес у брокера действительно неверный — один лишний запрос
        на переоткрытие и та же остановка. Подача не размножается: подача
        на неверный адрес останавливает робота (`_REFUSED_AFTER_RECORD`).
        """
        lifted = self._seat.session.reopen_orders()
        if lifted:
            log.warning(  # мимо ленты: встанет робот — скажет сверка
                "сверка после связи: снята пометка «неверный адрес» с %s",
                ", ".join(lifted), extra={"panel": False},
            )

    async def unclosed(self) -> tuple[str, ...]:
        """Незакрытые команды журнала этого счёта и неотданные сделки — словами (С4)."""
        rows = await self._book.open_commands()
        open_ = tuple(
            _command_words(row) for row in rows if row.command.account == self._account
        )
        given = tuple(
            f"{name} (у брокера, движку ещё не отдана)" for name in self._executor.undelivered
        )
        return open_ + given

    async def aclose(self) -> None:
        """Закрыть поток статусов и дописать журнал. Позиция у брокера остаётся.

        Как позиция у брокера делилась на робота и не робота — в память сборки
        (`LiveDesks.remember`, 0073): «Возобновить» после чужой сделки знает её.
        """
        await self._executor.close()
        if self.remember is not None:
            executor = self._executor
            self.remember(
                self._account, self._seat.ticker, executor.robot_held,
                executor.foreign_held, executor.split_lost,
            )

    async def holding(self) -> tuple[int | None, float | None]:
        """Позиция **робота** у брокера свежим чтением портфеля: со знаком и средняя цена.

        Через сессию, а не исполнитель: зовётся и после `aclose`, когда
        боевая сторона уже закрыта, — окну нужна позиция, которая осталась
        (`/risk` 2в N2). Часть не робота вычитается (0073); если она есть,
        средняя брокера — не цена робота, и цены нет. Раздел потерян чужой
        сделкой (`split_lost`) — `(None, None)`: «не разобрать», а не число
        «брокер минус не робота» (`/review` B-119, 5). Отказ — `BrokerError`.
        """
        if self._executor.split_lost:
            return None, None
        holdings = read_holdings(await self._seat.session.read(PORTFOLIO_PATH))
        mine = holdings.position(self._seat.ticker)  # чужой непрочитанный актив не мешает
        foreign = self._executor.foreign_held
        if mine is None:
            return -foreign, None
        price = mine.average_price if not foreign else None
        return int(mine.quantity) - foreign, price

    async def resting_levels(self) -> tuple[float, ...]:
        """Цены лимитных заявок этого счёта, незакрытых в журнале: что живо у брокера.

        Неподвижный тейк — лимитная у брокера; снятый (сверка, «закрыть всё»)
        или исполненный в журнале закрыт, и уровня у позиции больше нет (N3).
        """
        rows = await self._book.open_commands()
        return tuple(
            row.command.price for row in rows
            if row.command.account == self._account and row.command.price is not None
        )


def _same_account(read: str, trading: str) -> None:
    """Снимок счёта у движков — от того договора, по которому пойдут заявки (Р-9, 9.3).

    Иначе движки считали бы свободные средства и размер счёта по одному договору,
    а заявки уходили бы по другому. Отказ — `FactRefused` словами, до любой команды
    брокеру.
    """
    if not read:
        raise FactRefused(
            "Счёт у брокера ещё не прочитан с подключения: без размера счёта бой "
            f"не включается. {_NOT_ON}"
        )
    if read != trading:
        raise FactRefused(
            f"Состояние счёта прочитано по договору {read}, а заявки пошли бы "
            f"по договору {trading}: размер счёта и свободные средства у робота были бы "
            f"не от того счёта. {_NOT_ON}"
        )


@dataclass(frozen=True, slots=True)
class LiveDesks:
    """Чем порт собирает боевую сторону (`app.fact.FactDesks`). Ставит `app/main.py`.

    :param session: сессия брокера живого потока — **та же**, а не своя:
        вторая сессия меняла бы токен отдельно, и обмен одной сделал бы
        негодным токен другой. `None` — поток ещё не включали.
    :param events: как открыть поток статусов; `None` — поток брокера.
    :param clock: «сейчас» исполнителя — UTC; день считается по МСК.
    """

    session: Callable[[], BrokerSession | None]
    worker: MarketWorker
    class_code: str
    events: EventsOpener | None = None
    clock: Callable[[], datetime] = now_utc
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    #: Поданные «Закрыть позицию»: тикер → до какого момента ждать портфель
    #: и какую позицию он обязан показать (`close_by_hand`, Р1).
    closing: dict[str, tuple[datetime, int]] = field(default_factory=dict, init=False)
    #: Как делилась позиция у брокера в этом запуске программы: (счёт, тикер) →
    #: робота и не робота (0073). Ставят включение, закрытие боевой стороны
    #: и ответ «начать с нуля»; верится, только если у брокера ровно их сумма.
    _known: dict[tuple[str, str], Split] = field(default_factory=dict, init=False)
    #: Часть не робота, при которой подано «Закрыть позицию»: тикер → со знаком.
    #: Пока ждём портфель, второе нажатие сверяется с ней (`close_by_hand`).
    _closing_foreign: dict[str, int] = field(default_factory=dict, init=False)
    #: Собранные и ещё не закрытые боевые стороны: (счёт, тикер) → сторона.
    #: Пока она жива, раздел позиции знает её исполнитель (`known`).
    _open: dict[tuple[str, str], LiveDesk] = field(default_factory=dict, init=False)

    def refusal(self) -> str | None:
        """Бой недоступен без вопроса брокеру: нет связи или токен для чтения."""
        session = self.session()
        if session is None:
            return (
                "Подключения к брокеру нет: бой идёт поверх живого потока котировок, "
                "сначала нажмите «Подключиться»."
            )
        try:
            session.require_trade_rights(reread=True)
        except BrokerError as error:
            return error.human
        return None

    async def open(self, request: FactRequest) -> LiveDesk:
        """Собрать исполнитель «факта» после сверки. Отказ — `FactRefused` словами."""
        refusal = self.refusal()
        if refusal is not None:
            raise FactRefused(f"{refusal} {_NOT_ON}")
        session = self.session()
        assert session is not None, "сессию только что проверил `refusal`"
        account = await self._account(session)
        _same_account(request.funds_account, account)
        executor, book = self._executor(session, account, request)
        await executor.start()
        try:
            notes, adopted = await self._prepare(executor, book, account, request)
            day = await self._day(account, request, notes)
        except BaseException:
            await executor.close()
            raise
        seat = Seat(session, request.ticker, account)
        desk = LiveDesk(executor, book=book, seat=seat, day=day, notes=notes)
        desk.remember = self.remember
        desk.adopted = adopted
        self._open[(account, request.ticker)] = desk
        return desk

    def _executor(
        self, session: BrokerSession, account: str, request: FactRequest
    ) -> tuple[LiveExecutor, StoreBook]:
        """Исполнитель и журнал команд по просьбе порта. Не запущен."""
        book = StoreBook(self.worker, request.session_id)
        worker, ticker = self.worker, request.ticker

        async def minutes(since: datetime) -> Sequence[MarketCandle]:
            return await worker.minutes(ticker, since=since)

        waited = request.limits.band_wait

        async def band() -> PriceBand:
            # Планка биржи — цена каждой FOK и выхода с пределом (0067, Р-4;
            # владелец 10.11.2026): сетевой поток потока данных, одна попытка,
            # не дольше `band_wait` (правка 4.1).
            return await worker.price_band(ticker, timeout=waited)

        wiring = Wiring(
            session, book, minutes, events=self.events, clock=self.clock,
            sleep=self.sleep, on_news=request.on_news, notice=request.notice, band=band,
        )
        instrument = Instrument(
            ticker, self.class_code, request.bar_minutes, account, request.price_step
        )
        return LiveExecutor(wiring, instrument, request.limits), book

    # -- руками владельца (задача владельца 13.11.2026) ------------------------

    async def robot_orders(self, account: str) -> tuple[tuple[str, str], ...]:
        """Заявки робота этого счёта — ключ и слова; незакрытые команды создания журнала.

        Ручных заявок владельца в журнале нет: их программа не подавала,
        и в списке они не появятся. Брокера не спрашивает — только база.
        """
        rows = await self.worker.call(lambda store: store.open_broker_commands())
        return tuple(
            (row.command.client_order_id, hand_words(row)) for row in rows
            if row.command.account == account and row.command.action is CommandAction.CREATE
        )

    async def cancel_by_hand(self, request: FactRequest, key: str, desk: object) -> str:
        """Снять одну заявку робота: исполнителем боя, если он собран, иначе своим.

        :param desk: собранная боевая сторона порта или `None`. Собрана —
            снимает её исполнитель: он ведёт эту заявку; снят тейк чисто —
            робот торгует дальше, иначе стоит (`LiveExecutor.cancel_by_hand`). Не собрана
            (робот стоит, бой выключен) — исполнитель на одну команду.
        :raises FactRefused: снимать нечем — связи, прав, потока статусов нет.
        """
        if isinstance(desk, LiveDesk):
            return await desk.executor.cancel_by_hand(key, stop=True)
        async with self._by_hand(request) as executor:
            return await executor.cancel_by_hand(key, stop=False)

    async def close_by_hand(self, request: FactRequest, desk: object) -> str:
        """Закрыть позицию по инструменту `request.ticker` — как `cancel_by_hand`.

        Подала закрытие — запоминает: пока портфель не покажет ноль, но не
        дольше `fill_wait` из настроек «Бой», второе нажатие отказывает словами
        «закрытие уже подано, ждём портфель» (`/risk` 13.11.2026, Р1). Каждое
        нажатие без боя — новый исполнитель, и помнить это ему нечем.

        Без боя часть не робота (0073) считается заново по журналу команд —
        кроме нажатия, пока ждём портфель: журнал уже знает закрытие, а портфель
        ещё нет, и свежий разбор назвал бы отставший лонг робота позицией
        не робота. Тогда берётся часть не робота первого нажатия.
        """
        ticker, now = request.ticker, self.clock()
        sent = self.closing.get(ticker)
        awaiting = sent[1] if sent is not None and now < sent[0] else None
        if isinstance(desk, LiveDesk):
            text, closed = await desk.executor.close_by_hand(stop=True, awaiting=awaiting)
            foreign = desk.executor.foreign_held
        else:
            async with self._by_hand(request) as executor:
                refused = None
                if awaiting is None:
                    refused = await self._hand_split(executor, ticker)
                else:
                    executor.hold_foreign(self._closing_foreign.get(ticker, 0))
                if refused is not None:
                    text, closed = refused, False
                else:
                    text, closed = await executor.close_by_hand(stop=False, awaiting=awaiting)
                foreign = executor.foreign_held
        if closed:
            self.closing[ticker] = (now + timedelta(seconds=request.limits.fill_wait), 0)
            self._closing_foreign[ticker] = foreign
        elif awaiting is None:
            self.closing.pop(ticker, None)
        return text

    async def _hand_split(self, executor: LiveExecutor, ticker: str) -> str | None:
        """«Закрыть позицию» без боя: отделить позицию не робота (0073). Отказ — словами.

        Исполнитель на одну команду части не робота не знает: она считается
        здесь, тем же разбором, что при включении боя. Не разобрать — закрывать
        нечего доказуемо робота: ни одной команды брокеру.
        """
        untouched = "Заявки робота не тронуты, закрывающая заявка не подана."
        try:
            broker = await executor.broker_position()
            split = await self._split(executor.account, ticker, broker, tail=untouched)
        except BrokerError as error:
            return f"Позицию у брокера прочитать не удалось ({error.human}). {untouched}"
        except FactRefused as refusal:
            return refusal.human
        if isinstance(split, Unsplit):
            return f"{split.human} {untouched} Закройте позицию в приложении брокера."
        executor.hold_foreign(split.foreign)
        return None

    @contextlib.asynccontextmanager
    async def _by_hand(self, request: FactRequest) -> AsyncIterator[LiveExecutor]:
        """Исполнитель на одну команду владельца: поток статусов открыт, после — закрыт.

        Тот же, что у боя, и тем же журналом команд: каждая команда — строкой
        до отправки (С5), исполнение — из потока статусов. Отказ —
        `FactRefused` словами, до любой команды брокеру.
        """
        refusal = self.refusal()
        if refusal is not None:
            raise FactRefused(refusal)
        session = self.session()
        assert session is not None, "сессию только что проверил `refusal`"
        try:
            account = portfolio_account(await session.read(PORTFOLIO_PATH))
        except BrokerError as error:
            raise FactRefused(f"Портфель у брокера не прочитан: {error.human}") from None
        if not account:
            raise FactRefused("Брокер не назвал номер счёта в портфеле.")
        executor, _ = self._executor(session, account, request)
        await executor.start()
        try:
            if not await executor.wait_connected(request.limits.event_wait):
                raise FactRefused(
                    f"Поток статусов заявок не открылся за {request.limits.event_wait:g} с: "
                    "без него программа не узнает, снята заявка или исполнена."
                )
            yield executor
        finally:
            await executor.close()

    async def _account(self, session: BrokerSession) -> str:
        """Номер договора из портфеля. Не назван — бой не включается."""
        try:
            account = portfolio_account(await session.read(PORTFOLIO_PATH))
        except BrokerError as error:
            raise FactRefused(f"Портфель у брокера не прочитан: {error.human} {_NOT_ON}") from None
        if not account:
            raise FactRefused(
                "Брокер не назвал номер счёта в портфеле: без него журнал команд не знает, "
                f"чей это день. {_NOT_ON}"
            )
        return account

    async def _prepare(
        self, executor: LiveExecutor, book: StoreBook, account: str, request: FactRequest
    ) -> tuple[tuple[str, ...], FactPosition | None]:
        """Поток открыт, позиция робота — ноль или подхвачена, журнал разобран.

        Возврат — строки сверки и подхваченная позиция робота (`None` — ноль).

        ⚠️ Позиция читается **первой**, до разбора журнала (`/risk` 2в, БЛОК 1).
        Разбор снимает живые заявки прошлых запусков (0017) — а при позиции
        у брокера живая заявка прошлого запуска это, возможно, её тейк. Поэтому
        позиция не ноль и незакрытая команда робота — отказ до любой команды
        брокеру, и живые заявки не трогаются.

        Позиция у брокера делится на робота и не робота (решение 0073,
        `app.ownership.split_position`): часть не робота исполнитель дальше
        вычитает из каждого чтения, подхватывается только часть робота. Не
        разобрать — отказ с `FactRefused.unsplit`.
        """
        if not await executor.wait_connected(request.limits.event_wait):
            raise FactRefused(
                f"Поток статусов заявок не открылся за {request.limits.event_wait:g} с: "
                f"без него программа не узнает о сделке. {_NOT_ON}"
            )
        ticker = request.ticker
        before = await self._position(executor, (), None)
        split = await self._split(account, ticker, before)
        mine = [row for row in await book.open_commands() if row.command.account == account]
        # «Не разобрать» — первым: отказ «жива заявка робота» при нём оставил
        # бы окну прежнюю позицию робота, которой, может быть, уже нет (З5).
        if isinstance(split, Unsplit):
            # Позиции робота в отказе нет: «не разобрать», а не позиция брокера
            # целиком — иначе окно назвало бы чужую позицию позицией робота
            # (`/review` B-119, 5; та же картина, что 07.12).
            raise FactRefused(f"{split.human} {_NOT_ON}", unsplit=split)
        # Позиция робота — не только «у брокера не ноль»: при нуле у брокера
        # робот может держать лонг 1 против чужого шорта 1 (`/review` B-119, 1),
        # и живая заявка прошлого включения тогда — его тейк.
        holds = before != 0 or (isinstance(split, Split) and split.robot != 0)
        if mine and holds:
            raise FactRefused(
                f"У брокера {position_words(before)} по {ticker}, и жива заявка робота "
                f"прошлого включения ({hand_words(mine[0])}) — возможно, тейк: снимите её "
                f"кнопкой «Снять заявку» и включите бой снова. {_NOT_ON}",
                position=split.robot,
            )
        if split.robot != 0 and split.from_journal:
            ask = AdoptAsk(account, ticker, before, RobotHolding(split.robot, split.price))
            raise FactRefused(f"{ask.human} {_NOT_ON}", adopt=ask)
        executor.hold_foreign(split.foreign)
        head = (split.note,) if split.note else ()
        if split.robot != 0:
            notes, adopted = await self._adopt(executor, request, before, split)
            self._known[(account, ticker)] = split
            return head + notes, adopted
        # Робот включается без позиции: заявку прошлого запуска, снятую не нами,
        # сверка сравнивает с нулём и при совпадении не останавливает (13.11.2026).
        notes = await executor.settle_open_commands(0)
        tail = _tail(notes)
        if executor.unsettled:
            raise FactRefused(
                "Судьбу команды из журнала прошлого запуска выяснить у брокера не удалось — "
                f"состояние счёта неизвестно. {tail}",
                notes=head + notes, position=await self._fresh(executor, notes, 0),
            )
        left = [row for row in await book.open_commands() if row.command.account == account]
        if left:
            raise FactRefused(
                f"В журнале команд незакрытых: {len(left)} — "
                f"{'; '.join(_command_words(row) for row in left)}. Бой включается только "
                f"без незакрытых команд. {tail}",
                notes=head + notes, position=await self._fresh(executor, notes, 0),
            )
        if executor.halted is not None:
            raise FactRefused(
                f"{executor.halted} {tail}",
                notes=head + notes, position=await self._fresh(executor, notes, 0),
            )
        actual = await self._position(executor, notes, None if notes else 0)
        if actual != 0:
            raise FactRefused(
                self._not_flat(actual, request, notes), notes=head + notes, position=actual
            )
        self._known[(account, ticker)] = split
        listed = await self._listed(executor, ticker) if split.foreign else ()
        return head + notes + listed, None

    async def _split(
        self, account: str, ticker: str, broker: int, *, tail: str = _NOT_ON
    ) -> Split | Unsplit:
        """Позиция у брокера → робота и не робота (`app.ownership`). Журнал не прочитан — отказ."""
        try:
            robot = await self.worker.robot_holding(account, ticker, is_entry=is_entry_order)
        except (sqlite3.Error, ValueError, LookupError, RuntimeError, OSError) as error:
            raise FactRefused(
                f"Журнал команд робота не прочитан ({type(error).__name__}): не разобрать, "
                f"какая часть позиции у брокера ({position_words(broker)}) робота. {tail}",
            ) from None
        return split_position(
            broker, robot, self._known.get((account, ticker)), account=account, ticker=ticker
        )

    async def _adopt(
        self, executor: LiveExecutor, request: FactRequest, before: int, split: Split
    ) -> tuple[tuple[str, ...], FactPosition]:
        """Позиция робота у брокера не ноль — взять её под робота (решения 0070, 0073).

        Подхватывается **только часть робота** (`split.robot`): часть не робота
        исполнитель уже вычитает (`hold_foreign`). Отказ — одной строкой,
        до любой команды брокеру (B-101):

        * цены входа нет — тейк считать не от чего. Без части не робота это
          средняя брокера, с ней — средняя робота по журналу команд;
        * позиция поменялась между чтениями.

        Живые заявки не робота — строкой сверки, не трогая (0073): бой из-за
        них не отказывает. Позицию не робота робот не подхватывает, второго
        тейка на неё у него нет.
        """
        ticker, own = request.ticker, split.robot
        try:
            held = read_holdings(
                await self._seat_session().read(PORTFOLIO_PATH)
            ).position(ticker)
            actual = await executor.check_position(own)
        except BrokerError as error:
            raise FactRefused(
                f"Позицию у брокера прочитать не удалось: {error.human} {_NOT_ON}",
                position=own,
            ) from None
        # Портфель без строки тикера — ноль: при нуле у брокера (робот лонг 1,
        # не робота шорт 1) это не «позиция менялась» (`/review` B-119, 1).
        quantity = 0 if held is None else int(held.quantity)
        if actual != own or quantity != before:
            raise FactRefused(
                f"Позиция у брокера менялась во время включения ({position_words(before)} → "
                f"{position_words(actual + split.foreign)}): включите бой снова. {_NOT_ON}",
                position=actual,
            )
        price = held.average_price if held is not None and not split.foreign else split.price
        if price is None or not price > 0:
            raise FactRefused(
                f"У робота {position_words(own)} по {ticker}, а цены входа нет "
                f"({'брокер не назвал среднюю' if not split.foreign else 'в журнале команд'})"
                f" — тейк считать не от чего. {_NOT_ON}",
                position=own,
            )
        if executor.halted is not None:
            raise FactRefused(f"{executor.halted} {_NOT_ON}", position=own)
        adopted = FactPosition(
            side=Side.LONG if own > 0 else Side.SHORT,
            volume=float(abs(own)), entry_price=float(price),
        )
        return await self._listed(executor, ticker), adopted

    @staticmethod
    async def _listed(executor: LiveExecutor, ticker: str) -> tuple[str, ...]:
        """Живые заявки не робота — строкой сверки, только список (0073). Не прочитан — словами."""
        try:
            words = await executor.foreign_listed()
        except BrokerError as error:
            return (
                f"Список заявок у брокера не прочитан ({error.human}): живые заявки не робота "
                f"по {ticker} не проверены. Программа их не снимает в любом случае.",
            )
        return (words,) if words else ()

    def confirm_adoption(self, ask: AdoptAsk) -> str:
        """Ответ «да» на «вести как позицию робота?» (решение 0073, ответ 4).

        Ни одной команды брокеру: запоминается раздел «вся позиция у брокера —
        робота». Следующее включение подхватывает её, если у брокера всё ещё
        ровно она и журнал называет её же (`split_position`, правило 1).
        Помнится до закрытия программы.

        :returns: строка для журнала решений.
        """
        robot = ask.robot.signed
        self._known[(ask.account, ask.ticker)] = Split(robot, ask.broker - robot)
        return (
            f"Владелец: позиция у брокера ({position_words(ask.broker)} по {ask.ticker}) — "
            "робота. Робот подхватит её при следующем включении боя; заявок брокеру не было."
        )

    def start_from_zero(self, unsplit: Unsplit | AdoptAsk) -> str:
        """Ответ владельца «да» на «Позиция у брокера не робота — начать с нуля?» (0073).

        Ни одной команды брокеру: запоминается, что вся позиция у брокера
        (`unsplit.broker`) — не робота. Следующее включение боя начинает робота
        с нуля, если у брокера всё ещё ровно эта позиция; иначе — снова
        разбор (`split_position`). Помнится до закрытия программы.

        :returns: строка для журнала решений.
        """
        self._known[(unsplit.account, unsplit.ticker)] = Split(0, unsplit.broker)
        return (
            f"Владелец: позиция у брокера ({position_words(unsplit.broker)} по "
            f"{unsplit.ticker}) — не робота. Робот начнёт с нуля при следующем включении "
            "боя; заявок брокеру не было."
        )

    def known(self, account: str, ticker: str) -> Split | None:
        """Раздел позиции у брокера, известный в этом запуске (0073); `None` — никакого.

        Для строки «Счёт у брокера»: журнал команд один не знает ни ответа
        «начать с нуля», ни части не робота, сдвинутой потоком, — и после «да»
        строка писала «не разобрать», пока робот не вошёл бы в позицию. Пока
        боевая сторона жива — раздел её исполнителя (`LiveDesk.split_now`),
        иначе — запомненный включением, закрытием или ответом «да». Верить ему
        или нет, решает `split_position`: только если у брокера ровно их сумма.
        """
        desk = self._open.get((account, ticker))
        live = None if desk is None else desk.split_now()
        return live if live is not None else self._known.get((account, ticker))

    def remember(
        self, account: str, ticker: str, robot: int | None, foreign: int, lost_by: str = ""
    ) -> None:
        """Как позиция у брокера делилась, когда боевая сторона закрылась (0073).

        Для «Возобновить» после остановки на чужой сделке при нулевой позиции
        робота: часть не робота исполнитель сдвинул по потоку, журнал команд
        её не знает. `robot` `None` — позиция робота не сверялась, помнить нечего.

        `lost_by` — чужая сделка прошла при позиции робота, и раздел
        неизвестен (`LiveExecutor.split_lost`): он запоминается **неизвестным**,
        а не последним, — иначе «Закрыть позицию» и «Возобновить» делили бы
        позицию по разделу, которого, может быть, уже нет (находки test-expert
        08.12.2026: продажа лонга 1, закрытого руками, — шорт 1 без робота).
        Снимает его только ответ «начать с нуля» (`start_from_zero`).
        """
        self._open.pop((account, ticker), None)
        if lost_by:
            self._known[(account, ticker)] = Split(robot or 0, foreign, lost_by=lost_by)
            return
        if robot is None:
            self._known.pop((account, ticker), None)
            return
        self._known[(account, ticker)] = Split(robot, foreign)

    def _seat_session(self) -> BrokerSession:
        session = self.session()
        assert session is not None, "сессию проверил `refusal` в `open`"
        return session

    @staticmethod
    async def _fresh(executor: LiveExecutor, notes: tuple[str, ...], before: int) -> int | None:
        """Позиция для отказа после разбора журнала — свежая (B-081, `/risk` 2в З5).

        Разбор ничего не делал — первое чтение ещё свежее. Делал (снял, нашёл
        исполненной) — читается заново; не прочиталась — `None`, а не ноль.
        """
        if not notes:
            return before
        try:
            return await executor.broker_position()
        except BrokerError:
            return None

    @staticmethod
    async def _position(
        executor: LiveExecutor, notes: tuple[str, ...], known: int | None
    ) -> int:
        """Позиция у брокера свежим запросом; совпавший ноль — основа книги позиции (К2).

        Не прочиталась — отказ несёт `known`: последнее свежее чтение, если оно
        есть. У первого чтения его нет (`None`); у второго — ноль первого, только
        если разбор журнала ничего не делал: иначе (снята или нашлась исполненной
        заявка прошлого запуска) он уже не свеж (B-081).
        """
        try:
            return await executor.check_position(0)
        except BrokerError as error:
            raise FactRefused(
                f"Позицию у брокера прочитать не удалось: {error.human} {_tail(notes)}",
                notes=notes, position=known,
            ) from None

    @staticmethod
    def _not_flat(actual: int, request: FactRequest, notes: tuple[str, ...]) -> str:
        return (
            f"У брокера {position_words(actual)} по {request.ticker} — появилась во время "
            "сверки журнала. Включите бой снова — программа разберёт, чья она, и при "
            f"позиции робота спросит, вести ли её (решение 0073). {_tail(notes)}"
        )

    async def _day(
        self, account: str, request: FactRequest, notes: tuple[str, ...]
    ) -> DayRecord:
        """День счёта по исполнениям (Р7) — то, что движок держал до перезапуска."""
        today = in_moscow(self.clock()).date()
        try:
            trading = await self.worker.executions_day(
                account, today,
                ruble_per_point={request.ticker: request.ruble_per_point},
                names=OrderNames(
                    is_take=is_take_order, closes_day=closes_entries_day,
                    is_entry=is_entry_order,
                ),
            )
        except (sqlite3.Error, ValueError, LookupError, RuntimeError, OSError) as error:
            raise FactRefused(
                f"День счёта из базы не прочитан ({type(error).__name__}: {error}). Без него "
                "«стоп после тейка» после перезапуска не сработал бы. " + _tail(notes),
                # Позиция у брокера только что прочитана нулём (`_prepare`): окно
                # не должно держать запомненную позицию прошлого боя (B-081).
                notes=notes, position=0,
            ) from None
        return day_record(trading)
