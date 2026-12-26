"""Общая обвязка тестов.

Прогон **безэкранный по построению**: Qt поднимается на платформе `offscreen`,
а `DISPLAY` и `WAYLAND_DISPLAY` убираются из окружения совсем. Обе правки
делаются до создания `QApplication` и до первого импорта виджетов — после
уже поздно, Qt выбирает платформу один раз и молча упадёт с
`could not connect to display`.

Убирается именно экран, а не только имя платформы, и причина не в опрятности:
машина владельца счёта и докерхост CI обязаны давать **один и тот же
результат**. Пока `DISPLAY` на месте, это две разные машины, и место, втихую
понадеявшееся на экран, зеленеет здесь и падает там (`B-033`).

Здесь же — **громкий пропуск**. Тесты сверки с эталоном пропускаются, когда
архива `reference/` нет (в свежем клоне его не будет: гигиена репозитория),
и `pytest` при этом остаётся зелёным. Утверждение «20 021 свеча совпала
построчно» в таком прогоне не проверено ничем, а выглядит прогон так же,
как проверенный. Поэтому пропуски выводятся отдельной строкой в сводке,
без ключа `-rs`.

Четыре сторожа прогона в целом
------------------------------
**Сеть закрыта** (`no_internet`, `D-020`). 05.09.2026 первая редакция отката
догрузки молча скачала 55 настоящих минуток MXU6 с биржи — при зелёном
прогоне. Тест, тихо сходивший в интернет, проверяет не то, что написано
в его имени: он зависит от того, работает ли сеть, что сегодня отдаёт биржа
и не упёрлись ли мы в ограничение частоты. Кому в сеть можно — перечислено
поимённо в `INTERNET_ALLOWED`, с причиной на каждого.

**Экрана нет ни у кого** (`no_screen_for_children`, `the_run_stays_screenless`,
`B-033`). Владелец счёта 06.09.2026: «заебали эти куча окон». Один тест
поднимал настоящий `QApplication` на `xcb`, платформа у живого приложения
не меняется — и все тесты `ui/`, доставшиеся тому же воркеру, рисовали окна
на его столе. Тот же шаг на машине без монитора убивал воркер целиком.
⚠️ Исключений **нет ни для кого**, и это не строгость, а честность: список
«кому можно» здесь был, и работать он не мог — см. пометку у сторожей.

**Технический лог уезжает во временную папку** (`logs_go_to_a_temporary_folder`).
Прогон писал в `userdata/logs/terminal.log` — тот самый файл, по которому
владелец счёта разбирает обрыв связи. Секретов там не было (аудит `/risk`
05.09.2026: ноль совпадений на `Bearer` и `*_token`), вред другой: 170 КБ
строк вида `/tmp/pytest-of-mvv/...` **вытесняют ротацией** настоящие записи,
и разобрать по логу нечего.

**База владельца счёта закрыта** (`OWNERS_DATA`, `owners_database_stays_closed`).
25.12.2026 в 23:06 МСК повседневный прогон открыл `userdata/candles.sqlite3`
новой сборкой и поднял её схему — два теста окна шаблонов дошли до створки
по умолчанию (`app/runs.py`). Теперь `sqlite3.connect` по любому файлу
в `userdata/` рабочей копии отказывает до открытия; копию (`shutil.copy2`)
сторож не трогает.

Уборка за Qt
------------
**Отложенные удаления исполняются** (`deferred_deletions_are_carried_out`,
`D-083`). `deleteLater()` кладёт событие в очередь, а `processEvents()`,
которым эта уборка написана по файлам, очередь `DeferredDelete` не разбирает.
Замер 06.09.2026: **117 035 живых виджетов** в пике последовательного прогона,
110 400 из них — от одного файла. «Убранный» виджет продолжает получать
глобальные события Qt и уезжает в чужой тест, то есть это связанность
по правилу 14, а не мусор в памяти.
"""

from __future__ import annotations

import asyncio
import gc
import importlib
import os
import pathlib
import socket
import sqlite3
import subprocess
import sys
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from typing import Any, Final

import pytest

#: Платформы Qt, на которых окно на экране появиться не может.
#: `offscreen` рисует в память, `minimal` не рисует вовсе.
SCREENLESS_PLATFORMS: Final[frozenset[str]] = frozenset({"offscreen", "minimal"})

# ⚠️ **Присвоение, а не `setdefault`, и это `B-033`.** `setdefault` молчит,
# когда переменная уже выставлена: человек с `QT_QPA_PLATFORM=xcb` в своём
# окружении получал прогон на настоящем экране и не знал об этом.
os.environ["QT_QPA_PLATFORM"] = "offscreen"

# ⚠️ Экран убирается **из окружения целиком**, а не заменяется платформой.
# Довод — второй вопрос владельца счёта 06.09.2026: «как я при CI/CD буду
# запускать, там будет докерхост и там не будет монитора». Пока `DISPLAY`
# на месте, машина разработчика и докерхост — две разные машины: место,
# втихую понадеявшееся на экран, здесь зеленеет, а там падает. Без `DISPLAY`
# стол ведёт себя как контейнер, и такое место падает **у нас**.
#
# Это не украшение. Замер 06.09.2026: полный прогон без `DISPLAY` ронял
# воркер целиком (`Fatal Python error: Aborted`) на тесте, который с экраном
# проходил, — на `test_the_refusal_is_shown_by_a_window_not_only_by_the_console`.
# Расхождение двух машин было ровно в одном тесте, и найти его иначе было
# нечем.
#
# Убирается до первого касания Qt: плагин платформы читает эти переменные
# один раз, при создании `QApplication`, и после уже поздно.
for _screen in ("DISPLAY", "WAYLAND_DISPLAY"):
    os.environ.pop(_screen, None)

# Снимок экрана и разметка не должны зависеть от масштаба системы, иначе один
# и тот же тест даёт разные размеры виджетов на разных машинах.
os.environ.setdefault("QT_SCALE_FACTOR", "1")


#: Подстроки в имени файла, по которым тест считается сверкой с эталоном.
#: Пропуск такого теста — не мелочь: без него зелёный прогон ничего
#: не говорит о совпадении с прототипом.
PARITY_MARKERS = ("reference_parity", "parity")


# `exitstatus` и `config` не нужны, но подпись хука задана pytest целиком.
def pytest_terminal_summary(terminalreporter, exitstatus, config) -> None:
    """Отдельная строка о пропущенном — в каждой сводке, без ключей.

    Пропуск обязан быть виден: «прогон зелёный» и «всё проверено» — разные
    утверждения, и различает их только эта строка.
    """
    skipped = terminalreporter.stats.get("skipped", [])
    if not skipped:
        return

    parity_skips = [
        report for report in skipped
        if any(marker in str(getattr(report, "nodeid", "")) for marker in PARITY_MARKERS)
    ]
    terminalreporter.write_sep("=", "ПРОПУЩЕНО", yellow=True)
    for report in skipped:
        reason = report.longrepr[2] if isinstance(report.longrepr, tuple) else ""
        terminalreporter.write_line(f"  {report.nodeid}: {reason}")
    if parity_skips:
        terminalreporter.write_line(
            f"  ⚠️ из них сверок с эталоном: {len(parity_skips)}. Совпадение с прототипом "
            "в этом прогоне НЕ проверено — зелёный цвет о нём ничего не говорит",
            yellow=True,
        )


