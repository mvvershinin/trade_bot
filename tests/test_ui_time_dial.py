"""Выбор времени и плановое время: что набрал человек — то и ушло в настройки.

Каждая проверка названа фразой «сломается X → человек увидит Y». Набор идёт
клавишами в тот виджет, где сейчас фокус, — как у живого человека: плашка
часов сама передаёт набор плашке минут, и проверяется именно эта передача.
Решение 0075, макет A (экран 3).
"""

from __future__ import annotations

from datetime import date, time

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QDialogButtonBox

import ui.settings_dialog
import ui.time_dial
from engine.window import ExtraWindow
from tests.helpers import settle_qt
from ui.calendar_dialog import CalendarDialog
from ui.models import Settings
from ui.settings_dialog import SettingsDialog
from ui.time_dial import INNER_RING, OUTER_RING, TimeDialog

SATURDAY = date(2026, 12, 26)


def type_keys(dialog: QDialog, text: str) -> None:
    """Клавиши по одной — в виджет, у которого фокус, как при живом наборе."""
    for char in text:
        target = dialog.focusWidget()
        assert target is not None, "фокуса в окне нет — набирать некуда"
        QTest.keyClicks(target, char)


@pytest.fixture()
def built(qapp):
    """Окна теста; уборка — `settle_qt`: показанное окно не уезжает в соседний тест."""
    windows: list[QDialog] = []
    yield windows
    for window in windows:
        window.deleteLater()
    settle_qt(qapp)


@pytest.fixture()
def dial(built, qapp) -> TimeDialog:
    window = TimeDialog("Начало — 28 декабря", time(11, 0))
    built.append(window)
    window.show()
    qapp.processEvents()
    return window


@pytest.fixture()
def settings(built, monkeypatch) -> SettingsDialog:
    window = SettingsDialog(Settings())
    monkeypatch.setattr(window, "confirm", lambda values: True)
    built.append(window)
    return window


# ---------------------------------------------------------------- циферблат

def test_1800_typed_into_the_hours_plaque_is_18_00(dial: TimeDialog) -> None:
    """«1800» в плашке часов — это 18:00.

    Сломается переход с часов на минуты → человек набирает «1800», а в окне
    остаётся «18:00» только наполовину: «00» упирается в полную плашку часов
    или время выходит 18:11.
    """
    type_keys(dial, "1800")
    assert dial.value() == time(18, 0)
    assert dial.save.isEnabled()


def test_9_colon_5_is_09_05(dial: TimeDialog) -> None:
    """«9:5» — это 09:05: девятка сама переводит на минуты, двоеточие не мешает.

    Сломается → «9:5» даёт 95 в часах (отказ) или 09:00, и человек не может
    набрать время так, как пишет его на бумаге.
    """
    type_keys(dial, "9:5")
    assert dial.value() == time(9, 5)


def test_25_00_is_refused_with_words_and_cannot_be_saved(dial: TimeDialog) -> None:
    """«25:00» не принимается: «Сохранить» гаснет, строка говорит почему.

    Сломается → в настройки уходит 25 часов (или молча подставляется
    прежнее), и робот торгует не в то время, которое человек думает,
    что задал.
    """
    type_keys(dial, "2500")
    assert dial.value() is None
    assert not dial.save.isEnabled()
    assert dial.problem.isVisibleTo(dial)
    assert "25" in dial.problem.text()
    QTest.keyClick(dial.focusWidget(), Qt.Key.Key_Return)
    assert dial.result() != QDialog.DialogCode.Accepted


def test_a_click_on_an_hour_moves_on_to_the_minutes(dial: TimeDialog) -> None:
    """Щелчок по 15 на внутреннем кольце, затем по 30 — это 15:30.

    Сломается переход на минуты → второй щелчок снова ставит час, и минуты
    мышкой не выбрать; сломается кольцо → вместо 15 встаёт 3.
    """
    face = dial.face
    middle_x, middle_y = face.width() / 2, face.height() / 2
    radius = min(face.width(), face.height()) / 2
    three = QPoint(round(middle_x + radius * INNER_RING), round(middle_y))
    QTest.mouseClick(face, Qt.MouseButton.LeftButton, pos=three)
    assert dial.hours.text() == "15"
    assert face.minutes_mode, "после щелчка по часу круг не перешёл на минуты"
    half = QPoint(round(middle_x), round(middle_y + radius * OUTER_RING))
    QTest.mouseClick(face, Qt.MouseButton.LeftButton, pos=half)
    assert dial.value() == time(15, 30)


