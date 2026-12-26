"""Точка входа: `python3 -m app.main`.

Здесь собирается программа — кто кого создаёт, кто кого слушает, в каком порядке
всё останавливается. Торговых решений тут нет ни одного: их принимает `engine/`,
данные даёт `market/`, показывает `ui/`.

Запуск только модулем
---------------------
``python3 -m app.main`` из корня рабочей копии. Запуск файлом
(``python3 app/main.py``) кладёт в путь поиска каталог `app/`, а не корень,
и `import market` падает с «No module named 'market'» — ошибка выглядит так,
будто слоя не существует, и уводит искать не туда (ARCHITECTURE.md §2).
Лечить её вставкой `sys.path` нельзя: такой костыль со временем начинает тянуть
конкретные модули в обход портов.

Порядок запуска и остановки — из [решения 0005](../.docs/decisions/0005-concurrency-model.md)
--------------------------------------------------------------------------------
Каждая строка ниже стоит там, где стоит, по замеру, а не по вкусу:

1. ``QT_API=pyside6`` **до** импорта qasync. qasync перебирает привязки
   в порядке PyQt5 → PyQt6 → PySide2 → PySide6 и берёт первую найденную:
   на машине с установленным PyQt5 программа получила бы два разных Qt
   в одном процессе.
2. ``QApplication`` → ``qasync.QEventLoop(app)`` → ``asyncio.set_event_loop``.
   Цикл asyncio **и есть** цикл Qt: ``run_forever()`` вызывает ``app.exec()``.
3. ``app.setQuitOnLastWindowClosed(False)``. Иначе закрытие окна остановит цикл
   на середине завершения, и дозапись журнала, закрытие базы и снятие заявок
   останутся недоделанными.
4. **Один** ``loop.run_until_complete(main())``, всё завершение — внутри этой
   корутины, ``loop.close()`` в ``finally``. ``qasync.run()`` не используется:
   это ``asyncio.run``, а он входит в цикл ещё раз ради ``shutdown_asyncgens``.
   Замерено это было на программе с QtWebEngine внутри — там повторный вход
   давал SIGSEGV или зависание (PYSIDE-3451, решение 0005). QtWebEngine из
   программы ушёл 09.09.2026 вместе с веб-графиком, **правило осталось**:
   замера, разрешающего входить в цикл дважды, никто не делал, а вторая
   половина причины — дозапись журнала и закрытие базы внутри одной
   корутины — от WebEngine и не зависела.

Чего эта программа сегодня не делает
------------------------------------
Не подаёт заявок и не торгует. К брокеру подключается только по кнопке
окна или ключу ``--stream``, и только за котировками: они дописываются
в базу, робот их не видит. Она читает свечи из базы и показывает **прогон
робота по истории**: те же движок и стратегия, что пойдут в бой, на тех же
портах. Почему так и что из этого следует —
в докстринге `app/port.py`.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import logging
import os
import pathlib
import signal
import sqlite3
import sys
from collections.abc import Callable
from typing import TYPE_CHECKING

from app.collector import collect_in_main_thread  # Qt внутри, не при ввозе

if TYPE_CHECKING:  # ⚠️ только для подписей: настоящие импорты слоёв идут
    # внутри `_run`, после того как выставлены QT_API и QT_QPA_PLATFORM.
    # Наверху они подняли бы Qt при разборе ключей и при `--help`.
    from PySide6.QtGui import QPalette, QPixmap
    from PySide6.QtWidgets import QApplication

    from app.live_feed import LiveLink
    from app.logs import LogSetup
    from app.port import HistoryPort
    from app.settings_store import Loaded, SettingsStore
    from market import MarketWorker
    from ui.main_window import MainWindow
    from ui.models import DecisionLevel, Settings

__all__ = ["main"]

def _shot_wish(args: argparse.Namespace) -> "_Shot":
    """Ключи командной строки → просьба о снимке. Одна строка в главной корутине.

    Отдельной функцией, а не сборкой на месте: главная корутина стоит вплотную
    к пределу длины (`tests/test_function_size.py`), и разбор ключей — не то,
    ради чего читают сборку программы.
    """
    return _Shot(pathlib.Path(args.snapshot), args.shot_of, args.shot_tab)


@dataclasses.dataclass(frozen=True, slots=True)
class _Shot:
    """Просьба о снимке: куда сохранить, что снять и какую вкладку показать.

    Одной вещью, а не тремя аргументами подряд: три строки в подписи легко
    переставить местами, и перепутанные «что» и «куда» дали бы файл с именем
    вкладки. Заодно это одно место, где видно, из чего просьба состоит.
    """

    target: pathlib.Path
    what: str = "window"
    tab: str = ""


#: Пауза перед снимком открытого окна, миллисекунды.
#:
#: Не «на всякий случай»: `exec()` начинает свой цикл событий, и первому же
#: таймеру в нём достаётся окно, которое Qt ещё не разложил. Снимок вышел бы
#: с недорисованными полями — то есть картинкой, по которой ничего не проверишь.
_SHOT_PAUSE_MS = 250

#: Платформы Qt без экрана. Модальное окно на них ждало бы нажатия вечно,
#: поэтому отказы там говорятся только консолью (`--shot`, проверки).
_SCREENLESS_PLATFORMS = frozenset({"offscreen", "minimal"})

log = logging.getLogger(__name__)


def _positive(text: str) -> int:
    value = int(text)
    if value < 0:
        raise argparse.ArgumentTypeError(
            "число дней не может быть отрицательным; 0 означает «всю историю»"
        )
    return value


def _at_least_one(text: str) -> int:
    """Сколько строк показать. Ноль здесь означал бы «покажи ничего».

    Отдельный разбор, а не `_positive`: у числа дней ноль означает «всю
    историю», а у длины выдачи такого смысла нет — `LIMIT 0` вернул бы
    пустой список, а `LIMIT -1` в SQLite означает «без предела»
    (`market/storage.py::_limit_probe`). Два молчаливых ответа на одну
    опечатку лучше заменить отказом с фразой.
    """
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError(
            f"показать {value} прогонов нельзя: число должно быть от единицы"
        )
    return value


#: Как человек пишет момент времени в командной строке. Русский порядок —
#: первым: программа и её сообщения русские, и день.месяц.год здесь ожиданнее.
_MOMENT_FORMATS = ("%d.%m.%Y %H:%M", "%d.%m.%Y", "%Y-%m-%d %H:%M", "%Y-%m-%d")


def _moment(text: str):
    """Момент времени МСК из строки. Дата без времени — конец этого дня.

    Часовой пояс проставляется явно: наивное время уехало бы на три часа
    там, где машина владельца счёта стоит не в Москве, и уехало бы молча.
    """
    from datetime import datetime, time, timedelta, timezone  # noqa: PLC0415 — разбор
    # ключа идёт до Qt: модуль обязан импортироваться, ничего тяжёлого не подняв

    msk = timezone(timedelta(hours=3), "MSK")
    for fmt in _MOMENT_FORMATS:
        try:
            value = datetime.strptime(text.strip(), fmt)
        except ValueError:
            continue
        if "%H" not in fmt:  # дата без времени — весь день целиком
            value = datetime.combine(value.date(), time(23, 59, 59))
        return value.replace(tzinfo=msk)
    raise argparse.ArgumentTypeError(
        f"момент «{text}» непонятен. Пишите 28.08.2026 или 28.08.2026 11:05"
    )


def _arguments(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python3 -m app.main",
        description="«Терминал» — прогон робота по истории из базы свечей.",
    )
    _add_shot_arguments(parser)
    parser.add_argument(
        "--db", dest="database", metavar="FILE",
        help="файл базы свечей; по умолчанию — тот, что назначен market/paths.py",
    )
    parser.add_argument(
        "--symbol", dest="symbol", metavar="CODE",
        help="инструмент, по умолчанию MXZ6",
    )
    parser.add_argument(
        "--days", dest="days", type=_positive, default=None, metavar="N",
        help="сколько последних календарных дней истории показать и прогнать, "
             "считая день последней свечи: 1 — только он; 0 — всю историю. "
             "Без ключа берётся глубина из настроек программы; ключ перебивает "
             "её на этот запуск и в файл настроек не пишется",
    )
    # Взаимоисключающие намеренно. Пара «--light --dark» в одной строке
    # не имеет верного прочтения: победа последнего зависит от порядка,
    # которого человек не держит в голове, а молчаливая победа одного из них
    # даёт окно, которого не просили. Пусть argparse откажет вслух.
    palette = parser.add_mutually_exclusive_group()
    palette.add_argument(
        "--dark", dest="dark", action="store_true",
        help="тёмная палитра. Она и так стоит по умолчанию; ключ оставлен "
             "затем, чтобы старые записи запуска не сломались",
    )
    palette.add_argument(
        "--light", dest="light", action="store_true",
        help="светлая палитра вместо тёмной. По умолчанию окно тёмное — "
             "просьба владельца счёта 06.09.2026",
    )
    parser.add_argument(
        "--until", dest="until", type=_moment, metavar="WHEN",
        help="по какой момент показывать историю: 28.08.2026 или 28.08.2026 11:05 "
             "(время московское). По умолчанию — по последнюю свечу в базе",
    )
    parser.add_argument(
        "--stream", dest="stream", action="store_true",
        help="подписаться на поток котировок брокера и дописывать свечи в базу. "
             "Робот при этом НЕ торгует и решений не принимает: показывается "
             "только приход данных. Нужен токен в userdata/, прав на чтение "
             "достаточно. ⚠️ Это НЕ боевой режим: заявок программа не подаёт",
    )
    parser.add_argument(
        "--stream-class", dest="stream_class", metavar="CODE", default="SPBFUT",
        help="код класса инструмента для подписки; по умолчанию SPBFUT "
             "(срочный рынок МосБиржи)",
    )
    _add_journal_arguments(parser)
    _add_fetch_arguments(parser)
    args = parser.parse_args(argv)
    if (args.shot_of != "window" or args.shot_tab) and not args.snapshot:
        # Отказ вслух, а не молчаливое «ключ ничего не сделал». Ключ без
        # `--shot` — это просьба снять окно, которую некуда сохранить.
        parser.error(
            "ключи --shot-of и --shot-tab работают только вместе с --shot: "
            "снимок некуда сохранить"
        )
    return args


def _add_shot_arguments(parser: argparse.ArgumentParser) -> None:
    """Ключи снимка экрана. Отдельной функцией — как журнал и загрузка.

    ⚠️ `--shot-of` заведён по цене дефекта. Снимки окна выбора алгоритма
    делались `tools/demo.py`, где каталог подаётся диалогу прямо в конструктор:
    настоящая дорога — порт, сигнал, окно — снимком не проверялась ни разу,
    и пустой список дожил до владельца счёта 09.09.2026. Правило 12
    `CLAUDE.md`: проверка идёт тем путём, которым пойдёт человек.
    """
    parser.add_argument(
        "--shot", dest="snapshot", metavar="FILE",
        help="сохранить вид окна в файл и выйти (работает на машине без экрана)",
    )
    parser.add_argument(
        "--shot-of", dest="shot_of", default="window", metavar="WHAT",
        choices=("window", "settings", "algorithm"),
        help="что именно снимать ключом --shot: window — главное окно "
             "(по умолчанию), settings — окно настроек, algorithm — окно "
             "выбора торгового алгоритма. Окна при этом открываются тем же "
             "путём, каким их открывает человек: щелчком по кнопке настоящей "
             "программы, а не постройкой диалога вручную",
    )
    parser.add_argument(
        "--shot-tab", dest="shot_tab", default="", metavar="NAME",
        help="какую вкладку окна настроек показать на снимке, например "
             "«Сигнал». Без ключа снимается та, что открылась",
    )


def _add_journal_arguments(parser: argparse.ArgumentParser) -> None:
    """Ключ `--runs`: что я запускал. Окно при этом не открывается.

    Ответ на вопрос владельца счёта «почему такой убыток» начинается
    с вопроса «а что именно вы гнали». До этого ключа ответить было нечем:
    число из отчёта жило отдельно от условий, при которых получено.
    """
    from app.runs import RUNS_SHOWN  # noqa: PLC0415 — тот же приём, что
    # у ключей загрузки ниже: слой поднимается при разборе ключей, а не при
    # импорте модуля, и Qt при этом не трогается. Число нужно прямо здесь —
    # оно попадает в текст `--help`, и второе такое же число, написанное
    # рядом руками, разошлось бы с настоящим молча

    parser.add_argument(
        "--runs", dest="runs", type=_at_least_one, nargs="?", const=RUNS_SHOWN,
        default=None, metavar="N",
        help="показать последние прогоны робота по истории и выйти: с какими "
             "настройками сделан каждый, на каком отрезке и что вышло. "
             f"Без числа — последние {RUNS_SHOWN}. Ничего не грузит и не меняет",
    )


def _add_fetch_arguments(parser: argparse.ArgumentParser) -> None:
    """Ключи загрузки истории с биржи. Окно при этом не открывается.

    Один обязательный ключ и три уточнения с умолчаниями: владелец счёта
    не программист, и `--fetch MXZ6` обязан работать без остальных трёх.
    Разбор и цифры — в `app/fetch.py` и `market/history.py`.
    """
    from market import DEFAULT_DEPTH_DAYS, MARKETS  # noqa: PLC0415 — разбор ключей
    # идёт до Qt; `market/` его не тянет, но правило импорта слоёв здесь одно

    group = parser.add_argument_group(
        "загрузка истории с МосБиржи",
        "Открытые данные биржи, бесплатно и без токена. Окно не открывается: "
        "программа грузит историю в базу, печатает итог и выходит. Нужно после "
        "смены инструмента в настройках: своих свечей у нового инструмента "
        "в базе нет, и график будет пуст, пока история не загружена.",
    )
    group.add_argument(
        "--fetch", dest="fetch", metavar="CODE",
        help="загрузить историю инструмента CODE (например MXZ6) и выйти",
    )
    group.add_argument(
        "--inspect", dest="inspect", metavar="CODE",
        help="показать, что уже лежит в базе по инструменту CODE, и выйти: "
             "сколько дней, какие плотные, какие огрызки, с какого дня рядом "
             "можно торговать. Ничего не грузит и не меняет",
    )
    group.add_argument(
        "--fetch-days", dest="fetch_days", type=_positive,
        default=DEFAULT_DEPTH_DAYS, metavar="N",
        help=f"сколько последних календарных дней грузить, считая сегодняшний; "
             f"по умолчанию {DEFAULT_DEPTH_DAYS}; 0 — всё, что отдаёт биржа",
    )
    group.add_argument(
        "--fetch-since", dest="fetch_since", type=_moment, metavar="WHEN",
        help="с какой даты грузить: 01.08.2026. Перебивает --fetch-days. "
             "Дату начала ряда стоит выбрать один раз и больше не менять: "
             "средняя, посчитанная с другой границы, даёт другие сделки",
    )
    group.add_argument(
        "--fetch-market", dest="fetch_market", default="futures",
        choices=sorted(MARKETS),
        help="рынок: futures — срочный (фьючерсы), shares — акции; "
             "по умолчанию futures",
    )


def wants_dark(args: argparse.Namespace) -> bool:
    """Тёмная ли палитра при этих ключах. Отдельной функцией — чтобы стеречь.

    Просьба владельца счёта 06.09.2026: «надо тёмную тему по умолчанию
    сделать». До этого окно брало тему системы, и на собранной программе
    под Windows она **вышла разной на двух запусках подряд** (замер сборщика
    06.09.2026): системная тема читается по яркости фона палитры, а палитра
    на старте успевает прийти не всегда. Умолчание убирает и разнобой,
    и вопрос «почему сегодня по-другому».

    ⚠️ Функция заведена не ради красоты, а потому что решение, оставленное
    строкой `if not args.light` внутри `main`, **стеречь нечем**: проверка
    `_arguments([]).light is False` зеленеет и тогда, когда умолчание
    вернулось к системной теме, — она читает значение ключа, а не решение.
    Проверено мутацией 06.09.2026: первая редакция сторожа её не поймала.
    """
    return not args.light


def _dress_application(application: "QApplication", args: argparse.Namespace) -> None:
    """Палитра и шрифт приложения — до сборки первого окна, одним вызовом.

    Шрифт крупнее системного в `ui.theme.FONT_SCALE` раз (просьба владельца
    счёта 05.10.2026, `ROADMAP.md` Н2). Ставится **приложению**, а не окнам:
    все виджеты, созданные после, наследуют его сами, и ни одно окно
    не останется с прежним кеглем по забывчивости.

    ⚠️ После палитры: `setStyle` внутри `_use_dark_palette` шрифт не трогает,
    но порядок «стиль, затем шрифт» не оставляет места проверять это.
    """
    from ui.theme import scaled_font  # noqa: PLC0415 — `ui` тянет Qt, а Qt
    # поднимается только после QT_API и QT_QPA_PLATFORM (шапка модуля)

    if wants_dark(args):
        _use_dark_palette(application)
    else:
        application.setPalette(_light_palette(application.palette()))
    application.setFont(scaled_font(application.font()))


def _use_dark_palette(application) -> None:
    """Тёмная палитра для машины со светлой системной темой.

    Своей темы у программы нет: окно берёт системную — `ui/theme.py` палитру
    только читает. Здесь она подменяется, чтобы тёмный вид можно было
    посмотреть там, где система светлая.

    ⚠️ Зовётся **до** сборки окна: тема читается при создании виджетов,
    и подмена после `MainWindow(...)` дошла бы не до всех.
    """
    application.setStyle("Fusion")
    application.setPalette(_dark_palette())
    application.setStyleSheet(_DARK_SHEET)


#: Текст выключенного поля и кнопки в тёмной палитре. Числа — у цикла
#: по `ColorGroup.Disabled` в `_dark_palette`. Тот же серый, что приглушённый
#: текст макета F-003.
_DISABLED_INK = "#b8b5be"

#: Тёмная палитра — со скриншотов владельца счёта (решение 0075 п. 7,
#: макет `.docs/mockups/F-003/`). Роль Qt → цвет. Таблицей, а не вызовами
#: подряд: сверяется с макетом одним взглядом.
_DARK_ROLES: tuple[tuple[str, str], ...] = (
    ("Window", "#252429"),           # лист: панели, тело диалога
    ("Base", "#3b3a40"),             # поле ввода — приподнято над листом
    # Фон снаружи окон. Читает его область окна инструмента
    # (`ui/instrument_desk.py::_Area`); у таблиц чередование своё, `_DARK_SHEET`.
    ("AlternateBase", "#0e0e10"),
    ("Button", "#4b4a4f"),           # приглушённая кнопка
    ("ToolTipBase", "#3b3a40"),
    ("WindowText", "#fffeff"),       # 15,3:1 на листе
    ("Text", "#fffeff"),
    ("ButtonText", "#fffeff"),
    ("ToolTipText", "#fffeff"),
    # Рамки и фаски Fusion, не текст: прежний цвет, он и так серый палитры.
    ("Mid", "#8a8590"),
    # Коралловый акцент: выделение, фокус, выбранное в своих виджетах
    # (`ui.theme.shades`). Текст на нём тёмный — 7,25:1; белый дал бы 2,4:1.
    ("Highlight", "#fe817f"),
    ("HighlightedText", "#2a1213"),
    # Серый текст-подсказка в пустом поле («по умолчанию — папка userdata/logs»,
    # «Выберите строку…» в «Отчётах»). Без этой строки Qt выводил его из
    # `Text` с прозрачностью, и на снимке 05.10.2026 он почти не читался.
    ("PlaceholderText", _DISABLED_INK),
)

#: Выключенное состояние. ⚠️ Обязано быть **видно**, и без этих строк его
#: видно не было. `setColor(role, цвет)` красит **все** группы разом,
#: включая `Disabled`: текст выключенной кнопки выходил того же цвета,
#: что и живой, и отличалась она одной рамкой (замер 09.09.2026: 314
#: различающихся точек из 3350 против 1039 в системной палитре).
#:
#: Кнопка, выглядящая живой и молчащая на нажатие, — это молчание
#: по правилу 13 `CLAUDE.md`, и касается это не одной кнопки: так же
#: выглядели «Старт» на токене только для чтения и любое другое
#: запрещённое действие.
#:
#: Выключенная кнопка и поле утоплены в лист (`#2c2b31`, как в макете),
#: текст на них — 6,9:1 против 13,9:1 у живого: вдвое тусклее и по-прежнему
#: читается. Владелец счёта 05.10.2026 назвал прежние неактивные поля
#: «очень плохо видно» — нижний порог стережёт `tests/test_ui_font_and_dim.py`.
_DARK_DISABLED_ROLES: tuple[tuple[str, str], ...] = (
    ("ButtonText", _DISABLED_INK),
    ("WindowText", _DISABLED_INK),
    ("Text", _DISABLED_INK),
    ("Button", "#2c2b31"),
    ("Base", "#2c2b31"),
)

#: Коралл на кнопках — то, чего палитрой не сказать: Fusion обводит кнопку
#: по умолчанию акцентом, но не заливает. Правила задают **только цвета**:
#: рисует по-прежнему Fusion, размеры кнопок не меняются.
#:
#: * кнопка по умолчанию («ОК», «Готово») — коралл с тёмным текстом, как
#:   в макете. ⚠️ Только включённая: погашенная коралловая звала бы нажать
#:   то, что не нажимается (правило 13 `CLAUDE.md`). И не плоская: у плоской
#:   «Сохранить» циферблата коралловый текст, заливка его бы съела;
#: * нажатая кнопка панели («Отключиться») — тёмный коралл, 5,1:1;
#: * таблицы и списки (журналы, отчёты, выбор алгоритма, выпадающие списки)
#:   лежат на листе, как в макете, а не на приподнятом цвете полей.
#:   Выделенная строка — тёмный коралл, а не акцент: белый текст на ней
#:   14,7:1, а на коралле нужен был бы тёмный;
#: * разделительная черта (`QFrame` с формой `HLine` = 4 и `VLine` = 5,
#:   панели календаря) — цветом плашки: простая черта берёт цвет текста,
#:   и белая линия резала окно пополам.
#:
#: ⚠️ Таблицы — здесь, а не палитрой класса (`setPalette(…,
#: "QAbstractItemView")`): при любой таблице стилей приложения поле таблицы
#: перестаёт наследовать палитру таблицы и берёт общую — строки легли бы
#: на цвет полей ввода (снимок 25.12.2026).
#:
#: ⚠️ Подсказка (`QToolTip`) — тоже здесь: при любой таблице стилей приложения
#: Qt рисует подсказки своим бледно-жёлтым фоном, а не `ToolTipBase` палитры.
#: Светлый текст на нём не читался (снимок владельца 25.12.2026 21:06).
#: Фон темнее полей: у подсказок тревожных строк текст красный (свой стиль
#: строки), и на #3b3a40 он давал 3,5:1, на #19181d — 5,5:1.
_DARK_SHEET = (
    "QToolTip { background-color: #19181d; color: #fffeff; border: 1px solid #4b4a4f;"
    " padding: 3px; }"
    "QPushButton:default:enabled:!flat { background-color: #fe817f; color: #2a1213; }"
    "QToolBar QToolButton:checked:enabled { background-color: #50272b; color: #ff7e7c; }"
    "QAbstractItemView { background-color: #252429; alternate-background-color: #29282e;"
    " selection-background-color: #382226; selection-color: #fffeff; }"
    'QFrame[frameShape="4"], QFrame[frameShape="5"] { color: #3b3a40; }'
)

#: То же для светлой (системной) палитры. Системный `#bebebe` на сером фоне
#: окна `#efefef` давал 1,6:1 — неактивные поля окна настроек («С предельной
#: ценой», «Закрывать позицию в конце окна») почти не читались (снимок
#: 05.10.2026). `#5f5f5f` — 5,6:1 против 18:1 у живого чёрного.
_LIGHT_DISABLED_INK = "#5f5f5f"

#: Роли текста, которые красятся отдельно в выключенном состоянии.
_DISABLED_TEXT_ROLES = ("ButtonText", "WindowText", "Text")


def _light_palette(system: "QPalette") -> "QPalette":
    """Системная светлая палитра, у которой выключенный текст читается.

    Меняется только выключенный текст: всё остальное — как у системы.
    Возвращает копию — проверяется без подмены палитры общего приложения.
    """
    from PySide6.QtGui import QColor, QPalette  # noqa: PLC0415 — Qt после QT_API

    palette = QPalette(system)
    for name in _DISABLED_TEXT_ROLES:
        role = getattr(QPalette.ColorRole, name)
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(_LIGHT_DISABLED_INK))
    return palette


def _dark_palette() -> "QPalette":
    """Сама палитра, отдельно от её установки — чтобы её можно было проверить.

    Проверка цветов иначе требовала бы подменить палитру **общего на весь
    прогон** приложения Qt и вернуть её назад: сосед по процессу, которому
    достался промежуток, красился бы не тем. Функция, возвращающая палитру,
    проверяется без единого глобального изменения.
    """
    from PySide6.QtGui import QColor, QPalette  # noqa: PLC0415 — Qt поднимается
    # только внутри `main()`, после QT_QPA_PLATFORM; наверху он поднялся бы
    # при разборе ключей и при `--help`

    palette = QPalette()
    for name, colour in _DARK_ROLES:
        palette.setColor(getattr(QPalette.ColorRole, name), QColor(colour))
    for name, colour in _DARK_DISABLED_ROLES:
        palette.setColor(
            QPalette.ColorGroup.Disabled, getattr(QPalette.ColorRole, name), QColor(colour)
        )
    return palette


def _speak_utf8() -> None:
    """Заставить вывод принимать русский текст независимо от локали машины.

    ⚠️ **Пойманное живьём падение, замер 06.09.2026.** Собранная программа
    без переменной `LANG` падала на своей же первой строке:

        UnicodeEncodeError: 'ascii' codec can't encode characters
        in position 0-3: ordinal not in range(128)

    Python берёт кодировку вывода у локали, а весь текст этой программы
    русский. С `LANG` всё работало, без него нет — и это не экзотика:
    запуск из ярлыка рабочего стола, из планировщика заданий и внутри
    контейнера сплошь и рядом идёт с пустым окружением.

    `errors="replace"` намеренно: потерять букву в сообщении лучше,
    чем уронить программу на попытке его напечатать. Молчаливый отказ
    вывода хуже кривой буквы ровно один раз — когда сообщение было важным,
    а его не стало вовсе.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:  # поток подменён — например, тестом
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):  # поток без перенастройки — не беда
            pass


