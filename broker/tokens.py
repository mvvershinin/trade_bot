"""Модель токенов БКС: права, рабочий токен и его обновление.

Факты — из официальной документации БКС Trade API (раздел «Схема авторизации.
Токены refresh и access», прочитан 30.08.2026) и из `DOMAIN.md` §6:

* токен из личного кабинета (**refresh**) брокер держит 90 суток — но **срок
  программа не считает**: годен ли токен, отвечает только брокер на обмене
  (решение владельца 10.12.2026, `B-120`). Дата выпуска в файле бывает
  неверной, и по ней программа с 03.12.2026 не пускала к брокеру ни одного
  запроса на машине заказчика, а новый токен со старой датой сочла бы истёкшим;
* рабочий токен (**access**) живёт **24 часа**, программа обновляет его сама;
* токен бывает «только для чтения» и «для торговли и чтения данных»;
* тип задаётся при обмене полем `client_id`: `trade-api-read` либо
  `trade-api-write`;
* ⚠️ **брокер принимает обмен только с `client_id`, для которого токен
  выпущен** (показ заказчику 05.10.2026): иначе `400 invalid_grant`
  «Token client and authorized client don't match». Этот клиент записан
  в самом токене — refresh-токен БКС есть JWT с полем `azp` в полезной
  нагрузке (проверено на двух настоящих токенах). Поэтому тип читается
  из токена (`issued_for`), а поле файла — запасной путь для не-JWT;
* токен показывается один раз и привязан к одному брокерскому счёту.
"""

from __future__ import annotations

import base64
import enum
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Final

from broker.secret import Secret

#: Срок рабочего токена. Документация БКС: «Access-токен имеет срок жизни
#: 24 часа, затем его необходимо получить заново».
ACCESS_LIFETIME: Final[timedelta] = timedelta(hours=24)

#: Что сделать, когда брокер не принял токен. Токен программа читает из файла,
#: в окне его не спрашивает (`examples/README.txt`), — поэтому назван файл
#: и поле, в обоих форматах файла (`token_store.LEGACY_KEYS`). Путь и имена
#: сверяет с загрузчиком `test_the_renewal_hint_names_the_real_file_and_field`.
RENEW_HINT: Final[str] = (
    "Выпустите новый токен в личном кабинете БКС (Профиль → счёт → «Токены API»), "
    "впишите его в файл userdata/broker-token.json, поле token (в файле старого "
    "формата — «токен»), и нажмите «Подключиться»."
)

#: За сколько до конца срока обновлять рабочий токен.
#:
#: Полчаса, а не минута. Требование роли: «обновление рабочего токена не должно
#: приводить к паузе в потоке котировок посреди торгового окна». Торговое окно
#: по умолчанию — 10:05–11:00, то есть 55 минут; запас в полчаса даёт обмену
#: случиться заведомо вне окна при любом моменте выпуска токена, а при неудаче
#: остаётся ещё несколько попыток до того, как рабочий токен станет негодным.
ACCESS_REFRESH_MARGIN: Final[timedelta] = timedelta(minutes=30)


def now_utc() -> datetime:
    """Текущее время с зоной. Часы вынесены в функцию ради тестов."""
    return datetime.now(timezone.utc)


class TokenScope(enum.Enum):
    """Права токена личного кабинета."""

    READ_ONLY = "trade-api-read"
    TRADE = "trade-api-write"

    @property
    def client_id(self) -> str:
        """Значение поля `client_id` в запросе авторизации."""
        return self.value

    @property
    def can_trade(self) -> bool:
        return self is TokenScope.TRADE

    @classmethod
    def of_client(cls, azp: str | None) -> "TokenScope | None":
        """Тип по клиенту из токена (`issued_for`); незнакомый клиент — `None`."""
        for scope in cls:
            if scope.client_id == azp:
                return scope
        return None

    @property
    def human(self) -> str:
        if self is TokenScope.TRADE:
            return "для торговли и чтения данных"
        return "только для чтения"


#: Каким видом `azp` вообще разрешено попадать в журнал. Значение `azp` —
#: имя клиента сервиса авторизации, а не секрет, но пришло оно из чужого
#: текста: в журнал идёт только короткое и из безопасных символов.
_PRINTABLE_CLIENT: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9_.-]{1,40}")

#: Частей в JWT: заголовок, полезная нагрузка, подпись (RFC 7519 §3).
_JWT_PARTS: Final[int] = 3


