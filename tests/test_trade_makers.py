"""Что было на счёте — рядом с расчётом: четыре галочки, заявки счёта, строки вне итога (F-004).

Решение 0076 и слова владельца счёта 26.12.2026: «Прогноз», «Симуляция»,
«Счёт» (как на бирже — все заявки, и наши, и чужие), «Робот» (наши сделки
из базы); «Счёт» и «Робот» вместе не включаются; галочка фильтрует и график,
и таблицу, и разбор участка. Заявка счёта — одна строка и одна метка,
результат — от средней цены позиции; линий у «Счёта» нет («что это за
паутина на графике?»). Строки вне итога не входят ни в итог расчёта,
ни в «Отчёты»; выгрузка их не теряет.
"""

from __future__ import annotations

import dataclasses
import html
import pathlib
import re
from datetime import datetime, timedelta

import pytest
import websockets
from PySide6.QtCore import Qt

from app.beside_trades import Anchor, Costs, Piece, Shown, pieces_of, read_beside
from broker.account import Holdings, Position
from broker.account import Side as PositionSide
from broker.orders import trade_number_of
from engine import ExitReason
from market import CandleStore, MarketWorker, Timeframe, TradeRecord, TradeSide, redact
from market.account_trades import AccountTrade
from market.commands import (
    BrokerCommand,
    BrokerExecution,
    CommandAction,
    CommandSide,
    CommandStatus,
)
from market.journal import RunOrigin, SessionRecord
from tests.fake_broker import FakeBroker
from tests.test_app_live_pair import DAY, FIXED_TAKE, SYMBOL, _bench, _close, _connect
from ui.chart.painter_surface import PainterChartSurface
from ui.chart_panel import BLOCK_TITLES, ChartPanel, SpanFacts, digest_lines, span_summary
from ui.export import ACCOUNT_TITLE, GUESSED_TOTAL, trades_table
from ui.formatting import MSK
from ui.journals import SORT_ROLE, JournalTabs
from ui.main_window import MainWindow
from ui.models import (
    AccountDay,
    ChartData,
    ChartSpan,
    ContractSeam,
    Layer,
    Marker,
    RobotState,
    Side,
    SourceFilter,
    TradeMaker,
    TradeRow,
    TradesLoad,
    TradeSource,
    TradesSummary,
)
from ui.models import RunOrigin as WindowOrigin
from ui.ports import TerminalPort
from ui.status_panel import StatusPanel
from ui.theme import current as current_theme

#: Счёт подставного брокера стенда (`tests/fake_broker.py`).
ACCOUNT = "FAKE-ACCOUNT-1"
#: Ключ исполнения робота того вида, из которого `trade_number_of` читает номер.
EXECUTION_ID = "SPBFUT-2MdIMbEWy3i-S-1-1-N"
ROBOT_KEY = "8b3f1c2e-4d5a-4e6b-9c7d-0e1f2a3b4c5d"
#: Вход робота: исполнение у брокера и та же сделка в списке сделок счёта.
ROBOT_AT = DAY.replace(hour=8, minute=10, second=3)
#: Выход робота: ключ исполнения не того вида — сверяется по признакам.
EXIT_KEY = "9c4a2d3f-5e6b-4f7c-8d9e-1f2a3b4c5d6e"
EXIT_AT = DAY.replace(hour=8, minute=40)
EXIT_NUM = 1_984_994_572_652_029_001
#: Пара на счёте руками, мимо робота: покупка 2 и продажа 2 (+150 п. за контракт).
FOREIGN_NUM = 1_984_994_572_652_030_001
FOREIGN_AT = DAY.replace(hour=8, minute=50, second=15)
FOREIGN_CLOSE_NUM = FOREIGN_NUM + 4
FOREIGN_CLOSE_AT = DAY.replace(hour=8, minute=55)
#: Чем считать рубли пары: стоимость пункта и тариф на сторону — как в настройках.
COSTS = Costs(ruble_per_point=1.0, per_side=17.0)
#: Сделка руками по следующему контракту склейки.
NEXT_SYMBOL = "MXH7"
NEXT_AT = DAY.replace(hour=8, minute=45, second=30)
#: Период показанного графика.
SHOWN_FROM = DAY.replace(hour=7)
SHOWN_TO = DAY.replace(hour=9)
FIVE_MINUTES = Timeframe(5)


def _account_trade(
    number: int, at: datetime, *, side: CommandSide, volume: int, price: float,
    ticker: str = SYMBOL, account: str = ACCOUNT,
) -> AccountTrade:
    return AccountTrade(
        trade_num=number, order_num=None, ticker=ticker, side=side, volume=volume,
        price=price, at=at, account=account,
    )


