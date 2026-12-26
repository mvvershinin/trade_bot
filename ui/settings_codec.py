"""Настройки ↔ JSON: одна таблица укладки, по типу поля, а не по его имени.

Зачем отдельный модуль
----------------------
Файлов с настройками стало **два**: `userdata/settings.json`
(`app/settings_store.py`) и `userdata/settings-templates.json` — библиотека
шаблонов, которую открывает окно (`ui/templates.py`). Оба кладут в файл один
и тот же набор полей `Settings`, и вторая таблица укладки разошлась бы
с первой молча: настройка, заведённая завтра, сохранялась бы в настройках
и терялась в шаблонах.

Почему таблица живёт в `ui/`, а не в `app/`
-------------------------------------------
По направлению зависимостей (ARCHITECTURE.md §2): `ui/` не имеет права
импортировать `app/`, а библиотека шаблонов открывается из окна. Тот же довод
и тот же приём, что у `market/paths.py`, который держит расположение папки
`userdata/` в слое данных, а не в сборке.

Торгового правила здесь нет ни одного: модуль умеет превратить значение поля
в число, строку или список и обратно. Что это значение означает для робота,
решает `engine/`.

Как устроена полнота
--------------------
Список полей `Settings` здесь не повторяется ни разу: имена и типы берутся
у самого класса (`dataclasses.fields` плюс `typing.get_type_hints`), ключ
в файле равен имени поля, а как уложить значение — решает **таблица по типу**.
Отсюда следствие, ради которого это и сделано: поле, заведённое завтра,
сохраняется само. Забыть его негде.

Тип, которого в таблице нет, — **громкий отказ**, а не пропуск поля: молчаливый
пропуск означал бы настройку, которая выглядит сохранённой и не сохраняется.
Что таблица покрывает все типы `Settings`, стережёт тест.

⚠️ Ключи в файле — **имена полей латиницей** (правило 6 CLAUDE.md). Русские
ключи здесь были бы вторым списком имён, который разойдётся с первым молча.
"""

from __future__ import annotations

import dataclasses
import enum
import json
import typing
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, time
from typing import Final

from engine.window import ExtraWindow, SkippedWindow
from ui.models import (
    FIELD_CAPTIONS,
    LIVE_LIMITS_BOUNDS,
    CalendarDay,
    Settings,
    live_limit_fits,
    live_limit_rule,
)

__all__ = [
    "REPLACED_KEYS",
    "BadValue",
    "Codec",
    "Replaced",
    "codec_of",
    "encode_fields",
    "field_codecs",
    "read_fields",
    "shown",
]


class BadValue(ValueError):
    """Значение поля не годится. Текст — фраза для журнала, а не код."""



# ---------------------------------------------------------------------------
# Таблица укладки значений: по типу поля, а не по его имени
# ---------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class Codec:
    """Как поле этого типа кладётся в файл и как достаётся обратно."""

    dump: Callable[[object], object]
    load: Callable[[object], object]


def _as_str(raw: object) -> str:
    if not isinstance(raw, str):
        raise BadValue(f"ожидалась строка, а записано {shown(raw)}")
    return raw


def _as_int(raw: object) -> int:
    # `bool` — подкласс `int`, и без этой проверки `true` в файле молча стало бы
    # единицей: объём 1 контракт из значения «да».
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise BadValue(f"ожидалось целое число, а записано {shown(raw)}")
    return raw


def _as_float(raw: object) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise BadValue(f"ожидалось число, а записано {shown(raw)}")
    return float(raw)


def _as_bool(raw: object) -> bool:
    if not isinstance(raw, bool):
        raise BadValue(f"ожидалось «да» или «нет», а записано {shown(raw)}")
    return raw


def _as_money(raw: object) -> float | None:
    """Тариф комиссии. `null` — «не задан», и это не то же самое, что ноль."""
    if raw is None:
        return None
    return _as_float(raw)


def _as_time(raw: object) -> time:
    try:
        return time.fromisoformat(_as_str(raw))
    except ValueError:
        raise BadValue(
            f"ожидалось время вида 10:05, а записано {shown(raw)}"
        ) from None


#: Длина негодного значения в тексте отказа. Строка на экран целиком —
#: это чужой файл в журнале решений; обрезка оставляет достаточно, чтобы
#: значение узнать.
_SHOWN_LIMIT: Final[int] = 40


def shown(raw: object) -> str:
    """Негодное значение в тексте отказа — коротко и без кавычек-ёлочек внутри."""
    text = json.dumps(raw, ensure_ascii=False, default=str)
    if len(text) <= _SHOWN_LIMIT:
        return text
    return text[: _SHOWN_LIMIT - 3] + "…"


