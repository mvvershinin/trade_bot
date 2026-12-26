"""Переводы между слоями. Ни одного решения — только перекладка значений.

`app/` — сборка и проводка (ARCHITECTURE.md §2). Ответ на вопрос «войдёт ли
робот сейчас» здесь не живёт и жить не может: сюда приходят готовые сделки,
готовые строки журнала и готовые числа, а отсюда уходят объекты `ui.models`.

Почему перевод отдельным модулем и почему он **явный**
------------------------------------------------------
Три границы, на каждой из которых молчаливая подмена уже стоила проекту времени:

1. **Свеча.** Движок считает по времени **закрытия** свечи (граница торгового
   окна, ARCHITECTURE.md §6), а ось графика размечена **открытиями**: свеча
   подписывается началом своего интервала, как в терминале брокера. Перевод
   одного соглашения в другое живёт здесь и только здесь — `window_candle`
   для свечи, `chart_time` для времени, пришедшего из движка, `bar_open`
   для момента внутри бара. Пока перевода не было, весь график вместе
   с метками стоял на бар правее, чем у брокера (B-008).

   ⚠️ Сдвиг обязан быть **одинаковым для всех рядов графика** — свечей,
   средней, меток, линий сделок и полос затенения. Сдвинуть один ряд и забыть
   другой хуже, чем не сдвигать ничего: картинка останется цельной на вид,
   а метки встанут не на свои свечи. Поэтому в `ChartData` не попадает
   ни одно время, не прошедшее через функции этого модуля.

2. **Настройки.** `ui.models.Settings` и `engine.EngineSettings` — разные
   наборы полей с разными именами. Перевод собирается **перечислением полей**,
   а не `replace(**словарь)`: через `replace` в движок проходят поля, которых
   в окне нет (`close_wait_bars`, `ruble_per_point`), и меняют поведение, не
   попадая ни в одну строку журнала изменений.

3. **Строки окна настроек.** `SettingsDialog.values()` отдаёт таймфрейм
   произвольной строкой, а инструмент — хоть пустой строкой: поле ввода
   ничего не проверяет. Разбор здесь **громкий**: `SettingsRefused`
   с человеческой фразой. Молчаливая подмена умолчанием («не разобрали —
   возьмём пять минут») переезжает на слой ниже и всплывает как «робот
   торгует не тем инструментом».
"""

from __future__ import annotations

import dataclasses
import enum
import functools
import math
import typing
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from itertools import chain
from typing import Any, Final

from app.fact import LiveLimits
from backtest import Costs, Deal, HistoryRun, MinuteOrder, Pair, Plan, headline
from engine import (
    DayMarks,
    DayRule,
    EngineSettings,
    ExitReason,
    JournalEntry,
    JournalLevel,
    OrderAction,
    OrderRequest,
    Reversal,
    TimeExitOrder,
    TradingWindow,
    close_time,
    day_verdict,
    extra_windows_label,
    window_at,
)
from engine import Mode as EngineMode
from engine import Side as EngineSide
from market import Candle as MarketCandle
from market import DecisionLevel as StoredDecisionLevel
from market import (
    DecisionPhase,
    DecisionRecord,
    JournalSession,
    OrderKind,
    OrderRecord,
    StoredDecision,
    StoredTrade,
    Timeframe,
    TradeRecord,
    bar_start,
)
from market import RunOrigin as StoredRunOrigin
from market import TradeSide as StoredTradeSide
from strategies import StrategySettings, registry
from ui.backend import SettingsDiff
from ui.formatting import (
    fmt_datetime,
    fmt_money,
    fmt_number,
    fmt_price,
    # ПРЕДОХРАНИТЕЛЬ ВЫКЛЮЧЕН НА ЭТАПЕ (D-113): `fmt_volume` держал потолок
    # объёма и других потребителей в этом файле не имеет.
    # fmt_volume,
    to_msk,
)
from ui.models import (
    EXPIRY_HALT_DAYS_LIMITS,
    FIELD_CAPTIONS,
    LIVE_LATER,
    LIVE_LIMITS_BOUNDS,
    TIME_EXIT_LIMIT_PCT_LIMITS,
    TOKEN_WARN_DAYS_LIMITS,
    AfterTakeProfit,
    AlgorithmDemand,
    AlgorithmOption,
    BacktestReport,
    BacktestRequest,
    Candle,
    DecisionLevel,
    DecisionRow,
    Layer,
    LinePoint,
    LiveUnit,
    Marker,
    MarkerKind,
    MinutePriceOrder,
    Mode,
    ReversalMoment,
    RunAssumption,
    RunOrigin,
    Settings,
    Shade,
    ShadeKind,
    Side,
    TimeExitKind,
    TradePath,
    TradeRow,
    TradesSummary,
    live_limit_fits,
    live_limit_rule,
)
from ui.trade_story import OrderStep, Phase, TradeStory

__all__ = [
    "BROKER_TRAILING",
    "AtBroker",
    "MONEY_FIELDS",
    "SettingsRefused",
    "TIMEFRAMES",
    "timeframe_of",
    "instrument_of",
    "engine_settings",
    "strategy_settings",
    "strategy_rule",
    "rule_of",
    "rule_headline_of",
    "rule_changes",
    "algorithms",
    "chosen_algorithm",
    # Требования алгоритма к общим настройкам программы: отказ на границе
    # применения. Зовётся портом, а не из `engine_settings` — разбор в самой
    # функции.
    "settled",
    "retired_line",
    "strategy_title",
    "run_costs",
    "minute_order_of",
    "minute_bar_limit_of",
    "live_limits",
    "window_changes",
    "guard_changes",
    "all_changes",
    "settings_diff",
    "mode_of",
    "side_of",
    "average_label",
    "window_candle",
    "decision_row",
    "trade_row",
    "decision_record",
    "trade_record",
    "order_record",
    "order_words",
    "level_hit_record",
    "TradeLinks",
    "row_of_decision_record",
    "trade_story",
    "row_of_stored_decision",
    "row_of_stored_trade",
    "origin_of_stored",
    "stored_origin",
    "trades_summary",
    "run_days",
    "run_assumptions",
    "run_report",
    "average_line",
    "shades_of",
    "markers_and_paths",
    "Unfilled",
    "bar_open",
    "chart_time",
]


class SettingsRefused(Exception):
    """Настройки окна не переводятся в настройки движка.

    Текст исключения показывается владельцу счёта как есть — значит он должен
    быть фразой, а не кодом, и должен говорить, что именно сделать.

    `field` — имя поля `Settings`, которое надо поменять, если отказ его
    знает: окно настроек показывает отказ у этого поля и открывает его
    вкладку. Пусто — поле не одно или неизвестно, и отказ идёт общей строкой.
    """

    def __init__(self, text: str, *, field: str = "") -> None:
        super().__init__(text)
        self.field = field


# ---------------------------------------------------------------------------
# Строки окна → значения слоёв
# ---------------------------------------------------------------------------

#: Подписи размеров свечи из окна настроек (`ui/settings_dialog.py`) и то,
#: что за ними стоит. Словарь здесь, а не в окне: окно про `market.Timeframe`
#: не знает, а движок про подписи — тем более.
TIMEFRAMES: dict[str, Timeframe] = {
    "1 минута": Timeframe(1),
    "5 минут": Timeframe(5),
    "15 минут": Timeframe(15),
    "30 минут": Timeframe(30),
    "1 час": Timeframe(60),
    "4 часа": Timeframe(240),
    "День": Timeframe(1440),
}


def timeframe_of(text: str) -> Timeframe:
    """Размер свечи по подписи из окна. Незнакомая подпись — отказ вслух."""
    try:
        return TIMEFRAMES[text.strip()]
    except KeyError:
        raise SettingsRefused(
            f"Размер свечи «{text}» программа не знает. Выберите один из: "
            + ", ".join(TIMEFRAMES)
        ) from None


def instrument_of(text: str) -> str:
    """Код инструмента. Пустое поле — отказ, а не «возьмём умолчание»."""
    value = text.strip()
    if not value:
        raise SettingsRefused(
            "Инструмент не заполнен. Впишите код фьючерса в настройках — "
            "например, MXU6."
        )
    return value


# ---------------------------------------------------------------------------
# Настройки окна → настройки движка и торгового модуля
# ---------------------------------------------------------------------------

_MODES: dict[Mode, EngineMode] = {
    Mode.OFF: EngineMode.OFF,
    Mode.REVERSE: EngineMode.REVERSE,
    Mode.LONG_ONLY: EngineMode.LONG_ONLY,
    Mode.SHORT_ONLY: EngineMode.SHORT_ONLY,
    Mode.CLOSE_ONLY: EngineMode.CLOSE_ONLY,
    Mode.ONE_ENTRY_A_DAY: EngineMode.ONE_ENTRY_A_DAY,
}

_REVERSALS: dict[ReversalMoment, Reversal] = {
    ReversalMoment.NEXT_BAR: Reversal.THROUGH_BAR,
    ReversalMoment.SAME_BAR: Reversal.SAME_BAR,
}

_SIDES: dict[EngineSide, Side] = {
    EngineSide.LONG: Side.LONG,
    EngineSide.SHORT: Side.SHORT,
}

_LEVELS: dict[JournalLevel, DecisionLevel] = {
    JournalLevel.INFO: DecisionLevel.INFO,
    JournalLevel.TRADE: DecisionLevel.TRADE,
    JournalLevel.WARNING: DecisionLevel.WARNING,
    JournalLevel.ERROR: DecisionLevel.ERROR,
}

# Уровень строки журнала и сторона сделки существуют в трёх слоях сразу:
# `engine/` их производит, `market/` хранит, `ui/` показывает. Значения строк
# у всех трёх совпадают дословно, но перевод всё равно идёт **по словарю**,
# а не через `Enum(value)`: словарь падает громко на первом же новом уровне,
# а конструктор по значению — только там, где новый уровень встретится
# в данных, то есть у владельца счёта.
_STORED_LEVELS: dict[JournalLevel, StoredDecisionLevel] = {
    JournalLevel.INFO: StoredDecisionLevel.INFO,
    JournalLevel.TRADE: StoredDecisionLevel.TRADE,
    JournalLevel.WARNING: StoredDecisionLevel.WARNING,
    JournalLevel.ERROR: StoredDecisionLevel.ERROR,
}

_LEVELS_OF_STORED: dict[StoredDecisionLevel, DecisionLevel] = {
    StoredDecisionLevel.INFO: DecisionLevel.INFO,
    StoredDecisionLevel.TRADE: DecisionLevel.TRADE,
    StoredDecisionLevel.WARNING: DecisionLevel.WARNING,
    StoredDecisionLevel.ERROR: DecisionLevel.ERROR,
}

_STORED_SIDES: dict[EngineSide, StoredTradeSide] = {
    EngineSide.LONG: StoredTradeSide.LONG,
    EngineSide.SHORT: StoredTradeSide.SHORT,
}

_SIDES_OF_STORED: dict[StoredTradeSide, Side] = {
    StoredTradeSide.LONG: Side.LONG,
    StoredTradeSide.SHORT: Side.SHORT,
}

# Происхождение прогона — третье, что живёт в трёх слоях сразу. Перевод по
# словарю, а не через `RunOrigin(value)`: словарь падает на первом же новом
# происхождении здесь, у разработчика, а конструктор по значению — там, где
# новое происхождение встретится в данных, то есть у владельца счёта.
_ORIGINS_OF_STORED: dict[StoredRunOrigin, RunOrigin] = {
    StoredRunOrigin.LIVE: RunOrigin.LIVE,
    StoredRunOrigin.PAPER: RunOrigin.PAPER,
    StoredRunOrigin.BACKTEST: RunOrigin.BACKTEST,
}


#: Обратный перевод — **выведенный**, а не написанный вторым списком.
#: Два списка одних и тех же трёх пар разошлись бы молча: происхождение,
#: заведённое завтра, попало бы в один и не попало в другой, и прогон
#: записался бы либо не тем видом, либо вовсе не записался. Что перевод
#: остался взаимно однозначным — проверяется тестом: два вида окна,
#: сведённые к одному виду базы, потеряли бы различие между боевым
#: прогоном и симуляцией.
_STORED_OF_ORIGINS: dict[RunOrigin, StoredRunOrigin] = {
    window: stored for stored, window in _ORIGINS_OF_STORED.items()
}


def origin_of_stored(origin: StoredRunOrigin) -> RunOrigin:
    """Происхождение прогона из базы → происхождение для окна и выгрузки."""
    return _ORIGINS_OF_STORED[origin]


def stored_origin(origin: RunOrigin) -> StoredRunOrigin:
    """Происхождение прогона окна → происхождение для записи в базу.

    Нужен записи прогона (`app/runs.py`): признак «боевой или по истории»
    живёт у порта как `ui.models.RunOrigin`, а колонка базы хранит
    `market.RunOrigin`. Утиной типизации между ними нет и не будет —
    у типов совпадают значения, но не тип (`market/journal.py`).
    """
    return _STORED_OF_ORIGINS[origin]


#: Форма заявки на выход по концу окна: окно → движок. Таблица, а не
#: `TimeExitOrder(value.value)`: совпадение строк двух перечислений —
#: случайность, и переименование одного из них сломало бы перевод молча.
#: Здесь — громко, `KeyError` на новом члене.
_TIME_EXIT_ORDERS: dict[TimeExitKind, TimeExitOrder] = {
    TimeExitKind.MARKET: TimeExitOrder.MARKET,
    TimeExitKind.LIMIT: TimeExitOrder.LIMIT,
}


def _time_exit_in_force(values: Settings) -> TimeExitOrder:
    """Форма выхода по концу окна, которую движок получает **сейчас**.

    Шаг цены сообщает биржа (решение владельца счёта 05.10.2026); пока
    он неизвестен, выход «с предельной ценой» движку не собрать, и движок
    получает «по рынку» — то же говорит плашка порта (`step_wait`). Отказ
    здесь гасил «Применить» до прихода карточки биржи: перечень изменений
    (`all_changes`), снимок прогона и точки перебора идут сюда же мимо порта.

    ⚠️ Подменяется только форма заявки, а не выбор: галочку закрытия по концу
    окна строка `close_on_time_end` таблицы ниже берёт из выбора, и «по рынку»
    без шага закрывает позицию так же, как предельная цена с шагом.
    """
    if values.time_exit_order is TimeExitKind.LIMIT and values.price_step <= 0:
        return TimeExitOrder.MARKET
    return _TIME_EXIT_ORDERS[values.time_exit_order]


def _time_exit_percent(values: Settings) -> float:
    """Отступ предела выхода по концу окна, % — или отказ вслух (решение 0067).

    Границы — те же, что у поля окна (`TIME_EXIT_LIMIT_PCT_LIMITS`): файл
    настроек правится и руками, а движок проверяет только арифметику (больше
    нуля и меньше ста). Без этой проверки 50 % из файла ушли бы в предел
    молча — продажа по половине цены.

    Отказ — `ValueError`, как у границ самого движка, а не `SettingsRefused`:
    на нём стоят оба пути, которые обязаны его поймать, — «Применить»
    («Значение не годится…», `HistoryPort.apply_settings`) и запуск с файлом,
    где негодное число ставится в умолчание вслух (`_numbers_repaired`).
    `SettingsRefused` при запуске программу не открыл бы вовсе (`B-050`).

    :raises ValueError: число вне границ или не число.
    """
    low, high = TIME_EXIT_LIMIT_PCT_LIMITS
    share = values.time_exit_limit_pct
    if (
        isinstance(share, bool) or not isinstance(share, (int, float))
        or not math.isfinite(share) or not low <= share <= high
    ):
        raise ValueError(
            f"отступ предельной цены — от {_plain(low)} до {_plain(high)} % "
            f"от закрытия свечи, а стоит {share!r}"
        )
    return float(share)