# ------------------------------------------------- сеть закрыта (`D-020`)

#: Наполнение базы минутками с биржи для сверки с эталоном включается
#: **руками** и только на время наполнения:
#: `TERMINAL_ISS_NETWORK=1 .venv/bin/pytest tests/test_market_reference_parity.py`.
#: Признак заведён не здесь, а в самом файле сверки, и живёт там с начала:
#: обычный прогон в сеть не ходит и без всякого сторожа.
FILLING_THE_CACHE: Final[bool] = os.environ.get("TERMINAL_ISS_NETWORK") == "1"

#: Кому в прогоне тестов можно в настоящую сеть — **поимённо и с причиной**.
#: Ключ — начало `nodeid`: либо файл целиком (`tests/x.py`), либо один тест
#: (`tests/x.py::test_y`). Значение — зачем, словами для человека.
#:
#: ⚠️ При обычном запуске список **пуст**, и это проверяемое утверждение,
#: а не умолчание: сегодня в интернет не ходит ни один тест проекта. Строка
#: сюда добавляется осознанно и видна в обзоре правки — в отличие от пометки
#: внутри файла, которую ставит себе сам автор теста. Так уже было: `D-020`
#: начался с теста, про который никто не знал, что он ходит на биржу.
#:
#: Единственное исключение открывается переменной окружения, то есть
#: не открыто никогда, пока его не открыли руками, — и открывается ровно
#: на один файл, а не на прогон.
#:
#: Протухшую строку ловит `tests/test_conftest_guards.py`: имя, которого
#: в дереве нет, — это разрешение, выданное неизвестно кому.
INTERNET_ALLOWED: Final[dict[str, str]] = {
    "tests/test_market_reference_parity.py": (
        "наполнение базы минутками с биржи под сверку с эталоном; "
        "включается руками через TERMINAL_ISS_NETWORK=1"
    ),
} if FILLING_THE_CACHE else {}

#: Адреса, до которых пускают всегда: та же машина.
#: Локальный сервер поднимают проверки потока котировок
#: (`tests/test_broker_stream.py`, `tests/test_app_live_feed.py`) — это
#: не интернет, а способ проверить разбор кадров на настоящем сокете.
#:
#: Пустая строка и `0.0.0.0` — это привязка к порту, а не соединение;
#: собственное имя машины нужно чужим библиотекам (Qt, D-Bus) при опросе
#: окружения, и разрешено оно только для **разбора имени**: соединение
#: по адресу, в который оно разрешится, сторож проверит отдельно.
LOOPBACK: Final[frozenset[str]] = frozenset({
    "",
    "0.0.0.0",
    "::",
    "::1",
    "127.0.0.1",
    "localhost",
    "localhost.localdomain",
    socket.gethostname(),
})


def named_in(nodeid: str, allowed: Iterable[str]) -> bool:
    """Тест назван в списке разрешений — целиком, а не по началу строки.

    ⚠️ Сравнение по границе, а не `startswith`, и это находка ревью
    06.09.2026. Ключ списка — либо файл (`tests/x.py`), либо один тест
    (`tests/x.py::test_y`); голое `nodeid.startswith(name)` выдавало
    разрешение, выписанное `tests/test_app_main.py`, ещё и
    `tests/test_app_main_extra.py`, а разрешение на `::test_load` —
    заодно `::test_load_twice`. Молча и в ту сторону, в которую ошибаться
    нельзя: список открывает доступ, а не закрывает.

    Разделителей два, и оба обязательны. `::` отделяет тест от файла;
    `[` — набор параметров у параметризованного теста, без него разрешение
    на `test_y` не покрыло бы `test_y[случай]`, ради которого и выдавалось.
    """
    for name in allowed:
        if nodeid == name or nodeid.startswith((f"{name}::", f"{name}[")):
            return True
    return False


class WentOutside(BaseException):
    """Тест попытался выйти в настоящую сеть.

    ⚠️ Наследник `BaseException`, а не `Exception`, и это не педантизм.
    Разбираемый код ловит широко и по делу: `HistoryPort._pass` держит
    `except Exception`, чтобы окно не падало вместе с прогоном,
    `LiveObserver._ride` — чтобы беда в роботе не уносила весь проход.
    Отказ-наследник `Exception` они оба проглотили бы и превратили
    в строку «прогон не удался»; тест при этом остался бы зелёным или
    покраснел бы **не по той причине**, а сторож молчал бы ровно там,
    где он нужен. Тем же приёмом пользуется сам pytest: его собственные
    `Failed` и `Skipped` — тоже `BaseException`.
    """


def _local(host: object) -> bool:
    """Адрес указывает на эту же машину и наружу не идёт."""
    if host is None:
        return True
    if isinstance(host, bytes):
        host = host.decode("utf-8", "replace")
    if not isinstance(host, str):
        return False
    return host in LOOPBACK or host.startswith("127.")


def _host_of(address: object) -> object:
    """Хост из того, что дают `connect` и `connect_ex`.

    Адрес приходит тремя видами: пара `(host, port)` для IPv4, четвёрка
    для IPv6 и строка либо `bytes` для сокета файловой системы (AF_UNIX).
    Последний — это Qt, D-Bus и прочая местная машинерия: наружу он
    не ведёт по устройству, поэтому и считается своим (`None`).
    """
    if isinstance(address, (str, bytes)):
        return None  # AF_UNIX: путь в файловой системе, а не сеть
    if isinstance(address, Sequence) and address:
        return address[0]
    return address


