"""Срок токена брокера — плашкой в окне: при запуске, раз в минуту и на отказе обмена.

Заведено по логу с машины заказчика: токен истёк 03.12.2026, робот стоял,
а сказано об этом было только в техническом логе (правило 13).

Токен — приметная подделка в файле `userdata/` временной папки. Настоящий
файл владельца счёта здесь не читается.
"""

from __future__ import annotations

import asyncio
import logging
import pathlib
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from app.token_watch import TokenWatch
from broker.errors import TokenExpired
from broker.secret import Secret
from broker.token_store import TokenStore
from broker.tokens import TokenScope, now_utc
from tests.test_app_live_feed import FakePort, FakeWorker, link_of

FAKE = "FAKE-watch-7c1f9e-0042-NOT-A-REAL-TOKEN"
ISSUED = datetime(2026, 9, 4, 5, 30, 35, tzinfo=timezone.utc)
#: Конец срока подделки: 90 суток от выпуска — тот же момент, что в логе заказчика.
EXPIRES = ISSUED + timedelta(days=90)


class Clock:
    """Часы, которыми управляет тест."""

    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class Window:
    """Что увидело окно: каждая плашка, сказанная проверкой."""

    def __init__(self) -> None:
        self.said: list[tuple[str, bool]] = []

    def __call__(self, text: str, expired: bool) -> None:
        self.said.append((text, expired))


@pytest.fixture
def userdata(tmp_path: pathlib.Path) -> pathlib.Path:
    directory = tmp_path / "userdata"
    directory.mkdir()
    return directory


def put_token(userdata: pathlib.Path, issued: datetime = ISSUED) -> None:
    """Вписать подделку в файл — так, как это делает человек при замене."""
    TokenStore(userdata).save(Secret(FAKE), TokenScope.TRADE, issued_at=issued)


def pieces(secret: str, size: int = 6) -> list[str]:
    """Все куски подделки длиной `size`: утечка части — тоже утечка (правило 7)."""
    return [secret[start:start + size] for start in range(len(secret) - size + 1)]


# --- при запуске, до «Подключиться», без сети ---