def _as_calendar(raw: object) -> tuple[CalendarDay, ...]:
    """Календарь из файла: `{"2026-06-12": false}` → отметки владельца счёта.

    Ключ — дата, значение — торгуем ли. Такой вид выбран, чтобы файл читался
    глазами: в `userdata/settings.json` человек заглядывает ровно тогда, когда
    что-то пошло не так, и список пар «дата → да/нет» он поймёт без пояснений.

    ⚠️ Одна испорченная строка отвергает **весь календарь**, а не пропускает
    день молча. Это не строгость ради строгости: молчаливый пропуск означал бы
    день, который владелец счёта пометил нерабочим, а робот в него вышел
    торговать. Отказ виден строкой в журнале, и файл при этом цел.
    """
    if not isinstance(raw, dict):
        raise BadValue(
            f"ожидался список дней вида {{«2026-06-12»: false}}, а записано {shown(raw)}"
        )
    marks: list[CalendarDay] = []
    for key, trading in raw.items():
        try:
            day = date.fromisoformat(_as_str(key))
        except ValueError:
            raise BadValue(
                f"ожидалась дата вида 2026-06-12, а записано {shown(key)}"
            ) from None
        if not isinstance(trading, bool):
            raise BadValue(
                f"у дня {key} ожидалось «да» или «нет», а записано {shown(trading)}"
            )
        marks.append(CalendarDay(day=day, trading=trading))
    return tuple(sorted(marks, key=lambda mark: mark.day))


def _dump_calendar(value: object) -> object:
    """Календарь наружу словарём «дата → торгуем ли». Порядок — по дате."""
    if not isinstance(value, tuple) or not all(
        isinstance(mark, CalendarDay) for mark in value
    ):
        raise TypeError(f"поле объявлено календарём, а хранит {value!r}")
    return {
        mark.day.isoformat(): mark.trading
        for mark in sorted(value, key=lambda mark: mark.day)
    }


#: Ключи одной записи дополнительного времени в файле — ровно эти три.
_EXTRA_KEYS: Final[frozenset[str]] = frozenset({"start", "end", "day"})
_EXTRA_SAMPLE: Final[str] = '{"start": "18:00", "end": "19:00", "day": null}'


def _as_extra_window(raw: object) -> ExtraWindow:
    """Одна запись: `{"start": "18:00", "end": "19:00", "day": "2026-12-28" | null}`.

    ⚠️ Ключи — ровно три, лишний или недостающий — отказ. Опечатка «dya»
    вместо «day» иначе превратила бы время «только 28.12» в повторяющееся
    каждый торговый день — робот вышел бы торговать там, где его не просили.
    """
    if not isinstance(raw, dict) or set(raw) != _EXTRA_KEYS:
        raise BadValue(f"ожидалась запись вида {_EXTRA_SAMPLE}, а записано {shown(raw)}")
    start, end = _as_time(raw["start"]), _as_time(raw["end"])
    day: date | None = None
    if raw["day"] is not None:
        try:
            day = date.fromisoformat(_as_str(raw["day"]))
        except ValueError:
            raise BadValue(
                f"ожидалась дата вида 2026-12-28 или null, а записано {shown(raw['day'])}"
            ) from None
    try:
        return ExtraWindow(start=start, end=end, day=day)
    except ValueError as trouble:
        raise BadValue(f"запись {shown(raw)} не годится: {trouble}") from None


def _as_extra_windows(raw: object) -> tuple[ExtraWindow, ...]:
    """Дополнительное время из файла (решение 0075): список записей по порядку.

    ⚠️ Одна негодная запись отвергает **всё поле**, а не пропускается молча —
    как у календаря: пропуск означал бы время, которое владелец счёта
    добавил, а робот в него не вышел. Отказ виден строкой в журнале,
    файл при этом цел.
    """
    if not isinstance(raw, list):
        raise BadValue(f"ожидался список записей вида [{_EXTRA_SAMPLE}], а записано {shown(raw)}")
    return tuple(_as_extra_window(item) for item in raw)


#: Ключи одной записи убранного времени в файле — ровно эти три.
_SKIPPED_KEYS: Final[frozenset[str]] = frozenset({"day", "start", "end"})
_SKIPPED_SAMPLE: Final[str] = '{"day": "2026-12-25", "start": "09:30", "end": "11:30"}'