def _robot_day(store: CandleStore) -> None:
    """Боевой прогон с одной сделкой робота и список сделок счёта за то же утро.

    В списке счёта: вход робота (тот же номер, что в ключе его исполнения),
    выход робота (сверяется по признакам), пара руками (покупка 2, продажа 2)
    и чужие сделки — другого инструмента и другого счёта; продажа MXH7 —
    открытая позиция по следующему контракту.
    """
    robot_num = trade_number_of(EXECUTION_ID)
    assert robot_num is not None, "ключ исполнения стенда перестал читаться догадкой"
    run = store.open_journal_session(
        SessionRecord(RunOrigin.LIVE, symbol=SYMBOL), now=DAY.replace(hour=8)
    )
    store.record_broker_command(run.id, BrokerCommand(
        client_order_id=ROBOT_KEY, action=CommandAction.CREATE, order_id="open:short",
        symbol=SYMBOL, side=CommandSide.SELL, volume=1, account=ACCOUNT,
    ), now=ROBOT_AT - timedelta(seconds=2))
    store.record_broker_execution(BrokerExecution(
        execution_id=EXECUTION_ID, client_order_id=ROBOT_KEY, volume=1,
        price=250_000.0, at=ROBOT_AT,
    ))
    store.set_broker_command_status(ROBOT_KEY, CommandStatus.FILLED, now=ROBOT_AT)
    store.record_broker_command(run.id, BrokerCommand(
        client_order_id=EXIT_KEY, action=CommandAction.CREATE, order_id="take:short",
        symbol=SYMBOL, side=CommandSide.BUY, volume=1, price=249_900.0, account=ACCOUNT,
    ), now=ROBOT_AT + timedelta(seconds=5))
    store.record_broker_execution(BrokerExecution(
        execution_id="take-execution-1", client_order_id=EXIT_KEY, volume=1,
        price=249_900.0, at=EXIT_AT,
    ))
    store.set_broker_command_status(EXIT_KEY, CommandStatus.FILLED, now=EXIT_AT)
    store.write_trades(run.id, [TradeRecord(
        symbol=SYMBOL, side=TradeSide.SHORT, volume=1.0,
        entry_time=ROBOT_AT, entry_price=250_000.0,
        exit_time=EXIT_AT, exit_price=249_900.0,
        exit_reason=ExitReason.TAKE_PROFIT.label, gross=100.0,
        entry_order_id="open:short", exit_order_id="take:short",
    )])
    store.finish_journal_session(run.id, now=DAY.replace(hour=8, minute=45))
    store.record_account_trades([
        _account_trade(robot_num, ROBOT_AT, side=CommandSide.SELL, volume=1, price=250_000.0),
        _account_trade(
            EXIT_NUM, EXIT_AT + timedelta(seconds=1), side=CommandSide.BUY, volume=1,
            price=249_900.0,
        ),
        _account_trade(FOREIGN_NUM, FOREIGN_AT, side=CommandSide.BUY, volume=2, price=250_150.0),
        _account_trade(
            FOREIGN_CLOSE_NUM, FOREIGN_CLOSE_AT, side=CommandSide.SELL, volume=2, price=250_300.0,
        ),
        _account_trade(
            FOREIGN_NUM + 1, FOREIGN_AT, side=CommandSide.BUY, volume=1, price=90.0,
            ticker="SiU6",
        ),
        _account_trade(
            FOREIGN_NUM + 2, FOREIGN_AT, side=CommandSide.BUY, volume=1, price=250_150.0,
            account="OTHER-ACCOUNT",
        ),
        _account_trade(
            FOREIGN_NUM + 3, NEXT_AT, side=CommandSide.SELL, volume=1, price=224_000.0,
            ticker=NEXT_SYMBOL,
        ),
    ])


@pytest.fixture
def store(tmp_path: pathlib.Path):
    with CandleStore(tmp_path / "candles.sqlite3") as opened:
        _robot_day(opened)
        yield opened


def _by_maker(rows: tuple[TradeRow, ...], maker: TradeMaker) -> list[TradeRow]:
    return [row for row in rows if row.maker is maker]


def _one_contract(*, combat: bool) -> Shown:
    """График одного контракта MXZ6 за утро: бой или нет."""
    return Shown(
        (Piece(SYMBOL, SHOWN_FROM, SHOWN_TO),), FIVE_MINUTES,
        chart_end=SHOWN_TO, combat=combat, costs=COSTS, today=DAY.date(),
    )


def _orders(rows: tuple[TradeRow, ...]) -> list[tuple[TradeMaker, str, float | None]]:
    """Заявки счёта по времени: кто делал, тикер, результат в рублях."""
    return [
        (row.maker, row.symbol, row.profit_rub)
        for row in sorted(rows, key=lambda row: row.entry_time) if row.from_account
    ]


def _prices(marks: tuple[Marker, ...] | list[Marker]) -> list[float]:
    return sorted(mark.price for mark in marks)


def _on(marks: tuple[Marker, ...], layer: Layer) -> list[Marker]:
    return [mark for mark in marks if mark.layer is layer]


#: Заявки утра по MXZ6 в порядке времени: вход робота, выход робота
#: (+100 п. × 1 − 2 × 17 ₽), покупка 2 руками, продажа 2 руками
#: (+150 п. × 2 − 4 × 17 ₽).
MORNING = [
    (TradeMaker.ROBOT, SYMBOL, None), (TradeMaker.ROBOT, SYMBOL, 66.0),
    (TradeMaker.EXCHANGE, SYMBOL, None), (TradeMaker.EXCHANGE, SYMBOL, 232.0),
]


