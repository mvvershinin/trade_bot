"""Сделки счёта у брокера: загрузка и отделение сделок робота (F-004, решение 0076).

Ответы брокера подставные: страницы списка (16) разбираются настоящим
`parse_trades_page`, сети и токена здесь нет. Хранилище — заглушка с теми же
тремя методами, что у `CandleStore`; позиция до первой сделки проверяется
на настоящей базе во временной папке — её читает `read_beside`.
"""

from __future__ import annotations

import asyncio
import pathlib
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any, TypeVar, cast
from uuid import uuid4

import pytest

from app.account_trades import (
    FRESH,
    REREAD,
    TRADES_FLOOR,
    AccountTradeBook,
    AccountTradesWatch,
    MarginMemory,
    PortfolioRead,
    load_account_trades,
    load_start,
    split_by_robot,
)
from app.beside_trades import Anchor, Piece, Shown, read_beside
from app.live_feed import LiveLink
from broker.account import Holdings, read_holdings
from broker.errors import NoConnection
from broker.orders import TradesPage, TradesQuery, parse_trades_page
from market import MSK, CandleStore, MarketWorker, Timeframe
from market.account_trades import AccountTrade
from market.commands import BrokerCommand, BrokerExecution, CommandAction, CommandSide
from ui.models import Connection, DecisionLevel, TradesLoad

_T = TypeVar("_T")

ACCOUNT = "AGREEMENT-1"
SINCE = datetime(2026, 12, 25, 0, 0, tzinfo=MSK)
AT = datetime(2026, 11, 16, 10, 0, 3, tzinfo=MSK)
#: Живой вид ключа исполнения робота (16.11.2026) и номер, который из него читается.
LIVE_EXECUTION_ID = "SPBFUT-2MdIMbEWy3i-S-1-1-N"
LIVE_TRADE_NUM = 1984994572652024982


def row(num: int, **changes: object) -> dict[str, object]:
    """Строка списка сделок (16): покупка 1 MXZ6 в 10:00:05 МСК. `None` — поля нет."""
    base: dict[str, object] = {
        "tradeNum": num, "orderNum": 7, "ticker": "MXZ6", "classCode": "SPBFUT",
        "side": "1", "tradeDateTime": "2026-12-25T07:00:05Z", "price": 244875.0,
        "tradeQuantity": 1.0, "go": 25000.0,
    }
    base.update(changes)
    return {key: value for key, value in base.items() if value is not None}


class Broker:
    """Список сделок по страницам. Помнит, что спрашивали; отказ отдаёт один раз."""

    def __init__(self, *pages: dict[str, object] | Exception) -> None:
        self.pages = list(pages)
        self.asked: list[TradesQuery] = []

    async def search(self, query: TradesQuery) -> TradesPage:
        self.asked.append(query)
        answer = self.pages[min(query.page, len(self.pages) - 1)]
        if isinstance(answer, Exception):
            self.pages.pop(0)
            raise answer
        return parse_trades_page(answer)


class Book:
    """Хранилище вместо `CandleStore`: повтор номера сделки второй строки не даёт."""

    def __init__(
        self,
        *,
        latest: datetime | None = None,
        first_live: datetime | None = SINCE,
    ) -> None:
        self.latest = latest
        self.first_live = first_live
        self.recorded: list[AccountTrade] = []

    def record_account_trades(self, trades: Sequence[AccountTrade]) -> int:
        known = {trade.trade_num for trade in self.recorded}
        fresh = [trade for trade in trades if trade.trade_num not in known]
        self.recorded.extend(fresh)
        return len(fresh)

    def latest_account_trade_at(self, account: str) -> datetime | None:
        return self.latest

    def first_live_at(self) -> datetime | None:
        return self.first_live


def watch(
    broker: Broker, book: Book, said: list[tuple[str, DecisionLevel]], *accounts: str | None
) -> AccountTradesWatch:
    """Опрос на подставных брокере и хранилище; договоры портфеля — по очереди."""
    answers = list(accounts or (ACCOUNT,))

    async def account_of() -> PortfolioRead:
        account = answers.pop(0) if len(answers) > 1 else answers[0]
        return PortfolioRead(account, datetime.now(tz=MSK), Holdings(account, ()))

    async def books(work: Callable[[AccountTradeBook], _T]) -> _T:
        return work(book)

    return AccountTradesWatch(
        search=broker.search,
        account_of=account_of,
        books=books,
        say=lambda event, reason, level: said.append((reason, level)),
    )


