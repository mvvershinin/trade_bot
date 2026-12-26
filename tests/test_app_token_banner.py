"""Отказ брокера по токену — плашкой над графиком; удачный обмен её снимает (`B-120`).

Решение владельца 10.12.2026: «убери эту проверку на дату — пусть ответ от
брокера учитывается». Годен ли токен, говорит только ответ брокера на обмен;
дата выпуска в файле ни на что не влияет.

Вход подставной: брокер — `httpx.MockTransport`, отвечающий по значению
токена в форме обмена (прежний — `invalid_grant`, новый — принят). Токены —
приметные подделки во временной `userdata`; настоящий файл не читается.
"""

from __future__ import annotations

import asyncio
import logging
import pathlib
import traceback
from datetime import datetime, timedelta, timezone
from typing import Any, cast

import httpx
import pytest

from app import live_feed
from app.token_banner import TokenBanner
from broker.errors import AuthFailed, TokenRefused
from broker.secret import Secret
from broker.session import AUTH_URL, BrokerSession
from broker.token_store import TokenStore
from broker.tokens import RENEW_HINT, CabinetTerm, TokenScope, now_utc
from tests.test_app_live_feed import FakePort, FakeWorker, link_of, settle
from ui.formatting import MSK
from ui.models import Settings

#: Прежний токен — брокер его не принимает; новый — принимает. Приметные
#: подделки: их куски не встречаются ни в одной фразе программы.
OLD = "FAKE-bnr-old-Q7Zx9Lw3-NOT-A-REAL-TOKEN"
NEW = "FAKE-bnr-new-K4mB2vR8-NOT-A-REAL-TOKEN"
#: Рабочий токен, который подставной брокер выдаёт на новый.
ACCESS = "FAKE-access-bnr-NOT-A-REAL-TOKEN"


def pieces(secret: str, size: int = 6) -> list[str]:
    """Все куски подделки длиной `size`: утечка части — тоже утечка (правило 7)."""
    return [secret[start:start + size] for start in range(len(secret) - size + 1)]


def put_token(userdata: pathlib.Path, value: str, *, days_ago: int = 400) -> None:
    """Вписать токен в файл; дата выпуска — давно прошедшая: она ни на что не влияет."""
    TokenStore(userdata).save(
        Secret(value), TokenScope.TRADE, issued_at=now_utc() - timedelta(days=days_ago)
    )


def _sent(request: httpx.Request) -> str:
    form = dict(item.split("=", 1) for item in request.content.decode().split("&"))
    return form.get("refresh_token", "")


class Broker:
    """Сервис авторизации: прежний токен — `invalid_grant`, новый — рабочий токен.

    Прочие адреса отвечают 503: проверке нужен только обмен, а поток
    котировок без связи пусть крутит свои повторы до закрытия звена.
    """

    def __init__(self) -> None:
        self.exchanged: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if str(request.url) != AUTH_URL:
            return httpx.Response(503)
        value = _sent(request)
        self.exchanged.append("new" if value == NEW else "old" if value == OLD else "?")
        if value != NEW:
            return httpx.Response(
                400, json={"error": "invalid_grant", "error_description": "Token is not active"}
            )
        return httpx.Response(200, json={
            "access_token": ACCESS, "expires_in": 86400,
            "refresh_expires_in": 90 * 24 * 3600, "token_type": "bearer", "scope": "openid",
        })


async def _no_sleep(_seconds: float) -> None:
    return None


@pytest.fixture
def broker(monkeypatch: pytest.MonkeyPatch) -> Broker:
    """Сессия звена ходит к подставному брокеру, а не в сеть."""
    fake = Broker()

    def session(store: TokenStore) -> BrokerSession:
        client = httpx.AsyncClient(
            base_url="https://example.invalid", transport=httpx.MockTransport(fake)
        )
        return BrokerSession(store, client=client, sleep=_no_sleep, attempts=1)

    monkeypatch.setattr(live_feed, "BrokerSession", session)
    return fake


# --- плашка по ответу брокера ---

#: Ответ брокера в тестах плашки — 10.12.2026 12:00 UTC (15:00 МСК).
NOW = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
DAY = 86_400.0