def _named_userdata(args: argparse.Namespace) -> pathlib.Path | None:
    """Папка данных этого запуска, если её назвали ключом `--db`; иначе `None`.

    Одна функция вместо двух копий одной строки (`main()` и `_run()`) — `D-041`.
    `None`, а не `database.parent` всегда, потому что `database.parent`
    и `userdata_dir()` совпадают в бою, но не в прогоне тестов:
    `tests/conftest.py::logs_go_to_a_temporary_folder` подменяет именно
    `userdata_dir()` (через `app.logs`/`app.runs`), а не то, что вернёт
    `market.default_db_path()`. Подставить `database.parent` безусловно
    значило бы обходить эту подмену стороной и писать лог и библиотеку
    шаблонов в боевую папку `userdata/` при каждом прямом (не через
    подпроцесс) вызове программы без `--db` — ровно та потеря, ради которой
    подмена и заведена.
    """
    named = getattr(args, "database", None)  # тесты зовут `_run` с голым Namespace
    return pathlib.Path(named).parent if named else None


def _start_logging(named_userdata: pathlib.Path | None) -> None:
    """Технический лог и сразу за ним лента «Отладка» — до всех веток.

    Лента ставится здесь, а не при сборке окна: строки, сказанные до окна
    (чтение настроек, подмены при сборке порта), иначе в неё не попали бы.
    Ветки без окна (`--fetch`, `--inspect`, `--runs`) её не читают, и цена
    этому — буфер не больше `debug_feed.BUFFER` строк. Модуль ленты PySide6
    не тянет (сторож в `tests/test_debug_panel.py`), ветки без экрана
    остаются без Qt.
    """
    from app.debug_feed import install  # noqa: PLC0415 — слои после разбора ключей
    from app.logs import setup_logging  # noqa: PLC0415 — слои после разбора ключей

    setup_logging(userdata=named_userdata)
    install()


