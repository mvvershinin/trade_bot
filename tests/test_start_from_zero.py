"""Вопросы владельцу при включении боя (решение 0073, ответы 1 и 4, `B-119`).

«Позиция у брокера не робота — начать с нуля?» (ответ 1) и «вести как
позицию робота?» (ответ 4), плюс ячейка «Позиция у брокера», когда раздел
не разобрать (`/review` B-119, 2).

Бой не включается, если по журналу команд не разобрать, какая часть позиции
у брокера робота. Окно спрашивает; «да» — вся позиция у брокера не робота,
робот торгует с нуля, бой включается; «нет» — ничего. Брокеру ни одной заявки
ни в том, ни в другом случае.

Здесь стерегутся порт (вопрос, ответ, включение), окно (числа, кнопка
по умолчанию, команда порту) и строка «Счёт у брокера» после «да».
Изоляция: своя база во временном каталоге, подставной брокер, сети нет.
"""

from __future__ import annotations

import asyncio
import pathlib
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest
import websockets
from PySide6.QtWidgets import QApplication, QMessageBox

from app.account_panel import AccountPanel, AccountSeen
from app.fact import FactDesk, FactRefused, FactRequest, LiveStatus
from app.live_feed import FundsWatch, LiveLink
from app.live_trading import LiveDesks
from app.ownership import AdoptAsk, Unsplit
from broker.account import Account
from market import MarketWorker, RobotHolding
from market.journal import redact
from tests.fake_broker import FakeBroker
from tests.helpers import RecordingPort, settle_qt
from tests.test_account_panel import BrokerSession as PanelBroker
from tests.test_app_live_gates import _build, _created
from tests.test_app_live_pair import SYMBOL, _close, _connect
from ui.main_window import MainWindow

#: «Не разобрать»: у брокера шорт 9, а по журналу у робота лонг 1 — как 07.12.2026.
UNSPLIT = Unsplit("AGREEMENT-1", SYMBOL, -9, RobotHolding(1, 250_000.0))


@pytest.fixture
def broker(monkeypatch: pytest.MonkeyPatch) -> FakeBroker:
    fake = FakeBroker()
    monkeypatch.setattr(websockets, "connect", fake.connect)
    return fake


@dataclass
class _Unsplitting:
    """Боевая сторона, которая отказывает «не разобрать», пока не ответили «да».

    После «да» собирает настоящую — бой включается тем же путём, что кнопкой.
    """

    real: LiveDesks
    unsplit: Unsplit = UNSPLIT
    opened: int = 0
    zeroed: list[Unsplit | AdoptAsk] = field(default_factory=list)
    adopted: list[AdoptAsk] = field(default_factory=list)

    def refusal(self) -> str | None:
        return self.real.refusal()

    async def open(self, request: FactRequest) -> FactDesk:
        self.opened += 1
        if not self.zeroed:
            raise FactRefused(
                f"{self.unsplit.human} Бой не включён.",
                position=self.unsplit.broker, unsplit=self.unsplit,
            )
        return await self.real.open(request)

    def start_from_zero(self, unsplit: Unsplit | AdoptAsk) -> str:
        self.zeroed.append(unsplit)
        return self.real.start_from_zero(unsplit)

    def confirm_adoption(self, ask: AdoptAsk) -> str:
        self.adopted.append(ask)
        return self.real.confirm_adoption(ask)


@dataclass
class _Refusing(_Unsplitting):
    """Отказ по другой причине — без `unsplit`: спрашивать «начать с нуля?» не о чем."""

    async def open(self, request: FactRequest) -> FactDesk:
        self.opened += 1
        raise FactRefused("Позиция у брокера менялась во время включения. Бой не включён.")


@dataclass
class _Run:
    """Что увидели проверки порта: вопросы окну, строки журнала, снимок боя."""

    asked: list[str]
    notes: list[tuple[str, str]]
    status: LiveStatus
    desks: _Unsplitting
    created: list[str]