def _as_skipped_window(raw: object) -> SkippedWindow:
    """Одна запись: `{"day": "2026-12-25", "start": "09:30", "end": "11:30"}`.

    ⚠️ Ключи — ровно три, как у дополнительного времени: запись без даты
    не значит «каждый день» — такого убранного времени не бывает, и угадывать
    за владельца счёта, какой день он имел в виду, нельзя.
    """
    if not isinstance(raw, dict) or set(raw) != _SKIPPED_KEYS:
        raise BadValue(f"ожидалась запись вида {_SKIPPED_SAMPLE}, а записано {shown(raw)}")
    try:
        day = date.fromisoformat(_as_str(raw["day"]))
    except ValueError:
        raise BadValue(
            f"ожидалась дата вида 2026-12-25, а записано {shown(raw['day'])}"
        ) from None
    try:
        return SkippedWindow(day=day, start=_as_time(raw["start"]), end=_as_time(raw["end"]))
    except ValueError as trouble:
        raise BadValue(f"запись {shown(raw)} не годится: {trouble}") from None


def _as_skipped_windows(raw: object) -> tuple[SkippedWindow, ...]:
    """Время, убранное на даты (решение 0075, п. 10): список записей.

    Одна негодная запись отвергает всё поле — как у дополнительного времени:
    молча пропущенная запись вернула бы время, которое владелец счёта убрал,
    и робот вошёл бы там, где его просили не входить.
    """
    if not isinstance(raw, list):
        raise BadValue(
            f"ожидался список записей вида [{_SKIPPED_SAMPLE}], а записано {shown(raw)}"
        )
    return tuple(_as_skipped_window(item) for item in raw)


def _dump_skipped_windows(value: object) -> object:
    """Убранное время наружу списком записей."""
    if not isinstance(value, tuple) or not all(isinstance(one, SkippedWindow) for one in value):
        raise TypeError(f"поле объявлено убранным временем, а хранит {value!r}")
    return [
        {"day": one.day.isoformat(), "start": _clock_text(one.start), "end": _clock_text(one.end)}
        for one in value
    ]


def _clock_text(value: time) -> str:
    """«18:00»; секунды — только если они есть, чтобы запись не теряла точность."""
    return value.isoformat(timespec="minutes" if not value.second else "seconds")


def _dump_extra_windows(value: object) -> object:
    """Дополнительное время наружу списком записей, в порядке добавления."""
    if not isinstance(value, tuple) or not all(isinstance(one, ExtraWindow) for one in value):
        raise TypeError(f"поле объявлено дополнительным временем, а хранит {value!r}")
    return [
        {
            "start": _clock_text(one.start),
            "end": _clock_text(one.end),
            "day": one.day.isoformat() if one.day is not None else None,
        }
        for one in value
    ]


def _as_whole_list(raw: object) -> tuple[int, ...]:
    """Список целых чисел из файла: `[1, 2, 5]` → `(1, 2, 5)`.

    Паузы переподключения (`Settings.live_reconnect_pauses_sec`). Годны ли
    сами числа, решает проверка при «Применить» (`app/convert.py::live_limits`);
    здесь — только то, что в файле действительно список целых. Один негодный
    элемент отвергает весь список: пропуск элемента молча поменял бы порядок
    пауз.
    """
    if not isinstance(raw, list):
        raise BadValue(f"ожидался список целых чисел, а записано {shown(raw)}")
    return tuple(_as_int(item) for item in raw)


def _dump_whole_list(value: object) -> object:
    """Список целых наружу — списком JSON. Не кортеж целых — поломка таблицы."""
    if not isinstance(value, tuple) or not all(
        isinstance(item, int) and not isinstance(item, bool) for item in value
    ):
        raise TypeError(f"поле объявлено списком целых, а хранит {value!r}")
    return list(value)


def _dump_time(value: object) -> object:
    """Время наружу строкой `10:05`. Не время — поломка таблицы, а не данных."""
    if not isinstance(value, time):
        raise TypeError(f"поле объявлено временем, а хранит {value!r}")
    return value.isoformat()


def _dump_enum(value: object) -> object:
    """Перечисление наружу своим значением, а не именем и не подписью."""
    if not isinstance(value, enum.Enum):
        raise TypeError(f"поле объявлено перечислением, а хранит {value!r}")
    return value.value


def _as_is(value: object) -> object:
    """Строки, числа и «да/нет» JSON умеет сам."""
    return value


