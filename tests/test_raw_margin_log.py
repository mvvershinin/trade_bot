"""Журнал сырых чисел ГО (`B-117`): строка в техлог только на смене чисел.

01.12.2026 брокер стал держать под позицией вдвое больше ГО, и различить
версии было нечем: исходные числа портфеля и «Лимитов» не писались.
Миниплан — `.docs/plans/B-117-raw-margin-log.md`.

Вход подставной: сессия брокера отдаёт «Лимиты» и «Портфель» в форме
примеров снимка (`.docs/broker-api/03-limits.md`, `04-portfolio.md`)
и список заявок (15). Разбор (`Account`) и опрос (`FundsWatch`) — настоящие;
заходы — публичными `start` и `poke`, по одному на каждый шаг.
"""

from __future__ import annotations

import asyncio
import copy
import logging
from collections.abc import Callable, Sequence
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from app.account_panel import AccountSeen
from app.live_feed import FundsWatch, FundsWatchers
from broker.account import Account, AccountSnapshot
from broker.orders import ListedOrder, ListedOrderStatus, OrderSide, OrdersPage, OrdersQuery
from broker.session import LIMITS_PATH, PORTFOLIO_PATH
from engine import AccountFunds

TICKER = "MXZ6"
PREFIX = "Сырые числа ГО по "


def conditional_take() -> ListedOrder:
    """Живая условная заявка (тип 5, тейк-профит) — как тейк программы заказчика."""
    return ListedOrder(
        status=ListedOrderStatus.ACTIVE, order_num=7, exchange_order_id="7",
        ticker=TICKER, class_code="SPBFUT", side=OrderSide.SELL, order_type=5,
        order_quantity=1, executed_quantity=0, remained_quantity=1, price=0.0,
        average_price=None, take_price=232000.0, stop_price=None, reject_reason=None,
        ordered_at=None, updated_at=None,
    )


def plain_limit() -> ListedOrder:
    """Живая обычная лимитная заявка (тип 2): не условная, ГО под заявку держит."""
    return ListedOrder(
        status=ListedOrderStatus.ACTIVE, order_num=8, exchange_order_id="8",
        ticker=TICKER, class_code="SPBFUT", side=OrderSide.BUY, order_type=2,
        order_quantity=1, executed_quantity=0, remained_quantity=1, price=230000.0,
        average_price=None, take_price=None, stop_price=None, reject_reason=None,
        ordered_at=None, updated_at=None,
    )


class Broker:
    """Сессия брокера: «Лимиты», «Портфель», список заявок. Числа меняет тест."""

    def __init__(self) -> None:
        self.futures: dict[str, Any] = {
            "currencyCode": "RUB", "exchange": "FORTS", "cbpLimit": 300000,
            "cbplUsed": 23132, "cbplPlanned": 0,
            "cbplUsedForOrders": 0, "cbplUsedForPositions": 23132,
        }
        self.holding: dict[str, Any] = {
            "type": "futuresHolding", "ticker": TICKER, "board": "SPBFUT",
            "quantity": 1, "locked": 0, "lockedForFutures": 23132,
            "balancePrice": 231320, "currentPrice": 231320, "currentValueRub": 0,
            "agreementId": "AGREEMENT-1", "account": "ACCOUNT-1",
        }
        self.money: dict[str, Any] = {
            "currencyCode": "RUB", "exchange": "FORTS", "locked": 0,
            "quantity": {"type": "T0", "value": 300000},
        }
        self.listed: tuple[ListedOrder, ...] = (conditional_take(),)

    async def read(self, path: str, **_: object) -> object:
        if path == LIMITS_PATH:
            return {
                "moneyLimits": [copy.deepcopy(self.money)],
                "futuresLimits": [copy.deepcopy(self.futures)],
            }
        assert path == PORTFOLIO_PATH, path
        rows: list[dict[str, Any]] = []
        for term in ("T0", "T1", "T2", "T365"):
            rows.append({
                "type": "moneyLimit", "ticker": "RUB", "currency": "RUB", "term": term,
                "quantity": 300000, "currentValueRub": 300000,
                "agreementId": "AGREEMENT-1", "account": "ACCOUNT-1",
            })
            rows.append({**copy.deepcopy(self.holding), "term": term})
        return rows

    async def search_orders(self, query: OrdersQuery) -> OrdersPage:
        return OrdersPage(records=self.listed, total_records=len(self.listed), total_pages=1)

    async def order_status(self, key: object) -> None:
        return None

    def stored(self) -> SimpleNamespace:
        return SimpleNamespace(account="ACCOUNT-1")


