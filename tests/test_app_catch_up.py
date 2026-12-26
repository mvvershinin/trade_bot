"""Догрузка пропущенной истории с биржи при запуске (B-116).

Снимок владельца счёта 01.12.2026: в базе MXZ6 нет 19–30.11, график рвётся,
и средняя первых баров сессии считается по старым ценам. Догрузка у брокера
смотрит не глубже четырёх суток, а загрузка с биржи сама не запускалась.

Что стережётся, словами (номера — миниплан `plans/B-116-deep-hole-at-startup.md`)
--------------------------------------------------------------------------------
1–3. Дыра закрывается **вся** — и та, что позади сегодняшних минут потока.
4. Сегодняшние минуты потока биржа не переписывает.
5. Связь открывается только на догруженной базе.
6. Ворота связи снимаются на каждом выходе запуска.
7. Закрытие программы во время загрузки связь не открывает.
8. Обрезанный ответ биржи — WARNING и граница доверия до первого
   неподтверждённого дня.
9–10. Граница доверия сдвинута, прогон перезапущен: неполные бары
   догруженных дней в прогоне, догруженные дни на графике.
11. «Подключение отложено» — строкой, один раз.
12. Суточное уточнение догрузку не зовёт.

База — подставная, биржа — `Chain` из `test_ui_contract_load` с прорехами
в минутах (бары неполные, как 40 % баров настоящей истории), настоящий
транспорт обезврежен.
"""

from __future__ import annotations

import asyncio
import json
import logging
import pathlib
import sqlite3
import threading
import urllib.parse
from collections.abc import Awaitable, Callable
from datetime import date, datetime, time, timedelta
from typing import cast

import pytest

from app import port as port_module
from app.port import HistoryPort
from engine import in_moscow
from market import MINUTE, MSK, CandleStore, HttpxTransport, MarketWorker, Source
from market import Candle as MarketCandle
from market.journal import redact
from tests.test_app_contract_sync import DeadChain, ExpiredChain, Link
from tests.test_ui_contract_load import TODAY, Chain, Heard, _noon, _seed_mxu6
from ui.models import DecisionLevel, Settings

#: Дыра: шесть дней до вчера включительно — глубже окна брокера (4 сут).
HOLE = [TODAY - timedelta(days=back) for back in range(6, 0, -1)]
#: Отмеченная история перед дырой.
KNOWN = [TODAY - timedelta(days=back) for back in range(10, 6, -1)]
#: Вчера: последний день, который догрузка при запуске вправе запросить.
YESTERDAY = TODAY - timedelta(days=1)


@pytest.fixture(autouse=True)
def the_real_transport_is_disarmed(monkeypatch: pytest.MonkeyPatch) -> None:
    """Настоящий транспорт биржи обезврежен на весь файл (см. `B-034`)."""

    def refuse(self: object, url: str, *, timeout: float) -> bytes:
        raise AssertionError(f"тест полез в настоящий интернет: {url}")

    monkeypatch.setattr(HttpxTransport, "get", refuse)


def _is_minutes(url: str) -> bool:
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
    return query.get("interval") == "1"


class HoleyChain(Chain):
    """Биржа, у минут которой прорехи: каждая пятиминутка собрана из четырёх.

    `last` — по какой день биржа отдаёт минуты: обрезанный ответ (обход
    страниц кончился раньше времени). `None` — отдаёт всё. `blind` — запрос,
    начатый с этого дня, приходит пустым: ответ не дошёл.
    """

    def __init__(
        self, today: date, *, last: date | None = None, blind: date | None = None
    ) -> None:
        super().__init__(today)
        self.last = last
        self.blind = blind

    def answer(self, url: str) -> bytes:
        body = super().answer(url)
        if not _is_minutes(url):
            return body
        payload = json.loads(body)
        rows = payload["candles"]["data"]
        since = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query)).get("from")
        payload["candles"]["data"] = [
            row for row in rows
            if datetime.fromisoformat(row[6]).minute % 5 != 2
            and (self.last is None or datetime.fromisoformat(row[6]).date() <= self.last)
            and (self.blind is None or since != f"{self.blind}")
        ]
        return json.dumps(payload).encode()


class GatedMinutes(HoleyChain):
    """Минуты не отдаются, пока их не отпустят: загрузка идёт долго."""

    def __init__(self, today: date) -> None:
        super().__init__(today)
        self.entered = threading.Event()
        self.gate = threading.Event()

    def answer(self, url: str) -> bytes:
        if _is_minutes(url):
            self.entered.set()
            self.gate.wait(10)
        return super().answer(url)


class Seen(Link):
    """Подключение, которое помнит, сколько минут дыры было в базе в момент включения."""

    def __init__(self, port: HistoryPort, database: pathlib.Path) -> None:
        super().__init__(port)
        self.database = database
        self.hole_at_connect: list[int] = []

    def switch(self, on: bool) -> str | None:
        if on:
            self.hole_at_connect.append(len(_iss_minutes(self.database, HOLE)))
        return super().switch(on)


def _iss_minutes(database: pathlib.Path, days: list[date]) -> list[tuple[int, str]]:
    """Минуты MXZ6 за эти дни, записанные биржей: `(время, источник)` — своим чтением."""
    since = datetime.combine(days[0], time(0), MSK).timestamp()
    until = datetime.combine(days[-1] + timedelta(days=1), time(0), MSK).timestamp()
    with sqlite3.connect(f"file:{database}?mode=ro", uri=True) as db:
        return [
            (int(ts), str(source)) for ts, source in db.execute(
                "SELECT ts, source FROM minute_candle WHERE symbol = 'MXZ6' "
                "AND ts >= ? AND ts < ? AND source = ?",
                (since, until, Source.ISS.value),
            )
        ]


def _today_sources(database: pathlib.Path) -> dict[str, int]:
    since = datetime.combine(TODAY, time(0), MSK).timestamp()
    with sqlite3.connect(f"file:{database}?mode=ro", uri=True) as db:
        return {
            str(source): int(count) for source, count in db.execute(
                "SELECT source, COUNT(*) FROM minute_candle WHERE symbol = 'MXZ6' "
                "AND ts >= ? GROUP BY source",
                (since,),
            )
        }