def test_outside_combat_the_account_shows_every_order_and_the_robot_its_journal(
    store: CandleStore,
) -> None:
    """Вне боя: «Счёт» — все четыре заявки утра, «Робот» — сделка из журнала.

    * Заявка робота не узнана → вход и выход робота стоят «С биржи»:
      владелец решит, что на счёте торговал кто-то ещё.
    * Результат взят не от средней цены или без комиссии → «Сделки на бирже»
      врут: здесь +66 ₽ у выхода робота и +232 ₽ у продажи руками,
      у открывающих заявок результата нет.
    * Сделка робота из журнала потеряна → галочка «Робот» вне боя пуста.
    * У «Счёта» появились линии → на графике снова паутина пунктиров
      между заявками (владелец 26.12.2026); линия есть только у «Робота».
    """
    found = read_beside(store, _one_contract(combat=False), account=ACCOUNT)

    assert _orders(found.rows) == MORNING, found.rows
    robot = [row for row in found.rows if row.source is TradeSource.ROBOT]
    assert [(row.entry_time, row.exit_time) for row in robot] == [(ROBOT_AT, EXIT_AT)], robot
    assert all(row.outside_total for row in found.rows), found.rows
    assert (found.by_number, found.by_likeness) == (1, 1), found
    assert _prices(_on(found.marks, Layer.ACCOUNT)) == [
        249_900.0, 250_000.0, 250_150.0, 250_300.0,
    ], found.marks
    assert _prices(_on(found.marks, Layer.ROBOT)) == [249_900.0, 250_000.0], found.marks
    assert [path.layer for path in found.robot_paths] == [Layer.ROBOT], found.robot_paths


def test_in_combat_the_account_keeps_every_order_and_the_journal_adds_nothing(
    store: CandleStore,
) -> None:
    """В бою «Счёт» — все заявки, включая робота; строк робота из журнала нет.

    Сломается → в бою сделка робота встанет второй строкой из журнала рядом
    с самим боем (он и есть «Робот»), или «Счёт» потеряет заявки робота
    и перестанет быть тем, что на бирже.
    """
    found = read_beside(store, _one_contract(combat=True), account=ACCOUNT)

    assert _orders(found.rows) == MORNING, found.rows
    assert all(row.from_account for row in found.rows), "в бою журнал робота встал второй строкой"
    assert len(found.marks) == 4 and found.robot_paths == (), (found.marks, found.robot_paths)


def test_without_a_connection_the_account_of_the_saved_trades_is_shown(
    store: CandleStore,
) -> None:
    """Стережёт: без связи счёт неизвестен → после запуска не видно, что было на счёте.

    Сделки лежат в базе с прошлых подключений; счёт берётся из них. Портфеля
    нет — заявки посчитаны от нулевой позиции, и строки это говорят.
    """
    found = read_beside(store, _one_contract(combat=False), account=None)

    orders = [row for row in found.rows if row.from_account]
    assert len(orders) == 4, found.rows
    assert all(row.guessed for row in orders), "без портфеля заявки выданы за точные"
    assert len(_on(found.marks, Layer.ACCOUNT)) == 4, found.marks


def test_the_export_says_the_account_total_is_approximate_when_the_window_does(
    store: CandleStore,
) -> None:
    """Сломается → выгруженный до подключения файл показывает итог счёта как точный.

    В окне под «Сделками» стоит «итог примерный», а файл уезжает с машины без
    оговорки и читается как выписка со счёта. С портфелем у брокера итог
    точный — и оговорки в файле нет.
    """
    caveat = ["Оговорка к итогу", GUESSED_TOTAL]
    offline = read_beside(store, _one_contract(combat=False), account=None)
    anchored = read_beside(store, dataclasses.replace(
        _one_contract(combat=False), anchor=Anchor(SHOWN_TO, Holdings(ACCOUNT, ())),
    ), account=ACCOUNT)

    _, rows = trades_table(offline.rows)
    assert caveat in rows, rows[-8:]
    _, rows = trades_table(anchored.rows)
    assert caveat not in rows, rows[-8:]


def test_every_contract_of_the_stitched_chart_gets_its_own_trades(store: CandleStore) -> None:
    """Стережёт: на отрезке старого контракта склейки нет меток → реальных сделок не видно.

    Снимок владельца 25.12.2026: график склеен MXZ6 → MXH7, на отрезке MXZ6
    ни одной метки, хотя сделки по MXZ6 на счёте были. Стык в 08:30: метки
    MXZ6 — только на отрезке MXZ6 (там его цены), метка MXH7 — на своём.
    Строки — за весь период по обоим контрактам, с тикером: заявки MXZ6
    после стыка всё равно в таблице; продажа MXH7 открывает шорт.
    """
    seam = DAY.replace(hour=8, minute=30)
    shown = Shown(
        (Piece(SYMBOL, SHOWN_FROM, seam), Piece(NEXT_SYMBOL, seam, SHOWN_TO)),
        FIVE_MINUTES, chart_end=SHOWN_TO, combat=True, costs=COSTS,
    )

    found = read_beside(store, shown, account=ACCOUNT)

    assert _prices(found.marks) == [224_000.0, 250_000.0], found.marks
    assert [row.symbol for row in found.rows].count(SYMBOL) == 4, found.rows
    assert [row.exit_reason for row in found.rows if row.symbol == NEXT_SYMBOL] == [
        "0 → Шорт 1"
    ], found.rows


def _position(ticker: str, quantity: float) -> Position:
    """Позиция портфеля у брокера — только тикер и количество со знаком."""
    return Position(
        ticker=ticker, class_code="SPBFUT", side=PositionSide.of(quantity), quantity=quantity,
        average_price=None, current_price=None, lot=None, price_step=None, currency=None,
        expires_on=None, locked_for_futures=None,
    )


