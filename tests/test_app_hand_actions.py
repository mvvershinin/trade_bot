"""Ручные действия владельца из окна: снять заявку робота, закрыть позицию.

Задача владельца 13.11.2026 после первого боевого дня: робот встал с лонгом
и тейком, снять тейк и закрыть позицию из программы было нечем. Сторожа:

* снимаются **только заявки робота** — команды журнала этого счёта; ручная
  заявка владельца у брокера и заявка другого счёта в журнале в список
  не попадают и не снимаются ни кнопкой «Снять заявку», ни «Закрыть позицию»;
* «Закрыть позицию» работает при **остановленном** роботе: боевая сторона
  уже закрыта, а тейк снимается и позиция закрывается;
* строка открытой позиции в таблице «Сделки» есть, пока позиция открыта,
  и исчезает, когда позиция закрылась.

Стенд — `tests/test_app_live_pair.py` (порт, пара, подставной брокер):
своя база и свой `userdata` во временном каталоге, сети нет.
"""

from __future__ import annotations

import json
import pathlib
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta

import httpx
import pytest
import websockets

from app.port import _Floating, _open_row
from broker.session import PORTFOLIO_PATH, BrokerSession
from engine import MSK
from engine import Position as EnginePosition
from engine import Side as EngineSide
from market import CandleStore, MarketWorker
from market.commands import (
    BrokerCommand,
    BrokerExecution,
    CommandAction,
    CommandSide,
    CommandStatus,
)
from market.journal import RunOrigin, SessionRecord
from tests.fake_broker import CANCEL, CREATE, FakeBroker, _unavailable
from tests.test_app_live_pair import (
    _SPIKES,
    DAY,
    ENTRY_SPIKE,
    FIXED_TAKE,
    LIVE_FROM,
    SYMBOL,
    Bench,
    _bench,
    _close,
    _connect,
    _ride,
)
from ui.models import Candle as WindowCandle
from ui.models import RobotOrders, TradeRow
from ui.models import RunOrigin as WindowOrigin

#: Тейк прошлого запуска — в журнале команд этого счёта и живой у брокера.
ROBOT_TAKE = "00000000-0000-4000-8000-00000000a001"
#: Заявка, поданная владельцем в приложении брокера: у брокера есть, в журнале нет.
OWNER_ORDER = "00000000-0000-4000-8000-00000000b001"
#: Заявка другого счёта (второй токен в `userdata/`): в журнале есть, счёт чужой.
OTHER_ACCOUNT_ORDER = "00000000-0000-4000-8000-00000000c001"


@pytest.fixture
def broker(monkeypatch: pytest.MonkeyPatch) -> FakeBroker:
    fake = FakeBroker()
    monkeypatch.setattr(websockets, "connect", fake.connect)
    return fake


def _journal(broker: FakeBroker) -> Callable[[MarketWorker], Awaitable[None]]:
    """Журнал прошлого запуска: тейк робота этого счёта и заявка чужого счёта."""

    async def plant(worker: MarketWorker) -> None:
        def write(base: CandleStore) -> None:
            run = base.open_journal_session(
                SessionRecord(RunOrigin.LIVE, symbol=SYMBOL), now=DAY.replace(hour=8)
            )
            _robot_entry(base, run.id, broker.account)
            for key, account in (
                (ROBOT_TAKE, broker.account), (OTHER_ACCOUNT_ORDER, "OTHER-ACCOUNT"),
            ):
                base.record_broker_command(run.id, BrokerCommand(
                    client_order_id=key, action=CommandAction.CREATE,
                    order_id="take:long:прошлый", symbol=SYMBOL, side=CommandSide.SELL,
                    volume=1, price=251_000.0, account=account,
                ))

        await worker.call(write)

    return plant


#: Ключ входа робота прошлого запуска в журнале команд.
ROBOT_ENTRY = "00000000-0000-4000-8000-00000000e001"


