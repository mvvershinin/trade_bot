"""Деньги заявки «Счёта»: ГО на момент заявки, комиссия робота вместо тарифа (F-004).

Владелец счёта 26.12.2026: «цена фьючерса 220 125, а по факту платили около
22 тысяч — сложно воспринимать» и «есть ли в сделке реальная комиссия
с биржи, а не наши абстрактные 17 рублей». Отсюда колонка «ГО, ₽» — ГО
брокера на момент заявки — и комиссия: у заявки робота — из его исполнений
у брокера, у остальных — тариф с пометкой («Робот факт, остальные — тариф»).
"""

from __future__ import annotations

import dataclasses
import pathlib
import uuid
from datetime import datetime, timedelta

import pytest
from PySide6.QtCore import Qt

from app.beside_trades import Piece, Shown, read_beside
from market import CandleStore, Timeframe
from market.account_trades import AccountTrade
from market.commands import BrokerCommand, BrokerExecution, CommandAction, CommandSide
from market.day import account_orders
from market.journal import RunOrigin, SessionRecord
from tests.test_trade_makers import ACCOUNT, COSTS, NEXT_SYMBOL, OWNER_MXH7, _fill
from ui.export import COMMISSION_COLUMN, MARGIN_COLUMN, account_totals
from ui.formatting import EMPTY, MSK
from ui.journals import TARIFF_HINT, JournalTabs, TradesModel
from ui.models import Side, SourceFilter, TradeRow, TradeSource

BUY, SELL = CommandSide.BUY, CommandSide.SELL

#: Комиссия брокера в исполнении робота — на 4 контракта, 16,58 ₽ за контракт,
#: как у исполнений робота в базе владельца (16,26–16,58 ₽).
ROBOT_FEE = 66.32
#: Тариф на контракт на сторону — из настроек (`COSTS.per_side`).
TARIFF = 17.0


def _shown() -> Shown:
    """График MXH7 18.12 без портфеля: позиция от нуля, стоимость пункта 1 ₽."""
    since = datetime(2026, 12, 18, 7, 0, tzinfo=MSK)
    until = datetime(2026, 12, 19, 0, 0, tzinfo=MSK)
    return Shown(
        (Piece(NEXT_SYMBOL, since, until),), Timeframe(5),
        chart_end=until, combat=False, costs=COSTS,
    )


def _robot_fill(store: CandleStore, run_id: int, trade: AccountTrade, fee: float | None) -> None:
    """Заявка робота под сделкой счёта: команда создания и исполнение с комиссией брокера.

    Ключ исполнения не того вида, из которого читается номер сделки, —
    сверка по признакам (`split_by_robot`): тот же объём, сторона, минута.
    """
    key = str(uuid.UUID(int=trade.trade_num))
    store.record_broker_command(run_id, BrokerCommand(
        client_order_id=key, action=CommandAction.CREATE, order_id=f"order:{trade.trade_num}",
        symbol=trade.ticker, side=trade.side, volume=trade.volume, account=ACCOUNT,
    ), now=trade.at - timedelta(seconds=1))
    store.record_broker_execution(BrokerExecution(
        execution_id=f"execution-{trade.trade_num}", client_order_id=key,
        volume=trade.volume, price=trade.price, at=trade.at, commission=fee,
    ))


