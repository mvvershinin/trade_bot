"""B-119, решение 0073: позиция робота по журналу команд и её отделение от позиции не робота.

07.12.2026 «Включить бой» подхватил шорт 9, открытый не роботом, и робот
закрыл его на первой свече вне окна. Здесь стерегутся чистые части:

* проигрыш позиции робота по его исполнениям (`market.day._Replay`) — на
  настоящей последовательности 13.11–07.12 из базы владельца (цены и объёмы,
  без номера счёта): простая сумма там +10, а позиции у робота нет;
* таблица «робота / не робота» (`app.ownership.split_position`);
* ответ «начать с нуля» (`LiveDesks.start_from_zero`) — без команд брокеру.
"""

from __future__ import annotations

import asyncio
import pathlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
import websockets

from app.fact import FactRefused, FactRequest, LiveLimits, LiveStatus
from app.live_trading import LiveDesk, LiveDesks, Seat
from app.ownership import Split, Unsplit, split_position
from engine import is_entry_order
from market import MSK, CandleStore, RobotHolding
from market.commands import BrokerCommand, BrokerExecution, CommandAction, CommandSide
from market.day import AttributedExecution, execution_events, robot_holding
from market.journal import RunOrigin, SessionRecord
from tests.fake_broker import FakeBroker
from tests.test_app_live_pair import (
    LIVE_FROM,
    NO_TAKE,
    SYMBOL,
    _bench,
    _close,
    _connect,
    _ride,
)

TICKER = "MXZ6"
START = datetime(2026, 11, 13, 9, 35, tzinfo=MSK)

#: Исполнения робота по MXZ6 из базы владельца, 13.11–07.12.2026, по порядку:
#: сторона, объём, приставка имени заявки, цена. Последняя строка — выход
#: из подхваченного чужого шорта 9 (B-119).
OWNER_SEQUENCE: tuple[tuple[str, int, str, float], ...] = (
    ("buy", 1, "open", 251025), ("sell", 1, "open", 250575), ("buy", 1, "open", 250650),
    ("sell", 1, "close", 250575), ("buy", 1, "open", 250700), ("sell", 1, "close", 250700),
    ("sell", 1, "open", 250675), ("buy", 1, "close", 250850), ("buy", 1, "open", 250775),
    ("buy", 1, "open", 250425), ("sell", 1, "take", 250600), ("buy", 1, "open", 250775),
    ("sell", 1, "close", 250550),
    ("sell", 1, "open", 248500), ("buy", 1, "take", 248325), ("sell", 1, "open", 248550),
    ("buy", 1, "take", 248450), ("sell", 1, "open", 248325), ("buy", 1, "take", 248200),
    ("sell", 1, "open", 248100), ("buy", 1, "take", 247925), ("sell", 1, "open", 247775),
    ("buy", 1, "take", 247600), ("sell", 1, "open", 247850), ("buy", 1, "take", 247425),
    ("sell", 1, "open", 247425), ("buy", 1, "take", 247200), ("sell", 1, "open", 247250),
    ("buy", 1, "close", 247175), ("buy", 1, "open", 247825), ("sell", 1, "take", 247950),
    ("buy", 1, "open", 247900), ("sell", 1, "close", 247500), ("sell", 1, "open", 247500),
    ("buy", 1, "take", 247425),
    ("sell", 1, "open", 244250), ("buy", 1, "take", 244200), ("buy", 1, "open", 245150),
    ("sell", 1, "take", 245250), ("buy", 1, "open", 244950), ("sell", 1, "take", 245225),
    ("buy", 1, "open", 245375), ("sell", 1, "take", 245475), ("buy", 1, "open", 245425),
    ("sell", 1, "close", 244800), ("buy", 1, "open", 245000), ("sell", 1, "close", 244875),
    ("buy", 9, "close", 223950),
)


def rows(
    sequence: tuple[tuple[str, int, str, float], ...], *, keys: tuple[str, ...] | None = None
) -> list[AttributedExecution]:
    """Последовательность → исполнения робота. Ключ команды — свой на строку, если не задан."""
    out: list[AttributedExecution] = []
    for number, (side, volume, prefix, price) in enumerate(sequence):
        key = keys[number] if keys is not None else f"cmd-{number}"
        out.append(AttributedExecution(
            BrokerExecution(
                execution_id=f"E-{number}", client_order_id=key, volume=volume,
                price=float(price), at=START + timedelta(minutes=number), commission=None,
            ),
            CommandSide(side), TICKER, f"{prefix}:x:{number}",
        ))
    return out