def _turn_on(
    loop,
    tmp_path: pathlib.Path,
    broker: FakeBroker,
    then: str,
    desks: type[_Unsplitting] = _Unsplitting,
) -> tuple[_Run, _Run]:
    """«Включить бой» → отказ; затем `then`: «yes» — ответ «да», «no» — ничего."""

    async def go() -> tuple[_Run, _Run]:
        bench, session = await _build(tmp_path, broker)
        fake = desks(bench.desks)
        bench.port.attach_live(fake)
        asked: list[str] = []
        bench.port.zero_asked.connect(asked.append)
        try:
            await _connect(bench)
            first = _Run(
                list(asked), list(bench.notes), bench.port.live_status(), fake,
                _created(broker),
            )
            if then == "yes":
                bench.port.start_from_zero()
            await bench.port.wait()
            return first, _Run(
                list(asked), list(bench.notes), bench.port.live_status(), fake,
                _created(broker),
            )
        finally:
            await _close(bench, session)

    run: tuple[_Run, _Run] = loop.run_until_complete(go())
    return run


# --------------------------------------------------------------- порт


def test_not_split_asks_the_window_with_both_numbers_and_keeps_the_refusal(
    loop, tmp_path: pathlib.Path, broker: FakeBroker
) -> None:
    """Отказ «не разобрать» — вопрос окну с обоими числами; отказ «Бой не включён» на месте."""
    first, _ = _turn_on(loop, tmp_path, broker, "no")
    assert len(first.asked) == 1, first.asked
    question = first.asked[0]
    assert "начать с нуля?" in question, question
    assert "У брокера шорт 9" in question and "лонг 1" in question, question
    assert any(event == "Бой не включён" for event, _ in first.notes), first.notes
    assert not first.status.on and not first.status.wanted, first.status
    assert "шорт 9" in first.status.refused, first.status.refused
    assert first.created == []
    # Ячейка «Позиция у брокера»: не число и не молчание, а «не разобрать» (`/review` 2).
    assert first.status.position is None, first.status.position
    assert first.status.position_unsplit, first.status
    assert "не разобрана" in first.status.position_note, first.status.position_note


def test_yes_starts_from_zero_says_it_and_turns_live_on_without_orders(
    loop, tmp_path: pathlib.Path, broker: FakeBroker
) -> None:
    """«Начать с нуля»: ответ — сборке и строкой в журнал, бой включается, заявок нет."""
    _, after = _turn_on(loop, tmp_path, broker, "yes")
    assert after.desks.zeroed == [UNSPLIT], "ответ «да» не дошёл до сборки боя"
    events = [event for event, _ in after.notes]
    assert "Начать с нуля" in events, events
    said = " ".join(reason for event, reason in after.notes if event == "Начать с нуля")
    assert "шорт 9" in said and "не робота" in said, said
    last_on = max(number for number, event in enumerate(events) if event == "Бой включается")
    assert events.index("Начать с нуля") < last_on, "ответ записан после включения боя"
    assert after.desks.opened == 2, "бой не включался второй раз"
    assert after.status.on, after.status
    assert after.created == [], "на «начать с нуля» брокеру ушла заявка"


def test_no_does_nothing(loop, tmp_path: pathlib.Path, broker: FakeBroker) -> None:
    """«Отмена»: сборка ответа не получает, бой не включается, брокеру ничего."""
    first, after = _turn_on(loop, tmp_path, broker, "no")
    assert after.desks.zeroed == []
    assert after.desks.opened == 1, "бой включался без ответа «да»"
    assert not after.status.on and not after.status.wanted, after.status
    assert after.status.refused == first.status.refused, "строка отказа пропала"
    assert after.notes == first.notes, "на «нет» в журнале что-то появилось"
    assert after.created == []


