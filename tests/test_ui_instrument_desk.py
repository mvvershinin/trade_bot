"""Окно инструмента внутри главного: свернуть в кнопку, уменьшить, раскладка.

Миниплан — `.docs/plans/instrument-desk-docks-and-tabs.md`, часть 1, пункты
«что ломается» 1–7 и 14. Файл раскладки у каждой проверки свой, в `tmp_path`:
настоящая папка данных владельца здесь не читается и не пишется.
"""

from __future__ import annotations

import base64
import json
import logging
from datetime import datetime, timedelta

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QRect, Qt
from PySide6.QtTest import QTest

from market import redact
from ui import window_layout
from ui.formatting import MSK
from ui.instrument_desk import TITLE_CONTRAST, desk_label, desk_title, title_bar_colour
from ui.main_window import MainWindow
from ui.models import Candle, ChartData, Mode, RobotState, Side, TradeRow
from ui.theme import contrast

DAY = datetime(2026, 6, 19, 10, 0, tzinfo=MSK)
STEP = timedelta(minutes=5)
#: Обычное место окна в проверках: заметно меньше области, не у края.
PLACE = QRect(60, 30, 700, 300)


def _candle(index: int) -> Candle:
    price = 100.0 + index
    return Candle(DAY + STEP * index, price, price + 1, price - 1, price + 0.5)


def _trade() -> TradeRow:
    return TradeRow(DAY, DAY + STEP * 3, Side.LONG, 1, 100.0, 103.0, "тейк", 300.0, 3.0, 17.0, "1")


def _state(*, halted: str = "", simulation: bool = True) -> RobotState:
    return RobotState(
        instrument="MXU6", timeframe="5 минут", mode=Mode.REVERSE,
        halted=halted, simulation=simulation,
    )


def _settle(qapp) -> None:
    """Догасить очередь Qt вместе с отложенными удалениями — как `helpers.settle_qt`."""
    qapp.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()


def _open(qapp, layout=None) -> MainWindow:
    """Окно как при запуске; `layout` — файл раскладки в папке данных."""
    win = MainWindow(sanitize=redact)
    win.resize(1280, 860)
    if layout is not None:
        assert layout.name == window_layout.FILE_NAME
        win.restore_layout(layout.parent)
    win.show()
    _settle(qapp)
    return win


def _shut(win: MainWindow, qapp) -> None:
    """Закрыть и удалить окно; часы окна — его дочерний таймер, уходят вместе с ним."""
    win.apply_state(RobotState())
    win.close()
    win.deleteLater()
    _settle(qapp)


def _area(win: MainWindow) -> QRect:
    return win.desk_area.mdi.viewport().rect()


def _set_normal(win: MainWindow, qapp, place: QRect) -> None:
    win.desk.showNormal()
    win.desk.setGeometry(place)
    _settle(qapp)


@pytest.fixture()
def window(qapp):
    win = _open(qapp)
    yield win
    _shut(win, qapp)


# ================================================== вид при запуске


def test_at_start_the_desk_fills_the_area_and_keeps_its_title_bar(window) -> None:
    """Во всю область, как до окон, и шапка с инструментом и «свернуть» на месте.

    Qt у развёрнутого подокна прячет шапку и уносит её кнопки в угол строки
    меню. Тогда содержимое начинается с верха подокна, а в углу меню
    появляется чужой виджет.
    """
    desk = window.desk
    assert desk.isMaximized() and not desk.is_folded
    assert desk.geometry() == _area(window), "окно не во всю область"
    assert desk.widget().geometry().top() > 0, "у развёрнутого окна нет шапки"
    assert window.menuBar().cornerWidget(Qt.Corner.TopRightCorner) is None, (
        "кнопки окна уехали в строку меню"
    )
    assert desk.windowFlags() & Qt.WindowType.WindowMinimizeButtonHint


# ================================================== 1. свёрнутое окно получает данные


