"""Отказ брокера по токену — красной плашкой над графиком; удачный обмен её снимает.

Решение владельца 10.12.2026 (`B-120`): «убери эту проверку на дату — пусть
ответ от брокера учитывается». До него программа сама считала срок токена
от даты выпуска в файле плюс 90 дней и по нему же отказывала: на машине
заказчика с 03.12.2026 к брокеру не ушло ни одного запроса, а новый токен
со старой датой в файле считался бы истёкшим. Теперь годен ли токен, говорит
только ответ брокера на обмен (`BrokerSession.on_token_answer`).

Кто что делает (ARCHITECTURE.md §2):

* `broker/` обменивает токен и называет отказ (`AuthFailed`, `TokenRefused`);
* здесь — куда сказать: окну через порт (`HistoryPort.show_token` →
  `TerminalPort.token_changed`) и в технический лог;
* окно только показывает (`MainWindow.show_token_notice`).

Плашки нет до первого ответа брокера: при запуске программа файл с токеном
не читает и ничего о нём не утверждает.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from broker.errors import AuthFailed

__all__ = ("TokenBanner",)

log = logging.getLogger(__name__)


class TokenBanner:
    """Ответ брокера на обмен токена → плашка окна и строка в техническом логе."""

    def __init__(self, show: Callable[[str], None]) -> None:
        """:param show: куда сказать текст плашки; пусто — снять. В сборке это порт."""
        self._show = show
        #: Что сейчас на плашке. Тот же ответ второй раз не отправляется
        #: и в лог не пишется: «Подключиться» с тем же токеном даёт тот же отказ.
        self._said = ""

    def heard(self, refused: AuthFailed | None) -> None:
        """Ответ брокера на обмен: отказ — плашка и WARNING в лог; `None` — снять плашку."""
        text = "" if refused is None else refused.human
        if text == self._said:
            return
        self._said = text
        if text:
            log.warning("брокер не принял токен: %s", text)
        else:
            log.info("брокер принял токен — плашка об отказе снята")
        self._show(text)