@pytest.fixture(autouse=True)
def no_internet(request: pytest.FixtureRequest, monkeypatch) -> None:
    """Настоящая сеть закрыта на весь прогон, кроме названных поимённо.

    ⚠️ Ставится на `socket`, а не на `httpx`. Библиотек, умеющих в сеть,
    в проекте три (`httpx` синхронный, `httpx` асинхронный, `websockets`),
    и все три в конце концов зовут `socket.socket.connect`: асинхронный
    цикл событий делает это внутри `sock_connect`, а `socket.create_connection`
    и `http.client` — напрямую. Сторож на одной библиотеке пропустил бы
    две другие, и первый же тест на потоке котировок ушёл бы наружу молча.

    Разрешение имён закрыто отдельно (`getaddrinfo`): без него отказ приходил
    бы не отсюда, а из чужого кода — сообщением «сервер не отвечает», по
    которому не догадаться, что тест вообще куда-то шёл.

    **Чего сторож не закрывает, сказано вслух.** Первое — отдельный процесс:
    тесты, запускающие программу через `subprocess`, живут в своём
    интерпретаторе, и подмена сюда не доезжает; корень этого не в обвязке,
    а в том, что ключ `--db` переносит базу, а лог оставляет в умолчании
    (`BACKLOG.md`, `D-041`). Второе — датаграммы: `sendto` без соединения
    сторож не смотрит. Ни один слой проекта UDP не пользуется, и заводить
    сторожа впрок значит стеречь то, чего нет.
    """
    nodeid = request.node.nodeid
    if named_in(nodeid, INTERNET_ALLOWED):
        return

    # Подписи снятого берутся как есть: пересказывать их значит спорить
    # с typeshed о видах адреса (пара, четвёрка, путь) там, где сторож
    # смотрит только на хост, а всё прочее передаёт дальше нетронутым.
    connect: Any = socket.socket.connect
    connect_ex: Any = socket.socket.connect_ex
    getaddrinfo: Any = socket.getaddrinfo

    def refuse(where: str, address: object) -> WentOutside:
        return WentOutside(
            f"{nodeid} пошёл в настоящую сеть: {where} на {address!r}. "
            "Тест, ходящий в интернет, проверяет заодно связь, биржу "
            "и ограничение частоты — и краснеет не по своей причине. "
            "Нужен настоящий обмен — впишите тест поимённо в "
            "INTERNET_ALLOWED (tests/conftest.py) и скажите зачем; "
            "во всех прочих случаях подменяйте транспорт."
        )

    def guarded_connect(self: socket.socket, address: object) -> None:
        if not _local(_host_of(address)):
            raise refuse("socket.connect", address)
        connect(self, address)

    def guarded_connect_ex(self: socket.socket, address: object) -> object:
        if not _local(_host_of(address)):
            raise refuse("socket.connect_ex", address)
        return connect_ex(self, address)

    def guarded_getaddrinfo(host: object, *rest: object, **named: object) -> object:
        if not _local(host):
            raise refuse("socket.getaddrinfo", host)
        return getaddrinfo(host, *rest, **named)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)
    monkeypatch.setattr(socket, "getaddrinfo", guarded_getaddrinfo)


# ------------------------------------------ прогон без экрана (`B-033`)

# ⚠️ Списка «кому можно экран» здесь нет, и это решение ревью 06.09.2026,
# а не забывчивость. Список был — пустой `SCREEN_ALLOWED`, — и оба отказа
# советовали вписаться в него. Совет вёл в тупик: `DISPLAY` и
# `WAYLAND_DISPLAY` удаляются из окружения в шапке этого файла безусловно,
# возвращать их некому, и тест из списка экрана всё равно не получал.
# Отказ, дающий негодный совет, хуже молчащего: по нему чинят не то место
# (правило 13 `CLAUDE.md`).
#
# Из двух честных исходов выбран второй: либо список работает, либо его нет.
# Работающим он быть не может — платформа Qt выбирается один раз на процесс,
# и вернуть экран уже поднятому `QApplication` нельзя ничем. А отдавать
# настоящий экран ребёнку значит ломать то, ради чего всё это заведено:
# машина владельца счёта и докерхост CI обязаны давать один и тот же
# результат. Нужен настоящий экран — это правка **этого файла** с записью
# решения, а не строка в списке.
#
# Побочно снята вторая беда: разрешённый тест пропускал и выходную проверку,
# поэтому `_poisoned_by` оставался пустым, и каждый следующий тест воркера
# падал с текстом «кто поганил — не записано». Тот самый режим, который
# комментарий ниже объявляет отвергнутым.


class OpenedAWindow(BaseException):
    """Тест добрался до настоящего экрана.

    ⚠️ Наследник `BaseException` по той же причине, что и `WentOutside`
    (см. выше): разбираемый код ловит `Exception` широко и по делу —
    `HistoryPort._pass`, `LiveObserver._ride`, а на этом самом пути ещё
    и `app.main._say_already_running`, который глушит **любой** отказ Qt
    намеренно. Отказ-наследник `Exception` был бы проглочен всеми тремя,
    и сторож промолчал бы ровно там, где он нужен.
    """


def _screen_in(environment) -> str:
    """Чем это окружение способно дотянуться до экрана. Пусто — ничем.

    Смотрится наличие `DISPLAY`/`WAYLAND_DISPLAY`, а не имя платформы,
    и это осознанно. Окно появляется не от того, что переменная платформы
    названа как-то не так, а от того, что процессу есть куда рисовать:
    без этих двух переменных ни `xcb`, ни `wayland` подняться не могут
    ни на столе, ни в контейнере. Обратное неверно — платформа может быть
    вовсе не выставлена, и тогда Qt выберет экранную сам.

    Отсюда следствие, на котором стоят проверки `B-028` и ключа `--runs`:
    заведомо негодное имя плагина проходит — но проходит потому, что
    окружение прогона уже без экрана, а не потому, что имя чем-то особенное.
    Тот же негодный плагин вместе с живым `DISPLAY` будет отвергнут, и это
    осознанно: живой экран ребёнку не отдают ни под каким предлогом.
    """
    if (environment.get("QT_QPA_PLATFORM") or "") in SCREENLESS_PLATFORMS:
        return ""
    found = [
        f"{name}={environment[name]!r}"
        for name in ("DISPLAY", "WAYLAND_DISPLAY")
        if environment.get(name)
    ]
    return ", ".join(found)


#: Каталог с `sitecustomize.py`, запрещающим сеть ребёнку (`B-047`).
CHILD_GUARD_DIR: Final[pathlib.Path] = pathlib.Path(__file__).resolve().parent / "child_guard"

#: Переменная, которой ребёнку называют файл отчёта о попытках выйти в сеть.
#: Прочитает её `tests/child_guard/sitecustomize.py`.
OFFLINE_REPORT_ENV: Final[str] = "TERMINAL_TEST_OFFLINE_REPORT"


class ChildPlace:
    """Папка данных и отчёт о сети для детей одного теста — по требованию.

    Заводится лениво: подпроцессы запускают десятки тестов из трёх с
    половиной тысяч, и папка на каждый тест была бы работой впустую.
    Своя на тест, а не общая на прогон: в папке данных живёт отметка
    единственной копии, и общая папка связала бы соседние тесты (правило 14).
    """

    def __init__(self, factory: pytest.TempPathFactory) -> None:
        self._factory = factory
        self.root: pathlib.Path | None = None

    def ensure(self) -> pathlib.Path:
        if self.root is None:
            self.root = self._factory.mktemp("child")
            (self.root / "userdata").mkdir()
        return self.root

    def went_outside(self) -> str:
        """Что дети этого теста пытались достать из сети. Пусто — ничего."""
        if self.root is None:
            return ""
        report = self.root / "offline-report.txt"
        return report.read_text(encoding="utf-8") if report.exists() else ""


