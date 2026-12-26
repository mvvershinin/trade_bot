"""Торговые дни и дополнительное время: что делает щелчок и чего он не делает.

Каждая проверка стережёт одно поведение, названное первой строкой докстринга,
и фразой «сломается X → человек увидит Y». Главное — **отметка биржи мышкой
не снимается** (решение 0038) и **«один раз» на снятый день делает его
торговым, пока время есть** (решение 0075 п. 3, ответ владельца 25.12.2026).

Щелчки подаются **сигналом виджета месяца** или настоящим щелчком мыши
по его геометрии, а не вызовом внутреннего метода: так проверяется и связь.

Даты: 19.06.2026 — пятница, 20.06 — суббота, 22.06 — понедельник.
18.12.2026 — пятница, 15.01.2027 — пятница: в сетке месяца они на одном месте
(декабрь начинается со вторника, январь — с пятницы).
"""

from __future__ import annotations

from datetime import date, time

import pytest
from PySide6.QtCore import QDate, QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QPushButton

from engine import TradingWindow, late_window_refusal
from engine.window import ExtraWindow, SkippedWindow, WorkingHours, extra_windows_refusal
from tests.helpers import settle_qt
from ui.calendar_dialog import CalendarDialog, usual_day
from ui.models import CalendarDay

FRIDAY = date(2026, 6, 19)
SATURDAY = date(2026, 6, 20)
MONDAY = date(2026, 6, 22)
TUESDAY = date(2026, 6, 23)
PLANNED = TradingWindow(time(9, 30), time(11, 30))
DECEMBER_FRIDAY = date(2026, 12, 18)
JANUARY_FRIDAY = date(2027, 1, 15)


def click(dialog: CalendarDialog, day: date) -> None:
    """Щелчок по дню — через сигнал виджета, как у живого человека."""
    dialog.calendar.clicked.emit(QDate(day.year, day.month, day.day))


def add_time(dialog: CalendarDialog, start: time, end: time, *, once: bool) -> None:
    """Набрать время в полях карточки и нажать «Один раз» / «Повторять»."""
    dialog.add_start.setTime(start)
    dialog.add_end.setTime(end)
    (dialog.add_once if once else dialog.add_repeat).click()


def drop(dialog: CalendarDialog, window: ExtraWindow) -> None:
    """Нажать «Удалить» у времени — кнопку, которую видит человек."""
    button = next(
        one for one in dialog.findChildren(QPushButton)
        if one.accessibleName() == f"Удалить {window.label}"
    )
    button.click()



def press(dialog: CalendarDialog, name: str) -> None:
    """Нажать кнопку строки времени по имени, которое слышит экранный диктор.

    Прежние строки карточки спрятаны и ждут удаления — их кнопки не берутся.
    """
    button = next(
        one for one in dialog.findChildren(QPushButton)
        if one.accessibleName() == name and not one.isHidden()
    )
    button.click()


def click_at(dialog: CalendarDialog, day: date) -> None:
    """Настоящий щелчок мыши в середину ячейки дня показанного месяца."""
    centre = dialog.calendar.cell_of(day).center()
    QTest.mouseClick(
        dialog.calendar, Qt.MouseButton.LeftButton, pos=QPoint(int(centre.x()), int(centre.y())),
    )