def test_another_refusal_asks_nothing(loop, tmp_path: pathlib.Path, broker: FakeBroker) -> None:
    """Отказ не про «не разобрать» — вопроса нет: «да» там отдало бы позицию зря."""
    first, _ = _turn_on(loop, tmp_path, broker, "no", desks=_Refusing)
    assert first.asked == []
    assert any(event == "Бой не включён" for event, _ in first.notes), first.notes


def test_a_yes_without_a_question_is_refused_in_words(
    loop, tmp_path: pathlib.Path, broker: FakeBroker
) -> None:
    """«Да» на снятый вопрос (бой включали заново) — отказ словами, сборке ничего."""

    async def go() -> tuple[_Unsplitting, list[tuple[str, str]], LiveStatus]:
        bench, session = await _build(tmp_path, broker)
        fake = _Unsplitting(bench.desks)
        bench.port.attach_live(fake)
        try:
            await _connect(bench, live=False)
            bench.port.start_from_zero()
            await bench.port.wait()
            return fake, list(bench.notes), bench.port.live_status()
        finally:
            await _close(bench, session)

    fake, notes, status = loop.run_until_complete(go())
    assert fake.zeroed == [] and fake.opened == 0
    assert any(event == "Начать с нуля" and "уже не о чем" in reason for event, reason in notes)
    assert not status.wanted



@dataclass
class _UnsplitOnce(_Unsplitting):
    """Первое включение — «не разобрать»; следующее — настоящая сборка: позиция сошлась."""

    async def open(self, request: FactRequest) -> FactDesk:
        self.opened += 1
        if self.opened == 1:
            raise FactRefused(
                f"{self.unsplit.human} Бой не включён.",
                position=self.unsplit.broker, unsplit=self.unsplit,
            )
        return await self.real.open(request)


def test_a_late_yes_after_the_next_turn_on_is_refused_in_words(
    loop, tmp_path: pathlib.Path, broker: FakeBroker
) -> None:
    """«Да» на вопрос прошлого включения, когда бой уже включили заново, — отказ словами.

    Вопрос был о позиции первого включения (шорт 9 при лонге 1 робота).
    Следующее включение сверилось заново и прошло. Запоздалое «да» отдало бы
    «не робота» позицию, которой у брокера, может быть, уже нет, — сборке
    ничего, строка «уже не о чем». Мутация (test-expert 08.12.2026): не
    сбрасывать вопрос при новом включении (`set_live`) — весь набор был
    зелёным: `test_a_yes_without_a_question_is_refused_in_words` вопроса
    не задаёт вовсе.
    """

    async def go() -> tuple[_Unsplitting, list[tuple[str, str]], bool]:
        bench, session = await _build(tmp_path, broker)
        fake = _UnsplitOnce(bench.desks)
        bench.port.attach_live(fake)
        try:
            await _connect(bench)
            assert fake.opened == 1, "первое включение не случилось — проверять нечего"
            bench.port.set_live(True)
            await bench.port.wait()
            on = bench.port.live_status().on
            bench.port.start_from_zero()
            await bench.port.wait()
            return fake, list(bench.notes), on
        finally:
            await _close(bench, session)

    fake, notes, on = loop.run_until_complete(go())
    assert on, "второе включение не прошло — проверять нечего"
    assert fake.zeroed == [], "запоздалое «да» дошло до сборки боя"
    assert any(event == "Начать с нуля" and "уже не о чем" in reason for event, reason in notes)


# --------------------------------------------------------------- окно


@pytest.fixture
def window(qapp: QApplication) -> Iterator[MainWindow]:
    port = RecordingPort()
    win = MainWindow(port=port, sanitize=redact)
    yield win
    # Оговорка о позиции снимается до закрытия: с ней окно спрашивает о позиции
    # у брокера модальным вопросом и ждёт человека — прогон стоял бы вечно.
    win.port.live_changed.emit(LiveStatus(available=False))
    win.close()
    win.deleteLater()
    # Отложенное удаление показанного окна — здесь, а не в цикле следующей
    # проверки: там оно закрыло бы «последнее окно» и остановило цикл qasync
    # посреди корутины (`tests/helpers.py::settle_qt`).
    settle_qt(qapp)