def passes(
    broker: Broker,
    steps: Sequence[Callable[[Broker], None]],
    caplog: pytest.LogCaptureFixture,
) -> tuple[list[str], list[AccountFunds]]:
    """Один заход опроса на исходных числах и по заходу после каждого шага.

    Конец захода виден по вызову получателя строки счёта: строка сырых чисел
    пишется в том же заходе сразу за ним, без ожидания, поэтому к моменту,
    когда тест снова получает управление, она уже в журнале.
    """
    seen: list[AccountSeen] = []
    funds: list[AccountFunds] = []
    session: Any = broker  # подставная сессия вместо `BrokerSession`
    watch = FundsWatch(
        Account(session),
        ticker=TICKER,
        every=timedelta(hours=1),
        watchers=FundsWatchers(
            funds=lambda _account, money: funds.append(money),
            say=lambda *_: None, halt=lambda *_: None, halted=lambda: False,
            account=seen.append,
        ),
    )

    async def wait_for(count: int) -> None:
        for _ in range(400):
            if len(seen) >= count:
                return
            await asyncio.sleep(0.005)
        raise AssertionError(f"заход {count} опроса не закончился")

    async def go() -> None:
        watch.start()
        await wait_for(1)
        for number, step in enumerate(steps, start=2):
            step(broker)
            watch.poke()
            await wait_for(number)
        await watch.aclose()

    with caplog.at_level(logging.INFO, logger="app.live_feed"):
        asyncio.run(go())
    lines = [
        record.getMessage()
        for record in caplog.records
        if record.getMessage().startswith(PREFIX)
    ]
    return lines, funds


def plain(line: str) -> str:
    return line.replace("\xa0", " ")  # разряды — неразрывным пробелом


def set_locked_for_futures(broker: Broker) -> None:
    broker.holding["lockedForFutures"] = 46225


def set_orders_collateral(broker: Broker) -> None:
    broker.futures["cbplUsedForOrders"] = 23093


def set_quantity(broker: Broker) -> None:
    broker.holding["quantity"] = 2


def set_locked(broker: Broker) -> None:
    broker.holding["locked"] = 1


def set_positions_collateral(broker: Broker) -> None:
    broker.futures["cbplUsedForPositions"] = 46225


def add_plain_order(broker: Broker) -> None:
    """Обычная заявка рядом с условной: активных 2, условных по-прежнему 1."""
    broker.listed = (conditional_take(), plain_limit())


