"""Выбор времени: циферблат на 24 часа и поле «ЧЧ:ММ» со значком часов.

Просьба владельца счёта 25.12.2026 — образец со снимка телефона: две плашки
«ЧЧ : ММ», под ними круг, внешнее кольцо 0–11, внутреннее 12–23; щелчок
по часу сам переводит на минуты; значок клавиатуры прячет круг. Макет — экран 3
варианта A (`.docs/mockups/F-003/variant-a.html`), решение 0075.

Печатать можно всегда, круг — только подспорье. «1800» в плашке часов — это
18:00, «9:5» — 09:05; Tab — дальше, Enter — сохранить, ↑ ↓ — на единицу.
Недопустимое («25:00») не принимается и **объясняется строкой**: погасшая
кнопка «Сохранить» без слов выглядит сломанной (правило 13 `CLAUDE.md`).

⚠️ Торговых правил здесь нет. Модуль отвечает на один вопрос — какое время
суток набрал человек; что робот с этим временем делает, решает `engine/`.

⚠️ Ни одного цвета числом. Все оттенки — из палитры окна
(`ui/theme.py::shades`): новая палитра (решение 0075 п. 7) приедет установкой
палитры приложения, и циферблат подхватит её без правки этого файла.
"""

from __future__ import annotations

import math
import re
from datetime import time
from typing import TypeAlias, override

from PySide6.QtCore import (
    QEvent,
    QPointF,
    QRectF,
    QRegularExpression,
    QSize,
    Qt,
    QTime,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFocusEvent,
    QFont,
    QGuiApplication,
    QIcon,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
    QPixmap,
    QRegularExpressionValidator,
)
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ui.theme import current as current_theme
from ui.theme import shades

__all__ = ["DialFace", "TimeDialog", "TimeField", "clock_of", "glyph", "read_clock"]

#: Время суток. Псевдоним нужен из-за `TimeField.time()`: метод с тем же именем
#: в теле класса заслоняет тип в подписях соседних методов.
DayTime: TypeAlias = time

HOURS_IN_DAY = 24
MINUTES_IN_HOUR = 60
HOURS_ON_RING = 12
MINUTE_STEP = 5
#: Одна цифра часа больше этой уже не продолжается второй (30+ не бывает):
#: «9» сразу переводит на минуты, «1» и «2» ждут второй цифры.
LAST_LEADING_DIGIT = 2
#: Сколько цифр в плашке — после стольких набор переходит к минутам.
PLAQUE_DIGITS = 2

#: Размер круга в точках при масштабе 100 %. Qt 6 масштабирует сам.
DIAL_SIZE = 248
#: Где стоят числа и пузырь выбора — доли радиуса круга.
OUTER_RING = 0.80
INNER_RING = 0.54
BUBBLE = 0.125
CENTRE_DOT = 3.0
#: Плашка «ЧЧ» / «ММ»: размер и во сколько раз шрифт крупнее системного.
PLAQUE_SIZE = QSize(84, 66)
PLAQUE_FONT_SCALE = 2.7
COLON_FONT_SCALE = 2.2
DIALOG_WIDTH = 330

#: Знаки, которыми человек отделяет часы от минут: «9:5», «9.5», «9 5».
SEPARATORS = frozenset(":.,- ")
#: Клавиши шага ↑ ↓ — на единицу больше или меньше.
STEP_KEYS = {Qt.Key.Key_Up: 1, Qt.Key.Key_Down: -1}

#: Что человек может набрать в поле «ЧЧ:ММ»: «9:5», «09:05», «905», «1800», «18».
_CLOCK_TEXT = re.compile(r"^\s*(\d{1,2})(?:\s*[:.]\s*(\d{0,2}))?\s*$|^\s*(\d{3,4})\s*$")

KEYBOARD_HINT = (
    "Наберите цифрами: 1800 — это 18:00. Tab — дальше, Enter — сохранить. "
    "Стрелки ↑ ↓ — на единицу больше или меньше."
)


def clock_of(hours: int, minutes: int) -> DayTime:
    """Время суток из двух чисел. Негодное — `ValueError` со словами человеку."""
    if not 0 <= hours < HOURS_IN_DAY:
        raise ValueError(f"часы бывают от 00 до 23, «{hours}» не бывает")
    if not 0 <= minutes < MINUTES_IN_HOUR:
        raise ValueError(f"минуты бывают от 00 до 59, «{minutes:02d}» не бывает")
    return time(hours, minutes)