def _question(window: MainWindow) -> QMessageBox:
    """Открытый вопрос «начать с нуля?» — единственный видимый `QMessageBox` окна."""
    shown = [box for box in window.findChildren(QMessageBox) if box.isVisible()]
    assert len(shown) == 1, f"открытых вопросов {len(shown)}, ждали один"
    return shown[0]


def test_the_window_asks_with_both_numbers_and_cancel_by_default(
    window: MainWindow, qapp: QApplication
) -> None:
    """Вопрос окна: оба числа, кнопка по умолчанию и на Esc — «Отмена»; «Отмена» ничего не шлёт."""
    window.port.zero_asked.emit(UNSPLIT.question)
    qapp.processEvents()
    box = _question(window)
    assert "шорт 9" in box.text() and "лонг 1" in box.text(), box.text()
    assert box.defaultButton().text() == "Отмена"
    assert box.escapeButton() is box.defaultButton()
    box.defaultButton().click()
    qapp.processEvents()
    calls = cast(RecordingPort, window.port).calls
    assert calls == [], calls


def test_the_start_button_sends_the_answer_to_the_port(
    window: MainWindow, qapp: QApplication
) -> None:
    """«Начать с нуля» — команда порту `start_from_zero`, ровно одна."""
    window.port.zero_asked.emit(UNSPLIT.question)
    qapp.processEvents()
    box = _question(window)
    start = next(button for button in box.buttons() if button.text() == "Начать с нуля")
    start.click()
    qapp.processEvents()
    calls = cast(RecordingPort, window.port).calls
    assert calls == [("start_from_zero", None)], calls


# --------------------------------------------------------------- строка счёта


def _panel_after(tmp_path: pathlib.Path, *, yes: bool) -> str:
    """Строка «Счёт у брокера» по настоящей проводке звена: у брокера шорт 1, у робота лонг 1."""
    session: Any = PanelBroker(listed=())
    worker = MarketWorker(tmp_path / "base.sqlite3")
    link = LiveLink(
        cast("Any", SimpleNamespace(
            note=lambda *_: None, halt=lambda *_: None, halted=None,
            position_read=lambda *_: None,
        )),
        worker, userdata=tmp_path, ticker="MXZ6", class_code="SPBFUT",
    )
    if yes:
        link.desks().start_from_zero(
            Unsplit("AGREEMENT-1", "MXZ6", -1, RobotHolding(1, 249_000.0))
        )
    seen: list[AccountSeen] = []

    async def robot(account: str, ticker: str) -> RobotHolding:
        return RobotHolding(1, 249_000.0)

    watchers = replace(link.funds_watchers(lambda *_: None), account=seen.append, robot=robot)

    async def go() -> None:
        watch = FundsWatch(Account(session), ticker="MXZ6", watchers=watchers)
        watch.start()
        # До 10 с: под нагрузкой полного прогона первый заход опроса дольше секунды.
        for _ in range(2000):
            if seen:
                break
            await asyncio.sleep(0.005)
        await watch.aclose()
        await worker.close()

    asyncio.run(go())
    assert seen, "заход опроса не отдал прочитанное строке счёта"
    line = AccountPanel().line(seen[0], at=datetime.now(UTC), ruble_per_point=1.0)
    return line.text.replace("\xa0", " ")


def test_after_yes_the_account_line_shows_the_accepted_split(tmp_path: pathlib.Path) -> None:
    """После «да» строка делит позицию по ответу, а не пишет «не разобрать».

    Контроль — то же без ответа: «не разобрать». Иначе зелёная проверка
    ничего не доказывала бы о проводке памяти запуска в строку.
    """
    before = _panel_after(tmp_path / "before", yes=False)
    assert "не разобрать" in before, before
    after = _panel_after(tmp_path / "after", yes=True)
    assert "не разобрать" not in after, after
    assert "(из них робота — позиции нет, не робота — шорт 1)" in after, after


