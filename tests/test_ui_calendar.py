"""Торговые дни и дополнительное время: что делает щелчок и чего он не делает.

Каждая проверка стережёт одно поведение, названное первой строкой докстринга,
и фразой «сломается X → человек увидит Y». Главное — **отметка биржи мышкой
не снимается** (решение 0038) и **«один раз» на снятый день делает его
торговым** (решение 0075 п. 3).

Щелчки подаются **сигналом виджета месяца** или настоящим щелчком мыши
по его геометрии, а не вызовом внутреннего метода: так проверяется и связь.

Даты: 19.06.2026 — пятница, 20.06 — суббота, 22.06 — понедельник.
"""

from __future__ import annotations

from datetime import date, time

import pytest
from PySide6.QtCore import QDate, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QToolButton

from engine import TradingWindow
from engine.window import ExtraWindow
from tests.helpers import settle_qt
from ui.calendar_dialog import CalendarDialog, usual_day
from ui.models import CalendarDay

FRIDAY = date(2026, 6, 19)
SATURDAY = date(2026, 6, 20)
MONDAY = date(2026, 6, 22)
TUESDAY = date(2026, 6, 23)


def click(dialog: CalendarDialog, day: date) -> None:
    """Щелчок по дню — через сигнал виджета, как у живого человека."""
    dialog.calendar.clicked.emit(QDate(day.year, day.month, day.day))


def add_time(dialog: CalendarDialog, start: time, end: time, *, once: bool) -> None:
    """Набрать время в полях карточки и нажать «Один раз» / «Повторять»."""
    dialog.add_start.setTime(start)
    dialog.add_end.setTime(end)
    (dialog.add_once if once else dialog.add_repeat).click()


@pytest.fixture()
def make_dialog(qapp):
    """Строитель окна календаря; уборка — `settle_qt`, как у окна настроек.

    Голая связка `deleteLater(); processEvents()` показанное окно не удаляет:
    оно уезжает живым в соседний тест (`tests/test_ui_settings.py`).
    """
    built: list[CalendarDialog] = []

    def build(
        marks: tuple[CalendarDay, ...] = (), exchange: dict[date, bool] | None = None,
    ) -> CalendarDialog:
        window = CalendarDialog(
            marks, exchange, planned=TradingWindow(time(9, 30), time(11, 30)),
        )
        built.append(window)
        return window

    yield build
    for window in built:
        window.deleteLater()
    settle_qt(qapp)


@pytest.fixture()
def dialog(make_dialog):
    return make_dialog()


# ------------------------------------------------------------- отметки мышкой

def test_a_click_on_a_weekday_marks_it_non_trading(dialog: CalendarDialog) -> None:
    """Щелчок по будням — «в этот день не торгуем».

    Сломается → человек снимает пятницу с торговли, а робот в неё торгует.
    """
    click(dialog, FRIDAY)
    assert dialog.marks() == (CalendarDay(day=FRIDAY, trading=False),)


def test_a_second_click_removes_the_mark(dialog: CalendarDialog) -> None:
    """Повторный щелчок снимает отметку: день снова как обычно.

    Сломается → снятый по ошибке день не вернуть мышкой, только правкой файла.
    """
    click(dialog, FRIDAY)
    click(dialog, FRIDAY)
    assert dialog.marks() == ()


def test_a_click_on_a_saturday_makes_it_trading(dialog: CalendarDialog) -> None:
    """Суббота щелчком становится торговой — перенос рабочего дня.

    Сломается → рабочая суббота при переносе не торгуется, хотя отмечена.
    """
    click(dialog, SATURDAY)
    assert dialog.marks() == (CalendarDay(day=SATURDAY, trading=True),)


def test_the_marks_come_back_sorted_by_date(dialog: CalendarDialog, make_dialog) -> None:
    """Окно отдаёт отметки по дате и то, с чем было открыто, — обратно.

    Сломается → «Готово» без единой правки меняет файл настроек, и в журнале
    появляется изменение календаря, которого человек не делал.
    """
    click(dialog, TUESDAY)
    click(dialog, FRIDAY)
    assert [mark.day for mark in dialog.marks()] == [FRIDAY, TUESDAY]
    assert make_dialog(dialog.marks()).marks() == dialog.marks()


def test_the_keyboard_toggles_the_same_way_as_the_mouse(dialog: CalendarDialog) -> None:
    """Пробел по выбранному дню делает то же, что щелчок.

    Сломается → с клавиатуры день не снять, хотя фокус на месяце виден.
    """
    dialog.show()
    dialog.select(FRIDAY)
    QTest.keyClick(dialog.calendar, Qt.Key.Key_Space)
    assert dialog.marks() == (CalendarDay(day=FRIDAY, trading=False),)


# ------------------------------------------------------ отметка биржи и мышка

def test_a_click_on_an_exchange_day_changes_nothing(make_dialog) -> None:
    """Главное: день, названный биржей, мышкой не переключается — и это сказано.

    Сломается → человек «включает» день, в который биржа закрыта, и ждёт
    сделок, которых не будет; или щелчок молчит, и это читается как поломка.
    """
    window = make_dialog((), {FRIDAY: False})
    click(window, FRIDAY)
    assert window.marks() == (), "отметка биржи снялась мышкой"
    assert "биржа" in window.note.text().lower()
    assert "не снимается" in window.note.text()


