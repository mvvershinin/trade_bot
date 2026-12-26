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
from datetime import date, datetime, time

import pytest

from backtest import Costs
from engine import (
    MSK,
    DayMarks,
    DayRecord,
    Engine,
    EngineSettings,
    ExtraWindow,
    Mode,
    Reversal,
    SkippedWindow,
    TradingWindow,
)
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


def _run(
    settings: EngineSettings, bars: Sequence[Bar], *, month: int = 6,
    day_before: DayRecord | None = None,
):
    """Прогнать свечи сценария через движок и модель исполнения прогона.

    `day_before` — день до запуска (`Engine.on_day`), принятый до первой свечи,
    как после перезапуска программы посреди дня.
    """
    strategy = ScriptedStrategy([decision(intent, close=price) for *_at, intent, price in bars])
    engine = Engine(strategy, settings)
    if day_before is not None:
        engine.on_day(day_before, at=datetime(2026, month, bars[0][0], 15, 0, tzinfo=MSK))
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


#: Пятница 19.06.2026, суббота 20.06.2026, вторник 23.06.2026.
FRIDAY, SATURDAY, TUESDAY = 19, 20, 23


def test_one_time_extra_time_on_a_saturday_makes_it_trading_until_removed() -> None:
    """Ответ 25.12.2026: разовое время делает день торговым, пока оно есть.

    Сломается правило дня (останется «отметку ставит окно») → разовое
    18:00–19:00 на субботу без отметки календаря молчит: владелец счёта
    добавил время, а робот в субботу не выходит. Удалили время — суббота
    снова выходной: тех же свечей без него — ни одной сделки, хотя отметок
    календаря нет ни в одном прогоне.
    """
    once = ExtraWindow(time(18, 0), time(19, 0), date(2026, 6, SATURDAY))
    bars = _span(SATURDAY, (17, 55), (19, 0), Intent.LONG)

    engine, executor = _run(PLAIN.replace(extra_windows=(once,)), bars)
    assert _entries(engine, executor) == [(18, 5)], executor.deals
    assert [deal.exit_reason for deal in executor.deals] == ["window_end"], executor.deals

    removed, without = _run(PLAIN, bars)
    assert _entries(removed, without) == [], without.deals


def test_one_time_extra_time_on_a_day_the_owner_took_off_trades() -> None:
    """Решение 0075, п. 3: разовое время на снятый владельцем вторник — вторник торгует.

    Сломается порядок правил (разовое время ниже «вы пометили день
    нерабочим») → владелец счёта снял вторник, потом добавил на него вечер,
    а робот молчит. Контроль — тот же снятый вторник без разового времени:
    сделок нет, отметка владельца в силе.
    """
    off = DayMarks.of({date(2026, 6, TUESDAY): False})
    once = ExtraWindow(time(18, 0), time(19, 0), date(2026, 6, TUESDAY))
    bars = _span(TUESDAY, (17, 55), (19, 0), Intent.LONG)

    engine, executor = _run(PLAIN.replace(calendar=off, extra_windows=(once,)), bars)
    assert _entries(engine, executor) == [(18, 5)], executor.deals

    control, without = _run(PLAIN.replace(calendar=off), bars)
    assert _entries(control, without) == [], without.deals


def test_one_time_extra_time_on_a_day_the_exchange_closed_does_not_trade() -> None:
    """Решение 0075, п. 3: «биржа сильнее» — разовое время на закрытый биржей вторник молчит.

    Сломается порядок правил (разовое время выше «биржа не работает») →
    робот шлёт заявки в день, когда биржа их не примет: отказ за отказом
    на каждой свече окна. Контроль — тот же вторник без отметки биржи:
    вход в 18:05, то есть молчание дал именно день биржи, а не что-то ещё.
    Сверка порядка правил со списком (`test_engine_window.py`) этого
    не стережёт: она зеленеет, если список поменяли вместе с кодом.
    """
    closed = DayMarks.of({date(2026, 6, TUESDAY): False})
    once = ExtraWindow(time(18, 0), time(19, 0), date(2026, 6, TUESDAY))
    bars = _span(TUESDAY, (17, 55), (19, 0), Intent.LONG)

    engine, executor = _run(PLAIN.replace(exchange_days=closed, extra_windows=(once,)), bars)
    assert _entries(engine, executor) == [], executor.deals

    control, opened = _run(PLAIN.replace(extra_windows=(once,)), bars)
    assert _entries(control, opened) == [(18, 5)], opened.deals