def child_environment(
    given: Mapping[str, str] | None, place: ChildPlace, *, offline: bool
) -> dict[str, str]:
    """Окружение ребёнка: своя папка данных и, если не разрешено, без сети.

    `B-047`. Подмены `no_internet` и `logs_go_to_a_temporary_folder` живут
    внутри процесса pytest, а копия программы, поднятая `subprocess`, — в своём
    интерпретаторе, и до неё не доезжало ни то, ни другое: ребёнок писал
    технический лог в `userdata/logs/` владельца счёта и ходил на биржу.
    Окружение наследуется — поэтому переносится им.

    Папка данных — переменной `market.paths.USERDATA_ENV`; довод `--db`
    ребёнка главнее её для базы, и тесты, называющие базу, это сохраняют.
    Сеть — каталогом `tests/child_guard` в начале `PYTHONPATH`: оттуда
    интерпретатор сам подхватит `sitecustomize`. В начало, а не на место:
    тесты сами кладут туда корень рабочей копии, и его терять нельзя.
    """
    from market.paths import TEST_RUN_ENV, USERDATA_ENV

    root = place.ensure()
    environment = dict(os.environ if given is None else given)
    environment[USERDATA_ENV] = str(root / "userdata")
    # Без признака тестового прогона ребёнок переменную папки не слушает
    # (`market.paths._test_override`): в поставке она действовать не должна.
    environment[TEST_RUN_ENV] = "1"
    if offline:
        paths = [str(CHILD_GUARD_DIR), environment.get("PYTHONPATH", "")]
        environment["PYTHONPATH"] = os.pathsep.join(path for path in paths if path)
        environment[OFFLINE_REPORT_ENV] = str(root / "offline-report.txt")
    return environment


def children_stayed_offline(nodeid: str, place: ChildPlace) -> None:
    """Уронить тест, если его подпроцессы пытались выйти в сеть (`B-047`).

    Отказ в самом ребёнке — обычный `OSError`, и программа встречает его
    как лежащую сеть, то есть молча. Громким его делает этот отчёт.
    """
    outside = place.went_outside()
    assert not outside, (
        f"{nodeid}: копия программы, запущенная отдельным процессом, пошла "
        f"в сеть без заглушки (B-047):\n{outside}"
        "Тест, тихо сходивший на биржу, зависит от того, что она сегодня "
        "отдаёт. Подставьте ребёнку заглушку биржи (TERMINAL_TEST_ISS_STUB=1, "
        "tests/child_guard/offline_iss.py) или данные; разрешение выдаётся "
        "только поимённо в INTERNET_ALLOWED (tests/conftest.py) — с причиной."
    )


@pytest.fixture(autouse=True)
def no_screen_for_children(
    request: pytest.FixtureRequest, monkeypatch, tmp_path_factory
) -> Iterator[None]:
    """Подпроцессу не отдают окружение, в котором Qt откроет окно.

    Владелец счёта 06.09.2026: «доработай что бы с offscreen работали —
    заебали эти куча окон». Окна открывали не сами тесты, а запущенные ими
    копии программы: три вспомогательные функции (`tests/test_app_main.py::
    _launch`, `tests/test_app_single_instance.py::_program` и подмена
    переменной в проверке отказа) убирали `QT_QPA_PLATFORM` из окружения
    ребёнка со словами «режим снимка ставит его сам». Ребёнок стартовал
    с настоящим `DISPLAY`.

    ⚠️ Сторож стоит на `subprocess.Popen.__init__`, а не на `subprocess.run`:
    `run` зовёт `Popen`, а `Popen` зовут напрямую (`tests/test_app_single_
    instance.py::_launch`). Сторож на одном `run` пропустил бы вторую половину.

    Отказ приходит **до** запуска ребёнка: окно не успевает открыться,
    и виноватый назван по имени. Проверка «тест упал» этого не заменяет —
    она зеленеет и тогда, когда окно тихо открылось.

    **Здесь же ребёнку отдают папку данных и запрет сети** (`B-047`,
    `child_environment`). Попытка ребёнка выйти в сеть отказывается в нём
    самом и дописывается в отчёт; непустой отчёт роняет тест после его
    конца — громко, с именем хоста и командой ребёнка.

    **Чего сторож не закрывает, сказано вслух.** Он смотрит окружение,
    а не то, что ребёнок с ним сделает: копия программы, сама выставившая
    себе `DISPLAY`, пройдёт мимо. Такого в дереве нет, и заводить сторожа
    впрок значит стеречь то, чего нет. Ребёнок, запущенный с `-I`, `-E`
    или `-S`, `sitecustomize` не подхватит — таких запусков в дереве тоже нет.
    """
    nodeid = request.node.nodeid
    place = ChildPlace(tmp_path_factory)
    offline = not named_in(nodeid, INTERNET_ALLOWED)

    # Подпись `Popen.__init__` берётся как есть: пересказывать двадцать
    # её аргументов значит спорить с CPython о порядке там, где сторож
    # смотрит только на `env`.
    start: Any = subprocess.Popen.__init__

    def guarded_init(self: object, args: object, *rest: object, **named: object) -> None:
        # `env` — десятый после `args`, если его передали не по имени.
        # Так его не передаёт никто, но угадывать здесь нечего.
        given = named["env"] if "env" in named else (rest[9] if len(rest) > 9 else None)
        # Своё окружение, если `env` не задан: ровно так поступит и ребёнок.
        handed: Any = os.environ if given is None else given
        screen = _screen_in(handed)
        if screen:
            raise OpenedAWindow(
                f"{nodeid} отдаёт подпроцессу окружение с экраном ({screen}), "
                f"платформа Qt — {handed.get('QT_QPA_PLATFORM')!r}. "
                "Запущенная копия программы откроет настоящее окно на столе "
                "владельца счёта, а на докерхосте без монитора упадёт с "
                "`could not connect to display` — прогон перестанет быть "
                "одинаковым на двух машинах. Отдавайте окружение как есть: "
                "оно уже без экрана, и это сделано в шапке tests/conftest.py "
                "для всего прогона сразу. Исключений нет ни для кого — "
                "настоящий экран в прогоне тестов не выдаётся, и правится "
                "это только правкой самой обвязки, с записью решения."
            )
        environment = child_environment(handed, place, offline=offline)
        if "env" in named or len(rest) <= 9:
            named["env"] = environment
        else:
            rest = (*rest[:9], environment, *rest[10:])
        start(self, args, *rest, **named)

    monkeypatch.setattr(subprocess.Popen, "__init__", guarded_init)
    yield
    children_stayed_offline(nodeid, place)