#: Укладка по типу. Ключи — сами типы, а не их имена: имя типа пишется
#: строкой и опечатка в нём тихо выключила бы поле.
_CODECS: Final[dict[object, Codec]] = {
    str: Codec(dump=_as_is, load=_as_str),
    int: Codec(dump=_as_is, load=_as_int),
    float: Codec(dump=_as_is, load=_as_float),
    bool: Codec(dump=_as_is, load=_as_bool),
    time: Codec(dump=_dump_time, load=_as_time),
    float | None: Codec(dump=_as_is, load=_as_money),
    tuple[CalendarDay, ...]: Codec(dump=_dump_calendar, load=_as_calendar),
    tuple[ExtraWindow, ...]: Codec(dump=_dump_extra_windows, load=_as_extra_windows),
    tuple[SkippedWindow, ...]: Codec(dump=_dump_skipped_windows, load=_as_skipped_windows),
    tuple[int, ...]: Codec(dump=_dump_whole_list, load=_as_whole_list),
}


def _enum_codec(kind: type[enum.Enum]) -> Codec:
    """Укладка перечисления: наружу — значение, обратно — разбор по значению.

    Незнакомое значение — отказ поля, а не подмена первым элементом: «тип
    средней: SMMA» из файла более новой сборки обязан быть сказан вслух,
    иначе робот молча посчитает другую линию.
    """

    def load(raw: object) -> enum.Enum:
        try:
            # `true` в файле для Python равно единице, и перечисление
            # с числовыми значениями (`MinuteBarLimit`) молча приняло бы его
            # за «1 минуту». Отказ тем же текстом, что у любого чужого значения.
            if isinstance(raw, bool):
                raise ValueError(raw)
            return kind(raw)
        except ValueError:
            # Варианты — подписями окна, а не кодами файла: коды — латиница
            # человеку (правило 6), а выбирает он в окне, не в файле.
            known = ", ".join(
                f"«{getattr(item, 'label', item.value)}»" for item in kind
            )
            raise BadValue(
                f"значение {shown(raw)} программе неизвестно; в окне на выбор: {known}"
            ) from None

    return Codec(dump=_dump_enum, load=load)


def codec_of(kind: object) -> Codec:
    """Укладка для типа поля. Незнакомый тип — отказ вслух, а не пропуск поля."""
    codec = _CODECS.get(kind)
    if codec is not None:
        return codec
    if isinstance(kind, type) and issubclass(kind, enum.Enum):
        return _enum_codec(kind)
    raise TypeError(
        f"настройку типа {kind!r} программа сохранять не умеет. Добавьте укладку "
        "в таблицу `_CODECS` в ui/settings_codec.py — иначе поле будет "
        "выглядеть сохранённым и пропадать при перезапуске"
    )


def field_codecs() -> dict[str, Codec]:
    """Поля `Settings` и укладка каждого. Список берётся у самого класса."""
    hints = typing.get_type_hints(Settings)
    return {
        field.name: codec_of(hints[field.name])
        for field in dataclasses.fields(Settings)
    }


@dataclass(frozen=True, slots=True)
class Replaced:
    """Поле `Settings`, сменившее старый ключ файла, и что поменялось словами.

    :param field: имя нового поля
    :param change: продолжение фразы «Настройка «…» …» — что стало иначе
    :param was_unit: в чём было старое значение, для «(в шагах цены: 10)»
    :param unit: единица нового значения, для «взято «2 %»»
    """

    field: str
    change: str
    was_unit: str
    unit: str


#: Ключи файла, которые сменило другое поле с другой единицей: старый ключ →
#: новое поле. Прежнее значение **не переводится**: десять шагов цены
#: в процентах — это разное число при каждой цене, и перевод выдал бы
#: за выбор владельца счёта число, которого он не выбирал.
#:
#: ⚠️ Молча такой ключ не пропускается (правило 13): без этой таблицы новое
#: поле попало бы в общую строку «появилось в новой сборке», а старый ключ —
#: в «незнакомые», со словами «файл сделан более новой сборкой», то есть
#: неправдой, и возвращался бы в файл при каждой записи. Строка идёт
#: в отвергнутые: значение, которое стояло в файле, потеряно.
REPLACED_KEYS: Final[Mapping[str, Replaced]] = {
    # Решение 0067: предел выхода по концу окна — процент, а не шаги цены.
    "time_exit_limit_steps": Replaced(
        field="time_exit_limit_pct",
        change="теперь задаётся в процентах от закрытия свечи, а не в шагах цены",
        was_unit="в шагах цены",
        unit=" %",
    ),
}