def _session(day: date, source_hour: int = 10, count: int = 120) -> list[MarketCandle]:
    start = datetime.combine(day, time(source_hour), MSK)
    return [
        MarketCandle(time=start + timedelta(minutes=i), open=500.0, high=501.0, low=499.0,
                     close=500.0, volume=1.0, timeframe=MINUTE, filled_minutes=1)
        for i in range(count)
    ]


def _launch(
    loop, database: pathlib.Path, chain: Chain, *, connect: bool = False,
    clock: Callable[[], datetime] | None = None,
    during: Callable[[HistoryPort, Heard], Awaitable[None]] | None = None,
    instrument: str = "MXZ6",
    backfills: bool = False,
    workers: list[MarketWorker] | None = None,
) -> tuple[HistoryPort, Heard, Seen]:
    """Запуск как у `app/main.py`: `first_run`, «Подключиться» сразу.

    `backfills` — сборка обещает догрузку у брокера на подключении, как
    `app/main.py`; её отчёт подаёт `during` (`stream_leads`, `backfilled`).
    `workers` — куда положить поток данных: `during` пишет им минуты, как поток.
    """

    async def main() -> tuple[HistoryPort, Heard, Seen]:
        worker = MarketWorker(database, iss=chain.client)
        await worker.open()
        if workers is not None:
            workers.append(worker)
        port = HistoryPort(worker, values=Settings(instrument=instrument), days=0,
                           sanitize=redact, clock=clock or _noon(chain.today))
        heard = Heard(port)
        link = Seen(port, database)
        port.attach_stream(link.switch, retarget=link.retarget, backfills=backfills)
        try:
            port.first_run("запуск программы")
            if connect:
                port.stream(True)
            if during is not None:
                await during(port, heard)
            for _ in range(5):
                await port.wait()
                await asyncio.sleep(0.02)
        finally:
            await port.aclose()
            await worker.close()
        return port, heard, link

    launched: tuple[HistoryPort, Heard, Seen] = loop.run_until_complete(main())
    return launched


def _base(loop, tmp_path: pathlib.Path, *, streamed_today: bool = False) -> pathlib.Path:
    """База, за которую таблица контрактов ручается: MXZ6 живой, история до дыры.

    Таблицу заполняет настоящий первый запуск (минут MXZ6 в базе ещё нет —
    догружать нечего). `streamed_today` — минуты потока за сегодня, как
    в базе владельца счёта 01.12: с ними первый взгляд ставит границу
    доверия за всеми догруженными днями.
    """
    database = tmp_path / "userdata" / "candles.sqlite3"
    database.parent.mkdir()
    _launch(loop, database, Chain(TODAY))
    with CandleStore(database) as store:
        assert store.contracts(), "первый запуск не заполнил таблицу контрактов"
        for day in KNOWN:
            store.put_minutes("MXZ6", _session(day), Source.ISS)
        store.mark_days_requested("MXZ6", KNOWN, now=datetime.combine(TODAY, time(12), MSK))
        if streamed_today:
            store.put_minutes("MXZ6", _session(TODAY, count=60), Source.BROKER)
    return database


def _bare_base(tmp_path: pathlib.Path) -> pathlib.Path:
    """Та же история до дыры, но таблица контрактов пуста — за код она не ручается."""
    database = tmp_path / "userdata" / "candles.sqlite3"
    database.parent.mkdir()
    with CandleStore(database) as store:
        for day in KNOWN:
            store.put_minutes("MXZ6", _session(day), Source.ISS)
        store.mark_days_requested("MXZ6", KNOWN, now=datetime.combine(TODAY, time(12), MSK))
    return database


class NoTable(HoleyChain):
    """Биржа отдаёт минуты, но не описания и не дневные объёмы: уточнение не удаётся."""

    def answer(self, url: str) -> bytes:
        if not _is_minutes(url):
            raise OSError("биржа не отдала таблицу контрактов")
        return super().answer(url)


def _chart_days(heard: Heard) -> set[date]:
    assert heard.charts, "за запуск не нарисовано ни одного графика"
    return {candle.opens_at.astimezone(MSK).date() for candle in heard.charts[-1].candles}


def _warnings(heard: Heard, event: str) -> list[str]:
    return [row.reason for row in heard.notes
            if row.event == event and row.level is DecisionLevel.WARNING]


@pytest.mark.parametrize("streamed_today", [False, True], ids=["base-ends-before", "stream-today"])
def test_the_whole_hole_is_loaded_and_proven_at_startup(loop, tmp_path, streamed_today) -> None:
    """Стережёт 1, 2, 3: дыра глубже четырёх суток закрыта вся, дни отмечены.

    Мутации: снять `_catch_up` — минут дыры нет; урезать отрезок до четырёх
    суток — нет первых дней; считать отрезок от дня последней минутки —
    на базе с потоком за сегодня отрезок пуст, дыры нет целиком; не передать
    `proof_until` — вчерашний день не подтверждён (не отмечен).
    """
    database = _base(loop, tmp_path, streamed_today=streamed_today)

    _launch(loop, database, HoleyChain(TODAY))

    written = {datetime.fromtimestamp(ts, MSK).date() for ts, _ in _iss_minutes(database, HOLE)}
    assert written == set(HOLE), f"дыра закрыта не вся: есть {sorted(written)}"
    with CandleStore(database) as store:
        unproven = store.days_to_request("MXZ6", HOLE[0], HOLE[-1])
    assert unproven == [], f"дни дыры не подтверждены биржей: {unproven}"


@pytest.mark.parametrize("start", ["vouched-table-refused", "table-empty"])
def test_the_hole_is_loaded_whichever_way_the_start_goes(loop, tmp_path, start) -> None:
    """Стережёт порядок обеих веток запуска: догрузка есть в каждой.

    Таблица ручается за код — догрузка идёт **до** уточнения, и отказ
    уточнения её не отменяет. Таблица пуста — догрузка после уточнения.
    Мутации: убрать вызов `_catch_up` в ветке `_vouched` — при отказе
    уточнения дыра не грузится; убрать его после уточнения — на пустой
    таблице дыра не грузится.
    """
    if start == "table-empty":
        database, chain = _bare_base(tmp_path), HoleyChain(TODAY)
    else:
        database, chain = _base(loop, tmp_path), NoTable(TODAY)

    _launch(loop, database, chain)

    written = {datetime.fromtimestamp(ts, MSK).date() for ts, _ in _iss_minutes(database, HOLE)}
    assert written == set(HOLE), f"дыра закрыта не вся при запуске «{start}»: {sorted(written)}"