# --------------------------------------------------------------- «вести как позицию робота?»

#: Позиция робота только по журналу команд: у брокера лонг 1, у робота по журналу лонг 1.
ADOPT = AdoptAsk("AGREEMENT-1", SYMBOL, 1, RobotHolding(1, 250_000.0))


@dataclass
class _Adopting(_Unsplitting):
    """Отказывает «вести как позицию робота?», пока владелец не ответил одним из двух ответов."""

    async def open(self, request: FactRequest) -> FactDesk:
        self.opened += 1
        if not (self.zeroed or self.adopted):
            raise FactRefused(f"{ADOPT.human} Бой не включён.", adopt=ADOPT)
        return await self.real.open(request)


@dataclass
class _Asked:
    """Что увидели проверки вопроса «вести?»: вопросы окну, журнал, снимок, сборка, заявки."""

    adopt: list[str]
    zero: list[str]
    notes: list[tuple[str, str]]
    status: LiveStatus
    desks: _Adopting
    created: list[str]


def _adopt_answered(
    loop, tmp_path: pathlib.Path, broker: FakeBroker, *answers: str
) -> tuple[_Asked, _Asked]:
    """«Включить бой» → вопрос «вести?»; затем ответы порту по именам команд: до и после."""

    async def go() -> tuple[_Asked, _Asked]:
        bench, session = await _build(tmp_path, broker)
        fake = _Adopting(bench.desks)
        bench.port.attach_live(fake)
        adopt: list[str] = []
        zero: list[str] = []
        bench.port.adopt_asked.connect(adopt.append)
        bench.port.zero_asked.connect(zero.append)

        def seen() -> _Asked:
            return _Asked(
                list(adopt), list(zero), list(bench.notes), bench.port.live_status(), fake,
                _created(broker),
            )

        try:
            await _connect(bench)
            first = seen()
            for answer in answers:
                getattr(bench.port, answer)()
                await bench.port.wait()
            return first, seen()
        finally:
            await _close(bench, session)

    run: tuple[_Asked, _Asked] = loop.run_until_complete(go())
    return run


def test_a_journal_only_position_asks_the_window_once(
    loop, tmp_path: pathlib.Path, broker: FakeBroker
) -> None:
    """Позиция робота только по журналу — ровно один вопрос «вести?» с числами; бой не включён."""
    first, _ = _adopt_answered(loop, tmp_path, broker)
    assert len(first.adopt) == 1 and first.zero == [], (first.adopt, first.zero)
    assert "лонг 1" in first.adopt[0] and "Вести как позицию робота?" in first.adopt[0]
    assert any(event == "Бой не включён" for event, _ in first.notes), first.notes
    assert not first.status.on and not first.status.wanted, first.status
    assert first.created == []


def test_adopt_confirms_says_it_and_turns_live_on_without_orders(
    loop, tmp_path: pathlib.Path, broker: FakeBroker
) -> None:
    """«Вести как позицию робота»: ответ — сборке и строкой в журнал, бой включён, заявок нет."""
    _, after = _adopt_answered(loop, tmp_path, broker, "confirm_adoption")
    assert after.desks.adopted == [ADOPT] and after.desks.zeroed == []
    said = " ".join(r for event, r in after.notes if event == "Вести как позицию робота")
    assert "робота" in said and "заявок брокеру не было" in said, after.notes
    assert after.desks.opened == 2 and after.status.on, after.status
    assert after.created == []