#: Откуда движок берёт каждое своё поле, если оно **приходит из окна**.
#:
#: Таблица, а не перечисление в конструкторе, и по той же причине, что
#: у торгового модуля ниже: поле, заведённое в `EngineSettings` завтра
#: и здесь не названное, молча вернулось бы к умолчанию при каждом
#: «Применить». Так уже было с `close_on_time_end`: настройка «закрывать
#: позицию по концу окна» существовала в движке, работала обеими ветками —
#: и не имела поля в окне, поэтому её тащили у прежних настроек.
_ENGINE_FROM_WINDOW: dict[str, Callable[[Settings, Mode], object]] = {
    "mode": lambda _values, mode: _MODES[mode],
    "window": lambda values, _mode: TradingWindow(
        start=values.window_start, end=values.window_end
    ),
    # Выход с предельной ценой сам значит «закрывать по концу окна всегда»
    # (`engine.TimeExitOrder`, требование алгоритма №1 в `strategies/registry.py`).
    # Галочка берётся **вместе** с этим выбором, а не после подмены «по рынку»
    # без шага (`engine_settings` ниже): иначе старый файл со снятой галочкой
    # без карточки биржи не закрывал позицию вовсе, а с карточкой — закрывал
    # (аудит /risk 06.10.2026, находка 1). Одно место на все пути: порт,
    # снимок прогона, точки перебора.
    "close_on_time_end": lambda values, _mode: (
        values.close_on_time_end or values.time_exit_order is TimeExitKind.LIMIT
    ),
    "volume": lambda values, _mode: float(values.volume),
    "reversal": lambda values, _mode: _REVERSALS[values.reversal_moment],
    "take_profit": lambda values, _mode: values.take_profit_enabled,
    "take_profit_percent": lambda values, _mode: values.take_profit_pct,
    "trailing_take_profit": lambda values, _mode: values.trailing_enabled,
    "trailing_start_percent": lambda values, _mode: values.trailing_start_pct,
    "trailing_offset_percent": lambda values, _mode: values.trailing_offset_pct,
    "trailing_step_percent": lambda values, _mode: values.trailing_step_pct,
    "stop_after_take_profit": lambda values, _mode: (
        values.after_take_profit is AfterTakeProfit.STOP_FOR_THE_DAY
    ),
    # Третий вариант списка «После сработавшего тейка» (`B-106`, `B-109`):
    # «ждать нового сигнала», плюс первый убыток в окне закрывает окно для входов.
    "stop_after_loss": lambda values, _mode: (
        values.after_take_profit is AfterTakeProfit.WAIT_THEN_STOP_ON_LOSS
    ),
    "commission_per_side": lambda values, _mode: values.commission_per_side_rub,
    # ⚠️ Стоимость пункта переехала сюда из «полей, которых в окне нет»
    # 05.09.2026 (`B-021`). Прежде она бралась у прежних настроек движка
    # и потому оставалась умолчанием 1,0 навсегда: положить её туда было
    # некому. Единица верна для одного контракта из шести, а ошибка тихая —
    # список сделок тот же, деньги другие.
    #
    # Само число окно **не выдумывает**: его спрашивают у биржи
    # (`market.iss.InstrumentSpec`) и подставляют в поле, а владелец счёта
    # вправе перебить. Здесь только перекладка.
    "ruble_per_point": lambda values, _mode: values.ruble_per_point,
    # Шаг цены — **одно** поле окна на всю программу (решение владельца счёта
    # 04.10.2026): из него же издержки тестера считают проскальзывание
    # (`_costs`). Движку он нужен для предела заявки на выход по времени.
    "price_step": lambda values, _mode: values.price_step,
    # Выход по концу окна с предельной ценой (Э5, задача З8, Ф3): три поля
    # окна на вкладке «Торговое окно». Форма — таблицей `_TIME_EXIT_ORDERS`.
    "time_exit_order": lambda values, _mode: _time_exit_in_force(values),
    "time_exit_limit_percent": lambda values, _mode: _time_exit_percent(values),
    "time_exit_wait_bars": lambda values, _mode: values.time_exit_wait_bars,
    # «Заходить заново при обрыве связи» (решение 0067, Р-10 п. 9): что делать
    # с позицией в убытке, когда уровень задет, а выход по нему не исполнился.
    "hold_after_unfilled_level": lambda values, _mode: values.reenter_after_disconnect,
    # Календарь владельца счёта: отметки окна → набор дат движка. Перевод,
    # а не правило: что значит отметка, решает `engine/window.py`.
    "calendar": lambda values, _mode: DayMarks.of(
        (mark.day, mark.trading) for mark in values.calendar
    ),
    # Дополнительное время (решение 0075): окно отдаёт готовые
    # `engine.ExtraWindow`, здесь только перекладка в кортеж. Сочетание
    # с плановым «весь день» или через полночь отвергает сам движок —
    # словами, при «Применить».
    "extra_windows": lambda values, _mode: tuple(values.extra_windows),
    # Время, убранное на даты (0075, п. 10): та же перекладка.
    "skipped_windows": lambda values, _mode: tuple(values.skipped_windows),
}

#: Поля движка, **которых в окне нет вовсе**. Берутся у прежних настроек,
#: а не у умолчания: умолчание молча отменило бы то, что кто-то поставил
#: осознанно (`close_wait_bars` подменяется целиком через `apply_settings`,
#: и молчаливая подмена там запрещена прямым текстом).
_ENGINE_FROM_BASE: frozenset[str] = frozenset({
    "trade_in_weekend",
    "partial_candles",
    "close_wait_bars",
    # ⚠️ Дни, названные биржей, — **не настройка**, и в окне их нет намеренно:
    # мышкой факт про мир не снимается (решение 0038). Берутся у прежних
    # настроек, потому что кладёт их туда тот, кто говорил с брокером, а любое
    # «Применить» из окна обязано их сохранить, а не стереть.
    #
    # ⚠️ Сегодня их туда не кладёт никто: расписание брокера отвечает только
    # про сегодняшний день, и проводка живого ответа в движок не сделана
    # (`F-002`). Набор всегда пуст, и это «не знаем», а не «биржа работает».
    "exchange_days",
    # ⚠️ Порог выхода по обратному сигналу. Поля в окне нет **намеренно** —
    # прямые слова владельца счёта 10.09.2026: «пока нет в настройках
    # на фронте». Включается только из кода, в замере. Берётся у прежних
    # настроек ровно затем, чтобы «Применить» из окна его не стирало:
    # умолчание молча выключило бы правило, которое кто-то включил осознанно.
    "min_exit_profit_sides",
})

@dataclass(frozen=True, slots=True)
class _Guard:
    """Один предохранитель по деньгам: выключатель, число и что значит «выключен».

    Три поля вместо двух не для симметрии. **Число без выключателя провести
    нельзя**: у потолка объёма в окне стоит 5, у дневного лимита 2 %, и
    проводка их «как есть» включила бы остановку торговли, которую владелец
    счёта не просил. Выключатель делает включение отдельным осознанным
    действием, а `off` держит обещание «пока не включили — ведём себя
    в точности как раньше».
    """

    #: Поле `ui.models.Settings` с галочкой.
    switch: str
    #: Поле `ui.models.Settings` с числом.
    number: str
    #: Что уходит движку при снятой галочке. **Обязано совпадать
    #: с умолчанием `EngineSettings`** — это проверяется тестом, а не
    #: обещанием: на умолчаниях стоит сверка с прототипом, 127 из 127.
    off: object


#: Три предохранителя по деньгам: ключ — поле `EngineSettings`.
#:
#: Проведены 05.09.2026 (`D-030`). До того числа из окна до движка
#: не доходили вовсе, и окно честно писало об этом красным. Теперь доходят —
#: но **только через галочку**, и по умолчанию все три галочки сняты:
#: проводка не имеет права ничего включить сама.
#:
#: ⚠️ Умолчания чисел (5 контрактов, 2 %, 30 %) остались прежними и остаются
#: **предложением**, а не значением. Цифры называет владелец счёта
#: (`CLAUDE.md`), и до того, как он их назвал, ни одна проверка не работает.
_GUARDS: dict[str, _Guard] = {
    # ПРЕДОХРАНИТЕЛЬ ВЫКЛЮЧЕН НА ЭТАПЕ (D-113)
    # "volume_cap": _Guard("volume_cap_enabled", "volume_cap", None),
    # ПРЕДОХРАНИТЕЛЬ ВЫКЛЮЧЕН НА ЭТАПЕ (D-113)
    # "daily_loss_limit_percent": _Guard(
    #     "daily_loss_limit_enabled", "daily_loss_limit_pct", 0.0
    # ),
    # "free_funds_reserve_percent": _Guard(
    #     "free_funds_reserve_enabled", "free_funds_reserve_pct", 0.0
    # ),
}


def _guard_value(values: Settings, guard: _Guard) -> object:
    """Число предохранителя, если галочка стоит, иначе «выключено»."""
    if not getattr(values, guard.switch):
        return guard.off
    number = getattr(values, guard.number)
    # `volume_cap` у движка — `float | None`, а в окне это целые контракты.
    return float(number) if guard.off is None else number


# Три предохранителя дописываются в таблицу источников **циклом**, а не
# тремя строками руками: четвёртый, заведённый завтра, попадёт в перевод
# тем же движением, что и в окно. Значение по умолчанию у `lambda` —
# не украшение: без него все три замыкания смотрели бы на последний
# `guard` цикла, и потолок объёма получил бы процент запаса средств.
for _engine_field, _guard in _GUARDS.items():
    _ENGINE_FROM_WINDOW[_engine_field] = (
        lambda values, _mode, guard=_guard: _guard_value(values, guard)  # type: ignore[misc]  # значение по умолчанию связывает замыкание
    )


def _engine_gap() -> tuple[str, ...]:
    """Поля движка, не названные ни в одной из таблиц. Пусто — таблицы полны."""
    known = {field.name for field in dataclasses.fields(EngineSettings)}
    named = set(_ENGINE_FROM_WINDOW) | _ENGINE_FROM_BASE
    return tuple(sorted(known - named))


#: Считается один раз, при импорте: набор полей класса за время работы
#: не меняется.
_ENGINE_GAP: tuple[str, ...] = _engine_gap()


def _unavailable_choice(values: Settings) -> str:
    """Отказ за выбранный вариант, которого робот не умеет. Пусто — таких нет.

    Список «чего движок не принимает» один — `unavailable` у самого значения
    (`ui/models.py`, `B-050`). По нему же окно выключает вариант в списке,
    а порт подменяет его при сборке (`port._startup_settings`). Второй список
    здесь разошёлся бы с ним молча: отказ без пометки не дал бы программе
    открыться, пометка без отказа — торговлю другим вариантом под этим именем.
    """
    for item in dataclasses.fields(values):
        chosen = getattr(values, item.name)
        why = getattr(chosen, "unavailable", "") if isinstance(chosen, enum.Enum) else ""
        if why:
            others = ", ".join(
                f"«{other.label}»" for other in type(chosen)
                if not getattr(other, "unavailable", "")
            )
            return f"Вариант «{chosen.label}» выбрать нельзя. {why} Выберите: {others}."
    return ""


def engine_settings(
    values: Settings, mode: Mode, base: EngineSettings | None = None
) -> EngineSettings:
    """Настройки окна → настройки движка. **По таблицам, а не поимённо.**

    `mode` отдельным доводом, потому что в `Settings` его нет: режим живёт
    в панели управления окна, а не в диалоге настроек, и приходит от `set_mode`.

    `base` — прежние настройки движка. Из них берутся поля, которых в окне
    нет (`_ENGINE_FROM_BASE`): собрать их из `Settings` неоткуда, а потерять —
    значит молча вернуть умолчание.

    ⚠️ Три предохранителя по деньгам проводятся **через галочку** (`_GUARDS`).
    При снятой галочке движок получает своё умолчание, то есть выключенную
    проверку, и поведение робота остаётся ровно прежним. Провести число
    напрямую было нельзя: умолчания окна — потолок 5 контрактов и дневной
    лимит 2 % — включили бы остановку торговли, которой владелец счёта
    не просил.

    ⚠️ Поле движка, не названное ни в одной таблице, — **отказ вслух**.
    Прежде такое поле молча возвращалось к умолчанию при каждом «Применить»:
    так жила настройка «закрывать позицию по концу окна», у которой обе ветки
    в движке работали, а поля в окне не было. Тихое умолчание здесь означает
    торговлю с настройками, которых владелец счёта не выбирал.

    ⚠️ Третий вариант поведения после тейка («сразу восстановить позицию»)
    движком не выражен вовсе, и подменять его вторым нельзя: это другое
    поведение и другие сделки. Отказ громкий.
    """
    if _ENGINE_GAP:
        raise SettingsRefused(
            "Программа собрана несогласованно: у движка есть настройки, "
            f"которых окно не переносит — {', '.join(_ENGINE_GAP)}. Работать "
            "так нельзя: движок получил бы умолчания вместо того, что выбрано "
            "в окне. Обновите программу целиком."
        )
    unavailable = _unavailable_choice(values)
    if unavailable:
        raise SettingsRefused(unavailable)
    previous = base if base is not None else EngineSettings()
    fields: dict[str, Any] = {
        name: take(values, mode) for name, take in _ENGINE_FROM_WINDOW.items()
    }
    for name in _ENGINE_FROM_BASE:
        fields[name] = getattr(previous, name)
    return EngineSettings(**fields)


@functools.lru_cache(maxsize=None)
def _module_types(entry: registry.StrategyEntry) -> Mapping[str, Any]:
    """Объявленные типы полей настроек алгоритма. Считается раз на запись.

    Нужны, чтобы перевести значение поля окна в значение поля модуля, не зная
    имён его классов: тип поля называет сам модуль, а сборка только читает
    объявление. `get_type_hints`, а не `dataclasses.fields`, — у второго
    в `.type` лежит строка, потому что модули объявляют
    `from __future__ import annotations`.
    """
    return typing.get_type_hints(entry.settings_type)


def _module_value(value: object, wanted: object, *, said: str) -> object:
    """Значение поля окна → значение поля модуля. Мост между двумя слоями.

    Перечислений в программе два комплекта: свои у окна (`ui/models.py`)
    и свои у торговых модулей. Так и задумано — `ui/` торговые слои
    не импортирует и импортировать не будет (ARCHITECTURE.md §2), — но значит,
    между ними нужен мост, и он живёт здесь: `strategies/` про окно не знает,
    `ui/` про модули не знает, а сборка знает про обоих.

    ⚠️ **Мост по имени элемента, а не таблицей пар.** Таблица пар
    (`AverageKind.EMA → StrategyAverageKind.EMA`) требует, чтобы сборка
    называла классы модуля по имени, — то есть ровно того, от чего эта работа
    избавляется. Перечисление второго алгоритма в такую таблицу никто бы
    не дописал, и его настройка **молча** не доехала бы до движка: окно
    показывало бы «Простая (SMA)», а робот считал бы EMA.

    Правило «имена элементов совпадают» держит сторож, параметризованный
    по реестру (`tests/test_strategies_registry.py`), — то есть второй
    алгоритм получает эту проверку даром. Несовпадение здесь — **отказ
    вслух**, а не умолчание: умолчание означало бы торговлю с параметром,
    которого владелец счёта не выбирал.
    """
    if not (isinstance(wanted, type) and issubclass(wanted, enum.Enum)):
        return value
    if not isinstance(value, enum.Enum):
        raise SettingsRefused(
            f"настройка «{said}» окна не перечисление ({value!r}), а торговый "
            "алгоритм ждёт выбор из списка. Обновите программу целиком."
        )
    try:
        return wanted[value.name]
    except KeyError:
        raise SettingsRefused(
            f"выбранное в окне значение настройки «{said}» — {value.name} — "
            "торговому алгоритму неизвестно. Так бывает, когда окно и алгоритм "
            "собраны из разных версий программы: работать так нельзя, робот "
            "торговал бы не тем, что выбрано. Обновите программу целиком."
        ) from None


def _window_gap(entry: registry.StrategyEntry) -> tuple[str, ...]:
    """Поля окна, которых алгоритм просит, а окна у них нет. Пусто — сходится.

    Третья сторона той же сверки: `settings_gap` и `stray_fields` реестра
    сверяют таблицу полей с самим алгоритмом, а эта — с окном. Без неё
    алгоритм, просящий поле `momentum_period`, получил бы `AttributeError`
    в середине сборки настроек, а не отказ с объяснением.
    """
    known = {field.name for field in dataclasses.fields(Settings)}
    return tuple(sorted({one.outer for one in entry.fields} - known))