def test_a_robot_order_pays_its_own_fee_and_the_others_the_tariff(
    tmp_path: pathlib.Path, qapp,
) -> None:
    """Заявка робота с комиссией в исполнениях — её комиссия; чужая и без комиссии — «≈» тариф.

    * Сломается «робот — факт» → у заявок робота по-прежнему 4 × 17 = 68 ₽,
      и на вопрос «есть ли реальная комиссия» таблица отвечает тарифом.
    * Сломается «нет хоть одной комиссии — тариф» → у заявки робота в две
      части, где одно исполнение пришло без комиссии, в колонке комиссия
      одной части (16,58 ₽) под видом всей заявки.
    * Доля открывавшей заявки не вошла в результат → продажа показывает
      +433,68 ₽ вместо +367,36 ₽.
    * Тарифная комиссия не помечена → 34 ₽ стоят так же, как настоящие.
    """
    trades = [
        _fill(1, 201, (18, 10, 0, 0), (BUY, 4, 223_450.0)),
        _fill(2, 202, (18, 11, 0, 0), (SELL, 4, 223_575.0)),
        _fill(3, 203, (18, 12, 0, 0), (BUY, 2, 223_600.0)),
        _fill(4, 204, (18, 13, 0, 0), (SELL, 1, 223_700.0)),
        _fill(5, 204, (18, 13, 0, 0), (SELL, 1, 223_700.0)),
    ]
    with CandleStore(tmp_path / "candles.sqlite3") as store:
        run = store.open_journal_session(
            SessionRecord(RunOrigin.LIVE, symbol=NEXT_SYMBOL),
            now=datetime(2026, 12, 18, 9, 0, tzinfo=MSK),
        )
        _robot_fill(store, run.id, trades[0], ROBOT_FEE)
        _robot_fill(store, run.id, trades[1], ROBOT_FEE)
        _robot_fill(store, run.id, trades[3], 16.58)
        _robot_fill(store, run.id, trades[4], None)
        store.record_account_trades(trades)
        found = read_beside(store, _shown(), account=ACCOUNT)
    rows = sorted((row for row in found.rows if row.from_account), key=lambda row: row.entry_time)

    assert [(row.commission_rub, row.fee_from_broker, row.by_robot) for row in rows] == [
        (ROBOT_FEE, True, True), (ROBOT_FEE, True, True),
        (2 * TARIFF, False, False), (2 * TARIFF, False, True),
    ], rows
    assert rows[0].profit_rub is None, "у открывающей заявки появился результат"
    assert rows[1].profit_rub == pytest.approx(125.0 * 4 - 2 * ROBOT_FEE), rows[1]
    assert rows[3].profit_rub == pytest.approx(100.0 * 2 - 4 * TARIFF), rows[3]
    assert "Комиссия брокера за эту заявку: 66,32" in rows[1].note, rows[1].note
    assert "брокер комиссию этой заявки не сообщил" in rows[3].note, rows[3].note

    model = TradesModel()
    model.set_rows(rows)
    shown = [
        model.data(model.index(number, COMMISSION_COLUMN)) for number in range(len(rows))
    ]
    assert shown == [
        "66,32\u00a0₽", "66,32\u00a0₽", "≈ 34,00\u00a0₽", "≈ 34,00\u00a0₽",
    ], shown
    tip = model.data(model.index(2, COMMISSION_COLUMN), Qt.ItemDataRole.ToolTipRole)
    assert tip.startswith(TARIFF_HINT), tip

    totals = account_totals(rows)
    assert totals is not None
    assert totals.commission_rub == pytest.approx(2 * ROBOT_FEE + 2 * 2 * TARIFF), totals
    assert any("часть комиссии по тарифу" in part for part in totals.parts()), totals.parts()


#: Комиссия брокера по части заявок владельца — неровные числа, чтобы доля
#: на контракт не совпала с тарифом. Остальные заявки — по тарифу.
SOME_FEES = {101: 66.32, 103: 81.15, 104: 79.4, 106: 80.05, 110: 182.71, 111: 131.9}


def test_a_flat_to_flat_position_pays_every_fee_of_its_orders_exactly_once() -> None:
    """Позиция от нуля до нуля: комиссия закрытых контрактов в сумме = комиссии всех её заявок.

    Сломается учёт средней комиссии на контракт (доливка её не пересчитала,
    переворот унёс долю открытия в закрытие, частичное закрытие забрало
    больше своей доли) → сумма результатов заявок владельца по MXH7
    разойдётся с «валовый минус вся комиссия»: часть комиссии пропадёт
    из «Сделок на бирже» или посчитается дважды.

    Заявки владельца 18–23.12 — доливки, частичные закрытия, переворот
    лонга 3 в шорт 8 — и закрытие в ноль заявкой №111.
    """
    orders = account_orders(OWNER_MXH7, commissions=SOME_FEES, per_side=TARIFF)
    cycle = orders[: next(i for i, order in enumerate(orders) if order.after == 0) + 1]

    assert [order.fills[0].order_num for order in cycle][-1] == 111, cycle[-1]
    taken = sum(order.commission or 0.0 for order in cycle)
    charged = sum(order.closing_fee or 0.0 for order in cycle if order.closed)
    assert charged == pytest.approx(taken), (charged, taken)
    assert all(
        order.closing_fee is not None for order in cycle if order.closed
    ), "у закрытия с известными комиссиями доля комиссии не посчитана"
    assert [order.from_broker for order in cycle] == [
        order.fills[0].order_num in SOME_FEES for order in cycle
    ], cycle