def test_adopt_no_starts_from_zero_and_turns_live_on_without_orders(
    loop, tmp_path: pathlib.Path, broker: FakeBroker
) -> None:
    """«Начать с нуля» на «вести?»: вся позиция не робота — строкой, бой включён, заявок нет."""
    _, after = _adopt_answered(loop, tmp_path, broker, "start_from_zero")
    assert after.desks.zeroed == [ADOPT] and after.desks.adopted == []
    said = " ".join(r for event, r in after.notes if event == "Начать с нуля")
    assert "не робота" in said, after.notes
    assert after.desks.opened == 2 and after.status.on, after.status
    assert after.created == []


def test_adopt_cancel_does_nothing(loop, tmp_path: pathlib.Path, broker: FakeBroker) -> None:
    """«Отмена»: ни подхвата, ни нуля, бой не включён, журнал тот же, заявок нет."""
    first, after = _adopt_answered(loop, tmp_path, broker)
    assert after.desks.adopted == [] and after.desks.zeroed == []
    assert after.desks.opened == 1
    assert not after.status.on and after.notes == first.notes
    assert after.created == []


def test_a_second_adopt_answer_is_refused_in_words(
    loop, tmp_path: pathlib.Path, broker: FakeBroker
) -> None:
    """Второй ответ на уже отвеченный вопрос — отказ словами, сборке ничего."""
    _, after = _adopt_answered(
        loop, tmp_path, broker, "confirm_adoption", "confirm_adoption"
    )
    assert after.desks.adopted == [ADOPT], "второй ответ дошёл до сборки"
    late = [r for event, r in after.notes if event == "Вести как позицию робота"]
    assert any("уже не о чем" in reason for reason in late), late


def test_adopt_on_a_start_from_zero_question_is_refused_in_words(
    loop, tmp_path: pathlib.Path, broker: FakeBroker
) -> None:
    """«Вести» в ответ на «начать с нуля?» — отказ: подхватить по чужому вопросу нельзя."""

    async def go() -> tuple[_Unsplitting, list[tuple[str, str]]]:
        bench, session = await _build(tmp_path, broker)
        fake = _Unsplitting(bench.desks)
        bench.port.attach_live(fake)
        try:
            await _connect(bench)
            bench.port.confirm_adoption()
            await bench.port.wait()
            return fake, list(bench.notes)
        finally:
            await _close(bench, session)

    fake, notes = loop.run_until_complete(go())
    assert fake.adopted == [] and fake.zeroed == [] and fake.opened == 1
    assert any(e == "Вести как позицию робота" and "уже не о чем" in r for e, r in notes)


def _buttons(box: QMessageBox) -> dict[str, Any]:
    return {button.text(): button for button in box.buttons()}


def test_the_adopt_question_has_three_buttons_and_cancel_by_default(
    window: MainWindow, qapp: QApplication
) -> None:
    """Три кнопки: «Вести как позицию робота», «Начать с нуля», «Отмена» — по умолчанию."""
    window.port.adopt_asked.emit(ADOPT.question)
    qapp.processEvents()
    box = _question(window)
    buttons = _buttons(box)
    assert set(buttons) == {"Вести как позицию робота", "Начать с нуля", "Отмена"}, buttons
    assert box.defaultButton() is buttons["Отмена"]
    assert box.escapeButton() is buttons["Отмена"]
    assert "лонг 1" in box.text(), box.text()
    buttons["Отмена"].click()
    qapp.processEvents()
    assert cast(RecordingPort, window.port).calls == []


@pytest.mark.parametrize(
    ("label", "command"),
    [("Вести как позицию робота", "confirm_adoption"), ("Начать с нуля", "start_from_zero")],
)
def test_each_adopt_button_sends_its_own_answer(
    window: MainWindow, qapp: QApplication, label: str, command: str
) -> None:
    """Кнопка — своя команда порту, ровно одна."""
    window.port.adopt_asked.emit(ADOPT.question)
    qapp.processEvents()
    _buttons(_question(window))[label].click()
    qapp.processEvents()
    assert cast(RecordingPort, window.port).calls == [(command, None)]