def _demand_gap(entry: registry.StrategyEntry) -> tuple[str, ...]:
    """Требования алгоритма, которые не на что положить. Пусто — сходится.

    ⚠️ **Без этой сверки опечатка молча выключает требование целиком.**
    Требование объявлено строками — иначе слой стратегий импортировал бы
    движок (`strategies/registry.py::SettingsDemand`), — и строка, не попавшая
    ни в одно поле окна, ни в один элемент перечисления, просто никогда
    не совпадёт. Отказ не сработает ни разу, всё будет зелёным, а робот
    станет торговать при настройке, при которой его название — ложь.

    Сверяются обе стороны: поле есть у общих настроек программы, поле —
    перечисление, и названный элемент у этого перечисления есть.
    """
    known = typing.get_type_hints(Settings)
    broken: list[str] = []
    for demand in entry.demands:
        wanted = known.get(demand.outer)
        if wanted is None:
            broken.append(f"{demand.outer} (нет такой настройки)")
        elif not (isinstance(wanted, type) and issubclass(wanted, enum.Enum)):
            broken.append(f"{demand.outer} (настройка не выбор из списка)")
        elif demand.value not in wanted.__members__:
            broken.append(f"{demand.outer}.{demand.value} (нет такого значения)")
    return tuple(broken)


#: Чем настройки алгоритма могут оказаться несобираемыми — таблицей, а не
#: тремя `if` подряд. Каждая строка: проверка и фраза с двумя подстановками.
#:
#: ⚠️ Порядок значим и потому стал данными: сначала сверяется таблица полей
#: с самим алгоритмом (обе стороны), потом с окном. Обратный порядок называл
#: бы человеку окно виноватым там, где несогласована сама таблица.
_ALGORITHM_CHECKS: Final[
    tuple[tuple[Callable[[registry.StrategyEntry], tuple[str, ...]], str], ...]
] = (
    (
        registry.StrategyEntry.settings_gap,
        "у торгового алгоритма «{title}» есть настройки, которых таблица "
        "полей не называет — {names}. Работать так нельзя: алгоритм получил "
        "бы умолчания вместо того, что выбрано в окне.",
    ),
    (
        registry.StrategyEntry.stray_fields,
        "таблица полей торгового алгоритма «{title}» называет настройки, "
        "которых у него нет — {names}. Работать так нельзя: выбранное в окне "
        "уходило бы в никуда.",
    ),
    (
        _window_gap,
        "торговому алгоритму «{title}» нужны поля настроек, которых окно "
        "не показывает — {names}. Работать так нельзя: алгоритм получил бы "
        "умолчания вместо того, что выбрано в окне.",
    ),
    (
        _demand_gap,
        "торговый алгоритм «{title}» требует настроек, которых у программы "
        "нет — {names}. Работать так нельзя: требование не сработало бы "
        "ни разу, и робот торговал бы при настройке, при которой название "
        "алгоритма — неправда.",
    ),
)


@functools.lru_cache(maxsize=None)
def _algorithm_trouble(entry: registry.StrategyEntry) -> str:
    """Почему настройки этого алгоритма собрать нельзя. Пусто — можно.

    Считается один раз на запись реестра: таблица полей и набор полей окна
    за время работы не меняются, а `strategy_settings` зовётся на каждой
    свече живого хода.
    """
    for probe, phrase in _ALGORITHM_CHECKS:
        names = probe(entry)
        if names:
            return (
                phrase.format(title=entry.title, names=", ".join(names))
                + " Обновите программу целиком."
            )
    return ""


def chosen_algorithm(values: Settings) -> registry.StrategyEntry:
    """Запись выбранного алгоритма — или отказ вслух. Молчание здесь дороже.

    Два отказа, и оба про разное.

    **Незнакомое имя.** Файл настроек или шаблон сделаны более новой сборкой,
    в которой этот алгоритм есть. Подставить умолчание значило бы торговать
    правилом, которого владелец счёта не выбирал, при исправном виде окна.

    **Знакомое имя, но настройки не собираются.** Таблица полей алгоритма
    разошлась с ним самим или с окном — разбор в `_ALGORITHM_CHECKS`.

    ⚠️ Отказ ставится **на запись реестра, а не на класс настроек**, и это
    правка `D-098`. Прежняя редакция сверяла `entry.settings_type` с классом
    настроек алгоритма №1: второй алгоритм, **переиспользующий** тот же класс
    настроек — а он самый вероятный второй, — прошёл бы молча и получил бы
    настройки, собранные по чужой таблице полей.
    """
    try:
        entry = registry.find(values.strategy_id)
    except registry.UnknownStrategy as trouble:
        raise SettingsRefused(str(trouble)) from trouble
    trouble_said = _algorithm_trouble(entry)
    if trouble_said:
        raise SettingsRefused(trouble_said)
    return entry


def _choice(value: enum.Enum) -> str:
    """Значение выбора из списка так, как его видит человек в окне.

    Подпись, а не имя элемента: `SAME_BAR` в отказе означало бы, что человек
    обязан искать соответствие сам. Перечисление без подписи — законный
    случай, и тогда берётся имя: это хуже, но не молчание.
    """
    said = getattr(value, "label", "")
    return said if isinstance(said, str) and said else value.name


def expiry_days_of(values: Settings) -> int:
    """Дней до экспирации, за которые робот встаёт, — или отказ вслух.

    :raises SettingsRefused: число вне `EXPIRY_HALT_DAYS_LIMITS`.
    """
    low, high = EXPIRY_HALT_DAYS_LIMITS
    days = values.expiry_halt_days
    if isinstance(days, bool) or not isinstance(days, int) or not low <= days <= high:
        raise SettingsRefused(
            f"Остановка перед экспирацией — целое число дней от {low} до {high}, "
            f"а стоит {days!r}. Прежние настройки остались в силе."
        )
    return days


def token_warn_days_of(values: Settings) -> int:
    """За сколько дней до конца срока токена предупреждать (`B-121`) — или отказ вслух.

    :raises SettingsRefused: не целое число или вне `TOKEN_WARN_DAYS_LIMITS`.
    """
    low, high = TOKEN_WARN_DAYS_LIMITS
    days = values.token_warn_days
    if isinstance(days, bool) or not isinstance(days, int) or not low <= days <= high:
        raise SettingsRefused(
            f"Предупреждать о конце срока токена — целое число дней от {low} до {high}, "
            f"а стоит {days!r}. Прежние настройки остались в силе.",
            field="token_warn_days",
        )
    return days


def retired_line(strategy_id: str) -> str:
    """Строка журнала про убранный алгоритм. Пусто — имя не из убранных."""
    gone = registry.retired_title(strategy_id)
    if gone is None:
        return ""
    return (
        f"Алгоритм «{gone}» убран, работает "
        f"«{registry.default_entry().title}»."
    )


def settled(values: Settings) -> tuple[Settings, tuple[str, ...]]:
    """Настройки, приведённые к выбранному алгоритму, — и что подменено, строками.

    Два шага, оба **вслух**, строкой для журнала решений:

    1. Убранный алгоритм (`registry.RETIRED`) → алгоритм по умолчанию.
       Шаблон, старый файл или запрос прогона с `ema_reverse` не отказ,
       а «Реверс с постоянной позицией» (решение 0063).
    2. Требования алгоритма к общим настройкам (`StrategyEntry.demands`)
       **выставляются**, а не дают отказ. Слова владельца счёта 05.10.2026
       про отказ окна: «ну так надо было переставлять!». Окно эти поля
       и так запирает (`ui/settings_dialog.py::_sync_demands`); сюда
       несовместимое значение доходит из шаблона или командой порта.

    ⛔ Зовётся на границе применения, а не из `engine_settings`: у той есть
    вызовы помимо «Применить» (снимок прошлого прогона, точки перебора).

    Незнакомое имя алгоритма здесь не разбирается: отказ про него
    громко даёт `chosen_algorithm` следующим шагом.
    """
    said: list[str] = []
    line = retired_line(values.strategy_id)
    if line:
        values = values.replace(strategy_id=registry.DEFAULT_ID)
        said.append(line)
    try:
        entry = chosen_algorithm(values)
    except SettingsRefused:
        return values, tuple(said)
    for demand in entry.demands:
        # Элемент заведомо существует: обе стороны сверены `_demand_gap`
        # внутри `chosen_algorithm` выше.
        current = getattr(values, demand.outer)
        if current.name == demand.value:
            continue
        wanted = type(current)[demand.value]
        values = values.replace(**{demand.outer: wanted})
        said.append(
            f"Алгоритм «{entry.title}» {demand.reason}. Стояло "
            f"«{_choice(current)}» — выставлено «{_choice(wanted)}»."
        )
    return values, tuple(said)


def strategy_settings(values: Settings) -> StrategySettings:
    """Настройки окна → настройки выбранного алгоритма. По таблице реестра.

    ⚠️ **Имени класса настроек здесь нет и быть не должно.** Поля берутся
    по таблице записи реестра (`StrategyEntry.fields`): алгоритм называет
    своё поле, поле окна, из которого оно берётся, и подпись для человека.
    До 09.09.2026 таблица стояла здесь и перечисляла поля алгоритма №1 —
    то есть сборка знала, каким правилом торгует, и при выборе второго
    алгоритма собрала бы настройки первого.

    ⚠️ Поле алгоритма, которого нет в таблице, — **отказ вслух**, а не тихое
    умолчание. Тихое умолчание здесь означает торговлю с настройками, которых
    владелец счёта не выбирал: ровно это делал сборщик с фильтром против пилы
    (`D-029`). Отказ роняет применение настроек, а не программу, — его ловит
    `HistoryPort.apply_settings` и показывает фразой.

    """
    entry = chosen_algorithm(values)
    wanted = _module_types(entry)
    # `Any` здесь честнее любой хитрости: значения полей разного типа, и
    # соответствие имени типу проверяет сам алгоритм в своём `__post_init__` —
    # громко и с фразой (`strategies/ma_reverse_always.py`).
    fields: dict[str, Any] = {}
    for one in entry.fields:
        raw = getattr(values, one.outer)
        fields[one.name] = _module_value(
            raw, wanted.get(one.name), said=one.title
        )
    made: StrategySettings = entry.settings_type(**fields)
    return made


# ---------------------------------------------------------------------------
# Правило робота словами: единственная дорога описания из модуля в окно
# ---------------------------------------------------------------------------
#
# ⚠️ `ui/` не импортирует `strategies/` и не будет: окно берёт у торговых
# слоёв готовые значения, а не считает торговое (ARCHITECTURE.md §2).
# Описание правила — такая же готовая строка, как `backtest.headline`:
# собирает её тот, кто знает правило, а сборка только перекладывает.
#
# ⚠️ Три функции, а не одна, потому что читателя три и им нужно разное:
# окно и снимок прогона читают абзацами, журнал решений — таблица, и
# многострочный абзац в ней не читается. Все три отрисовки собираются
# из **одной** таблицы утверждений модуля, поэтому разойтись между собой
# они не могут (`strategies/contracts.py`, `Description`).


def strategy_title(values: Settings) -> str:
    """Название выбранного алгоритма для человека. Незнакомое имя — как есть.

    Отказа здесь нет намеренно, в отличие от `chosen_algorithm`: подпись
    нужна журналу и снимку прогона, а строка журнала, роняющая запись, лишает
    разбора **и** того случая, ради которого её читают.
    """
    try:
        return registry.find(values.strategy_id).title
    except registry.UnknownStrategy:
        return values.strategy_id


def algorithms(values: Settings) -> tuple[AlgorithmOption, ...]:
    """Каталог торговых алгоритмов для окна выбора — готовыми строками.

    ⚠️ Ни одна строка каталога не пишется здесь: и название, и обе отрисовки
    правила приходят из реестра, то есть от самого алгоритма. Сборка их
    только перекладывает — тот же приём, что у `backtest.headline`.

    Чьи числа стоят в `details` — зависит от того, выбран алгоритм или нет,
    и это не небрежность. У выбранного числа настоящие: они лежат в полях
    окна. У остальных полей в окне нет вовсе (хранение настроек плоское,
    §7.6 миниплана), поэтому показываются **их собственные умолчания**,
    а окно говорит это вслух. Подставить туда чужие числа значило бы
    рассказать про правило, по которому робот не работает.
    """
    return tuple(_option(entry, values) for entry in registry.entries())


def _option(entry: registry.StrategyEntry, values: Settings) -> AlgorithmOption:
    """Одна строка каталога. Ничего не решает — перекладывает готовое.

    ⚠️ Настройки для обеих отрисовок берутся **одним** решением
    (`_algorithm_settings`), а не двумя порознь. Порознь они и разъехались:
    подробное описание считалось по применённым настройкам, а правило одной
    фразой — по умолчаниям алгоритма, и в одном окне стояли два разных
    правила (`B-039`). Одна развилка на обе строки означает, что разойтись
    им теперь негде.
    """
    chosen = entry.id == values.strategy_id
    settings, refusal = _algorithm_settings(entry, values, chosen=chosen)
    return AlgorithmOption(
        id=entry.id,
        title=entry.title,
        summary=_algorithm_summary(
            entry, settings, refusal=refusal, chosen=chosen
        ),
        details=_algorithm_details(entry, settings, refusal=refusal),
        chosen=chosen,
        unused=unused_fields(entry.id),
        refused=bool(refusal),
        demands=_demands_of(entry),
    )


def _demands_of(entry: registry.StrategyEntry) -> tuple[AlgorithmDemand, ...]:
    """Требования алгоритма к общим настройкам — значениями окна.

    Имя элемента из реестра переводится в элемент перечисления окна тем же
    способом, что и в `settled`: окно по нему только находит строку
    своего списка. Сверку «поле и элемент существуют» уже сделал
    `_demand_gap` при сборке каталога — несовместимая запись сюда
    не доходит, а дошла бы — упала бы громко, а не выключила требование.
    """
    kinds = typing.get_type_hints(Settings)
    return tuple(
        AlgorithmDemand(
            field=demand.outer,
            value=kinds[demand.outer][demand.value],
            reason=demand.reason,
        )
        for demand in entry.demands
    )


def _algorithm_settings(
    entry: registry.StrategyEntry, values: Settings, *, chosen: bool
) -> tuple[object, str]:
    """Чьи настройки показывать в каталоге и почему не ваши. Одно решение.

    Отдаёт настройки и **причину отказа словами**; пустая причина означает
    «это ваши применённые числа».

    ⚠️ Отказ сборки здесь **не роняет каталог и не прячется**. Окно выбора —
    это место, куда человек приходит разобраться; окно, упавшее вместо
    ответа, лишает его и разбора тоже. Поэтому причина возвращается текстом,
    а настройками становятся умолчания алгоритма — и обе отрисовки говорят
    вслух, что числа не ваши.

    ⚠️ Ловятся **два** вида отказа, и оба настоящие. `SettingsRefused` —
    сборка несогласована либо выбран алгоритм, для которого окно полей
    не показывает. `ValueError` — числа из файла настроек не складываются
    в рабочий алгоритм (период средней 0 в файле, правленном руками):
    проверку делает сам алгоритм в своём `__post_init__`, и она бросает
    именно его. Общий `except Exception` здесь был бы шире правды: любая
    другая поломка обязана падать громко, а не превращаться в абзац.
    """
    if not chosen:
        return entry.defaults(), ""
    try:
        return strategy_settings(values), ""
    except (SettingsRefused, ValueError) as refusal:
        return entry.defaults(), str(refusal)


#: Оговорка для невыбранного алгоритма: числа в его описании — не ваши.
#:
#: ⚠️ Показывать умолчания чужого алгоритма честно (полей его в окне нет,
#: брать неоткуда), но молча — нет: правило читается как «вот что будет
#: у меня». До 09.09.2026 оговорка стояла только над подробным описанием
#: (`ui/algorithm_dialog.py::details_preamble`), а строка списка молчала.
_NOT_YOUR_NUMBERS: Final[str] = (
    "⚠️ Это правило с умолчаниями самого алгоритма: ваших настроек в нём нет — "
    "полей этого алгоритма окно пока не показывает."
)