def main(argv: list[str] | None = None) -> int:
    """Собрать и запустить программу. Возвращает код возврата процесса."""
    _speak_utf8()
    args = _arguments(argv)
    # ⚠️ Лог заводится **до всех веток**, включая загрузку истории и `--runs`:
    # они тоже пишут в логгеры. Без этой строки любое предупреждение любого
    # слоя летело владельцу счёта в консоль сырым текстом (`D-021`).
    # Здесь же встаёт чистка секретов — тем же вызовом, на все ветки сразу.
    from market import default_db_path  # noqa: PLC0415 — Qt не трогает

    # ⚠️ `database` — до первой строки лога, `named_userdata` — её адрес,
    # см. докстринг `_named_userdata` (`D-041`).
    named_userdata = _named_userdata(args)
    database = pathlib.Path(args.database) if args.database else default_db_path()
    _start_logging(named_userdata)

    if args.fetch or args.inspect or args.runs is not None:
        # ⚠️ Ветка стоит ДО первого касания Qt намеренно: загрузка истории
        # обязана работать на машине без экрана, а поднятый QApplication
        # без окна оставляет за собой процесс, который нечем закрыть.
        return _without_window(args)

    if args.snapshot:
        # Именно присвоение, а не `setdefault`: флаг «сделать снимок» сам
        # по себе означает «без экрана», а в окружении вполне может остаться
        # `wayland` от другого запуска — Qt поднимет нерабочий плагин и упадёт
        # ровно там, где этот режим должен быть самым надёжным.
        os.environ["QT_QPA_PLATFORM"] = "offscreen"

    # ⚠️ Замок «одна копия» стоит ЗДЕСЬ, **до первого касания Qt**, и это
    # `B-028`. Раньше он стоял после `QApplication` — ради того, чтобы отказ
    # можно было показать окном. Окном он показывается и отсюда (`_say_already_
    # running` строит окно сам), а вот обратное не работало: любая беда Qt —
    # не поднявшийся плагин платформы, отсутствующий экран, зависшее
    # подключение — съедала отказ целиком, и вторая копия молчала. Владелец
    # счёта поймал это живьём 06.09.2026: окна нет, вывода нет, Ctrl+C
    # не помогает. Молчание в этой программе — самостоятельный дефект.
    from app.single_instance import OneCopy, Purpose  # noqa: PLC0415 — слои

    single = OneCopy(database.parent)
    verdict = single.take(Purpose.WINDOW)
    if not verdict.taken:
        _say_already_running(verdict.trouble)
        return 1

    # ⚠️ До первого импорта qasync. См. шапку модуля, пункт 1.
    os.environ["QT_API"] = "pyside6"

    import qasync  # noqa: PLC0415 — после QT_API
    from PySide6.QtWidgets import QApplication  # noqa: PLC0415 — после QT_QPA_PLATFORM

    # Слой окна — тоже после QT_API: `ui/` тянет PySide6 за собой.
    from ui.version import version  # noqa: PLC0415

    application = QApplication(sys.argv[:1])
    application.setApplicationName("Терминал")
    application.setApplicationDisplayName("Терминал")
    application.setApplicationVersion(version())
    # См. шапку модуля, пункт 3: закрытие окна не останавливает цикл.
    application.setQuitOnLastWindowClosed(False)

    _dress_application(application, args)

    collect_in_main_thread(application)  # сборка мусора — в потоке окна, `B-057`

    loop = qasync.QEventLoop(application)
    asyncio.set_event_loop(loop)
    try:
        return loop.run_until_complete(
            _run(application, args, database, note=verdict.trouble)
        )
    finally:
        # Единственный выход из цикла. Второго входа не будет — см. пункт 4.
        loop.close()
        single.release()


