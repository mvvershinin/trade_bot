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
from datetime import timedelta
from typing import Any

import httpx
import pytest

from app import live_feed
from app.token_banner import TokenBanner
from broker.errors import AuthFailed, TokenRefused
from broker.secret import Secret
from broker.session import AUTH_URL, BrokerSession
from broker.token_store import TokenStore
from broker.tokens import RENEW_HINT, TokenScope, now_utc
from tests.test_app_live_feed import FakePort, FakeWorker, link_of, settle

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


def test_a_refusal_is_shown_and_logged_once_and_a_success_takes_it_down(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Отказ — текст отказа на плашку и WARNING в лог; повтор того же — тишина; успех — снять."""
    shown: list[str] = []
    banner = TokenBanner(shown.append)
    refused = TokenRefused("Token is not active", "авторизация: HTTP 400")
    with caplog.at_level(logging.INFO, logger="app.token_banner"):
        banner.heard(refused)
        banner.heard(TokenRefused("Token is not active", "повтор"))
        banner.heard(None)
        banner.heard(None)

    assert shown == [refused.human, ""], shown
    assert RENEW_HINT in shown[0], shown[0]
    levels = [(record.levelno, record.getMessage()) for record in caplog.records]
    assert levels[0][0] == logging.WARNING and refused.human in levels[0][1], levels
    assert len(levels) == 2 and levels[1][0] == logging.INFO, levels


def test_a_401_on_the_exchange_is_shown_too() -> None:
    """401 сервиса авторизации — та же плашка: брокер не принял токен."""
    shown: list[str] = []
    TokenBanner(shown.append).heard(AuthFailed("авторизация: HTTP 401"))
    assert len(shown) == 1 and shown[0].startswith("Брокер не принял токен"), shown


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
    assert port.tokens[0].startswith("Брокер не принял токен"), port.tokens
    assert "userdata/broker-token.json" in port.tokens[0], port.tokens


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
        await settle(lambda: port.tokens[-1] == "", "удачный обмен снял плашку")
        link.switch(False)
        await link.aclose()

    asyncio.run(scenario())
    assert "new" in broker.exchanged, broker.exchanged
    assert broker.exchanged.index("new") > broker.exchanged.index("old")
    assert port.tokens[0] and port.tokens[-1] == "", port.tokens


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
        await settle(lambda: port.tokens[-1] == "", "удачный обмен снял плашку")
        link.switch(False)
        await link.aclose()

    with caplog.at_level(logging.DEBUG):
        asyncio.run(scenario())

    assert caught, "отказа для проверки трассировки не было"
    printed = "".join(
        traceback.TracebackException.from_exception(caught[0], capture_locals=True).format()
    )
    told = [
        *port.tokens,
        *(f"{event} {reason}" for event, reason, _ in port.notes),
        *(record.getMessage() for record in caplog.records),
        str(caught[0]), repr(caught[0]), caught[0].technical, printed,
    ]
    for text in told:
        for secret in (OLD, NEW):
            for piece in pieces(secret):
                assert piece not in text, f"кусок токена {piece!r}: {text[:300]}"