@pytest.mark.parametrize(
    ("step", "expected"),
    [
        (set_locked_for_futures, "занято под ГО (lockedForFutures) 46 225 ₽"),
        (set_orders_collateral, "ГО под заявки (cbplUsedForOrders) 23 093 ₽"),
        (set_quantity, "количество (quantity) 2,"),
        (set_locked, "занято под заявки или ГО (locked) 1."),
        (set_positions_collateral, "ГО под позиции (cbplUsedForPositions) 46 225 ₽"),
        (add_plain_order, "(orders/search): 2, из них условных 1."),
    ],
    ids=[
        "lockedForFutures", "cbplUsedForOrders", "quantity", "locked",
        "cbplUsedForPositions", "active-orders",
    ],
)
def test_a_changed_raw_margin_number_writes_a_new_line(
    step: Callable[[Broker], None], expected: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Стережёт: смена любого сырого числа ГО даёт новую строку.

    Пять чисел названы в записи `B-117` — `quantity`, `lockedForFutures`,
    `cbplUsedForPositions`, `cbplUsedForOrders`, число активных заявок;
    `locked` добавлен минипланом. Числа заявок меняются по-разному: обычная
    заявка рядом с условной — активных больше, условных столько же, — иначе
    смену одного счётчика прикрыла бы смена другого.
    Вторая строка журнала обязана нести новое число с именем поля.
    Первая строка — исходные числа, включая заявки из списка (15), который
    опрос уже читает для строки «Счёт у брокера»: одна условная.
    """
    lines, _ = passes(Broker(), [step], caplog)

    assert len(lines) == 2, lines
    first, second = (plain(line) for line in lines)
    for part in (
        f"{PREFIX}{TICKER}.",
        "количество (quantity) 1,",
        "занято под ГО (lockedForFutures) 23 132 ₽",
        "занято под заявки или ГО (locked) 0.",
        "ГО под позиции (cbplUsedForPositions) 23 132 ₽",
        "ГО под заявки (cbplUsedForOrders) 0 ₽",
        "(orders/search): 1, из них условных 1.",
    ):
        assert part in first, f"{part!r} нет в «{first}»"
    assert expected in second, f"{expected!r} нет в «{second}»"


def test_the_same_raw_margin_numbers_write_no_second_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Стережёт: на тех же числах заход строки не пишет — не каждые 30 секунд.

    Три захода подряд без единой перемены у брокера — ровно одна строка.
    """
    lines, funds = passes(Broker(), [lambda _: None, lambda _: None], caplog)

    assert len(funds) == 3, "заходов опроса было не три — проверка ничего не стережёт"
    assert len(lines) == 1, lines


def drop_orders_collateral(broker: Broker) -> None:
    del broker.futures["cbplUsedForOrders"]


def drop_locked_for_futures(broker: Broker) -> None:
    del broker.holding["lockedForFutures"]


@pytest.mark.parametrize(
    ("drop", "expected"),
    [
        (drop_orders_collateral, "ГО под заявки (cbplUsedForOrders) не прочитано"),
        (drop_locked_for_futures, "занято под ГО (lockedForFutures) не прочитано"),
    ],
    ids=["cbplUsedForOrders", "lockedForFutures"],
)
def test_a_missing_field_neither_breaks_reading_nor_silences_the_line(
    drop: Callable[[Broker], None], expected: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Стережёт: без поля в ответе снимок читается и строка сырых чисел пишется.

    Чтение не упало — деньги дошли до движка. В строке на месте поля стоит
    «не прочитано», остальные числа — как есть.
    """
    broker = Broker()
    drop(broker)

    lines, funds = passes(broker, [], caplog)

    assert funds, "без поля снимок не дошёл до движка — чтение упало"
    assert len(lines) == 1, lines
    line = plain(lines[0])
    assert expected in line, f"{expected!r} нет в «{line}»"
    assert "ГО под позиции (cbplUsedForPositions) 23 132 ₽" in line, line


def test_an_incomplete_snapshot_still_writes_the_raw_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Стережёт: снимок без денег до движка не идёт, а строка сырых чисел пишется.

    Миниплан, п. 3: строка нужна именно тогда, когда у брокера что-то
    не сходится. «Лимиты» без суммы денег — свободные средства не прочитаны,
    снимок неполный; позиция и ГО при этом прочитаны и обязаны попасть в журнал.
    """
    broker = Broker()
    del broker.money["quantity"]

    lines, funds = passes(broker, [], caplog)

    assert not funds, "снимок оказался полным — проверка ничего не стережёт"
    assert len(lines) == 1, lines
    line = plain(lines[0])
    assert "занято под ГО (lockedForFutures) 23 132 ₽" in line, line


def test_a_broken_raw_line_neither_stops_polling_nor_stays_silent(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Стережёт: ошибка сборки строки не роняет опрос денег и уходит в лог с трассировкой.

    Сборка подменена падающей. Три захода подряд — деньги дошли до движка
    все три раза, то есть цикл опроса жив после первой ошибки. Ошибка
    при этом не проглочена молча (правило 13): в логе запись с трассировкой.
    """

    def broken(*_: object) -> None:
        raise RuntimeError("сборка сырых чисел сломана тестом")

    monkeypatch.setattr(AccountSnapshot, "raw_margin", broken)

    lines, funds = passes(Broker(), [lambda _: None, lambda _: None], caplog)

    assert len(funds) == 3, "опрос денег остановился после ошибки строки"
    assert lines == [], lines
    told = [
        record
        for record in caplog.records
        if record.getMessage() == "сырые числа ГО не записаны"
        and record.levelno >= logging.ERROR
        and record.exc_info is not None
    ]
    assert told, "ошибка сборки строки проглочена: в логе нет записи с трассировкой"