class Clock:
    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class Window:
    """Плашка глазами порта: каждая отправка — текст и «отказ ли»."""

    def __init__(self) -> None:
        self.said: list[tuple[str, bool]] = []

    def __call__(self, text: str, refused: bool) -> None:
        self.said.append((text, refused))


def banner_of(
    days: int = 10, clock: Clock | None = None
) -> tuple[TokenBanner, Window, list[Settings]]:
    """Плашка с настройками, которые проверка меняет на ходу (`values[0]`)."""
    window = Window()
    values = [Settings(token_warn_days=days)]
    return TokenBanner(window, lambda: values[0], clock=clock or Clock()), window, values


def term(days: float, at: datetime = NOW) -> CabinetTerm:
    return CabinetTerm(at, days * DAY)


def test_a_refusal_is_red_logged_once_and_a_success_takes_it_down(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Отказ — красная плашка и WARNING; повтор — тишина; успех с большим остатком — снять."""
    banner, window, _ = banner_of()
    refused = TokenRefused("Token is not active", "авторизация: HTTP 400")
    with caplog.at_level(logging.INFO, logger="app.token_banner"):
        banner.heard(refused)
        banner.heard(TokenRefused("Token is not active", "повтор"))
        banner.heard(term(89.99))

    assert window.said == [(refused.human, True), ("", False)], window.said
    assert RENEW_HINT in window.said[0][0]
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and refused.human in warnings[0], warnings


def test_a_401_on_the_exchange_is_red_too() -> None:
    """401 сервиса авторизации — та же красная плашка: брокер не принял токен."""
    banner, window, _ = banner_of()
    banner.heard(AuthFailed("авторизация: HTTP 401"))
    assert len(window.said) == 1 and window.said[0][1] is True
    assert window.said[0][0].startswith("Брокер не принял токен"), window.said


@pytest.mark.parametrize(
    ("left", "yellow"),
    [(10.0, True), (10.0 + 1 / DAY, False), (3.5, True), (0.5, True), (60.0, False)],
    ids=["exactly-N", "N-plus-a-second", "three-and-a-half", "half-a-day", "far"],
)
def test_a_term_within_the_setting_is_a_yellow_banner_with_the_moscow_date(
    left: float, yellow: bool
) -> None:
    """Остаток по ответу брокера не больше N дней — жёлтая плашка с датой по МСК; больше — нет."""
    banner, window, _ = banner_of(10)
    banner.heard(term(left))
    if not yellow:
        assert window.said == [], window.said
        return
    text, refused = window.said[-1]
    assert refused is False, "предупреждение о сроке красное"
    when = f"{(NOW + timedelta(days=left)).astimezone(MSK):%d.%m.%Y}"
    assert f"({when} по МСК)" in text, text
    assert text.startswith("Срок токена брокера кончится"), text
    if left >= 1:
        assert f"через {int(left)} дн." in text, text
    assert RENEW_HINT in text, text


def test_the_date_is_moscow_not_utc() -> None:
    """Конец срока в 22:30 UTC — уже следующие сутки по МСК: дата — московская."""
    banner, window, _ = banner_of()
    late = datetime(2026, 12, 15, 22, 30, tzinfo=timezone.utc)
    banner.heard(CabinetTerm(late - timedelta(days=5), 5 * DAY))
    assert "(16.12.2026 по МСК)" in window.said[-1][0], window.said


def test_a_refusal_beats_the_yellow_and_the_next_success_brings_it_back_or_clears_it() -> None:
    """Красная главнее жёлтой; удачный обмен — снова жёлтая при малом остатке, иначе снять."""
    banner, window, _ = banner_of(10)
    banner.heard(term(5))
    banner.heard(TokenRefused("Token is not active"))
    banner.heard(term(4))
    banner.heard(term(30))
    kinds = [(bool(text), refused) for text, refused in window.said]
    assert kinds == [(True, False), (True, True), (True, False), (False, False)], window.said


def test_an_unnamed_term_gives_no_banner_and_one_info_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Брокер не назвал срок (нет поля, мусор, ноль) — плашки нет, одна строка INFO на запуск."""
    banner, window, _ = banner_of()
    with caplog.at_level(logging.INFO, logger="app.token_banner"):
        banner.heard(CabinetTerm(NOW, None))
        banner.heard(CabinetTerm(NOW, None))
    assert window.said == []
    unnamed = [r for r in caplog.records if "не назвал срок" in r.getMessage()]
    assert len(unnamed) == 1 and unnamed[0].levelno == logging.INFO, caplog.records


def test_every_success_writes_the_days_left_to_the_log(caplog: pytest.LogCaptureFixture) -> None:
    """Каждый удачный обмен — строка INFO с днями, датой МСК и секундами брокера.

    По ней владелец видит, убывает ли срок день ото дня: если брокер продлевает
    его на каждом обмене, плашка не появится никогда — и это должно быть видно.
    """
    banner, _, _ = banner_of()
    with caplog.at_level(logging.INFO, logger="app.token_banner"):
        banner.heard(CabinetTerm(NOW, 7_775_555.0))
        banner.heard(CabinetTerm(NOW + timedelta(days=1), 7_689_155.0))
    lines = [r.getMessage() for r in caplog.records if "действует ещё" in r.getMessage()]
    assert len(lines) == 2, lines
    assert "89,99 дн." in lines[0] and "refresh_expires_in = 7775555 с" in lines[0], lines
    expires = (NOW + timedelta(seconds=7_775_555)).astimezone(MSK)
    assert f"(до {expires:%d.%m.%Y %H:%M} МСК)" in lines[0], lines
    assert "по ответу брокера" in lines[0]
    assert "88,99 дн." in lines[1], lines
    assert all(r.levelno == logging.INFO for r in caplog.records)


def test_the_number_of_days_comes_from_the_settings_and_applies_at_once() -> None:
    """N — из настроек, свежим чтением; «Применить» перерисовывает по уже известному сроку."""
    banner, window, values = banner_of(5)
    banner.heard(term(7))
    assert window.said == [], "при N = 5 остаток 7 дней — плашки быть не должно"
    values[0] = Settings(token_warn_days=10)
    banner.refresh()
    assert window.said and window.said[-1][1] is False and window.said[-1][0], window.said
    values[0] = Settings(token_warn_days=3)
    banner.refresh()
    assert window.said[-1] == ("", False), window.said


def test_a_bad_number_from_the_file_falls_back_to_the_default() -> None:
    """Число мимо окна (из файла) негодно — берётся умолчание, 10, а не падение."""
    banner, window, _ = banner_of(0)
    banner.heard(term(9))
    assert window.said and window.said[-1][0], "при негодном N умолчание 10 не взялось"
    assert Settings().token_warn_days == 10


# --- проводка: звено, сессия, файл ---


def test_an_old_issue_date_still_goes_to_the_broker_and_its_refusal_is_on_the_window(
    tmp_path: pathlib.Path, broker: Broker
) -> None:
    """Дата выпуска давно прошла — токен всё равно идёт на обмен; отказ — на плашку.

    Плашки до ответа брокера нет: при сборке звена файл не читается.
    """
    userdata = tmp_path / "userdata"
    put_token(userdata, OLD)
    port: Any = FakePort()
    link = link_of(port, FakeWorker(), userdata)
    link.watch_token()
    port.attach_stream(link.switch)
    assert port.tokens == [], "плашка до ответа брокера"

    async def scenario() -> None:
        assert link.switch(True) is None
        await settle(lambda: bool(port.tokens), "отказ брокера дошёл до окна")
        link.switch(False)
        await link.aclose()

    asyncio.run(scenario())
    assert broker.exchanged and broker.exchanged[0] == "old", broker.exchanged
    assert port.tokens[0][0].startswith("Брокер не принял токен"), port.tokens
    assert port.tokens[0][1] is True, "отказ брокера не красный"
    assert "userdata/broker-token.json" in port.tokens[0][0], port.tokens


def test_a_new_token_in_the_file_is_taken_on_the_next_connect_and_the_banner_goes(
    tmp_path: pathlib.Path, broker: Broker
) -> None:
    """Отказ → новый токен в файл → «Подключиться»: обмен идёт новым, плашка снята.

    Без перезапуска программы: сессия после отказа забывает прочитанный файл,
    а запомненный отказ (`B-062`) снимает нажатие «Подключиться».
    """
    userdata = tmp_path / "userdata"
    put_token(userdata, OLD)
    port: Any = FakePort()
    link = link_of(port, FakeWorker(), userdata)
    link.watch_token()
    port.attach_stream(link.switch)

    async def scenario() -> None:
        assert link.switch(True) is None
        await settle(lambda: bool(port.tokens), "отказ брокера дошёл до окна")
        put_token(userdata, NEW)
        assert link.switch(True) is None  # «Подключиться» ещё раз
        await settle(lambda: port.tokens[-1] == ("", False), "удачный обмен снял плашку")
        link.switch(False)
        await link.aclose()

    asyncio.run(scenario())
    assert "new" in broker.exchanged, broker.exchanged
    assert broker.exchanged.index("new") > broker.exchanged.index("old")
    assert port.tokens[0][0] and port.tokens[-1] == ("", False), port.tokens


def test_no_piece_of_either_token_reaches_the_window_the_log_or_the_refusal(
    tmp_path: pathlib.Path, broker: Broker, caplog: pytest.LogCaptureFixture
) -> None:
    """В плашке, журнале, техлоге и отказе — ни токена, ни его кусков (правило 7).

    Отказ проверяется и трассировкой с переменными кадров: так её печатает
    отладчик и сборщик отчётов об ошибках.
    """
    userdata = tmp_path / "userdata"
    put_token(userdata, OLD)
    port: Any = FakePort()
    link = link_of(port, FakeWorker(), userdata)
    link.watch_token()
    port.attach_stream(link.switch)
    caught: list[TokenRefused] = []

    async def scenario() -> None:
        assert link.switch(True) is None
        await settle(lambda: bool(port.tokens), "отказ брокера дошёл до окна")
        session = link.session
        assert session is not None
        session.allow_token_retry()
        try:
            await session.access_token()
        except TokenRefused as refusal:
            caught.append(refusal)
        put_token(userdata, NEW)
        assert link.switch(True) is None
        await settle(lambda: port.tokens[-1] == ("", False), "удачный обмен снял плашку")
        link.switch(False)
        await link.aclose()

    with caplog.at_level(logging.DEBUG):
        asyncio.run(scenario())

    assert caught, "отказа для проверки трассировки не было"
    printed = "".join(
        traceback.TracebackException.from_exception(caught[0], capture_locals=True).format()
    )
    told = [
        *(text for text, _ in port.tokens),
        *(f"{event} {reason}" for event, reason, _ in port.notes),
        *(record.getMessage() for record in caplog.records),
        str(caught[0]), repr(caught[0]), caught[0].technical, printed,
    ]
    for text in told:
        for secret in (OLD, NEW):
            for piece in pieces(secret):
                assert piece not in text, f"кусок токена {piece!r}: {text[:300]}"


# --- число дней в настройках (правило 16) ---


@pytest.mark.parametrize(("days", "ok"), [
    (1, True), (10, True), (60, True), (0, False), (61, False), (True, False), (5.0, False),
])
def test_the_number_of_days_is_checked(days: object, ok: bool) -> None:
    """Целое от 1 до 60; иначе отказ словами с именем поля — окно откроется на нём."""
    from app import convert

    values = Settings().replace(token_warn_days=days)
    if ok:
        assert convert.token_warn_days_of(values) == days
        return
    with pytest.raises(convert.SettingsRefused) as caught:
        convert.token_warn_days_of(values)
    assert caught.value.field == "token_warn_days"
    assert "от 1 до 60" in str(caught.value), caught.value


def test_apply_checks_the_number_and_redraws_the_banner_at_once(
    loop, tmp_path: pathlib.Path
) -> None:
    """«Применить» с годным N — плашка перерисована сразу, строка в журнале; негодное — отказ.

    Перерисовку зовёт порт (`follow_settings`) — тот же получатель, что ставит
    сборка звена (`LiveLink.watch_token`).
    """
    from app.port import HistoryPort
    from market import MarketWorker
    from market.journal import redact

    redraws: list[int] = []
    refused: list[str] = []
    told: list[str] = []

    async def go() -> None:
        worker = MarketWorker(tmp_path / "candles.sqlite3")
        port = HistoryPort(worker, values=Settings(), days=0, sanitize=redact)
        port.follow_settings(lambda: redraws.append(1))
        port.settings_refused.connect(lambda _values, why, field: refused.append(field))
        port.decision_appended.connect(lambda row: told.append(getattr(row, "reason", "")))
        try:
            port.apply_settings(Settings(token_warn_days=20))
            port.apply_settings(Settings(token_warn_days=0))
            await port.wait()
        finally:
            await port.aclose()
            await worker.close()

    loop.run_until_complete(go())
    assert redraws == [1], "плашка не перерисована на «Применить» — или перерисована на отказе"
    assert refused == ["token_warn_days"], refused
    assert any("Предупреждение о конце срока токена" in reason and "за 20 дн." in reason
               for reason in told), told


# --- test-expert 10.12.2026: сторожа, которых не хватило мутациям (B-121) ---


def test_a_bad_number_from_the_file_is_the_default_ten_not_any_other() -> None:
    """Негодное N из файла — ровно 10: остаток 11 дней плашки не даёт, 10 дней — жёлтая.

    `test_a_bad_number_from_the_file_falls_back_to_the_default` проверяет только
    остаток 9 дней, и он жёлтый при любом запасном числе от 9 до 60. Мутация
    (test-expert 10.12.2026): запасное 60 вместо умолчания — набор был зелёным.
    """
    for bad in (0, 61, True, 5.0):
        banner, window, _ = banner_of(cast(int, bad))
        banner.heard(term(11))
        assert window.said == [], f"при негодном N = {bad!r} остаток 11 дней дал плашку"
        banner.heard(term(10))
        assert window.said and window.said[-1][0] and not window.said[-1][1], (bad, window.said)


def test_the_assembled_link_redraws_the_banner_when_settings_are_applied(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Сборка звена подключает плашку к «Применить»: новое N действует сразу (B-121).

    Брокер назвал остаток 30 дней — при N = 10 плашки нет. Владелец ставит
    N = 60 и жмёт «Применить»: порт зовёт получателя, которого поставила
    сборка (`LiveLink.watch_token` → `follow_settings`), и плашка встаёт по уже
    известному сроку, без нового обмена. Мутация (test-expert 10.12.2026):
    сборка не зовёт `follow_settings` — набор был зелёным: порт и плашка
    проверялись порознь, проводка между ними — нет.
    """

    def answer(request: httpx.Request) -> httpx.Response:
        if str(request.url) != AUTH_URL:
            return httpx.Response(503)
        return httpx.Response(200, json={
            "access_token": ACCESS, "expires_in": 86400,
            "refresh_expires_in": 30 * 24 * 3600, "token_type": "bearer", "scope": "openid",
        })

    def session(store: TokenStore) -> BrokerSession:
        client = httpx.AsyncClient(
            base_url="https://example.invalid", transport=httpx.MockTransport(answer)
        )
        return BrokerSession(store, client=client, sleep=_no_sleep, attempts=1)

    monkeypatch.setattr(live_feed, "BrokerSession", session)
    userdata = tmp_path / "userdata"
    put_token(userdata, NEW)
    port: Any = FakePort()
    link = link_of(port, FakeWorker(), userdata)
    link.watch_token()
    port.attach_stream(link.switch)
    exchanged = [False]

    async def scenario() -> None:
        assert link.switch(True) is None
        session_now = link.session
        assert session_now is not None
        await session_now.access_token()
        exchanged[0] = True
        link.switch(False)
        await link.aclose()

    asyncio.run(scenario())
    assert exchanged[0] and port.tokens == [], f"при N = 10 и 30 днях плашка: {port.tokens}"
    assert port.after_apply is not None, "сборка не подключила плашку к «Применить»"
    port.values = Settings(token_warn_days=60)
    port.after_apply()
    assert port.tokens and port.tokens[-1][0] and not port.tokens[-1][1], port.tokens
    # Часы плашки — настоящие: от ответа брокера до «Применить» прошли доли
    # секунды, и остаток уже 29 дней с хвостом.
    assert any(f"через {days} дн." in port.tokens[-1][0] for days in (29, 30)), port.tokens