@pytest.mark.parametrize(
    ("day", "calendar"),
    [
        (SATURDAY, DayMarks.of({})),
        (TUESDAY, DayMarks.of({date(2026, 6, TUESDAY): False})),
    ],
    ids=["saturday", "tuesday-taken-off"],
)
def test_repeating_extra_time_does_not_make_a_day_off_trading(
    day: int, calendar: DayMarks,
) -> None:
    """Решение 0075, п. 3: «Повторять по рабочим дням» — только в торговые дни.

    Торговым день делает только **разовое** время этой даты. Сломается
    (повторяющееся тоже считается временем дня) → владелец счёта добавил
    вечер «по рабочим дням», а робот торгует каждую субботу и воскресенье
    и в дни, которые он снимал с торговли, — вечером и в плановое время.
    Контроль — та же пятница с тем же временем: вход в 18:05.
    """
    settings = PLAIN.replace(calendar=calendar, extra_windows=(EVENING,))

    engine, executor = _run(settings, _span(day, (17, 55), (19, 0), Intent.LONG))
    assert _entries(engine, executor) == [], executor.deals

    control, friday = _run(settings, _span(FRIDAY, (17, 55), (19, 0), Intent.LONG))
    assert _entries(control, friday) == [(18, 5)], friday.deals


def test_a_take_before_the_first_window_closes_that_window_not_the_evening() -> None:
    """Решение 0075, п. 6: тейк до первого окна даты — этому окну, а не последнему.

    Позиция с вечера четверга осталась на ночь («закрывать в конце окна»
    снято), тейк исполнился в пятницу в 09:00, до утреннего окна. Сломается
    (тейк отнесён к другому окну даты) → утром робот входит снова, хотя
    «стоп после тейка» включён, а вечер, который должен начаться заново,
    так и проходит с утренней позицией. Должно быть: утром входов нет,
    вечером — вход в 18:05.
    """
    settings = PLAIN.replace(
        extra_windows=(EVENING,), take_profit=True, take_profit_percent=0.5,
        stop_after_take_profit=True, close_on_time_end=False,
    )
    above = PRICE * 1.006
    thursday = FRIDAY - 1
    bars = [
        *_span(thursday, (18, 0), (18, 20), Intent.LONG, PRICE),
        (FRIDAY, 9, 0, Intent.LONG, above),
        *_span(FRIDAY, (10, 5), (10, 55), Intent.LONG, above),
        *_span(FRIDAY, (18, 0), (18, 20), Intent.LONG, above),
    ]

    engine, executor = _run(settings, bars)
    taken = [
        (deal.exit_time.day, deal.exit_time.hour, deal.exit_time.minute)
        for deal in executor.deals if deal.exit_reason == "take"
    ]
    assert taken == [(FRIDAY, 9, 0)], executor.deals
    entered = [deal.entry_time for deal in executor.deals]
    if engine.state.position is not None:
        entered.append(engine.state.position.entry_time)
    assert [(moment.day, moment.hour, moment.minute) for moment in entered] == [
        (thursday, 18, 5), (FRIDAY, 18, 5),
    ], executor.deals


def test_a_take_right_after_the_morning_window_does_not_close_the_evening() -> None:
    """Ответ 25.12.2026: тейк вне окон — окну, которое только что кончилось.

    Находка `/risk` №3: тейк исполнился в 11:30:02, пока снимался тейк для
    выхода по концу утра. Здесь тот же момент — тейк в свече, открывшейся
    ровно в конце утреннего окна (позиция осталась: «закрывать в конце окна»
    снято). Сломается (тейк отнесён к следующему окну) → вечер, который
    владелец счёта добавил, после утреннего тейка молчит, хотя он сказал
    «следующее окно начинается заново».
    """
    settings = PLAIN.replace(
        extra_windows=(EVENING,), take_profit=True, take_profit_percent=0.5,
        stop_after_take_profit=True, close_on_time_end=False,
    )
    above = PRICE * 1.006
    bars = [
        *_span(FRIDAY, (10, 5), (10, 55), Intent.LONG, PRICE),
        (FRIDAY, 11, 0, Intent.LONG, above),
        *_span(FRIDAY, (18, 0), (18, 20), Intent.LONG, above),
    ]

    engine, executor = _run(settings, bars)
    taken = [deal for deal in executor.deals if deal.exit_reason == "take"]
    assert [(deal.exit_time.hour, deal.exit_time.minute) for deal in taken] == [(11, 0)], (
        executor.deals
    )
    assert _entries(engine, executor) == [(10, 10), (18, 5)], executor.deals