def test_a_folded_desk_keeps_taking_candles_and_trades(window, qapp) -> None:
    """Пока окно свёрнуто в кнопку, свеча и сделка из порта доходят до графика и журнала."""
    port = window.port
    port.chart_replaced.emit(ChartData(candles=tuple(_candle(index) for index in range(30))))
    port.trades_replaced.emit((_trade(),), None)
    rows = window.journals.trades_model.rowCount()

    window.desk.fold()
    _settle(qapp)
    assert window.desk.is_folded and not window.desk.isVisible()
    fresh = _candle(30)
    port.candle_appended.emit(fresh)
    port.trade_appended.emit(_trade())

    window.desk_area.unfold_button.click()
    _settle(qapp)
    assert window.desk.isVisible()
    moment = window.chart.info_bar.moment.text()
    assert fresh.opens_at.strftime("%H:%M") in moment, (
        f"свеча, пришедшая в свёрнутое окно, на график не попала: «{moment}»"
    )
    assert window.journals.trades_model.rowCount() == rows + 1, (
        "сделка, пришедшая в свёрнутое окно, в журнал не попала"
    )


# ================================================== свернуть в кнопку и вернуть


@pytest.mark.parametrize("maximized", [True, False], ids=["from_full_area", "from_smaller"])
def test_fold_leaves_a_button_and_the_button_brings_the_same_view_back(
    window, qapp, maximized
) -> None:
    if not maximized:
        _set_normal(window, qapp, PLACE)
    strip = window.desk_area.strip
    assert not strip.isVisible(), "полоса свёрнутых видна без свёрнутого окна"

    window.desk.showMinimized()  # кнопка «свернуть» в шапке зовёт именно это
    _settle(qapp)
    assert not window.desk.isVisible(), "свёрнутое окно осталось в области"
    assert strip.isVisible(), "у свёрнутого окна нет кнопки"

    window.desk_area.unfold_button.click()
    _settle(qapp)
    assert window.desk.isVisible() and not strip.isVisible()
    assert window.desk.isMaximized() is maximized
    if not maximized:
        assert window.desk.geometry() == PLACE, "окно вернулось не на своё место"


# ================================================== 5. закрытие не уничтожает


def test_closing_the_desk_folds_it_and_keeps_the_chart_and_the_journals(window, qapp) -> None:
    """Крестика нет, а закрытие другим путём сворачивает: виджеты те же самые."""
    desk, chart, journals = window.desk, window.chart, window.journals
    assert not desk.windowFlags() & Qt.WindowType.WindowCloseButtonHint, "в шапке есть крестик"
    desk.close()
    _settle(qapp)
    assert desk.is_folded and window.desk_area.strip.isVisible()
    window.desk_area.unfold_button.click()
    _settle(qapp)
    assert desk in window.desk_area.mdi.subWindowList()
    assert chart.parentWidget() is desk.splitter and journals.parentWidget() is desk.splitter
    assert chart.isVisible() and journals.isVisible()


# ================================================== 2. место за краем области


def test_a_smaller_window_cannot_be_dragged_out_of_the_area(window, qapp) -> None:
    _set_normal(window, qapp, PLACE)
    window.desk.move(5000, 5000)
    _settle(qapp)
    area = _area(window)
    assert area.contains(window.desk.geometry()), (window.desk.geometry(), area)
    assert window.desk.geometry().bottomRight() == area.bottomRight()


def test_a_passing_squeeze_of_the_area_does_not_shrink_the_window_for_good(window, qapp) -> None:
    """Область сжалась на время (окно уменьшили, выросла плашка) — и вернулась.

    Окно ужимается под сжатую область, а потом встаёт на своё место
    прежнего размера: иначе одна большая плашка при запуске навсегда
    уменьшала бы окно графика.
    """
    window.resize(1280, 1200)
    _settle(qapp)
    low = QRect(60, 400, 700, 600)
    _set_normal(window, qapp, low)
    assert window.desk.geometry() == low, "место не встало — проверять нечего"
    window.resize(1280, 860)
    _settle(qapp)
    assert _area(window).contains(window.desk.geometry())
    assert window.desk.geometry() != low, "область не сжалась — проверять нечего"
    window.resize(1280, 1200)
    _settle(qapp)
    assert window.desk.geometry() == low, "окно не вернулось на место после сжатия области"


def _saved_with(path, desk: dict[str, object], qapp) -> None:
    """Файл раскладки с настоящей геометрией главного окна и заданным местом подокна."""
    first = _open(qapp, path)
    _shut(first, qapp)
    body = json.loads(path.read_text(encoding="utf-8"))
    body["desk"] = desk
    path.write_text(json.dumps(body), encoding="utf-8")