def test_a_newer_question_replaces_the_older_one(
    window: MainWindow, qapp: QApplication
) -> None:
    """Новый вопрос закрывает прежний без ответа: окно одно, ответ — на новый."""
    window.port.zero_asked.emit(UNSPLIT.question)
    qapp.processEvents()
    window.port.adopt_asked.emit(ADOPT.question)
    qapp.processEvents()
    box = _question(window)
    assert "Вести как позицию робота?" in box.text(), box.text()
    assert cast(RecordingPort, window.port).calls == [], "закрытый вопрос ответил порту"
    _buttons(box)["Вести как позицию робота"].click()
    qapp.processEvents()
    assert cast(RecordingPort, window.port).calls == [("confirm_adoption", None)]


# --------------------------------------------------------------- ячейка «Позиция у брокера»


def test_the_position_cell_says_unsplit_not_unread(
    window: MainWindow, qapp: QApplication
) -> None:
    """Раздел не разобрать — ячейка пишет «не разобрать»; без признака — прежнее «не прочитана»."""
    note = "у брокера не разобрана на робота и не робота: проверка (решение 0073)"
    window.port.live_changed.emit(
        LiveStatus(available=False, position_note=note, position_unsplit=True)
    )
    qapp.processEvents()
    cell = window.status_panel.fact
    assert cell.isVisibleTo(window), "ячейка позиции спрятана — окно молчит"
    assert cell.value.text() == "не разобрать", cell.value.text()
    assert note in cell.value.toolTip()
    window.port.live_changed.emit(LiveStatus(available=False, position_note=note))
    qapp.processEvents()
    assert cell.value.text() == "не прочитана", cell.value.text()


def test_the_port_turns_an_unsplit_poll_into_words_and_back(loop, tmp_path: pathlib.Path) -> None:
    """Опрос не разобрал позицию — «не разобрать» в снимке боя; разобрал — снято.

    Числа в снимке нет ни в том, ни в другом случае: запомненной позиции
    робота здесь не было, а позиция не робота позицией боя не становится.
    """
    from app.port import HistoryPort
    from ui.models import Settings

    async def go() -> tuple[LiveStatus, LiveStatus, LiveStatus]:
        worker = MarketWorker(tmp_path / "candles.sqlite3")
        port = HistoryPort(worker, values=Settings(instrument=SYMBOL), days=0, sanitize=redact)
        try:
            before = port.live_status()
            port.position_read(SYMBOL, None)
            unsplit = port.live_status()
            port.position_read(SYMBOL, 0)
            return before, unsplit, port.live_status()
        finally:
            await port.aclose()
            await worker.close()

    before, unsplit, after = loop.run_until_complete(go())
    assert not before.position_unsplit
    assert unsplit.position_unsplit and unsplit.position is None, unsplit
    assert "не разобрана" in unsplit.position_note, unsplit.position_note
    assert not after.position_unsplit and after.position_note == "", after


def test_the_account_poll_reports_an_unsplit_position_as_none() -> None:
    """Опрос счёта: у брокера шорт 1, у робота по журналу лонг 1 — порту `None`, а не число."""
    session: Any = PanelBroker(listed=())
    told: list[tuple[str, int | None]] = []

    async def robot(account: str, ticker: str) -> RobotHolding:
        return RobotHolding(1, 249_000.0)

    from app.live_feed import FundsWatchers

    watch = FundsWatch(Account(session), ticker="MXZ6", watchers=FundsWatchers(
        funds=lambda *_: None, say=lambda *_: None, halt=lambda *_: None,
        halted=lambda: False, position=lambda ticker, signed: told.append((ticker, signed)),
        robot=robot,
    ))

    async def go() -> None:
        watch.start()
        for _ in range(200):
            if told:
                break
            await asyncio.sleep(0.005)
        await watch.aclose()

    asyncio.run(go())
    assert told and told[0] == ("MXZ6", None), told
