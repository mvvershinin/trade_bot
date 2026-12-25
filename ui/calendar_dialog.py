"""Торговые дни и дополнительное время: месяц слева, карточка даты справа.

Просьба владельца счёта 25.12.2026 (решение 0075): «по умолчанию —
понедельник-пятница включены. Открываем календарь и можно выделить или снять
выделение с торгового дня. И добавить дополнительное время торгов: по
расписанию есть с 11-00 до 14-00 — добавляем дополнительно с 18-00 до 19-00».
Макет — вариант A (`.docs/mockups/F-003/variant-a.html`, экран 2).

Слева месяц. **Щелчок по дню — торгуем / не торгуем, и больше ничего.** Кольцо
вокруг числа — сутки этого дня: серая дуга — плановое время, акцентная —
дополнительное. «＋» в углу дня под мышью выбирает дату для дополнительного
времени, не трогая отметку. Справа карточка выбранной даты: какое время в ней
действует, добавление времени («Один раз» / «Повторять по рабочим дням»)
и весь список дополнительного времени.

Две разные вещи на одном календаре (решение 0038)
-------------------------------------------------
**Отметка владельца счёта** — его воля, ставится и снимается мышкой.
**День, названный биржей**, — факт о мире: мышкой не снимается вовсе, щелчок
по нему объясняет, а не переключает. Вид у них разный: день биржи заштрихован
и с замком.

Один щелчок — одно понятное действие: щелчок переключает **отклонение
от обычного правила**. На будний день это «не торгуем», на субботу —
«торгуем»; повторный щелчок снимает отметку. Хранится при этом готовый ответ
(`ui.models.CalendarDay`).

«Один раз» на снятый день **делает его торговым** (0075 п. 3): окно ставит
отметку дня. Снять её можно, тогда время этого дня не действует.

⚠️ **Здесь нет ни одного торгового правила.** Торгуем ли в день — отвечает
`engine.verdict_of_day`; допустимо ли дополнительное время — проверяет
`engine.window.ExtraWindow`; как окна дня сливаются — решает движок. Окно
рисует ответы. Вторая реализация правила разошлась бы с первой молча —
и владелец счёта увидел бы в календаре не то, что сделает робот.
"""

from __future__ import annotations

import calendar as month_grid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import override

from PySide6.QtCore import QDate, QEvent, QPoint, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QHelpEvent,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QToolButton,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from engine import DayMarks, DayVerdict, TradingWindow, verdict_of_day, windows_of_day
from engine.window import ExtraWindow
from ui.formatting import to_msk
from ui.models import WEEKDAYS, CalendarDay
from ui.theme import Shades, blend, resize_within_screen, shades
from ui.theme import current as current_theme
from ui.time_dial import TimeField, hh_mm

__all__ = ["CalendarDialog", "DayLook", "MonthView", "usual_day"]

#: ⚠️ Окно не знает про настройку «торговать в выходные»: поля у неё нет
#: (`app/convert.py::_ENGINE_FROM_BASE`). Обычное правило спрашивается
#: у движка с выключенной торговлей в выходные — так, как сегодня работает
#: программа. Появится поле — сюда приедет его значение.
_TRADE_IN_WEEKEND = False

MONTHS = (
    "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
    "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь",
)
MONTHS_OF = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)
WEEKDAYS_SHORT = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
DAYS_IN_WEEK = 7
WEEKS_SHOWN = 6
MINUTES_IN_DAY = 24 * 60

#: Ячейка дня и кольцо суток — размеры макета при масштабе 100 %. Высота
#: ячейки — с запасом в 2 пикселя над кольцом: шесть недель, легенда
#: и подсказка обязаны войти в окно 980×640, иначе месяц обрезается снизу.
CELL = QSize(64, 52)
HEADER_HEIGHT = 24
RING_RADIUS = 20.0
RING_WIDTH = 4.0
CHOSEN_RADIUS = 15.0
PLUS_SIZE = 20
CORNER_GAP = 3

#: Время, которое стоит в полях «Добавить время», пока человек его не сменил.
#: Пример из просьбы владельца счёта; ничего не значит, пока не нажата кнопка.
DEFAULT_EXTRA = (time(18, 0), time(19, 0))

#: Правило слияния словами — когда добавляемое время ни с чем не сливается.
MERGE_RULE = (
    "Пересекающееся или стыкующееся время робот считает одним окном: "
    "на стыке нет ни выхода, ни нового входа, комиссия не тратится дважды."
)

#: Что показать в списке вместо пустоты.
NO_EXTRA = "Дополнительного времени нет — робот торгует только в плановое время."


def usual_day(day: date) -> bool:
    """Торговал бы робот в этот день **без единой отметки**.

    Спрашивается у движка, а не считается здесь: «суббота и воскресенье
    нерабочие» — торговое правило, и вторая его копия в окне разошлась бы
    с первой в день, когда правило изменят.
    """
    return verdict_of_day(day, trade_in_weekend=_TRADE_IN_WEEKEND).trading


def msk_today() -> date:
    """Сегодня по Москве: машина владельца счёта стоит в другом поясе."""
    return to_msk(datetime.now(tz=UTC)).date()


def day_title(day: date, *, today: date) -> str:
    """«понедельник, 28 декабря»; год — только если он не текущий."""
    year = "" if day.year == today.year else f" {day.year}"
    return f"{WEEKDAYS[day.weekday()]}, {day.day} {MONTHS_OF[day.month - 1]}{year}"