#: Та же оговорка, когда настройки не собрались у **выбранного** алгоритма.
#: Причина названа отдельно в подробном описании, здесь — только факт.
_YOUR_NUMBERS_REFUSED: Final[str] = (
    "⚠️ Собрать ваши настройки не удалось, правило показано с умолчаниями "
    "алгоритма. Причина — в «Подробнее»."
)


def _algorithm_summary(
    entry: registry.StrategyEntry,
    settings: object,
    *,
    refusal: str,
    chosen: bool,
) -> str:
    """Правило одной фразой и без чисел — строка списка и всплывающая подсказка.

    Чисел в этой отрисовке нет, но **формулировки** зависят от настроек:
    включённый порог превращает «закрытие выше средней» в «закрытие выше
    полосы вокруг средней», подтверждение сигнала — в «несколько закрытий
    подряд выше…», а поведение на равенстве меняет намерение в третьем
    утверждении. Поэтому настройки сюда приходят те же, что в подробное
    описание, и той же дорогой (`B-039`).

    ⚠️ Оговорка про чужие числа — часть строки, а не украшение. Строка
    показывается в списке выбора и подсказкой на вкладке настроек; там,
    где она читается как «вот что будет у меня», умолчания чужого алгоритма
    обязаны быть названы умолчаниями.
    """
    said = entry.summary(settings)
    if refusal:
        return f"{said} {_YOUR_NUMBERS_REFUSED}"
    if not chosen:
        return f"{said} {_NOT_YOUR_NUMBERS}"
    return said


def _algorithm_details(
    entry: registry.StrategyEntry, settings: object, *, refusal: str
) -> str:
    """Правило абзацами: у выбранного — с вашими числами, у прочих — со своими.

    Развилку «чьи числа» решает `_algorithm_settings`; здесь только отрисовка
    и оговорка. Две развилки на две отрисовки — это и был `B-039`.
    """
    said = entry.description(settings).full()
    if refusal:
        return (
            "⚠️ Показать правило с вашими числами не удалось: программа "
            f"отказалась собрать настройки. {refusal}\n\n"
            "Ниже — то же правило с умолчаниями самого алгоритма. "
            "Ваши числа в нём не учтены.\n\n" + said
        )
    return said


def rule_of(entry: registry.StrategyEntry, module: object) -> str:
    """Правило выбранного алгоритма словами, абзацами, с нынешними числами.

    ⚠️ Описание берётся у **поданной записи**, а не у `default_entry()`, и это
    правка `D-098`. Прежняя редакция всегда спрашивала алгоритм по умолчанию:
    при выбранном втором алгоритме снимок прогона и журнал решений
    рассказывали бы правило первого — молча и убедительно.

    Настройки **алгоритма** на входе, а не окна: то же описание нужно снимку
    настроек прогона (`app/runs.py::settings_text`), а туда доезжают уже
    переведённые настройки, окна там нет. Чужие настройки запись отвергает
    сама (`StrategyEntry._own`).
    """
    return entry.description(module).full()


def rule_headline_of(entry: registry.StrategyEntry, module: object) -> str:
    """То же правило одной строкой — для журнала решений."""
    return entry.description(module).headline()


def strategy_rule(values: Settings) -> str:
    """Настройки окна → правило робота словами. То, что читает человек.

    ⚠️ Считается по **применённым** настройкам, а не по тому, что стоит
    в полях: пока «Применить» не нажато, робот работает по прежним, и
    описание, дорисованное на каждый щелчок, обещало бы поведение, которого
    сейчас нет. Дорисовывать его в окне значило бы завести вторую сборку
    настроек модуля рядом с этой — и разошлись бы они молча.
    """
    return rule_of(chosen_algorithm(values), strategy_settings(values))


def rule_changes(previous: Settings, now: Settings) -> list[str]:
    """Что сказать журналу про правило: строки «было → стало» и новое правило.

    ⚠️ **Строки изменений составляет сам алгоритм**, и только по однородному:
    `changes_from` принимает настройки того же алгоритма. При смене самого
    алгоритма прежние настройки принадлежат другому классу, и сравнивать их
    поле в поле нельзя — «период средней 15 → 15» про два разных правила
    было бы неправдой, а падение здесь лишило бы журнал строки ровно в тот
    день, когда её читают.

    ⚠️ Строка «правило теперь читается так» ставится и тогда, когда настройки
    совпали до поля: у двух алгоритмов настройки бывают одинаковыми по полям
    и разными по смыслу. Имя алгоритма своей строкой в журнал уже попало
    (`_WINDOW_TOLD`), но имя — это «что поменялось», а не «во что оно
    превратилось»: через месяц разбирают именно правило.
    """
    entry = chosen_algorithm(now)
    module = strategy_settings(now)
    same = previous.strategy_id == now.strategy_id
    said = module.changes_from(strategy_settings(previous)) if same else []
    if said or not same:
        said.append(f"Правило теперь читается так — {rule_headline_of(entry, module)}")
    return said


def run_costs(values: Settings) -> Costs:
    """Настройки окна → издержки прогона: комиссия, шаг цены, проскальзывание.

    Комиссия здесь та же, что уходит в движок: `replay` сверяет обе и отвергает
    прогон, если они разошлись. Проскальзывания у движка нет вовсе — оно
    величина только отчёта (`backtest/history.py`).

    ⚠️ Умолчание — **ноль шагов**, и за ним стоит сверка с прототипом. Ноль
    при этом не «мелочь»: замер 05.09.2026 на MXU6 — 0 шагов дают +9 908 ₽,
    1 шаг +4 394 ₽, 2 шага −153 ₽.

    ⚠️ Проскальзывание без шага цены — **отказ, а не ноль**. Иначе настройка
    выглядит заданной и не делает ничего: владелец счёта поставил бы поправку
    и продолжил смотреть на прибыль без неё. Условие ровно то же, что
    у `backtest.Costs.__post_init__`, — источник правды один, здесь только
    перевод отказа на человеческий язык.
    """
    if values.slippage_steps > 0 and values.price_step <= 0:
        raise SettingsRefused(
            f"Проскальзывание {values.slippage_steps} шагов задано, а биржа "
            "ещё не сообщила шаг цены. Так поправка не сработает вовсе, а отчёт "
            "выглядел бы посчитанным с ней. Шаг программа берёт у биржи сама, "
            "как только есть связь."
        )
    try:
        return Costs(
            commission_per_side=values.commission_per_side_rub,
            price_step=values.price_step,
            slippage_steps=values.slippage_steps,
        )
    except ValueError as error:
        raise SettingsRefused(
            f"Издержки прогона не годятся: {error}. Прежние настройки "
            "остались в силе."
        ) from None


#: Порядок цен минутки: окно → прогон. Таблица, а не `MinuteOrder(value.value)`:
#: совпадение строк двух перечислений — случайность, и переименование одного
#: из них сломало бы перевод молча. Здесь — громко, `KeyError` на новом члене.
_MINUTE_ORDERS: dict[MinutePriceOrder, MinuteOrder] = {
    MinutePriceOrder.NEAR_FIRST: MinuteOrder.NEAR_FIRST,
    MinutePriceOrder.ADVERSE_FIRST: MinuteOrder.ADVERSE_FIRST,
}


def minute_order_of(values: Settings) -> MinuteOrder:
    """Настройки окна → порядок обхода цен минутки для прогона по истории.

    Допущение прогона рядом с проскальзыванием (`run_costs`), а не настройка
    движка: минутки видит только исполнитель тестера. Минутки для `replay`
    собирает `app/minutes.py` с порядком отсюда, а не из умолчания
    `Minutes.order`, иначе выбор в окне не значит ничего.
    """
    return _MINUTE_ORDERS[values.minute_order]


def minute_bar_limit_of(values: Settings) -> int:
    """Настройки окна → наибольшая свеча (в минутах) для проверки по минуткам.

    Допущение прогона, как и порядок цен минутки: минутки подаются в прогон,
    только если включён скользящий уровень и свеча не крупнее этого числа;
    иначе уровень двигается только на закрытии свечи (`B-058`). Решает это
    тот, кто собирает прогон; здесь только перевод выбора окна в минуты.
    """
    return values.minute_bar_limit.minutes


#: Поле `LiveLimits` → поле окна, из которого оно берётся. Таблица плюс один
#: цикл, а не шесть строк конструктора: поле, заведённое исполнителю завтра
#: и здесь не названное, ловит тест полноты
#: (`tests/test_live_limits_settings.py`), а не память.
#:
#: ⚠️ `limit_exit_bars` здесь нет намеренно: сколько свечей ждать выхода
#: с пределом — это `time_exit_wait_bars` движка, одно число на движок
#: и исполнитель (находка проверки 2а/2б). Своего поля в окне у него нет
#: и не будет; связывает его тот, кто собирает исполнитель.
_LIVE_FROM_WINDOW: Final[dict[str, str]] = {
    "stale_after": "live_stale_after_sec",
    "event_wait": "live_event_wait_sec",
    "fill_wait": "live_fill_wait_sec",
    "cancel_wait": "live_cancel_wait_sec",
    "position_settle": "live_position_settle_sec",
    "reconnect_pauses": "live_reconnect_pauses_sec",
    # Решение 0067, Р-5: отступ цены FOK (проценты) и ожидание планки (секунды).
    "fok_percent": "live_fok_pct",
    "band_wait": "live_band_wait_sec",
    # D-196: защитный спред условной заявки скользящего тейка (проценты).
    "trailing_spread_percent": "live_trailing_spread_pct",
}


def _plain(value: float) -> str:
    """Число по-русски, без хвостовых нулей: `60`, `0,5`."""
    return f"{value:g}".replace(".", ",")


def _live_refused(field: str, said: str) -> SettingsRefused:
    """Отказ поля «Бой»: подпись окна, граница словами, что стоит сейчас."""
    return SettingsRefused(
        f"«{FIELD_CAPTIONS[field]}» — {live_limit_rule(field)}, а стоит «{said}». "
        "Прежние настройки остались в силе.",
        field=field,
    )


def _live_pauses(values: Settings, field: str) -> tuple[float, ...]:
    """Паузы переподключения в секундах — или отказ с подписью поля."""
    value = getattr(values, field)
    if live_limit_fits(field, value):
        return tuple(float(item) for item in value)
    raise _live_refused(field, _as_pauses(value))


def _live_number(values: Settings, field: str) -> float:
    """Одно число «Боя» в своей единице — или отказ с подписью поля."""
    value = getattr(values, field)
    if live_limit_fits(field, value):
        return float(value)
    raise _live_refused(field, _as_live(LIVE_LIMITS_BOUNDS[field].unit)(value))


def live_limits(values: Settings) -> LiveLimits:
    """Настройки окна → пределы ожидания боевого исполнителя. Или отказ вслух.

    Одна функция перевода на все пути: проверка при «Применить» и сборка
    исполнителя зовут её же, поэтому граница, проверенная в окне, — ровно
    та, что дойдёт до брокера (решение 0066, правило 16).

    ⚠️ Проверка здесь, а не только в `LiveLimits.__post_init__`: там
    граница «больше нуля», а окно держит разумные пределы
    (`LIVE_LIMITS_BOUNDS`), и отказ обязан назвать поле подписью окна —
    `SettingsRefused.field` открывает вкладку с ним.

    ⚠️ `limit_exit_bars` остаётся умолчанием `LiveLimits` — см.
    `_LIVE_FROM_WINDOW`. Его кладёт тот, кто собирает исполнитель, из
    `time_exit_wait_bars` движка.

    Класс — из `app/fact.py`, шва без `broker/`: этот модуль импортирует
    наблюдение (`app/observe.py`), которому брокер не положен по устройству.

    :raises SettingsRefused: число вне границ, NaN, пустой или длинный список
        пауз; `field` — имя поля окна.
    """
    pauses = _LIVE_FROM_WINDOW["reconnect_pauses"]
    # `Any`: имена полей приходят из таблицы, и тип каждого сверяет не mypy,
    # а `LiveLimits.__post_init__` и тест полноты таблицы.
    numbers: dict[str, Any] = {
        inner: _live_number(values, outer)
        for inner, outer in _LIVE_FROM_WINDOW.items()
        if outer != pauses
    }
    return LiveLimits(reconnect_pauses=_live_pauses(values, pauses), **numbers)


# ---------------------------------------------------------------------------
# Строки журнала об изменении настроек, о которых не расскажет никто другой
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class _Told:
    """Как назвать поле окна в журнале и как показать его значение."""

    label: str
    #: `Any`, а не `object`: сюда подставляются готовые оформители чисел
    #: (`fmt_percent`, `fmt_volume`), и обёртка вокруг каждого ради подписи
    #: была бы третьим местом, где число превращается в текст.
    show: Callable[[Any], str]
    #: Поле предохранителя: строка уходит **предупреждением** и вместе с тем,
    #: что предохранитель ещё не включён. Тихое «принято» читалось бы как
    #: «ограничение поставлено», а цена ошибки здесь — деньги на счёте.
    guard: bool = False
    #: Хвост строки после «было → стало» — когда изменение начнёт
    #: действовать, если не сразу. У полей «Бой» — `LIVE_LATER`
    #: (правка 5.2 гейта 04.11.2026): исполнитель читает их при сборке
    #: «факта» — включение боя, «Возобновить работу», перезапуск хода.
    tail: str = ""


def _as_text(value: object) -> str:
    """Строка как есть. Пустая — словом, а не пустым местом в журнале."""
    return str(value) if str(value) else "не задано"


def _as_steps(value: float) -> str:
    """Проскальзывание: число и единица, чтобы шаги не спутать с рублями."""
    return f"{fmt_number(value)} шагов цены"


def _as_days(value: object) -> str:
    """Глубина показа: ноль означает «вся история», а не «ноль дней»."""
    return "вся история" if value == 0 else f"{value} дн."


def _as_expiry_days(value: object) -> str:
    """Остановка перед экспирацией: «за N дн.», ноль — словами."""
    return "в последний день обращения" if str(value) == "0" else f"за {value} дн."


def _as_load_days(value: object) -> str:
    """Глубина загрузки: всегда число дней.

    Отдельно от `_as_days`, а не то же самое: у глубины **показа** ноль
    означает «вся история», а у глубины **загрузки** нуля нет вовсе —
    сколько именно отдаст биржа, до запроса неизвестно (`ui.models.Settings`).
    Общая функция превратила бы пришедший из старого файла ноль в обещание
    «скачаем всё», которого никто не давал.
    """
    return f"{value} дн."


def _as_live(unit: LiveUnit) -> Callable[[object], str]:
    """Число «Боя» в своей единице (`LIVE_LIMITS_BOUNDS`): «0,5 с», «2 %».

    Оформитель по единице из таблицы границ, а не «секунды» на всех (правка
    5.1 гейта 04.11.2026): отступ цены — проценты, и «2 с → 3 с» в журнале
    назвало бы его не тем.

    NaN и бесконечность — словами: JSON-разбор Питона пропускает `NaN`
    из файла настроек, и «nan с» в отказе человеку ничего не скажет.
    """

    def show(value: object) -> str:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return unit.show(value) if math.isfinite(value) else "не число"
        return str(value)

    return show


def _as_pauses(value: object) -> str:
    """Паузы переподключения: «1, 2, 5, 10, 30 с». Пустой список — словами."""
    if not isinstance(value, tuple) or not value:
        return "не заданы"
    return ", ".join(str(item) for item in value) + " с"


def _as_source(value: object) -> str:
    """Происхождение стоимости пункта. Пусто — не подтверждено, и так и сказано."""
    return str(value) if str(value) else "не подтверждено биржей"


def _as_switch(value: object) -> str:
    """Выключатель словом. `True`/`False` в журнале решений читать невозможно."""
    return "включён" if value else "выключен"


def _as_label(value: object) -> str:
    """Выбор из списка — той же подписью, что в окне, а не значением из файла."""
    label = getattr(value, "label", None)
    return label if isinstance(label, str) else str(value)