@pytest.mark.parametrize(
    "corners",
    [[3000, 2000, 700, 300], [10, 10, 5000, 3000]],
    ids=["beyond_the_edge", "larger_than_the_area"],
)
def test_a_saved_place_beyond_the_area_lands_inside_it(qapp, tmp_path, corners) -> None:
    """Место записано на большом экране — на меньшем окно целиком в области."""
    path = tmp_path / window_layout.FILE_NAME
    _saved_with(path, {"maximized": False, "normal": corners}, qapp)
    win = _open(qapp, path)
    try:
        area = _area(win)
        place = win.desk.geometry()
        assert not win.desk.isMaximized(), "записанное место не прочитано"
        assert area.contains(place), f"окно {place} вышло за область {area}"
        assert place.width() == min(corners[2], area.width())
    finally:
        _shut(win, qapp)


# ================================================== 3. битый или чужой файл


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


@pytest.mark.parametrize(
    "body",
    [
        "{не json",
        "[1, 2, 3]",
        json.dumps({"geometry": "!!!", "desk": {"maximized": False}}),
        json.dumps({"geometry": _b64(b"x" * 40), "desk": {"maximized": False}}),
        json.dumps({"geometry": _b64(b"x"), "desk": {"maximized": "да"}}),
        json.dumps({"geometry": _b64(b"x"), "desk": {"maximized": False, "normal": [1, 2]}}),
    ],
    ids=["not_json", "not_an_object", "not_base64", "foreign_geometry", "bad_flag", "bad_place"],
)
def test_a_broken_layout_file_opens_the_default_layout_and_says_so_in_the_log(
    qapp, tmp_path, caplog, body
) -> None:
    path = tmp_path / window_layout.FILE_NAME
    path.write_text(body, encoding="utf-8")
    caplog.set_level(logging.WARNING, logger=window_layout.__name__)
    win = _open(qapp, path)
    try:
        assert win.isVisible(), "окно не открылось"
        assert win.desk.isMaximized() and win.desk.isVisible(), (
            "при негодном файле окно графика не во всю область"
        )
        said = [r.getMessage() for r in caplog.records if r.name == window_layout.__name__]
        assert any(str(path) in line for line in said), (
            f"негодный файл раскладки не назван в техническом логе: {said}"
        )
    finally:
        _shut(win, qapp)


def test_a_missing_layout_file_is_a_first_start_not_a_trouble(qapp, tmp_path, caplog) -> None:
    """Файла ещё нет — обычный первый запуск: в логе ни слова."""
    caplog.set_level(logging.WARNING, logger=window_layout.__name__)
    win = _open(qapp, tmp_path / window_layout.FILE_NAME)
    try:
        assert win.desk.isMaximized() and win.desk.isVisible()
        assert not [r for r in caplog.records if r.name == window_layout.__name__]
    finally:
        _shut(win, qapp)


# ================================================== 4. свёрнутое перед выходом — открыто


@pytest.mark.parametrize("full", [True, False], ids=["from_full_area", "from_smaller"])
def test_a_desk_folded_before_exit_is_open_at_the_next_start(qapp, tmp_path, full) -> None:
    """Перед выходом окно свернули — при запуске оно открыто в том виде, в каком свернули.

    Случай: человек свернул график, развёрнутый во всю область, вышел — а назавтра
    график открылся маленьким окном. Qt при сворачивании снимает признак
    «во всю область», поэтому записывается `back_maximized`, а не `isMaximized()`.
    Уменьшенное окно проверяет ещё и то, что раскладка прочитана, а не взято умолчание.
    """
    path = tmp_path / window_layout.FILE_NAME
    first = _open(qapp, path)
    _set_normal(first, qapp, PLACE)
    if full:
        first.desk.showMaximized()
        _settle(qapp)
    first.desk.fold()
    _settle(qapp)
    assert first.desk.is_folded
    _shut(first, qapp)

    second = _open(qapp, path)
    try:
        assert not second.desk.is_folded and second.desk.isVisible(), (
            "окно, свёрнутое перед выходом, при запуске свёрнуто"
        )
        assert second.desk.isMaximized() is full, "вид окна прошлого запуска не восстановлен"
        if not full:
            assert second.desk.geometry() == PLACE
        assert not second.desk_area.strip.isVisible()
    finally:
        _shut(second, qapp)


def test_an_accepted_exit_writes_the_place_of_the_desk(qapp, tmp_path) -> None:
    path = tmp_path / window_layout.FILE_NAME
    win = _open(qapp, path)
    _set_normal(win, qapp, PLACE)
    _shut(win, qapp)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["desk"] == {
        "maximized": False,
        "normal": [PLACE.x(), PLACE.y(), PLACE.width(), PLACE.height()],
    }


