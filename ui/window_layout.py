"""Раскладка окна между запусками: `userdata/window.json`.

Геометрия главного окна (`saveGeometry`, base64) и место окна инструмента
внутри него: обычное место и развёрнуто ли оно. Путь даёт `app/`; окно папку
данных само не ищет.

Файл — удобство, а не данные: битый, чужой или от другой версии раскладки
файл не мешает запуску. Окно открывается с раскладкой по умолчанию, причина
уходит строкой в технический лог. Писать её в журнал решений незачем —
владельцу счёта на неё нечего ответить.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QByteArray, QRect
from PySide6.QtWidgets import QMainWindow

from ui.instrument_desk import InstrumentDesk
from ui.userdata_file import write_atomically

__all__ = ["FILE_NAME", "Placement", "restore", "save"]

FILE_NAME = "window.json"
#: Место окна в файле: левый край, верх, ширина, высота.
_CORNERS = ("x", "y", "width", "height")

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Placement:
    """Место окна инструмента: обычное (`None` — не задано) и развёрнуто ли."""

    normal: QRect | None
    maximized: bool


def save(window: QMainWindow, desk: InstrumentDesk, path: Path) -> None:
    """Записать раскладку. Отказ записи выход не держит — только строка в лог.

    Свёрнутое окно пишется тем видом, в котором его свернули: при запуске
    оно всё равно открыто.
    """
    maximized = desk.back_maximized if desk.is_folded else desk.isMaximized()
    place: dict[str, object] = {"maximized": maximized}
    if desk.normal_place is not None:
        rect = desk.normal_place
        place["normal"] = [rect.x(), rect.y(), rect.width(), rect.height()]
    body = {"geometry": base64.b64encode(window.saveGeometry().data()).decode("ascii"),
            "desk": place}
    try:
        write_atomically(path, json.dumps(body, indent=2) + "\n")
    except OSError as error:
        log.warning("Раскладка окна не записана в %s: %s", path, error)


def restore(window: QMainWindow, path: Path) -> Placement | None:
    """Геометрия главного окна — сразу, место окна инструмента — ответом.

    `None` — файла нет или он негоден; негодный называется в техническом
    логе. Что делать дальше (раскладка по умолчанию), решает окно.
    """
    if not path.exists():
        return None
    try:
        geometry, placement = _read(path)
    except ValueError as error:
        log.warning(
            "Раскладка окна из %s не прочитана: %s. Открыта раскладка по умолчанию.",
            path, error,
        )
        return None
    if not window.restoreGeometry(geometry):
        log.warning(
            "Раскладка окна из %s не подошла: файл от другой версии программы "
            "или испорчен. Открыта раскладка по умолчанию.",
            path,
        )
        return None
    return placement


def _read(path: Path) -> tuple[QByteArray, Placement]:
    try:
        body = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as error:
        raise ValueError(f"файл не читается ({error})") from error
    except json.JSONDecodeError as error:
        raise ValueError("это не JSON") from error
    if not isinstance(body, dict):
        raise ValueError("в файле не набор полей")
    return _geometry(body.get("geometry")), _placement(body.get("desk"))


def _geometry(value: object) -> QByteArray:
    if not isinstance(value, str):
        raise ValueError("нет поля «geometry»")
    try:
        return QByteArray(base64.b64decode(value, validate=True))
    except (binascii.Error, ValueError) as error:
        raise ValueError("поле «geometry» испорчено") from error


def _placement(value: object) -> Placement:
    if not isinstance(value, dict) or not isinstance(value.get("maximized"), bool):
        raise ValueError("нет поля «desk» с признаком «maximized»")
    corners = value.get("normal")
    if corners is None:
        return Placement(None, value["maximized"])
    if not (
        isinstance(corners, list) and len(corners) == len(_CORNERS)
        and all(
            isinstance(number, int) and not isinstance(number, bool) and abs(number) < 2**31
            for number in corners
        )
        and corners[2] > 0 and corners[3] > 0
    ):
        raise ValueError("место окна графика испорчено")
    return Placement(QRect(*corners), value["maximized"])