def _as_algorithm(value: object) -> str:
    """Имя алгоритма латиницей → его название. Незнакомое — как есть, и вслух.

    Отказа здесь нет: строка журнала, роняющая запись, лишила бы разбора
    ровно тот случай, ради которого её читают. Незнакомое имя названо
    и помечено — оно и есть та новость, за которой пришли в журнал.
    """
    try:
        return f"«{registry.find(str(value)).title}»"
    except registry.UnknownStrategy:
        return f"«{value}» — алгоритма с таким именем в этой сборке нет"


#: Поля окна, о которых рассказывает **порт**, потому что больше некому.
#:
#: Таблица, а не цепочка `if`, и это не вкус. 05.09.2026 к настройкам разом
#: добавились шесть полей, и все шесть менялись бы в журнале молча: строка
#: «Значения совпали с прежними» после смены глубины, шага цены или
#: проскальзывания (ТЗ §4.4 А требует обратного — строку с прежним и новым
#: значением на каждое изменение).
_WINDOW_TOLD: dict[str, _Told] = {
    "instrument": _Told("Инструмент", _as_text),
    "timeframe": _Told("Размер свечи", _as_text),
    # ⚠️ Смена алгоритма — самое крупное изменение, какое здесь бывает:
    # меняется не число в правиле, а само правило. Строка обязана называть
    # прежнее и новое **название**, а не имя латиницей из файла настроек:
    # в журнале это читает человек (ТЗ §4.4 А).
    #
    # ⚠️ Само правило словами дописывает порт отдельной строкой
    # (`HistoryPort._apply` → `rule_headline_of`): здесь названо, ЧТО
    # поменялось, там — во что оно превратилось.
    "strategy_id": _Told("Торговый алгоритм", _as_algorithm),
    "depth_days": _Told("Глубина показа", _as_days),
    # ⚠️ Своя строка, а не общая с глубиной показа. Это разные числа: одно
    # говорит, сколько показывать из имеющегося, другое — сколько скачать
    # с биржи. Общая строка в журнале не дала бы ответить, что именно
    # владелец счёта поменял (`D-068`).
    "history_depth_days": _Told("Глубина загрузки истории", _as_load_days),
    "expiry_halt_days": _Told("Остановка перед экспирацией", _as_expiry_days),
    # Шаг цены здесь больше не рассказывается: с Ф3 задачи З8 он поле
    # движка (`EngineSettings.price_step`, предел заявки на выход), и строку
    # пишет движок. Две строки об одном изменении быть не должно.
    # ⚠️ Само число рассказывает движок (`ruble_per_point` — его поле).
    # Здесь — только **происхождение**: «подсказано биржей» или «ввод руками».
    # Отдельная строка нужна потому, что величина плавающая: одно и то же
    # число, подтверждённое биржей вчера и введённое руками сегодня, —
    # разные основания доверять деньгам отчёта.
    "ruble_per_point_source": _Told("Стоимость пункта, источник", _as_source),
    "slippage_steps": _Told("Проскальзывание", _as_steps),
    # Допущение прогона, движок его не знает — рассказать больше некому.
    "minute_order": _Told("Порядок цен внутри минуты", _as_label),
    # Тоже допущение прогона: на свечах крупнее порога скользящий уровень
    # в прогоне двигается только на закрытии свечи (`B-058`).
    "minute_bar_limit": _Told("Наибольшая свеча для проверки по минуткам", _as_label),
    "log_directory": _Told("Каталог технического журнала", _as_text),
    # Плашка о конце срока токена (`B-121`): движок её не знает, рассказать
    # больше некому. Действует сразу — плашка перерисовывается на «Применить».
    "token_warn_days": _Told(
        "Предупреждение о конце срока токена", lambda value: f"за {value} дн."
    ),
    # Числа боевого исполнителя (вкладка «Бой», правило 16) — обходом
    # таблицы границ: поле «Боя», заведённое завтра, получит строку само,
    # и в своей единице. Подпись — та же, что у строки окна: человек ищет
    # поле по ней. Движок и алгоритм их не знают — рассказать больше некому.
    # Хвост — с какого момента действует (правка 5.2 гейта 04.11.2026).
    **{
        name: _Told(
            FIELD_CAPTIONS[name],
            _as_pauses if name == "live_reconnect_pauses_sec" else _as_live(bound.unit),
            tail=LIVE_LATER,
        )
        for name, bound in LIVE_LIMITS_BOUNDS.items()
    },
    # Три предохранителя: у каждого галочка и число, и в журнал идут оба.
    # Одна галочка без числа читалась бы как «включил и всё» — а включение
    # без числа не значит ничего; одно число без галочки читалось бы как
    # «ограничение поставлено» — а оно не поставлено, пока галочка снята.
    # ПРЕДОХРАНИТЕЛЬ ВЫКЛЮЧЕН НА ЭТАПЕ (D-113)
    # "volume_cap_enabled": _Told("Потолок объёма", _as_switch, guard=True),
    # "volume_cap": _Told("Потолок объёма, контрактов", fmt_volume, guard=True),
    # ПРЕДОХРАНИТЕЛЬ ВЫКЛЮЧЕН НА ЭТАПЕ (D-113)
    # "daily_loss_limit_enabled": _Told(
    #     "Дневной лимит убытка", _as_switch, guard=True
    # ),
    # "daily_loss_limit_pct": _Told(
    #     "Дневной лимит убытка, % от счёта", fmt_percent, guard=True
    # ),
    # "free_funds_reserve_enabled": _Told(
    #     "Запас свободных средств", _as_switch, guard=True
    # ),
    # "free_funds_reserve_pct": _Told(
    #     "Запас свободных средств, %", fmt_percent, guard=True
    # ),
}

#: Поля окна, о которых расскажет **движок** (`EngineSettings.changes_from`):
#: они переводятся в его настройки, и строку пишет он.
_TOLD_BY_ENGINE: frozenset[str] = frozenset({
    "window_start", "window_end", "close_on_time_end", "volume",
    "reversal_moment", "take_profit_enabled", "take_profit_pct",
    "trailing_enabled", "trailing_start_pct", "trailing_offset_pct",
    "trailing_step_pct", "after_take_profit", "commission_per_side_rub",
    "ruble_per_point",
    # Выход по концу окна и шаг цены (Ф3 задачи З8): поля движка.
    "time_exit_order", "time_exit_limit_pct", "time_exit_wait_bars",
    "price_step",
    # Р-10: строку «Заходить заново при обрыве связи: нет → да» пишет движок.
    "reenter_after_disconnect",
    # Календарь нерабочих дней: отметки уезжают в `EngineSettings.calendar`,
    # и строку «Календарь нерабочих дней: нет → 12.06.2026 не торгуем» пишет
    # движок. Своей строки в окне у него нет намеренно — двух строк об одном
    # изменении быть не должно.
    "calendar",
    # Дополнительное время (0075): строку «Дополнительное время: нет → …»
    # пишет движок, по той же причине, что у календаря.
    "extra_windows",
    "skipped_windows",
})

def _told_by_strategy() -> frozenset[str]:
    """Поля окна, о которых расскажет сам алгоритм (`changes_from`).

    ⚠️ Считается **по таблицам реестра**, а не перечисляется руками. Пять имён
    здесь были шестым списком тех же полей: список алгоритма, сборщик
    настроек, подписи снимка прогона, этот — и правые половины не сверяло
    ничто (`D-100`). Поле, добавленное алгоритму и забытое здесь, ловится
    теперь по построению.

    ⚠️ Берётся объединение по **всем** записям реестра, а не по выбранной,
    и цена названа вслух: поле, которое читает только второй алгоритм,
    при выбранном первом считается «рассказанным», хотя строки в журнале
    не будет — менять его при выбранном первом бессмысленно, робот его
    не читает. Правильный ответ на это — настройки алгоритма отдельным
    набором (§7.6 миниплана `strategy-modules-switchable.md`), а не список
    руками: список руками врал бы так же и вдобавок молча.
    """
    return frozenset(
        one.outer for entry in registry.entries() for one in entry.fields
    )


#: Считается один раз, при импорте: реестр за время работы не меняется.
_TOLD_BY_STRATEGY: Final[frozenset[str]] = _told_by_strategy()

#: Поля окна, принадлежащие алгоритму: всё, что читает хоть один алгоритм
#: реестра.
_ALGORITHM_OWNED: Final[frozenset[str]] = _TOLD_BY_STRATEGY


def unused_fields(strategy_id: str) -> frozenset[str]:
    """Поля окна, которые выбранный алгоритм **не читает** (`D-107`).

    Считается по таблице полей самого алгоритма (`StrategyEntry.fields`),
    а не списком руками: алгоритм объявляет, что читает, остальное
    из `_ALGORITHM_OWNED` — нечитаемое. При одном алгоритме ответ пуст;
    механизм оставлен для поддельного второго в проверках смены алгоритма.

    Окно гасит эти поля, журнал о их смене молчит — робот от них
    не меняется ничем. Незнакомое имя алгоритма — пусто: гасить по догадке
    нельзя, о незнакомом имени окно и так говорит вслух.
    """
    try:
        entry = registry.find(strategy_id)
    except registry.UnknownStrategy:
        return frozenset()
    reads = {one.outer for one in entry.fields}
    return _ALGORITHM_OWNED - reads


def _silent_fields() -> tuple[str, ...]:
    """Поля окна, о которых не расскажет никто. Пусто — про все есть строка."""
    known = {field.name for field in dataclasses.fields(Settings)}
    named = set(_WINDOW_TOLD) | _TOLD_BY_ENGINE | _TOLD_BY_STRATEGY
    return tuple(sorted(known - named))


#: Считается один раз, при импорте.
_SILENT_FIELDS: tuple[str, ...] = _silent_fields()


def _changes_by_field(
    previous: Settings, now: Settings, *, guard: bool
) -> list[tuple[str, str]]:
    """Изменённые поля одной половины таблицы — парами «поле, строка»."""
    return [
        (
            name,
            f"{told.label}: {told.show(getattr(previous, name))} → "
            f"{told.show(getattr(now, name))}" + (f" — {told.tail}" if told.tail else ""),
        )
        for name, told in _WINDOW_TOLD.items()
        if told.guard is guard and getattr(previous, name) != getattr(now, name)
    ]


def _changes(previous: Settings, now: Settings, *, guard: bool) -> list[str]:
    """Изменённые поля одной половины таблицы — строками «было → стало»."""
    return [line for _, line in _changes_by_field(previous, now, guard=guard)]


def window_changes(previous: Settings, now: Settings) -> list[str]:
    """Изменения полей, о которых не расскажут ни движок, ни торговый модуль.

    Инструмент, размер свечи, глубина показа, шаг цены, проскальзывание
    и каталог лога не существуют ни в `EngineSettings`, ни
    в настройках алгоритма. Пока строки не было, смена инструмента давала
    в журнал «Значения совпали с прежними», после чего программа показывала
    другой инструмент.

    Формат — тот же, что у движка: «Название: было → стало» (ТЗ §4.4 А).

    ⚠️ Поле, не названное ни в одной из трёх таблиц, попадает в журнал
    **отдельной строкой про само себя**. Уронить прогон из-за отсутствующей
    подписи было бы несоразмерно, а промолчать нельзя: молчание здесь
    означает изменение параметра по деньгам, которого нет в журнале.
    """
    # Поля, которые алгоритм, выбранный в `now`, не читает, строки не дают:
    # робот от них не меняется (`D-107`). Ключ — `now`:
    # если прежний алгоритм поле читал, а новый нет, влиять ему уже не на что.
    unused = unused_fields(now.strategy_id)
    lines = [
        line
        for name, line in _changes_by_field(previous, now, guard=False)
        if name not in unused
    ]
    if _SILENT_FIELDS and any(
        getattr(previous, name) != getattr(now, name) for name in _SILENT_FIELDS
    ):
        lines.append(
            "⚠️ Программа не умеет назвать изменения полей: "
            + ", ".join(_SILENT_FIELDS)
            + ". Они применены, но что именно поменялось — в журнале не видно"
        )
    return lines


def guard_changes(previous: Settings, now: Settings) -> list[str]:
    """Изменения полей предохранителей — отдельными строками.

    Отдельными потому, что читать их надо иначе, чем прочие настройки:
    это границы, за которые робот не выйдет, и цена ошибки здесь — деньги
    на счёте. Порт выводит их уровнем «предупреждение».

    ⚠️ Число само по себе ничего не ограничивает: предохранитель работает
    ровно тогда, когда стоит его галочка (`_GUARDS`). Поэтому строка
    про галочку идёт **вместе** со строкой про число, и обе — здесь.
    """
    return _changes(previous, now, guard=True)


#: Поля окна, за которыми стоят **деньги на счёте**: объём сделки, потолок
#: объёма, дневной лимит убытка, запас свободных средств, тариф комиссии.
#:
#: Отдельный список нужен ровно для одного: подтверждение «было → стало»
#: показывает эти строки первыми, крупнее и цветом. Смена периода средней
#: и смена объёма сделки читаются по-разному, и складывать их в один список
#: значит приучить человека жать «Да» не читая.
#:
#: ⚠️ Галочка предохранителя идёт вместе со своим числом: включённый потолок
#: без числа не значит ничего, а число при снятой галочке не ограничивает
#: ничего. Показать одно без другого — соврать.
MONEY_FIELDS: Final[frozenset[str]] = frozenset({
    "volume",
    # ПРЕДОХРАНИТЕЛЬ ВЫКЛЮЧЕН НА ЭТАПЕ (D-113)
    # "volume_cap_enabled",
    # "volume_cap",
    # ПРЕДОХРАНИТЕЛЬ ВЫКЛЮЧЕН НА ЭТАПЕ (D-113)
    # "daily_loss_limit_enabled",
    # "daily_loss_limit_pct",
    # "free_funds_reserve_enabled",
    # "free_funds_reserve_pct",
    "commission_per_side_rub",
})

#: Режим, на котором собираются обе стороны сравнения. Любой: он одинаков
#: у «было» и у «стало», поэтому строки про него не появится вовсе. Режим
#: живёт на панели управления, а не в окне настроек, и шаблон его не несёт.
_DIFF_MODE: Final[Mode] = Mode.REVERSE


def all_changes(previous: Settings, now: Settings) -> tuple[list[str], str]:
    """Все строки «было → стало» для пары наборов — из тех же трёх источников.

    Те же самые, что уходят в журнал решений (`HistoryPort.apply_settings`):
    окно (`window_changes`, `guard_changes`), движок и торговый модуль. Второе
    описание тех же изменений разошлось бы с первым молча, а расходиться ему
    ровно там, где человек подтверждает изменение параметра по деньгам.

    Вторым значением — причина, по которой перечислить не удалось. Настройки
    приходят из файла шаблона и могут быть негодны: подтверждение обязано
    сказать об этом, а не показать пустой список, читаемый как «ничего
    не меняется».

    ⚠️ **Про алгоритм спрашивается `rule_changes`, а не `changes_from`
    напрямую, и это правка `B-051`.** Здесь стояло
    `module_now.changes_from(module_was)` — сравнение поле в поле настроек
    **нового** алгоритма с настройками **старого**. У разных алгоритмов классы
    настроек разные, и такое сравнение невозможно по построению: оно падало
    `AttributeError`, а `AttributeError` в `except` ниже не входит. Падало
    **до** того, как настройки уйдут наружу, то есть второй торговый алгоритм
    из окна не выбирался вовсе — ни применение, ни отказ на несовместимой паре
    до этого места не доходили.

    ⚠️ Побочно закрыто расхождение, о котором говорит первый абзац этой же
    строки документации. Журнал решений собирает строки про правило
    **`rule_changes`** (`HistoryPort.apply_settings`), а здесь стояло своё,
    более бедное сравнение: в подтверждении не было строки «правило теперь
    читается так», а в журнале была. Два описания одних и тех же изменений
    уже разошлись — просто тихо. Теперь источник один.
    """
    # Перечень — про то, что будет **применено**: убранный алгоритм и
    # требования алгоритма выставляются так же, как при «Применить»
    # (`settled`), и строки про это идут первыми (решение 0063).
    now, adjusted = settled(now)
    try:
        engine_was = engine_settings(previous, _DIFF_MODE)
        engine_now = engine_settings(now, _DIFF_MODE)
        rule = rule_changes(previous, now)
    except (SettingsRefused, ValueError, TypeError) as error:
        return [], str(error)
    lines = list(adjusted)
    lines += window_changes(previous, now)
    lines += engine_now.changes_from(engine_was)
    lines += rule
    lines += guard_changes(previous, now)
    return lines, ""