def test_no_time_is_added_on_an_exchange_closed_day(make_dialog) -> None:
    """На день, когда биржа закрыта, время не добавляется, и кнопки говорят почему.

    Сломается → в списке стоит время на закрытую биржу, а робот в него
    не торгует — молча.
    """
    window = make_dialog((), {FRIDAY: False})
    window.select(FRIDAY)
    assert not window.add_once.isEnabled()
    assert "Биржа" in window.add_once.toolTip()
    add_time(window, time(18, 0), time(19, 0), once=True)
    assert window.extra_windows() == ()


# ------------------------------------------------------- дополнительное время

def test_once_on_a_saturday_makes_the_day_trading(dialog: CalendarDialog) -> None:
    """«Один раз» на субботу ставит отметку «торгуем» (решение 0075 п. 3).

    Сломается → человек добавил 18:00–19:00 на субботу, а робот в субботу
    не торгует вовсе, и добавленное время молча не действует.
    """
    dialog.select(SATURDAY)
    add_time(dialog, time(18, 0), time(19, 0), once=True)
    assert dialog.extra_windows() == (ExtraWindow(time(18, 0), time(19, 0), SATURDAY),)
    assert dialog.marks() == (CalendarDay(day=SATURDAY, trading=True),)
    assert dialog.verdict(SATURDAY).trading


def test_once_on_a_removed_weekday_brings_it_back(make_dialog) -> None:
    """«Один раз» на снятую пятницу возвращает её в торговлю.

    Сломается → время на снятый будний день добавлено, а день остался снятым.
    """
    window = make_dialog((CalendarDay(day=FRIDAY, trading=False),))
    window.select(FRIDAY)
    add_time(window, time(18, 0), time(19, 0), once=True)
    assert window.verdict(FRIDAY).trading
    assert window.extra_windows() == (ExtraWindow(time(18, 0), time(19, 0), FRIDAY),)


def test_repeat_adds_time_without_a_date_and_touches_no_mark(dialog: CalendarDialog) -> None:
    """«Повторять по рабочим дням» — время без даты; отметки дней не трогает.

    Сломается → повторяющееся время сохранится на одну дату (робот выйдет
    один раз) или снятый день сам вернётся в торговлю.
    """
    click(dialog, FRIDAY)
    dialog.select(SATURDAY)
    add_time(dialog, time(18, 0), time(19, 0), once=False)
    assert dialog.extra_windows() == (ExtraWindow(time(18, 0), time(19, 0)),)
    assert dialog.marks() == (CalendarDay(day=FRIDAY, trading=False),)


def test_end_before_start_is_refused_with_words(dialog: CalendarDialog) -> None:
    """Конец раньше начала не добавляется, и строка говорит почему.

    Сломается → в настройки уходит «19:00–18:00», и «Применить» отказывает
    уже в другом окне, без указания, что не так.
    """
    dialog.select(MONDAY)
    add_time(dialog, time(19, 0), time(18, 0), once=True)
    assert dialog.extra_windows() == ()
    assert "раньше конца" in dialog.note.text()


def test_the_plus_picks_a_date_without_toggling(dialog: CalendarDialog) -> None:
    """«＋» в углу дня выбирает дату для времени и не трогает отметку.

    Сломается → человек хотел добавить время на вторник, а вторник снялся
    с торговли.
    """
    dialog.show()
    dialog.select(MONDAY)
    corner = dialog.calendar.plus_of(TUESDAY).center()
    QTest.mouseClick(
        dialog.calendar, Qt.MouseButton.LeftButton, pos=QPoint(int(corner.x()), int(corner.y())),
    )
    assert dialog.chosen() == TUESDAY
    assert dialog.marks() == ()


def test_a_removed_time_leaves_the_day_mark_alone(dialog: CalendarDialog) -> None:
    """Удаление разового времени не снимает отметку «торгуем», поставленную им.

    Сломается → удалил время с субботы — суббота молча стала нерабочей
    вместе с прочими правками этого дня.
    """
    dialog.select(SATURDAY)
    add_time(dialog, time(18, 0), time(19, 0), once=True)
    label = dialog.extra_windows()[0].label
    drop = next(
        button for button in dialog.findChildren(QToolButton)
        if button.accessibleName() == f"Удалить {label}"
    )
    drop.click()
    assert dialog.extra_windows() == ()
    assert dialog.marks() == (CalendarDay(day=SATURDAY, trading=True),)


# ------------------------------------------------------- правило берётся у движка

def test_the_usual_rule_is_asked_of_the_engine_not_invented_here() -> None:
    """Обычное правило дня спрашивается у движка, а не считается в окне.

    Сломается → календарь показывает торговым день, в который робот стоит.
    """
    assert usual_day(FRIDAY) is True
    assert usual_day(SATURDAY) is False


def test_the_dialog_holds_no_trading_rule_of_its_own() -> None:
    """В модуле календаря нет своей проверки дня недели и своего слияния окон.

    Проверка грубая и намеренно такая: она ловит возврат к самодельному
    правилу («`weekday() >= 5`»), а не любое упоминание дней.
    """
    import pathlib

    source = pathlib.Path(__file__).resolve().parent.parent / "ui" / "calendar_dialog.py"
    body = source.read_text(encoding="utf-8")
    assert "weekday() >" not in body
    assert "weekday() <" not in body
    assert "verdict_of_day" in body
    assert "windows_of_day" in body