def test_the_minutes_of_today_stay_the_streams(loop, tmp_path) -> None:
    """Стережёт 4: сегодняшние минуты потока биржа не переписывает и не дописывает.

    Мутация: догружать по сегодня (`until=сегодня`) — минуты биржи (ранг
    выше) встают на место минут потока, и в базе появляются минуты `iss`
    за сегодня.
    """
    database = _base(loop, tmp_path, streamed_today=True)

    _launch(loop, database, HoleyChain(TODAY))

    assert _today_sources(database) == {Source.BROKER.value: 60}, (
        f"сегодняшние минуты тронуты загрузкой с биржи: {_today_sources(database)}"
    )


def test_the_link_opens_only_on_the_loaded_base(loop, tmp_path) -> None:
    """Стережёт 5 и 11: «Подключиться» при запуске ждёт догрузки и говорит об этом.

    В момент включения связи минуты всей дыры уже в базе — наблюдатель
    соберёт прогрев средней по ним. Строка «Подключение отложено» — одна.
    Мутации: убрать ворота `catching` из `stream` — связь включится
    до загрузки, минут дыры в этот момент ноль; убрать строку — её нет.
    """
    database = _base(loop, tmp_path)

    _, heard, link = _launch(loop, database, HoleyChain(TODAY), connect=True)

    assert link.hole_at_connect, "связь, попрошенная при запуске, так и не открылась"
    assert link.hole_at_connect[0] > 0, "связь открылась раньше, чем догружена дыра"
    said = [row for row in heard.notes if row.event == "Подключение отложено"]
    assert len(said) == 1, f"об ожидании связи сказано {len(said)} раз"


def test_a_second_press_during_the_load_waits_and_is_said_once(loop, tmp_path) -> None:
    """Стережёт 5 и 11: «Подключиться», нажатое ещё раз посреди загрузки, связь не открывает.

    Владелец счёта, не дождавшись, жмёт кнопку снова. Связь всё равно
    открывается одна и только на догруженной базе, а строка «Подключение
    отложено» не повторяется на каждое нажатие. Загрузка держится биржей,
    пока не сделано второе нажатие: без этого оно пришлось бы на конец загрузки.
    Мутации: убрать ворота — второе нажатие откроет связь на базе без дыры;
    говорить строку на каждом нажатии — строк две.
    """
    database = _base(loop, tmp_path)
    chain = GatedMinutes(TODAY)

    async def during(port: HistoryPort, heard: Heard) -> None:
        try:
            for _ in range(500):
                if chain.entered.is_set():
                    break
                await asyncio.sleep(0.01)
            assert chain.entered.is_set(), "догрузка не начиналась — проверка вакуумна"
            port.stream(True)
        finally:
            chain.gate.set()

    _, heard, link = _launch(loop, database, chain, connect=True, during=during)

    assert link.hole_at_connect, "связь, попрошенная при запуске, так и не открылась"
    assert link.hole_at_connect[0] > 0, (
        f"связь открылась посреди загрузки: минут дыры в базе {link.hole_at_connect}"
    )
    said = [row for row in heard.notes if row.event == "Подключение отложено"]
    assert len(said) == 1, f"об ожидании связи сказано {len(said)} раз"


def _monthly(monkeypatch: pytest.MonkeyPatch) -> None:
    from market import ChainNotQuarterly

    async def monthly(self, *args, **kwargs):
        raise ChainNotQuarterly("у MX есть месячные контракты: MXX6")

    monkeypatch.setattr(MarketWorker, "refresh_contracts", monthly)


def _broken_after_load(monkeypatch: pytest.MonkeyPatch) -> None:
    """Сбой после загрузки, мимо всех `except` догрузки: исключение выходит из `_sync`."""

    def broken(self, *args, **kwargs):
        raise RuntimeError("сбой после загрузки минут")

    monkeypatch.setattr(HistoryPort, "_trust_caught_up", broken)


@pytest.mark.parametrize(
    "exit_",
    [
        "exchange-dead", "table-empty-exchange-dead", "monthly", "table-empty-monthly",
        "switch", "exception",
    ],
)
def test_the_link_gate_opens_on_every_exit(loop, tmp_path, monkeypatch, exit_) -> None:
    """Стережёт 6: ворота связи снимаются на каждом выходе запуска.

    Биржа лежит (догрузка и уточнение не удались); таблица не ручается,
    и биржа лежит (до догрузки не дошло); актив месячный — и при таблице,
    за которую ручается база (ворота уже сняла догрузка), и при пустой
    (ворота закрыты, когда биржа назвала актив месячным); код истёк,
    переход на новый; исключение посреди догрузки. Во всех — связь,
    попрошенная при запуске, включена.
    Мутации: убрать снятие ворот из `finally` у `_sync` — связь ждёт
    вечно и без единой строки; снимать их на всех выходах, кроме одного
    (месячный актив, исключение), — падает свой случай.
    """
    instrument = "MXZ6"
    if exit_ in ("table-empty-exchange-dead", "table-empty-monthly"):
        database = _bare_base(tmp_path)
    elif exit_ == "switch":  # MXU6 в настройках истёк: переход на MXZ6 и его загрузка
        database = tmp_path / "userdata" / "candles.sqlite3"
        database.parent.mkdir()
        _seed_mxu6(database, [30, 20, 10])
        instrument = "MXU6"
    else:
        database = _base(loop, tmp_path)
    if exit_ in ("monthly", "table-empty-monthly"):
        _monthly(monkeypatch)
    if exit_ == "exception":
        _broken_after_load(monkeypatch)
    chains = {
        "switch": ExpiredChain(TODAY), "monthly": HoleyChain(TODAY),
        "table-empty-monthly": HoleyChain(TODAY), "exception": HoleyChain(TODAY),
    }
    chain = chains.get(exit_, DeadChain(TODAY))

    _, heard, link = _launch(loop, database, chain, connect=True, instrument=instrument)

    events = [row.event for row in heard.notes]
    assert [one for one in link.switched if one[0]], (
        f"связь не открылась на выходе «{exit_}»: {events}"
    )