def test_a_take_in_the_first_evening_candle_closes_the_evening() -> None:
    """Тейк в свече, открывшейся ровно в начале вечера, — тейк вечернего окна.

    Позиция с утра осталась («закрывать в конце окна» снято), тейк исполнился
    в 18:00–18:05: эта свеча закрывается уже в окне 18:00–19:00. Сломается
    (момент начала окна отнесён к кончившемуся утру) → после тейка робот
    в тот же вечер входит снова, хотя «стоп после тейка» включён.
    """
    settings = PLAIN.replace(
        extra_windows=(EVENING,), take_profit=True, take_profit_percent=0.5,
        stop_after_take_profit=True, close_on_time_end=False,
    )
    above = PRICE * 1.006
    bars = [
        *_span(FRIDAY, (10, 5), (11, 0), Intent.LONG, PRICE),
        *_span(FRIDAY, (18, 0), (18, 20), Intent.LONG, above),
    ]

    engine, executor = _run(settings, bars)
    taken = [deal for deal in executor.deals if deal.exit_reason == "take"]
    assert [(deal.exit_time.hour, deal.exit_time.minute) for deal in taken] == [(18, 0)], (
        executor.deals
    )
    assert _entries(engine, executor) == [(10, 10)], executor.deals


def test_the_same_extra_time_in_another_order_is_not_a_change() -> None:
    """`/review` №7: то же дополнительное время в другом порядке — не изменение.

    Окно календаря собирает список в своём порядке. Сломается упорядочение
    → «Готово» без единой правки пишет в журнал «Настройки изменены»,
    и владелец счёта ищет, что поменялось.
    """
    once = ExtraWindow(time(18, 0), time(19, 0), date(2026, 12, 28))
    daily = ExtraWindow(time(13, 0), time(14, 0))
    before = PLAIN.replace(extra_windows=(once, daily))
    after = PLAIN.replace(extra_windows=(daily, once))

    assert after.changes_from(before) == []


@pytest.mark.parametrize(
    ("taken_at", "entries"),
    [
        (datetime(2026, 6, FRIDAY, 10, 40, tzinfo=MSK), [(18, 5)]),
        (None, []),
    ],
    ids=["moment-known", "old-record-date-only"],
)
def test_a_restart_after_a_morning_take_still_trades_in_the_evening(
    taken_at: datetime | None, entries: list[tuple[int, int]],
) -> None:
    """`/review` №1, `/risk` №4: перезапуск в 15:00 после тейка в 10:40 — вечер входит.

    Сломается проводка момента тейка из базы (останется одна дата) →
    владелец счёта перезапустил программу днём, и добавленный вечер молчит
    до завтра, хотя без перезапуска робот вечером вошёл бы. Старая запись
    без момента — прежнее поведение: тейк закрывает всю дату.
    """
    settings = PLAIN.replace(
        extra_windows=(EVENING,), take_profit=True, take_profit_percent=0.5,
        stop_after_take_profit=True,
    )
    day = date(2026, 6, FRIDAY)
    record = DayRecord(day=day, take_profit_date=day, take_profit_at=taken_at)
    bars = _span(FRIDAY, (18, 0), (18, 20), Intent.LONG)

    engine, executor = _run(settings, bars, day_before=record)
    assert _entries(engine, executor) == entries, executor.deals


def test_a_window_ending_after_23_is_refused_with_words() -> None:
    """Ответ 25.12.2026: конец окна — не позже 23:00 МСК; 23:30 не принимается.

    Сломается проверка → «Применить» принимает окно до 23:30, свечи после
    его конца в тот день нет, выход по концу окна не случается, и позиция
    молча ночует, в пятницу — на выходные. Ровно 23:00 принимается: это
    граница, названная владельцем счёта.
    """
    late = ExtraWindow(time(22, 0), time(23, 30))
    with pytest.raises(ValueError, match=r"дополнительное время 22:00–23:30.*позже 23:00"):
        PLAIN.replace(extra_windows=(late,))
    with pytest.raises(ValueError, match=r"плановое время 18:00–23:30"):
        PLAIN.replace(window=TradingWindow(time(18, 0), time(23, 30)))

    edge = PLAIN.replace(
        window=TradingWindow(time(9, 30), time(23, 0)),
        extra_windows=(ExtraWindow(time(22, 0), time(23, 0)),),
    )
    assert edge.window.end == time(23, 0)