def settings_diff(previous: Settings, now: Settings) -> SettingsDiff:
    """Что изменится при применении: отдельно деньги, отдельно всё остальное.

    Разделение сделано **подменой значений, а не разбором строк**. Строку
    пишет тот, кто знает поле (движок, торговый модуль, окно), и вытаскивать
    имя поля обратно из готовой фразы значило бы завести третье знание
    о том, как эта фраза устроена.

    Приём: собираются два промежуточных набора — «изменились только деньги»
    и «изменилось всё, кроме денег», — и каждый сравнивается с исходным.
    Строка появляется тогда и только тогда, когда её поле отличается, значит
    две половины в сумме дают в точности полный перечень. Это проверяется
    тестом, а не обещанием.
    """
    money_now = previous.replace(
        **{name: getattr(now, name) for name in MONEY_FIELDS}
    )
    rest_now = now.replace(
        **{name: getattr(previous, name) for name in MONEY_FIELDS}
    )
    money, trouble = all_changes(previous, money_now)
    rest, rest_trouble = all_changes(previous, rest_now)
    return SettingsDiff(
        money=tuple(money),
        other=tuple(rest),
        trouble=trouble or rest_trouble,
    )


def side_of(side: EngineSide) -> Side:
    """Сторона сделки движка → сторона окна."""
    return _SIDES[side]


def average_label(values: Settings) -> str:
    """Подпись линии на графике: `EMA(15) — линия торгового модуля`.

    ⚠️ Подпись собирает **сам алгоритм** (`StrategySettings.label`), а не
    сборка: как называется линия, знает тот, кто её считает. Прежняя редакция
    складывала её здесь из полей окна и короткого имени средней — то есть
    сборка знала, что алгоритм считает именно среднюю. Алгоритм, рисующий
    не среднюю, подписал бы линию «EMA(15)» и не упал бы.

    Пустая подпись — законный ответ: у алгоритма без линии подписывать нечего,
    и окно её тогда не показывает. Отказ собрать настройки подписью тоже
    не является: график рисуется и без неё, а причина отказа человеку уже
    сказана окном настроек, и второй раз в углу графика она не нужна.
    """
    try:
        short = strategy_settings(values).label
    except (SettingsRefused, ValueError):
        return ""
    return f"{short} — линия торгового модуля" if short else ""


def mode_of(mode: EngineMode) -> Mode:
    """Режим движка → режим окна. Обратный перевод, тоже явный."""
    for window_mode, engine_mode in _MODES.items():
        if engine_mode is mode:
            return window_mode
    raise SettingsRefused(f"режим движка «{mode}» окну неизвестен")


# ---------------------------------------------------------------------------
# Данные → то, что рисует окно
# ---------------------------------------------------------------------------

def window_candle(candle: MarketCandle) -> Candle:
    """Свеча слоя данных → свеча окна. **Единственное место перевода.**

    На ось идёт **начало** интервала: биржевая свеча подписывается временем
    открытия, и терминал брокера рисует её так же. Пятиминутка 12:55–13:00
    стоит на отметке 12:55 в обеих программах — иначе сверка глазами,
    ради которой график и делается, невозможна.

    ⚠️ Время закрытия (`engine.close_time`) сюда не идёт и не должно: по нему
    движок решает, попала ли свеча в торговое окно, и это отдельное
    соглашение (ARCHITECTURE.md §6). Оно осталось нетронутым, переехала
    только подпись на оси.
    """
    return Candle(
        opens_at=candle.time,
        open=candle.open,
        high=candle.high,
        low=candle.low,
        close=candle.close,
        volume=candle.volume,
    )


def average_line(
    points: Sequence[tuple[datetime, float]], timeframe: Timeframe
) -> tuple[LinePoint, ...]:
    """Линия средней. Значения пришли от торгового модуля — здесь только форма.

    Время у точки — закрытие свечи, на которой значение посчитано
    (`backtest/history.py`): торговый модуль живёт в соглашении движка.
    На оси та же свеча стоит своим открытием, поэтому точка переводится
    `chart_time`. Без перевода линия средней сползла бы на бар вправо
    относительно свечей — и на глаз выглядела бы как опережение сигнала.
    """
    return tuple(
        LinePoint(time=chart_time(moment, timeframe), value=value)
        for moment, value in points
    )


def decision_row(entry: JournalEntry, *, origin: RunOrigin | None = None) -> DecisionRow:
    """Строка журнала движка → строка журнала окна. Текст не трогаем.

    Причина приходит готовой фразой из `engine/`. Окно её не сочиняет,
    не сокращает и не подменяет кодом — здесь тоже.

    ⚠️ `origin` называет тот, кто затеял прогон: движок про боевой режим
    и симуляцию не знает и знать не должен (ARCHITECTURE.md §1). Не назвали —
    строка так и уедет в выгрузку с пометкой «прогон не назван»: подставить
    сюда «боевой режим» по умолчанию значило бы соврать в отчёте, по которому
    выбирают объём.
    """
    return DecisionRow(
        time=entry.at,
        event=entry.event,
        reason=entry.reason,
        level=_LEVELS[entry.level],
        origin=origin,
    )


def trade_row(deal: Deal, *, origin: RunOrigin | None = None) -> TradeRow:
    """Сделка модели исполнения → строка журнала сделок.

    ⚠️ `profit_rub` — **чистый результат сделки**, если тариф комиссии задан,
    и валовый, если нет. Второе видно по пустой колонке «Комиссия»: `None`
    там означает «тариф не задан», а не «комиссия нулевая». Подставить ноль
    значило бы объявить любую сделку окупившей комиссию (DOMAIN.md §5).

    `profit_pct` — движение цены в процентах от цены входа. Комиссия в процент
    не входит: это движение рынка, а не результат кошелька.

    ⚠️ `origin` — см. `decision_row`: происхождение называет тот, кто затеял
    прогон, а не сделка. Не назвали — так и будет написано в выгрузке.
    """
    return TradeRow(
        entry_time=deal.entry_time,
        exit_time=deal.exit_time,
        side=_SIDES[deal.side],
        volume=deal.volume,
        entry_price=deal.entry_price,
        exit_price=deal.exit_price,
        exit_reason=deal.exit_reason.label,
        profit_rub=deal.net if deal.net is not None else deal.gross,
        profit_pct=deal.percent,
        commission_rub=deal.commission,
        trade_id=deal.entry_order_id,
        origin=origin,
        profit_points=deal.points,
    )


def decision_record(entry: JournalEntry) -> DecisionRecord:
    """Строка журнала движка → строка для базы. Текст не трогаем.

    ⚠️ Перекладка нужна не для красоты. `market/` не импортирует ни один слой
    проекта (ARCHITECTURE.md §2), поэтому `engine.JournalEntry` дойти до базы
    сам не может; типы у слоя данных свои, и совпадением форм здесь никто
    не пользуется — ровно как со свечой, чьё структурное соответствие уже
    один раз сдвинуло весь график на бар.
    """
    return DecisionRecord(
        at=entry.at,
        event=entry.event,
        reason=entry.reason,
        level=_STORED_LEVELS[entry.level],
    )


def trade_record(deal: Deal, symbol: str) -> TradeRecord:
    """Сделка прогона → запись журнала сделок.

    ⚠️ `gross` и `net` кладутся **посчитанными**, а не восстанавливаются
    при чтении. Журнал — свидетельство: он хранит то, что было посчитано
    в тот день, тем тарифом и тем весом пункта. Пересчёт при чтении менял бы
    прошлые сделки при смене тарифа, то есть переписывал бы журнал задним
    числом.

    `net is None` при незаданном тарифе — не ноль. Ноль объявил бы любую
    сделку окупившей комиссию (DOMAIN.md §5).

    `symbol` отдельным доводом: у `Deal` инструмента нет — прогон идёт
    по одному инструменту, и знает его тот, кто прогон затеял.
    """
    return TradeRecord(
        symbol=symbol,
        side=_STORED_SIDES[deal.side],
        volume=deal.volume,
        entry_time=deal.entry_time,
        entry_price=deal.entry_price,
        entry_order_id=deal.entry_order_id,
        exit_time=deal.exit_time,
        exit_price=deal.exit_price,
        exit_order_id=deal.exit_order_id,
        exit_reason=deal.exit_reason.label,
        gross=deal.gross,
        commission=deal.commission,
        net=deal.net,
        ruble_per_point=deal.ruble_per_point,
    )


def order_record(
    order: OrderRequest, *, close: float, average: float | None, phase: DecisionPhase
) -> OrderRecord:
    """Заявка движка → строка заявок прогона для базы.

    `close` и `average` — закрытие и средняя бара, на разборе которого заявка
    родилась: по ним разбор сделки говорит, почему робот решил так. `phase` —
    как этот бар пришёл к движку (`market.DecisionPhase`). Уровень
    тейка (`price` вооружения) и предел выхода по времени (`limit_price`)
    кладутся своими колонками — ответ владельца счёта В4.

    Действие и причина выхода — машинными значениями движка, а не подписями:
    подпись меняется вместе с окном, значение остаётся.
    """
    return OrderRecord(
        order_id=order.order_id,
        at=order.submitted_at,
        kind=OrderKind.SUBMITTED,
        action=order.action.value,
        side=_STORED_SIDES[order.side],
        volume=order.volume,
        reason=order.reason,
        exit_reason="" if order.exit_reason is None else order.exit_reason.value,
        target_id=order.target_id or "",
        close_price=close,
        average=average,
        level=order.price,
        limit_price=order.limit_price,
        phase=phase,
    )


def level_hit_record(
    plan: Plan, *, volume: float, close: float, average: float | None, phase: DecisionPhase
) -> OrderRecord:
    """Касание сторожимого уровня → строка заявок прогона для базы.

    Касание — **решение выхода**: время у строки — закрытие бара, на котором
    уровень задет (`Plan.decided_at`), уровень — тот, по которому робот
    рассчитывал выйти. Сделка по нему исполняется отдельно, со своим временем
    и своей ценой. Объём у расчёта не хранится (`backtest.Plan`) и приходит
    от вызывающего — из заявки вооружения с тем же именем.
    """
    return OrderRecord(
        order_id=plan.order_id,
        at=plan.decided_at,
        kind=OrderKind.LEVEL_HIT,
        action=plan.action.value,
        side=_STORED_SIDES[plan.side],
        volume=volume,
        exit_reason="" if plan.exit_reason is None else plan.exit_reason.value,
        close_price=close,
        average=average,
        level=plan.price,
        phase=phase,
    )


#: Что сделала строка заявки — словами. Ключ — вид строки и действие машинным
#: значением движка; `{side}` — сторона позиции, `{reason}` — вид уровня
#: подписью из сделки («тейк-профит», «скользящий уровень»).
#: Таблица, а не цепочка `if`: новое действие движка — одна строка здесь,
#: а забытое читается подписью «заявка (имя действия)», а не пустотой.
_STEP_WORDS: dict[tuple[OrderKind, str], str] = {
    (OrderKind.SUBMITTED, OrderAction.OPEN.value): "заявка на вход в {side}",
    (OrderKind.SUBMITTED, OrderAction.CLOSE.value): "заявка на выход из {side}а",
    (OrderKind.SUBMITTED, OrderAction.ARM_TAKE_PROFIT.value): "тейк {side}а выставлен",
    (OrderKind.SUBMITTED, OrderAction.CANCEL_TAKE_PROFIT.value): "тейк {side}а снят",
    (OrderKind.LEVEL_HIT, OrderAction.CLOSE.value): "задет уровень: {reason}",
}


def _step_what(record: OrderRecord, label: str) -> str:
    """Что сделала заявка — словами, по таблице `_STEP_WORDS`.

    `label` — причина выхода сделки подписью: у касания вид уровня назван
    ею, а не машинным значением строки — подпись причины принадлежит
    `engine/`, и второй её перевод здесь разошёлся бы с первым.
    """
    side = _SIDES_OF_STORED[record.side].label.lower()
    words = _STEP_WORDS.get((record.kind, record.action))
    if words is None:
        return f"заявка ({record.action})"
    return words.format(side=side, reason=label or "уровень")


def order_words(record: OrderRecord) -> str:
    """Что сделала строка заявки — словами, для ленты «Отладка».

    Та же таблица `_STEP_WORDS`, что у разбора сделки: второй перевод
    действий движка разошёлся бы с первым. Вид уровня у касания — подписью
    причины выхода из `engine/`, а не машинным значением строки.
    """
    label = ExitReason(record.exit_reason).label if record.exit_reason else ""
    return _step_what(record, label)


def _order_step(record: OrderRecord, label: str, *, reason: str | None = None) -> OrderStep:
    """Строка заявки → шаг разбора. Числа — как записаны, ни одно не считается."""
    return OrderStep(
        at=record.at,
        what=_step_what(record, label),
        reason=record.reason if reason is None else reason,
        close=record.close_price,
        average=record.average,
        level=record.level,
        limit=record.limit_price,
    )


def _exit_step(
    hit: OrderRecord | None, order: OrderRecord | None, label: str
) -> OrderStep | None:
    """Решение о выходе: касание уровня, если оно было, иначе заявка выхода.

    У касания своей причины нет: она у заявки вооружения, которой уровень
    стоял (`order`), — «тейк сторожится на уровне …». Предел выхода
    по времени — тоже у заявки.
    """
    if hit is None:
        return None if order is None else _order_step(order, label)
    step = _order_step(hit, label, reason=order.reason if order is not None else "")
    if order is not None and order.limit_price is not None:
        step = replace(step, limit=order.limit_price)
    return step


def row_of_decision_record(record: DecisionRecord) -> DecisionRow:
    """Строка журнала решений прогона симуляции → строка окна.

    Из записи, а не из прочитанной строки: разбор сделки собирается одной
    функцией и из памяти хода, и из базы (`app/paper_report.py`), и вход
    у неё один — записи. Происхождение — симуляция: записи пишет только она.
    """
    return DecisionRow(
        time=record.at,
        event=record.event,
        reason=record.reason,
        level=_LEVELS_OF_STORED[record.level],
        origin=RunOrigin.PAPER,
    )


@dataclass(frozen=True, slots=True)
class TradeLinks:
    """Строки прогона, принадлежащие одной сделке (миниплан §3).

    Находит их `app/paper_report.py::links`; здесь только тип, чтобы перевод
    в слова (`trade_story`) не зависел от того, как строки искались.
    `entry` — заявка входа, `exit_order` — заявка выхода (у выхода по уровню —
    вооружение, которым уровень стоял), `hit` — касание уровня. `None` —
    строки в базе нет. `entry_rows` и `exit_rows` — журнал решений баров,
    на которых решены вход и выход.
    """

    entry: OrderRecord | None = None
    exit_order: OrderRecord | None = None
    hit: OrderRecord | None = None
    entry_rows: tuple[DecisionRecord, ...] = ()
    exit_rows: tuple[DecisionRecord, ...] = ()


def trade_story(
    trade: TradeRecord, links: TradeLinks, *, session: JournalSession, phase: Phase
) -> TradeStory:
    """Сделка симуляции и её строки → разбор для окна (`ui.trade_story`).

    Какие строки чьи, решает `app/paper_report.py` (связь сделки с заявками,
    миниплан §3); здесь только перевод машинных значений в слова. Причина
    выхода — подпись из сделки: она записана при закрытии и с окном
    не меняется.
    """
    return TradeStory(
        run_id=session.id,
        run_started=session.started_at,
        phase=phase,
        exit_reason=trade.exit_reason,
        entry=None if links.entry is None else _order_step(links.entry, trade.exit_reason),
        exit=_exit_step(links.hit, links.exit_order, trade.exit_reason),
        entry_rows=tuple(row_of_decision_record(row) for row in links.entry_rows),
        exit_rows=tuple(row_of_decision_record(row) for row in links.exit_rows),
        settings=session.settings,
    )