@pytest.fixture()
def make_dialog(qapp):
    """Строитель окна календаря; уборка — `settle_qt`, как у окна настроек.

    Голая связка `deleteLater(); processEvents()` показанное окно не удаляет:
    оно уезжает живым в соседний тест (`tests/test_ui_settings.py`).
    """
    built: list[CalendarDialog] = []

    def build(
        marks: tuple[CalendarDay, ...] = (), exchange: dict[date, bool] | None = None,
        *, planned: TradingWindow = PLANNED, extra: tuple[ExtraWindow, ...] = (),
        skipped: tuple[SkippedWindow, ...] = (),
    ) -> CalendarDialog:
        window = CalendarDialog(
            marks, exchange, hours=WorkingHours(planned, extra, skipped),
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

def test_once_makes_a_saturday_trading_only_while_the_time_is_there(
    dialog: CalendarDialog,
) -> None:
    """Разовое время делает субботу торговой, удалили — суббота снова выходной.

    Ответ владельца 25.12.2026: правило дня в движке, а не отметка окна.
    Сломается → удалил разовое время с субботы, а суббота осталась торговой
    в плановое время, и робот выходит в субботу утром.
    """
    dialog.select(SATURDAY)
    add_time(dialog, time(18, 0), time(19, 0), once=True)
    added = ExtraWindow(time(18, 0), time(19, 0), SATURDAY)
    assert dialog.extra_windows() == (added,)
    assert dialog.verdict(SATURDAY).trading
    assert dialog.marks() == (), "окно поставило отметку дня вместо правила движка"
    drop(dialog, added)
    assert not dialog.verdict(SATURDAY).trading
    assert dialog.marks() == ()


def test_once_on_a_removed_tuesday_works_until_the_time_is_gone(make_dialog) -> None:
    """Снятый вторник с разовым временем торговый; удалили время — снова снят.

    Сломается → время удалено, а вторник, который человек снимал с торговли,
    молча вернулся в торговлю: отметку «не торгуем» съело добавление времени.
    """
    removed = (CalendarDay(day=TUESDAY, trading=False),)
    window = make_dialog(removed)
    window.select(TUESDAY)
    add_time(window, time(18, 0), time(19, 0), once=True)
    assert window.verdict(TUESDAY).trading
    drop(window, ExtraWindow(time(18, 0), time(19, 0), TUESDAY))
    assert not window.verdict(TUESDAY).trading
    assert window.marks() == removed


def test_a_click_on_a_day_kept_by_once_time_changes_nothing(dialog: CalendarDialog) -> None:
    """Щелчок по дню, торговому из-за разового времени, отметку не меняет и говорит почему.

    Сломается → человек щёлкает субботу с вечерним временем, окно пишет
    «теперь торговый» или «снят», а робот торгует, как торговал; после
    удаления времени молча срабатывает отметка, о которой он забыл.
    """
    dialog.select(SATURDAY)
    add_time(dialog, time(18, 0), time(19, 0), once=True)
    click(dialog, SATURDAY)
    assert dialog.marks() == ()
    assert "удалите это время" in dialog.note.text()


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


def test_paging_keeps_the_month_under_the_mouse(dialog: CalendarDialog) -> None:
    """Перелистали на январь — два щелчка в одно место оба по январскому дню.

    `/review` №2. Сломается → после первого щелчка вид прыгает обратно
    на декабрь, второй щелчок в то же место снимает декабрьскую пятницу,
    а январская так и остаётся снятой.
    """
    dialog.show()
    dialog.select(DECEMBER_FRIDAY)
    dialog.next_month.click()
    click_at(dialog, JANUARY_FRIDAY)
    assert dialog.marks() == (CalendarDay(day=JANUARY_FRIDAY, trading=False),)
    click_at(dialog, JANUARY_FRIDAY)
    assert dialog.marks() == (), "второй щелчок ушёл не в январский день"
    assert dialog.calendar.month() == date(2027, 1, 1)


@pytest.mark.parametrize(
    ("field", "typed", "expected"),
    [("add_start", "1730", time(17, 30)), ("add_end", "1845", time(18, 45))],
    ids=["from", "till"],
)
def test_enter_in_the_time_field_does_not_close_the_window(
    dialog: CalendarDialog, field: str, typed: str, expected: time,
) -> None:
    """Enter в поле «с» или «по» не нажимает «Готово» и не теряет набранное (`/review` №3).

    Сломается → человек набрал 18:45 и нажал Enter: окно закрылось, время
    не добавлено, и ни слова — он уверен, что вечернее время стоит. Оба
    поля: Enter после начала времени — такой же частый случай, как после конца.
    """
    accepted: list[bool] = []
    dialog.accepted.connect(lambda: accepted.append(True))
    dialog.show()
    dialog.select(MONDAY)
    typing = getattr(dialog, field)
    typing.selectAll()
    QTest.keyClicks(typing, typed)
    QTest.keyClick(typing, Qt.Key.Key_Return)
    assert not accepted, "Enter в поле времени нажал «Готово»"
    assert dialog.isVisible()
    assert typing.value() == expected
    assert dialog.extra_windows() == ()
    assert "нажмите «Один раз»" in dialog.add_hint.text()


def test_done_is_unavailable_while_the_engine_refusal_is_on_screen(make_dialog) -> None:
    """Пока виден отказ движка уже стоящему времени, «Готово» погашено (`/review` №6).

    Сломается → человек жмёт «Готово» при видимом отказе, движок отвергает
    настройки, и вместе с временем пропадают отметки дней.
    """
    whole_day = TradingWindow(time(10, 0), time(10, 0))
    extra = (ExtraWindow(time(18, 0), time(19, 0)),)
    window = make_dialog(planned=whole_day, extra=extra)
    assert window.set_problem.isVisibleTo(window)
    assert extra_windows_refusal(whole_day, extra) in window.set_problem.text()
    assert not window.done_button.isEnabled()
    drop(window, extra[0])
    assert window.done_button.isEnabled()
    assert not window.set_problem.isVisibleTo(window)


def test_an_end_after_23_is_not_added_and_says_why(dialog: CalendarDialog) -> None:
    """Конец 23:30 не добавляется уже при «Добавить» — словами движка (0075 п. 8).

    Сломается → время 22:00–23:30 стоит в списке, «Готово» уносит его, а движок
    отказывает уже в другом окне; или принимает, и позиция ночует.
    """
    dialog.select(MONDAY)
    add_time(dialog, time(22, 0), time(23, 30), once=True)
    assert dialog.extra_windows() == ()
    assert not dialog.add_once.isEnabled()
    assert not dialog.add_repeat.isEnabled()
    words = late_window_refusal(PLANNED, (ExtraWindow(time(22, 0), time(23, 30), MONDAY),))
    assert words in dialog.add_problem.text()
    assert dialog.add_problem.isVisibleTo(dialog)


def test_an_end_inside_the_evening_clearing_is_warned_about(dialog: CalendarDialog) -> None:
    """Конец 19:00 — строка про вечерний клиринг; конец 18:45 — строки нет.

    Ответ владельца 25.12.2026 «предупреждать строкой». Сломается → человек
    ставит 18:00–19:00 и ждёт выхода в 19:00, а выход случается после
    клиринга, по цене после него; или строка висит и на 18:45, и её перестают
    читать.
    """
    dialog.select(MONDAY)
    dialog.add_start.setTime(time(18, 0))
    dialog.add_end.setTime(time(19, 0))
    assert dialog.clearing_note.isVisibleTo(dialog)
    assert dialog.clearing_note.text().startswith("Конец 19:00 — в вечернем клиринге 18:45–19:05")
    assert dialog.add_once.isEnabled(), "предупреждение — не отказ: добавить можно"
    dialog.add_end.setTime(time(18, 45))
    assert not dialog.clearing_note.isVisibleTo(dialog)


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



# ------------------------------------------------- время, убранное на один день

EVENING = ExtraWindow(time(18, 0), time(19, 0))


def test_the_planned_time_is_removed_from_one_day_and_comes_back(
    dialog: CalendarDialog,
) -> None:
    """«Убрать на этот день» у планового — только эта дата; «Вернуть» — назад.

    Сломается кнопка (не та дата, или не убирает) → робот войдёт в 09:30
    в день, где владелец счёта плановое время убрал. Сломается «Вернуть»
    на дне, где времени не осталось, → такой день вернуть нечем: строки
    с кнопкой на неторговом дне нет. Через неделю плановое время на месте.
    """
    dialog.select(DECEMBER_FRIDAY)
    press(dialog, "Убрать 09:30–11:30 на 18.12.2026")
    assert dialog.skipped_windows() == (SkippedWindow(DECEMBER_FRIDAY, time(9, 30), time(11, 30)),)
    assert not dialog.verdict(DECEMBER_FRIDAY).trading, "день без времени остался торговым"
    assert "не торговый" in dialog.note.text()
    assert dialog.verdict(date(2026, 12, 25)).trading

    press(dialog, "Вернуть 09:30–11:30 на 18.12.2026")
    assert dialog.skipped_windows() == ()
    assert dialog.verdict(DECEMBER_FRIDAY).trading


def test_the_repeating_time_removed_from_one_day_is_not_deleted(make_dialog) -> None:
    """«Убрать на этот день» у вечернего — вечер остаётся в списке для остальных дней.

    Сломается (кнопка удаляет время целиком) → вечернее окно исчезает
    из каждого дня, хотя владелец счёта убирал его на одну дату. Плановое
    в эту дату остаётся — день торговый.
    """
    window = make_dialog(extra=(EVENING,))
    window.select(DECEMBER_FRIDAY)
    press(window, "Убрать 18:00–19:00 на 18.12.2026")
    assert window.extra_windows() == (EVENING,)
    assert window.skipped_windows() == (SkippedWindow(DECEMBER_FRIDAY, time(18, 0), time(19, 0)),)
    assert window.verdict(DECEMBER_FRIDAY).trading


def test_a_click_on_a_day_with_all_time_removed_sets_no_mark(make_dialog) -> None:
    """Щелчок по дню, с которого убрано всё время, отметку не ставит и говорит про «Вернуть».

    Сломается → щелчок ставит «не торгуем» на день, который и так не торгует;
    после «Вернуть» день молча остаётся снятым, и робот в него не выходит.
    """
    gone = (SkippedWindow(DECEMBER_FRIDAY, time(9, 30), time(11, 30)),)
    window = make_dialog(skipped=gone)
    click(window, DECEMBER_FRIDAY)
    assert window.marks() == ()
    assert "Вернуть" in window.note.text()
    press(window, "Вернуть 09:30–11:30 на 18.12.2026")
    assert window.verdict(DECEMBER_FRIDAY).trading