#: Тест, поднявший Qt на экранной платформе. Записывается один раз: платформу
#: у живого `QApplication` не поменять, поэтому испорчен весь остаток процесса,
#: и все последующие отказы обязаны показывать пальцем на одного виноватого,
#: а не на невиновных соседей.
_poisoned_by: list[str] = []


@pytest.fixture(autouse=True)
def the_run_stays_screenless(request: pytest.FixtureRequest) -> Iterator[None]:
    """Ни один тест не поднимает Qt на настоящем экране и не возвращает `DISPLAY`.

    Замер 06.09.2026, механизм целиком — он объясняет и «кучу окон», и падение
    на докерхосте одной причиной:

    1. `test_the_refusal_is_shown_by_a_window_not_only_by_the_console` ставил
       `QT_QPA_PLATFORM=xcb` («экран как бы есть») и звал
       `app.main._say_already_running`;
    2. тот доходил до `_show_already_running`, а там
       `QApplication.instance() or QApplication(...)` — и на пустом процессе
       поднимал **настоящее приложение xcb**;
    3. `monkeypatch` переменную откатывал, а платформу откатить нельзя:
       у `QApplication` она выбирается один раз и живёт до конца процесса;
    4. дальше любой тест `tests/test_ui_*.py`, доставшийся тому же воркеру,
       звал `.show()` — и окно появлялось на экране. Проверено `wmctrl`.

    На машине без монитора тот же шаг 2 не поднимал приложение, а убивал
    процесс: `Fatal Python error: Aborted`, воркер `gw8` целиком.

    ⚠️ Сторож смотрит **платформу поднятого приложения**, а не переменную
    окружения. Переменную к концу теста уже откатил `monkeypatch`, и проверка
    по ней зеленела бы при открытых окнах — то есть стерегла бы не то.

    ⚠️ Второе, что смотрится, — вернувшийся в окружение `DISPLAY`. Убран он
    в шапке этого файла, и это единственная дорога назад к экрану: пока его
    нет, экранная платформа не поднимется ни у нас, ни у ребёнка.

    ⚠️ Платформа смотрится **дважды: до теста и после**. Отравленный процесс
    не чинится — платформу у живого `QApplication` не поменять, — поэтому
    проверка на входе не «лишняя вторая»: она не даёт следующему тесту дойти
    до своего `.show()`. Без неё сторож честно назвал бы виноватого, а окна
    после него продолжили бы открываться до конца прогона: заметили, назвали,
    не помешали.

    **Чего сторож не закрывает:** отдельный процесс. За окружение, которое
    ему отдают, отвечает `no_screen_for_children` — сюда подмена не доезжает.
    """
    # ⚠️ Сравнение «до и после», а не голая проверка «экрана нет». Голая
    # винила бы **каждый** тест в тот день, когда экран убирать перестанут:
    # три с половиной тысячи отказов и ни одного виноватого. Первая редакция
    # этого сторожа так и делала, и мутация это показала — виновником был
    # назван тест, стоявший следующим.
    before = {name: os.environ.get(name) for name in ("DISPLAY", "WAYLAND_DISPLAY")}
    _refuse_a_live_screen(request.node.nodeid, at_entry=True)
    yield
    after = {name: os.environ.get(name) for name in ("DISPLAY", "WAYLAND_DISPLAY")}
    assert after == before, (
        f"{request.node.nodeid} поменял экран в окружении прогона: было "
        f"{before}, стало {after}. Дальше любая запущенная копия программы "
        "рисует на столе владельца счёта, а прогон в контейнере ведёт себя "
        "иначе, чем прогон здесь"
    )
    _refuse_a_live_screen(request.node.nodeid, at_entry=False)


def _refuse_a_live_screen(nodeid: str, *, at_entry: bool) -> None:
    """Отказать, если Qt в этом процессе поднят на экранной платформе.

    Спрашивается сам Qt, а не окружение: имя платформы у поднятого
    приложения — это факт, а переменную к концу теста уже откатил
    `monkeypatch`, и о случившемся она не говорит ничего.

    Виноватый называется только когда он известен: платформа, замеченная
    **на входе** в тест, поднята не им. Сторож, назвавший первого попавшегося,
    хуже молчащего — по его отказу чинят не то место.
    """
    gui = sys.modules.get("PySide6.QtGui")
    if gui is None:
        return
    application = gui.QGuiApplication.instance()
    if application is None:
        return
    platform = application.platformName()
    if platform in SCREENLESS_PLATFORMS:
        return
    if not at_entry and not _poisoned_by:
        _poisoned_by.append(nodeid)
    culprit = (
        f"поднял её {_poisoned_by[0]}" if _poisoned_by
        else f"кто поднял — не записано, при входе в {nodeid} она уже была"
    )
    raise OpenedAWindow(
        f"Qt в этом процессе работает на экранной платформе {platform!r} "
        f"({culprit}). Платформу у живого QApplication не поменять, поэтому "
        "каждый следующий `.show()` открывает настоящее окно на столе "
        "владельца счёта, а на машине без монитора тот же шаг убивает воркер "
        "целиком. Исключений здесь нет и быть не может: платформа у живого "
        "QApplication не меняется, поэтому вернуть экран одному тесту "
        "невозможно — чинится только сам виноватый."
    )


# ------------------------- технический лог мимо папки владельца счёта

#: Кто берёт себе имя `userdata_dir` и потому подменяется поимённо.
#:
#: ⚠️ Подменяется **не** `market.paths.userdata_dir`, и это не лень, а два
#: довода. Первый: `app/logs.py` берёт имя себе при импорте
#: (`from market.paths import userdata_dir`), так что правка в `market.paths`
#: до него всё равно не доедет. Второй важнее — папка данных владельца счёта
#: нужна тестам **по-настоящему**: `tests/test_market_reference_parity.py`
#: читает копию боевой базы (`default_db_path()`), потому что сверка обязана
#: идти по тем данным, которые читает программа. Увести туда всё скопом
#: значит превратить сверку с эталоном в тихий пропуск — ровно то, о чём
#: предупреждает шапка этого файла.
#:
#: Сегодня имя взяли трое: `app.logs` — под технический лог, `app.runs` —
#: под библиотеку шаблонов настроек, `app.fetch` — под базу сшитого ряда
#: (`--stitch`, решение 0049). Все трое пишут, все трое писали бы владельцу
#: счёта.
#:
#: ⚠️ `app.leaders` этого имени **не берёт**, и это не забывчивость: лидеры
#: перебора кладутся в папку примеров рядом с программой, а не в файл
#: владельца счёта (решение 0051). Появится там `userdata_dir` — сторож
#: ниже это заметит.
#:
#: Полноту таблицы стережёт `tests/test_conftest_guards.py`: модуль, взявший
#: себе это имя и не попавший сюда, продолжит писать владельцу счёта.
USERDATA_BOUND_IN: Final[tuple[str, ...]] = ("app.logs", "app.runs", "app.fetch")


