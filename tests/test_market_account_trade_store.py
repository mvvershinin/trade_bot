"""Сделки счёта у брокера в базе: таблица `account_trade` (решение 0076).

Каждая проверка начинается с того, что сломается и что увидит человек.
Чистка текста таблицы стережётся вместе с остальными таблицами по байтам
файла базы — `tests/test_market_journal.py::test_the_whole_database_file_holds_no_token`.
"""

from __future__ import annotations

import pathlib
import sqlite3
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from market.account_trades import AccountTrade
from market.commands import CommandSide
from market.journal import RunOrigin, SessionRecord
from market.storage import CandleStore
from tests.market_helpers import msk

#: Схема, которую читает выпущенная сборка 0.3.x. Её база обязана открываться
#: ею и после того, как её открыла новая программа (решение 0076 п. 5).
RELEASED_SCHEMA = 7

ACCOUNT = "agreement-1"
OTHER_ACCOUNT = "agreement-2"


@pytest.fixture
def store(tmp_path: pathlib.Path) -> Iterator[CandleStore]:
    with CandleStore(tmp_path / "candles.sqlite3") as opened:
        yield opened


def _trade(
    number: int,
    at: datetime,
    *,
    account: str = ACCOUNT,
    side: CommandSide = CommandSide.BUY,
    volume: int = 1,
    price: float = 100.0,
    order_num: int | None = 7001,
    class_code: str | None = "SPBFUT",
) -> AccountTrade:
    return AccountTrade(
        trade_num=number, order_num=order_num, ticker="MXH7", side=side,
        volume=volume, price=price, at=at, account=account, class_code=class_code,
    )


def test_an_old_database_gets_the_table_without_leaving_the_released_schema(
    tmp_path: pathlib.Path,
) -> None:
    """База 0.3.x получает таблицу, а номер схемы остаётся тем, который 0.3.x читает.

    Сломается: таблицу завели подъёмом `user_version` → откат на 0.3.x
    отказывает открыть базу («создана более новой версией»), журналы недоступны.

    Сломается и обратное: таблица заводится только цепочкой миграций →
    на базе 0.3.x (схема та же, таблицы нет) запись сделок счёта падает.
    """
    path = tmp_path / "candles.sqlite3"
    with CandleStore(path):
        pass
    raw = sqlite3.connect(path)
    raw.execute("DROP TABLE account_trade")
    raw.execute(f"PRAGMA user_version = {RELEASED_SCHEMA}")
    raw.commit()
    raw.close()

    with CandleStore(path) as store:
        assert store.record_account_trades([_trade(1, msk(2026, 12, 24, 10, 0))]) == 1

    raw = sqlite3.connect(path)
    ((version,),) = raw.execute("PRAGMA user_version").fetchall()
    raw.close()
    assert version == RELEASED_SCHEMA, (
        f"схема базы стала {version}: сборка 0.3.x (схема {RELEASED_SCHEMA}) "
        "эту базу больше не откроет"
    )


def test_a_repeated_trade_is_one_row_and_stays_out_of_the_robot_executions(
    tmp_path: pathlib.Path,
) -> None:
    """Повтор сделки — не вторая строка; в исполнения робота сделки счёта не идут.

    Сломается: повтор сделки дал вторую строку → одна сделка счёта стоит
    в «Сделках» дважды: догрузка с последней сохранённой сделки повторяет её
    на стыке при каждом заходе.

    Сломается: сделки счёта легли в `broker_execution` → итог дня робота
    и первый убыток дня (решение 0072) считают чужую сделку.
    """
    path = tmp_path / "candles.sqlite3"
    at = msk(2026, 12, 24, 10, 0)
    with CandleStore(path) as store:
        first = [_trade(1, at), _trade(2, at + timedelta(minutes=1))]
        assert store.record_account_trades(first) == 2
        again = [
            _trade(2, at + timedelta(minutes=1)),
            _trade(3, at + timedelta(minutes=2)),
            _trade(3, at + timedelta(minutes=2)),
        ]
        assert store.record_account_trades(again) == 1, "повтор назван новой сделкой"
        got = store.account_trades(at, at + timedelta(hours=1), account=ACCOUNT)

    assert [trade.trade_num for trade in got] == [1, 2, 3]
    raw = sqlite3.connect(path)
    ((executions,),) = raw.execute("SELECT COUNT(*) FROM broker_execution").fetchall()
    raw.close()
    assert executions == 0, "сделки счёта попали в исполнения робота — итог дня врёт"