def test_an_expired_token_is_on_the_window_and_in_the_log_at_start(
    userdata: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Первая же проверка — красная плашка с датой и что делать, плюс строка в лог."""
    put_token(userdata)
    window = Window()
    watch = TokenWatch(userdata, window, clock=Clock(EXPIRES + timedelta(days=5)))

    with caplog.at_level(logging.INFO, logger="app.token_watch"):
        watch.check()

    assert len(window.said) == 1, "окну не сказано ничего"
    text, expired = window.said[0]
    assert expired is True, "истёкший токен показан не как истёкший"
    assert "истёк 03.12.2026 08:30 МСК" in text, text
    assert "«Подключиться»" in text, text
    logged = [record for record in caplog.records if record.levelno == logging.WARNING]
    assert len(logged) == 1 and text in logged[0].getMessage(), "в техлог не записано"


@pytest.mark.parametrize(
    ("left", "expected"),
    [
        (timedelta(days=10), (True, False)),
        (timedelta(days=1), (True, False)),
        (timedelta(days=10, seconds=1), (False, False)),
        (timedelta(days=60), (False, False)),
        (timedelta(0), (True, True)),
    ],
)
def test_warning_from_ten_days_and_silence_before(
    userdata: pathlib.Path, left: timedelta, expected: tuple[bool, bool]
) -> None:
    """Предупреждение — когда осталось не больше 10 дней; раньше — плашки нет."""
    put_token(userdata)
    window = Window()
    TokenWatch(userdata, window, clock=Clock(EXPIRES - left)).check()
    (text, expired), = window.said
    assert (bool(text), expired) == expected, text


def test_no_token_file_means_no_banner(userdata: pathlib.Path) -> None:
    """Токена нет — как прежде: плашки срока нет, о файле скажет «Подключиться»."""
    window = Window()
    TokenWatch(userdata, window, clock=Clock(EXPIRES)).check()
    assert window.said == [("", False)]


def test_a_folder_not_named_userdata_is_silence_not_a_crash(tmp_path: pathlib.Path) -> None:
    """Каталог назван не `userdata` (проверки, снимки) — тишина, а не исключение из таймера."""
    window = Window()
    TokenWatch(tmp_path / "elsewhere", window, clock=Clock(EXPIRES)).check()
    assert window.said == [("", False)]


# --- повторная проверка ---


def test_a_new_token_in_the_file_takes_the_banner_down(
    userdata: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Человек вписал новый токен — следующая проверка снимает плашку и говорит это в лог."""
    put_token(userdata)
    clock = Clock(EXPIRES + timedelta(days=5))
    window = Window()
    watch = TokenWatch(userdata, window, clock=clock)
    watch.check()

    put_token(userdata, issued=clock.now)
    with caplog.at_level(logging.INFO, logger="app.token_watch"):
        watch.check()

    assert window.said[-1] == ("", False), "новый токен в файле, а плашка висит"
    assert any("снято" in record.getMessage() for record in caplog.records)


def test_expiry_on_the_go_puts_the_banner_up(userdata: pathlib.Path) -> None:
    """Программа работает через срок: тишина → предупреждение → «истёк», по одной строке."""
    put_token(userdata)
    clock = Clock(EXPIRES - timedelta(days=11))
    window = Window()
    watch = TokenWatch(userdata, window, clock=clock)
    watch.check()
    clock.now = EXPIRES - timedelta(hours=1)
    watch.check()
    clock.now = EXPIRES + timedelta(seconds=1)
    watch.check()

    assert [(bool(text), expired) for text, expired in window.said] == [
        (False, False), (True, False), (True, True)
    ]


def test_the_same_state_is_not_repeated_every_minute(
    userdata: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Раз в минуту — проверка, а не строка: то же самое окну и в лог не повторяется."""
    put_token(userdata)
    window = Window()
    watch = TokenWatch(userdata, window, clock=Clock(EXPIRES + timedelta(days=1)))
    with caplog.at_level(logging.INFO, logger="app.token_watch"):
        for _ in range(5):
            watch.check()
    assert len(window.said) == 1
    assert len(caplog.records) == 1


# --- утечки ---


def test_neither_the_window_nor_the_log_gets_a_piece_of_the_token(
    userdata: pathlib.Path, caplog: pytest.LogCaptureFixture
) -> None:
    """В плашке и в логе — дата и инструкция; ни токена, ни его кусков (правило 7)."""
    put_token(userdata)
    clock = Clock(EXPIRES - timedelta(days=3))
    window = Window()
    watch = TokenWatch(userdata, window, clock=clock)
    with caplog.at_level(logging.DEBUG):
        watch.check()
        clock.now = EXPIRES + timedelta(days=3)
        watch.check()

    told = [text for text, _ in window.said] + [record.getMessage() for record in caplog.records]
    assert all(told), "проверке нечего было проверять"
    for text in told:
        for piece in pieces(FAKE):
            assert piece not in text, f"кусок токена {piece!r} в тексте: {text}"


# --- проводка: отказ обмена ---


def test_an_expired_exchange_reaches_the_window_at_once(userdata: pathlib.Path) -> None:
    """Отказ обмена `TokenExpired` — плашкой сразу, а не на следующем круге таймера.

    Первая проверка при сборке здесь выключена (`check_at_once`), таймер
    не тикает: сказать окну может только сама сессия, отказавшая в обмене.
    """
    put_token(userdata, issued=now_utc() - timedelta(days=91))
    port: Any = FakePort()
    port.check_at_once = False
    link = link_of(port, FakeWorker(), userdata)
    link.watch_token()
    port.attach_stream(link.switch)
    assert port.tokens == []

    async def scenario() -> None:
        assert link.switch(True) is None
        session = link.session
        assert session is not None
        with pytest.raises(TokenExpired):
            await session.access_token()
        link.switch(False)
        await link.aclose()

    asyncio.run(scenario())
    assert port.tokens, "отказ обмена до окна не доехал"
    text, expired = port.tokens[0]
    assert expired and "истёк" in text, text


# --- порт: когда спрашивать и чем сказать окну ---


def test_the_port_checks_at_once_then_on_the_timer_and_stops_on_close(
    loop, tmp_path: pathlib.Path
) -> None:
    """`HistoryPort.watch_token`: проверка сразу, дальше по таймеру; закрытие гасит таймер.

    `show_token` доходит до окна сигналом `token_changed` — через общий
    рубеж чистки (`_send`), как всё, что порт говорит окну.
    """
    from app.port import HistoryPort
    from market import MarketWorker
    from market.journal import redact
    from ui.models import Settings

    heard: list[tuple[str, bool]] = []
    checks: list[int] = []

    async def go() -> tuple[int, int]:
        worker = MarketWorker(tmp_path / "candles.sqlite3")
        port = HistoryPort(worker, values=Settings(), days=0, sanitize=redact)
        port.token_changed.connect(lambda text, expired: heard.append((text, expired)))

        def check() -> None:
            checks.append(1)
            port.show_token(f"проверка {len(checks)}", True)

        port.watch_token(check, 20)
        at_once = len(checks)
        await asyncio.sleep(0.2)
        await port.aclose()
        closed = len(checks)
        await asyncio.sleep(0.1)
        await worker.close()
        return at_once, closed

    at_once, closed = loop.run_until_complete(go())
    assert at_once == 1, "первая проверка не сразу, а через круг таймера"
    assert closed >= 3, f"таймер не повторяет проверку: {closed}"
    assert len(checks) == closed, "таймер проверки пережил закрытие порта"
    assert heard[:2] == [("проверка 1", True), ("проверка 2", True)], heard
