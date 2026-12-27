"""Э4 2г: бой не включается, пока счёт у брокера не прочитан (`D-044`, Р-9).

Что стережёт файл — поведение порта и пары, а не проводку: проводку опроса
счёта в порт стережёт `tests/test_app_live_feed.py`
(`test_the_program_assembly_hands_the_account_snapshot_to_the_port`).

* без первого снимка счёта с подключения бой не включается, причина названа
  словами, к брокеру не уходит ни одной команды; после снимка — включается;
* отключение потока забывает снимок: «с подключения», а не «когда-то»;
* снимок другого договора, чем у исполнителя, — отказ сборки словами;
* снимок получают **оба** движка пары, строка «Размер счёта принят» — одна
  на дату у каждого, сколько бы раз опрос ни читал счёт;
* наблюдение (ход без боя) снимка не получает (решение 0037);
* при закрытой бирже новое включение боя запрещено, а идущий бой
  не выключается (владелец 26.12.2026): счёт читается и ночью, и одной
  причины «счёт не прочитан» больше не хватает;
* без живого потока (связь переподключается при прочитанном счёте) новое
  включение ждёт `ONLINE` (`D-212`): расписание брокера могло не ответить,
  и закрытая биржа выглядит переподключением.

Стенд — пара движков 2в (`tests/test_app_live_pair.py`): настоящий порт,
настоящая сборка боевой стороны, исполнитель на `tests/fake_broker.py`.
Снимок кладётся тем вызовом, каким его кладёт опрос счёта в программе
(`HistoryPort.account_read`). Изоляция: своя база и свой `userdata`
во временном каталоге, сети нет.
"""

from __future__ import annotations

import asyncio
import dataclasses
import pathlib
from datetime import timedelta

import pytest
import websockets

from app.fact import LiveStatus
from engine import AccountFunds, JournalEntry
from tests.fake_broker import FakeBroker
from tests.test_app_live_pair import (
    LIVE_FROM,
    NO_TAKE,
    Bench,
    _bench,
    _close,
    _connect,
    _ride,
    account_read,
)
from ui.models import Connection, DecisionRow

#: Начало причины «счёт не прочитан» — так её видит человек в окне и в журнале.
UNREAD = "Счёт у брокера ещё не прочитан ни разу с подключения"
#: Строка движка о принятом размере счёта (`Engine.on_funds`).
TAKEN = "Размер счёта принят"
#: Начало причины «биржа закрыта» — так её видит человек в окне и в журнале.
CLOSED = "Биржа закрыта — бой включается после открытия торгов"


@pytest.fixture
def broker(monkeypatch: pytest.MonkeyPatch) -> FakeBroker:
    fake = FakeBroker()
    monkeypatch.setattr(websockets, "connect", fake.connect)
    return fake


async def _stream_only(bench: Bench) -> None:
    """Поток включён, прогон прошёл — счёт **не** прочитан, бой не просили."""
    bench.exchange.now = LIVE_FROM - timedelta(seconds=58)
    bench.port.stream(True)
    await bench.port.wait()


def _refusals(bench: Bench) -> str:
    return " ".join(reason for event, reason in bench.notes if event == "Бой не включён")