def _without_window(args: argparse.Namespace) -> int:
    """Ветки, которые окна не открывают: `--runs`, `--inspect`, `--fetch`.

    ⚠️ Замок «одна копия» берёт **только загрузка**, и правило здесь одно:
    его берёт тот, кто пишет в папку данных (решение 0039).

    * `--runs` и `--inspect` только читают и печатают. Спросить «а что
      я вчера гонял», не закрывая окно, — обычное дело, и запрещать это
      значило бы наказать человека за предохранитель;
    * `--fetch` кладёт в базу тысячи свечей разом. Живой поток котировок
      будет её ждать, а таймаут `sqlite3` по умолчанию 5 секунд — то есть
      поток получит «database is locked» и потеряет минуты.

    Слои импортируются внутри, так же, как во всём модуле: они поднимаются
    после разбора ключей, а не при `--help`, и Qt при этом не трогается.
    """
    from app.fetch import run_from_arguments, show_inventory  # noqa: PLC0415
    from app.runs import show_runs  # noqa: PLC0415
    from app.single_instance import OneCopy, Purpose  # noqa: PLC0415
    from market import default_db_path  # noqa: PLC0415

    database = pathlib.Path(args.database) if args.database else default_db_path()
    if args.runs is not None:
        return show_runs(database, limit=args.runs, out=sys.stdout)
    if args.inspect:
        return show_inventory(database, args.inspect, out=sys.stdout)

    single = OneCopy(database.parent)
    verdict = single.take(Purpose.COMMAND)
    if verdict.trouble:  # занято — или папка замок держать не умеет
        print(verdict.trouble, file=sys.stderr)
    if not verdict.taken:
        return 1
    try:
        return run_from_arguments(args, database)
    finally:
        single.release()


def _say_already_running(text: str) -> None:
    """Сказать человеку, что программа уже запущена. Не кодом и не молчанием.

    Двумя путями сразу, потому что запускают двумя путями. Из консоли и из
    `Запустить.bat` человек видит stderr; двойным щелчком по значку — не
    видит ничего, и там нужно окно.

    ⚠️ **Порядок обязателен, и это `B-028`.** Печать идёт первой и с
    немедленным сбросом буфера, **до** любого касания Qt. Пока замок стоял
    после `QApplication`, беда Qt съедала отказ целиком: владелец счёта
    06.09.2026 увидел ни окна, ни строки, ни реакции на Ctrl+C, и решил,
    что программа сломана, — при том, что предохранитель сработал верно.

    ⚠️ Окно не показывается в режиме без экрана: модальное окно `offscreen`
    ждало бы нажатия вечно, то есть повесило бы прогон с `--shot`. И любой
    отказ Qt здесь глушится: отказ второй копии обязан остаться фразой,
    а не превратиться в трассировку поверх фразы.
    """
    print(text, file=sys.stderr, flush=True)
    if os.environ.get("QT_QPA_PLATFORM") in _SCREENLESS_PLATFORMS:
        return
    try:
        _show_already_running(text)
    except Exception:  # фраза уже напечатана; добить её трассировкой нечем
        log.exception("окно с отказом второй копии не показалось")