def test_the_owners_journal_gives_the_robot_no_position() -> None:
    """Проигрыш, а не сумма: на журнале владельца позиции у робота нет (сумма даёт +10)."""
    signed = sum(volume if side == "buy" else -volume for side, volume, _, _ in OWNER_SEQUENCE)
    assert signed == 10, "последовательность переписана — сторож больше не про B-119"
    holding = robot_holding(rows(OWNER_SEQUENCE), TICKER, is_entry=is_entry_order)
    assert holding == RobotHolding(0, None, clear=True, since=holding.since), holding


def test_an_entry_starts_the_robot_position_over_and_its_fills_add_up() -> None:
    """Вход начинает позицию заново (лишний лонг сзади забыт); исполнения одного входа — сумма."""
    sequence = (("buy", 1, "open", 100.0), ("sell", 1, "open", 110.0), ("sell", 2, "open", 112.0))
    holding = robot_holding(
        rows(sequence, keys=("a", "b", "b")), TICKER, is_entry=is_entry_order
    )
    assert (holding.signed, holding.price, holding.clear) == (-3, (110.0 + 2 * 112.0) / 3, True)


def test_an_exit_never_crosses_zero_and_an_exit_towards_the_position_is_unclear() -> None:
    """Выход сверх позиции робота — до нуля; выход в сторону позиции — «не разобрать»."""
    beyond = robot_holding(
        rows((("sell", 1, "open", 100.0), ("buy", 9, "close", 99.0))), TICKER,
        is_entry=is_entry_order,
    )
    assert (beyond.signed, beyond.clear) == (0, True), beyond
    towards = robot_holding(
        rows((("buy", 1, "open", 100.0), ("buy", 1, "close", 99.0))), TICKER,
        is_entry=is_entry_order,
    )
    assert (towards.signed, towards.clear) == (1, False), towards


def test_a_sell_entry_after_the_owners_journal_is_not_an_exit_in_the_day() -> None:
    """День после B-119: продажа-вход робота — не выход против лонга 13.11 на −21 000 пунктов."""
    sequence = (*OWNER_SEQUENCE, ("sell", 1, "open", 224000.0))
    events = execution_events(
        rows(sequence), ruble_per_point={TICKER: 1.0}, is_take=lambda _: False,
        is_entry=is_entry_order,
    )
    assert not events[-1].exit and events[-1].gross == 0.0, events[-1]


ROBOT_LONG = RobotHolding(1, 250_000.0)


def test_split_by_the_owners_table() -> None:
    """Таблица миниплана B-119: позиция у брокера P, позиция робота по журналу R."""

    def split(broker: int, robot: RobotHolding, known: Split | None = None) -> Split | Unsplit:
        return split_position(broker, robot, known, account="A", ticker=TICKER)

    foreign = split(-9, RobotHolding())
    assert isinstance(foreign, Split) and (foreign.robot, foreign.foreign) == (0, -9)
    assert "не робота — шорт 9" in foreign.note, foreign.note
    own = split(1, ROBOT_LONG)
    assert isinstance(own, Split) and (own.robot, own.foreign, own.price) == (1, 0, 250_000.0)
    gone = split(0, ROBOT_LONG)
    assert isinstance(gone, Split) and (gone.robot, gone.foreign) == (0, 0)
    assert "у брокера позиции нет" in gone.note, gone.note
    unsplit = split(-8, ROBOT_LONG)
    assert isinstance(unsplit, Unsplit), unsplit
    assert "шорт 8" in unsplit.human and "лонг 1" in unsplit.human, unsplit.human
    unclear = split(1, RobotHolding(1, 100.0, clear=False))
    assert isinstance(unclear, Unsplit), unclear
    known = split(-8, ROBOT_LONG, Split(1, -9))
    assert isinstance(known, Split) and (known.robot, known.foreign, known.price) == (
        1, -9, 250_000.0,
    )
    stale = split(-7, ROBOT_LONG, Split(1, -9))
    assert isinstance(stale, Unsplit), "известное расхождение с брокером не годится"
    zero = split(-8, ROBOT_LONG, Split(0, -8))
    assert isinstance(zero, Split) and (zero.robot, zero.foreign) == (0, -8)