@pytest.fixture(scope="session", autouse=True)
def logs_go_to_a_temporary_folder(tmp_path_factory) -> Iterator[pathlib.Path]:
    """Прогон тестов не пишет в `userdata/logs/terminal.log` владельца счёта.

    Сюда попадает всё, что зовёт `setup_logging()` без папки, — а это любой
    тест, доходящий до `app.main.main()`, и сам `app/logs.py`. До 05.09.2026
    такие строки уходили в боевой файл: 170 КБ путей `/tmp/pytest-of-mvv/...`
    вытеснили ротацией записи настоящего запуска, и разбирать обрыв связи
    было не по чему. Секретов там не было — вред в вытеснении.

    Фикстура **на весь прогон**, а не на тест: папка одна, и по ней видно,
    сколько прогон вообще пишет.

    **Чего фикстура не закрывает, сказано вслух:** отдельный процесс. Тесты,
    запускающие программу через `subprocess` (`tests/test_app_main.py`,
    `tests/test_app_single_instance.py`), поднимают свой интерпретатор,
    и подмена сюда не доезжает: те запуски по-прежнему пишут владельцу счёта
    по три строки на тест. Корень не в тестах — ключ `--db` переносит базу,
    а лог остаётся в умолчании, то есть у программы две разные папки данных
    одновременно. Чинится в проводке `app/main.py`, записано отдельно.
    """
    home = tmp_path_factory.mktemp("userdata")
    patch = pytest.MonkeyPatch()
    for name in USERDATA_BOUND_IN:
        patch.setattr(importlib.import_module(name), "userdata_dir", lambda: home)
    yield home
    patch.undo()


# ------------------------------------------ база владельца счёта закрыта

#: Кому можно открыть базу в папке владельца счёта — поимённо, с причиной.
#: При обычном прогоне список **пуст**. Единственное разрешение открывается
#: тем же ключом, что и сеть (`FILLING_THE_CACHE`): наполнение кэша минуток
#: для сверки пишет в рабочую базу намеренно — в этом смысл ключа.
#: Сама сверка читает **копию** (`shutil.copy2`), и копирование сторож
#: не трогает.
OWNERS_DATA_ALLOWED: Final[dict[str, str]] = {
    "tests/test_market_reference_parity.py": (
        "наполнение рабочей базы минутками с биржи под сверку с эталоном; "
        "включается руками через TERMINAL_ISS_NETWORK=1"
    ),
} if FILLING_THE_CACHE else {}


class TouchedTheOwnersDatabase(BaseException):
    """Тест открыл базу в папке данных владельца счёта.

    Наследник `BaseException` по той же причине, что `WentOutside`: широкие
    `except Exception` в разбираемом коде проглотили бы отказ. Проглоченный
    всё равно не пропадёт — попытка записана, и тест роняет
    `owners_database_untouched` после его конца.
    """


def database_file(database: object, *, uri: bool) -> pathlib.Path | None:
    """Файл, который откроет `sqlite3.connect(database, uri=uri)`.

    `None` — база в памяти или имя, из которого файла не получить: такое
    `sqlite3` откажет и сам. Путь — после `resolve()`, как его увидит
    файловая система: относительный считается от текущей папки, ссылка
    раскрывается. Иначе `userdata/../userdata/candles.sqlite3` или
    ссылка на боевую базу прошли бы мимо сравнения строк.
    """
    if not isinstance(database, (str, bytes, os.PathLike)):
        return None
    name = os.fsdecode(database)
    if uri and name.startswith("file:"):
        parts = urllib.parse.urlsplit(name)
        if "mode=memory" in parts.query:
            return None
        name = urllib.request.url2pathname(parts.path)
    if name in ("", ":memory:"):
        return None
    return pathlib.Path(name).resolve()


class OwnersData:
    """Папка данных владельца счёта и попытки прогона открыть там базу.

    Папка — атрибут, а не константа, ради одного: сторож проверяется
    в `tests/test_conftest_guards.py` **на временной папке**. Проверка
    на настоящей означала бы, что сломанный сторож создаёт файл рядом
    с журналом сделок владельца счёта.
    """

    def __init__(self, root: pathlib.Path) -> None:
        self.root = root
        #: Тест, который идёт сейчас (`pytest_runtest_setup`): фикстура модуля
        #: открывает базу раньше функциональных фикстур теста.
        self.nodeid = ""
        #: Попытки, ещё не предъявленные тесту. Пусто — норма.
        self.touched: list[str] = []

    def holds(self, database: object, *, uri: bool) -> pathlib.Path | None:
        """Файл базы, если он в папке владельца счёта; иначе `None`."""
        file = database_file(database, uri=uri)
        if file is None:
            return None
        root = self.root.resolve()
        return file if file == root or root in file.parents else None


#: Папка из исходников — та, что `market.paths.default_db_path()` даёт
#: без тестовой подмены: база, журнал сделок, `chain.sqlite3`, копии
#: перед подъёмом схемы. Собрана руками, как `_owners_log` в сторожах:
#: спросить `market.paths` в прогоне значит спросить то, что прогон мог
#: подменить. Совпадение с программой стережёт `tests/test_conftest_guards.py`.
OWNERS_DATA: Final[OwnersData] = OwnersData(
    pathlib.Path(__file__).resolve().parent.parent / "userdata"
)


def _refuse_the_owners_database(
    connect: Callable[..., sqlite3.Connection],
) -> Callable[..., sqlite3.Connection]:
    """`sqlite3.connect`, отказывающий базам из папки владельца счёта.

    Подпись `sqlite3.connect` берётся как есть: сторож смотрит только
    на имя базы и `uri`, всё прочее передаёт нетронутым. `uri` восьмой
    по счёту, если его передали не по имени.
    """

    def guarded_connect(*args: object, **named: object) -> sqlite3.Connection:
        database = named["database"] if "database" in named else args[0]
        uri = named["uri"] if "uri" in named else len(args) > 7 and args[7]
        found = OWNERS_DATA.holds(database, uri=bool(uri))
        if found is not None and not named_in(OWNERS_DATA.nodeid, OWNERS_DATA_ALLOWED):
            who = OWNERS_DATA.nodeid or "вне теста"
            OWNERS_DATA.touched.append(f"{who}: {found}")
            raise TouchedTheOwnersDatabase(
                f"тест открыл боевую базу владельца: {found}; подайте временную "
                f"базу ({who}). Открытие поднимает схему, а подъём односторонний: "
                "так 25.12.2026 прогон молча поднял боевую базу владельца счёта "
                "до новой схемы. Временная база — `tmp_path / \"candles.sqlite3\"`, "
                "ключ `--db`, своя створка `ui.backend.use(...)`; читать боевые "
                "данные — с копии (`shutil.copy2`), её сторож не трогает."
            )
        return connect(*args, **named)

    return guarded_connect