def _show_already_running(text: str) -> None:
    """То же самое окном — для запуска значком, где консоли нет.

    ⚠️ **Ctrl+C обязан работать, пока окно открыто.** Модальный `exec()` —
    это цикл событий Qt на языке C, и питон внутри него байткод не исполняет:
    обработчик сигнала не срабатывает, и нажатие в консоли не даёт ничего.
    Владелец счёта на это и напоролся. Отсюда таймер вхолостую: он возвращает
    управление питону двадцать раз в минуту, и Ctrl+C закрывает окно.

    `QApplication` создаётся здесь, если его ещё нет: замок берётся **до**
    Qt (см. `main`), и на этом пути приложения может не существовать вовсе.
    """
    from PySide6.QtCore import QTimer  # noqa: PLC0415 — после QT_QPA_PLATFORM
    from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: PLC0415

    application = QApplication.instance() or QApplication(sys.argv[:1])
    box = QMessageBox()
    box.setIcon(QMessageBox.Icon.Information)
    box.setWindowTitle("Терминал уже запущен")
    box.setText(text)
    heartbeat = QTimer(box)
    heartbeat.timeout.connect(lambda: None)
    heartbeat.start(200)
    try:
        signal.signal(signal.SIGINT, lambda *_: box.close())
    except (ValueError, OSError):  # не главный поток или система не даёт
        pass
    # ⚠️ Ссылка на приложение живёт до конца показа намеренно: без неё
    # сборщик мусора вправе убрать только что созданный `QApplication`
    # прямо под открытым окном.
    assert application is not None
    box.exec()
    heartbeat.stop()


async def _run(
    application,
    args: argparse.Namespace,
    database: pathlib.Path,
    *,
    note: str = "",
) -> int:
    """Главная корутина: сборка, работа, завершение. Всё внутри неё.

    ⚠️ Порт получает **две** проводки наружу, и обе делаются здесь, а не
    внутри него: чем спрашивать у биржи карточку инструмента
    (`HistoryPort.attach_exchange`) и чем включать поток котировок
    (`_live_feed`). В порт они не встроены намеренно — порт, ходящий в сеть
    сам, потащил бы туда каждую проверку, которая его собирает: девять секунд
    ожидания на проверку и красный прогон на машине без интернета.

    Цена отсутствия первой проводки названа замером: в движок уходит
    умолчание 1 ₽ за пункт, верное для одного контракта из шести (`B-021`).
    По `RIU6` итог занижен в 1,74 раза, по `BRV6` — в 869 раз, и ошибка
    тихая: список сделок тот же самый, деньги другие.
    """
    # Все пять — после того, как `main()` выставил QT_API и QT_QPA_PLATFORM.
    from app.port import HistoryPort  # noqa: PLC0415
    from app.userdata_notice import missing_data_notice  # noqa: PLC0415
    from broker.redaction import scrub  # noqa: PLC0415
    from market import MarketWorker  # noqa: PLC0415
    from ui.models import DecisionLevel  # noqa: PLC0415

    if not _database_ready(database, _named_userdata(args)):  # см. её докстринг, D-041/D-129
        return 1
    missing = missing_data_notice(database)  # до чтения настроек — шапка модуля, D-080
    store, loaded, values, depth = _stored_settings(database.parent, args)

    # ⚠️ Чистка секретов ставится ЗДЕСЬ, при сборке, а не внутри слоя данных.
    # `market/` не имеет права импортировать `broker/` (ARCHITECTURE.md §2),
    # и своими силами он знает только формы токена — `Bearer …`, поля `*_token`,
    # голый JWT. Реестр живых значений принадлежит `broker/`, и без этой строки
    # работает только второй рубеж. Путь, ради которого это делается, реальный:
    # причина решения может прийти из отказа исполнителя, а `engine/` кладёт
    # в строку журнала текст исключения целиком.
    worker = MarketWorker(database, sanitize=scrub)
    #: Порт может не появиться вовсе — если база не открылась. `finally` ниже
    #: обязан это различать, иначе на негодной базе завершение падает само.
    port: HistoryPort | None = None
    live: LiveLink | None = None
    try:
        # ⚠️ Всё, что ниже, стоит ВНУТРИ `try` намеренно. Раньше открытие базы
        # и сборка окна стояли до него: база, оказавшаяся не базой (чужой файл,
        # обрывок загрузки, база от более новой сборки), давала владельцу счёта
        # трассировку вместо фразы, а поток данных оставался незакрытым
        # с открытым соединением SQLite.
        #
        # ⚠️ Это **проверка**, а не условие работы (`B-029`): файл на месте —
        # отказать вслух, если он не база; файла нет — не создавать зря, окно
        # скажет «базы нет», а не «в базе нет свечей». Базу заведёт сам поток
        # данных, когда она понадобится (`MarketWorker._ready_store`).
        if database.exists() and not await _open_database(worker, database):
            return 1

        # ⚠️ Та же чистка, что у слоя данных, и **тем же именем** во всех трёх
        # местах. У текста журнала четыре выхода — ячейка таблицы, подсказка,
        # строка состояния окна и выгрузка в файл, — и в базу он не заходит
        # ни разу: в окно его везут сигналы порта. Рубеж на границе ставит
        # порт (`HistoryPort._send`), второй рубеж — выгрузка. Три разных
        # чистки на три места разошлись бы молча.
        port = HistoryPort(worker, values=values, days=depth,
                           until=args.until, sanitize=scrub)
        port.attach_exchange(worker.point_value)

        window = _main_window(port, scrub, missing, database.parent)

        closed = asyncio.Event()
        application.lastWindowClosed.connect(closed.set)
        _on_interrupt(closed)

        _announce(port, database, missing=missing, level=DecisionLevel.WARNING)
        await _restore_halt(port, database)
        _wire_settings_and_log(
            port, store, loaded, values, _named_userdata(args), level=DecisionLevel.WARNING)
        if note:  # папка данных не держит замок «одна копия» (решение 0039)
            port.note("Один экземпляр программы", note, DecisionLevel.WARNING)
        port.first_run("запуск программы")
        window.show()
        live = _live_feed(port, worker, database.parent, values, args)
        if args.snapshot:
            return await _snapshot(application, window, port, _shot_wish(args))
        await closed.wait()
        return 0
    finally:
        await _close_live(live, port)
        if port is not None:
            await port.aclose()
        await worker.close()


async def _restore_halt(port: HistoryPort, database: pathlib.Path) -> None:
    """Поднять остановку робота, оставшуюся от прошлого запуска.

    ⚠️ **До первого прогона и до показа окна.** Робот, вставший вчера
    по дневному лимиту или на неизвестном исходе команды брокеру, обязан
    остаться остановленным. До 07.09.2026 перезапуск программы снимал запрет
    молча (`D-043`) — а перезапуск это первое, что делает человек, которому
    не дали кнопки: предохранитель отменялся тем самым движением, которым
    его пытались обойти.

    ⚠️ **Базы нет — вопроса нет.** Условие то же, что у открытия потока
    данных выше, и по той же причине: остановки в несуществующей базе быть
    не может, а сам вопрос **завёл бы файл** на чистой машине (`B-029`,
    `MarketWorker._ready_store`).

    Отдельной функцией, а не двумя строками в `_run`: главная корутина стоит
    вплотную к пределу числа операторов (`PLR0915`), и довод про порядок
    вызова — не то, ради чего читают сборку программы.
    """
    if not database.exists():
        return
    await port.restore_halt()


def _database_ready(database: pathlib.Path, named_userdata: pathlib.Path | None) -> bool:
    """Всё, что зависит от места базы, — до сборки окна.

    Две вещи: окно шаблонов смотрит в ту же базу, что программа
    (`_templates_read_runs_from`), и папка данных готова к записи
    (`_userdata_ready`, отказ — фразой).

    :param named_userdata: `database.parent`, если папку данных назвали
        ключом `--db`; иначе `None` (см. `main()`, `D-041`/`D-129`).
    """
    _templates_read_runs_from(database, named_userdata)
    return _userdata_ready(database.parent)


def _templates_read_runs_from(
    database: pathlib.Path, named_userdata: pathlib.Path | None
) -> None:
    """Окно шаблонов читает прогоны и держит библиотеку там же, где запущена программа.

    Створку двери (`ui/backend.py`) вставляет `app/runs.py` при импорте,
    и ключа `--db` он не знает: без этой проводки при `--db FILE` статистика
    шаблонов читалась бы из базы по умолчанию, и человек решил бы, что набор
    не гонялся (`D-052`). Та же путаница ждала библиотеку шаблонов —
    `userdata`: она переезжала бы за базой при обычном запуске и оставалась
    в умолчании при `--db`, то есть у одного запуска получались бы две разные
    папки данных разом (решение 0003, `D-129`).

    `userdata` в створке переставляется, только когда `named_userdata` не
    пуст — то есть только когда `--db` действительно назвали. Без ключа
    исходная `_library` (`app/runs.py`) сама зовёт `userdata_dir()` при
    каждом обращении, и это то самое место, которое вправе подменить прогон
    тестов (`tests/conftest.py::logs_go_to_a_temporary_folder`). Переставить
    её безусловно на `database.parent` значило бы обходить эту подмену
    стороной при каждом запуске окна без `--db`.

    ⚠️ `app.runs` импортируется **здесь, первым**: створка ставится при его
    импорте, и импорт, случившийся позже этой замены, затёр бы её молча.
    """
    from app.runs import matching_runs  # noqa: PLC0415 — слои после QT_API
    from ui import backend  # noqa: PLC0415

    door = backend.current()
    if door is None:
        return
    if named_userdata is not None:
        backend.use(dataclasses.replace(
            door,
            runs=lambda sets: matching_runs(database, sets),
            userdata=lambda: named_userdata,
        ))
    else:
        backend.use(dataclasses.replace(
            door, runs=lambda sets: matching_runs(database, sets)
        ))


