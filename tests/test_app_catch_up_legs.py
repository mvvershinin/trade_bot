"""Догрузка хвоста прежнего контракта склейки при запуске (B-056).

Снимок владельца счёта 25.12.2026: склейка «MXZ6 → MXH7», в базе MXZ6 кончается
13.12, дней 14–16.12 нет. Догрузка при запуске знала только код из настроек,
переход на новый код грузил его с рубежа, и хвост прежнего контракта до рубежа
не грузил никто: на склейке дыра в днях, расчёта и свечей под реальными
сделками этих дней нет. То же было с MXU6 05.09–16.09 (B-056).

Что стережётся
--------------
1. Запуск на действующем коде догружает недостающие дни прежнего контракта
   в его периоде, и они подтверждены биржей — иначе дыра осталась бы.
2. То же при переходе на новый код при запуске — так и было 21.12.
3. Не догрузилось (отказ биржи, оборванный ответ) — WARNING «История
   не догружена» с кодом, днями и причиной, а не тишина.

Подставной мир — `Chain`: период MXU6 [сегодня−40, сегодня−7], MXZ6 с
сегодня−6. В базе MXU6 есть по сегодня−12, хвоста сегодня−11…сегодня−7 нет.
"""

from __future__ import annotations

import pathlib
import sqlite3
import urllib.parse
from datetime import date, datetime, time, timedelta

import pytest

from market import MSK, CandleStore, Source
from market.storage import ContractRow
from tests.test_app_catch_up import HoleyChain, _launch
from tests.test_app_contract_sync import ExpiredChain
from tests.test_ui_contract_load import ROLL_BACK, TODAY, Heard, _seed_mxu6
from ui.models import DecisionLevel

#: Хвост MXU6 до рубежа MXZ6, которого в базе нет: 12.09–16.09.
TAIL = [TODAY - timedelta(days=back) for back in range(11, ROLL_BACK, -1)]
#: Последний день торгов MXU6 — день рубежа MXZ6: им доказывается хвост.
MXU6_LAST = TODAY - timedelta(days=ROLL_BACK)


def _iss_days(database: pathlib.Path, symbol: str) -> dict[date, int]:
    """Минуты биржи по дням — своим чтением, мимо хранилища."""
    with sqlite3.connect(f"file:{database}?mode=ro", uri=True) as db:
        rows = db.execute(
            "SELECT ts FROM minute_candle WHERE symbol = ? AND source = ?",
            (symbol, Source.ISS.value),
        ).fetchall()
    found: dict[date, int] = {}
    for (ts,) in rows:
        day = datetime.fromtimestamp(int(ts), MSK).date()
        found[day] = found.get(day, 0) + 1
    return found


def _base(tmp_path: pathlib.Path, *, table: bool) -> pathlib.Path:
    """MXU6 по сегодня−12; `table` — таблица контрактов ручается за MXZ6."""
    database = tmp_path / "userdata" / "candles.sqlite3"
    database.parent.mkdir()
    _seed_mxu6(database, range(40, 11, -1))
    if table:
        with CandleStore(database) as store:
            store.put_contracts([
                ContractRow("MXU6", last_trade_day=MXU6_LAST,
                            active_from=TODAY - timedelta(days=40),
                            active_to=TODAY - timedelta(days=ROLL_BACK + 1)),
                ContractRow("MXZ6", last_trade_day=TODAY + timedelta(days=80),
                            active_from=TODAY - timedelta(days=ROLL_BACK)),
            ], now=datetime.combine(TODAY, time(9), MSK))
    return database


class Expired(ExpiredChain):
    """MXU6 истёк в день рубежа MXZ6, как у настоящих контрактов."""

    def __init__(self, today: date) -> None:
        super().__init__(today)
        self.last_days["MXU6"] = MXU6_LAST


