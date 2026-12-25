"""Решение 0075: плановое время плюс дополнительное — окна даты, стык, оба стопа.

Сценарии идут через `Engine` и производственную модель исполнения
(`NextOpenExecutor` — это `backtest.ExecutionModel`), то есть тем же путём,
что прогон по истории; бой отличается только исполнителем за портом.

Случаи — список «Что сломается» миниплана F-003, пункты 1–4. Пятый (старый
файл настроек) — у хранения, седьмой — проверка-образец.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import date, time

from backtest import Costs
from engine import Engine, EngineSettings, ExtraWindow, Mode, Reversal, TradingWindow
from strategies import Intent
from tests.engine_helpers import NextOpenExecutor, ScriptedStrategy, candle, decision

PRICE = 210_000.0
MORNING = TradingWindow(time(10, 5), time(11, 0))
EVENING = ExtraWindow(time(18, 0), time(19, 0))
#: Переворот «через свечу», тейка нет, выход по концу окна — по рынку.
PLAIN = EngineSettings(
    mode=Mode.REVERSE, window=MORNING, reversal=Reversal.THROUGH_BAR,
    take_profit=False, stop_after_take_profit=False, close_on_time_end=True,
)

#: Свеча сценария: (день, час, минута начала, намерение, цена закрытия).
Bar = tuple[int, int, int, Intent, float]


def _run(settings: EngineSettings, bars: Sequence[Bar], *, month: int = 6):
    """Прогнать свечи сценария через движок и модель исполнения прогона."""
    strategy = ScriptedStrategy([decision(intent, close=price) for *_at, intent, price in bars])
    engine = Engine(strategy, settings)
    executor = NextOpenExecutor(costs=Costs(commission_per_side=17.0))

    async def scenario() -> None:
        for day, hour, minute, _intent, price in bars:
            await engine.on_market_candle(
                candle(hour, minute, close=price, day=day, month=month), executor
            )

    asyncio.run(scenario())
    return engine, executor


def _span(day: int, start: tuple[int, int], end: tuple[int, int], intent: Intent,
          price: float = PRICE) -> list[Bar]:
    """Пятиминутки дня `day` с началом от `start` до `end` включительно."""
    first, last = start[0] * 60 + start[1], end[0] * 60 + end[1]
    return [
        (day, minute // 60, minute % 60, intent, price)
        for minute in range(first, last + 1, 5)
    ]


def _entries(engine: Engine, executor: NextOpenExecutor) -> list[tuple[int, int]]:
    """Часы и минуты всех входов: закрытых сделок и позиции, открытой в конце."""
    times = [deal.entry_time for deal in executor.deals]
    if engine.state.position is not None:
        times.append(engine.state.position.entry_time)
    return [(moment.hour, moment.minute) for moment in times]


def test_extra_time_every_working_day_trades_in_the_evening_and_leaves_at_its_end() -> None:
    """Случай 1: 18:00–19:00 «по рабочим дням» — вход в 18:05, выход по концу окна в 19:00.

    Сломается проводка окон даты (движок смотрит только плановое) → владелец
    счёта добавил вечер, а прогон на истории и бой вечером молчат.
    Сломается выход по концу окна дополнительного времени → позиция с вечера
    остаётся на ночь. Контроль — те же свечи без дополнительного времени:
    сделок нет. Выход по концу окна, за которым есть ещё одно, — тест ниже.
    """
    bars = _span(19, (17, 50), (19, 0), Intent.LONG)

    _engine, executor = _run(PLAIN.replace(extra_windows=(EVENING,)), bars)
    (deal,) = executor.deals
    assert (deal.entry_time.hour, deal.entry_time.minute) == (18, 5), deal
    assert (deal.exit_time.hour, deal.exit_time.minute) == (19, 0), deal
    assert deal.exit_reason == "window_end", deal

    control, without = _run(PLAIN, bars)
    assert without.deals == [], without.deals
    assert control.state.position is None


def test_a_morning_position_leaves_at_the_end_of_the_morning_window_not_in_the_evening() -> None:
    """Выход по концу **каждого** окна: утренняя позиция закрыта в 11:00, хотя вечер впереди.

    Решение 0075, п. 5. Сломается (выход только по концу последнего окна
    дня) → позиция, открытая утром, держится все часы между окнами, когда
    робот не торгует, и закрывается только в 19:00: владелец счёта выбрал
    «закрывать в конце окна», а несёт риск весь день. Вечер — новый вход
    в 18:05, а не продолжение утренней позиции.
    """
    bars = [
        *_span(19, (10, 0), (11, 0), Intent.LONG),
        *_span(19, (17, 50), (19, 0), Intent.LONG),
    ]

    _engine, executor = _run(PLAIN.replace(extra_windows=(EVENING,)), bars)
    moves = [
        (deal.entry_time.hour, deal.exit_time.hour, deal.exit_time.minute, deal.exit_reason)
        for deal in executor.deals
    ]
    assert moves == [(10, 11, 0, "window_end"), (18, 19, 0, "window_end")], executor.deals


def test_touching_windows_merge_and_there_is_no_exit_at_the_seam() -> None:
    """Случай 2: 09:30–11:30 и 11:30–13:00 — одно окно, в 11:30 выхода нет.

    Сломается слияние стыкующихся окон → свеча, закрывшаяся в 11:30, не попадёт
    ни в одно (границы строгие), робот выйдет и войдёт заново — владелец
    счёта заплатит две комиссии ни за что. Контроль — плановое без
    дополнительного: в 11:30 выход по концу окна есть.
    """
    planned = TradingWindow(time(9, 30), time(11, 30))
    seam = PLAIN.replace(window=planned, extra_windows=(ExtraWindow(time(11, 30), time(13, 0)),))
    bars = _span(19, (11, 15), (11, 45), Intent.LONG)

    engine, executor = _run(seam, bars)
    assert executor.deals == [], executor.deals
    assert engine.state.position is not None, "позиция не открылась — тесту нечего проверять"

    _control, alone = _run(PLAIN.replace(window=planned), bars)
    assert [deal.exit_reason for deal in alone.deals] == ["window_end"], alone.deals


def test_a_take_in_the_morning_does_not_close_the_evening_window() -> None:
    """Случай 3, тейк: «стоп после тейка» держится до конца утреннего окна, вечер входит.

    Сломается метка окна у тейка (останется дата) → после утреннего тейка
    вечернее время, ради которого владелец счёта его добавлял, молчит до утра.
    Сломается сама остановка → после тейка робот входит снова в то же утро.
    """
    settings = PLAIN.replace(
        extra_windows=(EVENING,), take_profit=True, take_profit_percent=0.5,
        stop_after_take_profit=True,
    )
    above = PRICE * 1.006
    bars = [
        (19, 10, 5, Intent.LONG, PRICE),
        (19, 10, 10, Intent.LONG, PRICE),
        *_span(19, (10, 15), (10, 40), Intent.LONG, above),
        *_span(19, (18, 0), (18, 20), Intent.LONG, above),
    ]

    engine, executor = _run(settings, bars)
    morning = [deal for deal in executor.deals if deal.entry_time.hour == 10]
    assert [deal.exit_reason for deal in morning] == ["take"], executor.deals
    # Входы — и закрытые сделки, и открытая позиция: позиция, взятая утром
    # после тейка, доживает до вечера открытой, и «позиция есть» не отличило бы
    # её от вечернего входа (мутация «стоп не держит» проходила, 25.12.2026).
    assert _entries(engine, executor) == [(10, 10), (18, 5)], executor.deals


def test_a_loss_in_the_morning_does_not_close_the_evening_window() -> None:
    """Случай 3, убыток: «первый убыток — стоп» держится до конца утреннего окна.

    Сломается различение окон одной даты (метка без границ) → утренний
    убыток закрывает и вечер. Сломается сама остановка → после убытка робот
    в то же утро входит снова.
    """
    settings = PLAIN.replace(extra_windows=(EVENING,), stop_after_loss=True)
    loss = PRICE - 100
    bars = [
        (19, 10, 5, Intent.LONG, PRICE),
        (19, 10, 10, Intent.SHORT, PRICE),
        *_span(19, (10, 15), (10, 40), Intent.SHORT, loss),
        *_span(19, (18, 0), (18, 20), Intent.SHORT, loss),
    ]

    engine, executor = _run(settings, bars)
    morning = [deal for deal in executor.deals if deal.entry_time.hour == 10]
    assert [deal.exit_reason for deal in morning] == ["signal"], executor.deals
    assert morning[0].exit_price < morning[0].entry_price, "выход не в убыток"
    assert _entries(engine, executor) == [(10, 10), (18, 5)], executor.deals


def test_one_time_extra_time_does_not_repeat_the_next_day() -> None:
    """Случай 4: «один раз» на 28.12 — 29.12 в эти часы сделок нет.

    Сломается дата у разового времени (оно станет повторяющимся) → робот
    торгует вечером каждый день, хотя владелец счёта просил один вечер.
    """
    once = PLAIN.replace(extra_windows=(ExtraWindow(time(18, 0), time(19, 0), date(2026, 12, 28)),))
    bars = [
        *_span(28, (17, 55), (19, 0), Intent.LONG),
        *_span(29, (17, 55), (19, 0), Intent.LONG),
    ]

    engine, executor = _run(once, bars, month=12)
    assert [deal.entry_time.day for deal in executor.deals] == [28], executor.deals
    assert engine.state.position is None
