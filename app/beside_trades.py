"""Что было на счёте на самом деле — рядом с показанным прогоном (F-004, решение 0076).

Владелец счёта хочет в любой момент, с боем и без, видеть, что реально было
на счёте, рядом с расчётом. Итог под таблицей — по одному прогону (0011),
а рядом с ним здесь собирается:

* **заявки счёта у брокера** (`account_trade`, галочка «Счёт») — все, включая
  робота, как в списке брокера. Одна заявка — одна строка — одна метка
  (владелец счёта 26.12.2026): исполнения одной заявки сложены
  (`market.day.account_orders`). Позиция ведётся по средней цене; результат
  в рублях — у заявки, закрывшей часть позиции, за вычетом комиссии
  закрытых контрактов. Комиссия заявки робота — настоящая, из его исполнений
  у брокера (`app.account_trades.robot_commissions`), у остальных — тариф
  из настроек с пометкой. ГО — брокера на момент сделок заявки
  (`AccountTrade.go`). «Этот робот» — заявка сошлась
  с исполнением робота этой машины (`app.account_trades.split_by_robot`),
  иначе «С биржи». Линий у заявок нет: заявка — не сделка «вход → выход»,
  а точечные линии пар, тянувшиеся через дни, владелец счёта назвал
  паутиной (26.12.2026);
* **сделки робота из журнала программы** (галочка «Робот»), когда показан
  не бой: строки «Этот робот» и слой `Layer.ROBOT` — залитые метки входа
  и выхода и линия между ними. В бою робот — сам боевой ход, его строки
  и метки собирает порт;
* **«Счёт за день»** — заявки показанного контракта, закрывшие позицию сегодня.

«Счёт» и «Робот» одновременно не показываются (`ui.models.SourceFilter`),
поэтому каждый источник здесь отдаётся целиком, без вычитания одного из другого.

Позиция до первой загруженной сделки неизвестна сама по себе. Её даёт
портфель у брокера (`Anchor`): позиция на момент чтения минус сделки до него.
Портфель для этого отбирает опрос сделок (`AccountTradesWatch._anchor`):
прочитанный до списка и не рядом со сделкой. Без него (связи с запуска
не было, список не загрузился, сделки шли рядом с каждым чтением) позиция
считается от нуля, и строки об этом говорят (`TradeRow.guessed`).

Всё — **по контракту каждого отрезка склейки графика** (`Piece`): на отрезке
MXZ6 — сделки MXZ6, на отрезке MXH7 — сделки MXH7. Свечи прежнего контракта
рисуются своими ценами, без сдвига (`app.contract_view.chart_context`), поэтому
и метка сделки стоит по своей цене.

Строки вне итога (`TradeRow.outside_total`): итог считает порт по своему прогону
(`app/port.py::_trades_of`), а эти строки дописываются к таблице после него.

Счёт — тот, по которому программа связана с брокером, а без связи — счёт
последней сохранённой сделки: сделки уже лежат в базе, и видно их сразу после
запуска. Чтение — в потоке данных (`MarketWorker.call`): слот Qt его не ждёт.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import Final

from app import convert
from app.account_trades import (
    LIKENESS_WINDOW,
    TRADES_FLOOR,
    robot_commissions,
    split_by_robot,
)
from broker.account import Holdings
from broker.errors import BrokerError
from market import CandleStore, Timeframe, ensure_msk
from market.account_trades import AccountTrade
from market.commands import CommandSide
from market.day import AccountOrder, account_orders
from ui.formatting import fmt_datetime, fmt_level, fmt_money
from ui.models import (
    AccountDay,
    BesideInfo,
    ContractSeam,
    Layer,
    Marker,
    MarkerKind,
    RunOrigin,
    Side,
    TradePath,
    TradeRow,
)

__all__ = [
    "LIVE_LIMIT", "Anchor", "Beside", "Costs", "Piece", "Shown", "pieces_of", "read_beside",
]

#: Сколько боевых сделок читать на отрезок рядом с расчётом. Не торговое число:
#: столько боевых сделок за период показа не набирается.
LIVE_LIMIT: Final[int] = 5000


@dataclass(frozen=True, slots=True)
class Piece:
    """Отрезок графика одного контракта: тикер и время `[start, end)`."""

    symbol: str
    start: datetime
    end: datetime


@dataclass(frozen=True, slots=True)
class Shown:
    """Что показано в окне — к чему подбирать строки и метки.

    :param pieces: отрезки по контрактам склейки, по порядку; последний —
        показанный контракт. Конец последнего — «сейчас» у живого хода,
        конец последней свечи у прогона по истории.
    :param timeframe: размер свечи графика — по нему метка встаёт на свой бар.
    :param chart_end: конец последней закрытой свечи графика. Метки позже
        него не ставятся: их бара на графике ещё нет, и метка легла бы за краем.
    :param combat: показан бой. Строки и метки робота там собирает порт
        из боевого хода и прежних заходов — журнал программы здесь не читается.
    :param costs: стоимость пункта и тариф — из настроек, как у симуляции.
    :param anchor: портфель у брокера — позиция до первой сделки; `None` —
        портфеля, сверенного со списком сделок, с запуска нет.
    :param today: сегодняшняя дата МСК — для «Счёта за день»; `None` — не нужен.
    """

    pieces: tuple[Piece, ...]
    timeframe: Timeframe
    chart_end: datetime
    combat: bool
    costs: Costs = field(default_factory=lambda: Costs(None, None))
    anchor: Anchor | None = None
    today: date | None = None


@dataclass(frozen=True, slots=True)
class Costs:
    """Чем считать рубли пары — из настроек окна, те же, что у сделок симуляции.

    :param ruble_per_point: рублей за пункт; `None` — результат только в пунктах.
    :param per_side: комиссия на контракт на сторону — для заявки, комиссию
        которой брокер не сообщил; `None` — тариф не задан, результат такой
        заявки валовый, как у симуляции без тарифа.
    """

    ruble_per_point: float | None
    per_side: float | None


@dataclass(frozen=True, slots=True)
class Anchor:
    """Портфель у брокера на момент чтения — отсюда позиция до первой сделки.

    Позиция по тикеру на `at` минус сделки счёта до `at` — позиция до первой
    загруженной сделки. Без неё продажа, закрывшая давний лонг, читалась бы
    входом в шорт, и пары дальше шли бы со сдвигом.
    """

    at: datetime
    holdings: Holdings


@dataclass(frozen=True, slots=True)
class Beside:
    """Что дописать к «Сделкам», графику и панели и как сверились сделки робота.

    :param rows: строки вне итога — заявки счёта и сделки робота рядом с расчётом.
    :param marks: метки заявок счёта (`Layer.ACCOUNT`) и сделок робота (`Layer.ROBOT`).
    :param robot_paths: линии вход → выход сделок робота (`Layer.ROBOT`).
        У заявок счёта линий нет и не будет — поля для них нет намеренно.
    :param day: «Счёт за день» — заявки показанного контракта, закрывшие позицию сегодня.
    :param info: период и позиция для строк под таблицей.
    :param by_number: сделок робота, сверенных по номеру из ключа исполнения.
    :param by_likeness: сделок робота, сверенных по признакам. Не ноль —
        догадка `broker.orders.trade_number_of` сошлась не везде; порт пишет
        это строкой в технический лог.
    """

    rows: tuple[TradeRow, ...] = ()
    marks: tuple[Marker, ...] = ()
    robot_paths: tuple[TradePath, ...] = ()
    day: AccountDay = AccountDay()
    info: BesideInfo | None = None
    by_number: int = 0
    by_likeness: int = 0


def pieces_of(
    first: datetime, seams: Sequence[ContractSeam], symbol: str, end: datetime
) -> tuple[Piece, ...]:
    """Отрезки графика по контрактам: от первой свечи до `end`, рубежи — стыки склейки.

    Стык (`ContractSeam`) называет контракт, который с него начинается,
    и прежний. Стыков нет — один отрезок показанного контракта.
    """
    starts = [(first, seams[0].previous if seams else symbol)]
    starts.extend((seam.time, seam.symbol) for seam in seams)
    ends = [moment for moment, _ in starts[1:]] + [end]
    return tuple(
        Piece(name, start, until)
        for (start, name), until in zip(starts, ends, strict=True)
        if start < until
    )


def read_beside(store: CandleStore, shown: Shown, *, account: str | None) -> Beside:
    """Строки и метки «что было на счёте» по всем отрезкам графика. Зовётся в потоке данных.

    :param account: счёт, по которому программа связана с брокером. `None` —
        связи нет: берётся счёт последней сохранённой сделки, а нет и её —
        заявок и меток счёта нет, и это не отказ.
    """
    account = account or store.latest_trade_account()
    book = _read_book(store, shown, account) if account else _Book()
    walks = {
        symbol: _walk(trades, symbol, shown, book.commissions)
        for symbol, trades in book.trades.items()
    }
    period = Piece("", shown.pieces[0].start, shown.pieces[-1].end)
    rows: list[TradeRow] = []
    marks: list[Marker] = []
    paths: list[TradePath] = []
    for piece in shown.pieces:
        if not shown.combat:
            robot = _live_rows(store, piece)
            rows.extend(robot)
            for row in robot:
                drawn = _robot_drawing(row, piece, shown)
                if drawn is not None:
                    marks.extend(drawn[0])
                    paths.append(drawn[1])
    # Заявки — за весь показанный период по всем его контрактам (тикер в строке);
    # метка — только на отрезке своего контракта: там свечи её цен.
    own = {piece.symbol: piece for piece in shown.pieces}
    for symbol, walk in walks.items():
        for order in walk.orders:
            if not period.start <= order.at < period.end:
                continue
            row = _order_row(order, robot=book.robot, costs=shown.costs, guessed=not walk.anchored)
            rows.append(row)
            if own[symbol].start <= order.at < min(own[symbol].end, shown.chart_end):
                marks.append(_order_mark(order, row, shown.timeframe))
    return Beside(
        tuple(rows), tuple(marks), tuple(paths),
        day=_day(walks, shown, robot=book.robot, known=account is not None),
        info=BesideInfo(period.start, period.end, _position_now(walks, shown)),
        by_number=book.by_number, by_likeness=book.by_likeness,
    )


@dataclass(frozen=True, slots=True)
class _Book:
    """Сделки счёта по тикерам, сделки робота этой машины, настоящая комиссия заявок робота."""

    trades: dict[str, list[AccountTrade]] = field(default_factory=dict)
    robot: frozenset[int] = frozenset()
    commissions: dict[int, float] = field(default_factory=dict)
    by_number: int = 0
    by_likeness: int = 0


@dataclass(frozen=True, slots=True)
class _Walk:
    """Заявки одного тикера и известна ли позиция до первой сделки (`Anchor`)."""

    orders: tuple[AccountOrder, ...]
    anchored: bool


def _read_book(store: CandleStore, shown: Shown, account: str) -> _Book:
    """Все сохранённые сделки счёта по тикерам отрезков — с начала, а не с отрезка.

    С начала — потому что позиция и её средняя цена на отрезке складываются
    из всех сделок до него, а позиция до первой сделки считается от портфеля
    (`_start_of`): сделки до чтения портфеля нужны все. Исполнения робота —
    с запасом сверки по признакам (`LIKENESS_WINDOW`) с каждой стороны.
    """
    until = shown.pieces[-1].end
    if shown.anchor is not None:
        until = max(until, shown.anchor.at)
    symbols = {piece.symbol for piece in shown.pieces}
    mine = [
        trade
        for trade in store.account_trades(TRADES_FLOOR, until + LIKENESS_WINDOW, account=account)
        if trade.ticker in symbols
    ]
    if not mine:
        return _Book()
    fills = store.robot_fills(
        mine[0].at - 2 * LIKENESS_WINDOW, mine[-1].at + 2 * LIKENESS_WINDOW, account=account
    )
    owners = split_by_robot(
        mine,
        [execution for execution, _ in fills],
        {command.client_order_id: command for _, command in fills},
    )
    by_ticker: dict[str, list[AccountTrade]] = {}
    for trade in mine:
        by_ticker.setdefault(trade.ticker, []).append(trade)
    return _Book(
        by_ticker,
        frozenset(trade.trade_num for trade in owners.robot),
        robot_commissions(mine, owners),
        by_number=len(owners.robot) - len(owners.by_likeness),
        by_likeness=len(owners.by_likeness),
    )


def _walk(
    trades: list[AccountTrade], symbol: str, shown: Shown, commissions: dict[int, float]
) -> _Walk:
    start = _start_of(trades, symbol, shown.anchor)
    orders = account_orders(
        trades, start=start or 0, commissions=commissions, per_side=shown.costs.per_side,
    )
    return _Walk(orders, anchored=start is not None)


def _start_of(trades: list[AccountTrade], symbol: str, anchor: Anchor | None) -> int | None:
    """Позиция до первой сделки: портфель на `anchor.at` минус сделки до него.

    `None` — неизвестна: портфель не читался или актив в нём не прочитан.
    """
    if anchor is None:
        return None
    try:
        held = anchor.holdings.position(symbol)
    except BrokerError:
        return None
    signed = 0 if held is None else round(held.quantity)
    before = sum(_signed(trade) for trade in trades if trade.at <= anchor.at)
    return signed - before


def _signed(trade: AccountTrade) -> int:
    return trade.volume if trade.side is CommandSide.BUY else -trade.volume


def _position(signed: int) -> str:
    """Позиция словами: «Лонг 8», «Шорт 3», «0»."""
    if not signed:
        return "0"
    return f"{(Side.LONG if signed > 0 else Side.SHORT).label} {abs(signed)}"


def _order_row(
    order: AccountOrder, *, robot: frozenset[int], costs: Costs, guessed: bool
) -> TradeRow:
    """Заявка счёта → строка «Сделок»: позиция до → после и результат закрытой части.

    Результат — (цена заявки − средняя цена позиции) × закрытый объём ×
    стоимость пункта, по стороне позиции, минус комиссия закрытых контрактов
    (`AccountOrder.closing_fee`: доля этой заявки и доля открывавших).
    Комиссия в строке — что взяли за **эту** заявку, у открывающей тоже:
    это деньги, ушедшие со счёта (владелец счёта 26.12.2026).

    Комиссия закрытых контрактов неизвестна (тариф не задан, брокер
    не сообщил) — результат валовый, и комиссия в строке пуста: колонку
    результата подписывают по заполненности комиссии (`ui.export.result_basis`),
    и число заявки рядом с валовым результатом выдало бы его за чистый.
    """
    points = order.points
    gross = (
        None if points is None or costs.ruble_per_point is None
        else points * order.closed * costs.ruble_per_point
    )
    fee = order.closing_fee
    net = gross is not None and fee is not None
    commission = order.commission if gross is None or net else None
    return TradeRow(
        entry_time=order.at,
        exit_time=None,
        side=Side.LONG if order.sign > 0 else Side.SHORT,
        volume=float(order.volume),
        entry_price=order.price,
        exit_price=None,
        exit_reason=_reason(order, gross),
        profit_rub=gross - fee if gross is not None and fee is not None else gross,
        profit_pct=None if points is None or not order.basis else points / order.basis * 100,
        commission_rub=commission,
        trade_id=_order_number(order),
        profit_points=points,
        from_account=True,
        by_robot=_mine(order, robot),
        guessed=guessed,
        symbol=order.ticker,
        note=_order_note(order, robot=robot, costs=costs, net=net, guessed=guessed),
        fee_from_broker=order.from_broker and commission is not None,
        margin_rub=order.margin,
    )


def _mine(order: AccountOrder, robot: frozenset[int]) -> bool:
    """Заявку подал робот этой машины: её исполнение сошлось с исполнением робота."""
    return any(fill.trade_num in robot for fill in order.fills)


def _order_number(order: AccountOrder) -> str:
    """Номер заявки у брокера; без него — номер сделки биржи."""
    first = order.fills[0]
    return f"№{first.order_num}" if first.order_num is not None else f"сделка №{first.trade_num}"


def _reason(order: AccountOrder, gross: float | None) -> str:
    """«Причина выхода» заявки: позиция до → после — то, что заявка с ней сделала."""
    moved = f"{_position(order.before)} → {_position(order.after)}"
    if order.closed and order.basis is None:
        return f"{moved} · цены входа закрытой части нет: позиция открыта до загруженных сделок"
    if gross is None and order.points is not None:
        return f"{moved} · {order.points * order.closed:+.0f} п.: стоимость пункта не задана"
    return moved


def _order_note(
    order: AccountOrder, *, robot: frozenset[int], costs: Costs, net: bool, guessed: bool
) -> str:
    """Подсказка строки заявки: исполнения, позиция, кто подал, ГО, комиссия."""
    action = "покупка" if order.sign > 0 else "продажа"
    lines = [
        f"Заявка {_order_number(order)}: {action} {order.volume} {order.ticker}, "
        f"средняя цена {fmt_level(order.price)} — исполнений {len(order.fills)}:",
        *(
            f"   сделка биржи №{fill.trade_num}: {fill.volume} по {fmt_level(fill.price)}, "
            f"{fmt_datetime(fill.at, seconds=True)} МСК"
            for fill in order.fills
        ),
        _moved_words(order),
        "Подал робот на этом компьютере." if _mine(order, robot) else (
            "Не робот на этом компьютере: вручную в приложении брокера или робот "
            "на другом компьютере."
        ),
        _money_words(order),
        _fee_words(order, costs),
    ]
    if net and order.closing_fee is not None and order.commission is not None:
        own = order.commission * order.closed / order.volume
        lines.append(
            f"Из результата вычтено {fmt_money(order.closing_fee)} — комиссия {order.closed} "
            f"закрытых контрактов: доля этой заявки {fmt_money(own)} и доля заявок, "
            f"открывших их, {fmt_money(order.opening_fee)}."
        )
    elif order.points is not None:
        lines.append(
            "Комиссия закрытых контрактов неизвестна: результат до вычета комиссии."
        )
    if guessed:
        lines.append(GUESSED_NOTE)
    return "\n".join(lines)


def _money_words(order: AccountOrder) -> str:
    """ГО заявки на момент сделок — всего и на один контракт."""
    margin = order.margin
    if margin is None:
        return "ГО на момент заявки неизвестно: заявка до 26.12.2026 или пришла с опозданием."
    return (
        f"ГО брокера на момент заявки {fmt_money(margin)}, "
        f"на 1 контракт {fmt_money(margin / order.volume)}."
    )


def _fee_words(order: AccountOrder, costs: Costs) -> str:
    """Откуда комиссия этой заявки: брокер, тариф из настроек или ниоткуда."""
    if order.commission is None:
        return "Комиссия неизвестна: брокер её не сообщил, тариф в настройках не задан."
    if order.from_broker:
        return (
            f"Комиссия брокера за эту заявку: {fmt_money(order.commission)} — "
            "из исполнений робота."
        )
    return (
        f"Комиссия {fmt_money(order.commission)} — по тарифу из настроек "
        f"({order.volume} × {fmt_money(costs.per_side)}): брокер комиссию этой "
        "заявки не сообщил."
    )


def _moved_words(order: AccountOrder) -> str:
    """Что заявка сделала с позицией — словами."""
    moved = f"Позиция {_position(order.before)} → {_position(order.after)}"
    if not order.closed:
        return (
            f"{moved}: позиция открыта или долита — результата у этой заявки нет, "
            "он будет у заявки, которая её закроет."
        )
    basis = (
        "цена входа неизвестна" if order.basis is None
        else f"от средней цены позиции {fmt_level(order.basis)}"
    )
    opened = order.volume - order.closed
    tail = f", открыто {opened} по цене заявки" if opened else ""
    return f"{moved}: закрыто {order.closed} {basis}{tail}."


#: Оговорка у заявок, посчитанных без портфеля (`Anchor`).
GUESSED_NOTE: Final[str] = (
    "Позиция до первой загруженной сделки неизвестна: портфель у брокера ещё "
    "не сверен со списком сделок. Позиция считается от нуля и уточнится "
    "при связи с брокером."
)


def _order_mark(order: AccountOrder, row: TradeRow, timeframe: Timeframe) -> Marker:
    """Заявка счёта → одна метка: вершина на средней цене, объём подписью рядом.

    Одна метка на заявку, а не на исполнение: три исполнения продажи 11
    стояли тремя треугольниками друг на друге (снимок 26.12.2026).
    """
    action = "Покупка" if order.sign > 0 else "Продажа"
    result = ""
    if row.profit_rub is not None:
        result = f"\nРезультат закрытой части: {fmt_money(row.profit_rub, sign=True)}"
    if row.commission_rub is not None:
        result += (
            f"\nКомиссия брокера за заявку {fmt_money(row.commission_rub)}"
            if row.fee_from_broker
            else f"\nКомиссия заявки по тарифу {fmt_money(row.commission_rub)} — "
            "брокер её не сообщил"
        )
    result += f"\n{_money_words(order)}"
    return Marker(
        time=convert.bar_open(order.at, timeframe),
        price=order.price,
        kind=MarkerKind.ACCOUNT_BUY if order.sign > 0 else MarkerKind.ACCOUNT_SELL,
        layer=Layer.ACCOUNT,
        text=str(order.volume),
        tooltip=(
            f"Заявка на счёте у брокера · {row.maker_text}\n"
            f"{fmt_datetime(order.at, seconds=True)} МСК: {action.lower()} {order.volume} "
            f"по {fmt_level(order.price)} · исполнений {len(order.fills)}\n"
            f"Позиция {_position(order.before)} → {_position(order.after)}{result}"
        ),
    )


def _robot_drawing(
    row: TradeRow, piece: Piece, shown: Shown
) -> tuple[tuple[Marker, Marker], TradePath] | None:
    """Сделка робота из журнала → метки входа и выхода и линия слоя «Робот».

    Только если вход и выход на отрезке своего контракта и не позже последней
    свечи: иначе метка легла бы на свечи другого контракта или за край графика.
    """
    if row.exit_time is None or row.exit_price is None:
        return None
    if not (piece.start <= row.entry_time and row.exit_time < min(piece.end, shown.chart_end)):
        return None
    entry_at = convert.bar_open(row.entry_time, shown.timeframe)
    exit_at = convert.bar_open(row.exit_time, shown.timeframe)
    tip = (
        f"Сделка этого робота · {row.symbol} — боевой журнал программы\n"
        f"{row.side.label} {row.volume:g}: вход {fmt_datetime(row.entry_time, seconds=True)} "
        f"по {fmt_level(row.entry_price)}, выход {fmt_datetime(row.exit_time, seconds=True)} "
        f"по {fmt_level(row.exit_price)}\n"
        f"Причина выхода: {row.exit_reason or 'не записана'} · результат "
        f"{fmt_money(row.profit_rub, sign=True)}"
    )
    kind = MarkerKind.ENTRY_LONG if row.side is Side.LONG else MarkerKind.ENTRY_SHORT
    return (
        (
            Marker(entry_at, row.entry_price, kind, layer=Layer.ROBOT, tooltip=tip),
            Marker(exit_at, row.exit_price, MarkerKind.EXIT, layer=Layer.ROBOT, tooltip=tip),
        ),
        TradePath(
            entry_time=entry_at, entry_price=row.entry_price,
            exit_time=exit_at, exit_price=row.exit_price, side=row.side, layer=Layer.ROBOT,
            profitable=None if row.profit_rub is None else row.profit_rub > 0,
        ),
    )


def _position_now(walks: dict[str, _Walk], shown: Shown) -> str:
    """Позиция по показанному контракту после последней загруженной заявки — словами."""
    symbol = shown.pieces[-1].symbol
    walk = walks.get(symbol)
    if walk is None or not walk.orders:
        return ""
    return f"{_position(walk.orders[-1].after)} {symbol}"


def _day(
    walks: dict[str, _Walk], shown: Shown, *, robot: frozenset[int], known: bool
) -> AccountDay:
    """«Счёт за день»: заявки показанного контракта, закрывшие позицию сегодня."""
    if shown.today is None:
        return AccountDay()
    symbol = shown.pieces[-1].symbol
    if not known:
        return AccountDay(why=(
            "Счёт не известен: связи с брокером с запуска не было, сохранённых "
            "сделок счёта нет."
        ))
    walk = walks.get(symbol)
    if walk is None:
        return AccountDay(why=f"Сделок счёта по {symbol} в программе нет.")
    rows = [
        _order_row(order, robot=robot, costs=shown.costs, guessed=not walk.anchored)
        for order in walk.orders
        if order.closed and ensure_msk(order.at).date() == shown.today
    ]
    words = [
        f"Заявки на счёте у брокера по {symbol}, закрывшие позицию сегодня, — робота "
        "и не робота. Результат — от средней цены позиции за вычетом комиссии "
        "закрытых контрактов: брокера, где он её сообщил, иначе по тарифу из настроек."
    ]
    if not walk.anchored:
        words.append(GUESSED_NOTE)
    profits = [row.profit_rub for row in rows if row.profit_rub is not None]
    if not profits:
        words.insert(0, "Сегодня позицию не закрывали." if not rows else (
            "Результата нет: стоимость пункта не задана или цена входа неизвестна."
        ))
        return AccountDay(trades=len(rows), why=" ".join(words))
    if len(profits) < len(rows):
        # Закрытие позиции, открытой до загруженных сделок: цены входа нет,
        # результат неизвестен — в итог не входит, и это сказано.
        words.insert(
            0, f"Заявок без известного входа: {len(rows) - len(profits)} — в итог не вошли."
        )
    return AccountDay(net_rub=sum(profits), trades=len(profits), why=" ".join(words))


def _live_rows(store: CandleStore, piece: Piece) -> list[TradeRow]:
    """Боевые сделки журнала по тикеру отрезка — «Этот робот», целиком.

    Без вычитания тех, что есть среди сделок счёта: «Счёт» и «Робот»
    одновременно не показываются (`ui.models.SourceFilter`).
    """
    page = store.trades(
        origin=convert.stored_origin(RunOrigin.LIVE), all_runs=True,
        since=piece.start, until=piece.end, limit=LIVE_LIMIT,
    )
    return [
        replace(convert.row_of_stored_trade(trade), beside=True, symbol=trade.symbol)
        for trade in page.rows if trade.symbol == piece.symbol
    ]