def row_of_stored_decision(stored: StoredDecision) -> DecisionRow:
    """Строка журнала решений из базы → строка журнала окна.

    ⚠️ Происхождение прогона едет вместе со строкой и **не теряется здесь**.
    Прежде терялось: у строки окна такого поля не было, и гарантия «по строке
    видно, боевая ли она» умирала ровно на этой перекладке — в выгрузке,
    то есть в том самом отчёте за день, из числа сделок в котором владелец
    счёта выбирает объём (решение 0011, задача Э1-10б).

    Окно при этом по-прежнему показывает журнал **одного** прогона за раз:
    поле — про честность строки, а не разрешение мешать прогоны в одной
    таблице. Отбор делает `CandleStore.decisions`, и он же теперь без явной
    просьбы не смешивает.
    """
    return DecisionRow(
        time=stored.at,
        event=stored.event,
        reason=stored.reason,
        level=_LEVELS_OF_STORED[stored.level],
        origin=_ORIGINS_OF_STORED[stored.origin],
    )


def row_of_stored_trade(stored: StoredTrade) -> TradeRow:
    """Сделка из базы → строка журнала сделок окна.

    Числа берутся записанными, а не считаются заново, — по той же причине,
    по какой они записаны: тариф с тех пор мог измениться.

    Происхождение прогона едет со сделкой — разбор в `row_of_stored_decision`.
    """
    return TradeRow(
        entry_time=stored.entry_time,
        exit_time=stored.exit_time,
        side=_SIDES_OF_STORED[stored.side],
        volume=stored.volume,
        entry_price=stored.entry_price,
        exit_price=stored.exit_price,
        exit_reason=stored.exit_reason,
        profit_rub=stored.net if stored.net is not None else stored.gross,
        profit_pct=stored.percent,
        commission_rub=stored.commission,
        trade_id=stored.entry_order_id,
        origin=_ORIGINS_OF_STORED[stored.origin],
        profit_points=stored.points,
    )


def trades_summary(run: HistoryRun) -> TradesSummary:
    """Итог прогона → итог под таблицей. Ни одного числа заново.

    ⚠️ На вход идёт **прогон целиком**, а не его `Summary`, и это не удобство.
    Вместе с деньгами отсюда уезжает оговорка (`backtest.headline`): чем
    показанный итог отличается от выписки со счёта. Оговорка считается из
    самого прогона — из издержек, числа исполнений, выходов по уровню
    и отрезка дат, — и по одному `Summary` её не получить.
    Разъехаться с числом она теперь не может: место у неё то же поле того же
    объекта, который несёт прибыль (решение 0030).
    """
    summary = run.summary
    return TradesSummary(
        headline=headline(run),
        trades=summary.trades,
        profitable_share=summary.profitable_share,
        net_profit_rub=summary.net_profit,
        gross_profit_rub=summary.gross_profit,
        commission_rub=summary.commission,
        max_drawdown_rub=summary.max_drawdown,
        reversals=summary.reversals,
        profit_factor=summary.profit_factor,
    )


#: Насколько вперёд от последней свечи ряда продолжается разбор затенения.
#: Константа показа, а не торговое число: на решения робота она не влияет,
#: только на то, докуда вправо нарисована полоса. Суток хватает с запасом:
#: в будний день полоса успевает дойти до ближайшего открытия окна, а дальше
#: правого края экрана её всё равно не видно.
_SHADE_AHEAD: Final = timedelta(days=1)