def _userdata_ready(userdata: pathlib.Path) -> bool:
    """Папка данных существует и в неё можно писать — иначе отказ фразой.

    Отказ видимый и окончательный: без места под базу и журналы программу
    запускать нельзя. Проба на запись обязательна — путь, уехавший на
    файловую систему только для чтения, потерял бы свечи и журнал сделок
    молча (`market/paths.py::ensure_userdata_dir`).
    """
    from market import ensure_userdata_dir  # noqa: PLC0415 — слои после QT_API

    try:
        ensure_userdata_dir(userdata)
    except OSError as error:
        print(str(error), file=sys.stderr)
        return False
    return True


def _stored_settings(
    userdata: pathlib.Path, args: argparse.Namespace
) -> tuple[SettingsStore, Loaded, Settings, int]:
    """Настройки с диска, поправки из командной строки и глубина показа.

    ⚠️ Настройки **читаются из файла**, а не создаются умолчаниями. До
    05.09.2026 здесь стояло `Settings()`: каждый запуск начинался с чистого
    листа, и подобранный владельцем счёта набор жил ровно до закрытия окна.

    Ключи командной строки перебивают файл, а не наоборот, и в файл не
    пишутся (`D-026`): человек, назвавший инструмент или глубину ключом,
    назвал их для этого запуска — переписывать ему настройки за это нельзя.
    """
    from app.settings_store import SettingsStore  # noqa: PLC0415 — слои
    # поднимаются после того, как `main()` выставил QT_API; здесь тот же приём,
    # что во всём модуле

    store = SettingsStore(userdata)
    loaded = store.load()
    values = loaded.values
    if args.symbol:
        values = values.replace(instrument=args.symbol)
    depth = args.days if args.days is not None else values.depth_days
    return store, loaded, values, depth


def _say_where_the_log_goes(port: HistoryPort, setup: LogSetup, *, level: DecisionLevel) -> None:
    """Сказать в журнале, куда пишется технический лог и что с ним не так.

    Молчание здесь дорого стоит в один день — в тот, когда лог понадобится:
    человек пойдёт искать его в папке, которую называл, а он всё это время
    писался в другую, потому что названная не открылась.
    """
    if setup.trouble:
        port.note("Технический журнал", setup.trouble, level)
    if setup.path is not None:
        port.note(
            "Технический журнал",
            f"Подробности работы пишутся в {setup.path}. Это не журнал сделок "
            "и не журнал решений — те лежат в базе и выгружаются кнопкой "
            "под таблицами.",
        )


def _announce(
    port: HistoryPort, database: pathlib.Path, *, missing: str = "", level: DecisionLevel
) -> None:
    """Строки старта (`HistoryPort.announce`) и — следом — о папке данных.

    Вторая пишется, если переменная папки данных задана и не действует
    (`market.paths.ignored_override`): человек, выставивший её, иначе
    искал бы базу и остановку робота не там. `database` — база этого запуска:
    названная ключом `--database`, она и называется в строке, а не папка
    по умолчанию (`D-124`). Рядом со строкой «База свечей», а не в
    `_wire_settings_and_log`: база к настройкам отношения не имеет.

    Третья — `missing`, «данных нет» (`app/userdata_notice.py`, `D-080`):
    та же фраза, что на плашке окна, уровнем INFO — на новой машине это
    обычный первый запуск, а не беда. Пусто — строки нет.
    """
    from market.paths import ignored_override  # noqa: PLC0415 — слои после разбора ключей

    port.announce(database)
    ignored = ignored_override(database)
    if ignored:
        log.warning("%s", ignored, extra={"panel": False})  # в ленте — строка журнала
        port.note("Папка данных", ignored, level)
    if missing:
        log.info("%s", missing, extra={"panel": False})  # в ленте — строка журнала
        port.note("Папка данных", missing)


def _main_window(
    port: HistoryPort, scrub: Callable[[str], str], missing: str, userdata: pathlib.Path
) -> MainWindow:
    """Окно программы — собранное, с плашкой «данных нет», но ещё не показанное.

    `settings=port.values`, а не прочитанное из файла (`B-050`): порт
    подменяет то, чего робот не умеет, и окно держит подменённое с первой
    секунды. `missing` — текст плашки (`app/userdata_notice.py`, `D-080`)
    или пусто. Прямой вызов метода окна из сборки — тот же приём, что
    `open_settings` у снимка (`_shot_of_dialog`).

    `scrub` — та же чистка и **под тем же именем**, что у слоя данных и порта
    в `_run`: одно имя на три места сверяет `tests/test_app_port.py`.

    Раскладка окна прошлого запуска — из `userdata/window.json`, после размера
    по умолчанию: иначе он затёр бы восстановленный.

    Отдельной функцией, а не тремя строками в `_run`: главная корутина стоит
    на пределе длины (`tests/test_function_size.py`) и числа операторов.
    """
    from app.debug_feed import install  # noqa: PLC0415 — слои после разбора ключей
    from ui.main_window import MainWindow  # noqa: PLC0415 — слои после QT_API

    # `install` повторный вызов не дублирует: отдаёт ленту, поставленную
    # в `_start_logging`, а при сборке мимо `main()` (проверки) ставит свою.
    window = MainWindow(port=port, settings=port.values, sanitize=scrub,  # B-050
                        debug=install())
    window.resize(1440, 900)
    window.restore_layout(userdata)
    window.show_missing_data(missing)
    return window


def _wire_settings_and_log(  # noqa: PLR0913 — шестой довод это папка лога: `named_userdata` (D-041)
    port: HistoryPort,
    store: SettingsStore,
    loaded: Loaded,
    values: Settings,
    named_userdata: pathlib.Path | None,
    *,
    level: DecisionLevel,
) -> None:
    """Всё, что связывает файл настроек и технический лог с портом.

    Порядок не произвольный, и каждый шаг стоит там, где стоит:

    1. **лог переезжает** в папку, названную в настройках, — до первой строки
       журнала. Вызов идемпотентный, обработчик на корне остаётся один
       (`app/logs.py`); позже начало сеанса писалось бы не туда, куда просил
       человек;
    2. **говорится, куда он уехал** — вместе с тем, что при этом не удалось;
    3. **говорится, что вышло при чтении** настроек — до первой записи,
       иначе она затрёт файл, о котором ещё не сказано ни слова;
    4. **включается запись** применённых настроек.

    Перед ними сборка зовёт `_announce`.

    `named_userdata` — умолчание запасной папки лога: `database.parent`,
    если папку данных назвали ключом `--db`, иначе `None`. Если названная
    в настройках папка не открылась, лог обязан уехать туда же, куда легла
    база этого запуска — но **только** когда её действительно назвали
    ключом; иначе умолчание обязано остаться пустым и дать `setup_logging`
    самому спросить `userdata_dir()` — то место, которое вправе подменить
    прогон тестов (`tests/conftest.py::logs_go_to_a_temporary_folder`).
    Подставить `database.parent` безусловно значило бы обходить эту подмену
    стороной при каждом запуске окна без `--db` (находка ревью, `D-041`).
    """
    from app.logs import setup_logging  # noqa: PLC0415 — слои после разбора ключей

    setup = setup_logging(values.log_directory, userdata=named_userdata)
    _say_where_the_log_goes(port, setup, level=level)
    _say_what_was_read(port, loaded, store, level=level)
    _keep_settings(port, store, loaded.values, level=level)