@pytest.mark.parametrize("table", ["vouches", "empty"])
def test_a_failed_exchange_says_the_history_is_not_loaded_and_how(loop, tmp_path, table) -> None:
    """Стережёт молчание: отказ биржи — WARNING «История не догружена» с причиной и путём.

    Бой не запрещается (владелец счёта 01.12), но и тишины нет. Таблица
    ручается — отказ приходит в самой догрузке; таблица пуста — отказ
    уточнения, до догрузки не дошло, а его строка обещает повтор только
    уточнению. Путей два, и назван обязан быть каждый: перезапуск
    (догрузка при запуске повторится) и кнопка. Мутации: проглотить отказ
    догрузки; не звать `_say_not_caught_up` — строки нет; выбросить из текста
    любой из двух путей.
    """
    database = _base(loop, tmp_path) if table == "vouches" else _bare_base(tmp_path)

    _, heard, _ = _launch(loop, database, DeadChain(TODAY))

    said = _warnings(heard, "История не догружена")
    assert said, f"отказ догрузки не сказан: {[n.event for n in heard.notes]}"
    assert "нет связи с биржей" in said[0], said[0]
    assert "Загрузить историю" in said[0], f"не сказано про кнопку: {said[0]}"
    assert "запуске программы" in said[0], f"не сказано про перезапуск: {said[0]}"


def test_closing_during_the_load_does_not_open_the_link(loop, tmp_path) -> None:
    """Стережёт 7: закрытие программы посреди догрузки связь не открывает.

    `app/main.py` снимает связь раньше `port.aclose`; отмена загрузки,
    открывшая бы ждущую связь, подняла бы сессию брокера в закрывающейся
    программе. Мутация: при отмене снимать ворота через `_caught_up` —
    связь включится.
    """
    database = _base(loop, tmp_path)
    chain = GatedMinutes(TODAY)

    async def during(port: HistoryPort, heard: Heard) -> None:
        try:
            for _ in range(500):
                if chain.entered.is_set():
                    break
                await asyncio.sleep(0.01)
            assert chain.entered.is_set(), "догрузка не начиналась — проверка вакуумна"
            await port.aclose()
        finally:
            chain.gate.set()

    _, _, link = _launch(loop, database, chain, connect=True, during=during)

    assert not [one for one in link.switched if one[0]], (
        f"связь открыта при закрытии программы: {link.switched}"
    )


def _said_and_trusted(heard: Heard, first: date) -> tuple[list[str], set[date]]:
    """Строки «История не догружена» и дни на графике — с проверкой границы доверия.

    Граница — до первого неподтверждённого дня: его неполные бары в прогон
    не идут, бары дня перед ним — идут (0027).
    """
    days = _chart_days(heard)
    assert first - timedelta(days=1) in days, (
        f"день перед первым неподтверждённым не в прогоне: {sorted(days)}"
    )
    assert first not in days, f"неполные бары неподтверждённого {first} в прогоне: {sorted(days)}"
    return _warnings(heard, "История не догружена"), days


@pytest.mark.parametrize("streamed_today", [False, True], ids=["base-ends-before", "stream-today"])
@pytest.mark.parametrize("length", [6, 5], ids=["six-days", "five-days"])
def test_an_unproven_tail_longer_than_the_broker_window_is_said(
    loop, tmp_path, length, streamed_today
) -> None:
    """Стережёт 8: хвост длиннее окна брокера (4 сут) — WARNING с днями, граница до него.

    Биржа отдала минуты только по первый день хвоста: он и дни за ним
    не подтверждены (обрыв внутри дня от честного конца не отличить).
    Догрузка у брокера смотрит не глубже `MAX_SPAN` и такой хвост сама
    не закроет — молчать нельзя (решение владельца счёта 02.12.2026).
    С потоком за сегодня (база владельца 01.12 при перезапуске в тот же
    день) первый взгляд ставит границу за всей дырой — догрузка обязана её
    **опустить** (ревью 02.12.2026), иначе огрызок обрыва идёт в прогон
    закрытым, а строка говорит обратное.
    Мутации: поднять порог хвоста (`<= MAX_SPAN.days`) — на пяти днях
    строки нет; двигать границу на сегодня — неполные бары первого дня
    на графике; двигать её только вверх (`history_confirmed` вместо
    `_trust_until`) — то же на базе с потоком; промолчать — строки нет.
    """
    first = YESTERDAY - timedelta(days=length - 1)
    database = _base(loop, tmp_path, streamed_today=streamed_today)

    _, heard, _ = _launch(loop, database, HoleyChain(TODAY, last=first))

    said = _warnings(heard, "История не догружена")
    assert said and f"{first:%d.%m}" in said[-1], f"неподтверждённые дни не названы: {said}"
    assert first not in _chart_days(heard), f"огрызок {first} в прогоне как закрытый"
    dropped = [row.reason for row in heard.notes if row.event == "Неполные свечи не в прогоне"]
    assert dropped, (
        "граница доверия не встала перед первым неподтверждённым днём: "
        "неполные бары огрызка прошли в прогон молча"
    )
    if not streamed_today:  # на склейке с потоком день перед хвостом не показывается
        _said_and_trusted(heard, first)


@pytest.mark.parametrize("length", [1, 3, 4], ids=["weekday", "fri-sun", "four-days"])
def test_a_short_unproven_tail_goes_to_the_log_not_the_journal(
    loop, tmp_path, caplog, length
) -> None:
    """Стережёт: хвост до вчера не длиннее окна брокера — техлог, не журнал.

    Запуск до торгов: в будни не подтверждён вчерашний день, в понедельник —
    пт–вс, после коротких праздников — до четырёх суток. Минут сегодняшней
    сессии у биржи ещё нет, и подтвердить их нечем (`D-149`); закроет
    догрузка у брокера по первой минуте потока. WARNING был бы каждую
    неделю (находка test-expert, решение владельца счёта 02.12.2026).
    Граница доверия всё равно встаёт перед хвостом.
    Мутации: WARNING на любой неподтверждённый день — строка в журнале
    (на пт–вс и четырёх днях); опустить порог хвоста — строка на четырёх
    днях; убрать строку техлога — молчание; двигать границу за хвост —
    неполные бары его первого дня на графике.
    """
    caplog.set_level(logging.INFO, logger=port_module.__name__)
    first = YESTERDAY - timedelta(days=length - 1)
    database = _base(loop, tmp_path)

    _, heard, _ = _launch(loop, database, HoleyChain(TODAY, last=first))

    with CandleStore(database) as store:
        unproven = store.days_to_request("MXZ6", HOLE[0], YESTERDAY)
    assert unproven == [first + timedelta(days=i) for i in range(length)], (
        f"фикстура не дала хвост в {length} дн.: {unproven}"
    )
    said, _ = _said_and_trusted(heard, first)
    assert not said, f"обычное утро до торгов — WARNING в журнале: {said}"
    logged = [
        record.getMessage() for record in caplog.records
        if record.name == port_module.__name__ and record.levelno >= logging.INFO
        and "MXZ6" in record.getMessage() and "не подтвердила" in record.getMessage()
    ]
    assert logged, "неподтверждённый хвост не оставил строки в техническом логе"