_owners_data_patch = pytest.MonkeyPatch()


def pytest_configure() -> None:
    """Поставить сторожа базы владельца счёта на весь процесс.

    Хук, а не фикстура: он срабатывает и в каждом процессе `xdist`
    (обвязка грузится в каждом), и **до сбора** — модуль, открывший
    базу при импорте, тоже получит отказ.

    ⚠️ Стоит на `sqlite3.connect`, а не на `CandleStore`: базу открывает
    не только он — `market/contracts.py` (перенос цепочки), `backtest`
    (копия перед прогоном), тесты сами. Все берут `sqlite3.connect`
    через модуль (`import sqlite3`), и подмена доезжает до каждого.

    **Чего сторож не закрывает, сказано вслух.** Отдельный процесс:
    ребёнку `child_environment` переносит папку данных, и умолчание
    у него временное, но ребёнок, которому назвали боевую базу ключом
    (`--db userdata/…`), откроет её мимо сторожа.
    """
    _owners_data_patch.setattr(sqlite3, "connect", _refuse_the_owners_database(sqlite3.connect))


def pytest_unconfigure() -> None:
    """Снять сторожа базы — вернуть процессу настоящий `sqlite3.connect`."""
    _owners_data_patch.undo()


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> None:
    """Запомнить идущий тест до всех его фикстур — для отказа и разрешения."""
    OWNERS_DATA.nodeid = item.nodeid


def owners_database_untouched(nodeid: str) -> None:
    """Уронить тест, если в его время кто-то пытался открыть базу владельца.

    Отказ в момент открытия может проглотить поток или `except
    BaseException` в разбираемом коде — тогда тест зеленел бы, а попытка
    оставалась бы молчаливой (правило 13). Громким её делает этот список.
    """
    touched = list(OWNERS_DATA.touched)
    OWNERS_DATA.touched.clear()
    assert not touched, (
        f"{nodeid}: в прогоне открывали базу в папке владельца счёта "
        f"{OWNERS_DATA.root} (отказ мог быть проглочен):\n" + "\n".join(touched)
        + "\nПодайте временную базу: `tmp_path / \"candles.sqlite3\"`, "
        "ключ `--db`, своя створка `ui.backend.use(...)`."
    )


@pytest.fixture(autouse=True)
def owners_database_stays_closed(request: pytest.FixtureRequest) -> Iterator[None]:
    """После каждого теста — проверить, что база владельца не открывалась."""
    yield
    owners_database_untouched(request.node.nodeid)


def _take_the_debug_feed_down() -> None:
    """Снять ленту «Отладка» (`app/debug_feed.py`) и обнулить её счёт потерь.

    Лента висит и на корне, и на своём логгере `app.panel`: снятие с корня
    в `pristine_logging` её с `app.panel` не сняло бы, и обработчик,
    поставленный `main()`, пережил бы проверку. Модуль ленты ввозится,
    только если проверка его уже ввезла: сам по себе он тянет движок.
    """
    feed = sys.modules.get("app.debug_feed")
    if feed is not None:
        feed.uninstall()


@pytest.fixture(autouse=True)
def pristine_logging():
    """Дерево логгеров возвращается в исходное состояние после каждой проверки.

    ⚠️ Уборка общая, а не в отдельных файлах, и это выведено из поломки.
    `app.logs.setup_logging` правит **корневой** логгер процесса и ставит стоки
    чистки секретов на чужие ветки (`httpx`, `httpcore`, `websockets`).
    Зовёт его теперь `app.main.main()` — первой строкой, до всех веток, — то
    есть любой тест, запускающий программу хоть с `--help`, оставляет за собой
    настроенный чужой логгер. Соседний файл после этого падал не по своему
    коду, а по порядку запуска: `test_broker_session.py` объявлял, что слой
    брокера настроил `httpx`, хотя настроила его сборка.

    Восстанавливается ровно то, что программа меняет: обработчики и уровень
    корня, фильтры и стоки чистки на перечисленных ветках. Чужого здесь
    не трогается ничего — снимается только то, чего до проверки не было.
    """
    import logging

    from app.logs import close_logging
    from broker.redaction import (
        FOREIGN_LOGGERS,
        LOGGER_NAME,
        RedactingFilter,
        RedactingSink,
    )

    root = logging.getLogger()
    handlers_before = list(root.handlers)
    level_before = root.level
    watched = (LOGGER_NAME, *FOREIGN_LOGGERS)
    before = {
        name: (
            list(logging.getLogger(name).filters),
            list(logging.getLogger(name).handlers),
        )
        for name in watched
    }
    try:
        yield
    finally:
        close_logging()
        _take_the_debug_feed_down()
        for handler in list(root.handlers):
            if handler not in handlers_before:
                root.removeHandler(handler)
        for handler in handlers_before:
            if handler not in root.handlers:
                root.addHandler(handler)
        root.setLevel(level_before)
        for name in watched:
            logger = logging.getLogger(name)
            filters_before, sinks_before = before[name]
            for item in list(logger.filters):
                if isinstance(item, RedactingFilter) and item not in filters_before:
                    logger.removeFilter(item)
            for sink in list(logger.handlers):
                if isinstance(sink, RedactingSink) and sink not in sinks_before:
                    logger.removeHandler(sink)


@pytest.fixture(autouse=True)
def deferred_deletions_are_carried_out() -> Iterator[None]:
    """После теста исполнить отложенные удаления Qt, а не оставить их соседу.

    `deleteLater()` только кладёт событие в очередь. Разбирает её выход
    из цикла событий или прямая просьба; `qapp.processEvents()`, которым
    эта уборка написана в полутора десятках файлов, `DeferredDelete`
    **не разбирает вовсе**. То есть строчка «убрал за собой» стоит везде,
    а убирает нигде.

    Замер 06.09.2026, последовательный прогон целиком (`D-083`):
    **117 035 живых виджетов** в пике, из них 110 400 накоплены одним
    файлом `tests/test_ui_notices.py` за 270 тестов. С этой фикстурой —
    **ноль** в каждой точке прогона.

    Вред не в памяти, а в правиле 14. Живой виджет остаётся подписан
    на глобальные события Qt: смену палитры, смену стиля, `aboutToQuit`.
    Тест, меняющий палитру приложения (девять таких мест), доставляет
    её сотне тысяч виджетов чужих тестов — и получает чужое время
    и чужие побочные действия в свой результат. Показанное окно вдобавок
    переживает свой тест и разрушается в чужом, а это уже давало
    отдельный отказ через `lastWindowClosed` → `quit()` (см. фикстуру
    `loop` ниже).

    ⚠️ **Почему `autouse` на весь прогон, а не на тесты с `qapp`.**
    Виджеты копит не тот тест, который просил `qapp`, а любой, до кого
    Qt в этом воркере уже доехал: `xdist` раскладывает файлы по воркерам
    как придётся, и очередь общая на процесс. Цена соразмерности вынесена
    в `carry_out_deferred_deletions`: пока `PySide6.QtWidgets` в процессе
    не ввезён, здесь один поиск по словарю и возврат. Замер полного
    прогона до и после — в отчёте `D-083`.

    ⚠️ Уборка стоит **после** `yield` и потому отрабатывает последней:
    фикстура объявлена в `conftest` и создаётся раньше всех фикстур
    самого теста, а финализаторы идут в обратном порядке. Значит окна,
    которые тест убирает в своей `finally` или в своей фикстуре,
    к этому моменту уже попросились удалиться.

    Сторожа — `tests/test_conftest_guards.py`, раздел «Отложенные
    удаления Qt».
    """
    yield
    if "PySide6.QtWidgets" not in sys.modules:
        return
    from helpers import carry_out_deferred_deletions

    carry_out_deferred_deletions()