def read_clock(text: str) -> DayTime:
    """Время суток из набранного: «9:5», «09:05», «905», «1800», «18».

    Три и четыре цифры подряд — часы и минуты без разделителя: последние две
    цифры — минуты. Одна-две цифры — только часы. Негодное — `ValueError`
    со словами, которые показываются человеку как есть.
    """
    if not text.strip():
        raise ValueError("время не задано: наберите, например, 18:00 или 1800")
    found = _CLOCK_TEXT.match(text)
    if found is None:
        raise ValueError(f"«{text.strip()}» — не время: наберите, например, 18:00 или 1800")
    hours_text, minutes_text, packed = found.groups()
    if packed is not None:
        hours_text, minutes_text = packed[:-PLAQUE_DIGITS], packed[-PLAQUE_DIGITS:]
    return clock_of(int(hours_text), int(minutes_text or 0))


def hh_mm(value: DayTime | QTime) -> str:
    """«09:05» — так время стоит в полях и в списках окна."""
    if isinstance(value, QTime):
        return f"{value.hour():02d}:{value.minute():02d}"
    return f"{value:%H:%M}"


# ---------------------------------------------------------------- значки


def _draw_clock(painter: QPainter, box: QRectF) -> None:
    """Циферблат со стрелками в квадрате `box`."""
    painter.drawEllipse(box.adjusted(1.5, 1.5, -1.5, -1.5))
    centre = box.center()
    painter.drawLine(centre, QPointF(centre.x(), box.top() + box.height() * 0.28))
    painter.drawLine(centre, QPointF(box.left() + box.width() * 0.70, centre.y()))


def _draw_keyboard(painter: QPainter, box: QRectF) -> None:
    """Клавиатура: рамка, два ряда клавиш и пробел."""
    body = box.adjusted(1.0, box.height() * 0.22, -1.0, -box.height() * 0.18)
    painter.drawRoundedRect(body, 2.0, 2.0)
    step = body.width() / 6
    for row, share in ((0, 0.32), (1, 0.55)):
        for index in range(1, 6):
            x = body.left() + step * index - (step / 2 if row else 0)
            painter.drawPoint(QPointF(x, body.top() + body.height() * share))
    y = body.top() + body.height() * 0.78
    painter.drawLine(QPointF(body.left() + step * 1.6, y), QPointF(body.right() - step * 1.6, y))


def _draw_calendar(painter: QPainter, box: QRectF) -> None:
    """Листок календаря: рамка, полоса сверху, два кольца."""
    body = box.adjusted(1.5, box.height() * 0.18, -1.5, -1.5)
    painter.drawRoundedRect(body, 2.0, 2.0)
    top = body.top() + body.height() * 0.30
    painter.drawLine(QPointF(body.left(), top), QPointF(body.right(), top))
    for share in (0.30, 0.70):
        x = body.left() + body.width() * share
        painter.drawLine(QPointF(x, box.top() + 1.0), QPointF(x, body.top() + 2.0))


#: Какие значки умеет модуль: имя → рисовальщик. Таблицей: значок, дописанный
#: мимо неё, нечем было бы нарисовать, а не «нарисован не так».
_GLYPHS = {"clock": _draw_clock, "keyboard": _draw_keyboard, "calendar": _draw_calendar}


