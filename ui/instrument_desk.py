"""Окно инструмента: график над журналами — подокно внутри главного окна.

Просьба владельца счёта 22.12.2026, миниплан — `.docs/plans/instrument-desk-docks-and-tabs.md`.
Окно живёт **только внутри** главного: под панелями и плашками стоит область
(`DeskArea`), в ней подокно `InstrumentDesk`. При запуске оно во всю область,
его можно уменьшить и двигать, но не за край. Свёрнутое окно становится кнопкой
в полосе под областью; крестика нет, а закрытие любым другим путём тоже
сворачивает — график и журналы не уничтожаются никогда.

Разделитель остаётся родителем графика: «Развернуть график» ищет соседа именно
в нём (`ChartPanel._splitter`).

Почему у подокна своя прослойка стиля
-------------------------------------
Развёрнутое подокно Qt прячет шапку и переносит её кнопки в угол строки меню,
а заголовок дописывает к заголовку главного окна. Здесь шапка несёт инструмент
и «РОБОТ ОСТАНОВЛЕН» — терять её нельзя. Подсказка стиля
`SH_Workspace_FillSpaceOnMaximize` оставляет шапку на месте (`_KeepTitle`).

Там же — цвет шапки. Fusion заливает шапку активного подокна цветом выделения
и пишет по нему белым. В тёмной теме выделение — коралловый акцент, белое по нему
не читается (2,4:1). Шапка тёмной темы — тёмный коралл макета F-003
(`ui.theme.DARK_TITLE_BAR`): владелец 25.12.2026 выбрал его явно, вместо цвета
панелей (решение 0075 п. 7; прежний затемнённый янтарь он назвал «поносно-
коричневым» 22.12.2026). В светлой теме шапка — цвет панелей и кнопок (`Button`),
затемнённый, пока белое по нему не читается. Выделение в журналах не трогается.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QRect, Qt, QTimer, Signal
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QIcon,
    QMoveEvent,
    QPainter,
    QPalette,
    QPixmap,
    QResizeEvent,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QMdiArea,
    QMdiSubWindow,
    QProxyStyle,
    QPushButton,
    QSplitter,
    QStyle,
    QStyleHintReturn,
    QStyleOption,
    QStyleOptionComplex,
    QVBoxLayout,
    QWidget,
)

from ui.models import RobotState
from ui.theme import DARK_TITLE_BAR, contrast, is_dark

__all__ = [
    "DESK_TITLE",
    "DeskArea",
    "InstrumentDesk",
    "desk_label",
    "desk_title",
    "fit_inside",
    "title_background",
    "title_bar_colour",
]

DESK_TITLE = "График и журналы"
STRIP_NOTE = "Свёрнуто:"
#: Наименьший контраст белого заголовка на шапке — WCAG AA для обычного текста.
TITLE_CONTRAST = 4.5
UNFOLD_HINT = (
    "Развернуть окно графика и журналов. Пока оно свёрнуто, робот работает "
    "как обычно, а свечи и сделки продолжают приходить."
)

#: Шапка подокна: заголовок, «свернуть» и «развернуть/вернуть размер».
#: Крестика нет: закрывать это окно незачем, его сворачивают.
_FLAGS = (
    Qt.WindowType.SubWindow
    | Qt.WindowType.CustomizeWindowHint
    | Qt.WindowType.WindowTitleHint
    | Qt.WindowType.WindowMinimizeButtonHint
    | Qt.WindowType.WindowMaximizeButtonHint
)


def desk_title(state: RobotState) -> str:
    """Заголовок окна инструмента: инструмент и что с роботом.

    Остановка — заглавными, как и боевой режим в заголовке главного окна:
    окно могут уменьшить так, что плашки над ним окажутся вне взгляда.
    """
    parts = [DESK_TITLE, state.instrument]
    parts.append("РОБОТ ОСТАНОВЛЕН" if state.halted else f"режим «{state.mode.label}»")
    if not state.simulation:
        parts.append("БОЕВОЙ РЕЖИМ")
    return " — ".join(parts)


def desk_label(state: RobotState) -> str:
    """Подпись кнопки свёрнутого окна: инструмент и таймфрейм, как в панели."""
    if state.instrument in ("", "—"):
        return DESK_TITLE
    return f"{state.instrument} · {state.timeframe}" if state.timeframe else state.instrument


def fit_inside(rect: QRect, area: QRect) -> QRect:
    """Прямоугольник, сдвинутый и при нужде ужатый так, чтобы целиком лечь в `area`."""
    width = min(rect.width(), area.width())
    height = min(rect.height(), area.height())
    left = min(max(rect.left(), area.left()), area.left() + area.width() - width)
    top = min(max(rect.top(), area.top()), area.top() + area.height() - height)
    return QRect(left, top, width, height)


def title_bar_colour(palette: QPalette) -> QColor:
    """Цвет шапки подокна: тёмный коралл в тёмной теме, цвет панелей в светлой.

    Не цвет выделения — см. докстринг модуля.
    """
    if is_dark(palette):
        return title_background(QColor(DARK_TITLE_BAR))
    return title_background(palette.color(QPalette.ColorRole.Button))


def title_background(highlight: QColor) -> QColor:
    """Цвет шапки, на котором белый заголовок читается: данный цвет, при нужде темнее.

    Сверяется с осветлённым краем: Fusion льёт шапку градиентом от цвета,
    светлее выделения на пятую часть.
    """
    colour = QColor(highlight)
    while contrast("#ffffff", colour.lighter(120).name()) < TITLE_CONTRAST:
        colour = colour.darker(115)
    return colour


class _KeepTitle(QProxyStyle):
    """Стиль подокна: шапка видна и в развёрнутом виде (шапка модуля)."""

    def styleHint(  # имя метода задано Qt
        self,
        hint: QStyle.StyleHint,
        option: QStyleOption | None = None,
        widget: QWidget | None = None,
        return_data: QStyleHintReturn | None = None,
    ) -> int:
        """Развёрнутое подокно оставляет свою шапку, остальное — как у базового стиля."""
        if hint == QStyle.StyleHint.SH_Workspace_FillSpaceOnMaximize:
            return 1
        return super().styleHint(hint, option, widget, return_data)

    def drawComplexControl(  # имя метода задано Qt
        self,
        control: QStyle.ComplexControl,
        option: QStyleOptionComplex,
        painter: QPainter,
        widget: QWidget | None = None,
    ) -> None:
        """Шапка — своим цветом (`title_bar_colour`), прочее как у базы."""
        if control == QStyle.ComplexControl.CC_TitleBar:
            palette = QPalette(option.palette)
            palette.setColor(QPalette.ColorRole.Highlight, title_bar_colour(palette))
            option.palette = palette
        super().drawComplexControl(control, option, painter, widget)


class InstrumentDesk(QMdiSubWindow):
    """Подокно «График и журналы»: свернуть в кнопку, уменьшить, вернуть."""

    #: `True` — окно свернули в кнопку, `False` — развернули обратно.
    folded = Signal(bool)

    def __init__(self, chart: QWidget, journals: QWidget) -> None:
        super().__init__()
        self.setObjectName("instrument_desk")
        # Базовый стиль — тот, что у программы сейчас (Fusion в тёмной теме),
        # а не системный по умолчанию, который подставил бы пустой QProxyStyle.
        # По имени, а не готовым объектом, и с родителем-подокном: тогда базу
        # и прослойку удаляет Qt вместе с подокном. Объект стиля, отданный
        # из Python, сборщик мусора удалял бы из-под живого окна — падение
        # процесса на прогоне проверок 22.12.2026.
        self._style = _KeepTitle(QApplication.style().name())
        self._style.setParent(self)
        self.setStyle(self._style)
        self.splitter = QSplitter(Qt.Orientation.Vertical)
        self.splitter.addWidget(chart)
        self.splitter.addWidget(journals)
        self.splitter.setStretchFactor(0, 3)
        self.splitter.setStretchFactor(1, 2)
        self.splitter.setSizes([540, 320])
        self.setWidget(self.splitter)
        self.setWindowTitle(DESK_TITLE)
        #: Свёрнуто ли окно в кнопку и было ли оно развёрнуто до этого.
        self.is_folded = False
        self.back_maximized = True
        #: Последнее место окна в обычном (не развёрнутом) виде. `None` —
        #: такого вида ещё не было. Qt своё не отдаёт, поэтому оно своё.
        self.normal_place: QRect | None = None
        self._fitting = False
        #: Отложенная подгонка после разворота. Таймер — ребёнок подокна:
        #: удалено подокно — не сработает и таймер.
        self._fit_later = QTimer(self)
        self._fit_later.setSingleShot(True)
        self._fit_later.setInterval(0)
        self._fit_later.timeout.connect(self.keep_inside)
        self.windowStateChanged.connect(self._on_state)

    def dress(self) -> None:
        """Шапка без крестика и без значка. Зовётся после `QMdiArea.addSubWindow`.

        Раньше нельзя: `addSubWindow` ставит подокну флаги по умолчанию
        поверх заданных, и крестик возвращается.
        """
        self.setWindowFlags(_FLAGS)
        blank = QPixmap(16, 16)
        blank.fill(Qt.GlobalColor.transparent)
        self.setWindowIcon(QIcon(blank))

    def show_state(self, state: RobotState) -> None:
        """Заголовок по снимку состояния — `desk_title`."""
        self.setWindowTitle(desk_title(state))

    def fold(self) -> None:
        """Свернуть в кнопку — тем же путём, что и «свернуть» в шапке."""
        if not self.is_folded:
            self.showMinimized()

    def unfold(self) -> None:
        """Вернуть окно в тот вид и на то место, где его свернули.

        Место ставится своё, а не то, что вернёт Qt: в момент разворота
        полоса со свёрнутой кнопкой ещё занимает низ области, и Qt ужал бы
        окно под неё — а через миг полоса уходит.
        """
        self._fitting = True
        try:
            if self.back_maximized:
                self.showMaximized()
            else:
                self.showNormal()
                if self.normal_place is not None:
                    self.setGeometry(self.normal_place)
            self.show()
        finally:
            self._fitting = False
        self._fit_later.start()
        area = self.mdiArea()
        if area is not None:
            area.setActiveSubWindow(self)

    def place(self, normal: QRect | None, maximized: bool) -> None:
        """Поставить окно: обычное место и развёрнуто ли оно. Свёрнутое — разворачивается."""
        self.showNormal()
        if normal is not None:
            self.setGeometry(normal)
            self.normal_place = QRect(normal)
        self.back_maximized = maximized
        self.unfold()

    def setVisible(self, visible: bool) -> None:  # имя метода задано Qt
        """Свёрнутое окно не показывается, кто бы ни просил.

        «Свернуть» в шапке — это `showMinimized()`, а он после смены
        состояния сам зовёт показ: без этой строки вместо кнопки внизу
        в области оставалась бы куцая шапка свёрнутого окна Qt.
        """
        if visible and self.is_folded:
            return
        super().setVisible(visible)

    def closeEvent(self, event: QCloseEvent) -> None:  # имя метода задано Qt
        """Закрытие сворачивает: график и журналы не уничтожаются никогда."""
        event.ignore()
        self.fold()

    def _on_state(self, old: Qt.WindowState, new: Qt.WindowState) -> None:
        """Свернули — спрятать подокно и отдать кнопку; развернули — снять её."""
        minimized = bool(new & Qt.WindowState.WindowMinimized)
        if minimized and not self.is_folded:
            self.back_maximized = bool(old & Qt.WindowState.WindowMaximized)
            self.is_folded = True
            self.hide()
            self.folded.emit(True)
        elif not minimized and self.is_folded:
            self.is_folded = False
            self.folded.emit(False)

    def showEvent(self, event: QShowEvent) -> None:  # имя метода задано Qt
        """Показ: записанное место ложится в уже отмеренную область."""
        super().showEvent(event)
        self.keep_inside()

    def moveEvent(self, event: QMoveEvent) -> None:  # имя метода задано Qt
        """Окно потянули к краю — оно останавливается на краю и запоминает место."""
        super().moveEvent(event)
        self._fit(remember=True)

    def resizeEvent(self, event: QResizeEvent) -> None:  # имя метода задано Qt
        """Окно растянули — не дальше края области; размер запоминается."""
        super().resizeEvent(event)
        self._fit(remember=True)

    def keep_inside(self) -> None:
        """Область изменилась — окно на своём месте, ужатое до области, если надо.

        Место при этом **не** запоминается: область меняется и мимоходом
        (появилась плашка, окно ещё раскладывается при запуске), и ужатое
        под такой миг место осталось бы навсегда.
        """
        self._fit(remember=False)

    def _fit(self, *, remember: bool) -> None:
        """Обычное окно — целиком внутри области.

        Пока окно не на экране, область ещё без размера: ужимать по ней
        значило бы испортить место, прочитанное из раскладки.
        """
        if self._fitting or not self.isVisible() or self.windowState() & (
            Qt.WindowState.WindowMinimized | Qt.WindowState.WindowMaximized
        ):
            return
        parent = self.parentWidget()
        if parent is None:
            return
        wanted = self.geometry() if remember or self.normal_place is None else self.normal_place
        fitted = fit_inside(wanted, parent.rect())
        if fitted != self.geometry():
            self._fitting = True
            try:
                self.setGeometry(fitted)
            finally:
                self._fitting = False
        if remember:
            self.normal_place = QRect(fitted)


class _Area(QMdiArea):
    """Область окон: при её изменении обычное окно остаётся целиком внутри.

    Фон — цвет панелей из палитры (`AlternateBase`), а не серый Qt по умолчанию:
    в тёмной теме свёрнутое окно оставляло на полэкрана светло-серый
    прямоугольник (снимок 22.12.2026). Цвет самого окна не взят нарочно:
    с ним не видно, где кончается область, в которой двигается окно графика.
    """

    def __init__(self) -> None:
        super().__init__()
        self.setBackground(self.palette().alternateBase())

    def changeEvent(self, event: QEvent) -> None:  # имя метода задано Qt
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange:
            self.setBackground(self.palette().alternateBase())

    def resizeEvent(self, event: QResizeEvent) -> None:  # имя метода задано Qt
        super().resizeEvent(event)
        for window in self.subWindowList():
            if isinstance(window, InstrumentDesk):
                window.keep_inside()


class DeskArea(QWidget):
    """Место окна инструмента под панелями: область окон и полоса свёрнутых."""

    def __init__(self, chart: QWidget, journals: QWidget) -> None:
        super().__init__()
        self.mdi = _Area()
        self.desk = InstrumentDesk(chart, journals)
        self.mdi.addSubWindow(self.desk)
        self.desk.dress()
        self.unfold_button = QPushButton(DESK_TITLE)
        self.unfold_button.setToolTip(UNFOLD_HINT)
        self.unfold_button.clicked.connect(self.desk.unfold)
        self.strip = QWidget()
        strip = QHBoxLayout(self.strip)
        strip.setContentsMargins(0, 0, 0, 0)
        strip.addWidget(QLabel(STRIP_NOTE))
        strip.addWidget(self.unfold_button)
        strip.addStretch(1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.mdi, 1)
        layout.addWidget(self.strip)
        self.strip.hide()
        self.desk.folded.connect(self._show_strip)
        self.desk.place(None, maximized=True)

    def _show_strip(self, folded: bool) -> None:
        self.strip.setVisible(folded)

    def show_state(self, state: RobotState) -> None:
        """Заголовок окна и подпись его кнопки — по снимку состояния."""
        self.desk.show_state(state)
        self.unfold_button.setText(desk_label(state))