def test_the_margin_of_an_order_adds_up_its_fills() -> None:
    """Продажа 11 тремя частями (9 + 1 + 1): «ГО» — сумма ГО трёх частей.

    * Сложена одна часть → у продажи 11 в «ГО» ГО девяти контрактов.
    * У одной части ГО нет, а сумма всё равно показана → число меньше
      настоящего выглядит полным; правильно — прочерк.
    """
    parts = [trade for trade in OWNER_MXH7 if trade.order_num == 110]
    full = [dataclasses.replace(trade, go=22_622.5 * trade.volume) for trade in parts]
    holed = [*full[:2], parts[2]]

    (order,) = [one for one in account_orders(full) if one.fills[0].order_num == 110]
    (broken,) = [one for one in account_orders(holed) if one.fills[0].order_num == 110]

    assert order.volume == 11, order
    assert order.margin == pytest.approx(22_622.5 * 11), order
    assert broken.margin is None, broken


def test_the_margin_written_with_a_trade_reaches_its_row_in_the_trades_table(
    tmp_path: pathlib.Path, qapp,
) -> None:
    """ГО, записанное в базу со сделкой, стоит в строке её заявки в «Сделках».

    Сломается сборка строки (`app.beside_trades`, ГО заявки не передано
    строке) → ГО в базе есть, а в «Сделках» у всех строк «—», и колонка
    «ГО, ₽» скрыта как пустая: человек не видит ни числа, ни колонки.
    Заявка без ГО — «—», а не «0 ₽».
    """
    priced = dataclasses.replace(
        _fill(1, 201, (18, 10, 0, 0), (BUY, 4, 223_450.0)), go=22_622.5 * 4,
    )
    bare = _fill(2, 202, (18, 11, 0, 0), (SELL, 4, 223_575.0))
    with CandleStore(tmp_path / "candles.sqlite3") as store:
        store.record_account_trades([priced, bare])
        found = read_beside(store, _shown(), account=ACCOUNT)
    rows = sorted((row for row in found.rows if row.from_account), key=lambda row: row.entry_time)

    assert [row.margin_rub for row in rows] == [pytest.approx(22_622.5 * 4), None], rows
    model = TradesModel()
    model.set_rows(rows)
    cells = [model.data(model.index(number, MARGIN_COLUMN)) for number in range(len(rows))]
    assert cells[0] != EMPTY and cells[1] == EMPTY, cells


def _account_row(
    at: datetime, volume: float, maker_robot: bool, *, closing: bool,
    margin: float | None = 434_000.0,
) -> TradeRow:
    """Заявка счёта с крупными числами брокера — самые широкие ячейки таблицы."""
    return TradeRow(
        entry_time=at, exit_time=None, side=Side.SHORT, volume=volume,
        entry_price=223_600.0, exit_price=None, exit_reason="Лонг 9 → Шорт 5",
        profit_rub=4_647.78 if closing else None, profit_pct=0.25 if closing else None,
        commission_rub=238.0, from_account=True, by_robot=maker_robot, symbol="MXZ6",
        margin_rub=margin,
    )


