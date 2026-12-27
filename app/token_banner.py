"""Токен брокера — плашкой над графиком: отказ брокера красной, близкий конец срока жёлтой.

Решение владельца 10.12.2026 (`B-120`, решение 0074): «убери эту проверку
на дату — пусть ответ от брокера учитывается». До него программа сама
считала срок токена от даты выпуска в файле плюс 90 дней и по нему же
отказывала: на машине заказчика с 03.12.2026 к брокеру не ушло ни одного
запроса. Теперь и годность, и срок называет только брокер — ответом
на обмен (`BrokerSession.on_token_answer`).

Что на плашке — цепочкой, первое совпавшее:

1. брокер не принял токен — красная, его ответ и что делать;
2. брокер принял и назвал остаток (`refresh_expires_in`, `B-121`), а до конца
   срока не больше дней, чем стоит в настройках (`token_warn_days`), —
   жёлтая, через сколько дней и какого числа по МСК, и что делать;
3. иначе плашки нет.

Каждый удачный обмен — строка INFO в технический лог с остатком в днях
и датой: по логам владельца видно, убывает ли число день ото дня. Если
сервис авторизации продлевает срок на каждом обмене, жёлтая плашка не
появится никогда — и это должно быть видно, а не угадано.

Кто что делает (ARCHITECTURE.md §2): `broker/` обменивает токен и называет
отказ или остаток; здесь — что сказать окну через порт (`HistoryPort.show_token`
→ `TerminalPort.token_changed`) и в технический лог; окно только показывает.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta

from app import convert
from broker.errors import AuthFailed
from broker.tokens import RENEW_HINT, CabinetTerm, now_utc
from ui.formatting import MSK
from ui.models import Settings

__all__ = ("TokenBanner",)

log = logging.getLogger(__name__)

#: Что на плашке: текст (пусто — плашки нет) и «отказ брокера» — красная.
Said = tuple[str, bool]


class TokenBanner:
    """Ответ брокера на обмен токена → плашка окна и строки в техническом логе."""

    def __init__(
        self,
        show: Callable[[str, bool], None],
        values: Callable[[], Settings],
        *,
        clock: Callable[[], datetime] = now_utc,
    ) -> None:
        """:param show: куда сказать — текст плашки и «отказ ли»; в сборке это порт.

        :param values: настройки окна сейчас — из них число дней предупреждения
            (`token_warn_days`), свежим чтением на каждую перерисовку.
        """
        self._show = show
        self._values = values
        self._clock = clock
        #: Последний отказ брокера словами; пусто — последний обмен прошёл.
        self._refused = ""
        #: Срок по последнему удачному обмену; `None` — удачного ещё не было.
        self._term: CabinetTerm | None = None
        #: Что сейчас на плашке: повтор того же окну не отправляется.
        self._said: Said = ("", False)
        #: «Брокер срока не назвал» уже сказано в лог — одной строкой на запуск.
        self._unnamed_told = False

    def heard(self, answer: AuthFailed | CabinetTerm) -> None:
        """Ответ брокера на обмен: отказ — или срок токена кабинета по удачному обмену."""
        if isinstance(answer, AuthFailed):
            if answer.human != self._refused:
                log.warning("брокер не принял токен: %s", answer.human)
            self._refused = answer.human
        else:
            if self._refused:
                log.info("брокер принял токен — плашка об отказе снята")
            self._refused = ""
            self._term = answer
            self._tell_term(answer)
        self._paint()

    def refresh(self) -> None:
        """Настройки применены: число дней могло смениться — перерисовать по известному сроку."""
        self._paint()

    def _tell_term(self, term: CabinetTerm) -> None:
        """Остаток по ответу брокера — строкой INFO в технический лог."""
        expires = term.expires_at
        if term.seconds is None or expires is None:
            if not self._unnamed_told:
                self._unnamed_told = True
                log.info(
                    "брокер не назвал срок токена кабинета (refresh_expires_in нет, "
                    "не число или ноль) — предупреждения о конце срока не будет"
                )
            return
        days = f"{term.seconds / 86400:.2f}".replace(".", ",")
        log.info(
            "токен кабинета действует ещё %s дн. (до %s МСК), по ответу брокера: "
            "refresh_expires_in = %s с",
            days, f"{expires.astimezone(MSK):%d.%m.%Y %H:%M}", f"{term.seconds:.0f}",
        )

    def _paint(self) -> None:
        said = self._compose()
        if said == self._said:
            return
        self._said = said
        self._show(*said)

    def _compose(self) -> Said:
        """Что должно быть на плашке сейчас. Отказ главнее срока."""
        if self._refused:
            return self._refused, True
        expires = None if self._term is None else self._term.expires_at
        if expires is None:
            return "", False
        left = expires - self._clock()
        if left > timedelta(days=self._warn_days()):
            return "", False
        return f"{_when(left, expires)} {RENEW_HINT}", False

    def _warn_days(self) -> int:
        """Число дней из настроек; негодное (из файла мимо окна) — умолчание."""
        try:
            return convert.token_warn_days_of(self._values())
        except convert.SettingsRefused:
            return Settings().token_warn_days


def _when(left: timedelta, expires: datetime) -> str:
    """«Срок токена брокера кончится через K дн. (DD.MM.YYYY по МСК).»"""
    date = f"{expires.astimezone(MSK):%d.%m.%Y}"
    if left <= timedelta(0):
        return f"Срок токена брокера по ответу брокера кончился ({date} по МСК)."
    if left < timedelta(days=1):
        return f"Срок токена брокера кончится меньше чем через сутки ({date} по МСК)."
    return f"Срок токена брокера кончится через {left.days} дн. ({date} по МСК)."