def trade(
    num: int, *, at: datetime, price: float = 244875.0, account: str = ACCOUNT
) -> AccountTrade:
    """Продажа 1 MXZ6 на счёте."""
    return AccountTrade(
        trade_num=num, order_num=None, ticker="MXZ6", side=CommandSide.SELL, volume=1,
        price=price, at=at, account=account,
    )


def robot_command(key: str) -> BrokerCommand:
    """Команда робота «продать 1 MXZ6» в журнале команд."""
    return BrokerCommand(
        client_order_id=key, action=CommandAction.CREATE, order_id="open:short",
        symbol="MXZ6", side=CommandSide.SELL, volume=1, account=ACCOUNT,
    )


def execution(
    execution_id: str, key: str, *, at: datetime, price: float = 244875.0
) -> BrokerExecution:
    """Исполнение 1 контракта по заявке с ключом `key`."""
    return BrokerExecution(
        execution_id=execution_id, client_order_id=key, volume=1, price=price, at=at,
    )


# ------------------------------------------------------------------ загрузка


def test_every_page_of_the_trade_list_is_loaded_in_time_order() -> None:
    """Все страницы списка, по времени сделки, от `since`.

    Сломается обход страниц → сделки со второй страницы и дальше не попадут
    в «Сделки», и чужую сделку владелец счёта не увидит.
    """
    broker = Broker(
        {"records": [row(1), row(2)], "totalRecords": 5, "totalPages": 3},
        {"records": [row(3), row(4)], "totalRecords": 5, "totalPages": 3},
        {"records": [row(5)], "totalRecords": 5, "totalPages": 3},
    )

    loaded = asyncio.run(
        load_account_trades(broker.search, account=ACCOUNT, since=SINCE, size=2)
    )

    assert [one.trade_num for one in loaded.trades] == [1, 2, 3, 4, 5]
    assert [query.page for query in broker.asked] == [0, 1, 2]
    assert {(query.start, query.sort) for query in broker.asked} == {
        (SINCE, ("tradeDateTime,asc",))
    }
    assert {one.account for one in loaded.trades} == {ACCOUNT}


def test_a_row_without_a_price_is_skipped_aloud_and_the_rest_is_recorded() -> None:
    """Строка без цены пропущена вслух, остальные записаны.

    Сломается учёт пропуска → строка списка исчезнет молча, и владелец счёта
    не узнает, что сделку со счёта программа не показала (правило 13).
    """
    broker = Broker({"records": [row(11), row(12, price=None)], "totalPages": 1})
    book = Book()
    said: list[tuple[str, DecisionLevel]] = []

    fresh = asyncio.run(watch(broker, book, said).load_once())

    assert fresh == 1
    assert [one.trade_num for one in book.recorded] == [11]
    warnings = [text for text, level in said if level is DecisionLevel.WARNING]
    assert len(warnings) == 1, said
    assert "пропущены" in warnings[0] and "12" in warnings[0] and "цены" in warnings[0]


def test_the_first_load_starts_on_the_first_live_day_and_later_ones_at_the_last_trade() -> None:
    """Впервые — с начала первого боевого дня, дальше — от последней сделки с запасом.

    Сломается начало загрузки → чужая сделка утром первого боевого дня или после
    последней сохранённой не попадёт в «Сделки», либо каждый заход будет качать
    весь счёт с первого дня.
    """
    first_live = datetime(2026, 11, 16, 14, 20, tzinfo=MSK)
    latest = datetime(2026, 12, 25, 10, 0, 3, tzinfo=MSK)

    assert load_start(None, first_live) == datetime(2026, 11, 16, 0, 0, tzinfo=MSK)
    assert load_start(latest, first_live) == latest - REREAD
    # Робот этой машины в бою не торговал, а счёт торгуется с другого компьютера →
    # без загрузки «с начала у брокера» реальных сделок в окне не было бы никогда.
    assert load_start(None, None) == TRADES_FLOOR


# ------------------------------------------------------------ ГО сделки