def short_day(day: date) -> str:
    """«пн, 28.12» — для списков."""
    return f"{WEEKDAYS_SHORT[day.weekday()]}, {day:%d.%m}"


def shift_month(day: date, by: int) -> date:
    """Тот же день другого месяца; 31-го в коротком месяце — последний день."""
    index = day.year * 12 + day.month - 1 + by
    year, month = divmod(index, 12)
    last = month_grid.monthrange(year, month + 1)[1]
    return date(year, month + 1, min(day.day, last))


def _arc_of(start: int, length: int) -> tuple[int, int]:
    """Дуга кольца суток в единицах `QPainter.drawArc`: от верха по часовой."""
    degrees = 360.0 / MINUTES_IN_DAY
    return round((90.0 - start * degrees) * 16), round(-length * degrees * 16)


@dataclass(frozen=True, slots=True)
class DayLook:
    """Как нарисовать день. Собирает окно из ответов движка, месяц только рисует.

    `spans` — дуги кольца: минута начала, длина в минутах, дополнительное ли.
    Пересечения не сливаются: наложенные дуги и так видны одним куском.
    """

    trading: bool
    exchange: bool | None
    spans: tuple[tuple[int, int, bool], ...]
    tip: str


class MonthView(QWidget):
    """Месяц: дни с кольцами суток. Сам ничего не решает — сигналит окну.

    `clicked` — щелчок по дню (торгуем / не торгуем), `activated` — то же
    с клавиатуры (пробел, Enter), `picked` — выбрать дату, не трогая
    отметку: «＋» в углу дня или стрелки.
    """

    clicked = Signal(QDate)
    activated = Signal(QDate)
    picked = Signal(QDate)

    def __init__(self, look_of: Callable[[date], DayLook], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._look_of = look_of
        self._first = msk_today().replace(day=1)
        self._chosen = msk_today()
        self._hover: date | None = None
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Месяц: щелчок по дню — торгуем или нет")

    @override
    def sizeHint(self) -> QSize:
        """Семь столбцов, шесть недель и строка дней недели."""
        return QSize(CELL.width() * DAYS_IN_WEEK, HEADER_HEIGHT + CELL.height() * WEEKS_SHOWN)

    @override
    def minimumSizeHint(self) -> QSize:
        """Меньше макета месяц не сжимается: кольцо суток иначе не читается."""
        return self.sizeHint()

    def month(self) -> date:
        """Первое число показанного месяца."""
        return self._first

    def show_month(self, any_day: date) -> None:
        """Показать месяц, в котором лежит `any_day`."""
        self._first = any_day.replace(day=1)
        self.update()

    def set_chosen(self, day: date) -> None:
        """Выбранная дата — та, что в карточке справа."""
        self._chosen = day
        if day.replace(day=1) != self._first:
            self._first = day.replace(day=1)
        self.update()

    # ------------------------------------------------------------ геометрия

    def cell_of(self, day: date) -> QRectF:
        """Прямоугольник дня в показанном месяце."""
        index = self._first.weekday() + day.day - 1
        row, column = divmod(index, DAYS_IN_WEEK)
        return QRectF(
            column * CELL.width(), HEADER_HEIGHT + row * CELL.height(),
            CELL.width(), CELL.height(),
        )

    def day_at(self, point: QPointF | QPoint) -> date | None:
        """День под точкой. Мимо дней месяца — `None`."""
        x, y = point.x(), point.y() - HEADER_HEIGHT
        if x < 0 or y < 0 or x >= CELL.width() * DAYS_IN_WEEK:
            return None
        index = int(y // CELL.height()) * DAYS_IN_WEEK + int(x // CELL.width())
        number = index - self._first.weekday() + 1
        last = month_grid.monthrange(self._first.year, self._first.month)[1]
        if not 1 <= number <= last:
            return None
        return self._first.replace(day=number)

    def plus_of(self, day: date) -> QRectF:
        """Где у дня стоит «＋»."""
        cell = self.cell_of(day)
        return QRectF(
            cell.right() - PLUS_SIZE - CORNER_GAP, cell.top() + CORNER_GAP, PLUS_SIZE, PLUS_SIZE,
        )

    # ------------------------------------------------------------ мышь и клавиатура

    @override
    def mousePressEvent(self, event: QMouseEvent) -> None:
        """Щелчок по «＋» выбирает дату, по дню — переключает торговлю."""
        day = self.day_at(event.position())
        if day is None or event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        when = QDate(day.year, day.month, day.day)
        closed = self._look_of(day).exchange is False
        if not closed and self.plus_of(day).contains(event.position()):
            self.picked.emit(when)
        else:
            self.clicked.emit(when)

    @override
    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        """Под мышью — подсветка дня и «＋» в его углу."""
        day = self.day_at(event.position())
        if day != self._hover:
            self._hover = day
            self.update()
        super().mouseMoveEvent(event)

    @override
    def leaveEvent(self, event: QEvent) -> None:
        """Мышь ушла — подсветка снимается."""
        self._hover = None
        self.update()
        super().leaveEvent(event)

    @override
    def keyPressEvent(self, event: QKeyEvent) -> None:
        """Стрелки — выбрать дату, пробел и Enter — торгуем / не торгуем."""
        moves = {
            Qt.Key.Key_Left: timedelta(days=-1), Qt.Key.Key_Right: timedelta(days=1),
            Qt.Key.Key_Up: timedelta(days=-DAYS_IN_WEEK),
            Qt.Key.Key_Down: timedelta(days=DAYS_IN_WEEK),
        }
        key = event.key()
        if key in moves:
            target = self._chosen + moves[Qt.Key(key)]
        elif key in (Qt.Key.Key_PageUp, Qt.Key.Key_PageDown):
            target = shift_month(self._chosen, -1 if key == Qt.Key.Key_PageUp else 1)
        elif key in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            day = self._chosen
            self.activated.emit(QDate(day.year, day.month, day.day))
            return
        else:
            super().keyPressEvent(event)
            return
        self.picked.emit(QDate(target.year, target.month, target.day))

    @override
    def event(self, event: QEvent) -> bool:
        """Подсказка при наведении: чья отметка и что делает щелчок."""
        if event.type() == QEvent.Type.ToolTip and isinstance(event, QHelpEvent):
            day = self.day_at(event.pos())
            if day is None:
                QToolTip.hideText()
            else:
                QToolTip.showText(event.globalPos(), self._look_of(day).tip, self)
            return True
        return super().event(event)

    # ------------------------------------------------------------ отрисовка

    @override
    def paintEvent(self, event: QPaintEvent) -> None:
        """Строка дней недели и дни месяца."""
        look = shades(self.palette())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(look.faint)
        for column, name in enumerate(WEEKDAYS_SHORT):
            box = QRectF(column * CELL.width(), 0, CELL.width(), HEADER_HEIGHT)
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, name)
        last = month_grid.monthrange(self._first.year, self._first.month)[1]
        today = msk_today()
        for number in range(1, last + 1):
            day = self._first.replace(day=number)
            self._paint_day(painter, look, day, today=today)
        painter.end()

    def _paint_day(self, painter: QPainter, look: Shades, day: date, *, today: date) -> None:
        cell = self.cell_of(day)
        inner = cell.adjusted(CORNER_GAP, CORNER_GAP, -CORNER_GAP, -CORNER_GAP)
        seen = self._look_of(day)
        painter.setPen(Qt.PenStyle.NoPen)
        if day == self._hover:
            painter.setBrush(look.hover)
            painter.drawRoundedRect(cell, 8, 8)
        if seen.exchange is False:
            painter.setBrush(QBrush(look.edge, Qt.BrushStyle.BDiagPattern))
            painter.drawRoundedRect(inner, 8, 8)
        if day == today or (day == self._chosen and self.hasFocus()):
            colour = look.accent if day == self._chosen and self.hasFocus() else look.edge
            painter.setPen(QPen(colour, 1.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(inner.adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)
        centre = cell.center()
        if seen.trading:
            self._paint_ring(painter, look, centre, seen.spans)
        chosen = day == self._chosen
        if chosen:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(look.accent)
            painter.drawEllipse(centre, CHOSEN_RADIUS, CHOSEN_RADIUS)
        font = QFont(self.font())
        font.setBold(chosen)
        painter.setFont(font)
        painter.setPen(look.on_accent if chosen else look.text if seen.trading else look.faint)
        painter.drawText(cell, Qt.AlignmentFlag.AlignCenter, str(day.day))
        if seen.exchange is not None:
            _paint_lock(painter, look.faint, cell)
        if day == self._hover and seen.exchange is not False:
            self._paint_plus(painter, look, day)

    @staticmethod
    def _paint_ring(
        painter: QPainter, look: Shades, centre: QPointF, spans: Iterable[tuple[int, int, bool]],
    ) -> None:
        box = QRectF(centre.x() - RING_RADIUS, centre.y() - RING_RADIUS, 2 * RING_RADIUS,
                     2 * RING_RADIUS)
        pen = QPen(look.raised, RING_WIDTH)
        pen.setCapStyle(Qt.PenCapStyle.FlatCap)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(pen)
        painter.drawEllipse(box)
        # Плановое — снизу, дополнительное — поверх: пересечение видно
        # акцентом, и оно же одно окно у робота.
        for extra in (False, True):
            pen.setColor(look.accent if extra else look.dim)
            painter.setPen(pen)
            for start, length, kind in spans:
                if kind is extra:
                    painter.drawArc(box, *_arc_of(start, length))

    def _paint_plus(self, painter: QPainter, look: Shades, day: date) -> None:
        box = self.plus_of(day)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(look.accent_soft)
        painter.drawRoundedRect(box, 5, 5)
        pen = QPen(look.accent, 1.6)
        painter.setPen(pen)
        x, y = box.center().x(), box.center().y()
        reach = PLUS_SIZE / 4
        painter.drawLine(QPointF(x - reach, y), QPointF(x + reach, y))
        painter.drawLine(QPointF(x, y - reach), QPointF(x, y + reach))


def _paint_lock(painter: QPainter, colour: QColor, cell: QRectF) -> None:
    """Замок в углу дня биржи: мышкой не меняется."""
    left, top = cell.right() - 15, cell.top() + 6
    painter.setPen(QPen(colour, 1.3))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawRoundedRect(QRectF(left, top + 4, 9, 7), 1.5, 1.5)
    painter.drawArc(QRectF(left + 1.5, top, 6, 8), 0, 180 * 16)


# ---------------------------------------------------------------- легенда


def _legend_icon(kind: str, look: Shades, font: QFont) -> QPixmap:
    """Значок строки легенды — тем же рисунком, что в месяце."""
    pixmap = QPixmap(40, 36)
    pixmap.setDevicePixelRatio(2.0)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    box = QRectF(2, 2, 14, 14)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    if kind in ("plan", "extra"):
        painter.setPen(QPen(look.raised, 3))
        painter.drawEllipse(box)
        painter.setPen(QPen(look.accent if kind == "extra" else look.dim, 3))
        painter.drawArc(box, *(_arc_of(18 * 60, 4 * 60) if kind == "extra" else _arc_of(0, 300)))
    elif kind == "off":
        painter.setFont(font)
        painter.setPen(look.faint)
        painter.drawText(QRectF(0, 0, 20, 18), Qt.AlignmentFlag.AlignCenter, "12")
    elif kind == "exchange":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(look.edge, Qt.BrushStyle.BDiagPattern))
        painter.drawRoundedRect(QRectF(1, 1, 16, 16), 4, 4)
    elif kind == "chosen":
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(look.accent)
        painter.drawEllipse(QRectF(1, 1, 16, 16))
    else:
        painter.setPen(QPen(look.edge, 1))
        painter.drawRoundedRect(QRectF(1.5, 1.5, 16, 15), 4, 4)
    painter.end()
    return pixmap


#: Строки легенды: значок и что он значит. Таблицей — по ней же рисуются
#: значки при смене темы, и строка, дописанная мимо, осталась бы без значка.
LEGEND: tuple[tuple[str, str], ...] = (
    ("plan", "торгуем: плановое время"),
    ("extra", "дополнительное время"),
    ("off", "не торгуем"),
    ("exchange", "биржа закрыта"),
    ("chosen", "выбранная дата"),
    ("today", "сегодня"),
)


# ---------------------------------------------------------------- окно


class CalendarDialog(QDialog):
    """Торговые дни и дополнительное время. Отдаёт отметки и время, и только их."""

    def __init__(
        self,
        marks: Iterable[CalendarDay] = (),
        exchange: Mapping[date, bool] | None = None,
        parent: QWidget | None = None,
        *,
        planned: TradingWindow | None = None,
        extra: Iterable[ExtraWindow] = (),
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Торговые дни и дополнительное время")
        self.setModal(True)
        #: Отметки владельца счёта: дата → торгуем ли. Словарь: щелчок
        #: спрашивает про один день, задвоенная дата не дала бы двух ответов.
        self._marks: dict[date, bool] = {mark.day: mark.trading for mark in marks}
        #: Что сказала биржа. Только чтение: мышкой не снимается.
        self._exchange: dict[date, bool] = dict(exchange or {})
        self._planned = planned if planned is not None else TradingWindow()
        self._extra: list[ExtraWindow] = list(dict.fromkeys(extra))
        self._today = msk_today()
        self._chosen = self._today
        self._build()
        self._lay_out()
        self._set_tab_order()
        self._restyle()
        self._refresh()
        self._say("")
        resize_within_screen(self, 980, 640)

    # ------------------------------------------------------------ обмен

    def marks(self) -> tuple[CalendarDay, ...]:
        """Отметки владельца счёта, по возрастанию даты. Дней биржи здесь нет."""
        return tuple(
            CalendarDay(day=day, trading=trading) for day, trading in sorted(self._marks.items())
        )

    def extra_windows(self) -> tuple[ExtraWindow, ...]:
        """Дополнительное время: сначала повторяющееся, потом разовое по датам."""
        return tuple(sorted(self._extra, key=_extra_order))

    def set_exchange(self, days: Mapping[date, bool]) -> None:
        """Дни, названные биржей. Приходят снаружи и мышкой не меняются.

        ⚠️ Сегодня их не приносит никто: расписание брокера отвечает только
        про сегодняшний день, и проводка живого ответа в окно не сделана
        (`F-002`). Вид у этих дней отдельный и проверен сторожами.
        """
        self._exchange = dict(days)
        self._refresh()

    def set_footer(self, text: str) -> None:
        """Строка внизу: когда изменения вступят в силу — зависит от того, кто открыл."""
        self.footer.setText(text)

    def chosen(self) -> date:
        """Дата в карточке справа."""
        return self._chosen

    def select(self, day: date) -> None:
        """Выбрать дату для карточки, не трогая отметку дня."""
        self._chosen = day
        self.calendar.set_chosen(day)
        self._refresh()

    # ------------------------------------------------------------ ответы движка

    def verdict(self, day: date) -> DayVerdict:
        """Торгуем ли в день — ответ движка с отметками и днями биржи."""
        return verdict_of_day(
            day,
            trade_in_weekend=_TRADE_IN_WEEKEND,
            calendar=DayMarks.of(self._marks),
            exchange=DayMarks.of(self._exchange),
        )

    def _windows_on(self, day: date) -> list[ExtraWindow]:
        """Дополнительное время, заданное на эту дату: повторяющееся и разовое."""
        return [one for one in self.extra_windows() if one.day in (None, day)]

    def _look_of(self, day: date) -> DayLook:
        verdict = self.verdict(day)
        exchange = self._exchange.get(day)
        spans: list[tuple[int, int, bool]] = []
        if verdict.trading:
            start = self._planned.start.hour * 60 + self._planned.start.minute
            end = self._planned.end.hour * 60 + self._planned.end.minute
            length = (end - start) % MINUTES_IN_DAY or MINUTES_IN_DAY
            spans.append((start, length, False))
            for one in self._windows_on(day):
                begin = one.start.hour * 60 + one.start.minute
                spans.append((begin, one.end.hour * 60 + one.end.minute - begin, True))
        return DayLook(
            trading=verdict.trading, exchange=exchange, spans=tuple(spans),
            tip=_tip(verdict.trading, mine=day in self._marks, exchange=exchange),
        )

    # ------------------------------------------------------------ поведение

    def _toggle(self, when: QDate) -> None:
        """Щелчок по дню: поставить отметку, снять её или объяснить отказ."""
        # ⚠️ Дата собирается из трёх чисел, а не берётся у `QDate.toPython()`:
        # тот в разных сборках Qt отдаёт то `date`, то `datetime`, а `datetime`
        # в наборе отметок не совпадёт ни с одной датой (`engine.DayMarks`).
        day = date(when.year(), when.month(), when.day())
        named = f"{day:%d.%m.%Y}, {WEEKDAYS[day.weekday()]}"
        exchange = self._exchange.get(day)
        if exchange is not None:
            self._say(
                f"{named}: так сказала биржа, и мышкой это не снимается. "
                + (
                    "Биржа в этот день не работает — заявок не будет, даже если "
                    "пометить день торговым."
                    if not exchange
                    else "Биржа в этот день работает."
                ),
                alarming=not exchange,
            )
            return
        if day in self._marks:
            del self._marks[day]
            self._say(f"{named}: отметка снята, день как обычно.")
        else:
            self._marks[day] = not usual_day(day)
            self._say(
                f"{named}: "
                + (
                    "теперь торговый день."
                    if self._marks[day]
                    else "снят с торговли: ни входов, ни заявок. Открытая позиция "
                    "закроется накануне по концу окна."
                )
            )
        self._refresh()

    def _pick(self, when: QDate) -> None:
        """«＋» в углу дня или стрелки: выбрать дату, отметку не трогать."""
        self.select(date(when.year(), when.month(), when.day()))

    def _page(self, by: int) -> None:
        self.calendar.show_month(shift_month(self.calendar.month(), by))
        self._show_month_title()

    def _to_today(self) -> None:
        self.select(self._today)

    def _step_day(self, by: int) -> None:
        self.select(self._chosen + timedelta(days=by))

    def _add(self, *, once: bool) -> None:
        """«Один раз» или «Повторять по рабочим дням»: проверка — у движка."""
        day = self._chosen if once else None
        try:
            window = ExtraWindow(self.add_start.value(), self.add_end.value(), day)
        except ValueError as trouble:
            self._say(f"Время не добавлено: {trouble}.", alarming=True)
            return
        if window in self._extra:
            self._say(f"{window.label}: такое время уже есть.")
            return
        self._extra.append(window)
        said = f"Добавлено {window.label}."
        if once and self._make_trading(self._chosen):
            said += f" День {self._chosen:%d.%m.%Y} стал торговым."
        self._say(said)
        self._refresh()

    def _make_trading(self, day: date) -> bool:
        """Сделать день торговым (0075 п. 3). Истина — день был снят и стал торговым.

        Сначала снимается своя отметка «не торгуем», потом, если день всё ещё
        не торговый (суббота), ставится «торгуем». Что получилось, отвечает
        движок, а не догадка окна.
        """
        if self.verdict(day).trading:
            return False
        self._marks.pop(day, None)
        if not self.verdict(day).trading:
            self._marks[day] = True
        return self.verdict(day).trading

    def _drop(self, window: ExtraWindow) -> None:
        if window in self._extra:
            self._extra.remove(window)
            self._say(f"Удалено {window.label}. Отметки дней не тронуты.")
            self._refresh()

    def _sync_add(self, *_: object) -> None:
        """Кнопки добавления гаснут на негодном времени и на дне биржи — со словами."""
        problem = self.add_start.problem() or self.add_end.problem()
        closed = self._exchange.get(self._chosen) is False
        reason = (
            f"Время не принято: {problem}." if problem
            else "Биржа в этот день не работает — время сюда не добавляется." if closed
            else ""
        )
        for button in (self.add_once, self.add_repeat):
            button.setEnabled(not reason)
            button.setToolTip(reason or button.whatsThis())
        self.add_problem.setText(reason)
        self.add_problem.setVisible(bool(reason))
        self.merge_note.setText(self._candidate_note())

    def _windows_answer(self, day: date, extra: tuple[ExtraWindow, ...]) -> str | tuple[str, ...]:
        """Окна даты так, как их соберёт робот, — ответ движка, слияние там.

        Строка — отказ движка (дополнительное время при плановом «весь день»
        или через полночь), кортеж — подписи окон по порядку.
        """
        try:
            return tuple(one.label for one in windows_of_day(day, self._planned, extra))
        except ValueError as refusal:
            return f"⚠️ {refusal}."

    def _day_note(self) -> str:
        """«Робот торгует так: 09:30–13:00» — если время этого дня слилось."""
        day = self._chosen
        answer = self._windows_answer(day, tuple(self._extra))
        if isinstance(answer, str):
            return answer
        if len(answer) == 1 + len(self._windows_on(day)):
            return ""
        return (
            f"Робот торгует так: {', '.join(answer)} — пересекающееся и стыкующееся "
            "время считается одним окном."
        )

    def _candidate_note(self) -> str:
        """Что получится, если добавить время из полей на выбранную дату."""
        try:
            candidate = ExtraWindow(self.add_start.value(), self.add_end.value(), self._chosen)
        except ValueError:
            return MERGE_RULE
        before = self._windows_answer(self._chosen, tuple(self._extra))
        after = self._windows_answer(self._chosen, (*self._extra, candidate))
        if isinstance(after, str):
            return after
        if isinstance(before, str) or len(after) > len(before):
            return MERGE_RULE
        return (
            f"Сливается с временем этого дня — получится {', '.join(after)}: "
            "на стыке нет ни выхода, ни нового входа."
        )

    # ------------------------------------------------------------ сборка

    def _build(self) -> None:
        """Собрать поля окна. Раскладка — отдельно."""
        self.calendar = MonthView(self._look_of)
        self.calendar.clicked.connect(self._toggle)
        self.calendar.activated.connect(self._toggle)
        self.calendar.picked.connect(self._pick)
        self.month_title = QLabel()
        self.today_button = QPushButton("Сегодня")
        self.today_button.setFlat(True)
        self.today_button.clicked.connect(self._to_today)
        self.prev_month = _arrow("‹", "Предыдущий месяц", lambda: self._page(-1))
        self.next_month = _arrow("›", "Следующий месяц", lambda: self._page(1))
        self.note = QLabel()
        self.note.setWordWrap(True)
        self._build_card()
        self.footer = QLabel("Изменения вступят в силу после «ОК» в окне настроек.")
        self.footer.setWordWrap(True)
        self.cancel_button = QPushButton("Отмена")
        self.cancel_button.setAutoDefault(False)
        self.cancel_button.clicked.connect(self.reject)
        self.done_button = QPushButton("Готово")
        self.done_button.setDefault(True)
        self.done_button.clicked.connect(self.accept)

    def _build_card(self) -> None:
        """Поля карточки справа: день, его время, добавление, весь список."""
        self.prev_day = _arrow("‹", "Предыдущий день", lambda: self._step_day(-1))
        self.next_day = _arrow("›", "Следующий день", lambda: self._step_day(1))
        self.day_name = QLabel()
        self.day_state = QLabel()
        self.day_rows = QVBoxLayout()
        self.add_caption = QLabel()
        self.add_start = TimeField("Начало дополнительного времени")
        self.add_end = TimeField("Конец дополнительного времени")
        self.add_start.setTime(DEFAULT_EXTRA[0])
        self.add_end.setTime(DEFAULT_EXTRA[1])
        for field in (self.add_start, self.add_end):
            field.problem_changed.connect(self._sync_add)
            field.time_changed.connect(self._sync_add)
        self.add_once = QPushButton("Один раз")
        self.add_once.setObjectName("once")
        self.add_once.setWhatsThis("Только на выбранную дату. Снятый день станет торговым.")
        self.add_once.clicked.connect(lambda: self._add(once=True))
        self.add_repeat = QPushButton("↻  Повторять по рабочим дням")
        self.add_repeat.setWhatsThis(
            "Каждый торговый день календаря, прошлые тоже: проверка на истории "
            "покажет, что дало бы это время за весь период."
        )
        self.add_repeat.setObjectName("repeat")
        self.add_repeat.clicked.connect(lambda: self._add(once=False))
        self.add_problem = QLabel()
        self.add_problem.setObjectName("problem")
        self.add_problem.setWordWrap(True)
        self.all_rows = QVBoxLayout()

    def _lay_out(self) -> None:
        """Две панели и подвал, как в макете."""
        panels = QHBoxLayout()
        panels.setSpacing(0)
        panels.addWidget(self._left_panel())
        line = QFrame()
        line.setFrameShape(QFrame.Shape.VLine)
        panels.addWidget(line)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidget(self._right_panel())
        panels.addWidget(scroll, 1)
        foot = QHBoxLayout()
        foot.setContentsMargins(16, 10, 16, 12)
        foot.addWidget(self.footer, 1)
        foot.addWidget(self.cancel_button)
        foot.addWidget(self.done_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addLayout(panels, 1)
        bottom = QFrame()
        bottom.setFrameShape(QFrame.Shape.HLine)
        layout.addWidget(bottom)
        layout.addLayout(foot)

    def _left_panel(self) -> QWidget:
        panel = QWidget()
        head = QHBoxLayout()
        head.addWidget(self.month_title)
        head.addStretch(1)
        head.addWidget(self.today_button)
        head.addWidget(self.prev_month)
        head.addWidget(self.next_month)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(20, 16, 20, 14)
        layout.addLayout(head)
        layout.addWidget(self.calendar, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self.note)
        self.legend = QGridLayout()
        self.legend.setHorizontalSpacing(10)
        # Ширина — словам, а не значкам: иначе подписи переносятся
        # и легенда съедает высоту, нужную месяцу.
        self.legend.setColumnStretch(1, 1)
        self.legend.setColumnStretch(3, 1)
        layout.addLayout(self.legend)
        self.left_hint = QLabel(
            "Щелчок по дню — торгуем / не торгуем, «＋» в углу — время на эту дату. "
            "Стрелки выбирают дату, пробел переключает. Время московское."
        )
        self.left_hint.setWordWrap(True)
        layout.addWidget(self.left_hint)
        layout.addStretch(1)
        panel.setFixedWidth(CELL.width() * DAYS_IN_WEEK + 44)
        return panel

    def _right_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(20, 16, 20, 14)
        layout.addWidget(_caption("Выбранная дата"))
        head = QHBoxLayout()
        head.addWidget(self.prev_day)
        head.addWidget(self.day_name)
        head.addWidget(self.next_day)
        head.addStretch(1)
        layout.addLayout(head)
        layout.addWidget(self.day_state, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(_block(_caption("Время в этот день"), self.day_rows))
        layout.addWidget(self._add_block())
        layout.addWidget(_block(_caption("Всё дополнительное время"), self.all_rows))
        layout.addStretch(1)
        return panel

    def _add_block(self) -> QFrame:
        times = QHBoxLayout()
        times.addWidget(QLabel("с"))
        times.addWidget(self.add_start)
        times.addWidget(QLabel("по"))
        times.addWidget(self.add_end)
        times.addStretch(1)
        buttons = QHBoxLayout()
        buttons.addWidget(self.add_once)
        buttons.addWidget(self.add_repeat)
        buttons.addStretch(1)
        self.merge_note = QLabel(MERGE_RULE)
        self.add_hint = QLabel()
        rows = QVBoxLayout()
        rows.addLayout(times)
        rows.addWidget(self.merge_note)
        rows.addLayout(buttons)
        rows.addWidget(self.add_hint)
        rows.addWidget(self.add_problem)
        for label in (self.merge_note, self.add_hint):
            label.setWordWrap(True)
        return _block(self.add_caption, rows)

    def _set_tab_order(self) -> None:
        """Обход по Tab — как читают: месяц → карточка → кнопки окна."""
        order: list[QWidget] = [
            self.calendar, self.today_button, self.prev_month, self.next_month,
            self.prev_day, self.next_day, self.add_start, self.add_end,
            self.add_once, self.add_repeat, self.cancel_button, self.done_button,
        ]
        for previous, following in zip(order, order[1:], strict=False):
            QWidget.setTabOrder(previous, following)

    # ------------------------------------------------------------ отрисовка

    def _refresh(self) -> None:
        """Месяц, карточка и список — заново по текущим отметкам и времени."""
        self.calendar.set_chosen(self._chosen)
        self.calendar.update()
        self._show_month_title()
        self._show_day()
        self._show_all()
        self._sync_add()

    def _show_month_title(self) -> None:
        first = self.calendar.month()
        self.month_title.setText(f"{MONTHS[first.month - 1]} {first.year}")

    def _show_day(self) -> None:
        day = self._chosen
        verdict = self.verdict(day)
        closed = self._exchange.get(day) is False
        self.day_name.setText(day_title(day, today=self._today))
        self.day_state.setText(
            "✓ торговый день" if verdict.trading
            else "биржа не работает" if closed else "не торгуем"
        )
        self.day_state.setProperty("state", "on" if verdict.trading else "off")
        self.day_state.style().unpolish(self.day_state)
        self.day_state.style().polish(self.day_state)
        self.day_state.setToolTip(verdict.why)
        _clear(self.day_rows)
        if verdict.trading:
            self.day_rows.addWidget(self._row(self._planned.label, "plan", "плановое"))
        else:
            self.day_rows.addWidget(_wrapped(
                f"Не торгуем. {verdict.why}. "
                + ("" if closed else "Добавленное «один раз» сделает день торговым.")
            ))
        for one in self._windows_on(day):
            if one.day is None and verdict.trading:
                self.day_rows.addWidget(self._row(_span(one), "repeat", "↻ по рабочим дням"))
            elif one.day is not None:
                kind = f"только {day:%d.%m}" + ("" if verdict.trading else " · не действует")
                self.day_rows.addWidget(self._row(_span(one), "once", kind, one))
        note = self._day_note() if verdict.trading else ""
        if note:
            self.day_rows.addWidget(_wrapped(note, kind="accent"))
        when = f"{day.day} {MONTHS_OF[day.month - 1]}"
        self.add_caption.setText(f"ДОБАВИТЬ ВРЕМЯ НА {when.upper()}")
        self.add_hint.setText(
            f"«Один раз» — только {when}. «Повторять» — каждый торговый день, прошлые тоже."
        )

    def _show_all(self) -> None:
        _clear(self.all_rows)
        every = self.extra_windows()
        if not every:
            self.all_rows.addWidget(_wrapped(NO_EXTRA))
        for one in every:
            said = (
                "↻ каждый торговый день" if one.day is None
                else f"{short_day(one.day)} · один раз"
            )
            self.all_rows.addWidget(self._row(_span(one), "list", said, one))

    def _row(self, span: str, kind: str, said: str, window: ExtraWindow | None = None) -> QWidget:
        """Строка времени: «09:30–11:30  [плановое]  ×»."""
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(8, 3, 2, 3)
        time_label = QLabel(span)
        bold = QFont(time_label.font())
        bold.setBold(True)
        time_label.setFont(bold)
        chip = QLabel(said)
        chip.setProperty("kind", kind)
        layout.addWidget(time_label)
        layout.addWidget(chip)
        layout.addStretch(1)
        if window is not None:
            drop = QToolButton()
            drop.setText("×")
            drop.setAutoRaise(True)
            drop.setToolTip(f"Удалить {window.label}")
            drop.setAccessibleName(f"Удалить {window.label}")
            drop.clicked.connect(lambda: self._drop(window))
            layout.addWidget(drop)
        return row

    def _say(self, text: str, *, alarming: bool = False) -> None:
        """Строка под месяцем: что сделал последний щелчок."""
        theme = current_theme(self.palette())
        self.note.setText(text or " ")
        colour = theme.danger if alarming else theme.text_dim
        weight = "bold" if alarming else "normal"
        self.note.setStyleSheet(f"color: {colour}; font-weight: {weight};")

    def _restyle(self) -> None:
        """Оформление панелей — цветами палитры, без чисел в коде."""
        look = shades(self.palette())
        theme = current_theme(self.palette())
        good = QColor(theme.success)
        self.setStyleSheet(_sheet(look, good, QColor(theme.danger)))
        big = QFont(self.font())
        big.setPointSizeF(max(big.pointSizeF(), 9.0) * 1.35)
        big.setBold(True)
        self.month_title.setFont(big)
        self.day_name.setFont(big)
        self._fill_legend(look)

    def _fill_legend(self, look: Shades) -> None:
        _clear(self.legend)
        for index, (kind, said) in enumerate(LEGEND):
            icon = QLabel()
            icon.setPixmap(_legend_icon(kind, look, self.font()))
            text = QLabel(said)
            text.setWordWrap(True)
            text.setProperty("kind", "legend")
            row, column = divmod(index, 2)
            self.legend.addWidget(icon, row, column * 2)
            self.legend.addWidget(text, row, column * 2 + 1)

    @override
    def changeEvent(self, event: QEvent) -> None:
        """Смена темы на ходу перекрашивает окно — цвета взяты из палитры."""
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange:
            self._restyle()


# ---------------------------------------------------------------- помощники


def _extra_order(window: ExtraWindow) -> tuple[bool, date, int]:
    """Порядок списка: повторяющееся первым, разовое по датам, внутри — по началу."""
    return (
        window.day is not None,
        window.day or date.min,
        window.start.hour * 60 + window.start.minute,
    )


def _span(window: ExtraWindow) -> str:
    return f"{hh_mm(window.start)}–{hh_mm(window.end)}"


def _tip(trading: bool, *, mine: bool, exchange: bool | None) -> str:
    """Подсказка у дня: чья отметка, что значит и что сделает щелчок."""
    if exchange is not None:
        what = "день рабочий" if exchange else "биржа не работает"
        return f"Так сказала биржа: {what}. Мышкой не снимается."
    state = "торгуем" if trading else "не торгуем"
    if mine:
        return f"Ваша отметка: {state}. Щелчок по дню снимает её."
    return f"{state.capitalize()}. Щелчок — {'не торговать' if trading else 'торговать'}."


def _arrow(text: str, tip: str, slot: Callable[[], None]) -> QToolButton:
    button = QToolButton()
    button.setText(text)
    button.setAutoRaise(True)
    button.setToolTip(tip)
    button.setAccessibleName(tip)
    button.clicked.connect(slot)
    return button


def _caption(text: str) -> QLabel:
    label = QLabel(text.upper())
    label.setProperty("kind", "caption")
    return label


def _wrapped(text: str, *, kind: str = "dim") -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    label.setProperty("kind", kind)
    return label


def _block(caption: QLabel, rows: QVBoxLayout) -> QFrame:
    caption.setProperty("kind", "caption")
    frame = QFrame()
    frame.setObjectName("block")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(12, 10, 12, 10)
    layout.addWidget(caption)
    layout.addLayout(rows)
    return frame


def _clear(layout: QVBoxLayout | QGridLayout) -> None:
    """Убрать из раскладки всё прежнее — строки карточки строятся заново."""
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget() if item is not None else None
        if widget is not None:
            # Спрятать сразу: удаление отложено до цикла событий, и до него
            # прежняя строка висела бы на экране поверх новой.
            widget.hide()
            widget.deleteLater()


def _sheet(look: Shades, good: QColor, danger: QColor) -> str:
    """Таблица стилей окна: карточки, метки времени, кнопки добавления."""
    strong = blend(look.sheet, look.accent, 0.45)
    return (
        f"QFrame#block {{ background: {look.hover.name()}; border: 1px solid "
        f"{look.raised.name()}; border-radius: 8px; }}"
        f"QLabel[kind='caption'] {{ color: {look.faint.name()}; }}"
        f"QLabel[kind='dim'], QLabel[kind='legend'] {{ color: {look.dim.name()}; }}"
        f"QLabel[kind='plan'] {{ background: {look.raised.name()}; color: {look.dim.name()};"
        " border-radius: 9px; padding: 1px 8px; }"
        f"QLabel[kind='repeat'] {{ background: {look.accent_soft.name()};"
        f" color: {look.accent.name()}; border-radius: 9px; padding: 1px 8px; }}"
        f"QLabel[kind='once'] {{ background: {look.accent.name()};"
        f" color: {look.on_accent.name()}; border-radius: 9px; padding: 1px 8px; }}"
        f"QLabel[kind='list'] {{ color: {look.dim.name()}; }}"
        f"QLabel[kind='accent'] {{ color: {look.accent.name()}; }}"
        f"QLabel[state='on'] {{ background: {blend(look.sheet, good, 0.25).name()};"
        f" color: {good.name()}; border-radius: 10px; padding: 2px 10px; }}"
        f"QLabel[state='off'] {{ background: {look.hover.name()}; color: {look.faint.name()};"
        f" border: 1px solid {look.raised.name()}; border-radius: 10px; padding: 2px 10px; }}"
        f"QPushButton#once {{ background: {look.accent.name()}; color: {look.on_accent.name()};"
        " font-weight: bold; border-radius: 6px; padding: 6px 16px; }"
        f"QPushButton#repeat {{ background: {strong.name()}; color: {look.text.name()};"
        " border-radius: 6px; padding: 6px 16px; }"
        "QPushButton#once:disabled, QPushButton#repeat:disabled {"
        f" background: {look.raised.name()}; color: {look.faint.name()}; }}"
        f"QLabel#problem {{ color: {danger.name()}; font-weight: bold; }}"
    )