@pytest.mark.parametrize("yesterday_proven", [True, False], ids=["yesterday-proven", "and-tail"])
def test_a_hole_in_the_middle_is_said_even_when_yesterday_is_proven(
    loop, tmp_path, yesterday_proven
) -> None:
    """Стережёт: дыра в середине — WARNING, подтверждено вчера или нет.

    Отмечены дни посередине дыры, и загрузка идёт двумя запросами. Первый
    приходит пустым (ответ не дошёл): его дни не подтверждены, а за ними —
    подтверждённые. Такую дыру догрузка у брокера не видит вовсе: она
    смотрит от первой минуты потока на четверо суток назад.
    Второй случай — та же дыра плюс неподтверждённый вчерашний день
    (утро до торгов): три дня, по вчера, короче окна брокера, но не подряд.
    Мутация: не проверять, что дни идут подряд по вчера (оставить только
    длину хвоста), — молчание в обоих случаях. Граница доверия здесь
    не проверяется: первый взгляд уже поставил её за дырой (отмеченные дни
    посередине лежали в базе), и сдвинуть её назад нельзя (`_confirm`).
    """
    database = _base(loop, tmp_path)
    middle = HOLE[2:4]
    with CandleStore(database) as store:
        for day in middle:
            store.put_minutes("MXZ6", _session(day), Source.ISS)
        store.mark_days_requested("MXZ6", middle, now=datetime.combine(TODAY, time(12), MSK))

    last = None if yesterday_proven else YESTERDAY
    _, heard, _ = _launch(loop, database, HoleyChain(TODAY, blind=HOLE[0], last=last))

    with CandleStore(database) as store:
        unproven = store.days_to_request("MXZ6", HOLE[0], YESTERDAY)
    expected = HOLE[:2] if yesterday_proven else [*HOLE[:2], YESTERDAY]
    assert unproven == expected, f"фикстура не дала дыру в середине: {unproven}"
    said = _warnings(heard, "История не догружена")
    assert said and f"{HOLE[0]:%d.%m}" in said[-1], f"дыра в середине не названа: {said}"


def test_an_unproven_day_before_a_proven_yesterday_is_said(loop, tmp_path) -> None:
    """Стережёт: неподтверждён позавчерашний день, а вчерашний подтверждён — WARNING.

    Это не хвост по вчера: утро до торгов его не объясняет, а догрузка
    у брокера опирается на минуты вчерашнего дня и позади них не смотрит —
    сама такая дыра не закроется. Вчерашний день отмечен заранее, загрузка
    просит один позавчерашний, и ответ приходит пустым.
    Мутация: считать хвостом дни подряд, кончающиеся вчера **или позавчера**, —
    молчание (дыра в середине из двух дней такую мутацию не ловит: она
    кончается раньше).
    """
    database = _base(loop, tmp_path)
    before = TODAY - timedelta(days=2)
    proven = [day for day in HOLE if day != before]
    with CandleStore(database) as store:
        for day in proven:
            store.put_minutes("MXZ6", _session(day), Source.ISS)
        store.mark_days_requested("MXZ6", proven, now=datetime.combine(TODAY, time(12), MSK))

    _, heard, _ = _launch(loop, database, HoleyChain(TODAY, blind=before))

    with CandleStore(database) as store:
        unproven = store.days_to_request("MXZ6", HOLE[0], YESTERDAY)
    assert unproven == [before], f"фикстура не дала один позавчерашний день: {unproven}"
    said = _warnings(heard, "История не догружена")
    assert said and f"{before:%d.%m}" in said[-1], f"позавчерашний день не назван: {said}"


def test_loaded_partial_bars_join_the_run_and_the_chart(loop, tmp_path) -> None:
    """Стережёт 9 и 10: граница доверия сдвинута, прогон перезапущен после загрузки.

    База **без** сегодняшних минут: первый взгляд ставит границу на конец
    истории перед дырой, и без `history_confirmed` неполные бары
    догруженных дней выпали бы как «пришедшие в этом сеансе». Связь
    не просится — иначе прогон после подключения прятал бы пропавший
    `refresh`. Мутации: снять `history_confirmed` — строка «Неполные
    свечи не в прогоне» и дней дыры на графике нет; снять `refresh` —
    последний график нарисован до загрузки, дней дыры на нём нет.
    """
    database = _base(loop, tmp_path)

    _, heard, _ = _launch(loop, database, HoleyChain(TODAY))

    assert set(HOLE) <= _chart_days(heard), (
        f"догруженных дней нет на графике: {sorted(_chart_days(heard))}"
    )
    dropped = [row.reason for row in heard.notes if row.event == "Неполные свечи не в прогоне"]
    assert not dropped, f"неполные бары догруженных дней выброшены: {dropped}"


def test_the_daily_check_does_not_load_history(loop, tmp_path, monkeypatch) -> None:
    """Стережёт 12: суточное уточнение у биржи минуты не грузит.

    Там может идти бой (0066), и загрузка в его ходу держала бы поток
    данных. Мутация: ставить ворота догрузки на любом уточнении — после
    смены суток к бирже уходит запрос минут.
    """
    monkeypatch.setattr(port_module, "_SYNC_LOOK_MS", 10)
    database = _base(loop, tmp_path)
    chain = HoleyChain(TODAY)
    moment = [datetime.combine(TODAY, time(12), MSK)]
    asked: list[int] = []

    def minutes() -> int:
        return sum(_is_minutes(url) for url in chain.transport.urls)

    def descriptions() -> int:
        return sum("iss.only=description" in url for url in chain.transport.urls)

    async def during(port: HistoryPort, heard: Heard) -> None:
        await port.wait()
        asked.append(minutes())
        seen = descriptions()
        moment[0] += timedelta(days=1)
        for _ in range(300):
            if descriptions() > seen:
                break
            await asyncio.sleep(0.01)
        assert descriptions() > seen, "суточного уточнения не было — проверка вакуумна"
        await port.wait()
        asked.append(minutes())

    _launch(loop, database, chain, clock=lambda: moment[0], during=during)

    assert asked[0] > 0, "догрузки при запуске не было — проверка вакуумна"
    assert asked[1] == asked[0], "суточное уточнение грузило минуты"