def _keep_settings(
    port: HistoryPort, store: SettingsStore, read: Settings, *, level: DecisionLevel
) -> None:
    """Записывать в файл настроек то, что порт велел записать, — и только это.

    Слушается `settings_to_file`, а не эхо `settings_applied`. Эхо уходит
    на каждое изменение, в том числе сделанное программой самой: ответ биржи
    о шаге цены и стоимости пункта, открытие окна настроек. Пока запись шла
    по эху, карточка биржи без единого нажатия меняла в файле владельца
    счёта `price_step`, `ruble_per_point_source` и дописывала ключи, которых
    в нём не было (находка аудитов 05.10.2026, обещание `B-050`: файл
    пишется только по действию человека). Порт шлёт сигнал на «ОК» и
    «Применить» человека и при переходе с истёкшего контракта — больше ни
    на что.

    На эхо здесь сообщается порту только новая глубина показа: она живёт
    в настройках программы, а не в настройках движка (`D-026`). Прогон
    следом порт заводит сам.

    `only` — какие поля взять из присланных (пусто — все); `over` — пары
    «поле, чем оно обязано быть в файле»: запись поверх другого значения
    не делается и говорится вслух. Так переход с истёкшего кода не пишет
    в файл инструмент, названный ключом `--symbol`, поверх файла владельца.

    ⚠️ Отказ записи не бросается, а становится строкой журнала. Слот Qt,
    из которого летит исключение, оставляет владельца счёта с трассировкой
    в консоли и молчащим окном.

    ⚠️ Пишется только **изменение**: `read` — то, что прочитано из файла,
    дальше — то, что записано последним.
    """
    kept = [read]

    def follow(values: Settings) -> None:
        port.set_depth(values.depth_days)

    def remember(
        values: Settings, only: tuple[str, ...], over: tuple[tuple[str, object], ...]
    ) -> None:
        if any(getattr(kept[0], name) != value for name, value in over):
            port.note(
                "Настройки не сохранены",
                "Программа сменила настройку сама, но в файле настроек стоит не то "
                "значение, поверх которого она это сделала (так бывает, когда "
                "инструмент назван ключом при запуске): в файле "
                + ", ".join(f"{getattr(kept[0], name)}, а не {value}" for name, value in over)
                + ". Файл оставлен как есть, смена действует до закрытия программы.",
            )
            return
        if only:
            wanted = dataclasses.replace(
                kept[0], **{name: getattr(values, name) for name in only}
            )
        else:
            wanted = port.for_file(values)
        if wanted == kept[0]:
            return
        # Без человека — только названные поля и только они: подмены при
        # чтении и ключи, которых в файле не было, остаются как есть.
        failure = store.patch(wanted, only) if only else store.save(wanted)
        if failure:
            port.note("Настройки не сохранены", failure, level)
            return
        kept[0] = wanted
        if only:
            # Запись без «ОК» человека — вслух и в обе стороны: об отказе
            # строкой выше, об успехе здесь. Строка о переходе с истёкшего
            # контракта результат записи не обещает (`HistoryPort._switch_to_current`).
            port.note("Настройки записаны в файл", store.patched(wanted, only))

    port.settings_applied.connect(follow)
    port.settings_to_file.connect(remember)


def _say_what_was_read(
    port: HistoryPort, loaded: Loaded, store: SettingsStore, *, level: DecisionLevel
) -> None:
    """Рассказать в журнале, что вышло при чтении файла настроек.

    Молчать нельзя ни в одном из случаев. Пропавшее поле, чужой ключ, файл
    от более новой сборки, отложенный в сторону обломок — всё это про деньги:
    настройка, вернувшаяся к умолчанию, меняет сделки, а владелец счёта
    об этом не узнает никак иначе.
    """
    # Строка про требование алгоритма, которое порт при запуске снял снова
    # (предельная цена без шага, З8), — вторая правда рядом с его строкой
    # «сейчас идёт „по рынку“». Говорит порт; здесь молчат об этом поле.
    overridden = {
        text for field, text in loaded.demanded
        if field in port.startup_substituted
    }
    for trouble in loaded.troubles:
        if trouble not in overridden:
            port.note("Настройки прочитаны не полностью", trouble, level)
    for note in loaded.notes:
        port.note("Настройки прочитаны", note)
    if not loaded.troubles and not loaded.notes:
        port.note(
            "Настройки прочитаны",
            f"Файл {store.path} прочитан целиком, все значения взяты из него.",
        )


async def _close_live(live: LiveLink | None, port: HistoryPort | None = None) -> None:
    """Снять живой поток и подключение к брокеру. Первыми в завершении.

    ⚠️ Порядок не произвольный: поток котировок пишет в базу, значит снимается
    раньше самой базы — иначе запись пойдёт в закрывающееся хранилище.
    Остаток завершения (прогон, потом база) стоит в `_run` на виду, потому что
    его порядок стережёт `tests/test_app_boundaries.py`, и стережёт по делу
    (решение 0005, п. 4).

    `None` — сборка до звена не дошла (база не открылась). Звено без
    подключения — обычное состояние, если кнопку не нажимали: закрывается
    ровно то, что было построено (`LiveLink.aclose`).

    Порт — **до** звена (`HistoryPort.closing`): связь, ждущая догрузки
    при запуске, иначе открылась бы, пока звено закрывается (B-116).
    """
    if port is not None:
        port.closing()
    if live is None:
        return
    await live.aclose()


def _live_feed(
    port: HistoryPort,
    worker: MarketWorker,
    userdata: pathlib.Path,
    values: Settings,
    args: argparse.Namespace,
) -> LiveLink:
    """Связь с брокером: по кнопке окна или ключу `--stream`. При сборке — проводка.

    ⚠️ Узкий срез задачи Э1-5. Поток пишет минутки в базу и обновляет
    график; **движок при этом не задействован вовсе** — ни решений, ни заявок.
    Чего срезу не хватает до настоящей работы, разобрано в минипланe Э1-5
    (§7, «Доведение среза»).

    Здесь не строится ни сессия, ни поток: они появляются при первом
    включении (`LiveLink`), и до него токен не трогается. Ключ `--stream`
    о брокере не знает ничего — он нажимает кнопку за человека тем же
    `port.stream(True)`, что и окно, поэтому отказ по ключу выглядит так же,
    как отказ по кнопке: строкой в журнале, а не трассировкой.

    ⚠️ Чистка секретов ставится **здесь, при сборке**, безусловно, а не
    в момент включения. Токена она не трогает и стоит дёшево, зато гарантия
    «до первого сетевого вызова» не зависит от того, каким путём этот вызов
    случится: сегодня единственный путь — поток, завтра — догрузка с биржи
    (миниплан §4.6). Покрываются и чужие логгеры, включая `websockets`:
    библиотека печатает заголовки рукопожатия на DEBUG, а среди них
    `Authorization: Bearer …` (проверено по исходнику 17.0.1). Уровень
    по умолчанию INFO, и без этой строки дыра закрыта случайностью настройки.
    """
    from app.live_feed import LiveLink  # noqa: PLC0415
    from broker import FOREIGN_LOGGERS, LOGGER_NAME, install_redaction  # noqa: PLC0415

    install_redaction((LOGGER_NAME, *FOREIGN_LOGGERS))
    link = LiveLink(
        port,
        worker,
        userdata=userdata,
        ticker=values.instrument,
        class_code=args.stream_class,
    )
    # ⚠️ Обе проводки разом, одной командой. Раздельные означали бы случай
    # «поток включается, но за сменой инструмента в окне не идёт» — это `B-020`:
    # тикер задавался при сборке, `apply_settings` его не трогал, и после смены
    # инструмента поток продолжал писать старый, молча.
    # `backfills`: каждое подключение догружает пропущенное по первой минуте
    # и отчитывается — первый ход подключения собирается после отчёта (B-116).
    port.attach_stream(link.switch, retarget=link.retarget, backfills=True)
    # Снимок счёта — порту (Э4 2г, `D-044`): без него бой не включается.
    # ⚠️ Здесь, до `port.stream(True)` ниже, и ни в каком другом месте: опрос
    # собирается при первом включении потока, после него получателя не
    # подменить (правка 9.1 гейта). Движкам снимок отдаёт порт и только у пары
    # боя — наблюдение денег счёта не получает (решение 0037).
    link.deliver_funds_to(port.account_read)
    # Сделки счёта у брокера (F-004, решение 0076): только чтение, пока есть связь.
    link.load_account_trades()
    # Бой (Э4 2в): чем собирать боевой исполнитель. Собирается он только
    # по команде окна «Включить бой» (`HistoryPort.set_live`), на сессии
    # этого же звена, — до неё к брокеру не уходит ни одной заявки.
    port.attach_live(link.desks())
    # Отказ брокера по токену — плашкой в окне, удачный обмен её снимает
    # (`app/token_banner.py`, `B-120`). Правило 13: робот заказчика стоял
    # с 03.12.2026, а сказано об этом было только в техническом логе.
    link.watch_token()
    if args.stream:
        port.stream(True)
    return link


async def _open_database(worker: MarketWorker, database: pathlib.Path) -> bool:
    """Открыть базу или сказать человеку, почему нельзя: консолью **и окном**.

    Решение 0076 п. 6. Отказ, ушедший только в консоль, на Windows не виден
    никому: сборка запускается значком, консоли у неё нет
    (`--windows-console-mode=attach`), и человек видит, что программа просто
    не открылась, — после замены файлов новой версией это выглядит как потеря
    всей истории. Окно говорит, что случилось, где файл и что делать.

    Лог получает отказ с трассировкой: фраза — человеку, причина — тому, кто
    будет разбирать техлог.
    """
    try:
        await worker.open()
    except Exception as error:
        text = _unreadable(database, error)
        print(text, file=sys.stderr, flush=True)
        log.error("база %s не открылась", database, exc_info=error)
        await _show_refusal("Терминал: база не открылась", text)
        return False
    return True


async def _show_refusal(title: str, text: str) -> None:
    """Показать отказ окном, если есть экран. Не вышло — строка в лог.

    ⚠️ На платформе без экрана окна нет: ждать его закрытия было бы вечно,
    и прогон `--shot` повис бы. Фраза к этому моменту уже в консоли.
    """
    if os.environ.get("QT_QPA_PLATFORM") in _SCREENLESS_PLATFORMS:
        return
    try:
        await _refusal_window(title, text)
    except Exception:  # фраза уже напечатана; добить её трассировкой нечем
        log.exception("окно с отказом «%s» не показалось", title)