def _reversals(store: CandleStore) -> None:
    """Счёт с шортом 8 MXH7 до загрузки, потом переворот в лонг 8 и обратно в шорт 8."""
    store.record_account_trades([
        _account_trade(901, NEXT_AT, side=CommandSide.BUY, volume=16, price=224_000.0,
                       ticker=NEXT_SYMBOL),
        _account_trade(902, NEXT_AT + timedelta(minutes=5), side=CommandSide.SELL, volume=16,
                       price=224_100.0, ticker=NEXT_SYMBOL),
    ])


def test_a_reversal_closing_a_position_opened_before_the_trades_has_no_made_up_result(
    tmp_path: pathlib.Path,
) -> None:
    """Переворот шорта 8, открытого до загруженных сделок: одна строка, результата нет.

    * Закрытая часть посчитана от нуля → «Сделки на бирже» и «Счёт за день»
      врут на всю цену контракта; цены входа нет — результата нет, и это
      сказано словами в «Причине».
    * Переворот разбит на две строки или посчитан «лонг 16» → строк больше,
      чем заявок, и результат второй удвоен: 528 ₽, а не 1 056 ₽.

    Позиция до первой сделки — из портфеля у брокера: −8 на момент чтения,
    после двух сделок по 16, значит, −8 и до них.
    """
    with CandleStore(tmp_path / "candles.sqlite3") as store:
        _reversals(store)
        anchor = Anchor(NEXT_AT + timedelta(hours=1), Holdings(
            ACCOUNT, (_position(NEXT_SYMBOL, -8.0),),
        ))
        shown = Shown(
            (Piece(NEXT_SYMBOL, SHOWN_FROM, SHOWN_TO),), FIVE_MINUTES,
            chart_end=SHOWN_TO, combat=False, costs=COSTS, anchor=anchor, today=DAY.date(),
        )

        found = read_beside(store, shown, account=ACCOUNT)

    rows = sorted(found.rows, key=lambda row: row.entry_time)
    assert [(row.side_text, row.volume, row.profit_rub) for row in rows] == [
        ("Покупка", 16.0, None),
        ("Продажа", 16.0, 100.0 * 8 - 2 * 17.0 * 8),
    ], rows
    assert rows[0].exit_reason.startswith("Шорт 8 → Лонг 8 · цены входа закрытой части нет"), (
        rows[0].exit_reason
    )
    assert rows[1].exit_reason == "Лонг 8 → Шорт 8", rows[1].exit_reason
    assert not any(row.guessed for row in rows), rows
    assert (found.day.net_rub, found.day.trades) == (528.0, 1), found.day
    assert "без известного входа: 1" in found.day.why, found.day.why


def _fill(
    number: int, order: int, at: tuple[int, int, int, int], deal: tuple[CommandSide, int, float],
) -> AccountTrade:
    """Сделка биржи MXH7 со счёта владельца.

    Момент — день, час, минута, секунда декабря 2026; сделка — сторона, объём, цена.
    """
    day, hour, minute, second = at
    side, volume, price = deal
    return AccountTrade(
        trade_num=number, order_num=order, ticker=NEXT_SYMBOL, side=side, volume=volume,
        price=price, at=datetime(2026, 12, day, hour, minute, second, tzinfo=MSK), account=ACCOUNT,
    )


BUY, SELL = CommandSide.BUY, CommandSide.SELL

#: Девятнадцать сделок MXH7 со счёта владельца 18–25.12.2026 (копия базы,
#: номера укорочены): двенадцать заявок, из них три по частям — продажа 5
#: тремя частями, продажа 5 двумя частями в разные секунды, продажа 11 —
#: переворот лонга 3 в шорт 8 — частями 9 + 1 + 1, покупка 8 двумя ценами.
OWNER_MXH7 = [
    _fill(1, 101, (18, 17, 1, 7), (BUY, 4, 223_450.0)),
    _fill(2, 102, (18, 17, 15, 31), (BUY, 4, 223_575.0)),
    _fill(3, 103, (21, 10, 26, 27), (SELL, 3, 221_975.0)),
    _fill(4, 103, (21, 10, 26, 27), (SELL, 1, 221_975.0)),
    _fill(5, 103, (21, 10, 26, 27), (SELL, 1, 221_975.0)),
    _fill(6, 104, (21, 11, 38, 53), (BUY, 5, 220_250.0)),
    _fill(7, 105, (21, 11, 46, 33), (SELL, 3, 220_525.0)),
    _fill(8, 105, (21, 11, 46, 33), (SELL, 2, 220_525.0)),
    _fill(9, 106, (21, 11, 53, 41), (BUY, 5, 220_125.0)),
    _fill(10, 107, (21, 13, 33, 20), (SELL, 3, 220_000.0)),
    _fill(11, 107, (21, 13, 33, 23), (SELL, 2, 220_000.0)),
    _fill(12, 108, (21, 13, 35, 3), (BUY, 1, 220_075.0)),
    _fill(13, 109, (21, 13, 38, 2), (SELL, 1, 220_125.0)),
    _fill(14, 110, (22, 21, 13, 56), (SELL, 9, 222_250.0)),
    _fill(15, 110, (22, 21, 13, 56), (SELL, 1, 222_250.0)),
    _fill(16, 110, (22, 21, 13, 56), (SELL, 1, 222_250.0)),
    _fill(17, 111, (23, 8, 2, 5), (BUY, 7, 221_650.0)),
    _fill(18, 111, (23, 8, 2, 5), (BUY, 1, 221_675.0)),
    _fill(19, 112, (25, 11, 49, 58), (SELL, 8, 225_875.0)),
]

