"""Отказ открыть базу виден окном, а не только консолью (решение 0076 п. 6).

Сборка под Windows запускается значком, консоли у неё нет
(`--windows-console-mode=attach`). Окно здесь подставное: проверяется решение
`app.main._open_database`, а не Qt. Подставное окно «нажимают» сразу, как
только его открыли, — иначе ожидание его закрытия длилось бы вечно.
"""

from __future__ import annotations

import pathlib
import sqlite3
from unittest import mock

import pytest

from app.main import _open_database
from market import MarketWorker
from market.storage import SCHEMA_VERSION, CandleStore


def _newer_database(tmp_path: pathlib.Path) -> pathlib.Path:
    path = tmp_path / "candles.sqlite3"
    with CandleStore(path):
        pass
    raw = sqlite3.connect(path)
    raw.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    raw.commit()
    raw.close()
    return path


def _box_pressed_at_once(monkeypatch: pytest.MonkeyPatch) -> mock.MagicMock:
    """Подставной `QMessageBox`: открытое окно сразу закрывается, как по «OK»."""
    kind = mock.MagicMock(name="QMessageBox")
    box = kind.return_value
    box.open.side_effect = lambda: box.finished.connect.call_args.args[0](0)
    monkeypatch.setattr("PySide6.QtWidgets.QMessageBox", kind)
    return kind


def _open(loop, path: pathlib.Path) -> bool:
    worker = MarketWorker(path)
    try:
        return bool(loop.run_until_complete(_open_database(worker, path)))
    finally:
        loop.run_until_complete(worker.close())


def test_a_refused_database_is_shown_by_a_window_not_only_by_the_console(
    qapp,
    loop,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Отказ открыть базу показан окном, а не только строкой в консоли.

    Сломается: отказ ушёл только в stderr → при запуске значком программа
    молча не открывается, и после замены файлов новой версией это выглядит
    как потеря всей истории.

    ⚠️ Переменная платформы здесь — вход развилки, а не приказ Qt: приложение
    прогона безэкранное (`qapp`), окно подставное (как в
    `tests/test_app_single_instance.py`).
    """
    path = _newer_database(tmp_path)
    kind = _box_pressed_at_once(monkeypatch)
    monkeypatch.setenv("QT_QPA_PLATFORM", "xcb")  # вход развилки, см. докстринг
    assert qapp.platformName() == "offscreen"

    assert _open(loop, path) is False, "база новее программы открыта"

    box = kind.return_value
    assert box.open.call_count == 1, "окна с отказом нет: человек не увидит ничего"
    (text,) = box.setText.call_args.args
    assert str(path) in text, f"окно не называет файл: {text}"
    assert str(path) in capsys.readouterr().err, "в консоль не сказано"


def test_no_window_is_waited_for_on_a_machine_without_a_screen(
    qapp,
    loop,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Без экрана окна отказа нет — только консоль.

    Сломается: окно отказа строится и без экрана → прогон `--shot`
    с негодной базой висит вечно, ожидая нажатия, которого не будет.
    """
    path = _newer_database(tmp_path)
    kind = _box_pressed_at_once(monkeypatch)
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")

    assert _open(loop, path) is False

    assert not kind.called, "окно строится на машине без экрана"
    assert str(path) in capsys.readouterr().err, "не сказано даже в консоль"