def test_without_an_account_snapshot_live_stays_off_and_says_why_then_turns_on(
    loop, tmp_path: pathlib.Path, broker: FakeBroker
) -> None:
    """Стережёт `D-044`: без первого снимка счёта — отказ словами, после — бой.

    Мутация молчания: убрать причину из `_live_blockers` — бой включится без
    снимка, и первая половина проверки упадёт. Мутация «всегда отказ» — упадёт
    вторая половина.
    """

    async def go() -> tuple[str, tuple[str, ...], bool, tuple[str, ...], bool]:
        bench, session = await _bench(tmp_path, broker, NO_TAKE)
        try:
            await _stream_only(bench)
            before = bench.port.live_status().why_not
            bench.port.set_live(True)
            await bench.port.wait()
            refused, off = _refusals(bench), not bench.port.live_status().on
            account_read(bench)
            after = bench.port.live_status().why_not
            bench.port.set_live(True)
            await bench.port.wait()
            return refused, before, off, after, bench.port.live_status().on
        finally:
            await _close(bench, session)

    refused, before, off, after, on = loop.run_until_complete(go())
    assert any(UNREAD in one for one in before), f"окно не видит причины: {before}"
    assert UNREAD in refused, f"отказ без причины «счёт не прочитан»: «{refused}»"
    assert off, "бой включился без снимка счёта"
    assert broker.commands == [], f"без снимка счёта ушли команды: {broker.commands}"
    assert not any(UNREAD in one for one in after), f"снимок пришёл, причина осталась: {after}"
    assert on, "снимок счёта пришёл, а бой так и не включился"


def test_turning_the_stream_off_forgets_the_snapshot(
    loop, tmp_path: pathlib.Path, broker: FakeBroker
) -> None:
    """Стережёт «с подключения»: после отключения потока прежний снимок не в счёт.

    Мутация: не сбрасывать снимок при отключении — после нового подключения
    бой включался бы по снимку прошлой связи.
    """

    async def go() -> tuple[str, ...]:
        bench, session = await _bench(tmp_path, broker, NO_TAKE)
        try:
            await _stream_only(bench)
            account_read(bench)
            bench.port.stream(False)
            await bench.port.wait()
            bench.port.stream(True)
            await bench.port.wait()
            return bench.port.live_status().why_not
        finally:
            await _close(bench, session)

    why_not = loop.run_until_complete(go())
    assert any(UNREAD in one for one in why_not), (
        f"снимок прошлого подключения засчитан новому: {why_not}"
    )


def test_a_snapshot_of_another_account_keeps_live_off_in_words(
    loop, tmp_path: pathlib.Path, broker: FakeBroker
) -> None:
    """Стережёт правку 9.3: снимок от другого договора — отказ сборки, команд нет.

    Мутация: убрать сверку договоров в `LiveDesks.open` — бой включится,
    а размер счёта у движков был бы от чужого счёта.
    """

    async def go() -> tuple[str, bool]:
        bench, session = await _bench(tmp_path, broker, NO_TAKE)
        try:
            await _stream_only(bench)
            bench.port.account_read(
                "ДРУГОЙ-ДОГОВОР",
                AccountFunds(at=bench.exchange.now, equity=1_000_000.0, free=900_000.0),
            )
            bench.port.set_live(True)
            await bench.port.wait()
            return _refusals(bench), bench.port.live_status().on
        finally:
            await _close(bench, session)

    refused, on = loop.run_until_complete(go())
    assert not on, "бой включился по снимку чужого договора"
    assert "ДРУГОЙ-ДОГОВОР" in refused and broker.account in refused, refused
    assert broker.commands == [], broker.commands


def test_both_engines_of_the_pair_take_the_snapshot_once_per_date(
    loop, tmp_path: pathlib.Path, broker: FakeBroker
) -> None:
    """Стережёт правку 9.2: снимок — обоим движкам пары, строка — одна на дату.

    Опрос читает счёт раз в полминуты; строка на каждый снимок превратила бы
    журнал решений в поток данных. Мутации: отдавать снимок только «факту»
    (или только «прогнозу») — у второго строки нет; писать строку на каждый
    снимок — строк больше одной.
    """

    async def go() -> tuple[list[JournalEntry] | None, ...]:
        bench, session = await _bench(tmp_path, broker, NO_TAKE)
        try:
            await _connect(bench)
            await _ride(bench, until=LIVE_FROM + timedelta(minutes=20))
            for _ in range(3):
                account_read(bench)
            await _ride(
                bench, since=LIVE_FROM + timedelta(minutes=21),
                until=LIVE_FROM + timedelta(minutes=40),
            )
            status = bench.port.live_status()
            return tuple(
                None if run is None else list(run.journal)
                for run in (status.fact, status.forecast)
            )
        finally:
            await _close(bench, session)

    fact, forecast = loop.run_until_complete(go())
    for name, journal in (("«факт»", fact), ("«прогноз»", forecast)):
        assert journal is not None, f"у {name} нет хода"
        taken = [row for row in journal if row.event == TAKEN]
        assert len(taken) == 1, f"у {name} строк «{TAKEN}»: {len(taken)}"