#: Что должно стоять в «Сделках» по этим заявкам — сверено руками по средней
#: цене позиции: объём, цена заявки (средняя по частям), позиция, результат.
OWNER_ORDERS = [
    (4.0, 223_450.0, "0 → Лонг 4", None),
    (4.0, 223_575.0, "Лонг 4 → Лонг 8", None),
    (5.0, 221_975.0, "Лонг 8 → Лонг 3", -7_857.5),
    (5.0, 220_250.0, "Лонг 3 → Лонг 8", None),
    (5.0, 220_525.0, "Лонг 8 → Лонг 3", -4_912.19),
    (5.0, 220_125.0, "Лонг 3 → Лонг 8", None),
    (5.0, 220_000.0, "Лонг 8 → Лонг 3", -3_323.32),
    (1.0, 220_075.0, "Лонг 3 → Лонг 4", None),
    (1.0, 220_125.0, "Лонг 4 → Лонг 3", -400.75),
    (11.0, 222_250.0, "Лонг 3 → Шорт 8", 5_172.76),
    (8.0, 221_653.125, "Шорт 8 → 0", 4_503.0),
    (8.0, 225_875.0, "0 → Шорт 8", None),
]

#: Период графика владельца 18.12–25.12 и портфель у брокера после: шорт 8.
OWNER_FROM = datetime(2026, 12, 18, 7, 0, tzinfo=MSK)
OWNER_TO = datetime(2026, 12, 26, 0, 0, tzinfo=MSK)


def _owner_orders(tmp_path: pathlib.Path) -> tuple[TradeRow, ...]:
    """Заявки счёта владельца по MXH7 — так, как их получит таблица «Сделки»."""
    with CandleStore(tmp_path / "candles.sqlite3") as store:
        store.record_account_trades(OWNER_MXH7)
        anchor = Anchor(OWNER_TO, Holdings(ACCOUNT, (_position(NEXT_SYMBOL, -8.0),)))
        shown = Shown(
            (Piece(NEXT_SYMBOL, OWNER_FROM, OWNER_TO),), Timeframe(15),
            chart_end=OWNER_TO, combat=False, costs=COSTS, anchor=anchor,
        )
        found = read_beside(store, shown, account=ACCOUNT)
    assert found.info is not None and found.info.position == f"Шорт 8 {NEXT_SYMBOL}", found.info
    assert len(found.marks) == len(OWNER_ORDERS), "не одна метка на заявку"
    assert [mark.text for mark in found.marks] == [
        f"{volume:g}" for volume, *_ in OWNER_ORDERS
    ], "у метки заявки нет объёма рядом"
    return tuple(sorted(found.rows, key=lambda row: row.entry_time))


def test_the_owner_s_orders_give_the_results_checked_by_hand(tmp_path: pathlib.Path) -> None:
    """Девятнадцать сделок MXH7 владельца → двенадцать строк с результатами, сверенными руками.

    * Части заявки не сложены → продажа 11 стоит тремя строками и тремя
      треугольниками друг на друге (снимок 26.12.2026).
    * Цена заявки не средняя по объёму → покупка 8 двумя ценами показана
      по первой, результат врёт на 25 ₽ за контракт.
    * Доливка не пересчитывает среднюю цену → результат каждой продажи
      после доливки врёт; итог MXH7 −6 818 ₽.
    * Переворот 3 → −8 закрывает не 3, а 11 → результат переворота врёт.
    """
    rows = _owner_orders(tmp_path)

    assert [
        (row.volume, row.entry_price, row.exit_reason,
         None if row.profit_rub is None else round(row.profit_rub, 2))
        for row in rows
    ] == OWNER_ORDERS
    assert round(sum(row.profit_rub or 0.0 for row in rows), 2) == -6_818.0
    assert [row.side_text for row in rows[9:]] == ["Продажа", "Покупка", "Продажа"], rows[9:]
    assert rows[9].note.count("сделка биржи №") == 3, rows[9].note


def test_a_span_with_two_exchange_orders_shows_them_and_their_result(
    tmp_path: pathlib.Path,
) -> None:
    """Участок 21.12 10:00–11:40 с двумя заявками с биржи — блок «Сделки на бирже» и результат.

    Сломается → владелец выделяет участок, на нём две заявки с биржи,
    а разбор пишет, что нет ничего (26.12.2026); или блок есть,
    а результата закрывшей заявки (−7 857,50 ₽) в нём нет.
    """
    rows = _owner_orders(tmp_path)
    span = ChartSpan(
        datetime(2026, 12, 21, 10, 0, tzinfo=MSK), datetime(2026, 12, 21, 11, 40, tzinfo=MSK),
    )

    lines = digest_lines(span, rows, shown=SourceFilter.default())

    assert BLOCK_TITLES[TradeSource.ACCOUNT] in lines, lines
    assert any(
        line.startswith("Сделки на бирже за участок — заявок 2, из них этот робот 0")
        and "результат −7\u00a0857,50\u00a0₽" in line
        for line in lines
    ), lines