def test_a_load_that_ends_by_itself_while_closing_does_not_open_the_link(
    loop, tmp_path
) -> None:
    """Стережёт ревью п. 3: закрытие гасит ждущую связь до того, как `_sync` кончится сам.

    Сборка зовёт `closing()` до снятия связи (`app/main.py`, `_close_live`),
    а загрузка в это время кончается не отменой, а сама — дошла до конца
    или её остановил `stop_loading`. Тогда `_caught_up` открыл бы ждущую
    связь в закрывающейся программе.
    Мутация: `closing()` не гасит ворота и ожидание — связь включается.
    """
    database = _base(loop, tmp_path)
    chain = GatedMinutes(TODAY)

    async def during(port: HistoryPort, heard: Heard) -> None:
        try:
            for _ in range(500):
                if chain.entered.is_set():
                    break
                await asyncio.sleep(0.01)
            assert chain.entered.is_set(), "догрузка не начиналась — проверка вакуумна"
            port.closing()
        finally:
            chain.gate.set()
        await port.wait()

    _, heard, link = _launch(loop, database, chain, connect=True, during=during)

    assert _iss_minutes(database, HOLE), "загрузка не дошла до конца сама — проверка вакуумна"
    assert not link.switched, f"связь открыта в закрывающейся программе: {link.switched}"


def test_aclose_closes_the_gate_first(loop, tmp_path) -> None:
    """Стережёт ревью п. 3, сторону `aclose`: ворота гасятся до снятия задач.

    `aclose` просит загрузку остановиться (`stop_loading`) и ждёт снятия
    прочих задач — `_sync` успевает кончиться сам. Мутация: убрать
    `closing()` из `aclose` — вызова нет.
    """
    called: list[str] = []

    class Recording(HistoryPort):
        def closing(self) -> None:
            called.append("closing")
            super().closing()

    async def main() -> None:
        worker = MarketWorker(tmp_path / "candles.sqlite3")
        port = Recording(worker, values=Settings(instrument="MXZ6"), days=0,
                         sanitize=redact, clock=_noon(TODAY))
        await port.aclose()

    loop.run_until_complete(main())

    assert called == ["closing"], f"`aclose` не гасит ворота связи: {called}"


def test_the_shutdown_tells_the_port_before_the_link_closes() -> None:
    """Стережёт ревью п. 3, сторону сборки: порт узнаёт о закрытии до снятия связи.

    `app/main.py` закрывает связь (`_close_live`) раньше `port.aclose`.
    `_sync`, кончившийся в это время, открыл бы ждущую связь, пока звено
    закрывается. Вход подставной: звено и порт — записи вызовов.
    Мутация: убрать `port.closing()` из `_close_live` — первым идёт звено.
    """
    from app.live_feed import LiveLink
    from app.main import _close_live

    calls: list[str] = []

    class Port:
        def closing(self) -> None:
            calls.append("port.closing")

    class Live:
        async def aclose(self) -> None:
            calls.append("live.aclose")

    asyncio.run(_close_live(cast(LiveLink, Live()), cast(HistoryPort, Port())))

    assert calls == ["port.closing", "live.aclose"], f"порядок закрытия: {calls}"


# -- сборка робота после догрузки у брокера (B-116, решение владельца 03.12) ----

#: Первая минута потока в подставном подключении: торги идут с 10:00.
LEAD = datetime.combine(TODAY, time(10), MSK)


def _record_builds(monkeypatch: pytest.MonkeyPatch) -> list[list[MarketCandle]]:
    """Сборки хода: бары, на которых каждая прогревалась. Сборка — настоящая."""
    built: list[list[MarketCandle]] = []
    original = vars(HistoryPort)["_watcher"]

    async def watcher(self, frame, symbol, candles):
        built.append(list(candles))
        return await original(self, frame, symbol, candles)

    monkeypatch.setattr(HistoryPort, "_watcher", watcher)
    return built


def test_the_robot_is_built_after_the_backfill_reports_not_before(
    loop, tmp_path, monkeypatch
) -> None:
    """Стережёт: первый ход подключения собирается после отчёта догрузки у брокера.

    До первой минуты торгов и до отчёта робота нет: на экране прогон
    по истории с барами, строка «Робот ждёт первой минуты торгов» — одна.
    Отчёт пришёл — ход собран сразу (прогон ставит `backfilled`). Новое
    подключение того же потока (новая первая минута) собранный ход
    не пересобирает. Мутации: убрать ворота из `_advance` — сборка
    до отчёта; не ставить прогон в `backfilled` — сборки после отчёта нет;
    не сказать об ожидании — строки нет; прогон за воротами не по барам
    ряда — он падает, и после строки ожидания экран не перерисован.
    """
    built = _record_builds(monkeypatch)
    database = _base(loop, tmp_path)
    events: list[str] = []
    # Что видел экран, по порядку: прогоны с барами и строки журнала. Последний
    # график сам по себе не довод — он мог остаться от прогона до подключения.
    shown: list[str] = []

    async def during(port: HistoryPort, heard: Heard) -> None:
        port.chart_replaced.connect(
            lambda chart: shown.append("chart" if chart.candles else "empty chart")
        )
        port.decision_appended.connect(lambda row: shown.append(row.event))
        await port.wait()
        port.stream_leads("MXZ6", LEAD)
        await port.wait()
        events.append(f"built {len(built)} before the report")
        waiting = "Робот ждёт первой минуты торгов"
        assert waiting in shown, f"строки ожидания нет: {shown}"
        after = shown[shown.index(waiting):]
        assert "chart" in after and "Прогон не удался" not in after, (
            f"после строки ожидания на экране нет прогона по истории: {after}"
        )
        port.backfilled("MXZ6")
        await port.wait()
        events.append(f"built {len(built)} after the report")
        port.stream_leads("MXZ6", LEAD + timedelta(minutes=30))
        port.refresh("переподключение")
        await port.wait()

    _, heard, link = _launch(
        loop, database, HoleyChain(TODAY), connect=True, backfills=True, during=during
    )

    assert link.switched, "связь не открылась — проверка вакуумна"
    assert events == ["built 0 before the report", "built 1 after the report"], (
        f"ход собран не после отчёта догрузки: {events}"
    )
    assert len(built) == 1, f"сборок хода {len(built)}: после отчёта одна, пересборок нет"
    said = [row for row in heard.notes if row.event == "Робот ждёт первой минуты торгов"]
    assert len(said) == 1, f"об ожидании сборки сказано {len(said)} раз"


