"""Клиринг срочного рынка: предупреждение, если окно кончается внутри него.

Ответ владельца счёта 25.12.2026 — «предупреждать строкой». Пример из вопроса:
дополнительное время 18:00–19:00 кончается внутри вечернего клиринга. Свечей
там нет, свеча «после конца окна» приходит только после клиринга, и выход
по концу окна случается тогда же — по цене после клиринга. Задать такое
время можно: это предупреждение, а не отказ.

Конец **на начале** клиринга — не внутри. Граница окна строгая по закрытию
свечи: при конце 18:45 свеча, закрывшаяся в 18:45, в окно уже не входит,
и выход случается на ней — до клиринга. Конец **на конце** клиринга — внутри:
свеча, которая закрылась бы в 19:05, лежит в клиринге целиком, её нет.

⚠️ Интервалы — регламент Московской биржи, а не настройка (правило 16
допускает константу: число задано снаружи). Те же интервалы названы
в решении 0026; в коде это единственное место.
Место в `ui/`, а не в `market/`, только потому, что правка `market/` в эту
задачу не входила, — читает их одно окно, и только ради строки.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, time

from engine import TradingWindow, windows_of_day
from engine.window import ExtraWindow, SkippedWindow, extra_windows_refusal, minutes_of_day

__all__ = ["CLEARINGS", "Clearing", "clearing_of", "clearing_warning", "windows_to_check"]


@dataclass(frozen=True, slots=True)
class Clearing:
    """Клиринг: как назвать его во фразе и когда он идёт (МСК)."""

    named: str
    start: time
    end: time

    @property
    def span(self) -> str:
        """«18:45–19:05»."""
        return f"{self.start:%H:%M}–{self.end:%H:%M}"


#: Регламент срочного рынка Московской биржи (решение 0026), время московское.
CLEARINGS: tuple[Clearing, ...] = (
    Clearing("промежуточном", time(14, 0), time(14, 5)),
    Clearing("вечернем", time(18, 45), time(19, 5)),
)


def clearing_of(end: time) -> Clearing | None:
    """Клиринг, внутри которого кончается окно с этим концом. Нет такого — `None`."""
    minute = minutes_of_day(end)
    for clearing in CLEARINGS:
        if minutes_of_day(clearing.start) < minute <= minutes_of_day(clearing.end):
            return clearing
    return None


def clearing_warning(windows: Iterable[TradingWindow]) -> str:
    """Строка-предупреждение по концам окон. Пусто — ни один конец не в клиринге.

    Окно «весь день» конца не имеет и не проверяется. Один и тот же конец
    у нескольких окон называется один раз.
    """
    said: list[str] = []
    ends: set[time] = set()
    for window in windows:
        found = None if window.whole_day else clearing_of(window.end)
        if found is None or window.end in ends:
            continue
        ends.add(window.end)
        said.append(
            f"Конец {window.end:%H:%M} — в {found.named} клиринге {found.span}: свечей "
            "в это время нет, и выход по концу окна случится после клиринга — "
            f"на первой свече после {found.end:%H:%M}. Чтобы выйти до клиринга, "
            f"поставьте {found.start:%H:%M}."
        )
    return " ".join(said)


def windows_to_check(
    planned: TradingWindow, extra: tuple[ExtraWindow, ...],
    *, skipped: tuple[SkippedWindow, ...] = (),
) -> tuple[TradingWindow, ...]:
    """Все окна, какие соберёт робот: обычного дня и каждой даты с разовым временем.

    Даты с убранным временем (`skipped`, 0075 п. 10) — тоже: убранное
    плановое открывает конец повторяющегося, который слияние поглощало.

    Слияние — движка (`windows_of_day`): конец, поглощённый слиянием,
    концом окна не является и предупреждения не заслуживает. Окна обычного
    дня собираются из одного повторяющегося времени: дата при этом
    не читается, и годится любая (`date.min`).
    Дополнительное время, с плановым не сочетающееся, не собирается вовсе:
    про него скажет отказ, а здесь остаётся одно плановое.
    """
    if extra_windows_refusal(planned, extra):
        return (planned,)
    repeating = tuple(window for window in extra if window.day is None)
    found = list(windows_of_day(date.min, planned, repeating))
    dated = {window.day for window in extra if window.day is not None}
    for day in sorted(dated | {window.day for window in skipped}):
        found.extend(windows_of_day(day, planned, extra, skipped=skipped))
    return tuple(found)
