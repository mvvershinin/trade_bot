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

«Один раз» на снятый день **делает его торговым, пока время есть** (0075 п. 3,
ответ владельца 25.12.2026). Это правило дня в движке (`DayRule.EXTRA_ONCE`),
а не отметка: окно отметок не ставит, удалили время — день снова такой,
каким был. Щелчок по такому дню ничего не переключает и говорит почему.

Плановое и повторяющееся время можно **убрать на один день** (0075 п. 10,
просьба владельца 25.12.2026): кнопка «Убрать на этот день» у строки
в карточке. Убранная строка остаётся в карточке зачёркнутой, с кнопкой
«Вернуть». Убрано всё время даты — день не торговый: так отвечает движок
(`DayRule.ALL_SKIPPED`), окно только рисует.

Конец окна внутри клиринга — предупреждение строкой под полями
(`ui/clearing.py`), а не отказ: задать такое время можно.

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

from PySide6.QtCore import QDate, QEvent, QObject, QPoint, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QHelpEvent,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPalette,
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

from engine import (
    DayMarks,
    DayRule,
    DayVerdict,
    TradingWindow,
    late_window_refusal,
    verdict_of_day,
    windows_of_day,
)
from engine.window import ExtraWindow, SkippedWindow, WorkingHours, extra_windows_refusal
from ui.clearing import clearing_warning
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
#: Пример из просьбы владельца счёта (18:00–19:00) с концом до вечернего
#: клиринга: с 19:00 каждое открытие календаря начиналось с оранжевого
#: предупреждения про время, которого человек не вводил.
DEFAULT_EXTRA = (time(18, 0), time(18, 45))

#: Правило слияния словами — когда добавляемое время ни с чем не сливается.
MERGE_RULE = (
    "Пересекающееся или стыкующееся время робот считает одним окном: "
    "на стыке нет ни выхода, ни нового входа, комиссия не тратится дважды."
)

#: Что показать в списке вместо пустоты.
NO_EXTRA = "Дополнительного времени нет — робот торгует только в плановое время."