class Tail(HoleyChain):
    """Биржа с настоящим последним днём MXU6 и, по желанию, отказом на его минутах."""

    def __init__(self, today: date, *, refuse: bool = False, last: date | None = None) -> None:
        super().__init__(today, last=last)
        self.last_days["MXU6"] = MXU6_LAST
        self.refuse = refuse

    def answer(self, url: str) -> bytes:
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        if self.refuse and "/securities/MXU6/candles" in url and query.get("interval") == "1":
            raise OSError("биржа не отдала минуты")
        return super().answer(url)


def _warnings(heard: Heard, event: str) -> list[str]:
    return [row.reason for row in heard.notes
            if row.event == event and row.level is DecisionLevel.WARNING]


def test_startup_loads_the_tail_of_the_previous_contract(loop, tmp_path) -> None:
    """Стережёт 1: сломается — на склейке дыра 12.09–16.09, свечей и расчёта нет.

    Мутации: убрать `_fetch_missed_legs` из `_catch_up` — минут хвоста нет;
    не передать `proof_until` — последний день хвоста не подтверждён и
    перезапрашивается на каждом запуске.
    """
    database = _base(tmp_path, table=True)

    _, heard, _ = _launch(loop, database, Tail(TODAY), instrument="MXZ6")

    loaded = _iss_days(database, "MXU6")
    assert [day for day in TAIL if not loaded.get(day)] == [], (
        f"хвост MXU6 до рубежа не догружен: есть {sorted(loaded)[-6:]}"
    )
    with CandleStore(database) as store:
        unproven = store.days_to_request("MXU6", TAIL[0], TAIL[-1])
    assert unproven == [], f"дни хвоста не подтверждены биржей: {unproven}"
    said = [row.reason for row in heard.notes if row.event == "Догружен прежний контракт"]
    assert said and f"MXU6 {TAIL[0]:%d.%m}–{TAIL[-1]:%d.%m}" in said[0], said


def test_the_switch_at_startup_loads_the_tail_of_the_expired_contract(loop, tmp_path) -> None:
    """Стережёт 2: случай 21.12 — в настройках истёкший код, переход при запуске.

    Сломается — новый код загружен с рубежа, а хвост прежнего до рубежа
    пуст. Мутация: убрать `_fetch_missed_legs` из `_load_switched`.
    """
    database = _base(tmp_path, table=False)

    port, _, _ = _launch(loop, database, Expired(TODAY), instrument="MXU6")

    assert port.values.instrument == "MXZ6", "перехода на MXZ6 не было — проверять нечего"
    loaded = _iss_days(database, "MXU6")
    assert [day for day in TAIL if not loaded.get(day)] == [], (
        f"хвост истёкшего MXU6 после перехода не догружен: есть {sorted(loaded)[-6:]}"
    )


@pytest.mark.parametrize(
    ("chain", "why", "missing"),
    [
        (Tail(TODAY, refuse=True), "биржа не отдала минуты", TAIL),
        (Tail(TODAY, last=TAIL[1]), "ответ мог оборваться", TAIL[1:]),
    ],
    ids=["exchange-refused", "answer-cut"],
)
def test_a_tail_not_loaded_is_said_with_days_and_reason(
    loop, tmp_path, chain, why, missing
) -> None:
    """Стережёт 3: сломается — дыра на склейке без единого слова.

    Мутации: проглотить отказ в `_fetch_leg`; не сказать неподтверждённые
    дни; потерять в строке код, дни или путь догрузки.
    """
    database = _base(tmp_path, table=True)

    _, heard, _ = _launch(loop, database, chain, instrument="MXZ6")

    said = [text for text in _warnings(heard, "История не догружена") if "MXU6" in text]
    assert said, f"недогруженный хвост MXU6 не сказан: {[n.event for n in heard.notes]}"
    assert f"MXU6 {missing[0]:%d.%m}–{missing[-1]:%d.%m} не загружены" in said[0], said[0]
    assert why in said[0], said[0]
    assert "Загрузить историю" in said[0] and "запуске" in said[0], said[0]