def test_the_pieces_of_the_chart_follow_the_seams_of_the_stitching() -> None:
    """Стережёт: граница склейки взята неверно → сделки MXZ6 встают на отрезок MXH7.

    Свечи прежнего контракта нарисованы своими ценами; метка сделки чужого
    контракта на этом отрезке легла бы на чужие цены.
    """
    seam = DAY.replace(hour=8, minute=30)

    pieces = pieces_of(
        SHOWN_FROM, (ContractSeam(seam, NEXT_SYMBOL, SYMBOL),), NEXT_SYMBOL, SHOWN_TO
    )

    assert pieces == (
        Piece(SYMBOL, SHOWN_FROM, seam), Piece(NEXT_SYMBOL, seam, SHOWN_TO),
    ), pieces
    assert pieces_of(SHOWN_FROM, (), SYMBOL, SHOWN_TO) == (
        Piece(SYMBOL, SHOWN_FROM, SHOWN_TO),
    )


# ------------------------------------------------------------ порт: итог


@pytest.fixture
def broker(monkeypatch: pytest.MonkeyPatch) -> FakeBroker:
    fake = FakeBroker()
    monkeypatch.setattr(websockets, "connect", fake.connect)
    return fake


async def _robot_day_in(worker: MarketWorker) -> None:
    await worker.call(_robot_day)


def test_rows_outside_the_total_do_not_enter_the_simulation_total(
    loop, tmp_path: pathlib.Path, broker: FakeBroker
) -> None:
    """Стережёт: «С биржи» или бой рядом с симуляцией попали в итог → «Чистая прибыль» врёт.

    Симуляция на боевом потоке, счёт прочитан. В таблице — сделки симуляции,
    боевая сделка робота из журнала и четыре заявки счёта; итог под таблицей —
    по сделкам симуляции, и только по ним. На графике — метки заявок счёта
    по MXZ6 и ни одной линии «Счёта» (паутина 26.12.2026), на панели — «Счёт
    за день»: в окно они доходят, а не только читаются.
    """
    tables: list[tuple[tuple[TradeRow, ...], TradesSummary]] = []
    charts: list[ChartData] = []
    states: list[RobotState] = []

    async def go() -> None:
        bench, session = await _bench(tmp_path, broker, FIXED_TAKE, before=_robot_day_in)
        bench.port.trades_replaced.connect(
            lambda rows, summary: tables.append((tuple(rows), summary))
        )
        bench.port.chart_replaced.connect(charts.append)
        bench.port.state_changed.connect(states.append)
        try:
            await _connect(bench, live=False)
        finally:
            await _close(bench, session)

    loop.run_until_complete(go())
    assert tables and charts, "окно не получило ни таблицы, ни графика"
    day = states[-1].account_day
    assert day.trades == 2 and day.net_rub is not None, (
        f"«Счёт за день» не доехал до панели: {day}"
    )
    account_marks = _on(charts[-1].markers, Layer.ACCOUNT)
    assert _prices(account_marks) == [249_900.0, 250_000.0, 250_150.0, 250_300.0], account_marks
    assert all(path.layer is not Layer.ACCOUNT for path in charts[-1].paths), (
        "у заявок счёта снова линии — паутина на графике"
    )
    rows, summary = tables[-1]
    own = [row for row in rows if not row.outside_total]
    assert all(row.origin is WindowOrigin.PAPER for row in own), own
    assert [row.trade_id for row in _by_maker(rows, TradeMaker.EXCHANGE)] == [
        f"сделка №{FOREIGN_NUM}", f"сделка №{FOREIGN_CLOSE_NUM}",
    ], rows
    robot = [row for row in rows if row.source is TradeSource.ROBOT]
    assert [row.entry_time for row in robot] == [ROBOT_AT], rows
    assert summary.beside is not None and summary.beside.since is not None, (
        "период «Сделок на бирже» до строки под таблицей не доехал"
    )
    assert summary.trades == len([row for row in own if row.exit_time is not None]), (
        summary, rows,
    )


# ------------------------------------------------------------ окно


def _row(profit: float, *, beside: bool = False) -> TradeRow:
    """Закрытая сделка: симуляции или (`beside`) боевая рядом с ней."""
    moment = DAY.replace(hour=10, minute=5)
    return TradeRow(
        entry_time=moment, exit_time=moment + timedelta(minutes=15), side=Side.LONG,
        volume=1.0, entry_price=250_000.0, exit_price=250_000.0 + profit,
        exit_reason="тейк-профит", profit_rub=profit, profit_pct=0.1, commission_rub=34.0,
        origin=WindowOrigin.LIVE if beside else WindowOrigin.PAPER, beside=beside,
    )


def _from_account() -> TradeRow:
    """Заявка счёта «С биржи», закрывшая лонг 2: +232 ₽ после комиссии 68 ₽."""
    return TradeRow(
        entry_time=DAY.replace(hour=10, minute=12, second=7), exit_time=None,
        side=Side.SHORT, volume=2.0, entry_price=250_300.0, exit_price=None,
        exit_reason="Лонг 2 → 0", profit_rub=232.0, profit_pct=None, commission_rub=68.0,
        trade_id=f"сделка №{FOREIGN_NUM}", from_account=True, symbol=SYMBOL,
    )