def _replaced_line(name: str, raw: Mapping[str, object], start: Settings) -> str:
    """Строка о поле, сменившем старый ключ файла. Пусто — ключа в файле нет."""
    for old, replaced in REPLACED_KEYS.items():
        if replaced.field == name and old in raw:
            return (
                f"Настройка «{caption_of(name)}» {replaced.change}. Прежнее "
                f"значение из файла ({replaced.was_unit}: {shown(raw[old])}) "
                "в новые единицы не переводится и не применено. Взято "
                f"«{human_value(getattr(start, name))}{replaced.unit}» — "
                "проверьте его в окне "
                "«Настройки»; в файл оно запишется, когда вы примените "
                "настройки. Остальные настройки прочитаны."
            )
    return ""


def read_fields(
    raw: Mapping[str, object], table: Mapping[str, Codec], start: Settings
) -> tuple[dict[str, object], list[str], list[str]]:
    """Поле за полем: что прочиталось, что отвергнуто, чего в файле нет.

    Негодное поле теряет **себя**, а не весь файл: остальные настройки
    остаются прочитанными, а про это говорится отдельной строкой с именем
    поля и с тем, что подставлено вместо него.

    Поле, сменившее старый ключ, который в файле есть (`REPLACED_KEYS`), —
    не «пропущенное», а отвергнутое: значение в файле было, и оно потеряно.
    Строка одна, своими словами, а не общая «появилось в новой сборке».
    """
    changes: dict[str, object] = {}
    refused: list[str] = []
    missing: list[str] = []
    for name, codec in table.items():
        if name not in raw:
            replaced = _replaced_line(name, raw, start)
            if replaced:
                refused.append(replaced)
            else:
                missing.append(name)
            continue
        try:
            changes[name] = _within_bounds(name, codec.load(raw[name]), raw[name])
        except BadValue as error:
            refused.append(
                f"Настройка «{caption_of(name)}» в файле негодная: {error}. "
                f"Взято прежнее значение «{human_value(getattr(start, name))}»; "
                "остальные настройки прочитаны."
            )
    return changes, refused, missing


def _within_bounds(name: str, value: object, raw: object) -> object:
    """Пределы боя — ещё и по границам, а не только по типу (`B-078`).

    Тип годный, а число вне границ (`live_fill_wait_sec: 0`) — отказ поля
    тем же путём, что у негодного типа: поле берётся прежним значением,
    и это сказано строкой с подписью окна. Пропущенный молча, такой предел
    ронял бы каждое следующее «Применить» с чужой причиной.
    """
    if name in LIVE_LIMITS_BOUNDS and not live_limit_fits(name, value):
        raise BadValue(f"нужно {live_limit_rule(name)}, а записано {shown(raw)}")
    return value


def caption_of(name: str) -> str:
    """Подпись поля из окна настроек; имя поля — только если подписи нет.

    Имя поля — латиница человеку (правило 6). Подписи нет только у поля,
    которого нет в `FIELD_CAPTIONS`, а полноту таблицы стережёт тест.
    """
    return FIELD_CAPTIONS.get(name, name)


def _tuple_shown(value: tuple[object, ...]) -> str:
    """Список словами: целые — как есть через запятую, прочее — числом штук.

    Паузы переподключения читаются числами («1, 2, 5»), календарь — счётом
    отметок: дат в одной строке отказа может быть сотня.
    """
    if value and all(isinstance(item, int) and not isinstance(item, bool) for item in value):
        return ", ".join(str(item) for item in value)
    # Дополнительного времени — единицы записей, и «18:00–19:00 по рабочим
    # дням» в строке журнала говорит больше, чем «1 шт.».
    if value and all(isinstance(item, ExtraWindow) for item in value):
        return ", ".join(item.label for item in value if isinstance(item, ExtraWindow))
    if value and all(isinstance(item, SkippedWindow) for item in value):
        return ", ".join(item.label for item in value if isinstance(item, SkippedWindow))
    return f"{len(value)} шт."


def human_value(value: object) -> str:
    """Значение настройки словами окна, а не `repr` Питона."""
    label = getattr(value, "label", None)
    if isinstance(label, str):
        return label
    if isinstance(value, bool):
        return "включено" if value else "выключено"
    if isinstance(value, time):
        return value.strftime("%H:%M")
    if isinstance(value, tuple):
        return _tuple_shown(value)
    if isinstance(value, float):
        return f"{value:g}".replace(".", ",")
    return str(value) if value != "" else "пусто"


def encode_fields(values: Settings) -> dict[str, object]:
    """Настройки → то, что кладётся в JSON. Обходом полей, а не списком.

    Отсюда и берётся обещание «поле, заведённое завтра, сохранится само»:
    место, где поле можно забыть, здесь ровно одно — таблица укладки по типу,
    и незнакомый тип она называет вслух (`codec_of`).
    """
    return {
        name: codec.dump(getattr(values, name))
        for name, codec in field_codecs().items()
    }