@pytest.fixture(scope="session")
def qapp():
    """Одно приложение Qt на весь прогон.

    Второй `QApplication` в процессе — падение. Приложение намеренно не
    уничтожается в конце: разрушение объектов Qt после выхода интерпретатора
    даёт случайные падения на выходе, которые читаются как «упал тест».
    """
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app
    app.processEvents()


@pytest.fixture
def loop(qapp) -> Iterator[Any]:
    """Цикл qasync поверх приложения Qt — как в `app/main.py`, с уборкой.

    ⚠️ Фикстура **одна на весь прогон тестов**, и это выведено из ревью
    06.09.2026. До него таких фикстур было семь: шесть рукописных копий
    без всякой защиты и одна защищённая — в `tests/test_ui_history_load.py`.
    Обоснование, почему остальным шести защита не нужна («цикл крутит
    только этот файл»), было ложным: `qasync.QEventLoop` строился ещё
    в пяти файлах, и любой из них ронял бы тот же класс отказа.

    Защита — одна строка, `setQuitOnLastWindowClosed(False)`, ровно та,
    что стоит в `app/main.py` рядом с созданием `QEventLoop` («закрытие
    окна не останавливает цикл»). Механизм отказа без неё:

    1. `qasync.run_until_complete` крутит не собственный цикл, а цикл
       самого приложения: `run_forever` зовёт `QApplication.exec()`,
       а `stop()` — `QApplication.exit()`;
    2. значит в наш цикл попадает **всё**, что сосед по процессу оставил
       в очереди Qt, — включая отложенное удаление показанного виджета;
    3. оно исполняется уже внутри нашего цикла, Qt видит «закрылось
       последнее окно» и по умолчанию зовёт `quit()`;
    4. цикл выходит раньше, чем корутина дошла до конца, и `qasync`
       роняет тест на `Event loop stopped before Future completed`.

    Падает при этом **не тот тест, который сломан**, и от прогона к прогону
    разный: какой достался воркеру следом за соседом, тот и покраснел.
    Замер 06.09.2026 воспроизводит это на паре тестов за треть секунды.

    ⚠️ Очередь гасится **до** возврата флага: разрушать окна надо под
    защитой, а не после её снятия. Честно про этот порядок: замером
    06.09.2026 разницы найти не удалось — стороннего `quit()` вне
    работающего цикла PySide6 6.x не переживает никак (вложенный
    `QEventLoop.exec()` после него отрабатывает как обычно), а сигнал
    `lastWindowClosed` приходит при любом положении флага и потому
    наблюдаемой разницей не является. **Сторожа на порядок нет** —
    ставить проверку, которая зеленеет при обеих редакциях, значит
    делать вид. Порядок оставлен таким, потому что он ничего не стоит
    и совпадает с тем, что обещает докстринг.

    ⚠️ Слива чужой очереди **до** входа в цикл здесь намеренно нет.
    Он выглядел уместным и был написан, но мутацией 06.09.2026
    не подтвердился: отложенное удаление и так доставляется первым,
    до первого шага корутины, а единственное его вредное следствие
    снимает строка выше. Защита, которую нечем уронить, — это лишняя
    строка и ложная уверенность.

    Уборка за собой — вторая половина, и она о соседях. Брошенная
    незавершённая корутина доживает до сборки мусора и взрывается **в чужом
    тесте**: `pytest` считает предупреждения ошибками, и красным становится
    сосед. По той же причине снимается и отложенное удаление наших окон:
    `processEvents()` его не исполняет, и окно уезжает в чужой тест живым.

    Сторожа этой фикстуры лежат в `tests/test_ui_history_load.py`, раздел
    «Сторожа фикстуры `loop`»: `test_a_neighbours_undeleted_window_does_not_
    stop_the_loop`, `test_a_window_closed_inside_the_loop_does_not_stop_it`,
    `test_the_loop_teardown_destroys_the_windows_the_test_left`,
    `test_the_loop_fixture_leaves_no_task_running_after_a_test_abandons_one`.
    Что строка есть в самой программе, проверяет
    `tests/test_app_boundaries.py`.
    """
    import qasync
    from helpers import finish_what_is_left, settle_qt

    assert qasync.QtModuleName == "PySide6", (
        "qasync выбрал другую привязку к Qt: в одном процессе окажется два Qt"
    )

    quits_on_last_window = qapp.quitOnLastWindowClosed()
    qapp.setQuitOnLastWindowClosed(False)

    made = qasync.QEventLoop(qapp)
    asyncio.set_event_loop(made)
    try:
        yield made
    finally:
        finish_what_is_left(made)
        made.close()
        asyncio.set_event_loop(None)
        settle_qt(qapp)
        qapp.setQuitOnLastWindowClosed(quits_on_last_window)


@pytest.fixture(scope="session", autouse=True)
def garbage_is_collected_in_the_main_thread() -> Iterator[None]:
    """Автоматическая сборка мусора выключена, как в программе (`B-057`).

    Иначе сборщик срабатывает в потоке базы или сети `MarketWorker`
    и разрушает там брошенный объект Qt с таймером, а следующий тест
    воркера падает SIGSEGV. Замер 01.10.2026: 12 падений из 15 на
    `test_ui_contract_load.py` + `test_ui_notices.py`; со сборкой
    в главном потоке — 0 из 8. Собирает `collected_after_each_test`.
    """
    gc.disable()
    yield
    gc.enable()


@pytest.fixture(autouse=True)
def collected_after_each_test() -> Iterator[None]:
    """После теста собрать мусор в главном потоке — по порогам, как питон."""
    yield
    from app.collector import collect_due

    collect_due()