def test_the_span_total_counts_only_the_rows_of_the_shown_run() -> None:
    """Стережёт: боевая сделка рядом с симуляцией попала в итог участка → «Итог участка» врёт.

    Участок с одной сделкой симуляции (+100 ₽), боевой рядом (+1 000 ₽)
    и заявкой «С биржи» (+232 ₽): итог симуляции — одна сделка, +100 ₽.
    """
    span = ChartSpan(DAY.replace(hour=10), DAY.replace(hour=11))
    rows = (
        _row(100.0),
        _row(1_000.0, beside=True),
        _from_account(),
    )

    totals = span_summary(SpanFacts(span, rows))

    assert totals is not None
    assert (totals.trades, totals.net_profit_rub) == (1, 100.0), totals


def test_reports_skip_outside_rows_and_the_export_keeps_them(qapp) -> None:
    """Стережёт три вещи окна.

    * Боевая сделка рядом с симуляцией попала в «Отчёты» → итог периода там
      врёт на неё (`closed_trades` — источник «Отчётов»).
    * Выгрузка берёт только видимые по галочкам строки → в файле нет сделки
      робота, хотя галочку сняли только над графиком.
    * Строки «Сделки на бирже» под таблицей нет или в ней не та сумма →
      сравнивать расчёт не с чем.

    Заодно таблица отрисовывает и сортирует строку без выхода
    по каждой колонке, не падая.
    """
    tabs = JournalTabs()
    try:
        own, beside, foreign = _row(100.0), _row(1_000.0, beside=True), _from_account()
        tabs.set_trades([own, beside, foreign], None)

        assert tabs.closed_trades() == [own]
        assert tabs.export_trades() == [own, beside, foreign]
        assert (
            "Сделки на бирже за 19.06–19.06: заявок 1, из них этот робот 0 · "
            "результат +232,00\u00a0₽ · "
            "комиссия по тарифу 68,00\u00a0₽"
        ) in html.unescape(re.sub("<[^>]+>", "", tabs.account_label.text())), (
            tabs.account_label.text()
        )

        model, proxy = tabs.trades_model, tabs.trades_table.proxy
        roles = (
            Qt.ItemDataRole.DisplayRole, SORT_ROLE, Qt.ItemDataRole.ForegroundRole,
            Qt.ItemDataRole.FontRole, Qt.ItemDataRole.ToolTipRole,
        )
        for column in range(model.columnCount()):
            for row in range(model.rowCount()):
                for role in roles:
                    model.data(model.index(row, column), role)
            proxy.sort(column)
    finally:
        tabs.deleteLater()
        qapp.processEvents()


def test_the_line_below_the_table_names_the_dates_of_the_account_orders(qapp) -> None:
    """«Сделки на бирже за 13.11–25.12» — от первой до последней заявки счёта.

    Случай владельца 26.12.2026: график склейки начинается с 27.09, первая
    заявка счёта — 13.11. Сломается «даты заявок счёта» (взяты даты всех
    строк или период графика) → под таблицей «за 27.09–25.12», и человек
    читает, что сделки счёта шли с конца сентября. Сломается «последняя» →
    «за 13.11–13.11», будто заявка была одна в один день.
    """
    simulation = dataclasses.replace(
        _row(100.0),
        entry_time=datetime(2026, 9, 27, 10, 5, tzinfo=MSK),
        exit_time=datetime(2026, 9, 27, 10, 20, tzinfo=MSK),
    )
    first = dataclasses.replace(
        _from_account(), entry_time=datetime(2026, 11, 13, 10, 12, tzinfo=MSK),
    )
    last = dataclasses.replace(
        _from_account(), entry_time=datetime(2026, 12, 25, 11, 49, tzinfo=MSK),
    )
    tabs = JournalTabs()
    try:
        tabs.set_trades([simulation, first, last], None)
        line = html.unescape(re.sub("<[^>]+>", "", tabs.account_label.text()))
    finally:
        tabs.deleteLater()
        qapp.processEvents()

    assert "Сделки на бирже за 13.11–25.12:" in line, line


def test_account_and_robot_are_never_on_together(qapp) -> None:
    """«Счёт» и «Робот» — одна галочка из двух или ни одной; бой раскладывает их сам.

    Сломается → сделка робота стоит в таблице дважды — заявкой счёта
    и строкой журнала, — дважды на графике и дважды в разборе участка
    (владелец 26.12.2026: «одновременно может быть нажат или счёт, или робот»).
    """
    chart = ChartPanel()
    heard: list[SourceFilter] = []
    chart.sources_changed.connect(heard.append)
    try:
        both = {TradeSource.ACCOUNT, TradeSource.ROBOT}
        assert chart.account_box.isChecked() and not chart.robot_box.isChecked()

        chart.robot_box.setChecked(True)
        assert not chart.account_box.isChecked(), "включили «Робота» — «Счёт» остался"
        chart.account_box.setChecked(True)
        assert not chart.robot_box.isChecked(), "включили «Счёт» — «Робот» остался"
        chart.account_box.setChecked(False)
        assert not both & chart.source_filter().shown, "обе снятые — нельзя, а должно быть можно"
        assert all(not both <= shown.shown for shown in heard), heard

        chart.set_combat(True)
        assert chart.robot_box.isChecked() and not chart.account_box.isChecked()
        assert not chart.sim_box.isEnabled(), "в бою «Симуляция» нажимается"
        chart.set_combat(False)
        assert chart.account_box.isChecked() and not chart.robot_box.isChecked()
    finally:
        chart.deleteLater()
        qapp.processEvents()