def glyph(kind: str, colour: QColor, size: int = 16) -> QIcon:
    """Значок `kind` цветом `colour`. Рисуется, а не грузится файлом: цвет — из палитры.

    Отрисовка с запасом по плотности точек — на экране 200 % значок не мылится.
    """
    screen = QGuiApplication.primaryScreen()
    ratio = max(2.0, screen.devicePixelRatio() if screen is not None else 1.0)
    pixmap = QPixmap(round(size * ratio), round(size * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(colour, 1.5)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    _GLYPHS[kind](painter, QRectF(0, 0, size, size))
    painter.end()
    return QIcon(pixmap)


# ---------------------------------------------------------------- круг


class DialFace(QWidget):
    """Круг выбора: часы на двух кольцах или минуты шагом 5.

    Только показывает и ловит щелчок — значение держат плашки диалога.
    `picked` — выбрано число на круге, `released` — кнопку отпустили:
    в режиме часов диалог по нему переводит на минуты, как на образце.
    """

    picked = Signal(int)
    released = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._minutes = False
        self._value = 0
        self._pressed = False
        self.setMinimumSize(DIAL_SIZE, DIAL_SIZE)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def sizeHint(self) -> QSize:
        """Квадрат `DIAL_SIZE` — размер круга с образца."""
        return QSize(DIAL_SIZE, DIAL_SIZE)

    @property
    def minutes_mode(self) -> bool:
        """Круг показывает минуты, а не часы."""
        return self._minutes

    def show_hours(self, hour: int) -> None:
        """Перейти на часы и показать выбранный час."""
        self._minutes, self._value = False, hour
        self.update()

    def show_minutes(self, minute: int) -> None:
        """Перейти на минуты и показать выбранную минуту."""
        self._minutes, self._value = True, minute
        self.update()

    # ------------------------------------------------------------ геометрия

    def _frame(self) -> tuple[QPointF, float]:
        """Центр и радиус круга внутри виджета."""
        side = min(self.width(), self.height())
        return QPointF(self.width() / 2, self.height() / 2), side / 2

    @staticmethod
    def _at(centre: QPointF, radius: float, turn: float) -> QPointF:
        """Точка на окружности: `turn` — доля оборота от верха по часовой."""
        angle = turn * 2 * math.pi
        return QPointF(centre.x() + radius * math.sin(angle), centre.y() - radius * math.cos(angle))

    def _spot(self, value: int) -> tuple[QPointF, float]:
        """Где на круге стоит число `value` текущего режима и каким радиусом кольца."""
        centre, radius = self._frame()
        if self._minutes:
            ring = radius * OUTER_RING
            return self._at(centre, ring, value / MINUTES_IN_HOUR), ring
        ring = radius * (OUTER_RING if value < HOURS_ON_RING else INNER_RING)
        return self._at(centre, ring, (value % HOURS_ON_RING) / HOURS_ON_RING), ring

    def value_at(self, point: QPointF) -> int | None:
        """Какое число под точкой. Мимо круга — `None`."""
        centre, radius = self._frame()
        dx, dy = point.x() - centre.x(), point.y() - centre.y()
        distance = math.hypot(dx, dy)
        if distance > radius:
            return None
        turn = (math.atan2(dx, -dy) / (2 * math.pi)) % 1.0
        if self._minutes:
            step = MINUTES_IN_HOUR // MINUTE_STEP
            return round(turn * step) % step * MINUTE_STEP
        hour = round(turn * HOURS_ON_RING) % HOURS_ON_RING
        inner = distance < radius * (OUTER_RING + INNER_RING) / 2
        return hour + HOURS_ON_RING if inner else hour

    # ------------------------------------------------------------ мышь

    def mousePressEvent(self, event: QMouseEvent) -> None:
        """Нажатие ставит число под курсором."""
        if event.button() == Qt.MouseButton.LeftButton:
            self._pressed = self._pick(event.position())
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        """Протяжка с нажатой кнопкой ведёт стрелку за курсором."""
        if self._pressed and event.buttons() & Qt.MouseButton.LeftButton:
            self._pick(event.position())
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        """Отпустили после выбора — сказать диалогу: часы переводят на минуты."""
        if self._pressed and event.button() == Qt.MouseButton.LeftButton:
            self._pressed = False
            self.released.emit()
        super().mouseReleaseEvent(event)

    def _pick(self, point: QPointF) -> bool:
        found = self.value_at(point)
        if found is None:
            return False
        if found != self._value:
            self._value = found
            self.update()
        self.picked.emit(found)
        return True

    # ------------------------------------------------------------ отрисовка

    @override
    def paintEvent(self, event: QPaintEvent) -> None:
        """Круг, стрелка, пузырь выбранного и числа поверх."""
        look = shades(self.palette())
        centre, radius = self._frame()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(look.raised)
        painter.drawEllipse(centre, radius, radius)

        spot, _ring = self._spot(self._value)
        exact = not self._minutes or self._value % MINUTE_STEP == 0
        painter.setPen(QPen(look.accent, 2.0))
        painter.drawLine(centre, spot)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(look.accent)
        painter.drawEllipse(centre, CENTRE_DOT, CENTRE_DOT)
        if exact:
            painter.drawEllipse(spot, radius * BUBBLE, radius * BUBBLE)
        self._paint_numbers(painter, look.text, look.on_accent, radius)
        if not exact:
            # Минута не кратна пяти (17, 42) — её ставят с клавиатуры, а на
            # кольце видна маленькая точка на своём месте, не пузырь.
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(look.accent)
            painter.drawEllipse(spot, radius * BUBBLE / 3, radius * BUBBLE / 3)
        painter.end()

    def _paint_numbers(self, painter: QPainter, ink: QColor, chosen: QColor, radius: float) -> None:
        values = (
            range(0, MINUTES_IN_HOUR, MINUTE_STEP) if self._minutes else range(HOURS_IN_DAY)
        )
        for value in values:
            spot, ring = self._spot(value)
            font = QFont(self.font())
            inner = not self._minutes and value >= HOURS_ON_RING
            font.setPixelSize(max(9, round(radius * (0.090 if inner else 0.105))))
            font.setBold(value == self._value)
            painter.setFont(font)
            painter.setPen(chosen if value == self._value else ink)
            box = QRectF(spot.x() - ring / 4, spot.y() - ring / 8, ring / 2, ring / 4)
            text = f"{value:02d}" if self._minutes else str(value)
            painter.drawText(box, Qt.AlignmentFlag.AlignCenter, text)


# ---------------------------------------------------------------- плашки


class _Plaque(QLineEdit):
    """Плашка «ЧЧ» или «ММ»: две цифры, ↑ ↓ — на единицу, «:» — к минутам."""

    advance = Signal()
    step = Signal(int)
    back = Signal()
    entered = Signal()

    def __init__(self, caption: str) -> None:
        super().__init__()
        self.setMaxLength(PLAQUE_DIGITS)
        # Только цифры: буква в плашке времени — опечатка, и её не за что
        # объяснять словами. Число вне суток («25») пропускается и объясняется
        # строкой под плашками: оно набрано осознанно и требует ответа.
        self.setValidator(QRegularExpressionValidator(QRegularExpression(r"\d{0,2}"), self))
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFixedSize(PLAQUE_SIZE)
        self.setAccessibleName(caption)
        self.setToolTip(f"{caption.capitalize()}: печатайте цифрами, ↑ ↓ — на единицу")
        font = QFont(self.font())
        font.setPointSizeF(max(font.pointSizeF(), 9.0) * PLAQUE_FONT_SCALE)
        font.setWeight(QFont.Weight.Medium)
        self.setFont(font)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        """Шаг стрелками, разделитель — к минутам, Backspace в пустой — назад."""
        if event.key() in STEP_KEYS:
            self.step.emit(STEP_KEYS[Qt.Key(event.key())])
            return
        if event.text() and event.text() in SEPARATORS:
            self.advance.emit()
            return
        if event.key() == Qt.Key.Key_Backspace and not self.text():
            self.back.emit()
            return
        super().keyPressEvent(event)

    def focusInEvent(self, event: QFocusEvent) -> None:
        """Фокус пришёл — выделить цифры: следующая набранная их заменит."""
        super().focusInEvent(event)
        self.entered.emit()
        QTimer.singleShot(0, self.selectAll)

    def number(self) -> int:
        """Набранное число. Пустая плашка — ноль: «9:» — это 09:00."""
        return int(self.text() or 0)


class TimeDialog(QDialog):
    """Маленькое окно выбора времени: плашки, круг, «Отмена» / «Сохранить».

    Значение — `value()`: время или `None`, пока набрано недопустимое.
    «Сохранить» гаснет на недопустимом, причина — строкой под плашками.
    """

    def __init__(self, title: str, initial: DayTime, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.hours = _Plaque("часы")
        self.minutes = _Plaque("минуты")
        self.face = DialFace()
        self.keyboard = QToolButton()
        self.keyboard.setCheckable(True)
        self.keyboard.setAutoRaise(True)
        self.keyboard.setIconSize(QSize(20, 20))
        self.keyboard.setToolTip("Только плашки, без круга: время печатается с клавиатуры")
        self.hint = QLabel(KEYBOARD_HINT)
        self.problem = QLabel()
        self.cancel = QPushButton("Отмена")
        self.save = QPushButton("Сохранить")
        self._captions = QWidget()
        self._lay_out()
        self._connect()
        self.hours.setText(f"{initial.hour:02d}")
        self.minutes.setText(f"{initial.minute:02d}")
        self.face.show_hours(initial.hour)
        self._show_keyboard(False)
        self._sync()
        self.hours.setFocus()
        # Выделено сразу, а не только по приходу фокуса: первая набранная
        # цифра заменяет показанный час, а не упирается в две цифры плашки.
        self.hours.selectAll()

    # ------------------------------------------------------------ сборка

    def _lay_out(self) -> None:
        colon = QLabel(":")
        font = QFont(colon.font())
        font.setPointSizeF(max(font.pointSizeF(), 9.0) * COLON_FONT_SCALE)
        font.setBold(True)
        colon.setFont(font)
        plaques = QHBoxLayout()
        plaques.addStretch(1)
        plaques.addWidget(self.hours)
        plaques.addWidget(colon)
        plaques.addWidget(self.minutes)
        plaques.addStretch(1)

        self._caption_plaques()
        for label in (self.hint, self.problem):
            label.setWordWrap(True)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cancel.setAutoDefault(False)
        self.cancel.setFlat(True)
        self.save.setFlat(True)
        self.save.setDefault(True)
        buttons = QHBoxLayout()
        buttons.addWidget(self.keyboard)
        buttons.addStretch(1)
        buttons.addWidget(self.cancel)
        buttons.addWidget(self.save)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 12)
        layout.setSpacing(10)
        layout.addLayout(plaques)
        layout.addWidget(self._captions)
        layout.addWidget(self.face, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self.hint)
        layout.addWidget(self.problem)
        layout.addLayout(buttons)
        self.setFixedWidth(DIALOG_WIDTH)

    def _caption_plaques(self) -> None:
        """Подписи «часы» и «минуты» под плашками — видны без круга."""
        captions = QHBoxLayout(self._captions)
        captions.setContentsMargins(0, 0, 0, 0)
        captions.addStretch(1)
        for word in ("часы", "минуты"):
            label = QLabel(word)
            label.setFixedWidth(PLAQUE_SIZE.width())
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            captions.addWidget(label)
            captions.addSpacing(18)
        captions.addStretch(1)

    def _connect(self) -> None:
        self.hours.textEdited.connect(self._typed_hours)
        self.minutes.textEdited.connect(self._typed_minutes)
        self.hours.advance.connect(self._to_minutes)
        self.minutes.back.connect(self._to_hours)
        self.hours.step.connect(lambda by: self._step(self.hours, by, HOURS_IN_DAY))
        self.minutes.step.connect(lambda by: self._step(self.minutes, by, MINUTES_IN_HOUR))
        self.hours.entered.connect(self._hours_entered)
        self.minutes.entered.connect(self._minutes_entered)
        self.hours.editingFinished.connect(lambda: self._tidy(self.hours))
        self.minutes.editingFinished.connect(lambda: self._tidy(self.minutes))
        self.face.picked.connect(self._picked)
        self.face.released.connect(self._released)
        self.keyboard.toggled.connect(self._show_keyboard)
        self.cancel.clicked.connect(self.reject)
        self.save.clicked.connect(self._save)

    # ------------------------------------------------------------ обмен

    def value(self) -> DayTime | None:
        """Набранное время. `None` — набрано недопустимое («25:00»)."""
        try:
            return clock_of(self.hours.number(), self.minutes.number())
        except ValueError:
            return None

    def problem_text(self) -> str:
        """Почему набранное не принимается. Пусто — принимается."""
        try:
            clock_of(self.hours.number(), self.minutes.number())
        except ValueError as trouble:
            return f"Так нельзя: {trouble}. Исправьте — и «Сохранить» включится."
        return ""

    # ------------------------------------------------------------ поведение

    def _typed_hours(self, text: str) -> None:
        number = self.hours.number()
        if number < HOURS_IN_DAY:
            self.face.show_hours(number)
            # Две цифры или одна, которую нечем продолжить («9»), — час
            # набран, дальше минуты. «1» и «2» ждут второй цифры.
            if len(text) == PLAQUE_DIGITS or number > LAST_LEADING_DIGIT:
                self._to_minutes()
        self._sync()

    def _typed_minutes(self, _text: str) -> None:
        number = self.minutes.number()
        if number < MINUTES_IN_HOUR:
            self.face.show_minutes(number)
        self._sync()

    def _step(self, plaque: _Plaque, by: int, size: int) -> None:
        plaque.setText(f"{(plaque.number() + by) % size:02d}")
        plaque.selectAll()
        if plaque is self.hours:
            self.face.show_hours(plaque.number())
        else:
            self.face.show_minutes(plaque.number())
        self._sync()

    def _picked(self, value: int) -> None:
        plaque = self.minutes if self.face.minutes_mode else self.hours
        plaque.setText(f"{value:02d}")
        self._sync()

    def _released(self) -> None:
        """Щелчок по часу сам переводит на минуты — как на образце."""
        if not self.face.minutes_mode:
            self._to_minutes()

    def _to_minutes(self) -> None:
        # Круг переводится здесь же, а не только по приходу фокуса: фокус
        # в неактивное окно не приходит, а набор в нём всё равно идёт.
        self.minutes.setFocus()
        self.minutes.selectAll()
        self._minutes_entered()

    def _to_hours(self) -> None:
        self.hours.setFocus()
        self.hours.selectAll()
        self._hours_entered()

    def _hours_entered(self) -> None:
        if self.hours.number() < HOURS_IN_DAY:
            self.face.show_hours(self.hours.number())
        self._restyle()

    def _minutes_entered(self) -> None:
        if self.minutes.number() < MINUTES_IN_HOUR:
            self.face.show_minutes(self.minutes.number())
        self._restyle()

    def _tidy(self, plaque: _Plaque) -> None:
        """Уходя из плашки, дописать ведущий ноль: «9» → «09»."""
        if plaque.text() and self.value() is not None:
            plaque.setText(f"{plaque.number():02d}")

    def _show_keyboard(self, on: bool) -> None:
        """Значок клавиатуры: круг прячется, остаются плашки и подсказка."""
        self.face.setVisible(not on)
        self.hint.setVisible(on)
        self._captions.setVisible(on)
        self.keyboard.setChecked(on)
        self._restyle()
        self.adjustSize()

    def _save(self) -> None:
        if self.value() is not None:
            self.accept()

    def _sync(self) -> None:
        """Строка причины и кнопка «Сохранить» — по набранному."""
        trouble = self.problem_text()
        changed = trouble != self.problem.text()
        self.problem.setText(trouble)
        self.problem.setVisible(bool(trouble))
        self.save.setEnabled(not trouble)
        self._restyle()
        if changed:
            # Строка переносится по словам, и сам верхний уровень под неё
            # не растёт: без подгонки плашки наезжают на подписи, а конец
            # причины обрезан — человек не дочитывает, что исправить.
            self.adjustSize()

    # ------------------------------------------------------------ вид

    def _restyle(self) -> None:
        """Плашки и кнопки — цветами палитры: выбранная, обычная, с ошибкой."""
        look = shades(self.palette())
        danger = current_theme(self.palette()).danger
        for plaque, active, size in (
            (self.hours, not self.face.minutes_mode, HOURS_IN_DAY),
            (self.minutes, self.face.minutes_mode, MINUTES_IN_HOUR),
        ):
            fill, ink = (look.accent_soft, look.accent) if active else (look.raised, look.text)
            edge = danger if plaque.number() >= size else "transparent"
            plaque.setStyleSheet(
                f"QLineEdit {{ background: {fill.name()}; color: {ink.name()}; "
                f"border: 2px solid {edge}; border-radius: 10px; "
                # Выделение есть (набор заменяет цифры), но не видно: плашка
                # и так подсвечена, вторая заливка внутри неё — шум.
                f"selection-background-color: {fill.name()}; "
                f"selection-color: {ink.name()}; }}"
            )
        # Цвет акцента — только у включённой: погашенная «Сохранить»
        # обязана выглядеть погашенной, а не звать нажать.
        self.save.setStyleSheet(
            f"QPushButton {{ font-weight: bold; }} "
            f"QPushButton:enabled {{ color: {look.accent.name()}; }}"
        )
        self.problem.setStyleSheet(f"color: {danger}; font-weight: bold;")
        self.hint.setStyleSheet(f"color: {current_theme(self.palette()).text_dim};")
        self.keyboard.setIcon(
            glyph("clock" if self.keyboard.isChecked() else "keyboard", look.dim, 20)
        )

    def changeEvent(self, event: QEvent) -> None:
        """Смена темы на ходу перекрашивает плашки — цвета взяты из палитры."""
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange:
            self._restyle()


# ---------------------------------------------------------------- поле


class TimeField(QLineEdit):
    """Поле «ЧЧ:ММ»: печатается с клавиатуры, значок часов справа открывает круг.

    Подписи методов — как у `QTimeEdit` (`time()`, `setTime()`):
    поле встало на его место в окне настроек, и проверки, которые им
    пользуются, остались прежними.

    Недопустимое («25:00») **не подменяется** прежним молча: поле краснеет,
    `problem()` говорит почему, а окно, которому поле принадлежит, гасит
    свои кнопки (`SettingsDialog.time_error`). `time()` всё это время
    отдаёт последнее допустимое — его и видно в журнале, если окно закроют.
    """

    time_changed = Signal(QTime)
    problem_changed = Signal(str)

    def __init__(self, dial_title: str = "Время", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.dial_title = dial_title
        self._value: DayTime = time(0, 0)
        self._problem = ""
        # Подсказка поля, когда ввод годен; при отказе её место занимает
        # причина отказа, а после исправления подсказка возвращается.
        self._hint = ""
        self.setValidator(QRegularExpressionValidator(QRegularExpression(r"[\d:. ]{0,5}"), self))
        self.setPlaceholderText("ЧЧ:ММ")
        self.dial_action = self.addAction(
            glyph("clock", shades(self.palette()).dim), QLineEdit.ActionPosition.TrailingPosition
        )
        self.dial_action.setToolTip("Выбрать время на циферблате")
        self.dial_action.triggered.connect(self.open_dial)
        self.textEdited.connect(self._read)
        self.editingFinished.connect(self._tidy)
        self.setText(hh_mm(self._value))
        self.setMinimumWidth(self.fontMetrics().horizontalAdvance("00:00") + 48)
        self.setMaximumWidth(self.fontMetrics().horizontalAdvance("00:00") + 64)

    def set_hint(self, hint: str) -> None:
        """Подсказка поля: видна при наведении, пока ввод годен."""
        self._hint = hint
        if not self._problem:
            self.setToolTip(hint)

    def time(self) -> QTime:
        """Последнее допустимое время — как `QTimeEdit.time()`."""
        return QTime(self._value.hour, self._value.minute)

    def value(self) -> DayTime:
        """То же, что `time()`, но `datetime.time`."""
        return self._value

    def problem(self) -> str:
        """Почему набранное не принято. Пусто — принято."""
        return self._problem

    def setTime(self, value: QTime | DayTime) -> None:
        """Показать время и принять его. Снимает отметку ошибки."""
        chosen = time(value.hour(), value.minute()) if isinstance(value, QTime) else value
        self.setText(hh_mm(chosen))
        self._take(chosen)
        self._say("")

    def open_dial(self) -> None:
        """Значок часов: маленькое окно с кругом поверх текущего."""
        dialog = TimeDialog(self.dial_title, self._value, self)
        try:
            if dialog.exec() == QDialog.DialogCode.Accepted:
                chosen = dialog.value()
                if chosen is not None:
                    self.setTime(chosen)
                    self.editingFinished.emit()
        finally:
            dialog.deleteLater()

    def _read(self, text: str) -> None:
        try:
            chosen = read_clock(text)
        except ValueError as trouble:
            self._say(str(trouble))
            return
        self._take(chosen)
        self._say("")

    def _take(self, chosen: DayTime) -> None:
        if chosen != self._value:
            self._value = chosen
            self.time_changed.emit(self.time())

    def _tidy(self) -> None:
        """Ушли из поля с допустимым — показать как «09:05», а не «9:5»."""
        if not self._problem and self.text() != hh_mm(self._value):
            self.setText(hh_mm(self._value))

    def _say(self, trouble: str) -> None:
        changed = trouble != self._problem
        self._problem = trouble
        danger = current_theme(self.palette()).danger
        self.setStyleSheet(f"QLineEdit {{ border: 2px solid {danger}; }}" if trouble else "")
        self.setToolTip(trouble or self._hint)
        if changed:
            self.problem_changed.emit(trouble)