# ---------------------------------------------------------------- плановое время

def test_typed_planned_time_reaches_the_settings(settings: SettingsDialog) -> None:
    """«9:5» и «1800» в полях планового времени — 09:05 и 18:00 в настройках.

    Сломается разбор → «Применить» отдаёт прежние 09:30–11:30, и робот
    торгует не в то время, которое человек видит в поле.
    """
    settings.window_start.clear()
    QTest.keyClicks(settings.window_start, "9:5")
    settings.window_end.clear()
    QTest.keyClicks(settings.window_end, "1800")
    sent = settings.values()
    assert (sent.window_start, sent.window_end) == (time(9, 5), time(18, 0))


def test_25_00_in_the_planned_time_stops_apply_with_words(settings: SettingsDialog) -> None:
    """«25:00» в плановом времени гасит «ОК» и «Применить» и объясняет почему.

    Сломается → «Применить» молча отдаёт прежнее время вместо набранного,
    и человек уверен, что окно поменялось.
    """
    settings.window_start.clear()
    QTest.keyClicks(settings.window_start, "25:00")
    apply = settings.buttons.button(QDialogButtonBox.StandardButton.Apply)
    assert apply is not None
    assert not apply.isEnabled()
    assert "25" in settings.time_error()
    assert "25" in apply.toolTip()


def test_the_dial_choice_reaches_the_settings(settings: SettingsDialog, monkeypatch) -> None:
    """«1800» в плашках циферблата у поля «по» — 18:00 в настройках.

    Сломается связь значка часов с полем → человек выбрал время на круге,
    нажал «Сохранить», а в поле и в настройках осталось прежнее.
    """
    def typed(dialog: TimeDialog) -> int:
        type_keys(dialog, "1800")
        return int(QDialog.DialogCode.Accepted)

    monkeypatch.setattr(ui.time_dial.TimeDialog, "exec", typed)
    settings.window_end.dial_action.trigger()
    assert settings.values().window_end == time(18, 0)


# ---------------------------------------------------------------- доп. время и «Применить»

def test_apply_keeps_the_extra_time_added_in_the_calendar(
    settings: SettingsDialog, monkeypatch,
) -> None:
    """Время, добавленное в календаре, уходит с «Применить» — и со вторым тоже.

    Сломается перенос через обмен окна → человек добавил 18:00–19:00 на
    субботу, нажал «Применить», и время молча обнулилось; или обнулилось
    при следующем «Применить», когда он поменял совсем другое поле.
    """
    def added(dialog: CalendarDialog) -> int:
        dialog.select(SATURDAY)
        dialog.add_start.setTime(time(18, 0))
        dialog.add_end.setTime(time(19, 0))
        dialog.add_once.click()
        return int(QDialog.DialogCode.Accepted)

    monkeypatch.setattr(ui.settings_dialog.CalendarDialog, "exec", added)
    sent: list[Settings] = []
    settings.settings_changed.connect(sent.append)
    settings.calendar_button.click()
    apply = settings.buttons.button(QDialogButtonBox.StandardButton.Apply)
    assert apply is not None
    apply.click()
    expected = (ExtraWindow(time(18, 0), time(19, 0), SATURDAY),)
    assert sent and sent[-1].extra_windows == expected
    # Субботу делает торговой само разовое время — правило движка, а не
    # отметка окна (решение 0075 п. 3, ответ владельца 25.12.2026).
    assert sent[-1].calendar == ()

    settings.average_period.setValue(settings.average_period.value() + 1)
    apply.click()
    assert sent[-1].extra_windows == expected, "второе «Применить» потеряло доп. время"