def test_an_unchecked_box_hides_its_rows_marks_and_digest_block(
    qapp, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Снятая галочка убирает свой источник отовсюду: таблица, метки, разбор, строка под таблицей.

    Сломается → галочку сняли, а таблица под графиком прежняя (владелец
    26.12.2026: «когда чеки ставлю — пусть фильтр тут от них зависит»),
    или треугольники счёта остались на графике, или блок «Сделки на бирже»
    по-прежнему в разборе участка. Проводка через главное окно — та же,
    что у человека: галочка панели графика → таблица журналов.
    """
    hidden: set[Layer] = set()
    paint = PainterChartSurface.set_layer_visible

    def spy(surface: PainterChartSurface, layer: Layer, visible: bool) -> None:
        (hidden.discard if visible else hidden.add)(layer)
        paint(surface, layer, visible)

    monkeypatch.setattr(PainterChartSurface, "set_layer_visible", spy)
    window = MainWindow(port=TerminalPort(), sanitize=redact)
    try:
        own, foreign = _row(100.0), _from_account()
        window.set_trades([own, foreign], None)
        span = ChartSpan(DAY.replace(hour=10), DAY.replace(hour=11))
        chart, journals = window.chart, window.journals
        assert journals.trades_model.rows() == [own, foreign]

        chart.account_box.setChecked(False)
        assert journals.trades_model.rows() == [own], "снятый «Счёт» остался в таблице"
        assert Layer.ACCOUNT in hidden, "снятый «Счёт» остался на графике"
        assert "Сделки на бирже" not in journals.account_label.text(), (
            journals.account_label.text()
        )
        chart.show_span(span)
        assert ACCOUNT_TITLE not in chart.digest.body.text(), chart.digest.body.text()

        chart.account_box.setChecked(True)
        chart.sim_box.setChecked(False)
        assert journals.trades_model.rows() == [foreign], "снятая «Симуляция» осталась в таблице"
        assert journals.summary_label.isHidden(), "итог расчёта виден при снятой «Симуляции»"
        assert Layer.FACT in hidden and Layer.ACCOUNT not in hidden, hidden
        chart.show_span(span)
        assert ACCOUNT_TITLE in chart.digest.body.text(), chart.digest.body.text()
        assert BLOCK_TITLES[TradeSource.SIMULATION] not in chart.digest.body.text()
        assert journals.export_trades() == [own, foreign], "выгрузка потеряла снятые строки"
    finally:
        window.close()
        window.deleteLater()
        qapp.processEvents()


def test_the_window_says_whether_the_account_trades_load(qapp) -> None:
    """Под «Сделками» видно, загружаются ли сделки счёта: от сигнала порта до строки.

    Сломается проводка окна или строка → брокер перестал отдавать список
    (404 на адрес), а под таблицей по-прежнему «по сохранённым» или старое
    «обновлены»: владелец принимает устаревшие «С биржи» и метки «Факта»
    за полные (правило 13). Отказ — цветом предупреждения, удача — обычным.
    """
    port = TerminalPort()
    window = MainWindow(port=port, sanitize=redact)
    try:
        label, warning = window.journals.account_label, current_theme().warning
        assert "по сохранённым, связи с брокером нет" in label.text(), label.text()

        port.account_trades_changed.emit(TradesLoad(online=True, refusal="брокер ответил 404."))
        assert "не загружаются: брокер ответил 404" in label.text(), label.text()
        assert warning in label.text(), "отказ брокера не выделен цветом предупреждения"

        port.account_trades_changed.emit(TradesLoad(online=True, at=FOREIGN_AT))
        assert "Сделки счёта обновлены 08:50 МСК" in label.text(), label.text()
        assert warning not in label.text(), "удачная загрузка цветом тревоги"
    finally:
        window.close()
        window.deleteLater()
        qapp.processEvents()


def test_the_top_panel_shows_the_real_day_beside_the_estimate_in_simulation(qapp) -> None:
    """«Счёт за день» рядом с «Расчётом за день» — в симуляции, а в бою его нет.

    Сломается → в симуляции владелец видит только расчёт и сравнивает его
    с реальным днём в уме; в бою — две ячейки про одни и те же деньги.
    Нет числа — прочерк, и в подсказке сказано почему.
    """
    panel = StatusPanel()
    try:
        panel.apply_state(RobotState(simulation=True, account_day=AccountDay(66.0, 1, "ок")))
        assert not panel.account_day.isHidden(), "в симуляции нет реального дня"
        assert panel.account_day.value.text() == "+66,00\u00a0₽ · сделок 1", (
            panel.account_day.value.text()
        )

        panel.apply_state(RobotState(simulation=True, account_day=AccountDay(why="связи нет")))
        assert panel.account_day.value.text() == "—"
        assert "связи нет" in panel.account_day.value.toolTip()

        panel.apply_state(RobotState(simulation=False, account_day=AccountDay(66.0, 1, "ок")))
        assert panel.account_day.isHidden(), "в бою реальный день стоит второй ячейкой"
    finally:
        panel.deleteLater()
        qapp.processEvents()