#: Момент записи — заход опроса 26.12.2026 15:58:40 МСК, как в логе владельца.
NOW = datetime(2026, 12, 26, 15, 58, 40, tzinfo=MSK)
#: ГО брокера на контракт MXH7 по открытой позиции — из того же лога.
PER_CONTRACT = 22_622.5


def portfolio(*positions: tuple[str, int, float]) -> dict[str, object]:
    """Ответ «Портфеля» с фьючерсными позициями: тикер, количество, `lockedForFutures`."""
    return {"positions": [
        {
            "type": "futuresHolding", "agreementId": ACCOUNT, "ticker": ticker,
            "board": "SPBFUT", "term": "T0", "quantity": quantity,
            "balancePrice": 225_875.0, "lockedForFutures": locked,
        }
        for ticker, quantity, locked in positions
    ]}


def wire_time(moment: datetime) -> str:
    """Время сделки так, как его пишет список (16): UTC с `Z`."""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_the_broker_zero_margin_never_becomes_the_trade_margin() -> None:
    """Брокер прислал `go` 0 → у сделки ГО нет, а не «0 ₽».

    Сломается → в «Сделках» у сделок брокера «0 ₽» в колонке ГО (живьём
    26.12.2026 так у всех 205), и «первое значение навсегда» не пускает
    настоящее ГО на место нуля.
    """
    broker = Broker({"records": [row(31, go=0.0, contractAmount=225_875.0)], "totalPages": 1})
    book = Book()

    asyncio.run(watch(broker, book, []).load_once())

    assert [one.go for one in book.recorded] == [None], book.recorded


def test_a_fresh_trade_gets_the_margin_per_contract_times_its_volume_and_a_late_one_none() -> None:
    """ГО свежей сделки — ГО брокера на контракт × её объём; опоздавшей и чужого тикера — нет.

    * Сломается «× объём» → у продажи 8 в «ГО» стоит ГО одного контракта.
    * Сломается «свежая» → сделка, догруженная утром за вчера (программа
      была выключена), получает сегодняшнее ГО как своё.
    * Сломается «свежее ГО» → сделка берёт ГО часовой давности, прочитанное
      до клиринга.
    * Сломается «тикер» → сделка по серебру получает ГО индекса.
    * Сломается память закрытой позиции → сделка, закрывшая позицию целиком,
      остаётся без ГО, хотя минуту назад брокер его называл.
    """
    memory = MarginMemory()
    memory.saw(ACCOUNT, NOW - timedelta(minutes=1), read_holdings(
        portfolio(("MXH7", -8, PER_CONTRACT * 8))
    ).positions)
    # Позиция закрыта целиком: в портфеле её больше нет — память остаётся.
    memory.saw(ACCOUNT, NOW, read_holdings(portfolio()).positions)
    page = {"records": [
        row(41, ticker="MXH7", side="2", tradeQuantity=8.0,
            tradeDateTime=wire_time(NOW - timedelta(seconds=40))),
        row(42, ticker="MXH7", tradeQuantity=1.0,
            tradeDateTime=wire_time(NOW - FRESH - timedelta(seconds=1))),
        row(43, ticker="SVH7", tradeQuantity=2.0,
            tradeDateTime=wire_time(NOW - timedelta(seconds=40))),
    ], "totalPages": 1}
    book = Book()
    poller = watch(Broker(page), book, [])
    poller.tell_state_to(lambda state: None, clock=lambda: NOW)
    poller.price_with(memory)

    asyncio.run(poller.load_once())

    got = {one.trade_num: one.go for one in book.recorded}
    assert got == {41: PER_CONTRACT * 8, 42: None, 43: None}, got

    stale = MarginMemory()
    stale.saw(ACCOUNT, NOW - FRESH - timedelta(seconds=1), read_holdings(
        portfolio(("MXH7", -8, PER_CONTRACT * 8))
    ).positions)
    (fresh_trade,) = [one for one in book.recorded if one.trade_num == 41]
    assert stale.margin_of(fresh_trade, NOW) is None, "ГО старше срока встало в сделку"