def issued_for(value: str) -> str | None:
    """Поле `azp` из полезной нагрузки JWT — клиент, для которого выпущен токен.

    Подпись **не проверяется**: её проверяет брокер, а здесь только читается
    одно поле, чтобы обмен шёл с тем `client_id`, какой брокер примет.
    Не JWT, нагрузка не разбирается, `azp` нет — `None`.

    ⚠️ Наружу выходит **только** строка `azp`. Разобранная нагрузка (там `sub`,
    `sid` и прочее о владельце счёта) не возвращается, не печатается и не
    покидает функцию в исключении: все отказы разбора гасятся здесь же без
    привязки к имени — у `JSONDecodeError` и `UnicodeDecodeError` в полях
    лежит разбираемый текст, и поднятое исключение унесло бы его в трассировку.
    Поле `typ` («Refresh», а у офлайн-токенов Keycloak — «Offline») на решение
    не влияет: проверка его вернула бы ту самую ошибку типа, ради которой
    функция написана.
    """
    claims: object = None
    raw: bytes = b""
    try:
        parts = value.split(".")
        if len(parts) != _JWT_PARTS:
            return None
        middle = parts[1]
        raw = base64.urlsafe_b64decode(middle + "=" * (-len(middle) % 4))
        claims = json.loads(raw)
        if not isinstance(claims, dict):
            return None
        azp = claims.get("azp")
        return azp if isinstance(azp, str) and azp else None
    except (ValueError, RecursionError):
        # `binascii.Error`, `UnicodeDecodeError` и `JSONDecodeError` — все
        # потомки `ValueError`; `RecursionError` — нагрузка с глубокой
        # вложенностью. Без `as`: привязка к имени держала бы текст нагрузки.
        return None
    finally:
        claims = None
        raw = b""
        parts = []
        middle = ""
        del claims, raw, parts, middle


def printable_client(azp: str) -> str:
    """`azp` для журнала: как есть, если короткий и безопасный, иначе — пометка."""
    return azp if _PRINTABLE_CLIENT.fullmatch(azp) else "<нечитаемое значение>"


@dataclass(frozen=True, slots=True)
class RefreshToken:
    """Токен личного кабинета: значение и права.

    Срока здесь нет намеренно (решение владельца 10.12.2026, `B-120`): годен ли
    токен, говорит брокер на обмене (`BrokerSession.access_token`). `issued_at` —
    дата выпуска из файла, как записана; ни на отказ, ни на окно она не влияет.
    `None` — в файле её нет или она не читается.
    """

    secret: Secret
    scope: TokenScope
    issued_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class AccessToken:
    """Рабочий токен: сутки жизни, обновляется программой без участия человека."""

    secret: Secret
    expires_at: datetime
    scope: TokenScope
    #: Строка `scope` из ответа сервера. Документация обязательность поля
    #: заявляет, но состав значений не описывает — поэтому строка хранится
    #: как есть, для журнала, и ни на какое решение не влияет.
    scope_reported: str | None = None
    #: Сколько ещё секунд действует токен кабинета, по ответу брокера на этот
    #: обмен (`refresh_expires_in`, `cabinet_seconds`). `None` — брокер не назвал,
    #: назвал не числом или нулём.
    cabinet_left: float | None = None

    def expired(self, now: datetime) -> bool:
        return now >= self.expires_at

    def stale(self, now: datetime, margin: timedelta = ACCESS_REFRESH_MARGIN) -> bool:
        """Пора обновлять: срок кончится раньше, чем через запас."""
        return now >= self.expires_at - margin


CABINET_SECONDS_CEILING = 10 * 365 * 24 * 3600
"""Десять лет: остаток длиннее программа считает «срок не назван» (`B-121`, находка `/risk`)."""


def cabinet_seconds(value: object) -> float | None:
    """`refresh_expires_in` ответа на обмен → секунды, если это положительное число.

    Документация БКС: «Время жизни refresh-токена (всего 90 суток)», число;
    замер 04.09.2026 — 7 775 555 с. Строка с числом принимается тоже: соседнее
    `expires_in` документация объявляет строкой. Нет поля, не число, ноль,
    бесконечность, больше `CABINET_SECONDS_CEILING` — `None`: срока брокер
    не назвал, и предупреждать не о чем. Потолок нужен не для торговли: срок
    в тысячи лет `timedelta` не сложит, и обмен упал бы на исправном ответе.
    """
    if isinstance(value, bool):
        return None
    try:
        seconds = float(str(value))
    except ValueError:
        return None
    return seconds if 0 < seconds <= CABINET_SECONDS_CEILING else None


@dataclass(frozen=True, slots=True)
class CabinetTerm:
    """Срок токена кабинета по ответу брокера на удачный обмен (`B-121`, решение 0074).

    Не дата из файла: её программа не считает (0074). Брокер называет остаток
    `refresh_expires_in` на каждом обмене; выход срока — момент ответа плюс
    остаток. `seconds` — `None`, если брокер срока не назвал.
    """

    answered_at: datetime
    seconds: float | None

    @property
    def expires_at(self) -> datetime | None:
        """Когда кончится токен кабинета; `None` — брокер срока не назвал."""
        if self.seconds is None:
            return None
        return self.answered_at + timedelta(seconds=self.seconds)
