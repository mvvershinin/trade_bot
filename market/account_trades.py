"""Сделка счёта у брокера — из списка сделок (`broker-api/16`), решение 0076.

Это **все** сделки счёта, робота в том числе: отделение сделок робота от
сделок «с биржи» делается при чтении, сверкой с исполнениями робота
(`broker_execution`), а не при записи. Исполнение робота может лечь в базу
позже, чем список сделок его покажет, и признак, поставленный при записи,
остался бы «с биржи» навсегда.

В `broker_execution` эти строки не пишутся: оттуда читают итог дня
и первый убыток дня (решение 0072).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime

from market.commands import CommandSide


@dataclass(frozen=True, slots=True)
class AccountTrade:
    """Одна сделка счёта, как её отдал брокер.

    :param trade_num: `tradeNum` — номер сделки биржи, ключ строки.
        Повтор той же сделки второй строки не даёт.
    :param order_num: `orderNum` — номер заявки у брокера, если назван.
    :param ticker: тикер инструмента.
    :param side: покупка или продажа.
    :param volume: сколько контрактов, целое от одного.
    :param price: цена сделки.
    :param at: момент сделки по брокеру, с часовым поясом.
    :param account: счёт, по которому спрашивали список (`agreementId`).
        В `userdata/` бывает два токена на два счёта (`BrokerCommand.account`).
    :param class_code: код класса инструмента, если назван.
    :param go: ГО брокера на момент сделки, ₽: ГО на контракт по позиции
        в портфеле × объём сделки (`app.account_trades.MarginMemory`).
        Поле `go` списка сделок сюда не идёт — живьём оно 0 (26.12.2026).
        `None` — неизвестно: сделка до 26.12.2026 или пришла с опозданием.
    """

    trade_num: int
    order_num: int | None
    ticker: str
    side: CommandSide
    volume: int
    price: float
    at: datetime
    account: str = field(kw_only=True)
    class_code: str | None = None
    go: float | None = field(default=None, kw_only=True)

    def __post_init__(self) -> None:
        if isinstance(self.trade_num, bool) or not isinstance(self.trade_num, int):
            raise ValueError(f"сделка счёта без номера: {self.trade_num!r}")
        CommandSide(self.side)
        if not self.ticker.strip():
            raise ValueError(f"сделка счёта {self.trade_num}: нет тикера")
        if (
            isinstance(self.volume, bool)
            or not isinstance(self.volume, int)
            or self.volume < 1
        ):
            raise ValueError(
                f"сделка счёта {self.trade_num}: объём {self.volume!r} — "
                "не целое число контрактов от одного"
            )
        if not math.isfinite(self.price) or self.price <= 0:
            raise ValueError(f"сделка счёта {self.trade_num}: цена {self.price!r}")
        if self.at.tzinfo is None:
            raise ValueError(f"сделка счёта {self.trade_num}: время без часового пояса")
        if not self.account.strip():
            raise ValueError(f"сделка счёта {self.trade_num}: не назван счёт")
        go = self.go
        if go is not None and (
            isinstance(go, bool) or not isinstance(go, int | float)
            or not math.isfinite(go) or go < 0
        ):
            raise ValueError(f"сделка счёта {self.trade_num}: гарантийное обеспечение {go!r}")