def _bars_ahead(last: MarketCandle) -> Iterator[MarketCandle]:
    """Воображаемые бары того же таймфрейма после `last` — на `_SHADE_AHEAD` вперёд.

    Первый из них стоит на месте растущей свечи, которую порт дорисовывает
    после прогона (`_keep_forming`), остальные — будущее справа. Цены у них
    чужие и не читаются: нужно только время, и закрытие считается тем же
    `close_time`, что у настоящих свечей.
    """
    step = last.timeframe.delta
    for count in range(1, _SHADE_AHEAD // step + 1):
        yield last.replace(time=last.time + count * step)


def shades_of(
    candles: Sequence[MarketCandle], settings: EngineSettings
) -> tuple[Shade, ...]:
    """Затенить время, в которое робот молчал.

    Вопрос «внутри ли окна» задаётся **самому движку** — `window_at` (плановое
    время с дополнительным, все окна каждого дня, решение 0075) и
    `day_verdict`, — а не решается здесь заново. Граница окна считается
    по времени закрытия свечи, неравенства строгие; вторая реализация того же
    правила разошлась бы с первой молча, и на графике была бы затенена
    не та половина (ARCHITECTURE.md §6).

    ⚠️ Здесь два времени одной свечи, и путать их нельзя. **Решает** движок
    по закрытию (`closes_at`), **ставится** полоса по открытию (`candle.time`),
    потому что так размечена ось (`window_candle`). Взять закрытие и для
    подписи — значит сдвинуть полосу на бар: она начнётся там, где стоит
    метка «Выход по концу окна», и накроет свечу, на которой робот ещё
    торговал. Взять открытие и для решения — значит сдвинуть на бар само
    торговое окно и разойтись с журналом решений.

    Границы полосы — отметки первой и последней молчащей свечи; на полсвечи
    в обе стороны её раздвигает рисующий слой (`ui/chart/painter_surface.py::
    _shade_edges`, B-123): ширина свечи известна только ему, и вторая
    разметка оси здесь разошлась бы с ним молча.

    Причин молчать несколько — вне окна, выходной, отметка владельца счёта,
    закрытая биржа, — и полоса называет ту, которая была. Различает их движок
    (`day_verdict`), не мы: вторая реализация правила разошлась бы с первой
    молча, и на графике была бы затенена не та половина.

    ⚠️ Разбор не кончается на последней свече ряда. Справа от неё — растущая
    свеча и будущее, и прежде полоса обрывалась на последней закрытой: в 07:22
    при окне 09:10–11:00 правый край графика выглядел как идущее окно
    (17.11.2026). Поэтому за рядом тот же разбор идёт по воображаемым барам
    того же таймфрейма (`_bars_ahead`) — тем же закрытием и теми же
    предикатами движка, — и полоса продолжается без шва. Продолжение живёт
    здесь, а не у вызывающего: забыть его в проводке нельзя.
    """
    if not candles:
        return ()
    shades: list[Shade] = []
    start: datetime | None = None
    end: datetime | None = None
    outside = False
    rules: set[DayRule] = set()
    for candle in chain(candles, _bars_ahead(candles[-1])):
        closes_at = close_time(candle)
        # ⚠️ Окно «весь день» (начало равно концу) отдельной проверки не имеет
        # намеренно: `contains` для него возвращает True всегда, и единственной
        # причиной молчания остаётся нерабочий день. Ранний возврат по
        # `whole_day` стоял выше и оставлял график полностью незатенённым —
        # включая выходные, про которые журнал в тот же момент писал
        # «торговля в выходные выключена».
        inside = window_at(
            closes_at, settings.window, settings.extra_windows, skipped=settings.skipped_windows
        ) is not None
        verdict = day_verdict(
            closes_at,
            trade_in_weekend=settings.trade_in_weekend,
            calendar=settings.calendar,
            exchange=settings.exchange_days,
            hours=settings.hours,
        )
        if not inside or not verdict.trading:
            # Решение — по закрытию (выше), отметка на оси — по открытию.
            start = candle.time if start is None else start
            end = candle.time
            outside = outside or not inside
            if not verdict.trading:
                rules.add(verdict.rule)
            continue
        if start is not None and end is not None:
            shades.append(Shade(
                start, end, ShadeKind.OUTSIDE_WINDOW, _quiet(settings, outside, rules)
            ))
        start = end = None
        outside = False
        rules = set()
    if start is not None and end is not None:
        shades.append(Shade(
            start, end, ShadeKind.OUTSIDE_WINDOW, _quiet(settings, outside, rules)
        ))
    return tuple(shades)


#: Почему день оказался нерабочим — словами для подписи полосы. Таблица,
#: а не тройка `if`: правило, заведённое в `engine/window.py` завтра, ловится
#: проверкой полноты (`tests/test_app_convert.py`), а не молчаливым «выходной»
#: под днём, который владелец счёта пометил сам.
_QUIET_OF_RULE: dict[DayRule, str] = {
    DayRule.WEEKEND: "торговля в выходные выключена",
    DayRule.OWNER_OFF: "вы пометили эти дни нерабочими",
    DayRule.ALL_SKIPPED: "на эти даты вы убрали всё время",
    DayRule.EXCHANGE_CLOSED: "биржа в эти дни не работает",
}


def _quiet(settings: EngineSettings, outside: bool, rules: set[DayRule]) -> str:
    """Подпись полосы: почему робот здесь молчал.

    Про выход по концу окна говорится только когда он включён: строка
    «позиция закрывается по концу окна» при выключенном `close_on_time_end`
    обещала бы выход, которого не будет.

    Порядок причин в подписи — порядок таблицы, а не порядок обхода набора:
    одна и та же полоса обязана подписываться одинаково от прогона к прогону.
    """
    if rules and outside:
        return "Робот молчал: нерабочие дни и время вне торгового окна"
    if rules:
        why = ", ".join(
            text for rule, text in _QUIET_OF_RULE.items() if rule in rules
        )
        return f"Нерабочий день: {why}, входов нет"
    if settings.closes_by_time:
        return "Вне торгового окна: входов нет, позиция закрывается по концу окна"
    return (
        "Вне торгового окна: входов нет. «Закрывать в конце окна» выключено — "
        "открытая позиция остаётся до сигнала средней"
    )


def bar_open(moment: datetime, timeframe: Timeframe) -> datetime:
    """Момент внутри бара → **метка этого бара на оси**, то есть его открытие.

    ⚠️ Без этого перевода слой «факт» уезжает на одну свечу, и уезжает молча.
    У сделки время — момент внутри бара (у модели исполнения прототипа это
    начало свечи исполнения, в бою — секунда исполнения где-то в середине).
    На оси у бара одна отметка, и метка обязана встать на неё, а не между
    свечами: иначе главный вопрос слоёв «факт правее по времени или нет»
    (DOMAIN.md §8) остаётся без ответа.

    Граница бара считается функцией слоя данных (`market.bar_start`), а не
    делением здесь: сетка баров одна на программу.
    """
    return bar_start(moment, timeframe)


def chart_time(closes_at: datetime, timeframe: Timeframe) -> datetime:
    """Время **закрытия** бара (соглашение движка) → метка этого бара на оси.

    Движок штампует свои решения закрытием свечи, на которой решение принято:
    `Plan.decided_at`, время строки журнала, границы торгового окна. Ось
    графика размечена открытиями. Разница ровно в один таймфрейм, и она
    касается **каждого** времени, приехавшего из движка на график.

    ⚠️ Направление легко перепутать местами: закрытие бара численно равно
    открытию **следующего**. Отсюда `бар, который закрылся в этот момент` —
    предыдущий, а не тот, что начинается. Вычитание сделано до `bar_open`,
    чтобы результат лёг на сетку баров даже если на вход пришло время,
    границей бара не являющееся.
    """
    return bar_open(closes_at - timeframe.delta, timeframe)


#: Подпись причины выхода, когда скользящий тейк вёл брокер условной заявкой
#: (`D-196`, B-104). Движок подписывает такой выход «скользящий уровень» —
#: он не знает, кто вёл уровень; знает журнал команд (`app/live_history.py`).
BROKER_TRAILING = "скользящий тейк у брокера"


@dataclass(frozen=True, slots=True)
class AtBroker:
    """Что брокер сообщил о сделках боя сверх движка — для меток «Факта» (B-104).

    `executed` — имя заявки → момент исполнения у брокера (секунда, а не свеча);
    `trailing` — имена выходов, уровень которых вёл брокер условной заявкой.
    Собирает `app/live_history.py::at_broker` из журнала команд.
    """

    executed: Mapping[str, datetime] = dataclasses.field(default_factory=dict)
    trailing: frozenset[str] = frozenset()


def markers_and_paths(
    run: HistoryRun,
    pairs: Sequence[Pair],
    reversals: frozenset[str],
    timeframe: Timeframe,
    *,
    pending: Unfilled,
    broker: AtBroker | None = None,
    simulation: bool = False,
) -> tuple[tuple[Marker, ...], tuple[TradePath, ...]]:
    """Метки и линии обоих слоёв: «прогноз» и «факт» (DOMAIN.md §8).

    Слой определяется тем, откуда пришло число, а не оформлением: `plan` — то,
    что робот рассчитал, `fill` — то, что произошло. Пара связывается именем
    заявки, а не догадкой по времени и цене.

    Пять случаев таблицы DOMAIN.md §8 выражены так:

    * обе метки есть — пара, подсказка называет расхождение в пунктах и рублях;
    * **факта нет** — метка «сигнал пропущен» на слое прогноза;
    * **факта нет, а заявка ждёт** открытия следующей свечи (`run.waiting`) —
      метка «заявка подана», а не ⊗: просьба владельца счёта 12.10.2026,
      решение 0065. У остановленного робота ждущих нет: его заявка уже
      не исполнится, и честная метка у неё — ⊗. На закреплённом отрезке —
      тоже ⊗, но со своей подсказкой: прогон кончился до исполнения
      (`Unfilled.CUT`);
    * **прогноза нет** — метка «сделка вне расчёта» на слое факта. Разбирается
      как дефект, поэтому у неё своя форма и свой цвет, а не общая;
    * **бой: после выхода по условной у брокера** (`broker`, `D-196`, B-104)
      сделки без пары — не дефект и не «сигнал пропущен»: брокер ведёт уровень
      по сделкам и без шага, «прогноз» — сам, по минуткам с шагом, и дальше
      слои идут разными сделками. Метка — обычная своего слоя, подсказка
      объясняет расхождение словами.

    :param broker: что брокер сообщил о сделках боя — время исполнения
        и выходы по условной. `None` — не бой: метки как прежде.
    :param simulation: залитые метки — исполнения модели, а не брокера
        (симуляция, прогон по истории; признак `RobotState.simulation`).
        Подсказка пары называет исполнение «Симуляция», а не «Фактическая».

    :param pending: что будет с заявками из `run.waiting` по сведениям
        **порта** — того, чего движок этого прогона не знает. Считает порт
        (`app.port._pending_of`), порядок причин — там. `WAITING` — исполнятся
        по открытию следующей свечи, часы. `CUT` — прогон идёт
        по закреплённому отрезку тестера (решение 0050): свечи после отрезка
        в прогон не войдут, даже если они есть в базе (находка `/review`
        12.10.2026). `MISSED` — робот остановлен у порта: остановка
        не из движка (исход заявки у брокера неизвестен, остановка, поднятая
        из базы после перезапуска, решение 0054) закрывает живой ход,
        и окну показан прогон по истории, у движка которого `halted` пуст,
        а заявка в `waiting`. По одному `run.halted` её рисовало бы часами
        «заявка подана» — обещание сделки, которой не будет.

        Остановка **движка** (`run.halted`) проверяется здесь и главнее
        всего, что сказал порт: заявке не исполниться по её причине,
        и подсказка отсылает к журналу, а не к границе отрезка.
    """
    fate = Unfilled.MISSED if run.halted else pending
    unfilled = {order_id: fate for order_id in run.waiting}
    since = _broker_apart_since(run, broker)
    markers: list[Marker] = []
    for pair in pairs:
        apart = _apart(pair, since, unfilled)
        note = _divergence(
            pair, unfilled, broker=broker, since=since if apart else None,
            simulation=simulation,
        )
        if pair.plan is not None:
            markers.append(Marker(
                time=chart_time(pair.plan.decided_at, timeframe),
                price=pair.plan.price,
                kind=_plan_kind(pair, reversals, unfilled, apart=apart),
                layer=Layer.PLAN,
                tooltip=note,
                pair_id=pair.order_id,
            ))
        if pair.fill is not None:
            markers.append(Marker(
                time=bar_open(pair.fill.at, timeframe),
                price=pair.fill.price,
                kind=(
                    MarkerKind.UNPLANNED if pair.plan is None and not apart
                    else _fill_kind(pair, reversals)
                ),
                layer=Layer.FACT,
                tooltip=note,
                pair_id=pair.order_id,
            ))

    plans = {pair.order_id: pair.plan for pair in pairs}
    paths: list[TradePath] = []
    for deal in run.deals:
        side = _SIDES[deal.side]
        profitable = (deal.net if deal.net is not None else deal.gross) > 0
        paths.append(TradePath(
            entry_time=bar_open(deal.entry_time, timeframe),
            entry_price=deal.entry_price,
            exit_time=bar_open(deal.exit_time, timeframe),
            exit_price=deal.exit_price,
            side=side, layer=Layer.FACT, profitable=profitable,
        ))
        entry, exit_ = plans.get(deal.entry_order_id), plans.get(deal.exit_order_id)
        if entry is not None and exit_ is not None:
            paths.append(TradePath(
                entry_time=chart_time(entry.decided_at, timeframe),
                entry_price=entry.price,
                exit_time=chart_time(exit_.decided_at, timeframe),
                exit_price=exit_.price,
                side=side, layer=Layer.PLAN, profitable=None,
            ))
    return tuple(markers), tuple(paths)


def _entry_kind(side: EngineSide, order_id: str, reversals: frozenset[str]) -> MarkerKind:
    """Вход, переворот или выход. Что из этого — решено не здесь.

    Переворотом вход называет `backtest.reversal_entries`, и определение там
    одно на отчёт и на график.
    """
    if order_id in reversals:
        return MarkerKind.REVERSAL
    return MarkerKind.ENTRY_LONG if side is EngineSide.LONG else MarkerKind.ENTRY_SHORT


class Unfilled(enum.Enum):
    """Почему у расчёта нет исполнения. От этого метка и подсказка.

    Открыт порту: что будет с ждущими заявками прогона, знает он, а метку
    и подсказку по причине выбирает эта таблица (`_UNFILLED`).
    """

    #: Заявки нет среди ждущих, или робот остановлен: «не состоялся».
    MISSED = enum.auto()
    #: Заявка подана и исполнится по открытию следующей свечи (решение 0065).
    WAITING = enum.auto()
    #: Заявка подана, но закреплённый отрезок кончился раньше исполнения.
    CUT = enum.auto()


#: Метка и хвост подсказки после цены расчёта — по причине. Таблица, а не
#: ветки: метка и подсказка одного случая обязаны говорить одно и то же,
#: и здесь они стоят в одной строке.
_UNFILLED: Final[dict[Unfilled, tuple[MarkerKind, str]]] = {
    Unfilled.MISSED: (
        MarkerKind.MISSED,
        " — не состоялся. Причина — в журнале решений.",
    ),
    Unfilled.WAITING: (
        MarkerKind.WAITING,
        "\nЗаявка подана и исполнится по открытию следующей свечи — "
        "тогда рядом встанет метка факта.",
    ),
    Unfilled.CUT: (
        MarkerKind.MISSED,
        "\nЗаявка подана на последней свече отрезка, но прогон кончился "
        "до исполнения: она исполнилась бы по открытию следующей свечи, "
        "а та — за границей отрезка и в прогон не входит.",
    ),
}


def _plan_kind(
    pair: Pair, reversals: frozenset[str], unfilled: Mapping[str, Unfilled],
    *, apart: bool = False,
) -> MarkerKind:
    """Метка слоя «прогноз». Расчёт без сделки — по причине (`_UNFILLED`).

    Ждущая заявка — «заявка подана»; прочее без сделки — ⊗. Кроме сделки
    «прогноза» после выхода по условной у брокера (`apart`, B-104): у боя
    её нет штатно, и метка — обычная, а не «сигнал пропущен».
    """
    assert pair.plan is not None
    if pair.fill is None and not apart:
        kind, _ = _UNFILLED[unfilled.get(pair.order_id, Unfilled.MISSED)]
        return kind
    if pair.plan.action is OrderAction.OPEN:
        return _entry_kind(pair.plan.side, pair.order_id, reversals)
    return MarkerKind.EXIT


def _fill_kind(pair: Pair, reversals: frozenset[str]) -> MarkerKind:
    """Метка слоя «факт»."""
    assert pair.fill is not None
    if pair.fill.action is OrderAction.OPEN:
        return _entry_kind(pair.fill.side, pair.order_id, reversals)
    return MarkerKind.EXIT


def _broker_apart_since(run: HistoryRun, broker: AtBroker | None) -> datetime | None:
    """С какой свечи «факт» мог уйти от «прогноза» из-за уровня у брокера (B-104).

    Первый выход по условной у брокера: до него у пары один ход и одни
    имена заявок, после — у брокера и у тени разные выходы, а значит,
    и разные следующие входы. `None` — таких выходов не было.
    """
    if broker is None or not broker.trailing:
        return None
    moments = [fill.at for fill in run.fills if fill.order_id in broker.trailing]
    return min(moments) if moments else None


def _apart(pair: Pair, since: datetime | None, unfilled: Mapping[str, Unfilled]) -> bool:
    """Сделка без пары после выхода по условной у брокера — расхождение штатное.

    Сделка «факта» без расчёта — на свече выхода брокера или позже. Расчёт
    «прогноза» без сделки — решённый после неё и не ждущий исполнения:
    поданная заявка по-прежнему «заявка подана» (`_UNFILLED`).
    """
    if since is None:
        return False
    if pair.plan is None:
        return pair.fill is not None and pair.fill.at >= since
    return pair.fill is None and pair.order_id not in unfilled and pair.plan.decided_at > since


def _fill_moment(pair: Pair, broker: AtBroker | None) -> str:
    """Когда исполнена сделка: секунда у брокера, если известна, иначе свеча движка."""
    assert pair.fill is not None
    executed = None if broker is None else broker.executed.get(pair.order_id)
    if executed is not None:
        return f"исполнена {fmt_datetime(executed, seconds=True)} МСК"
    return f"свеча {fmt_datetime(pair.fill.at)} МСК"


def _broker_apart_words(since: datetime) -> str:
    """Почему у сделки нет пары — словами (B-104)."""
    return (
        f"Пары в другом слое нет — это штатно. Со свечи {fmt_datetime(since)} МСК "
        "скользящий тейк боя вела условная заявка у брокера: брокер ведёт уровень "
        "по сделкам и без шага, а «прогноз» — сам, по минуткам и с шагом подтяжки. "
        "После выхода брокера слои идут разными сделками до конца дня."
    )


def _divergence(
    pair: Pair,
    unfilled: Mapping[str, Unfilled],
    *,
    broker: AtBroker | None = None,
    since: datetime | None = None,
    simulation: bool = False,
) -> str:
    """Подсказка при наведении: расчёт, факт и расхождение (ТЗ §4.5).

    Оформление берётся у окна (`ui.formatting`), а не пишется здесь заново:
    цена в подсказке обязана выглядеть так же, как в таблице сделок.

    У поданной заявки без исполнения (`unfilled`, таблица `_UNFILLED`)
    подсказка говорит, что она подана, — а не «не состоялся»: ровно эти
    слова владелец счёта 12.10.2026 прочёл как «заявки не было».

    `since` — пара разошлась штатно после выхода по условной у брокера
    (`_apart`): подсказка объясняет это, а не называет дефектом (B-104).
    Время сделки «факта» в бою — секунда исполнения у брокера (`broker`).

    `simulation` — исполнение посчитано моделью, брокеру заявок не было:
    «Фактическая» на нём выдавала бы расчёт за сделку на счёте (владелец
    счёта 25.12.2026), поэтому строка подписана «Симуляция».
    """
    if pair.plan is None:
        if since is not None and pair.fill is not None:
            what = "Вход" if pair.fill.action is OrderAction.OPEN else "Выход"
            return (
                f"{what} боя: {fmt_price(pair.fill.price)}, {_fill_moment(pair, broker)}.\n"
                f"{_broker_apart_words(since)}"
            )
        return (
            "Сделка, которой расчёт не предполагал. Разбирается как дефект: "
            "в журнале решений должна быть строка о ней."
        )
    what = "Вход" if pair.plan.action is OrderAction.OPEN else "Выход"
    if pair.fill is None and since is not None:
        reason = (
            f" ({pair.plan.exit_reason.label})"
            if pair.plan.exit_reason is not None else ""
        )
        return (
            f"{what} «прогноза»{reason}: {fmt_price(pair.plan.price)}. У боя такой "
            f"сделки нет.\n{_broker_apart_words(since)}"
        )
    if pair.fill is None:
        reason = (
            f" ({pair.plan.exit_reason.label})"
            if pair.plan.exit_reason is not None else ""
        )
        _, tail = _UNFILLED[unfilled.get(pair.order_id, Unfilled.MISSED)]
        return f"{what} по расчёту{reason}: {fmt_price(pair.plan.price)}{tail}"
    moment = (
        _fill_moment(pair, broker) if broker is not None
        else f"{fmt_datetime(pair.fill.at)} МСК"
    )
    lines = [
        f"{what}. Расчётная цена: {fmt_price(pair.plan.price)}",
        f"{'Симуляция' if simulation else 'Фактическая'}: {fmt_price(pair.fill.price)}, "
        f"{moment}",
    ]
    if pair.favour_points is not None and pair.favour_rubles is not None:
        better = "в пользу позиции" if pair.favour_points >= 0 else "против позиции"
        lines.append(
            f"Расхождение: {fmt_price(abs(pair.favour_points), 0)} пунктов, "
            f"{fmt_money(abs(pair.favour_rubles))} {better}"
        )
    if broker is not None and pair.order_id in broker.trailing:
        lines.append(
            "Выход — скользящий тейк у брокера: уровень вела условная заявка "
            "по сделкам и без шага, «прогноз» ведёт его сам, по минуткам "
            "с шагом. Расхождение выходов штатное."
        )
    return "\n".join(lines)



# ---------------------------------------------------------------------------
# Отчёт о прогоне на истории
# ---------------------------------------------------------------------------

def run_days(candles: Sequence[MarketCandle]) -> int:
    """Сколько разных дней с торгами в ряду **этого прогона**.

    Не «сколько календарных дней между границами». Разница не косметическая:
    отрезок 19.06–26.08.2026 — это 69 календарных дней и 49 торговых, а годовой
    отрезок даёт 365 против 280. Владелец счёта, читающий «прибыль за 365 дней»,
    считает её годовой; на самом деле торгов было 280.

    День берётся по **закрытию** свечи и по МСК — тем же соглашением, каким
    называет отрезок запись прогона (`app/runs.py::period_note`) и строка
    «Прогон по истории» в журнале решений. Разойдись они, сверять отчёт
    с журналом стало бы нельзя.

    ⚠️ Имя не `trading_days`, и это не вкусовщина. В проекте уже есть две
    функции с таким именем, и обе отвечают на **другие** вопросы:
    `market.CandleStore.trading_days` — дни с минутками по инструменту
    **целиком**, безотносительно отрезка и отбора; `backtest.trading_days` —
    дни, годные для перебора (будние и с полной историей часов перебора).
    Ни одна из них не даёт числа, которое стоит в этом отчёте: здесь считаются
    дни того ряда, который увидел движок, — уже обрезанного отрезком
    и уже прошедшего отбор `HistoryPort._trusted`. Третья функция того же
    имени рано или поздно была бы вызвана вместо нужной.
    """
    return len({to_msk(candle.close_time).date() for candle in candles})


def run_assumptions(run: HistoryRun) -> tuple[RunAssumption, ...]:
    """Допущения прогона в объектах окна. Ни одного слова здесь не сочиняется.

    Список приходит из `backtest/assumptions.py` и пустым не бывает: пустой
    означал бы «отчёт равен выписке со счёта», а это неправда при любых
    настройках.
    """
    return tuple(
        RunAssumption(
            name=item.name,
            short=item.short,
            text=item.text,
            beside_number=item.beside_number,
        )
        for item in run.assumptions
    )


def run_report(
    run: HistoryRun,
    candles: Sequence[MarketCandle],
    request: BacktestRequest,
    *,
    settings_text: str,
    mode: Mode,
) -> BacktestReport:
    """Прогон → отчёт для окна. Ни одно число не считается заново.

    ⚠️ Происхождение строк здесь **постоянно** и равно «прогон по истории»,
    и это не упрощение. Отчёт собирается только там, где отрезок истории
    закреплён, а закреплённый отрезок уводит проход в `HistoryPort._replay`
    мимо живого хода движка — иначе прошлые бары попали бы в среднюю
    наблюдателя. Появится отчёт у живого хода — происхождение станет доводом,
    а не константой.

    ⚠️ Границы «просили» и «нашлось» — **разные поля** и разъезжаются штатно:
    в базе может не быть первых дней запрошенного отрезка, а последняя свеча
    может закрыться раньше правого края. Показывать одни вместо других значит
    сказать владельцу счёта, что посчитано на отрезке, которого не было.
    """
    return BacktestReport(
        instrument=instrument_of(request.settings.instrument),
        timeframe=request.settings.timeframe,
        asked_since=request.since,
        asked_until=request.until,
        first_bar=candles[0].close_time if candles else None,
        last_bar=candles[-1].close_time if candles else None,
        bars=run.bars,
        trading_days=run_days(candles),
        settings_source=request.settings_source,
        settings_text=settings_text,
        trades=tuple(
            trade_row(deal, origin=RunOrigin.BACKTEST) for deal in run.deals
        ),
        summary=trades_summary(run),
        assumptions=run_assumptions(run),
        halted=run.halted,
        no_trades="" if run.deals else no_trades_reason(mode, request.settings, run),
    )


#: Режимы, в которых робот новых позиций не открывает вовсе. Прогон в них
#: без сделок — следствие настройки, а не рынка, и отчёт обязан это сказать.
#: Текст у каждого свой: «Выключен» не закрывает и открытую (шаг 1
#: `PROTOTYPE.md` §2 обрывает обработку свечи целиком), «Только закрытие» —
#: закрывает.
_NO_ENTRY_MODES: Final[dict[Mode, str]] = {
    Mode.OFF: (
        "в нём робот не открывает позиций и не закрывает уже открытую — "
        "свечи только принимаются"
    ),
    Mode.CLOSE_ONLY: (
        "в нём робот только закрывает уже открытую, а на начале отрезка "
        "открытой позиции не было"
    ),
}


def no_trades_reason(mode: Mode, values: Settings, run: HistoryRun) -> str:
    """Почему в прогоне нет ни одной сделки — первой строкой отчёта.

    Правило 13 `CLAUDE.md`: «Сделок: 0» без причины — молчание. 29.09.2026
    прогон в режиме «Только закрытие» показал пустой отчёт, и понять из него,
    что так и должно быть, было нельзя.

    Причины — цепочкой, от той, что делает остальные бессмысленными:
    нет свечей → прогон остановлен → режим без входов → всё прочее.
    Вину на торговое окно без основания не кладём: прогон без свечей или
    оборванный остановкой окна не касается (находка ревью 29.09.2026).
    """
    if not run.bars:
        return (
            "Сделок нет: на выбранном отрезке нет ни одной свечи — считать "
            "было не на чем. Загрузите историю за этот отрезок или выберите "
            "другой."
        )
    if run.halted:
        return (
            "Сделок нет: робот остановлен на прогоне и дальше свечи не "
            "обрабатывал. Причина — ниже, в блоке «Прогон», строкой "
            "«Робот остановлен на прогоне»."
        )
    if mode in _NO_ENTRY_MODES:
        return (
            f"Сделок нет: режим «{mode.label}» новых позиций не открывает — "
            f"{_NO_ENTRY_MODES[mode]}. Чтобы увидеть сделки, выберите режим "
            "с входами и прогоните ещё раз."
        )
    extra = tuple(values.extra_windows)
    also = f" и дополнительного времени {extra_windows_label(extra)}" if extra else ""
    return (
        "Сделок нет: на отрезке ни один вход не состоялся. "
        "Сигналов могло не быть вовсе, либо они пришлись вне торгового окна "
        f"{values.window_start:%H:%M}–{values.window_end:%H:%M} МСК{also} или "
        "были отсеяны фильтром — что именно, в журнале решений прогона."
    )
