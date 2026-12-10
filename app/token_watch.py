"""Срок токена брокера — плашкой в окне: при запуске, раз в минуту и на отказе обмена.

Заведено 08.12.2026 по логу с машины заказчика. Токен истёк 03.12, робот
стоял, а сказано об этом было строкой технического лога и строкой журнала
решений, которую никто не прочёл. Молчание — самостоятельный дефект
(правило 13), поэтому срок виден плашкой над графиком без единого щелчка.

Кто что делает (ARCHITECTURE.md §2):

* срок и текст считает `broker/`: `TokenStore.expires_at` — тихое чтение
  файла, без сети, без значения токена и без правки прав; `expiry_notice` —
  уровень и фраза;
* здесь — когда спрашивать и куда сказать: окну через порт
  (`HistoryPort.show_token` → `TerminalPort.token_changed`) и в технический лог;
* окно только показывает (`MainWindow.show_token_notice`).

Когда спрашивается:

* при запуске программы, до «Подключиться» и без сети;
* раз в минуту (`CHECK_EVERY_MS`): новый токен, вписанный в файл при
  работающей программе, снимает плашку сам, а срок, вышедший на ходу, — ставит;
* сразу, когда обмен отказал `TokenExpired` (`BrokerSession.on_token_expired`),
  не дожидаясь круга таймера. Тот отказ — не ответ брокера, а наша же проверка
  того же файла по тому же правилу (`BrokerSession._unexpired_token`), поэтому
  плашка и отказ согласны по построению.

Токена нет, каталог назван не `userdata` (проверки и снимки экрана), файл
не читается — плашки нет: о файле скажет «Подключиться» словами, как раньше.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Final

from broker.errors import TokenFileError
from broker.token_store import TokenStore
from broker.tokens import NoticeLevel, expiry_notice, now_utc

__all__ = ("CHECK_EVERY_MS", "TokenWatch")

log = logging.getLogger(__name__)

#: Как часто перечитывать срок. Минута: срок меряется сутками, а файл
#: в пару сотен байт читается за доли миллисекунды — чаще незачем, реже
#: человек, только что вписавший новый токен, ждал бы ответа окна.
CHECK_EVERY_MS: Final[int] = 60_000

#: Что сказать окну: текст плашки (пусто — плашки нет) и истёк ли срок.
Said = tuple[str, bool]

_SILENT: Final[Said] = ("", False)


class TokenWatch:
    """Спросить срок токена и сказать окну, если он кончился или кончается."""

    def __init__(
        self,
        userdata: Path,
        show: Callable[[str, bool], None],
        *,
        clock: Callable[[], datetime] = now_utc,
    ) -> None:
        """:param show: куда сказать — текст плашки и «истёк ли»; в сборке это порт."""
        self._userdata = userdata
        self._show = show
        self._clock = clock
        #: Последнее сказанное. Повтор того же не отправляется и в лог не пишется:
        #: проверка идёт раз в минуту, а строка нужна одна на перемену.
        self._said: Said | None = None

    def check(self) -> None:
        """Перечитать срок; если сказанное поменялось — окну и в технический лог."""
        fresh = self._notice()
        if fresh == self._said:
            return
        before, self._said = self._said, fresh
        text, _expired = fresh
        if text:
            log.warning("срок токена брокера: %s", text)
        elif before is not None and before[0]:
            log.info("предупреждение о сроке токена брокера снято: срок в файле в порядке")
        self._show(*fresh)

    def _notice(self) -> Said:
        """Текст плашки и «истёк ли» по файлу токена — сейчас."""
        try:
            expires = TokenStore(self._userdata).expires_at()
        except TokenFileError:
            # Каталог назван не `userdata` (решение 0003): токена здесь нет
            # и быть не может — та же тишина, что у отсутствующего файла.
            return _SILENT
        if expires is None:
            return _SILENT
        notice = expiry_notice(expires, self._clock())
        if not notice.urgent:
            return _SILENT
        return notice.text, notice.level is NoticeLevel.EXPIRED
