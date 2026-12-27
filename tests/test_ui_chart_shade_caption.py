"""Подпись затенённой полосы не режется посреди слова.

Сломается — человек увидит при отдалённом графике обрывок вроде
«гового окна: входов нет, позиция закрывается по кон» (снимок владельца
счёта 26.12.2026): полная подпись рисовалась в любую полосу шире 90 пикселей
и обрезалась краями полосы с обеих сторон.

Стережётся поведение отрисовки на настоящем пути — `grab()` окна графика:
всё, что из подписи полосы уходит на рисование, целиком помещается
в отведённый прямоугольник; в широкую полосу идёт полная подпись,
в среднюю — короче, в узкую — ничего.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import override

import pytest
from PySide6.QtCore import QRectF
from PySide6.QtGui import QFont, QFontMetrics, QPainter

import ui.chart.painter_surface as surface_module
from ui.chart.painter_surface import SHADE_SHORT, PainterChartSurface, shade_caption
from ui.formatting import MSK
from ui.models import Candle, ChartData, Shade, ShadeKind

START = datetime(2026, 12, 22, 10, 0, tzinfo=MSK)
STEP = timedelta(minutes=5)
NOTE = "Вне торгового окна: входов нет, позиция закрывается по концу окна"


class _Recording(QPainter):
    """Настоящий рисовальщик, который ещё и запоминает текст в прямоугольнике."""

    seen: list[tuple[QRectF, str, int]] = []

    @override
    def drawText(self, *args, **kwargs):
        # Без аннотаций намеренно: у Qt несколько перегрузок с разными
        # возвращаемыми типами, и любая аннотация расходится с какой-то из них.
        # Записывается одна — «прямоугольник, флаги, текст»: ею рисуется
        # подпись полосы. Дальше — те же аргументы настоящему `drawText`.
        if len(args) == 3 and isinstance(args[0], QRectF) and isinstance(args[2], str):
            width = QFontMetrics(self.font()).horizontalAdvance(args[2])
            _Recording.seen.append((QRectF(args[0]), args[2], width))
        return super().drawText(*args, **kwargs)


def _shade_captions(qapp, monkeypatch, shaded_bars: int) -> list[tuple[QRectF, str, int]]:
    """Подписи полосы шириной `shaded_bars` свечей из 90 видимых на 1000 пикселях."""
    candles = tuple(
        Candle(opens_at=START + STEP * n, open=100.0, high=101.0, low=99.0,
               close=100.5, volume=1.0)
        for n in range(90)
    )
    shade = Shade(
        start=candles[10].opens_at,
        end=candles[10 + shaded_bars - 1].opens_at,
        kind=ShadeKind.OUTSIDE_WINDOW,
        note=NOTE,
    )
    monkeypatch.setattr(surface_module, "QPainter", _Recording)
    _Recording.seen = []
    surface = PainterChartSurface()
    surface.resize(1000, 400)
    surface.show_chart(ChartData(
        instrument="MXH7", timeframe="5 минут", candles=candles, shades=(shade,),
    ))
    qapp.processEvents()
    surface.grab()
    surface.deleteLater()
    # Подпись полосы — любой кусок полной подписи или короткая по виду.
    # Цены шкалы и время оси кусками этой фразы не бывают.
    short = set(SHADE_SHORT.values())
    return [seen for seen in _Recording.seen if seen[1] in NOTE or seen[1] in short]


@pytest.mark.parametrize("shaded_bars", [70, 20, 1])
def test_a_shade_caption_never_runs_past_its_room(qapp, monkeypatch, shaded_bars) -> None:
    for rect, text, width in _shade_captions(qapp, monkeypatch, shaded_bars):
        assert width <= rect.width(), (
            f"полоса в {shaded_bars} свечей: подпись «{text}» шириной {width} пикс. "
            f"ушла в {rect.width():.0f} пикс. — на экране она обрезана посреди слова"
        )


def test_a_wide_shade_says_it_all_a_narrower_one_shorter_a_thin_one_nothing(
    qapp, monkeypatch
) -> None:
    wide = [text for _, text, _ in _shade_captions(qapp, monkeypatch, 70)]
    middle = [text for _, text, _ in _shade_captions(qapp, monkeypatch, 20)]
    thin = [text for _, text, _ in _shade_captions(qapp, monkeypatch, 1)]

    assert wide == [NOTE], f"в широкую полосу полная подпись не попала: {wide!r}"
    assert len(middle) == 1 and middle[0] != NOTE, (
        f"в полосе в 20 свечей нет короткой подписи вместо полной: {middle!r}"
    )
    assert thin == [], f"в полосе в одну свечу нарисован текст: {thin!r}"


def test_a_holiday_band_too_narrow_for_its_reason_says_holiday_not_outside_window(qapp) -> None:
    """Цепочка короче: полная → голова до двоеточия → короткая по виду → ничего.

    Нерабочий день рисуется полосой того же вида, что «вне окна»
    (`app/convert.py::_quiet`), и отличает их только подпись. Сломается
    «голова до двоеточия» → в полосе, где полная причина не влезает,
    у праздника стоит «Вне окна»: человек, проверяющий календарь, читает,
    что день рабочий и робот просто вне окна. Сломается «короткая» → в узкой
    полосе пусто там, где «Вне окна» помещалось.

    Ширина места считается от ширины самих подписей этим же шрифтом:
    на Windows и Linux шрифты разные, а порядок цепочки — один.
    """
    metrics = QFontMetrics(QFont())
    holiday = Shade(
        start=START, end=START + STEP * 20, kind=ShadeKind.OUTSIDE_WINDOW,
        note="Нерабочий день: биржа в эти дни не работает, входов нет",
    )
    outside = Shade(start=START, end=START + STEP * 20, kind=ShadeKind.OUTSIDE_WINDOW, note=NOTE)
    head, short = "Нерабочий день", SHADE_SHORT[ShadeKind.OUTSIDE_WINDOW]
    assert metrics.horizontalAdvance(short) < metrics.horizontalAdvance("Вне торгового окна")

    assert shade_caption(holiday, metrics, metrics.horizontalAdvance(head) + 1) == head
    narrow = metrics.horizontalAdvance(short) + 1
    assert shade_caption(outside, metrics, narrow) == short
    assert shade_caption(outside, metrics, metrics.horizontalAdvance(short) - 1) == ""