def test_trades_come_back_whole_in_their_period_and_account(store: CandleStore) -> None:
    """Сделки возвращаются целыми, в своём периоде и только своего счёта.

    Сломается: время записано не той кодировкой или не в том поясе →
    сделка в «Сделках» на часы в стороне от своей свечи или выпадает из дня.

    Сломается: граница периода включена с обеих сторон → сделка на стыке
    двух соседних запросов показана дважды.

    Сломается: выдача не по счёту → в «Сделках» одного счёта сделки второго
    (в `userdata/` бывает два токена на два счёта).

    Сломается: колонки перепутаны при записи или чтении → не та сторона,
    объём или цена у сделки «С биржи».
    """
    start = msk(2026, 12, 24, 10, 0)
    in_utc = (start + timedelta(minutes=30)).astimezone(timezone.utc)
    middle = _trade(
        20, in_utc, side=CommandSide.SELL, volume=3, price=101.5,
        order_num=None, class_code=None,
    )
    store.record_account_trades([
        _trade(30, start + timedelta(hours=1)),
        middle,
        _trade(10, start),
        _trade(40, start + timedelta(minutes=10), account=OTHER_ACCOUNT),
    ])

    got = store.account_trades(start, start + timedelta(hours=1), account=ACCOUNT)

    assert [trade.trade_num for trade in got] == [10, 20], (
        "в период попало не то: левая граница входит, правая нет, чужой счёт не входит"
    )
    assert got[1] == middle, f"сделка вернулась не той: {got[1]!r}"
    assert (got[1].at.hour, got[1].at.minute, got[1].at.utcoffset()) == (
        10, 30, timedelta(hours=3)
    ), f"время сделки не по МСК: {got[1].at!r}"


def test_the_latest_trade_moment_is_per_account(store: CandleStore) -> None:
    """Последняя сохранённая сделка — по своему счёту.

    Сломается: последний момент берётся не по своему счёту → догрузка
    второго счёта начинается с чужой последней сделки, и его сделки
    до неё не загружаются никогда.
    """
    assert store.latest_account_trade_at(ACCOUNT) is None
    mine = msk(2026, 12, 24, 10, 5)
    theirs = msk(2026, 12, 24, 15, 0)
    store.record_account_trades([
        _trade(2, mine),
        _trade(1, mine - timedelta(minutes=5)),
        _trade(3, theirs, account=OTHER_ACCOUNT),
    ])
    assert store.latest_account_trade_at(ACCOUNT) == mine
    assert store.latest_account_trade_at(OTHER_ACCOUNT) == theirs


def test_the_first_live_moment_comes_from_a_live_run_only(store: CandleStore) -> None:
    """Начало боя — только от боевого прогона.

    Сломается: начало боя взято с прогона по истории или симуляции →
    первая загрузка сделок счёта начинается не с того дня: тянет месяцы,
    в которые робот не торговал, или пропускает его первые боевые сделки.
    """
    assert store.first_live_at() is None
    store.open_journal_session(SessionRecord(RunOrigin.BACKTEST), now=msk(2026, 11, 1, 10, 0))
    store.open_journal_session(SessionRecord(RunOrigin.PAPER), now=msk(2026, 11, 2, 10, 0))
    assert store.first_live_at() is None, "боя не было, а первый боевой момент назван"

    first = msk(2026, 11, 10, 9, 30)
    store.open_journal_session(SessionRecord(RunOrigin.LIVE), now=first)
    store.open_journal_session(SessionRecord(RunOrigin.LIVE), now=msk(2026, 11, 20, 9, 30))
    assert store.first_live_at() == first