async def _refusal_window(title: str, text: str) -> None:
    """Окно отказа внутри цикла: показ без `exec()`, ожидание закрытия через `await`.

    ⚠️ Модальный `exec()` здесь нельзя — `B-026`: он открыл бы вложенный цикл
    Qt изнутри шага корутины (см. `_snapshot`). Таймер вхолостую и Ctrl+C —
    как у `_show_already_running`: питон получает слово, и Ctrl+C закрывает окно.
    """
    from PySide6 import QtCore, QtWidgets  # noqa: PLC0415 — после QT_QPA_PLATFORM

    box = QtWidgets.QMessageBox()
    box.setIcon(QtWidgets.QMessageBox.Icon.Critical)
    box.setWindowTitle(title)
    box.setText(text)
    closed: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    def done(*_: object) -> None:
        if not closed.done():
            closed.set_result(None)

    box.finished.connect(done)
    heartbeat = QtCore.QTimer()
    heartbeat.timeout.connect(lambda: None)
    heartbeat.start(200)
    previous = signal.getsignal(signal.SIGINT)
    try:
        signal.signal(signal.SIGINT, lambda *_: box.close())
    except (ValueError, OSError):  # не главный поток или система не даёт
        previous = None
    try:
        box.open()
        await closed
    finally:
        heartbeat.stop()
        if previous is not None:  # Ctrl+C снова принадлежит тому, кому принадлежал
            signal.signal(signal.SIGINT, previous)


def _unreadable(database: pathlib.Path, error: Exception) -> str:
    """Почему база не открылась — фразой, а не трассировкой.

    Тот же разговор, что ведёт порт при отсутствии базы: назван файл, названа
    причина, сказано, что делать. Код и тип исключения сюда не выносятся —
    `file is not a database` владельцу счёта не говорит ничего.

    ⚠️ Совета «уберите файл» здесь нет: битая база или база от новой версии —
    это журналы сделок, и удалённые они не возвращаются. Совет — вернуть
    копию, снятую перед обновлением (`market.backups_of`), если она есть.
    """
    from market import StoreRefused, backups_of  # noqa: PLC0415 — слои после разбора ключей

    if isinstance(error, StoreRefused):  # что случилось и что делать — уже в тексте
        return f"{error}\nПрограмма не запущена."
    if isinstance(error, sqlite3.DatabaseError):
        why = (
            "это не база свечей «Терминала»: файл существует, но прочитать его "
            "как базу не удалось. Возможно, выбран не тот файл или база "
            "повреждена"
        )
    else:
        why = str(error)
    copies = backups_of(database)
    back = (
        "Рядом лежит копия, снятая перед последним обновлением программы: "
        f"{copies[0].name}. Чтобы вернуть её, закройте программу, переложите "
        f"{database.name} в другую папку и переименуйте копию в {database.name}."
        if copies else
        "Если это ваша база, верните её из резервной копии папки с данными; "
        "если выбран не тот файл — укажите другой ключом --db."
    )
    return (
        f"Не удалось открыть базу свечей {database}: {why}.\n"
        "Программа не запущена. Не удаляйте файл: если это ваша база, в нём "
        f"журналы сделок. {back}"
    )


async def _snapshot(
    application: QApplication, window: MainWindow, port: HistoryPort, shot: _Shot
) -> int:
    """Сохранить вид окна в файл. Работает на машине без экрана.

    ⚠️ `_Shot.what` снимает не только главное окно, и заведён он по цене дефекта.
    Пустой список алгоритмов и указание «выберите один из списка», выбирать
    в котором было не из чего, дожили до владельца счёта 09.09.2026 потому,
    что проверялись снимками из `tools/demo.py`, **где каталог подаётся
    диалогу прямо в конструктор**. Настоящая дорога — порт, сигнал, окно —
    снимком не проверялась ни разу. Правило 12 `CLAUDE.md`: проверка идёт
    тем путём, которым пойдёт человек.
    """
    await port.wait()
    # Прогон рассылает сигналы; окну надо дать их разобрать и разложить
    # виджеты, иначе снимок получится с недорисованным графиком.
    #
    # ⚠️ `application.processEvents()` здесь не зовётся — `D-072`. Цикл
    # asyncio под qasync и есть цикл Qt (`QApplication.exec()`,
    # `qasync.QEventLoop.run_forever`): каждый `await` уже отдаёт ему
    # управление, и виджеты раскладываются без ручной прокрутки очереди.
    # Прямой вызов открывал бы **вложенный** цикл Qt изнутри шага корутины —
    # ту же мину, что и `B-026`: соседняя задача, которой Qt даёт слово
    # из вложенного цикла, получает `RuntimeError: Cannot enter into task…`,
    # потому что эта корутина в этот момент сама числится текущей задачей.
    # Замер, что мина настоящая: `asyncio.ensure_future` соседа рядом
    # с `QTimer.singleShot(0, ...)`, открывающим вложенный `QEventLoop`
    # во время снимка, ронял соседа ровно так, с `processEvents()`
    # на месте, и переставал ронять без него.
    for _ in range(3):
        await asyncio.sleep(0)
    shot.target.parent.mkdir(parents=True, exist_ok=True)
    picture = window.grab() if shot.what == "window" else _shot_of_dialog(
        application, window, shot.what, tab=shot.tab
    )
    if picture is None:
        print(
            f"не удалось снять окно «{shot.what}»: программа его не открыла. "
            "Если это окно выбора алгоритма — вероятнее всего кнопка выбора "
            "выключена, потому что каталог алгоритмов до окна не доехал",
            file=sys.stderr,
        )
        return 1
    # Результат `save()` обязателен к проверке: он возвращает False молча —
    # например, когда по расширению не удалось понять формат. Отчёт,
    # сообщающий «сохранено» там, где файла нет, хуже отсутствующего.
    if not picture.save(str(shot.target)):
        print(
            f"не удалось сохранить снимок в {shot.target}. Проверьте расширение "
            "файла (.png) и права на каталог",
            file=sys.stderr,
        )
        return 1
    print(f"снимок сохранён: {shot.target.resolve()}")
    return 0


def _shot_of_dialog(
    application: QApplication, window: MainWindow, what: str, *, tab: str = ""
) -> QPixmap | None:
    """Снимок окна, которое программа открывает **сама**, а не мы за неё.

    Ни один диалог здесь не строится. Открывается настоящее окно настроек
    (`MainWindow.open_settings`), а окно выбора — **щелчком по той самой
    кнопке**, которую жмёт человек. Поэтому снимок доказывает и то, что
    каталог доехал, и то, что кнопка не выключена: выключенная `click()`
    не срабатывает вовсе (`QAbstractButton::click` выходит на неактивной
    кнопке), окно не откроется, и снимка не будет — отказом, а не пустой
    картинкой.

    Возврат `None` означает «окно не открылось», и молчать об этом нельзя:
    файл, сохранённый с главным окном вместо запрошенного, — это ровно тот
    подложный снимок, из-за которого дефект и дожил до владельца счёта.

    ⚠️ Работа идёт таймерами, потому что `exec()` крутит **свой** цикл
    событий: изнутри него до нас управление не вернётся, и снять окно можно
    только тем, что исполнится в этом же цикле.
    """
    from PySide6.QtCore import QTimer  # noqa: PLC0415 — слои Qt после QT_API

    from ui.settings_dialog import SettingsDialog  # noqa: PLC0415 — то же

    taken: list[QPixmap] = []

    def take_the_topmost() -> None:
        """Снять самое верхнее модальное окно и закрыть его."""
        top = application.activeModalWidget()
        if top is None:
            return
        taken.append(top.grab())
        top.close()

    def inside_the_settings() -> None:
        """Мы внутри цикла окна настроек: снять его либо пойти глубже.

        ⚠️ Проверка типа — не про подписи. Наверху могло оказаться не то
        окно (предупреждение, подтверждение), и снимок такого под именем
        «настройки» был бы подлогом того же рода, что и снимок из демонстрации.
        """
        dialog = application.activeModalWidget()
        if not isinstance(dialog, SettingsDialog):
            return
        if tab and (page := dialog.page_of(tab)) is not None:
            dialog.tabs.setCurrentWidget(page)
        if what == "algorithm":
            QTimer.singleShot(_SHOT_PAUSE_MS, take_the_topmost)
            dialog.algorithm_button.click()
        else:
            taken.append(dialog.grab())
        dialog.close()

    QTimer.singleShot(_SHOT_PAUSE_MS, inside_the_settings)
    window.open_settings()
    return taken[0] if taken else None


def _on_interrupt(closed: asyncio.Event) -> None:
    """Ctrl+C в консоли — такое же завершение, как закрытие окна.

    Обработчик ставится через `signal.signal`, а не `loop.add_signal_handler`:
    цикл здесь не обычный asyncio, и на Windows второго способа нет вовсе.
    Питон исполнит обработчик между байткодами — часы в окне тикают раз
    в секунду, значит ждать дольше секунды не придётся.
    """
    try:
        signal.signal(signal.SIGINT, lambda *_: closed.set())
    except (ValueError, OSError):  # не главный поток или система не даёт
        return


if __name__ == "__main__":
    raise SystemExit(main())