def _robot_entry(base: CandleStore, run_id: int, account: str) -> None:
    """Вход робота прошлого запуска — исполненная команда и её исполнение (0073).

    Лонг 1 у брокера — позиция робота, только если журнал команд это знает:
    иначе он не робота, и «Закрыть позицию» его не закрывает.
    """
    base.record_broker_command(run_id, BrokerCommand(
        client_order_id=ROBOT_ENTRY, action=CommandAction.CREATE,
        order_id="open:long:прошлый", symbol=SYMBOL, side=CommandSide.BUY,
        volume=1, price=250_000.0, account=account,
    ))
    base.set_broker_command_status(ROBOT_ENTRY, CommandStatus.FILLED)
    base.record_broker_execution(BrokerExecution(
        execution_id="E-entry", client_order_id=ROBOT_ENTRY, volume=1, price=250_000.0,
        at=DAY.replace(hour=8, minute=5), commission=None,
    ))


async def _at_the_broker(broker: FakeBroker, key: str, price: float) -> None:
    """Лимитная продажа в книге подделки — тем путём, каким её подал бы кто угодно."""
    async with broker.client() as client:
        await client.post(CREATE[1], json={
            "clientOrderId": key, "side": "2", "orderType": "2", "orderQuantity": 1,
            "ticker": SYMBOL, "classCode": "SPBFUT", "price": price,
        })
    order = broker.order(key)
    assert order is not None and order.live, f"подделка не приняла заявку {key}"


def test_only_robot_orders_are_listed_and_cancelled(
    loop, tmp_path: pathlib.Path, broker: FakeBroker
) -> None:
    """Стережёт: в списке и под снятием — только команды журнала этого счёта.

    Перезапуск после боевого дня: бой выключен, у брокера лонг 1, тейк робота
    прошлого запуска, ручная заявка владельца; в журнале ещё заявка другого
    счёта. «Снять заявку» видит один тейк; просьба снять ручную заявку
    владельца отказывает словами и брокеру не уходит; «Закрыть позицию»
    снимает тейк, закрывает лонг и ручную заявку не трогает.
    """

    async def go() -> tuple[list[RobotOrders], str, str]:
        bench, session = await _bench(
            tmp_path, broker, FIXED_TAKE, before=_journal(broker)
        )
        try:
            await _at_the_broker(broker, ROBOT_TAKE, 251_000.0)
            await _at_the_broker(broker, OWNER_ORDER, 252_000.0)
            broker.foreign_trade("1", 1, 250_000.0, ticker=SYMBOL)
            await _connect(bench, live=False)
            answers: list[RobotOrders] = []
            bench.port.robot_orders_ready.connect(answers.append)
            bench.port.request_robot_orders()
            await bench.port.wait()
            bench.port.cancel_robot_order(OWNER_ORDER)
            await bench.port.wait()
            refused = bench.said("Снятие заявки руками")
            assert broker.keys_sent("cancel") == {}, "снятие чужой заявки ушло брокеру"
            bench.port.close_position()
            await bench.port.wait()
            return answers, refused, bench.said("Закрытие позиции руками")
        finally:
            await _close(bench, session)

    answers, refused, closed = loop.run_until_complete(go())
    assert len(answers) == 1 and not answers[0].trouble, answers
    assert [order.key for order in answers[0].orders] == [ROBOT_TAKE], answers
    assert "нет среди незакрытых заявок робота" in refused, refused
    owner = broker.order(OWNER_ORDER)
    assert owner is not None and owner.live, "ручная заявка владельца снята программой"
    take = broker.order(ROBOT_TAKE)
    assert take is not None and not take.live, f"тейк робота жив у брокера: {closed}"
    assert broker.position(SYMBOL) == 0, closed
    assert "закрыта" in closed, closed