@dataclass
class _Starting:
    """Исполнитель на сборке: у брокера шорт 8, дальше — ноль робота по чтениям."""

    reads: list[int] = field(default_factory=lambda: [-8, 0])
    foreign: int | None = None
    halted: str | None = None
    unsettled: bool = False

    async def wait_connected(self, timeout: float) -> bool:
        return True

    async def check_position(self, expected: int) -> int:
        return self.reads.pop(0)

    def hold_foreign(self, signed: int) -> None:
        self.foreign = signed

    async def settle_open_commands(self, expected: int | None = None) -> tuple[str, ...]:
        return ()

    async def foreign_listed(self) -> str:
        return ""

    async def start(self) -> None:
        return None

    async def close(self) -> None:
        return None


@dataclass
class _Journal:
    """Поток данных: по журналу у робота лонг 1; дня счёта нет — сборка откажет после разбора."""

    async def robot_holding(
        self, account: str, symbol: str, *, is_entry: Callable[[str], bool]
    ) -> RobotHolding:
        return ROBOT_LONG

    async def executions_day(self, *_args: object, **_kwargs: object) -> None:
        raise LookupError("дня счёта у подставного потока нет")


class _Book:
    async def open_commands(self) -> tuple[()]:
        return ()


def test_starting_from_zero_sends_nothing_and_the_next_turn_on_takes_all_as_foreign(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ответ «да» на «начать с нуля»: команд брокеру нет, следующее включение — F = P.

    Первое включение: у брокера шорт 8, по журналу у робота лонг 1 — отказ
    с `unsplit` и обоими числами. `start_from_zero` ничего не подаёт. Второе
    включение при том же шорте 8 исполнителю называет не робота — шорт 8,
    и позиции робота нет.
    """
    from app import live_trading

    first, second = _Starting(), _Starting()
    executors = iter([first, second])
    monkeypatch.setattr(live_trading, "LiveExecutor", lambda *_args: next(executors))
    monkeypatch.setattr(live_trading, "StoreBook", lambda *_args: _Book())
    monkeypatch.setattr(live_trading, "portfolio_account", lambda _payload: "A")

    class _Session:
        async def read(self, path: str) -> object:
            return {}

        def require_trade_rights(self, *, reread: bool) -> None:
            return None

    desks = LiveDesks(lambda: cast(Any, _Session()), cast(Any, _Journal()), class_code="SPBFUT")
    request = FactRequest(
        ticker=TICKER, bar_minutes=15, ruble_per_point=1.0, limits=LiveLimits(),
        session_id=1, on_news=lambda: None, notice=lambda _text, _level: None,
        funds_account="A", price_step=1.0,
    )

    async def turn_on() -> FactRefused:
        try:
            await desks.open(request)
        except FactRefused as refusal:
            return refusal
        raise AssertionError("сборка не отказала, хотя дня счёта у подставного потока нет")

    refused = asyncio.run(turn_on())
    assert isinstance(refused.unsplit, Unsplit), refused.human
    assert refused.position is None, "отказ «не разобрать» назвал позицию брокера позицией робота"
    assert "шорт 8" in refused.human and "лонг 1" in refused.human, refused.human
    assert first.foreign is None, "часть не робота названа при «не разобрать»"
    said = desks.start_from_zero(refused.unsplit)
    assert "не робота" in said and "заявок брокеру не было" in said, said
    again = asyncio.run(turn_on())
    assert again.unsplit is None, again.human
    assert second.foreign == -8, second.foreign


# --- test-expert 08.12.2026: сторожа, которых не хватило мутациям ------------


def test_a_known_split_is_not_trusted_when_the_journal_names_another_robot_position() -> None:
    """Известное в этом запуске верится, только если робот в нём тот же, что по журналу.

    Сумма «робот лонг 1 + не робота шорт 9» по-прежнему равна позиции
    у брокера (шорт 8), но журнал команд теперь называет у робота лонг 2
    или не разбирается вовсе. Запомненный раздел устарел: поверить ему —
    вести как робота лонг 1, которого журнал не подтверждает. Мутация
    (test-expert 08.12.2026): снять из `split_position` условие «робот
    в известном — ноль или тот же, что по журналу» — таблица отдавала
    `Split(1, −9)`.
    """
    known = Split(1, -9)
    other = split_position(-8, RobotHolding(2, 100.0), known, account="A", ticker=TICKER)
    assert isinstance(other, Unsplit), other
    unclear = split_position(
        -8, RobotHolding(1, 100.0, clear=False), known, account="A", ticker=TICKER
    )
    assert isinstance(unclear, Unsplit), unclear


def test_the_robot_position_in_the_base_is_this_accounts_and_in_fill_order(
    tmp_path: pathlib.Path,
) -> None:
    """`CandleStore.robot_holding`: только команды этого счёта и по времени исполнения.

    В одной базе бывают два счёта (второй токен в `userdata/`): вход лонг 2
    чужого счёта не позиция робота этого. Порядок — время исполнения, а
    не порядок записи: выход записан раньше входа, но исполнился после.
    Проигрыш в порядке записи дал бы лонг 1 (выход без позиции пропущен,
    вход открыл), а позиции у робота нет. Мутации (test-expert 08.12.2026):
    снять условие счёта из запроса, перевернуть `ORDER BY` — оба прошли
    весь набор зелёными.
    """
    with CandleStore(tmp_path / "base.sqlite3") as base:
        run = base.open_journal_session(
            SessionRecord(RunOrigin.LIVE, symbol=TICKER), now=START
        ).id

        def command(key: str, side: CommandSide, name: str, at: datetime, account: str) -> None:
            base.record_broker_command(run, BrokerCommand(
                client_order_id=key, action=CommandAction.CREATE, order_id=name,
                symbol=TICKER, side=side, volume=1 if account == "A" else 2, account=account,
            ), now=at)
            base.record_broker_execution(BrokerExecution(
                execution_id=f"E-{key}", client_order_id=key, volume=1 if account == "A" else 2,
                price=100.0, at=at, commission=None,
            ))

        exit_, entry, theirs_ = (f"00000000-0000-4000-8000-00000000{n:04d}" for n in (1, 2, 3))
        command(exit_, CommandSide.SELL, "close:long:1", START + timedelta(minutes=5), "A")
        command(entry, CommandSide.BUY, "open:long:1", START, "A")
        command(theirs_, CommandSide.BUY, "open:long:2", START + timedelta(minutes=9), "B")
        mine = base.robot_holding("A", TICKER, is_entry=is_entry_order)
        theirs = base.robot_holding("B", TICKER, is_entry=is_entry_order)

    assert (mine.signed, mine.clear) == (0, True), mine
    assert theirs.signed == 2, theirs


@pytest.fixture
def broker(monkeypatch: pytest.MonkeyPatch) -> FakeBroker:
    fake = FakeBroker()
    monkeypatch.setattr(websockets, "connect", fake.connect)
    return fake


def test_live_after_the_robots_entry_splits_minus_eight_into_plus_one_and_minus_nine(
    loop: asyncio.AbstractEventLoop, tmp_path: pathlib.Path, broker: FakeBroker
) -> None:
    """Раздел живого боя после входа робота (`LiveDesk.split_now`) — и подхват по нему.

    У брокера шорт 9 не робота, бой включён без позиции и вошёл в лонг 1:
    у брокера шорт 8. Раздел, по которому робот сверяется и который
    показывает строка «Счёт у брокера» (`LiveDesks.known`), — робота лонг 1,
    не робота шорт 9; простое чтение брокера (−8) позицией робота не стало.
    Бой выключен и включён снова: подхвачен лонг 1 робота, а не шорт 8,
    и ни одной заявки на включении. Мутация (test-expert 08.12.2026):
    подхват `split.robot + split.foreign` вместо `split.robot` — прошёл
    весь набор, потому что подхвата при части не робота не проверял никто.
    """

    async def go() -> tuple[Split | None, int, int, LiveStatus, str, int]:
        bench, session = await _bench(tmp_path, broker, NO_TAKE)
        try:
            broker.foreign_trade("2", 9, 223_375.0, ticker=SYMBOL)
            await _connect(bench)
            await _ride(bench, LIVE_FROM + timedelta(minutes=50))
            split = bench.desks.known(broker.account, SYMBOL)
            at_broker = broker.position(SYMBOL)
            bench.port.set_live(False)
            await bench.port.wait()
            sent = len([one for one in broker.commands if one[0] == "create"])
            bench.port.set_live(True)
            await bench.port.wait()
            after = len([one for one in broker.commands if one[0] == "create"]) - sent
            return (
                split, at_broker, broker.position(SYMBOL), bench.port.live_status(),
                bench.said("Подхвачена позиция у брокера"), after,
            )
        finally:
            await _close(bench, session)

    split, at_broker, still, status, adopted, sent = loop.run_until_complete(go())
    assert at_broker == -8, "бой не вошёл в лонг 1 поверх шорта 9 — проверять нечего"
    assert split == Split(1, -9), split
    assert status.on and not status.halted, (status.refused, status.halted)
    assert status.position is not None and status.position.signed == 1, status.position
    assert "Лонг 1" in adopted, adopted
    assert sent == 0 and still == -8, (sent, still)


def test_a_split_lost_in_live_is_unknown_at_any_broker_position_until_start_from_zero() -> None:
    """0073, находки test-expert 08.12: раздел, потерянный в бою, не верится ни при каком P.

    В бою при лонге 1 робота прошла продажа 2 не робота: она могла закрыть
    лонг робота и открыть чужой шорт 1. Сборка помнит раздел **неизвестным**:
    при нуле у брокера и при шорте 1 — `Unsplit` со словами о сделке, а не
    «робот лонг 1 / не робота шорт 1». Снимает его только «начать с нуля».
    Нулевая позиция робота — раздел помнится как был (R = 0, F = P).
    """
    desks = LiveDesks(lambda: None, cast(Any, None), class_code="SPBFUT")
    desks.remember("A", TICKER, 1, -2, "продажа 2 по 250000")
    for broker in (0, -1):
        split = split_position(
            broker, ROBOT_LONG, desks.known("A", TICKER), account="A", ticker=TICKER
        )
        assert isinstance(split, Unsplit), (broker, split)
        assert "продажа 2 по 250000" in split.human and "продажа 2" in split.question
    unsplit = split_position(
        -1, ROBOT_LONG, desks.known("A", TICKER), account="A", ticker=TICKER
    )
    assert isinstance(unsplit, Unsplit)
    desks.start_from_zero(unsplit)
    again = split_position(-1, ROBOT_LONG, desks.known("A", TICKER), account="A", ticker=TICKER)
    assert isinstance(again, Split) and (again.robot, again.foreign) == (0, -1), again
    desks.remember("A", TICKER, 0, -1, "")
    flat = split_position(-1, RobotHolding(), desks.known("A", TICKER), account="A", ticker=TICKER)
    assert isinstance(flat, Split) and (flat.robot, flat.foreign) == (0, -1), flat


def test_a_live_desk_that_lost_its_split_shows_it_lost_before_it_closes() -> None:
    """Раздел живой боевой стороны (`LiveDesk.split_now`) несёт пометку «неизвестен».

    Пока боевая сторона после чужой сделки ещё не закрыта, раздел для строки
    «Счёт у брокера» берётся у неё (`LiveDesks.known`), а не из памяти
    сборки. Без пометки строка писала бы «из них робота лонг 1, не робота
    шорт 2» — тот самый раздел, которого после сделки, может быть, уже нет.
    Мутация (test-expert 08.12.2026, второй проход): `split_now` без
    `lost_by` — весь набор был зелёным.
    """
    executor = SimpleNamespace(
        links=0, robot_held=1, foreign_held=-2, split_lost="продажа 2 по 250000"
    )
    desk = LiveDesk(
        cast(Any, executor), book=cast(Any, None),
        seat=Seat(cast(Any, None), TICKER, "A"), day=None, notes=(),
    )
    split = desk.split_now()
    assert split is not None and split.lost_by == "продажа 2 по 250000", split
    unsplit = split_position(-1, ROBOT_LONG, split, account="A", ticker=TICKER)
    assert isinstance(unsplit, Unsplit) and "продажа 2" in unsplit.human, unsplit