#: Таблица сделок счёта, какой её завела сборка 25.12.2026 — дословно,
#: без суммы контракта и ГО. Так она стоит в базе владельца (205 строк).
_TABLE_OF_25_DECEMBER = """
CREATE TABLE account_trade (
    account    TEXT    NOT NULL,
    trade_num  INTEGER NOT NULL,
    order_num  INTEGER,
    ticker     TEXT    NOT NULL,
    class_code TEXT,
    side       TEXT    NOT NULL CHECK (side IN ('buy', 'sell')),
    volume     INTEGER NOT NULL CHECK (volume >= 1),
    price      REAL    NOT NULL,
    at         INTEGER NOT NULL,
    PRIMARY KEY (account, trade_num)
) WITHOUT ROWID;
"""


def test_trades_saved_before_the_amounts_survive_the_new_program_with_a_copy(
    tmp_path: pathlib.Path,
) -> None:
    """База со сделками без ГО: строки целы, колонка есть, рядом копия.

    Сломается: колонка не дописана → новая программа падает на первой записи
    сделок счёта или не открывает базу владельца. Сломается копия → правка
    схемы базы прошла без копии, и откатиться владельцу не на что.
    Сломается номер схемы → откат на 0.3.x отказывает открыть базу.
    """
    path = tmp_path / "candles.sqlite3"
    with CandleStore(path):
        pass
    raw = sqlite3.connect(path)
    raw.execute("DROP TABLE account_trade")
    raw.executescript(_TABLE_OF_25_DECEMBER)
    at = int(msk(2026, 12, 23, 8, 2).timestamp())
    raw.executemany(
        "INSERT INTO account_trade VALUES (?, ?, ?, 'MXH7', 'SPBFUT', 'buy', 1, 221650.0, ?)",
        [(ACCOUNT, number, 7000 + number, at + number) for number in (1, 2, 3)],
    )
    raw.execute(f"PRAGMA user_version = {RELEASED_SCHEMA}")
    raw.commit()
    raw.close()

    with CandleStore(path) as store:
        backup = store.backup
        got = store.account_trades(
            msk(2026, 1, 26, 0, 0), msk(2027, 1, 1, 0, 0), account=ACCOUNT
        )
        store.record_account_trades([_trade(4, msk(2026, 12, 24, 10, 0))])

    assert [trade.trade_num for trade in got] == [1, 2, 3], "сделки счёта потеряны"
    assert {trade.go for trade in got} == {None}
    assert backup is not None and backup.exists(), "схема правлена без копии рядом"
    copy = sqlite3.connect(backup)
    ((kept,),) = copy.execute("SELECT COUNT(*) FROM account_trade").fetchall()
    copy.close()
    assert kept == 3, "в копии нет сделок, снятых до правки"
    raw = sqlite3.connect(path)
    ((version,),) = raw.execute("PRAGMA user_version").fetchall()
    raw.close()
    assert version == RELEASED_SCHEMA


#: Таблица сделок счёта сборки 26.12.2026 (утро) — с полями `contract_amount`
#: и `go` из списка сделок, и таблица комиссий по биржевому номеру. Так база
#: владельца стоит после того дня: у всех 205 сделок `go` = 0.
_TABLES_OF_26_DECEMBER = """
CREATE TABLE account_trade (
    account    TEXT    NOT NULL,
    trade_num  INTEGER NOT NULL,
    order_num  INTEGER,
    ticker     TEXT    NOT NULL,
    class_code TEXT,
    side       TEXT    NOT NULL CHECK (side IN ('buy', 'sell')),
    volume     INTEGER NOT NULL CHECK (volume >= 1),
    price      REAL    NOT NULL,
    at         INTEGER NOT NULL,
    contract_amount REAL CHECK (contract_amount >= 0),
    go REAL CHECK (go >= 0),
    PRIMARY KEY (account, trade_num)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS order_commission (
    account    TEXT    NOT NULL,
    order_num  INTEGER NOT NULL,
    commission REAL    CHECK (commission >= 0),
    at         INTEGER NOT NULL,
    PRIMARY KEY (account, order_num)
) WITHOUT ROWID;
"""