def test_the_link_feeds_the_portfolio_margin_to_the_trades_watch(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Проводка: портфель, прочитанный опросом сделок, даёт ГО свежей сделке.

    Сломается проводка (`_portfolio_account` не кормит память или опрос
    не получил её) → у всех сделок счёта в «Сделках» «—» навсегда, хотя
    брокер называет ГО по открытой позиции каждую минуту.
    """
    book = Book()

    class Worker:
        async def call(self, work: Callable[[AccountTradeBook], _T]) -> _T:
            return work(book)

    class Session:
        async def read(self, path: str, **_: object) -> dict[str, object]:
            return portfolio(("MXH7", 3, PER_CONTRACT * 3))

    port = _Port()
    link = LiveLink(
        cast("Any", port),  # подставной порт: проводке хватает пяти членов
        cast("Any", Worker()),
        userdata=tmp_path,
        ticker="MXH7",
        class_code="SPBFUT",
    )
    # Сети нет: портфель — подставной ответ сессии, которую звено строит при включении.
    monkeypatch.setattr(link, "_session", Session())
    # За три минуты до чтения: сделка ближе `ANCHOR_CLEARANCE` не пустила бы
    # портфель в позицию до первой сделки, а ГО ей годится до `FRESH`.
    moment = datetime.now(tz=MSK) - timedelta(minutes=3)
    broker = Broker({"records": [
        row(51, ticker="MXH7", tradeQuantity=3.0, tradeDateTime=wire_time(moment)),
    ], "totalPages": 1})

    asyncio.run(link.trades_watch(broker.search).load_once())

    assert [one.go for one in book.recorded] == [PER_CONTRACT * 3], book.recorded
    assert port.holdings, "позиции портфеля не дошли до порта"


#: Покупка 8 MXH7 на счёте — время биржи.
BOUGHT_AT = datetime(2026, 12, 26, 10, 0, 0, tzinfo=MSK)


@pytest.mark.parametrize(
    "reads",
    [
        # Часы Windows отстают на 20 с: портфель прочитан через 5 с после
        # покупки, а по часам ПК — за 15 с до неё.
        pytest.param(
            [(BOUGHT_AT - timedelta(seconds=15), 8), (BOUGHT_AT - timedelta(seconds=14), 8)],
            id="pc_clock_behind",
        ),
        # Часы верны, но между списком и вторым чтением портфеля прошла ещё
        # одна покупка 8: в портфеле она уже есть, в списке ещё нет.
        pytest.param(
            [(BOUGHT_AT + timedelta(minutes=2), 8),
             (BOUGHT_AT + timedelta(minutes=2, seconds=2), 16)],
            id="trade_between_list_and_second_read",
        ),
    ],
)
def test_a_trade_next_to_the_portfolio_read_does_not_shift_the_position(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch,
    reads: list[tuple[datetime, int]],
) -> None:
    """Сделка рядом с чтением портфеля не сдвигает позицию до первой сделки.

    Сломается (позиция до первой сделки — из второго чтения захода или из
    чтения, рядом с которым сделка) → под «Сделками» «позиция сейчас Лонг 16»
    вместо 8, покупка показана «Лонг 8 → Лонг 16», результаты закрытий дальше
    удвоены — и без пометки «итог примерный».

    Первый заход — до покупки: портфель пуст, сделок нет. Второй — после:
    в списке покупка 8, портфель читается дважды (до списка и после).
    """
    pc_clock = [BOUGHT_AT - timedelta(minutes=3)]
    portfolios = [(BOUGHT_AT - timedelta(minutes=3), 0)]
    listed: list[dict[str, object]] = []

    class Session:
        async def read(self, path: str, **_: object) -> dict[str, object]:
            pc_clock[0], quantity = portfolios.pop(0)
            return portfolio(("MXH7", quantity, PER_CONTRACT * abs(quantity)))

    async def search(query: TradesQuery) -> TradesPage:
        return parse_trades_page({"records": listed, "totalPages": 1})

    with CandleStore(tmp_path / "candles.sqlite3") as store:

        class Worker:
            async def call(self, work: Callable[[AccountTradeBook], _T]) -> _T:
                return work(store)

        port = _Port()
        link = LiveLink(
            cast("Any", port), cast("Any", Worker()),
            userdata=tmp_path, ticker="MXH7", class_code="SPBFUT",
        )
        monkeypatch.setattr(link, "_session", Session())
        monkeypatch.setattr("app.live_feed.now_utc", lambda: pc_clock[0])
        loads = link.trades_watch(search)

        asyncio.run(loads.load_once())
        portfolios.extend(reads)
        listed.append(row(61, ticker="MXH7", tradeQuantity=8.0,
                          tradeDateTime=wire_time(BOUGHT_AT)))
        asyncio.run(loads.load_once())

        assert not portfolios, "заход прочитал портфель не столько раз, сколько ждали"
        shown = Shown(
            (Piece("MXH7", BOUGHT_AT - timedelta(hours=1), BOUGHT_AT + timedelta(hours=1)),),
            Timeframe(5), chart_end=BOUGHT_AT + timedelta(hours=1), combat=False,
            anchor=Anchor(*port.holdings[-1]) if port.holdings else None,
        )
        found = read_beside(store, shown, account=ACCOUNT)

    assert found.info is not None and found.info.position == "Лонг 8 MXH7", found.info
    assert [(one.exit_reason, one.guessed) for one in found.rows if one.from_account] == [
        ("0 → Лонг 8", False),
    ], found.rows


def test_an_unfinished_trade_list_does_not_turn_the_portfolio_into_the_position(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Список сделок не дочитан — портфель не становится позицией до первой сделки.

    Сломается (якорь принимается при `Loaded.unfinished`) → первый запуск
    на новой машине, история счёта длиннее предела страниц: в портфеле
    «Лонг 8» уже есть покупка 8 из недочитанного хвоста, в базе её нет.
    Под «Сделками» прочитанные сделки показаны со сдвигом на 8 («Лонг 8 →
    Лонг 9» вместо «0 → Лонг 1») и без пометки «итог примерный», пока хвост
    не догрузится следующими заходами. Мутация второго прохода test-expert:
    прежние тесты на недочитанном списке якорь не проверяли.

    Хвост — новейшие сделки (`tradeDateTime,asc`), поэтому рядом с чтением
    портфеля в прочитанной части сделок нет: близость к чтению не спасает.
    """
    read_at = BOUGHT_AT + timedelta(minutes=2)
    pc_clock = [read_at]
    portfolios = [(read_at, 8), (read_at + timedelta(seconds=2), 8)]
    pages_total = 1000  # больше любого разумного предела `_MAX_PAGES`
    asked: list[int] = []

    class Session:
        async def read(self, path: str, **_: object) -> dict[str, object]:
            pc_clock[0], quantity = portfolios.pop(0)
            return portfolio(("MXH7", quantity, PER_CONTRACT * abs(quantity)))

    async def search(query: TradesQuery) -> TradesPage:
        # Страница — одна старая сделка: покупки и продажи по одному поочерёдно.
        asked.append(query.page)
        old = BOUGHT_AT - timedelta(minutes=50) + timedelta(minutes=query.page)
        return parse_trades_page({"records": [
            row(100 + query.page, orderNum=100 + query.page, ticker="MXH7",
                side="1" if query.page % 2 == 0 else "2", tradeDateTime=wire_time(old)),
        ], "totalPages": pages_total})

    with CandleStore(tmp_path / "candles.sqlite3") as store:

        class Worker:
            async def call(self, work: Callable[[AccountTradeBook], _T]) -> _T:
                return work(store)

        port = _Port()
        link = LiveLink(
            cast("Any", port), cast("Any", Worker()),
            userdata=tmp_path, ticker="MXH7", class_code="SPBFUT",
        )
        monkeypatch.setattr(link, "_session", Session())
        monkeypatch.setattr("app.live_feed.now_utc", lambda: pc_clock[0])
        asyncio.run(link.trades_watch(search).load_once())

        assert asked and len(asked) < pages_total, f"список дочитан — проверять нечего: {asked}"
        assert not portfolios, "заход прочитал портфель не столько раз, сколько ждали"
        shown = Shown(
            (Piece("MXH7", BOUGHT_AT - timedelta(hours=1), BOUGHT_AT + timedelta(hours=1)),),
            Timeframe(5), chart_end=BOUGHT_AT + timedelta(hours=1), combat=False,
            anchor=Anchor(*port.holdings[-1]) if port.holdings else None,
        )
        found = read_beside(store, shown, account=ACCOUNT)

    rows = [one for one in found.rows if one.from_account]
    assert rows, f"прочитанные сделки не показаны — проверять нечего: {found.rows}"
    assert all(one.guessed for one in rows), (
        "список не дочитан, а строки без «итог примерный»: "
        f"{[(one.exit_reason, one.guessed) for one in rows]}"
    )


# ------------------------------------------------------------ чья сделка


def test_a_robot_trade_is_matched_by_the_number_in_the_execution_key() -> None:
    """Сделка робота узнаётся по номеру из ключа исполнения.

    Сломается сверка по номеру → боевая сделка робота стоит в «Сделках» дважды:
    «Этот робот» и «С биржи». Время исполнения нарочно на десять минут мимо:
    связать их может только номер.
    """
    key = str(uuid4())
    robots = trade(LIVE_TRADE_NUM, at=AT)
    manual = trade(LIVE_TRADE_NUM + 1, at=AT)

    owners = split_by_robot(
        [robots, manual],
        [execution(LIVE_EXECUTION_ID, key, at=AT + timedelta(minutes=10))],
        {key: robot_command(key)},
    )

    assert owners.robot == (robots,)
    assert owners.foreign == (manual,)
    assert owners.by_likeness == ()


def test_without_a_number_match_the_closest_alike_trade_is_the_robots_and_only_one() -> None:
    """Без совпадения номера — ближайшая похожая сделка, и только одна.

    Сломается запасная сверка → при неверной догадке о номере каждая сделка
    робота стоит дважды; сломается «одно исполнение — одна сделка» → ручная
    сделка-близнец в ту же минуту спрячется под «Этот робот».
    """
    key = str(uuid4())
    robots = trade(501, at=AT + timedelta(seconds=1))
    twin = trade(502, at=AT + timedelta(seconds=20), price=244900.0)

    owners = split_by_robot(
        [twin, robots],
        [execution("TQBR-Z3fE7c-S-1-1-N", key, at=AT)],
        {key: robot_command(key)},
    )

    assert owners.robot == (robots,)
    assert owners.foreign == (twin,)
    assert owners.by_likeness == (501,)


def test_an_execution_without_a_robot_command_does_not_make_a_trade_robots() -> None:
    """Исполнение без команды робота сделку роботовой не делает.

    Сломается отбор по журналу команд → ручная сделка, которую поток статусов
    увидел за время боя (`LiveExecutor._foreign`), покажется «Этот робот».
    """
    manual = trade(LIVE_TRADE_NUM, at=AT)

    owners = split_by_robot(
        [manual],
        [execution(LIVE_EXECUTION_ID, "exchange:20261116-SPBFUT-1", at=AT)],
        {},
    )

    assert owners.robot == ()
    assert owners.foreign == (manual,)


# ------------------------------------------------------------------- опрос


def test_a_broker_refusal_is_said_once_and_the_recovery_is_said() -> None:
    """Отказ брокера — одна строка журнала, восстановление — ещё одна.

    Сломается жалоба → отказ брокера тишиной, и владелец не знает, что «С биржи»
    неполно; сломается «один раз» → одна и та же строка в журнале раз в минуту;
    сломается восстановление → не узнает, что загрузка снова идёт.
    """
    empty: dict[str, object] = {"records": [], "totalPages": 0}
    broker = Broker(NoConnection("сеть"), NoConnection("сеть"), empty)
    said: list[tuple[str, DecisionLevel]] = []
    poller = watch(broker, Book(), said)

    answers = [asyncio.run(poller.load_once()) for _ in range(3)]

    assert answers == [None, None, 0]
    assert [level for _, level in said] == [DecisionLevel.WARNING, DecisionLevel.INFO], said
    assert "не загружен" in said[0][0] and "Нет связи" in said[0][0]
    assert "снова загружается" in said[1][0]


def test_trades_are_not_recorded_when_the_token_changed_during_the_load() -> None:
    """Договор портфеля сменился за время загрузки — сделки не записаны.

    Сломается вторая сверка договора → сделки другого счёта лягут под этот
    и навсегда станут «С биржи» (токен в файле меняют на ходу, `D-175`).
    """
    broker = Broker({"records": [row(21)], "totalPages": 1})
    book = Book()
    said: list[tuple[str, DecisionLevel]] = []

    fresh = asyncio.run(watch(broker, book, said, ACCOUNT, "AGREEMENT-2").load_once())

    assert fresh is None
    assert book.recorded == []
    assert len(said) == 1 and said[0][1] is DecisionLevel.WARNING
    assert "не записаны" in said[0][0]


def test_the_window_line_follows_the_refusal_the_load_and_the_lost_link() -> None:
    """Строка под «Сделками» идёт за опросом: отказ, удача, снятая связь (правило 13).

    Сломается отказ → брокер не отдаёт список (404 на адрес), а под таблицей
    «по сохранённым» или «обновлены», и владелец принимает устаревшие «С биржи»
    за полные. Сломается удача → «не загружаются» висит после восстановления,
    время не идёт. Сломается снятие → без связи «обновлены 22:41», хотя новых
    сделок не придёт.
    """
    empty: dict[str, object] = {"records": [], "totalPages": 0}
    poller = watch(Broker(NoConnection("сеть"), empty), Book(), [])
    heard: list[TradesLoad] = []
    loaded_at = datetime(2026, 12, 25, 22, 41, 7, tzinfo=MSK)
    poller.tell_state_to(heard.append, clock=lambda: loaded_at)

    asyncio.run(poller.load_once())
    asyncio.run(poller.load_once())
    poller.request_stop()

    texts = [state.text for state in heard]
    offline = "сделки счёта: по сохранённым, связи с брокером нет"
    assert len(texts) == 4, texts
    assert texts[0] == offline, "до первого захода строка обещает не то"
    assert texts[1].startswith("сделки счёта не загружаются: Нет связи"), texts
    assert texts[2] == "сделки счёта обновлены 22:41 МСК", texts
    assert texts[3] == offline, "связь снята, а строка всё ещё «обновлены»"
    assert [state.trouble for state in heard] == [False, True, False, False]
    assert poller.state.at == loaded_at, "без связи забыто время последней удачи"


def test_the_window_is_told_only_about_a_load_that_wrote_something() -> None:
    """Заход записал новое — опрос зовёт проход окна; повтор стыка — нет (26.12.2026).

    Сломается «записал» → ночью при закрытой бирже сделки легли в базу,
    а в «Сделках» их нет до открытия торгов: ночью проход окна идёт только
    по этой просьбе. Сломается «только» — полный проход по истории каждую
    минуту, пока программа подключена.
    """
    page: dict[str, object] = {"records": [row(21)], "totalPages": 1}
    told: list[str] = []
    poller = watch(Broker(page), Book(), [])
    poller.tell_news_to(lambda: told.append("новая сделка"))
    asyncio.run(poller.load_once())
    asyncio.run(poller.load_once())

    assert told == ["новая сделка"], told


def test_the_link_wires_the_trades_watch_to_the_journal_and_the_window_line(
    tmp_path: pathlib.Path,
) -> None:
    """Проводка `LiveLink.trades_watch`: отказ доходит до журнала и до строки окна.

    Сломается проводка → опрос знает, что брокер отказал, а окно — нет:
    под «Сделками» вечное «по сохранённым», и правило 13 нарушено ровно
    там, где его чинили. Сессии нет — брокер «не назвал договор», это тоже
    отказ, и сети для проверки не нужно.
    """
    port = _Port()
    link = LiveLink(
        cast("Any", port),  # подставной порт: проводке хватает двух методов
        MarketWorker(tmp_path / "unused.sqlite3"),
        userdata=tmp_path,
        ticker="MXH7",
        class_code="SPBFUT",
    )

    async def search(query: TradesQuery) -> TradesPage:
        raise AssertionError("без договора список сделок не спрашивается")

    poller = link.trades_watch(search)
    asyncio.run(poller.load_once())

    assert [state.trouble for state in port.heard] == [False, True], port.heard
    assert "договора" in port.heard[-1].text, port.heard[-1].text
    assert [level for _, level in port.said] == [DecisionLevel.WARNING], port.said


class _Port:
    """Порт глазами опроса сделок счёта: журнал, строка под «Сделками», портфель."""

    connection = Connection.ONLINE

    def __init__(self) -> None:
        self.said: list[tuple[str, DecisionLevel]] = []
        self.heard: list[TradesLoad] = []
        self.holdings: list[tuple[datetime, Holdings]] = []

    def account_holdings(self, at: datetime, holdings: Holdings) -> None:
        self.holdings.append((at, holdings))

    def note(self, event: str, reason: str, level: DecisionLevel = DecisionLevel.INFO) -> None:
        self.said.append((reason, level))

    def account_trades_heard(self, state: TradesLoad) -> None:
        self.heard.append(state)