def test_observation_without_live_never_gets_the_snapshot(
    loop, tmp_path: pathlib.Path, broker: FakeBroker
) -> None:
    """Стережёт решение 0037, следствие 1: ход без боя денег счёта не получает.

    Опрос счёта с проводкой 9.1 идёт при любом включённом потоке, но порт
    отдаёт снимок движкам только у пары. Мутация: отдавать и наблюдению —
    наблюдатель откажет вслух (`LiveObserver.funds`) либо в журнале хода
    появится строка о размере счёта.
    """
    journals: list[tuple[DecisionRow, ...]] = []

    async def go() -> None:
        bench, session = await _bench(tmp_path, broker, NO_TAKE)
        bench.port.decisions_replaced.connect(journals.append)
        try:
            await _connect(bench, live=False)
            account_read(bench)
            await _ride(bench, until=LIVE_FROM + timedelta(minutes=20))
            account_read(bench)
            await _ride(
                bench, since=LIVE_FROM + timedelta(minutes=21),
                until=LIVE_FROM + timedelta(minutes=30),
            )
        finally:
            await _close(bench, session)

    loop.run_until_complete(go())
    assert journals, "журнал хода окну не пришёл ни разу"
    assert not [row for row in journals[-1] if row.event == TAKEN], (
        "наблюдение получило размер счёта"
    )



def _exchange_says(bench: Bench, state: Connection) -> None:
    """Состояние связи — так его объявляет поток (`LiveFeed._show_connection`)."""
    bench.port.connection = state
    bench.port.restate()


async def _evening(
    bench: Bench, state: Connection = Connection.MARKET_CLOSED
) -> tuple[LiveStatus, int, list[str]]:
    """Бой идёт, окно кончилось, связь ушла в `state`, «Применить» с пересборкой.

    Итог — снимок боя, сколько раз бой собрался заново, события журнала.
    """
    port = bench.port
    await _connect(bench)
    await _ride(bench)  # до 11:20: окно кончилось, у «факта» позиции нет
    assert port.live_status().on, "бой не включился — проверять нечего"
    _exchange_says(bench, state)
    built = bench.events().count("Бой включён")
    port.apply_settings(dataclasses.replace(NO_TAKE, average_period=20))
    await port.wait()
    events = bench.events()
    return port.live_status(), events.count("Бой включён") - built, events


async def _switch_on(bench: Bench) -> tuple[LiveStatus, int, str]:
    """«Включить бой»: снимок боя, сколько запросов ушло к брокеру, отказ словами."""
    asked = len(bench.broker.requests)
    bench.notes.clear()
    bench.port.set_live(True)
    await bench.port.wait()
    return bench.port.live_status(), len(bench.broker.requests) - asked, _refusals(bench)