def test_close_position_works_when_the_robot_is_halted(
    loop, tmp_path: pathlib.Path, broker: FakeBroker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Стережёт: «Закрыть позицию» при остановленном роботе снимает тейк и закрывает позицию.

    Бой вошёл в лонг и поставил тейк у брокера; робот остановлен — боевая
    сторона закрыта, исполнителя боя нет. Кнопка обязана сработать всё
    равно: тейк снят, позиция у брокера ноль, итог — строкой журнала.
    """
    monkeypatch.delitem(_SPIKES, ENTRY_SPIKE)

    async def go() -> tuple[str, bool]:
        bench, session = await _bench(tmp_path, broker, FIXED_TAKE)
        try:
            await _connect(bench)
            await _ride(bench, LIVE_FROM + timedelta(minutes=50))
            assert broker.position(SYMBOL) == 1, "бой не вошёл — проверять нечего"
            assert broker.live(), "тейка у брокера нет — проверять нечего"
            bench.port.halt("Проба остановки", "Проба: робот остановлен.")
            await bench.port.wait()
            status = bench.port.live_status()
            assert status.halted and not status.on, "робот не остановлен — проверять нечего"
            bench.port.close_position()
            await bench.port.wait()
            return bench.said("Закрытие позиции руками"), bench.port.live_status().on
        finally:
            await _close(bench, session)

    said, on = loop.run_until_complete(go())
    assert not broker.live(), f"у брокера осталась живая заявка: {said}"
    assert broker.position(SYMBOL) == 0, said
    assert "закрыта" in said, said
    assert not on


def _creates(broker: FakeBroker) -> int:
    """Сколько заявок подано брокеру на создание."""
    return sum(1 for kind, _ in broker.commands if kind == "create")


def _open_rows(rows: tuple[TradeRow, ...]) -> list[TradeRow]:
    return [row for row in rows if row.exit_time is None]


def test_open_position_row_is_shown_and_goes_away_when_the_position_closes(
    loop, tmp_path: pathlib.Path, broker: FakeBroker
) -> None:
    """Стережёт: строка открытой позиции в «Сделках» есть при позиции и пропадает с выходом.

    Ход боя по стенду: после входа в таблице одна строка без выхода — лонг,
    объём и цена входа те же, что у позиции робота, результат плавающий;
    после выхода строки без выхода нет, а сделка — среди закрытых.
    """

    async def go() -> list[tuple[tuple[TradeRow, ...], bool]]:
        bench, session = await _bench(tmp_path, broker, FIXED_TAKE)
        seen: list[tuple[tuple[TradeRow, ...], bool]] = []
        try:
            bench.port.trades_replaced.connect(lambda rows, _summary: seen.append(
                (tuple(rows), bench.port.live_status().position is not None)
            ))
            await _connect(bench)
            await _ride(bench)
            return seen
        finally:
            await _close(bench, session)

    seen = loop.run_until_complete(go())
    holding = [rows for rows, held in seen if held]
    assert holding, "позиция робота ни разу не открылась — проверять нечего"
    for rows in holding:
        open_rows = _open_rows(rows)
        assert len(open_rows) == 1, rows
        row = open_rows[0]
        # B-102: плавающий результат — с комиссией обеих сторон, как у закрытых.
        assert row.exit_price is None and row.commission_rub is not None, row
        assert row.profit_rub is not None and "плавающий" in row.exit_reason, row
        assert "с комиссией" in row.exit_reason, row
    after = [rows for rows, held in seen[seen.index((holding[0], True)):] if not held]
    assert after, "позиция ни разу не закрылась — проверять нечего"
    assert all(not _open_rows(rows) for rows in after), after[-1]
    assert any(rows for rows in after), "после выхода в таблице нет закрытой сделки"


def _journal_only(broker: FakeBroker) -> Callable[[MarketWorker], Awaitable[None]]:
    """Команда робота в журнале со статусом «записана»: ответа на подачу не было."""

    async def plant(worker: MarketWorker) -> None:
        def write(base: CandleStore) -> None:
            run = base.open_journal_session(
                SessionRecord(RunOrigin.LIVE, symbol=SYMBOL), now=DAY.replace(hour=8)
            )
            base.record_broker_command(run.id, BrokerCommand(
                client_order_id=ROBOT_TAKE, action=CommandAction.CREATE,
                order_id="take:long:прошлый", symbol=SYMBOL, side=CommandSide.SELL,
                volume=1, price=251_000.0, account=broker.account,
            ))

        await worker.call(write)

    return plant


def test_a_not_found_order_without_an_answer_keeps_the_position_open(
    loop, tmp_path: pathlib.Path, broker: FakeBroker
) -> None:
    """Стережёт С1 в ручном пути: 404 по ключу у команды без ответа — не «заявки нет».

    Ответа на подачу тейка программа не получила (строка журнала «записана»),
    брокер по ключу его не находит. Это не доказывает, что заявки нет: она
    могла ещё не появиться. «Закрыть позицию» позицию не закрывает и говорит,
    почему (ревью 13.11.2026, находка 2; решение 0069).
    """

    async def go() -> str:
        bench, session = await _bench(
            tmp_path, broker, FIXED_TAKE, before=_journal_only(broker)
        )
        try:
            broker.foreign_trade("1", 1, 250_000.0, ticker=SYMBOL)
            await _connect(bench, live=False)
            bench.port.close_position()
            await bench.port.wait()
            return bench.said("Закрытие позиции руками")
        finally:
            await _close(bench, session)

    said = loop.run_until_complete(go())
    assert broker.position(SYMBOL) == 1, f"позиция закрыта при неподтверждённом снятии: {said}"
    assert "не подтверждено" in said and "Позиция не закрывается" in said, said


def test_a_silent_status_does_not_stop_the_cancel(
    loop, tmp_path: pathlib.Path, broker: FakeBroker
) -> None:
    """Стережёт: брокер не ответил про статус — снятие всё равно уходит, позиция закрыта.

    Подтверждение снятия приходит потоком статусов, а не запросом статуса
    (ревью 13.11.2026, находка 3).
    """

    async def go() -> str:
        bench, session = await _bench(
            tmp_path, broker, FIXED_TAKE, before=_journal(broker)
        )
        try:
            await _at_the_broker(broker, ROBOT_TAKE, 251_000.0)
            broker.foreign_trade("1", 1, 250_000.0, ticker=SYMBOL)
            await _connect(bench, live=False)
            broker.status_answers = [_unavailable] * 3
            bench.port.close_position()
            await bench.port.wait()
            return bench.said("Закрытие позиции руками")
        finally:
            await _close(bench, session)

    said = loop.run_until_complete(go())
    assert any(kind == "cancel" for kind, _ in broker.commands), f"снятие не ушло: {said}"
    take = broker.order(ROBOT_TAKE)
    assert take is not None and not take.live, said
    assert broker.position(SYMBOL) == 0, said


class _StalePortfolio:
    """Портфель, который после `after` честных ответов застывает на первом (`/risk` Р1).

    Отставший портфель живого брокера: сделка прошла, а портфель ещё
    показывает позицию до неё.
    """

    def __init__(self, broker: FakeBroker, *, after: int) -> None:
        self.previous = broker.replace_route(("GET", PORTFOLIO_PATH), self)
        self.after = after
        self.first: object = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.after <= 0 and self.first is not None:
            return httpx.Response(200, json=self.first)
        self.after -= 1
        answer = self.previous(request)
        if self.first is None:
            self.first = json.loads(answer.content)
        return answer


class _FailingPortfolio:
    """Портфель отвечает первые `good` раз, дальше — 503 (`/risk` Р3)."""

    def __init__(self, broker: FakeBroker, good: int) -> None:
        self.previous = broker.replace_route(("GET", PORTFOLIO_PATH), self)
        self.good = good

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.good > 0:
            self.good -= 1
            return self.previous(request)
        return httpx.Response(503, text="Service Unavailable")


async def _restart(tmp_path: pathlib.Path, broker: FakeBroker) -> tuple[Bench, BrokerSession]:
    """Перезапуск после боевого дня: бой выключен, лонг 1 и тейк робота у брокера."""
    bench, session = await _bench(tmp_path, broker, FIXED_TAKE, before=_journal(broker))
    await _at_the_broker(broker, ROBOT_TAKE, 251_000.0)
    broker.foreign_trade("1", 1, 250_000.0, ticker=SYMBOL)
    await _connect(bench, live=False)
    return bench, session


def test_an_unread_position_leaves_the_take_alone(
    loop, tmp_path: pathlib.Path, broker: FakeBroker
) -> None:
    """Стережёт Р3: позиция не прочиталась — тейк не снимается, заявок нет, сказано почему.

    Снять тейк до чтения позиции значило бы при сбое чтения оставить лонг
    без тейка и без закрытия (`/risk` 13.11.2026).
    """

    async def go() -> str:
        bench, session = await _restart(tmp_path, broker)
        try:
            # Первое чтение — номер счёта для исполнителя на одну команду.
            _FailingPortfolio(broker, good=1)
            bench.port.close_position()
            await bench.port.wait()
            return bench.said("Закрытие позиции руками")
        finally:
            await _close(bench, session)

    said = loop.run_until_complete(go())
    assert not any(kind == "cancel" for kind, _ in broker.commands), said
    take = broker.order(ROBOT_TAKE)
    assert take is not None and take.live, f"тейк снят при непрочитанной позиции: {said}"
    assert broker.position(SYMBOL) == 1, said
    assert "прочитать не удалось" in said and "не тронуты" in said, said


def test_a_take_filled_while_cancelling_is_not_sold_again(
    loop, tmp_path: pathlib.Path, broker: FakeBroker
) -> None:
    """Стережёт Р1: тейк исполнился при снятии, портфель отстал — второй продажи нет.

    Позиция по сделкам после исполнения тейка — ноль, а портфель ещё
    показывает лонг 1: закрывающая по нему продала бы второй раз (шорт 1).
    """

    async def go() -> tuple[str, int]:
        bench, session = await _restart(tmp_path, broker)
        try:
            routes: list[Callable[[httpx.Request], httpx.Response]] = []

            def fill_then_cancel(request: httpx.Request) -> httpx.Response:
                order = broker.order(ROBOT_TAKE)
                if order is not None and order.live:
                    broker.execute(ROBOT_TAKE, 1, 251_000.0)
                return routes[0](request)

            routes.append(broker.replace_route(CANCEL, fill_then_cancel))
            # Номер счёта и позиция перед снятием — свежие, дальше портфель застыл.
            _StalePortfolio(broker, after=2)
            sent = _creates(broker)
            bench.port.close_position()
            await bench.port.wait()
            return bench.said("Закрытие позиции руками"), _creates(broker) - sent
        finally:
            await _close(bench, session)

    said, sent = loop.run_until_complete(go())
    assert sent == 0, f"после исполнения тейка подана вторая продажа: {said}"
    assert broker.position(SYMBOL) == 0, said
    assert "закрывающая заявка не подана" in said, said


def test_a_second_close_while_the_portfolio_lags_is_refused_in_words(
    loop, tmp_path: pathlib.Path, broker: FakeBroker
) -> None:
    """Стережёт Р1: пока идёт — кнопки погашены; второе нажатие по отставшему портфелю — отказ.

    Закрывающая ушла и исполнилась, портфель ещё показывает лонг 1. Второе
    «Закрыть позицию» отвечает «закрытие уже подано, ждём портфель» и заявок
    не подаёт.
    """

    async def go() -> tuple[str, str, str, int]:
        bench, session = await _restart(tmp_path, broker)
        try:
            stale = _StalePortfolio(broker, after=10_000)
            bench.port.close_position()
            busy = bench.port.live_status().hand_refused
            await bench.port.wait()
            first = bench.said("Закрытие позиции руками")
            stale.after = 0  # портфель застыл на первом ответе — «лонг 1»
            sent = _creates(broker)
            bench.port.close_position()
            await bench.port.wait()
            second = bench.said("Закрытие позиции руками")[len(first):]
            return busy, first, second, _creates(broker) - sent
        finally:
            await _close(bench, session)

    busy, first, second, sent = loop.run_until_complete(go())
    assert busy, "пока ручное действие идёт, кнопки не погашены"
    assert "закрыта" in first, first
    assert broker.position(SYMBOL) == 0, second
    assert sent == 0, f"второе нажатие подало ещё одну заявку: {second}"
    assert "Закрытие уже подано, ждём портфель" in second, second


def test_close_names_live_orders_that_are_not_the_robots(
    loop, tmp_path: pathlib.Path, broker: FakeBroker
) -> None:
    """Стережёт Р2: живая ручная заявка владельца по инструменту названа в итоге, не снята."""

    async def go() -> str:
        bench, session = await _restart(tmp_path, broker)
        try:
            await _at_the_broker(broker, OWNER_ORDER, 252_000.0)
            bench.port.close_position()
            await bench.port.wait()
            return bench.said("Закрытие позиции руками")
        finally:
            await _close(bench, session)

    said = loop.run_until_complete(go())
    owner = broker.order(OWNER_ORDER)
    assert owner is not None and owner.live, "ручная заявка владельца снята"
    assert "не найденные в журнале робота" in said and "252000" in said, said


def test_open_position_row_is_priced_by_the_forming_candle_with_commission() -> None:
    """Стережёт: плавающий результат открытой позиции — по текущей цене и с комиссией (B-102).

    Бой 16.11.2026, 09:08: шорт от 248 500, текущая ~248 575, а строка стояла
    «+75 ₽» — по закрытию свечи 09:00–09:05 и без комиссии, рядом с закрытыми
    строками с комиссией. Здесь: цена — закрытие растущей свечи, комиссия —
    вход по сделке брокера плюс выход по тарифу; без растущей — закрытие
    последней закрытой свечи.
    """
    entry = datetime(2026, 11, 16, 9, 5, tzinfo=MSK)
    floating = _Floating(
        position=EnginePosition(
            side=EngineSide.SHORT, volume=1.0, entry_price=248_500.0, entry_time=entry
        ),
        ruble_per_point=1.0, origin=WindowOrigin.LIVE, entry_commission=16.52,
        per_side=17.0, symbol="MXZ6", timeframe="5 минут",
        last_open=datetime(2026, 11, 16, 9, 0, tzinfo=MSK), last_close=248_425.0,
        last_closes_at=entry,
    )
    forming = WindowCandle(
        opens_at=entry, open=248_450.0, high=248_600.0, low=248_425.0, close=248_575.0
    )

    [now] = _open_row(floating, forming)
    [closed] = _open_row(floating, None)

    assert now.commission_rub == pytest.approx(33.52), now
    assert now.profit_rub == pytest.approx(-75.0 - 33.52), now
    assert "по текущей" in now.exit_reason and "с комиссией" in now.exit_reason, now
    assert closed.profit_rub == pytest.approx(75.0 - 33.52), closed
    assert now.exit_time is None and now.exit_price is None, now


def test_close_without_live_leaves_a_position_that_is_not_the_robots(
    loop, tmp_path: pathlib.Path, broker: FakeBroker
) -> None:
    """Решение 0073: «Закрыть позицию» без боя не трогает позицию не робота.

    Лонг 1 у брокера открыт мимо программы — журнал команд о нём не знает.
    Кнопка закрывает только позицию робота: её нет, заявок ноль, лонг 1
    остаётся, и итог это говорит.
    """

    async def go() -> tuple[str, int]:
        bench, session = await _bench(tmp_path, broker, FIXED_TAKE)
        try:
            broker.foreign_trade("1", 1, 250_000.0, ticker=SYMBOL)
            await _connect(bench, live=False)
            sent = _creates(broker)
            bench.port.close_position()
            await bench.port.wait()
            return bench.said("Закрытие позиции руками"), _creates(broker) - sent
        finally:
            await _close(bench, session)

    said, sent = loop.run_until_complete(go())
    assert sent == 0, said
    assert broker.position(SYMBOL) == 1, said
    assert "Позиции робота у брокера нет" in said and "не робота (лонг 1)" in said, said


def test_close_without_live_refuses_when_the_robots_part_is_unclear(
    loop, tmp_path: pathlib.Path, broker: FakeBroker
) -> None:
    """Решение 0073: «не разобрать», какая часть робота, — кнопка ничего не трогает.

    По журналу у робота лонг 1 и его тейк у брокера, а у брокера лонг 2:
    второй контракт куплен мимо программы. Тейк не снимается, закрывающей
    нет, итог называет обе позиции.
    """

    async def go() -> tuple[str, int]:
        bench, session = await _restart(tmp_path, broker)
        try:
            broker.foreign_trade("1", 1, 250_100.0, ticker=SYMBOL)
            sent = _creates(broker)
            bench.port.close_position()
            await bench.port.wait()
            return bench.said("Закрытие позиции руками"), _creates(broker) - sent
        finally:
            await _close(bench, session)

    said, sent = loop.run_until_complete(go())
    assert sent == 0, said
    take = broker.order(ROBOT_TAKE)
    assert take is not None and take.live, "тейк робота снят при «не разобрать»"
    assert broker.position(SYMBOL) == 2, said
    assert "лонг 2" in said and "лонг 1" in said and "не подана" in said, said


def test_after_a_trade_not_by_the_robot_the_close_button_sends_nothing_and_names_the_numbers(
    loop, tmp_path: pathlib.Path, broker: FakeBroker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Решение 0073, ответ владельца 3: после сделки не робота «Закрыть позицию» не подаёт ничего.

    Бой вошёл в лонг 1 и поставил тейк; владелец закрыл этот лонг руками
    в приложении брокера (продажа 1 мимо программы). Поток принёс сделку,
    робот встал без заявок, боевая сторона закрылась — и кнопка идёт тем
    путём, которым её нажмёт человек: исполнителем на одну команду.

    Такая сделка могла закрыть позицию робота — здесь именно так. Закрытие
    «брокер минус не робота» продало бы 1, и у брокера появился бы шорт 1
    без робота. Поэтому: ни снятия, ни заявки, позиция у брокера — ноль,
    тейк робота жив, в итоге — числа «у брокера / у робота» и совет закрыть
    в приложении брокера, а не «закрыта».

    test-expert 08.12.2026: сторож этого ответа стоял только на исполнителе
    боя (`close_by_hand` того же исполнителя), а боевая сторона после
    остановки закрывается, и раздел «робот лонг 1 / не робота шорт 1»
    уходит в память сборки (`LiveDesks.remember`). Кнопка делила по нему,
    снимала тейк и продавала 1: у брокера шорт 1, а итог — «закрыта;
    после закрытия позиции нет».
    """
    monkeypatch.delitem(_SPIKES, ENTRY_SPIKE)

    async def go() -> tuple[str, int]:
        bench, session = await _bench(tmp_path, broker, FIXED_TAKE)
        try:
            await _connect(bench)
            await _ride(bench, LIVE_FROM + timedelta(minutes=50))
            assert broker.position(SYMBOL) == 1, "бой не вошёл — проверять нечего"
            assert broker.live(), "тейка у брокера нет — проверять нечего"
            broker.foreign_trade("2", 1, 250_000.0, ticker=SYMBOL)
            await _ride(
                bench, LIVE_FROM + timedelta(minutes=52), since=LIVE_FROM + timedelta(minutes=51)
            )
            assert bench.port.halted, "сделка не робота не остановила бой — проверять нечего"
            commands = len(broker.commands)
            bench.port.close_position()
            await bench.port.wait()
            return bench.said("Закрытие позиции руками"), len(broker.commands) - commands
        finally:
            await _close(bench, session)

    said, moved = loop.run_until_complete(go())
    assert moved == 0, f"кнопка после сделки не робота сняла или подала заявку: {said}"
    assert broker.position(SYMBOL) == 0, f"у брокера после кнопки позиция: {said}"
    assert broker.live(), f"тейк робота снят: {said}"
    assert "закрыта" not in said, said
    assert "не подана" in said and "приложении брокера" in said, said
    assert "лонг 1" in said and "позиции нет" in said, f"числа не названы: {said}"
    assert "продажа 1 по 250000" in said, f"сделка не робота не названа: {said}"


def test_resume_after_a_trade_not_by_the_robot_at_its_position_asks_start_from_zero(
    loop, tmp_path: pathlib.Path, broker: FakeBroker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """0073, находка 2 test-expert 08.12: «Возобновить» после чужой сделки при позиции робота.

    Бой в лонге 1 с тейком; владелец продал руками 2 — лонг робота закрыт,
    открыт шорт 1 не робота. Робот встал; тейк снят кнопкой «Снять заявку».
    «Возобновить» не подхватывает несуществующий лонг 1 по запомненному
    разделу: отказ «не разобрать» и вопрос «начать с нуля?», заявок ноль.
    """
    monkeypatch.delitem(_SPIKES, ENTRY_SPIKE)

    async def go() -> tuple[list[str], int, str]:
        bench, session = await _bench(tmp_path, broker, FIXED_TAKE)
        asked: list[str] = []
        bench.port.zero_asked.connect(asked.append)
        try:
            await _connect(bench)
            await _ride(bench, LIVE_FROM + timedelta(minutes=50))
            assert broker.position(SYMBOL) == 1, "бой не вошёл — проверять нечего"
            [take] = [order.key for order in broker.orders if order.live]
            broker.foreign_trade("2", 2, 250_000.0, ticker=SYMBOL)
            await _ride(
                bench, LIVE_FROM + timedelta(minutes=52), since=LIVE_FROM + timedelta(minutes=51)
            )
            assert bench.port.halted, "сделка не робота не остановила бой — проверять нечего"
            bench.port.cancel_robot_order(take)
            await bench.port.wait()
            assert not broker.live(), "тейк не снят — сценарий не тот"
            creates = _creates(broker)
            bench.port.resume()
            await bench.port.wait()
            return asked, _creates(broker) - creates, bench.port.live_status().refused
        finally:
            await _close(bench, session)

    asked, sent, refused = loop.run_until_complete(go())
    assert sent == 0, refused
    assert broker.position(SYMBOL) == -1
    assert asked and "продажа 2" in asked[-1], asked
    assert "шорт 1" in refused and "не знает" in refused, refused


def test_a_split_lost_in_live_leaves_the_window_saying_not_split_instead_of_a_number(
    loop, tmp_path: pathlib.Path, broker: FakeBroker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """После чужой сделки при позиции робота окно пишет «не разобрать», а не число (0073).

    Бой в лонге 1; владелец продал 1 руками. Робот встал, боевая сторона
    закрылась, и какая часть позиции у брокера робота, не разобрать
    (`LiveDesk.holding` — `(None, None)`). Окно не показывает ни прежний
    лонг 1, ни «брокер минус не робота»: позиции у окна нет, ячейка
    «не разобрать», в журнале строка почему. Мутации (test-expert 08.12.2026,
    третий проход): ветка `signed is None` в `_remember_left` без «не
    разобрать» или без строки журнала — весь набор был зелёным.
    """
    monkeypatch.delitem(_SPIKES, ENTRY_SPIKE)

    async def go() -> tuple[object, bool, str]:
        bench, session = await _bench(tmp_path, broker, FIXED_TAKE)
        try:
            await _connect(bench)
            await _ride(bench, LIVE_FROM + timedelta(minutes=50))
            assert broker.position(SYMBOL) == 1, "бой не вошёл — проверять нечего"
            broker.foreign_trade("2", 1, 250_000.0, ticker=SYMBOL)
            await _ride(
                bench, LIVE_FROM + timedelta(minutes=52), since=LIVE_FROM + timedelta(minutes=51)
            )
            assert bench.port.halted, "сделка не робота не остановила бой — проверять нечего"
            status = bench.port.live_status()
            return status.position, status.position_unsplit, bench.said("Позиция у брокера")
        finally:
            await _close(bench, session)

    position, unsplit, said = loop.run_until_complete(go())
    assert position is None, f"окно показывает позицию робота после потерянного раздела: {position}"
    assert unsplit, "ячейка позиции не говорит «не разобрать»"
    assert "Не разобрать" in said and "сделка не робота" in said, said