def test_broker_zero_margins_are_forgotten_and_the_real_one_is_written(
    tmp_path: pathlib.Path,
) -> None:
    """База 26.12.2026 с ГО 0 от брокера: нули стёрты при открытии, настоящее ГО ложится.

    Сломается стирание → у 205 сделок владельца в «Сделках» «0 ₽» вместо «—»,
    а «первое значение навсегда» не пускает настоящее ГО ни одной из них.
    Сломается «только ноль» (стирается любое ГО) → после каждого перезапуска
    у вчерашних сделок в «Сделках» «—», и вернуть ГО нечем: сделке старше
    десяти минут оно больше не ставится (`app.account_trades.FRESH`).
    Сломается открытие базы с лишними колонкой и таблицей → либо отказ
    открыть базу владельца, либо копия базы при каждом запуске.
    Сломается номер схемы → откат на 0.3.x отказывает открыть базу.
    """
    path = tmp_path / "candles.sqlite3"
    with CandleStore(path):
        pass
    raw = sqlite3.connect(path)
    raw.execute("DROP TABLE account_trade")
    raw.executescript(_TABLES_OF_26_DECEMBER)
    at = msk(2026, 12, 23, 8, 2)
    raw.executemany(
        "INSERT INTO account_trade VALUES "
        "(?, ?, 7001, 'MXH7', 'SPBFUT', 'buy', ?, 225875.0, ?, 225875.0, 0.0)",
        [(ACCOUNT, number, number, int(at.timestamp())) for number in (1, 2)],
    )
    raw.execute("INSERT INTO order_commission VALUES (?, 7001, 33.16, 0)", (ACCOUNT,))
    raw.execute(f"PRAGMA user_version = {RELEASED_SCHEMA}")
    raw.commit()
    raw.close()

    with CandleStore(path) as store:
        backup = store.backup
        forgotten = store.account_trades(at, at + timedelta(minutes=1), account=ACCOUNT)
        store.record_account_trades([replace(_trade(2, at, volume=2), go=45_245.0)])
        got = store.account_trades(at, at + timedelta(minutes=1), account=ACCOUNT)
    with CandleStore(path) as again:
        second = again.backup
        kept = again.account_trades(at, at + timedelta(minutes=1), account=ACCOUNT)

    assert [trade.go for trade in forgotten] == [None, None], "ноль брокера остался ГО"
    assert [trade.go for trade in got] == [None, 45_245.0], "настоящее ГО не легло на место нуля"
    assert [trade.go for trade in kept] == [None, 45_245.0], (
        "перезапуск программы стёр настоящее ГО вместе с нулями брокера"
    )
    assert (backup, second) == (None, None), "лишние колонка и таблица дали копию базы"
    raw = sqlite3.connect(path)
    ((version,),) = raw.execute("PRAGMA user_version").fetchall()
    raw.close()
    assert version == RELEASED_SCHEMA


def test_the_first_margin_of_a_trade_stays(store: CandleStore) -> None:
    """ГО дописывается в лежащую строку без него, но не переписывается и новой строки не даёт.

    Сломается дописывание → свежая сделка, записанная до того, как программа
    прочитала портфель с её позицией, навсегда стоит в «Сделках» с «—».
    Сломается «первое значение навсегда» → повторное чтение затирает ГО
    сделки более поздним, и в колонке «ГО» не то, что было на момент заявки.
    Сломается «пустота не стирает» → чтение без ГО стирает записанное.
    """
    at = msk(2026, 12, 23, 8, 2)
    assert store.record_account_trades([_trade(1, at), _trade(2, at)]) == 2

    assert store.record_account_trades([replace(_trade(1, at), go=22_622.5), _trade(3, at)]) == 1
    assert store.record_account_trades([_trade(1, at)]) == 0
    assert store.record_account_trades([replace(_trade(1, at), go=23_000.0)]) == 0

    got = {
        trade.trade_num: trade
        for trade in store.account_trades(at, at + timedelta(minutes=1), account=ACCOUNT)
    }
    assert got[1].go == 22_622.5
    assert got[1].price == 100.0, "у лежащей строки переписано не только ГО"
    assert got[2].go is None