def test_a_closed_exchange_keeps_live_on_and_refuses_a_new_switch_on_until_the_open(
    loop: asyncio.AbstractEventLoop, tmp_path: pathlib.Path, broker: FakeBroker
) -> None:
    """Биржа закрыта: идущий бой идёт дальше, новое включение ждёт открытия торгов.

    Владелец 26.12.2026: счёт читается и ночью, и без этой причины «Включить
    бой» ожила бы при закрытой бирже, а включение начинается со сверки
    с брокером, которая вправе снять заявки робота. Сломается запрет — ночью
    человек жмёт «Включить бой», и сверка идёт к брокеру при закрытой бирже.
    Сломается исключение для идущего боя — вечером биржа закрылась,
    и «Применить» с пересборкой выключило работающий бой. На открытии торгов
    кнопка оживает снимком боя сама, без перезапуска и без нажатий.
    """
    published: list[LiveStatus] = []

    async def go() -> tuple[tuple[LiveStatus, int, list[str]], LiveStatus,
                            tuple[LiveStatus, int, str], LiveStatus | None, bool]:
        bench, session = await _bench(tmp_path, broker, NO_TAKE)
        bench.port.live_changed.connect(published.append)
        try:
            evening = await _evening(bench)
            bench.port.set_live(False)
            await bench.port.wait()
            closed = bench.port.live_status()
            night = await _switch_on(bench)
            published.clear()
            _exchange_says(bench, Connection.ONLINE)
            opened = published[-1] if published else None
            day, _, _ = await _switch_on(bench)
            return evening, closed, night, opened, day.on
        finally:
            await _close(bench, session)

    (still, rebuilt, events), closed, (night, sent, refused), opened, on = (
        loop.run_until_complete(go())
    )
    assert still.on and still.wanted, f"биржа закрылась — бой выключился сам: {events}"
    assert "Бой не включён" not in events, f"биржа закрылась — бой выключился сам: {events}"
    assert rebuilt == 1, f"«Применить» вечером не пересобрало бой — проверять нечего: {events}"
    assert not closed.available and closed.why_not, "при закрытой бирже бой доступен"
    assert CLOSED in closed.why_not[0], f"первая причина не «биржа закрыта»: {closed.why_not}"
    assert not night.wanted and not night.on, "при закрытой бирже бой включился"
    assert sent == 0, f"при закрытой бирже включение пошло к брокеру: запросов {sent}"
    assert CLOSED in refused, f"отказ без причины «биржа закрыта»: «{refused}»"
    assert opened is not None, "торги открылись, а снимка боя окну не пришло"
    assert opened.available, f"торги открылись, бой недоступен: {opened.why_not}"
    assert on, "торги открылись, а бой так и не включился"


#: Заголовок причины «нет связи» — первая строка у кнопки (`ui.formatting.headline`).
NO_LINK = "дождитесь связи с биржей"


def test_without_a_live_stream_a_new_switch_on_waits_for_the_link_and_asks_no_one(
    loop: asyncio.AbstractEventLoop, tmp_path: pathlib.Path, broker: FakeBroker
) -> None:
    """Поток переподключается при прочитанном счёте: новое включение ждёт `ONLINE`.

    `D-212`, 26.12.2026. Сломается — ночью расписание брокера не ответило,
    поток ушёл в «Восстанавливаем связь» вместо «Биржа закрыта», счёт прочитан
    ещё раньше, «Включить бой» активна, и сверка при закрытой бирже снимает
    заявки робота. Стенд — счёт прочитан, связь `RECONNECTING`: кнопка
    недоступна с причиной «дождитесь связи с биржей», нажатие к брокеру
    не ходит; связь вернулась — кнопка оживает снимком сама, бой включается.
    """
    published: list[LiveStatus] = []

    async def go() -> tuple[LiveStatus, tuple[LiveStatus, int, str], LiveStatus | None, bool]:
        bench, session = await _bench(tmp_path, broker, NO_TAKE)
        bench.port.live_changed.connect(published.append)
        try:
            await _connect(bench, live=False)
            _exchange_says(bench, Connection.RECONNECTING)
            waiting = bench.port.live_status()
            night = await _switch_on(bench)
            published.clear()
            _exchange_says(bench, Connection.ONLINE)
            back = published[-1] if published else None
            day, _, _ = await _switch_on(bench)
            return waiting, night, back, day.on
        finally:
            await _close(bench, session)

    waiting, (night, sent, refused), back, on = loop.run_until_complete(go())
    assert not waiting.available, f"поток переподключается, а бой доступен: {waiting.why_not}"
    assert waiting.why_not and waiting.why_not[0].startswith(NO_LINK), (
        f"первая причина не «{NO_LINK}»: {waiting.why_not}"
    )
    assert not any(UNREAD in one for one in waiting.why_not), (
        f"счёт прочитан, а причина «не прочитан» осталась — проверять нечего: {waiting.why_not}"
    )
    assert not night.wanted and not night.on, "без связи бой включился"
    assert sent == 0, f"без связи включение пошло к брокеру: запросов {sent}"
    assert NO_LINK in refused, f"отказ без причины «{NO_LINK}»: «{refused}»"
    assert back is not None, "связь вернулась, а снимка боя окну не пришло"
    assert back.available, f"связь вернулась, бой недоступен: {back.why_not}"
    assert on, "связь вернулась, а бой так и не включился"


