"""Права токена, рабочий токен и подсказка «что делать», когда брокер токен не принял.

Числа — из документации БКС и `DOMAIN.md` §6: рабочий токен живёт 24 часа.
Срока токена личного кабинета программа не считает (решение владельца
10.12.2026, `B-120`): годен ли он, отвечает брокер на обмене.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from broker.secret import Secret
from broker.tokens import (
    ACCESS_LIFETIME,
    ACCESS_REFRESH_MARGIN,
    RENEW_HINT,
    AccessToken,
    RefreshToken,
    TokenScope,
)

FAKE = "FAKE-lifetime-0000-NOT-A-REAL-TOKEN"
ISSUED = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)


# --- документированные числа ---


def test_documented_lifetimes() -> None:
    """Если это число поедет, поедет обновление рабочего токена."""
    assert ACCESS_LIFETIME == timedelta(hours=24)


def test_client_id_matches_the_documentation() -> None:
    """Тип токена передаётся брокеру полем `client_id` — значения из документации."""
    assert TokenScope.READ_ONLY.client_id == "trade-api-read"
    assert TokenScope.TRADE.client_id == "trade-api-write"
    assert TokenScope.TRADE.can_trade is True
    assert TokenScope.READ_ONLY.can_trade is False


def test_the_cabinet_token_has_no_expiry_of_its_own() -> None:
    """У токена личного кабинета нет срока в программе: решает ответ брокера (B-120).

    Метод или свойство со сроком — первый шаг обратно к отказу по дате
    из файла, из-за которого робот заказчика стоял с 03.12.2026.
    """
    names = {name for name in dir(RefreshToken) if not name.startswith("_")}
    assert not names & {"expires_at", "expired", "time_left", "notice"}, names
    assert RefreshToken(Secret(FAKE), TokenScope.TRADE).issued_at is None


# --- рабочий токен ---


def test_access_token_is_refreshed_before_it_dies() -> None:
    """Обновление заранее: пауза в потоке посреди торгового окна недопустима."""
    issued = datetime(2026, 8, 30, 9, 0, tzinfo=timezone.utc)
    access = AccessToken(
        secret=Secret(FAKE), expires_at=issued + ACCESS_LIFETIME, scope=TokenScope.TRADE
    )
    assert access.stale(issued) is False
    assert access.stale(access.expires_at - ACCESS_REFRESH_MARGIN - timedelta(minutes=1)) is False
    assert access.stale(access.expires_at - ACCESS_REFRESH_MARGIN) is True
    assert access.expired(access.expires_at - timedelta(minutes=1)) is False
    assert access.expired(access.expires_at) is True


def test_refresh_margin_covers_the_trading_window() -> None:
    """Запас обязан быть не меньше торгового окна 10:05–11:00 по умолчанию."""
    assert ACCESS_REFRESH_MARGIN >= timedelta(minutes=30)


# --- что делать, когда брокер токен не принял ---


def test_the_renewal_hint_names_the_real_file_and_field(tmp_path: Path) -> None:
    """Подсказка зовёт туда, откуда программа читает токен: файл и поле обоих форматов.

    Поля для токена в окне нет — «вставьте в настройках» вело в никуда.
    Файл и имена полей берутся из того, что пишет и читает сам загрузчик.
    """
    from broker.errors import AuthFailed, TokenRefused
    from broker.token_store import LEGACY_KEYS, TokenStore

    keeper = TokenStore(tmp_path / "userdata")
    keeper.save(Secret(FAKE), TokenScope.TRADE, issued_at=ISSUED)
    where = keeper.path.relative_to(tmp_path).as_posix()
    assert f"файл {where}" in RENEW_HINT, RENEW_HINT
    written = json.loads(keeper.path.read_text(encoding="utf-8"))
    field = next(name for name, value in written.items() if value == FAKE)
    assert re.search(rf"поле {field}\b", RENEW_HINT), RENEW_HINT
    assert f"«{LEGACY_KEYS[field]}»" in RENEW_HINT, RENEW_HINT
    assert "«Подключиться»" in RENEW_HINT
    for refusal in (AuthFailed(), TokenRefused("Token is not active")):
        assert RENEW_HINT in refusal.human, refusal.human
        assert "настройк" not in refusal.human, refusal.human
