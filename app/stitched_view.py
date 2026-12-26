"""Прогон окна по склейке контрактов: что подать движку и как показать итог.

Решение 0061: на каждом отрезке времени считается контракт, который тогда
был ближним. Прогон по кускам, прогрев ровно на период средней и закрытие
позиции на стыке уже сделаны — `app/stitched.py` и `backtest/stitched.py`.
Здесь — переходник к окну:

* **какие куски брать.** Главное окно показывает контракт из настроек
  и те, что были перед ним; следующие — нет (робот настроен на свой код,
  расхождение называет плашка «действующий контракт»). Тестер берёт все
  куски выбранного периода: он выбирает период, а не тикер;
* **последний кусок главного окна** — те бары, что уже прочитал и признал
  закрытыми порт (`HistoryPort._candles`): у них своя проверка неполных
  баров живого потока, и второй её копии здесь быть не должно;
* **итог — одним `HistoryRun`**: всё показываемое окном (график, журналы,
  отчёт) уже умеет его читать, и второй вид итога означал бы второй путь
  до каждого из них;
* **подпись стыка.** Движок закрывает позицию на стыке с причиной «конец
  поданного отрезка» (`ExitReason.SERIES_END`, данные, а не ветка). Что
  этот конец — смена контракта, знает только тот, кто резал период; поэтому
  подпись меняется здесь, по месту сделки в ряду, а не в `engine/`.

Бары прогрева (для MXZ6 — конец 16.09) движку подаются, но в сделки
не входят (`backtest.stitched`) и на график не идут: там показан MXU6.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from typing import cast

from app import convert
from app.minutes import minute_plan
from app.stitched import StitchRequest, basis_line, load_pieces
from backtest import Deal, HistoryRun, Pair, pairs, reversal_entries
from backtest.execution import Costs, LimitExits
from backtest.stitched import Piece, StitchedRun, replay_pieces, stitched_lines
from engine import EngineSettings, ExitReason, OrderAction, Side
from market import MSK, MarketWorker, Timeframe
from market import Candle as MarketCandle
from ui.formatting import fmt_date, fmt_datetime, fmt_level, fmt_money, fmt_result, fmt_time
from ui.models import (
    ChartData,
    ContractSeam,
    Layer,
    Marker,
    Settings,
    TradePath,
    TradeRow,
)
from ui.models import Side as ChartSide

__all__ = [
    "Stitch",
    "StitchedRun",
    "as_history",
    "before_current",
    "shown_before",
    "lines",
    "live_series",
    "period",
    "plan",
    "relabel",
    "request_of",
    "run",
    "seam_reason",
    "warmup_of",
]

#: Самая ранняя дата периода, когда глубина показа — «вся история».
_EARLIEST = date(2000, 1, 1)


@dataclass(frozen=True, slots=True)
class Stitch:
    """Нарезанный период: куски, предупреждения и что из них показать."""

    pieces: tuple[Piece, ...]
    notes: tuple[tuple[datetime, str], ...] = ()

    @property
    def candles(self) -> list[MarketCandle]:
        """Бары для графика и отчёта: тела кусков подряд, без прогрева.

        `Piece` хранит их протоколом движка, а читались они из базы
        (`CandleStore.bars`) — то есть это свечи слоя данных; `cast` только
        возвращает им их собственный тип, ничего не преобразуя.
        """
        return [cast(MarketCandle, bar) for piece in self.pieces for bar in piece.body]

    @property
    def seams(self) -> tuple[ContractSeam, ...]:
        """Стыки: первая свеча каждого следующего непустого куска."""
        made: list[ContractSeam] = []
        previous = ""
        for piece in self.pieces:
            if not piece.body:
                continue
            if previous:
                made.append(ContractSeam(
                    time=piece.body[0].time, symbol=piece.symbol, previous=previous,
                ))
            previous = piece.symbol
        return tuple(made)

    @property
    def symbols(self) -> str:
        """Контракты периода словами: «MXU6 → MXZ6»."""
        return " → ".join(piece.symbol for piece in self.pieces if piece.body)

    @property
    def basis(self) -> str:
        """«Считается на: …» — контракты, дни со свечами и пропуски (B-069)."""
        return basis_line(self.pieces)


def _midnight(day: date) -> datetime:
    return datetime.combine(day, time(0, 0), MSK)


async def plan(
    worker: MarketWorker,
    request: StitchRequest,
    *,
    symbol: str | None = None,
    own: Sequence[MarketCandle] = (),
) -> Stitch | None:
    """Нарезать период по таблице контрактов. `None` — резать не по чему.

    `symbol` задан — это главное окно: куски после контракта из настроек
    отбрасываются, а тело его куска заменяется барами `own`, уже
    проверенными портом. Контракта в кусках нет — `None`: показ идёт
    одним контрактом, как до решения 0061.
    """
    made, notes = await worker.call(lambda store: load_pieces(store, request))
    if symbol is not None:
        index = next(
            (number for number, piece in enumerate(made) if piece.symbol == symbol), None
        )
        if index is None:
            return None
        made = made[: index + 1]
        start = _midnight(made[-1].since)
        body = tuple(bar for bar in own if bar.time >= start)
        made[-1] = replace(made[-1], body=body)
    if not any(piece.body for piece in made):
        return None
    return Stitch(pieces=tuple(made), notes=tuple(notes))


def period(since: datetime | None, until: datetime) -> tuple[date, date]:
    """Даты периода по моментам окна. Нет левой границы — «вся история»."""
    first = since.astimezone(MSK).date() if since is not None else _EARLIEST
    return first, until.astimezone(MSK).date()


def request_of(
    values: Settings, timeframe: Timeframe, since: date, until: date, *, asset: str
) -> StitchRequest:
    """Условия нарезки. Прогрев — период средней из настроек (правило 16).

    `asset` обязателен: чья цепочка режет период, называет вызывающий
    (`market.contracts.asset_of`), а не угадывает таблица.
    """
    return StitchRequest(
        since=since, until=until, timeframe=timeframe,
        warmup_bars=warmup_of(values), asset=asset,
        # Подавать ли минутки — правило B-058, одно с окном (`app/minutes.py`).
        minute_order=minute_plan(values, timeframe).order,
    )


def warmup_of(values: Settings) -> int:
    """Сколько баров прогрева перед рубежом контракта — период средней.

    Одно число на склейку и на живой ход: второе правило прогрева дало бы
    разные сделки на одном контракте с потоком и без (решение 0061).
    """
    return max(values.average_period, 1)


def live_series(
    candles: Sequence[MarketCandle], since: date, warmup: int
) -> list[MarketCandle]:
    """Ряд живого хода по контракту: ровно `warmup` баров до рубежа и всё после.

    То же правило, что у куска склейки (`backtest.stitched`): движок
    отбрасывает первые бары, пока их не больше периода средней, поэтому
    ровно `warmup` баров до рубежа уходят в прогрев и сделок не дают.
    Лишние бары до рубежа (день прогрева качается целиком) решали бы
    и дали бы сделки контрактом вне его периода.
    """
    start = _midnight(since)
    before = [bar for bar in candles if bar.time < start]
    after = [bar for bar in candles if bar.time >= start]
    return [*before[len(before) - min(warmup, len(before)):], *after]


async def run(
    stitch: Stitch,
    values: Settings,
    engine: EngineSettings,
    *,
    steps: Mapping[str, float] | None = None,
) -> StitchedRun:
    """Прогнать куски. Торговый модуль — свежий на каждый кусок.

    `steps` — шаг цены каждого контракта по его карточке биржи; контракт
    без шага идёт с шагом из `values` (`replay_pieces`).
    """
    module = convert.strategy_settings(values)
    algorithm = convert.chosen_algorithm(values)
    known = steps or {}
    pieces = tuple(
        replace(piece, price_step=known[piece.symbol]) if piece.symbol in known else piece
        for piece in stitch.pieces
    )
    return await replay_pieces(
        pieces, lambda: algorithm.build(module), engine,
        convert.run_costs(values), stitch.notes,
    )


def as_history(stitched: StitchedRun, costs: Costs) -> HistoryRun:
    """Итог по кускам — одним `HistoryRun`, который окно уже умеет показывать."""
    return HistoryRun(
        deals=stitched.deals,
        plans=tuple(plan for one in stitched.pieces for plan in one.run.plans),
        fills=tuple(fill for one in stitched.pieces for fill in one.run.fills),
        # Точки средней на барах прогрева не показываются: там на графике
        # прежний контракт, и линия нового легла бы на чужие цены.
        average=tuple(
            point
            for one in stitched.pieces
            for point in one.run.average
            if point[0] >= _midnight(one.piece.since)
        ),
        journal=stitched.journal,
        summary=stitched.summary,
        position=stitched.position,
        halted=stitched.halted,
        bars=sum(len(one.piece.body) for one in stitched.pieces),
        costs=costs,
        # Порядок у кусков один — из того же набора окна (`request_of`).
        # Бары без минуток — суммой по кускам: потерянный здесь счёт
        # означал бы отчёт склейки, молчащий о свечах по размаху.
        minute_order=next(
            (one.run.minute_order for one in stitched.pieces
             if one.run.minute_order is not None),
            None,
        ),
        bars_without_minutes=sum(one.run.bars_without_minutes for one in stitched.pieces),
        # Выходы по времени с предельной ценой — суммой по кускам. Потерянный
        # здесь счёт убрал бы из допущений склейки неисполненную заявку,
        # остановившую робота (правило 13).
        limit_exits=sum((one.run.limit_exits for one in stitched.pieces), LimitExits()),
        # Ждущие заявки — только у последнего куска и только без стыка: стык
        # закрывает позицию, и заявки прежних кусков не исполнятся никогда.
        waiting=_waiting(stitched),
    )


def before_current(stitch: Stitch) -> Stitch | None:
    """Куски до текущего контракта — расчёт для показа при живом ходе. `None` — их нет.

    Текущий контракт (последний кусок) ведёт живой наблюдатель, один
    непрерывный движок (решение 0033), и его здесь не считают. От его куска
    остаётся одна первая свеча — только чтобы прежний кусок закрылся
    на стыке по правилу прогона по истории (0061 §6: закрытие — по закрытию
    последнего бара старого контракта, при наличии следующего непустого
    куска). Решения на этой свече лежат после рубежа, и показ их снимает
    (`contract_view.add_before`).
    """
    *older, current = stitch.pieces
    if not current.body or not any(piece.body for piece in older):
        return None
    return Stitch(
        pieces=(*older, replace(current, body=current.body[:1])),
        notes=tuple(note for note in stitch.notes if note[0] < _midnight(current.since)),
    )


def shown_before(
    stitch: Stitch, history: HistoryRun, engine: EngineSettings, timeframe: Timeframe
) -> ChartData:
    """Что рисовать от расчёта прежних контрактов: метки, линии, средняя, затенение.

    Слой — «Прогноз» целиком: это расчёт, по склейке не торгуют (0049 §3),
    и исполнения модели второй меткой не рисуются — «Факт» на старом
    контракте только сделки счёта (решение 0076). Метка — полая фигура
    своего вида (`Marker.shaped`), а не окружность, как у живого прогноза:
    исполнения рядом нет, и окружность не говорила бы ни стороны, ни входа
    или выхода (просьба владельца счёта 25.12.2026 — сравнить расчёт
    со сделками счёта на глаз). Исполнение модели и итог в рублях —
    в подсказке (`_tip`). Линия сделки — пунктир от метки входа до метки
    выхода цветом результата (`_plan_path`). Затенение — по свечам прежних
    кусков, без первой свечи текущего (`before_current`).
    """
    found = pairs(history, ruble_per_point=engine.ruble_per_point)
    markers, _ = convert.markers_and_paths(
        history, found, reversal_entries(history.deals), timeframe,
        pending=convert.Unfilled.MISSED, simulation=True,
    )
    by_order = {pair.order_id: pair for pair in found}
    deals = {
        order_id: deal for deal in history.deals
        for order_id in (deal.entry_order_id, deal.exit_order_id)
    }
    older = [cast(MarketCandle, bar) for piece in stitch.pieces[:-1] for bar in piece.body]
    return ChartData(
        markers=tuple(
            replace(marker, shaped=True, tooltip=_tip(
                marker, by_order.get(marker.pair_id or ""), deals.get(marker.pair_id or ""),
                _symbol_at(stitch, marker.time),
            ))
            for marker in markers if marker.layer is Layer.PLAN
        ),
        paths=tuple(_plan_path(deal, by_order, timeframe) for deal in history.deals),
        average=convert.average_line(history.average, timeframe),
        shades=convert.shades_of(older, engine) if older else (),
    )


def rows_before(
    stitch: Stitch, stitched: StitchedRun, *, until: datetime
) -> tuple[TradeRow, ...]:
    """Сделки расчёта прежних контрактов → строки «Прогноз» в «Сделках», вне итога.

    Те же сделки, что полыми фигурами на графике (`shown_before`): без строк
    галочка «Прогноз» таблицу не фильтровала бы ничем (владелец счёта
    26.12.2026). Только входы до рубежа текущего контракта (`until`) — дальше
    ведёт живой наблюдатель. Сделка на стыке подписана «смена контракта»,
    как у прогона по склейке.
    """
    rows = relabel(
        tuple(convert.trade_row(deal) for deal in stitched.deals), seam_reason(stitched)
    )
    return tuple(
        replace(row, forecast=True, symbol=_symbol_at(stitch, row.entry_time))
        for row in rows
        if row.entry_time < until
    )


#: Сторона словами: вход, выход, сделка.
_SIDE_WORDS: Mapping[Side, tuple[str, str, str]] = {
    Side.LONG: ("Вход в лонг", "Выход из лонга", "лонг"),
    Side.SHORT: ("Вход в шорт", "Выход из шорта", "шорт"),
}


def _symbol_at(stitch: Stitch, moment: datetime) -> str:
    """Контракт, на чьём отрезке стоит метка: последний кусок, начавшийся не позже неё."""
    symbol = stitch.pieces[0].symbol
    for piece in stitch.pieces:
        if _midnight(piece.since) <= moment:
            symbol = piece.symbol
    return symbol


def _tip(marker: Marker, pair: Pair | None, deal: Deal | None, symbol: str) -> str:
    """Подсказка метки расчёта на старом контракте: сторона, исполнение модели, итог.

    На живом отрезке сторону показывает залитая метка исполнения рядом
    с полой; на старом её нет, и полая окружность без подсказки говорит
    только «здесь было решение». Владельцу счёта для сравнения со сделкой
    счёта нужны сторона, время и цена исполнения и результат сделки
    в рублях — комиссия отдельно (правило 4). Метка без сделки (расчёт без
    исполнения) оставляет подсказку `convert`.
    """
    if pair is None or pair.plan is None or pair.fill is None or deal is None:
        return marker.tooltip
    entry, exit_, side = _SIDE_WORDS[deal.side]
    what = entry if pair.plan.action is OrderAction.OPEN else exit_
    reason = "смена контракта" if deal.exit_reason is ExitReason.SERIES_END \
        else deal.exit_reason.label
    money = f"{fmt_result(deal.gross)}, комиссия не задана" if deal.net is None \
        else f"{fmt_result(deal.net)}, комиссия {fmt_money(deal.commission)} учтена"
    points = ("+" if deal.points > 0 else "−" if deal.points < 0 else "") \
        + fmt_level(abs(deal.points))
    till = fmt_time(deal.exit_time) if fmt_date(deal.exit_time) == fmt_date(deal.entry_time) \
        else fmt_datetime(deal.exit_time)
    return (
        f"Расчёт по истории {symbol} — заявок по нему не было\n"
        f"{what} (исполнение модели): {fmt_datetime(pair.fill.at)}, "
        f"{fmt_level(pair.fill.price)}\n"
        f"Сделка {side} {fmt_datetime(deal.entry_time)} → {till}: {points} пунктов, "
        f"{money}. Выход: {reason}"
    )


def _plan_path(deal: Deal, by_order: Mapping[str, Pair], timeframe: Timeframe) -> TradePath:
    """Линия сделки от метки входа до метки выхода, цветом результата после комиссии.

    Цвет — то, чего нет у пунктира живого прогноза: там результат показывает
    линия исполнения, здесь её нет. Конец без решения движка — закрытие
    на стыке (0061 §6, `_seam_deal`) —
    ставится по исполнению модели: иначе последняя сделка старого контракта
    осталась бы входом без выхода.
    """

    def end(order_id: str, moment: datetime, price: float) -> tuple[datetime, float]:
        pair = by_order.get(order_id)
        if pair is None or pair.plan is None:
            return convert.bar_open(moment, timeframe), price
        return convert.chart_time(pair.plan.decided_at, timeframe), pair.plan.price

    entry_time, entry_price = end(deal.entry_order_id, deal.entry_time, deal.entry_price)
    exit_time, exit_price = end(deal.exit_order_id, deal.exit_time, deal.exit_price)
    return TradePath(
        entry_time=entry_time, entry_price=entry_price,
        exit_time=exit_time, exit_price=exit_price,
        side=ChartSide(deal.side.value), layer=Layer.PLAN,
        profitable=(deal.net if deal.net is not None else deal.gross) > 0,
    )


def _waiting(stitched: StitchedRun) -> tuple[str, ...]:
    """Заявки, ждущие открытия бара, у склейки — те же правила, что у позиции."""
    last = stitched.pieces[-1] if stitched.pieces else None
    return () if last is None or last.seam is not None else last.run.waiting


def _neighbours(stitched: StitchedRun) -> list[str]:
    """На каждый кусок — контракт, в который после него перешёл прогон; «» — не перешёл.

    Одно правило соседа для подписи сделки и для отчёта — и то же, что
    у строки журнала о стыке (`backtest.stitched.replay_pieces`): в
    `StitchedRun.pieces` только прогнанные куски, пустой туда не попадает,
    значит следующий элемент — это следующий непустой кусок.
    """
    runs = stitched.pieces
    return [one.piece.symbol for one in runs[1:]] + [""] * bool(runs)


def seam_reason(stitched: StitchedRun) -> dict[int, str]:
    """Место сделки в `deals` → подпись «смена контракта MXU6 → MXZ6»."""
    labels: dict[int, str] = {}
    place = 0
    for one, following in zip(stitched.pieces, _neighbours(stitched), strict=True):
        place += len(one.run.deals)
        if one.seam is not None:
            labels[place] = f"смена контракта {one.piece.symbol} → {following}"
            place += 1
    return labels


def relabel(rows: Sequence[TradeRow], labels: dict[int, str]) -> tuple[TradeRow, ...]:
    """Строки сделок с подписью стыка вместо «конец поданного отрезка»."""
    return tuple(
        replace(row, exit_reason=labels[place]) if place in labels else row
        for place, row in enumerate(rows)
    )


def lines(stitched: StitchedRun) -> tuple[str, ...]:
    """Итог словами: общий, по контрактам, затем строка на каждый стык.

    Строка закрытия на стыке — та же, что в журнале решений
    (`backtest.stitched._seam_entry`), а не второй её пересказ. Стык без
    позиции тоже назван: иначе по отчёту не видно, где сменился контракт.
    """
    made = list(stitched_lines(stitched))
    closed = [
        f"{entry.event}. {entry.reason}."
        for entry in stitched.journal
        if entry.event.startswith("Смена контракта")
    ]
    for number, (old, following) in enumerate(
        zip(stitched.pieces, _neighbours(stitched), strict=True)
    ):
        if old.seam is None and following:
            new = stitched.pieces[number + 1]
            made.append(
                f"Смена контракта {old.piece.symbol} → {following} "
                f"с {new.piece.since:%d.%m.%Y}: к стыку позиции не было."
            )
    return (*made, *closed)