def test_the_margin_column_hides_while_no_shown_order_has_a_margin(qapp) -> None:
    """Ни у одной строки ГО нет → колонки «ГО, ₽» нет; есть у одной — колонка видна, у прочих «—».

    Сломается скрытие → в «Сделках» колонка из одних прочерков (так было бы
    у всех 205 сделок владельца 26.12.2026). Сломается показ → ГО свежей
    сделки записано, а колонки нет. Сломается «видимой» → галочка «Счёт»
    снята, а колонка из прочерков стоит. Сломается прочерк → у неизвестного
    ГО стоит «0 ₽», будто обеспечения не было.
    """
    at = datetime(2026, 12, 26, 15, 58, tzinfo=MSK)
    unknown = [_account_row(at, 8, True, closing=False, margin=None) for _ in range(3)]
    tabs = JournalTabs()
    try:
        tabs.set_trades(unknown, None)
        hidden = tabs.trades_table.isColumnHidden(MARGIN_COLUMN)
        known = _account_row(at, 8, True, closing=False, margin=180_980.0)
        tabs.set_trades([*unknown, known], None)
        shown = tabs.trades_table.isColumnHidden(MARGIN_COLUMN)
        cell = tabs.trades_model.data(tabs.trades_model.index(0, MARGIN_COLUMN))
        tabs.set_filter(SourceFilter(frozenset({TradeSource.SIMULATION})))
        unchecked = tabs.trades_table.isColumnHidden(MARGIN_COLUMN)
    finally:
        tabs.close()
        tabs.deleteLater()

    assert hidden, "колонка «ГО, ₽» из одних прочерков осталась на экране"
    assert not shown, "ГО у строки есть, а колонка скрыта"
    assert cell == EMPTY, cell
    assert unchecked, "«Счёт» снят, а колонка «ГО, ₽» осталась"


def test_twelve_columns_fit_a_1366_screen_with_the_enlarged_font(qapp) -> None:
    """С «ГО» двенадцать колонок влезают в окно 1366 точек при шрифте ×1,2.

    Сломается место под стрелку сортировки (снова у каждой колонки) или
    три строки шапки результата → «Кто делал» уезжает за край и режется
    в «Этот робо…», как на снимке 26.12.2026 при 1440 точках; 1366 — частый
    экран ноутбука. Щелчок по другой колонке отдаёт место под стрелку ей —
    иначе стрелка налезает на подпись.
    """
    from app.main import _arguments, _dress_application

    # Тёмная тема ставит приложению стиль Fusion и таблицу стилей — возвращаются
    # вместе со шрифтом и палитрой: при оставленной таблице стилей соседу
    # по процессу палитра виджета не рисуется (окно разбора участка в тесте
    # легенды получило системный светлый фон, CI 26.12.2026).
    font, palette = qapp.font(), qapp.palette()
    style, sheet = qapp.style().name(), qapp.styleSheet()
    _dress_application(qapp, _arguments([]))
    tabs = JournalTabs()
    try:
        at = datetime(2026, 12, 7, 14, 52, 39, tzinfo=MSK)
        tabs.set_trades([
            _account_row(at, 14, number % 2 == 0, closing=number % 2 == 1)
            for number in range(30)
        ], None)
        # Таблица окна 1366 точек: поля окна и полоса прокрутки — как на снимке 1440 → 1400.
        tabs.resize(1366 - 20, 500)
        tabs.show()
        qapp.processEvents()
        table = tabs.trades_table
        header = table.horizontalHeader()
        last = header.count() - 1

        assert table.verticalScrollBar().isVisible(), "строк мало — ширина без полосы прокрутки"
        assert header.length() <= table.viewport().width(), (
            f"шапка {header.length()} точек шире таблицы {table.viewport().width()}"
        )
        assert header.sectionSize(last) >= table.sizeHintForColumn(last), (
            f"«Кто делал» {header.sectionSize(last)} точек при нужных "
            f"{table.sizeHintForColumn(last)} — режется"
        )
        unsorted = header.sectionSize(COMMISSION_COLUMN)
        table.sortByColumn(COMMISSION_COLUMN, Qt.SortOrder.DescendingOrder)
        qapp.processEvents()
        assert header.sectionSize(COMMISSION_COLUMN) > unsorted, (
            "колонка сортировки не получила места под стрелку"
        )
    finally:
        tabs.close()
        tabs.deleteLater()
        qapp.setStyleSheet(sheet)
        qapp.setStyle(style)
        qapp.setFont(font)
        qapp.setPalette(palette)
        qapp.processEvents()