def test_a_backfill_that_never_reports_releases_the_robot_at_the_first_closed_bar(
    loop, tmp_path, monkeypatch
) -> None:
    """Стережёт: ожидание не вечное — граница один бар после первой минуты, вслух.

    Догрузка зависла и не отчиталась. Закрылся первый бар после первой
    минуты потока — дальше ждать нельзя, это уже решение: ход собирается,
    в журнале WARNING. Граница — размер свечи из настроек, нового числа нет.
    Мутации: убрать границу (`_bar_after_lead`) — ход не собран никогда;
    промолчать — строки нет.
    """
    built = _record_builds(monkeypatch)
    database = _base(loop, tmp_path)
    workers: list[MarketWorker] = []

    async def during(port: HistoryPort, heard: Heard) -> None:
        await port.wait()
        port.stream_leads("MXZ6", LEAD)
        await port.wait()
        assert not built, "ход собран до отчёта и до бара — проверка вакуумна"
        # Поток пишет минуты сессии: 10:00–10:05, бар 10:00 закрыт.
        await workers[0].put_minutes("MXZ6", _session(TODAY, count=6), Source.BROKER)
        port.refresh("закрылся бар")
        await port.wait()

    _, heard, _ = _launch(
        loop, database, HoleyChain(TODAY), connect=True, backfills=True, during=during,
        workers=workers,
    )

    assert len(built) == 1, f"ход без отчёта догрузки не собран на первом баре: {len(built)}"
    said = _warnings(heard, "Робот собран без догрузки у брокера")
    assert len(said) == 1, f"сборка без отчёта сказана {len(said)} раз"


def test_enabling_live_before_the_robot_is_built_is_refused_aloud(loop, tmp_path) -> None:
    """Стережёт: «Включить бой» до сборки робота — отказ с причиной, не тишина.

    Тот же приём, что у загрузки истории (`_loading`, 0066): отказ
    с тем, что нажать. Заявка до сборки уйти не может — пары нет.
    Мутация: убрать проверку из `_live_blockers` — причины в отказе нет.
    """
    database = _base(loop, tmp_path)

    async def during(port: HistoryPort, heard: Heard) -> None:
        await port.wait()
        port.set_live(True)

    _, heard, _ = _launch(
        loop, database, HoleyChain(TODAY), connect=True, backfills=True, during=during
    )

    refused = [row.reason for row in heard.notes if row.event == "Бой не включён"]
    assert refused and "дождитесь сборки робота" in refused[-1], (
        f"отказ не называет сборку робота: {refused}"
    )


def test_a_short_tail_confirmed_at_the_first_minute_joins_the_warmup_without_a_warning(
    loop, tmp_path, monkeypatch, caplog
) -> None:
    """Стережёт сценарий B-116 до торгов: хвост пт–вс входит в прогрев, журнал тих.

    Запуск до торгов: биржа хвост пт–вс не подтвердила (нечем), неполные
    бары хвоста в прогон не идут — строкой в техлог, не WARNING. Первая
    минута: брокер подтвердил хвост, отчитался — робот собран, и бары
    первого дня хвоста в его прогреве. Мутации: WARNING «Неполные свечи
    не в прогоне» для хвоста — строка в журнале; собирать ход до отчёта —
    в прогреве нет баров хвоста.
    """
    caplog.set_level(logging.INFO, logger=port_module.__name__)
    built = _record_builds(monkeypatch)
    first = YESTERDAY - timedelta(days=2)
    database = _base(loop, tmp_path)

    async def during(port: HistoryPort, heard: Heard) -> None:
        await port.wait()
        port.stream_leads("MXZ6", LEAD)
        port.history_confirmed("MXZ6", LEAD)
        port.backfilled("MXZ6")
        await port.wait()

    _, heard, _ = _launch(
        loop, database, HoleyChain(TODAY, last=first), connect=True, backfills=True,
        during=during,
    )

    assert built, "ход не собран — проверка вакуумна"
    warmed = {in_moscow(candle.time).date() for candle in built[0]}
    assert first in warmed, f"бары подтверждённого хвоста не в прогреве: {sorted(warmed)}"
    dropped = _warnings(heard, "Неполные свечи не в прогоне")
    assert not dropped, f"короткий хвост — WARNING в журнале: {dropped}"
    logged = [record.getMessage() for record in caplog.records
              if "короткого хвоста" in record.getMessage()]
    assert logged, "отброшенные бары хвоста не оставили строки в техлоге"


def test_the_trust_set_by_the_load_survives_a_first_look_that_came_late(
    loop, tmp_path, monkeypatch
) -> None:
    """Стережёт `seen` в `_trust_until`: первый взгляд после догрузки границу не поднимает.

    Первый прогон не дошёл до чтения базы (отказ чтения), первый взгляд
    случился уже после догрузки. База с потоком за сегодня: взгляд поставил
    бы границу на минуту потока — за весь неподтверждённый хвост, и огрызок
    обрыва ушёл бы в прогон закрытым. Мутация: не отмечать `seen` в
    `_trust_until` — огрызок на графике.
    """
    original = vars(HistoryPort)["_candles"]
    failed: list[int] = []

    async def candles(self, frame, symbol, timeframe):
        if not failed:
            failed.append(1)
            raise OSError("база не прочиталась")
        return await original(self, frame, symbol, timeframe)

    database = _base(loop, tmp_path, streamed_today=True)
    monkeypatch.setattr(HistoryPort, "_candles", candles)  # после фикстуры: её запуск свой

    _, heard, _ = _launch(loop, database, HoleyChain(TODAY, last=HOLE[0]))

    assert failed, "первый прогон прочитал базу — проверка вакуумна"
    dropped = [row.reason for row in heard.notes if row.event == "Неполные свечи не в прогоне"]
    assert dropped, (
        "первый взгляд после догрузки поднял границу за неподтверждённый хвост: "
        "огрызок обрыва прошёл в прогон закрытым"
    )


