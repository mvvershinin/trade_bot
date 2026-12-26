"""Окно инструмента: график над журналами — подокно внутри главного окна.

Просьба владельца счёта 22.12.2026, миниплан — `.docs/plans/instrument-desk-docks-and-tabs.md`.
Окно живёт **только внутри** главного: под панелями и плашками стоит область
(`DeskArea`), в ней подокно `InstrumentDesk`. При запуске оно во всю область,
его можно уменьшить и двигать, но не за край. Свёрнутое окно становится кнопкой
в полосе под областью; крестика нет, а закрытие любым другим путём тоже
сворачивает — график и журналы не уничтожаются никогда.

Разделитель остаётся родителем графика: «Развернуть график» ищет соседа именно
в нём (`ChartPanel._splitter`).

В той же области — второе подокно, «Что на графике» (`LegendWindow`): легенда
меток по кнопке в общей верхней панели (просьба владельца счёта 25.12.2026).
Одно на программу, с крестиком, всегда поверх окна инструмента.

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

from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QHideEvent,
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
    QFrame,
    QHBoxLayout,
    QLabel,
    QMdiArea,
    QMdiSubWindow,
    QProxyStyle,
    QPushButton,
    QScrollArea,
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

if TYPE_CHECKING:
    from ui.chart_panel import LegendPanel

__all__ = [
    "DESK_TITLE",
    "LEGEND_TITLE",
    "DeskArea",
    "InstrumentDesk",
    "LegendWindow",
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
LEGEND_TITLE = "Что на графике"
#: Отступ окна легенды от края области при первом показе, в точках.
LEGEND_GAP = 8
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
#: Шапка окна легенды: заголовок и крестик. Крестик Qt рисует по признаку
#: системного меню, без него кнопки закрытия в шапке нет.
_LEGEND_FLAGS = (
    Qt.WindowType.SubWindow
    | Qt.WindowType.CustomizeWindowHint
    | Qt.WindowType.WindowTitleHint
    | Qt.WindowType.WindowSystemMenuHint
    | Qt.WindowType.WindowCloseButtonHint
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


def _keep_title(window: QMdiSubWindow) -> None:
    """Подокну — прослойка стиля `_KeepTitle` поверх нынешнего стиля программы.

    Базовый стиль — тот, что у программы сейчас (Fusion в тёмной теме),
    а не системный по умолчанию, который подставил бы пустой QProxyStyle.
    По имени, а не готовым объектом, и с родителем-подокном: тогда базу
    и прослойку удаляет Qt вместе с подокном. Объект стиля, отданный
    из Python, сборщик мусора удалял бы из-под живого окна — падение
    процесса на прогоне проверок 22.12.2026.
    """
    style = _KeepTitle(QApplication.style().name())
    style.setParent(window)
    window.setStyle(style)


def _hide_icon(window: QMdiSubWindow) -> None:
    """Пустой значок вместо значка программы в левом углу шапки."""
    blank = QPixmap(16, 16)
    blank.fill(Qt.GlobalColor.transparent)
    window.setWindowIcon(QIcon(blank))


class InstrumentDesk(QMdiSubWindow):
    """Подокно «График и журналы»: свернуть в кнопку, уменьшить, вернуть."""

    #: `True` — окно свернули в кнопку, `False` — развернули обратно.
    folded = Signal(bool)

    def __init__(self, chart: QWidget, journals: QWidget) -> None:
        super().__init__()
        self.setObjectName("instrument_desk")
        _keep_title(self)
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
        _hide_icon(self)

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


class LegendWindow(QMdiSubWindow):
    """Подокно «Что на графике»: легенда меток, одно на программу.

    Двигается мышью только внутри области, закрывается крестиком. Закрытие
    прячет, а не удаляет: саму легенду строит и держит в согласии с галочками
    окно графика (`ChartPanel.legend`), и следующее нажатие кнопки показывает
    её же. Поверх окна инструмента — всегда (`DeskArea.eventFilter`): иначе
    первый же щелчок по графику прятал бы легенду под развёрнутое окно,
    и это выглядело бы как пропавшая легенда.

    Размер — по содержимому: при каждом открытии и при каждой пересборке
    легенды (сняли галочку «Прогноз» — строк меньше). Не влезает в область —
    ужимается до неё, остальное уходит под полосу прокрутки. Первый раз окно
    встаёт в правый верхний угол области, под кнопку, которая его открыла;
    дальше — туда, где его оставили. Между запусками место не помнится.
    """

    #: `True` — окно показали, `False` — закрыли. Кнопка в панели идёт следом.
    shown = Signal(bool)

    def __init__(self, legend: LegendPanel) -> None:
        super().__init__()
        self.setObjectName("legend_window")
        _keep_title(self)
        self._legend = legend
        self.pane = QScrollArea()
        self.pane.setWidget(legend)
        self.pane.setWidgetResizable(True)
        self.pane.setFrameShape(QFrame.Shape.NoFrame)
        self.pane.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setWidget(self.pane)
        self.setWindowTitle(LEGEND_TITLE)
        #: Окно уже ставили в угол: дальше оно открывается там, где оставили.
        self._placed = False
        self._fitting = False
        legend.rebuilt.connect(self.fit_to_content)

    def dress(self) -> None:
        """Шапка с крестиком, без «свернуть» и «развернуть». После `addSubWindow`."""
        self.setWindowFlags(_LEGEND_FLAGS)
        _hide_icon(self)

    def set_open(self, wanted: bool) -> None:
        """Кнопка в панели: нажата — окно на экране, отжата — закрыто."""
        if not wanted:
            self.close()
            return
        self.show()
        self.fit_to_content()
        parent = self.parentWidget()
        if not self._placed and parent is not None and not parent.rect().isEmpty():
            self._placed = True
            self.move(QPoint(parent.width() - self.width() - LEGEND_GAP, LEGEND_GAP))
        self.raise_()
        area = self.mdiArea()
        if area is not None:
            area.setActiveSubWindow(self)

    def fit_to_content(self) -> None:
        """Ширина — по шрифту легенды, высота — её строки при этой ширине."""
        if not self.isVisible():
            return
        width = self._legend.preferred_width()
        wanted = self._legend.heightForWidth(width)
        height = wanted if wanted > 0 else self._legend.sizeHint().height()
        # Шапка и рамка — разница между подокном и его содержимым: свои
        # размеры Qt не отдаёт, а у разных стилей и масштабов они разные.
        chrome = self.size() - self.pane.size()
        self.resize(QSize(width, height) + chrome)
        self.keep_inside()

    def closeEvent(self, event: QCloseEvent) -> None:  # имя метода задано Qt
        """Крестик прячет окно.

        Не обычным закрытием подокна: Qt закрывает заодно и содержимое,
        и при следующем открытии окно оказалось бы пустой рамкой.
        """
        event.ignore()
        self.hide()

    def showEvent(self, event: QShowEvent) -> None:  # имя метода задано Qt
        """Показали — кнопка нажата. Развернули всю программу — не в счёт."""
        super().showEvent(event)
        if not event.spontaneous():
            self.shown.emit(True)

    def hideEvent(self, event: QHideEvent) -> None:  # имя метода задано Qt
        """Спрятали — кнопка отжимается. Свернули всю программу — не в счёт."""
        super().hideEvent(event)
        if not event.spontaneous():
            self.shown.emit(False)

    def moveEvent(self, event: QMoveEvent) -> None:  # имя метода задано Qt
        """Окно потянули к краю — оно останавливается на краю."""
        super().moveEvent(event)
        self.keep_inside()

    def resizeEvent(self, event: QResizeEvent) -> None:  # имя метода задано Qt
        """Окно растянули — не дальше края области."""
        super().resizeEvent(event)
        self.keep_inside()

    def keep_inside(self) -> None:
        """Окно целиком внутри области; область меньше окна — окно ужимается."""
        parent = self.parentWidget()
        if self._fitting or not self.isVisible() or parent is None or parent.rect().isEmpty():
            return
        fitted = fit_inside(self.geometry(), parent.rect())
        if fitted != self.geometry():
            self._fitting = True
            try:
                self.setGeometry(fitted)
            finally:
                self._fitting = False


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
        # Щелчок по легенде, пока окно инструмента развёрнуто, по умолчанию
        # развернул бы и легенду во всю область.
        self.setOption(QMdiArea.AreaOption.DontMaximizeSubWindowOnActivation, True)

    def changeEvent(self, event: QEvent) -> None:  # имя метода задано Qt
        super().changeEvent(event)
        if event.type() == QEvent.Type.PaletteChange:
            self.setBackground(self.palette().alternateBase())

    def resizeEvent(self, event: QResizeEvent) -> None:  # имя метода задано Qt
        super().resizeEvent(event)
        for window in self.subWindowList():
            if isinstance(window, InstrumentDesk | LegendWindow):
                window.keep_inside()


class DeskArea(QWidget):
    """Место окна инструмента под панелями: область окон и полоса свёрнутых.

    В той же области — окно легенды (`legend_window`), закрытое при запуске.
    """

    def __init__(self, chart: QWidget, journals: QWidget, legend: LegendPanel) -> None:
        super().__init__()
        self.mdi = _Area()
        self.desk = InstrumentDesk(chart, journals)
        self.mdi.addSubWindow(self.desk)
        self.desk.dress()
        self.legend_window = LegendWindow(legend)
        self.mdi.addSubWindow(self.legend_window)
        self.legend_window.dress()
        self.legend_window.hide()
        self.legend_window.shown.connect(self._legend_shown)
        self.desk.installEventFilter(self)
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

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # имя метода задано Qt
        """Окно инструмента подняли — легенда снова над ним.

        Qt поднимает окно инструмента при щелчке по нему, при развороте
        из кнопки и при возврате размера. Признак «поверх остальных»
        внутри области Qt не соблюдает (проверено 25.12.2026), поэтому
        легенда поднимается следом сама.
        """
        if (
            watched is self.desk
            and event.type() == QEvent.Type.ZOrderChange
            and self.legend_window.isVisible()
        ):
            self.legend_window.raise_()
        return super().eventFilter(watched, event)

    def _legend_shown(self, shown: bool) -> None:
        """Легенду закрыли — активным снова окно инструмента, клавиши идут графику."""
        if not shown and self.isVisible() and self.desk.isVisible():
            self.mdi.setActiveSubWindow(self.desk)

    def show_state(self, state: RobotState) -> None:
        """Заголовок окна и подпись его кнопки — по снимку состояния."""
        self.desk.show_state(state)
        self.unfold_button.setText(desk_label(state))