# ---------------------------------------------------------------------------
# Время, убранное на одну дату (решение 0075, п. 10; просьба владельца 25.12.2026)
# ---------------------------------------------------------------------------
#
# Пятница 19.06.2026 — дата, с которой убирают; понедельник 22.06 — контроль:
# убранное на пятницу обязано действовать в понедельник как обычно.

MONDAY = 22


def test_the_planned_time_removed_from_one_date_does_not_open_on_it() -> None:
    """Плановое время убрано на пятницу — в пятницу входа утром нет, вечер остаётся.

    Сломается снятие планового (убранное всё равно открывает окно) → робот
    войдёт в 10:10 в день, где владелец счёта плановое время убрал.
    Сломается дата (убирается со всех дней) → в понедельник утром тоже
    тишина. Вечернее повторяющееся в пятницу остаётся: убрано только плановое.
    """
    settings = PLAIN.replace(
        extra_windows=(EVENING,),
        skipped_windows=(SkippedWindow(date(2026, 6, FRIDAY), time(10, 5), time(11, 0)),),
    )
    bars = [
        *_span(FRIDAY, (10, 0), (11, 0), Intent.LONG),
        *_span(FRIDAY, (17, 55), (19, 0), Intent.LONG),
        *_span(MONDAY, (10, 0), (11, 0), Intent.LONG),
    ]

    engine, executor = _run(settings, bars)
    entries = [(deal.entry_time.day, deal.entry_time.hour) for deal in executor.deals]
    if engine.state.position is not None:
        moment = engine.state.position.entry_time
        entries.append((moment.day, moment.hour))
    assert entries == [(FRIDAY, 18), (MONDAY, 10)], executor.deals


def test_the_repeating_time_removed_from_one_date_stays_on_the_other_days() -> None:
    """Вечер убран на пятницу — в пятницу вечером входа нет, в понедельник есть.

    Сломается (убранное повторяющееся снимается со всех дней) → вечернее
    окно исчезает из каждого дня, хотя владелец счёта убрал его на одну дату.
    Сломается снятие вовсе → в пятницу вечером вход, которого владелец
    не хотел. Утро пятницы торгует: плановое не убиралось.
    """
    settings = PLAIN.replace(
        extra_windows=(EVENING,),
        skipped_windows=(SkippedWindow(date(2026, 6, FRIDAY), time(18, 0), time(19, 0)),),
    )
    bars = [
        *_span(FRIDAY, (10, 0), (11, 0), Intent.LONG),
        *_span(FRIDAY, (17, 55), (19, 0), Intent.LONG),
        *_span(MONDAY, (17, 55), (19, 0), Intent.LONG),
    ]

    engine, executor = _run(settings, bars)
    entries = [(deal.entry_time.day, deal.entry_time.hour) for deal in executor.deals]
    if engine.state.position is not None:
        moment = engine.state.position.entry_time
        entries.append((moment.day, moment.hour))
    assert entries == [(FRIDAY, 10), (MONDAY, 18)], executor.deals


def test_a_date_with_all_time_removed_is_a_day_off_for_the_held_position() -> None:
    """С пятницы убрано всё время — позиция четверга закрывается в четверг, как перед выходным.

    Сломается правило дня (дата без окон останется торговой) → позиция
    при выключенном «закрывать в конце окна» ночует в пятницу, где у робота
    нет ни одного окна, чтобы её закрыть, — и дальше на выходные.
    Контроль — те же свечи без убранного времени: позиция остаётся открытой.
    """
    thursday = 18
    settings = PLAIN.replace(
        close_on_time_end=False,
        skipped_windows=(SkippedWindow(date(2026, 6, FRIDAY), time(10, 5), time(11, 0)),),
    )
    bars = _span(thursday, (10, 0), (11, 10), Intent.LONG)

    engine, executor = _run(settings, bars)
    assert [deal.exit_reason for deal in executor.deals] == ["non_trading_day"], executor.deals
    assert engine.state.position is None

    control, kept = _run(settings.replace(skipped_windows=()), bars)
    assert kept.deals == [] and control.state.position is not None, kept.deals