#: Enter в полях «с … по …» время не добавляет (`/review` №3) — что сказать.
ENTER_HINT = (
    "Время ещё не добавлено: нажмите «Один раз» — только на {when} — "
    "или «Повторять по рабочим дням»."
)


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
        """Выбранная дата — та, что в карточке справа. Показанный месяц не меняется.

        Перелистывать вид здесь нельзя: окно зовёт это после каждого щелчка,
        и вид возвращался к месяцу выбранной даты — второй щелчок в то же
        место попадал в другой месяц и переключал чужой день (`/review` №2).
        Месяц выбранной даты показывает `show_month` — его зовёт выбор даты
        (`CalendarDialog.select`).
        """
        self._chosen = day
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
        hours: WorkingHours | None = None,
    ) -> None:
        """`hours` — плановое, дополнительное и убранное время из настроек.

        `None` — плановое по умолчанию, без дополнительного и убранного.
        """
        super().__init__(parent)
        self.setWindowTitle("Торговые дни и дополнительное время")
        self.setModal(True)
        #: Отметки владельца счёта: дата → торгуем ли. Словарь: щелчок
        #: спрашивает про один день, задвоенная дата не дала бы двух ответов.
        self._marks: dict[date, bool] = {mark.day: mark.trading for mark in marks}
        #: Что сказала биржа. Только чтение: мышкой не снимается.
        self._exchange: dict[date, bool] = dict(exchange or {})
        given = hours if hours is not None else WorkingHours(TradingWindow())
        self._planned = given.planned
        self._extra: list[ExtraWindow] = list(dict.fromkeys(given.extra))
        #: Время, убранное на даты (0075 п. 10). Отметка, а не удаление:
        #: «Вернуть» снимает её, и время снова действует в эту дату.
        self._skipped: list[SkippedWindow] = list(dict.fromkeys(given.skipped))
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

    def skipped_windows(self) -> tuple[SkippedWindow, ...]:
        """Время, убранное на даты, — по датам и часам."""
        return tuple(sorted(self._skipped, key=lambda one: (one.day, *one.span)))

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
        """Выбрать дату для карточки, не трогая отметку дня. Месяц — её."""
        self._chosen = day
        self.calendar.set_chosen(day)
        self.calendar.show_month(day)
        self._refresh()

    # ------------------------------------------------------------ ответы движка

    def verdict(self, day: date) -> DayVerdict:
        """Торгуем ли в день — ответ движка с отметками, днями биржи и всем доп. временем.

        Время передаётся целиком: разовое на дату делает день торговым, пока
        оно есть, — правило движка (`DayRule.EXTRA_ONCE`), а не отметка окна;
        убранное всё время делает день неторговым (`DayRule.ALL_SKIPPED`).
        """
        return verdict_of_day(
            day,
            trade_in_weekend=_TRADE_IN_WEEKEND,
            calendar=DayMarks.of(self._marks),
            exchange=DayMarks.of(self._exchange),
            hours=WorkingHours(self._planned, tuple(self._extra), tuple(self._skipped)),
        )

    def _gone(self, day: date, start: time, end: time) -> SkippedWindow | None:
        """Отметка «убрано» у этих часов на эту дату. Нет — `None`."""
        wanted = SkippedWindow(day, start, end)
        return wanted if wanted in self._skipped else None

    def _refusal(self, extra: tuple[ExtraWindow, ...]) -> str:
        """Почему движок не примет это доп. время с плановым. Пусто — примет.

        Обе проверки и их слова — движка: при «Применить» он откажет ими же.
        Без дополнительного времени отказа здесь нет: плановое время правится
        не в календаре, и его отказ — дело вкладки «Торговое окно».
        """
        if not extra:
            return ""
        return extra_windows_refusal(self._planned, extra) or late_window_refusal(
            self._planned, extra
        )

    def _windows_on(self, day: date) -> list[ExtraWindow]:
        """Дополнительное время, заданное на эту дату: повторяющееся и разовое."""
        return [one for one in self.extra_windows() if one.day in (None, day)]

    def _look_of(self, day: date) -> DayLook:
        verdict = self.verdict(day)
        exchange = self._exchange.get(day)
        spans: list[tuple[int, int, bool]] = []
        if verdict.trading:
            planned = self._planned
            if self._gone(day, planned.start, planned.end) is None:
                start = planned.start.hour * 60 + planned.start.minute
                end = planned.end.hour * 60 + planned.end.minute
                length = (end - start) % MINUTES_IN_DAY or MINUTES_IN_DAY
                spans.append((start, length, False))
            for one in self._windows_on(day):
                if one.day is None and self._gone(day, one.start, one.end) is not None:
                    continue
                begin = one.start.hour * 60 + one.start.minute
                spans.append((begin, one.end.hour * 60 + one.end.minute - begin, True))
        if verdict.rule in _RULE_TIPS:
            tip = _RULE_TIPS[verdict.rule].format(why=verdict.why)
        else:
            tip = _tip(verdict.trading, mine=day in self._marks, exchange=exchange)
        return DayLook(trading=verdict.trading, exchange=exchange, spans=tuple(spans), tip=tip)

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
        verdict = self.verdict(day)
        if verdict.rule is DayRule.EXTRA_ONCE:
            # День торговый из-за разового времени, и отметка этого не меняет
            # (правило движка). Молча поменять отметку нельзя: она сработала бы
            # потом, после удаления времени, — а окно сказало бы «снят» сейчас.
            self._say(
                f"{verdict.why}. Щелчок этого не меняет: чтобы не торговать в этот "
                "день, удалите это время в списке «Всё дополнительное время»."
            )
            return
        if verdict.rule is DayRule.ALL_SKIPPED and day not in self._marks:
            # День и так не торговый — отметка «не торгуем» ничего бы не дала,
            # а после «Вернуть» молча держала бы день снятым. Дата выбирается,
            # чтобы кнопки «Вернуть» оказались перед глазами.
            self.select(day)
            self._say(
                f"{verdict.why}. Щелчок этого не меняет: чтобы торговать в этот день, "
                "нажмите «Вернуть» у времени в карточке справа."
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
        """«Один раз» или «Повторять по рабочим дням»: проверка — у движка.

        Торговым день «один раз» делает движок, пока время есть
        (`DayRule.EXTRA_ONCE`): окно отметок не ставит и только говорит,
        что вышло.
        """
        day = self._chosen if once else None
        try:
            window = ExtraWindow(self.add_start.value(), self.add_end.value(), day)
        except ValueError as trouble:
            self._say(f"Время не добавлено: {trouble}.", alarming=True)
            return
        if window in self._extra:
            self._say(f"{window.label}: такое время уже есть.")
            return
        refusal = self._refusal((*self._extra, window))
        if refusal:
            self._say(f"Время не добавлено. {refusal}.", alarming=True)
            return
        was = self.verdict(self._chosen).trading
        self._extra.append(window)
        said = f"Добавлено {window.label}."
        if once and not was and self.verdict(self._chosen).trading:
            said += f" День {self._chosen:%d.%m.%Y} торговый, пока это время есть."
        self._say(said)
        self._refresh()

    def _drop(self, window: ExtraWindow) -> None:
        """Удалить время. День, торговый только из-за него, снова такой, каким был."""
        if window not in self._extra:
            return
        day = window.day
        was = day is not None and self.verdict(day).trading
        bare_before = self._bare_days()
        self._extra.remove(window)
        if day is None and (window.start, window.end) != (self._planned.start, self._planned.end):
            # Отметки «убрано» у удалённого времени больше не к чему относиться:
            # оставленные, они молча сработали бы на время, добавленное потом.
            span = (window.start, window.end)
            self._skipped = [one for one in self._skipped if one.span != span]
        said = f"Удалено {window.label}."
        if day is not None and was and not self.verdict(day).trading:
            said += f" День {day:%d.%m.%Y} снова не торговый — торговым его делало это время."
        emptied = sorted(one for one in self._bare_days() - bare_before if one != day)
        if emptied:
            said += (
                f" На {', '.join(f'{one:%d.%m.%Y}' for one in emptied)} времени не осталось — "
                "там остальное время убрано, и день не торговый."
            )
        self._say(said)
        self._refresh()

    def _bare_days(self) -> set[date]:
        """Даты, с которых убрано всё время, — ответ движка (`DayRule.ALL_SKIPPED`)."""
        return {
            one.day for one in self._skipped
            if self.verdict(one.day).rule is DayRule.ALL_SKIPPED
        }

    def _skip(self, start: time, end: time) -> None:
        """«Убрать на этот день»: плановое или повторяющееся время — только с выбранной даты.

        Остальные дни не трогаются: время со всех дней удаляет «Удалить».
        Не осталось времени — день не торговый (правило движка), и это
        сказано строкой под месяцем.
        """
        day = self._chosen
        gone = SkippedWindow(day, start, end)
        if gone in self._skipped:
            return
        self._skipped.append(gone)
        said = (
            f"{TradingWindow(start, end).label} убрано на {day:%d.%m.%Y}, "
            "на другие дни не влияет."
        )
        if self.verdict(day).rule is DayRule.ALL_SKIPPED:
            said += (
                " Времени в этот день не осталось — день не торговый: робот в него "
                "не войдёт, открытая позиция закроется накануне по концу окна."
            )
        self._say(said)
        self._refresh()

    def _restore(self, gone: SkippedWindow) -> None:
        """«Вернуть»: убранное на дату время снова действует в эту дату."""
        if gone not in self._skipped:
            return
        was = self.verdict(gone.day).trading
        self._skipped.remove(gone)
        said = f"{TradingWindow(gone.start, gone.end).label} снова действует {gone.day:%d.%m.%Y}."
        if not was and self.verdict(gone.day).trading:
            said += " День снова торговый."
        self._say(said)
        self._refresh()

    def _candidate(self) -> ExtraWindow | None:
        """Время из полей на выбранную дату. Негодное — `None`: почему, скажет «Добавить»."""
        if self.add_start.problem() or self.add_end.problem():
            return None
        try:
            return ExtraWindow(self.add_start.value(), self.add_end.value(), self._chosen)
        except ValueError:
            return None

    def _sync_add(self, *_: object) -> None:
        """Кнопки добавления, строки под полями и «Готово» — по полям и списку.

        Причина погасить кнопки — **первая подошедшая**, порядок задан
        кортежем: негодное время, день биржи, отказ уже стоящему времени,
        отказ движка набору с этим временем. «Готово» гаснет, пока движок не примет **уже стоящее**
        время: по «Готово» он отказал бы, и вместе с временем пропали бы
        отметки дней (`/review` №6).
        """
        candidate = self._candidate()
        problem = self.add_start.problem() or self.add_end.problem()
        standing = self._refusal(tuple(self._extra))
        refusal = self._refusal((*self._extra, candidate)) if candidate is not None else ""
        reason = next((said for said in (
            problem and f"Время не принято: {problem}.",
            self._exchange.get(self._chosen) is False
            and "Биржа в этот день не работает — время сюда не добавляется.",
            # Отказ уже стоящему времени виден внизу окна; второй раз его
            # абзац в карточке — шум, здесь только отсылка к нему.
            standing and "Пока внизу окна стоит отказ, время не добавляется — "
            "сначала исправьте его.",
            refusal and f"⚠️ {refusal}.",
        ) if said), "")
        for button in (self.add_once, self.add_repeat):
            button.setEnabled(not reason)
            button.setToolTip(reason or button.whatsThis())
        _show(self.add_problem, reason)
        self.merge_note.setText(self._candidate_note(candidate))
        _show(self.clearing_note, self._clearing_note(candidate))
        _show(self.set_problem, f"⚠️ {standing}." if standing else "")
        self.done_button.setEnabled(not standing)
        self.done_button.setToolTip(f"Недоступно: {standing}" if standing else "")

    def _labels(self, day: date, extra: tuple[ExtraWindow, ...]) -> tuple[str, ...]:
        """Окна даты так, как их соберёт робот, — ответ движка, слияние там.

        Зовётся только с набором, который движок примет (`_refusal` пуст):
        иначе `windows_of_day` откажет, и отказ показан строкой окна.
        """
        return tuple(
            one.label
            for one in windows_of_day(day, self._planned, extra, skipped=tuple(self._skipped))
        )

    def _spans_on(self, day: date) -> set[tuple[time, time]]:
        """Часы, действующие в эту дату до слияния: убранные сюда не входят."""
        spans = {(self._planned.start, self._planned.end)}
        spans.update((one.start, one.end) for one in self._windows_on(day) if one.day is None)
        spans -= {one.span for one in self._skipped if one.day == day}
        spans.update((one.start, one.end) for one in self._windows_on(day) if one.day == day)
        return spans

    def _day_note(self) -> str:
        """«Робот торгует так: 09:30–13:00» — если время этого дня слилось."""
        day = self._chosen
        if self._refusal(tuple(self._extra)):
            return ""
        answer = self._labels(day, tuple(self._extra))
        if len(answer) == len(self._spans_on(day)):
            return ""
        return (
            f"Робот торгует так: {', '.join(answer)} — пересекающееся и стыкующееся "
            "время считается одним окном."
        )

    def _candidate_note(self, candidate: ExtraWindow | None) -> str:
        """Что получится, если добавить время из полей на выбранную дату."""
        if candidate is None or self._refusal((*self._extra, candidate)):
            return MERGE_RULE
        before = self._labels(self._chosen, tuple(self._extra))
        after = self._labels(self._chosen, (*self._extra, candidate))
        if len(after) > len(before):
            return MERGE_RULE
        if after == before:
            if (candidate.start, candidate.end) in self._spans_on(self._chosen):
                return "Такое время в этот день уже есть — добавлять нечего."
            return (
                f"Это время уже покрыто временем этого дня ({', '.join(after)}) — "
                "добавлять нечего."
            )
        return (
            f"Сливается с временем этого дня — получится {', '.join(after)}: "
            "на стыке нет ни выхода, ни нового входа."
        )

    def _clearing_note(self, candidate: ExtraWindow | None) -> str:
        """Конец окна этого дня — внутри клиринга (ответ владельца 25.12.2026).

        Предупреждение, а не отказ. Окна — те, что соберёт движок вместе
        с временем из полей; время, которое движок не примет, сюда не идёт —
        про него говорит отказ.
        """
        extra = tuple(self._extra)
        if candidate is not None and not self._refusal((*extra, candidate)):
            extra = (*extra, candidate)
        if self._refusal(extra):
            return ""
        return clearing_warning(
            windows_of_day(self._chosen, self._planned, extra, skipped=tuple(self._skipped))
        )

    @override
    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Enter в полях «с … по …» не нажимает «Готово» (`/review` №3).

        Поле Enter не принимает, и диалог отдаёт его кнопке по умолчанию:
        окно закрывалось, время не добавлялось — и ни слова. Здесь Enter
        заканчивает ввод (время приводится к «18:45») и говорит, какую
        кнопку нажать.
        """
        fields = (self.add_start, self.add_end)
        if (
            isinstance(event, QKeyEvent)
            and event.type() == QEvent.Type.KeyPress
            and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and any(watched is field for field in fields)
        ):
            next(field for field in fields if watched is field).editingFinished.emit()
            when = f"{self._chosen.day} {MONTHS_OF[self._chosen.month - 1]}"
            self.add_hint.setText(ENTER_HINT.format(when=when))
            _kind(self.add_hint, "accent")
            return True
        return super().eventFilter(watched, event)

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
        # Отказ движка уже стоящему времени — над кнопками окна, а не в
        # карточке: «Готово» из-за него гаснет, и причина обязана быть видна
        # рядом с серой кнопкой, а не под прокруткой.
        self.set_problem = QLabel()
        self.set_problem.setObjectName("problem")
        self.set_problem.setWordWrap(True)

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
            field.installEventFilter(self)
        self.add_once = QPushButton("Один раз")
        self.add_once.setObjectName("once")
        self.add_once.setWhatsThis(
            "Только на выбранную дату. Снятый день станет торговым, пока это время есть."
        )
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
        self.clearing_note = _wrapped("", kind="warning")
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
        refusal = QHBoxLayout()
        refusal.setContentsMargins(16, 8, 16, 0)
        refusal.addWidget(self.set_problem)
        layout.addLayout(refusal)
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
        # Просьба владельца 25.12.2026: выбрал дату щелчком и не понял, как
        # добавить время, — догадался только про «＋». Щелчок по дню
        # переключает торговлю, а дату для времени выбирает «＋»: сказать
        # это крупно над месяцем, а не в подписи под легендой.
        plus_hint = QLabel("Нажмите ＋ в углу дня для добавления времени торгов")
        plus_hint.setForegroundRole(QPalette.ColorRole.Highlight)
        bold = plus_hint.font()
        bold.setBold(True)
        plus_hint.setFont(bold)
        plus_hint.setWordWrap(True)
        layout.addWidget(plus_hint)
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
        rows.addWidget(self.clearing_note)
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
        _repolish(self.day_state)
        self.day_state.setToolTip(verdict.why)
        _clear(self.day_rows)
        if not verdict.trading:
            self.day_rows.addWidget(_wrapped(
                f"Не торгуем. {verdict.why}. "
                + ("" if closed else "Добавленное «один раз» сделает день торговым, "
                   "пока это время есть.")
            ))
        for row in self._time_rows(day, trading=verdict.trading):
            self.day_rows.addWidget(row)
        note = self._day_note() if verdict.trading else ""
        if note:
            self.day_rows.addWidget(_wrapped(note, kind="accent"))
        when = f"{day.day} {MONTHS_OF[day.month - 1]}"
        self.add_caption.setText(f"ДОБАВИТЬ ВРЕМЯ НА {when.upper()}")
        self.add_hint.setText(
            f"«Один раз» — только {when}. «Повторять» — каждый торговый день, прошлые тоже."
        )
        _kind(self.add_hint, "")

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
            self.all_rows.addWidget(self._row(_span(one), "list", said, self._drop_action(one)))

    def _time_rows(self, day: date, *, trading: bool) -> list[QWidget]:
        """Строки «Время в этот день»: плановое, повторяющееся, разовое (0075 п. 10).

        У планового и повторяющегося — «Убрать на этот день»; у повторяющегося
        рядом «Удалить» — со всех дней. Убранное остаётся строкой, зачёркнутым,
        с «Вернуть» — и в неторговый день тоже: иначе день, с которого убрано
        всё время, вернуть было бы негде.
        """
        rows: list[QWidget] = []
        dated = [one for one in self._windows_on(day) if one.day is not None]
        steady = [(self._planned.label, self._planned.start, self._planned.end, None)] + [
            (_span(one), one.start, one.end, one)
            for one in self._windows_on(day) if one.day is None
        ]
        for span, start, end, repeating in steady:
            gone = self._gone(day, start, end)
            if gone is not None:
                rows.append(self._row(
                    span, "skipped", f"убрано на {day:%d.%m}", self._restore_action(gone),
                    struck=True,
                ))
            elif trading and repeating is None:
                rows.append(self._row(span, "plan", "плановое", self._skip_action(start, end)))
            elif trading and repeating is not None:
                rows.append(self._row(
                    span, "repeat", "↻ каждый день",
                    self._skip_action(start, end), self._drop_action(repeating),
                ))
        for one in dated:
            kind = f"только {day:%d.%m}" + ("" if trading else " · не действует")
            rows.append(self._row(_span(one), "once", kind, self._drop_action(one)))
        return rows

    def _drop_action(self, window: ExtraWindow) -> _Action:
        """«Удалить» — время целиком, со всех дней, если оно повторяющееся."""
        return ("drop", "Удалить", f"Удалить {window.label}", lambda: self._drop(window))

    def _skip_action(self, start: time, end: time) -> _Action:
        """«Убрать на этот день» — только с выбранной даты."""
        said = f"Убрать {TradingWindow(start, end).label} на {self._chosen:%d.%m.%Y}"
        return ("skip", "Убрать на этот день", said, lambda: self._skip(start, end))

    def _restore_action(self, gone: SkippedWindow) -> _Action:
        """«Вернуть» — убранное время снова действует в эту дату."""
        said = f"Вернуть {TradingWindow(gone.start, gone.end).label} на {gone.day:%d.%m.%Y}"
        return ("restore", "Вернуть", said, lambda: self._restore(gone))

    @staticmethod
    def _row(span: str, kind: str, said: str, *actions: _Action, struck: bool = False) -> QWidget:
        """Строка времени: «09:30–11:30  [плановое]  [Убрать на этот день]».

        `struck` — время убрано на эту дату: зачёркнуто и приглушено.
        """
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(8, 3, 2, 3)
        time_label = QLabel(span)
        bold = QFont(time_label.font())
        bold.setBold(True)
        bold.setStrikeOut(struck)
        time_label.setFont(bold)
        if struck:
            time_label.setProperty("kind", "dim")
        chip = QLabel(said)
        chip.setProperty("kind", kind)
        layout.addWidget(time_label)
        layout.addWidget(chip)
        # Кнопки — словом, в рамке и сразу за меткой, а не «×» у правого края:
        # значок без рамки на тёмном фоне не находился, а край карточки его
        # обрезал (владелец счёта 25.12.2026 не нашёл, как убрать время).
        for name, text, tip, slot in actions:
            button = QPushButton(text)
            button.setObjectName(name)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setAutoDefault(False)
            button.setToolTip(tip)
            button.setAccessibleName(tip)
            button.clicked.connect(slot)
            layout.addWidget(button)
        layout.addStretch(1)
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
        self.setStyleSheet(_sheet(look, good, QColor(theme.danger), QColor(theme.warning)))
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


#: Кнопка строки времени: имя для таблицы стилей, надпись, подсказка
#: (она же имя для экранного диктора) и что сделать по нажатию.
_Action = tuple[str, str, str, Callable[[], None]]

#: Подсказка у дня, который торговым или неторговым сделало время, а не отметка:
#: щелчок по нему отметку не ставит, и подсказка говорит, что делать вместо.
_RULE_TIPS: dict[DayRule, str] = {
    DayRule.EXTRA_ONCE: "{why}. Щелчок этого не меняет — сначала удалите это время.",
    DayRule.ALL_SKIPPED: "{why}.",
}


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


def _show(label: QLabel, text: str) -> None:
    """Строка, которая видна только с текстом: пустая не занимает места."""
    label.setText(text)
    label.setVisible(bool(text))


def _kind(label: QLabel, kind: str) -> None:
    """Сменить вид строки (свойство `kind` таблицы стилей) и перерисовать её."""
    label.setProperty("kind", kind)
    _repolish(label)


def _repolish(widget: QWidget) -> None:
    """Таблица стилей перечитывает свойства виджета только после этого."""
    widget.style().unpolish(widget)
    widget.style().polish(widget)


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


def _sheet(look: Shades, good: QColor, danger: QColor, warning: QColor) -> str:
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
        f"QPushButton#drop {{ color: {danger.name()}; border: 1px solid {danger.name()};"
        " border-radius: 6px; padding: 2px 10px; background: transparent; }"
        f"QPushButton#drop:hover {{ background: {blend(look.sheet, danger, 0.25).name()}; }}"
        f"QPushButton#skip {{ color: {look.text.name()}; border: 1px solid {look.dim.name()};"
        " border-radius: 6px; padding: 2px 10px; background: transparent; }"
        f"QPushButton#skip:hover {{ background: {look.raised.name()}; }}"
        f"QPushButton#restore {{ color: {good.name()}; border: 1px solid {good.name()};"
        " border-radius: 6px; padding: 2px 10px; background: transparent; }"
        f"QPushButton#restore:hover {{ background: {blend(look.sheet, good, 0.25).name()}; }}"
        f"QLabel[kind='skipped'] {{ color: {look.faint.name()}; border: 1px dashed"
        f" {look.raised.name()}; border-radius: 9px; padding: 1px 8px; }}"
        f"QLabel#problem {{ color: {danger.name()}; font-weight: bold; }}"
        f"QLabel[kind='warning'] {{ color: {warning.name()}; }}"
    )