# ================================================== меню «Вид»


def test_the_view_menu_folds_and_unfolds_and_follows_the_desk(window, qapp) -> None:
    action = window.desk_action
    assert action in window.view_menu.actions() and action.isChecked()
    window.desk.showMinimized()
    _settle(qapp)
    assert not action.isChecked(), "флажок не заметил свёрнутое окно"
    action.trigger()
    _settle(qapp)
    assert window.desk.isVisible() and not window.desk.is_folded, "флажок не развернул окно"
    action.trigger()
    _settle(qapp)
    assert window.desk.is_folded, "флажок не свернул окно"


def test_the_legend_button_opens_the_legend_again_after_its_cross(window, qapp) -> None:
    """«Что на графике» открывает легенду; закрыли крестиком — кнопка открывает снова.

    Сломается — легенду не открыть до перезапуска: кнопка осталась нажатой
    и следующим нажатием «закрывает» уже закрытое окно, или окно открывается
    пустой рамкой (Qt, закрывая подокно, закрывает и его содержимое).
    Окно — внутри области, а не за её краем (владелец счёта 22.12.2026).
    """
    button = window.status_panel.legend_button
    legend = window.desk_area.legend_window
    assert not legend.isVisible(), "легенда открыта при запуске"

    button.click()
    _settle(qapp)
    assert legend.isVisible() and window.chart.legend.isVisible(), "кнопка не открыла легенду"
    assert _area(window).contains(legend.geometry()), "окно легенды вылезло за область"

    legend.close()  # то же, что крестик в шапке
    _settle(qapp)
    assert not legend.isVisible()

    button.click()
    _settle(qapp)
    assert legend.isVisible() and window.chart.legend.isVisible(), (
        "после крестика кнопка не открывает легенду снова"
    )


def test_the_default_layout_fills_the_area_again(window, qapp) -> None:
    _set_normal(window, qapp, PLACE)
    window.desk.fold()
    _settle(qapp)
    window.reset_layout_action.trigger()
    _settle(qapp)
    assert window.desk.isVisible() and window.desk.isMaximized()
    assert window.desk.geometry() == _area(window)


# ================================================== 7. «Развернуть график» в окне


def test_the_wide_button_folds_the_journals_inside_the_desk(window, qapp) -> None:
    """В настоящем окне сосед графика по разделителю — журналы, и кнопка их сворачивает."""
    splitter = window.desk.splitter
    assert window.chart.parentWidget() is splitter
    assert window.journals.parentWidget() is splitter
    before = splitter.sizes()
    QTest.mouseClick(window.chart.wide_button, Qt.MouseButton.LeftButton)
    _settle(qapp)
    assert splitter.sizes()[splitter.indexOf(window.journals)] == 0
    QTest.mouseClick(window.chart.wide_button, Qt.MouseButton.LeftButton)
    _settle(qapp)
    assert splitter.sizes() == before


# ================================================== 14. остановка видна в заголовке


def test_the_desk_title_and_its_button_follow_the_robot(window, qapp) -> None:
    """Окно могут уменьшить, и плашки уйдут из взгляда: остановку говорит заголовок."""
    window.port.state_changed.emit(_state(halted="расхождение позиции"))
    title = window.desk.windowTitle()
    assert "MXU6" in title and "РОБОТ ОСТАНОВЛЕН" in title, title
    assert window.desk_area.unfold_button.text() == "MXU6 · 5 минут"
    window.port.state_changed.emit(_state())
    assert "ОСТАНОВЛЕН" not in window.desk.windowTitle()


def test_the_title_marks_combat_and_the_label_waits_for_the_instrument() -> None:
    assert "БОЕВОЙ РЕЖИМ" in desk_title(_state(simulation=False))
    assert "БОЕВОЙ" not in desk_title(_state(simulation=True))
    assert desk_label(RobotState()) == "График и журналы"


def test_robot_halted_reads_on_the_title_bar_in_the_light_theme(qapp) -> None:
    """Светлая тема: белая надпись «РОБОТ ОСТАНОВЛЕН» в шапке читается.

    Случай: шапка красится цветом панелей, а в светлой теме он почти белый.
    Fusion пишет заголовок белым — без затемнения остановку робота не прочесть.
    """
    from app.main import _light_palette

    palette = _light_palette(qapp.palette())
    bar = title_bar_colour(palette)
    assert contrast("#ffffff", bar.lighter(120).name()) >= TITLE_CONTRAST, bar.name()