def test_a_dropped_link_keeps_running_live_on_through_apply_with_a_rebuild(
    loop: asyncio.AbstractEventLoop, tmp_path: pathlib.Path, broker: FakeBroker
) -> None:
    """Связь переподключается при идущем бое: «Применить» с пересборкой бой не выключает.

    `D-212`, 26.12.2026: «нет связи» запрещает только **новое** включение.
    Сломается (причину «дождитесь связи» проверять и у пересборки идущего боя)
    → днём связь моргнула, человек нажал «Применить», пересборка отказала,
    и работающий бой выключился: робот не подаёт заявок, пока человек
    не заметит и не нажмёт «Включить бой» снова. Мутация второго прохода
    test-expert: `not granted` снят с причины «нет связи» — прежние тесты зелёные.
    """

    async def go() -> tuple[LiveStatus, int, list[str]]:
        bench, session = await _bench(tmp_path, broker, NO_TAKE)
        try:
            return await _evening(bench, Connection.RECONNECTING)
        finally:
            await _close(bench, session)

    still, rebuilt, events = loop.run_until_complete(go())
    assert "Бой не включён" not in events, f"связь моргнула — бой выключился сам: {events}"
    assert still.on and still.wanted, f"связь моргнула — бой выключился сам: {events}"
    assert rebuilt == 1, f"«Применить» не пересобрало бой — проверять нечего: {events}"


#: Заголовок причины «поток выключен» — первая строка у кнопки (`ui.formatting.headline`).
PRESS_CONNECT = "нажмите «Подключиться»"


def test_with_the_stream_turned_off_live_says_press_connect_not_wait_for_the_link(
    loop: asyncio.AbstractEventLoop, tmp_path: pathlib.Path, broker: FakeBroker
) -> None:
    """Поток выключен человеком: у кнопки боя — «нажмите «Подключиться»», а не «ждите связи».

    `D-212`, 26.12.2026. Сломается (причина «нет связи» без проверки, что поток
    вообще включён, или раньше «нажмите «Подключиться»») → после «Отключиться»
    у «Включить бой» стоит «дождитесь связи с биржей», человек ждёт, а связь
    не придёт никогда: поток выключен, и её некому добывать. Мутация второго
    прохода test-expert — прежние тесты зелёные: «Подключиться» там ищется
    в склеенном отказе, где оно есть при любом порядке.
    """

    async def go() -> tuple[str, ...]:
        bench, session = await _bench(tmp_path, broker, NO_TAKE)
        try:
            await _connect(bench, live=False)
            bench.port.stream(False)
            await bench.port.wait()
            return bench.port.live_status().why_not
        finally:
            await _close(bench, session)

    why_not = loop.run_until_complete(go())
    assert why_not and why_not[0].startswith(PRESS_CONNECT), (
        f"поток выключен, а первая причина не «{PRESS_CONNECT}»: {why_not}"
    )
    assert not any(one.startswith(NO_LINK) for one in why_not), (
        f"поток выключен, а человеку велят ждать связи: {why_not}"
    )