def test_a_new_connection_waits_for_its_own_backfill(loop, tmp_path, monkeypatch) -> None:
    """Стережёт: «Отключиться» и снова «Подключиться» — ход ждёт догрузку нового подключения.

    Отчёт прошлого подключения новому не годится: дыру отключения закрывает
    догрузка по первой минуте нового. До первой минуты нового подключения
    его граница ожидания ещё не известна — первая минута прошлого ею
    не служит: бар, закрывшийся после неё, собрал бы ход без догрузки сразу.
    Строка ожидания — на каждое подключение. Мутации: не сбрасывать отчёты
    в `_observe` — ход собирается сразу после переподключения; не сбрасывать
    первую минуту — сборка «без догрузки» до первой минуты нового
    подключения; не сбрасывать сказанное — строки во втором подключении нет.
    """
    built = _record_builds(monkeypatch)
    database = _base(loop, tmp_path)
    counts: list[int] = []
    workers: list[MarketWorker] = []

    async def during(port: HistoryPort, heard: Heard) -> None:
        await port.wait()
        port.stream_leads("MXZ6", LEAD)
        port.backfilled("MXZ6")
        await port.wait()
        counts.append(len(built))
        # Первое подключение успело закрыть бар 10:00 — минуты 10:00–10:05.
        await workers[0].put_minutes("MXZ6", _session(TODAY, count=6), Source.BROKER)
        port.stream(False)
        await port.wait()
        port.stream(True)
        await port.wait()
        counts.append(len(built))
        port.stream_leads("MXZ6", LEAD + timedelta(hours=1))
        await port.wait()
        counts.append(len(built))
        port.backfilled("MXZ6")
        await port.wait()
        counts.append(len(built))

    _, heard, _ = _launch(
        loop, database, HoleyChain(TODAY), connect=True, backfills=True, during=during,
        workers=workers,
    )

    assert counts == [1, 1, 1, 2], (
        "сборки по подключениям (после отчёта; до первой минуты нового, после неё, "
        f"после его отчёта): {counts}"
    )
    assert not _warnings(heard, "Робот собран без догрузки у брокера"), (
        "новое подключение собрало ход по первой минуте прошлого"
    )
    said = [row for row in heard.notes if row.event == "Робот ждёт первой минуты торгов"]
    assert len(said) == 2, f"об ожидании сказано {len(said)} раз на два подключения"


def test_a_report_for_another_instrument_does_not_build_the_robot(
    loop, tmp_path, monkeypatch
) -> None:
    """Стережёт: отчёт догрузки чужого инструмента ход этого не собирает.

    Инструмент сменили посреди подключения: догрузка прежнего отчиталась
    (или отчиталась бы, не будь снята) — дыру показанного она не закрыла.
    Мутация: собирать ход по любому отчёту — ход собран по чужому отчёту.
    """
    built = _record_builds(monkeypatch)
    database = _base(loop, tmp_path)
    counts: list[int] = []

    async def during(port: HistoryPort, heard: Heard) -> None:
        await port.wait()
        port.stream_leads("MXZ6", LEAD)
        port.backfilled("MXH7")
        await port.wait()
        counts.append(len(built))
        port.backfilled("MXZ6")
        await port.wait()
        counts.append(len(built))

    _launch(loop, database, HoleyChain(TODAY), connect=True, backfills=True, during=during)

    assert counts == [0, 1], f"сборки после чужого отчёта и после своего: {counts}"


def test_todays_dropped_bars_are_said_even_with_a_short_tail(loop, tmp_path) -> None:
    """Стережёт: в техлог уходят только бары короткого хвоста, сегодняшние — в журнал.

    Перезапуск днём: в базе неполные бары сегодняшнего потока, биржа
    не подтвердила хвост до вчера. Граница доверия встаёт перед хвостом,
    и отброшены бары и хвоста, и сегодняшние. Хвост закроет догрузка
    у брокера; сегодняшние бары — это бары, по которым робот торговал бы,
    и об их выпадении молчать нельзя. Мутация: считать хвостом и сегодняшний
    день — WARNING «Неполные свечи не в прогоне» пропадает.
    """
    database = _base(loop, tmp_path)
    with CandleStore(database) as store:
        holey = [candle for candle in _session(TODAY, count=60) if candle.time.minute % 5 != 2]
        store.put_minutes("MXZ6", holey, Source.BROKER)

    _, heard, _ = _launch(loop, database, HoleyChain(TODAY, last=YESTERDAY - timedelta(days=2)))

    assert not _warnings(heard, "История не догружена"), (
        "хвост до вчера не короткий — проверка вакуумна"
    )
    dropped = _warnings(heard, "Неполные свечи не в прогоне")
    assert dropped, "сегодняшние неполные бары выпали из прогона молча"


def test_aclose_closes_the_gate_before_it_stops_the_load(loop, tmp_path, monkeypatch) -> None:
    """Стережёт ревью п. 3, сторону `aclose`: ворота гаснут раньше остановки загрузки.

    `stop_loading` кончает загрузку не отменой, а сама: `_sync` доходит
    до `_caught_up`, пока `aclose` ждёт снятия прочих задач, — и открыл бы
    ждущую связь, если ворота ещё открыты. Мутация: звать `closing()`
    в конце `aclose` — первой идёт остановка загрузки.
    """
    database = _base(loop, tmp_path)
    order: list[str] = []
    stop, closing = vars(MarketWorker)["stop_loading"], vars(HistoryPort)["closing"]

    def recording_stop(self, *args, **kwargs):
        order.append("stop_loading")
        return stop(self, *args, **kwargs)

    def recording_closing(self) -> None:
        order.append("closing")
        closing(self)

    monkeypatch.setattr(MarketWorker, "stop_loading", recording_stop)
    monkeypatch.setattr(HistoryPort, "closing", recording_closing)
    chain = GatedMinutes(TODAY)

    async def during(port: HistoryPort, heard: Heard) -> None:
        try:
            for _ in range(500):
                if chain.entered.is_set():
                    break
                await asyncio.sleep(0.01)
            assert chain.entered.is_set(), "догрузка не начиналась — проверка вакуумна"
            await port.aclose()
        finally:
            chain.gate.set()

    _launch(loop, database, chain, connect=True, during=during)

    assert "stop_loading" in order, f"загрузку не просили остановиться — проверка вакуумна: {order}"
    assert order[:2] == ["closing", "stop_loading"], f"порядок в `aclose`: {order}"
