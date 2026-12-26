# B-117 — журнал сырых чисел ГО

**01.12.2026 · broker-expert.** Только журнал; `AccountSnapshot.margin_per_contract` (`broker/account.py:243-253`) не трогается.

1. **Поля.** Портфель, строка `T0` тикера: `quantity`, `lockedForFutures`, `locked` (новое `Position.locked`). «Лимиты», рублёвый блок `futuresLimits`: `cbplUsedForPositions`, `cbplUsedForOrders` — уже в `Money`, имена сверены с `.docs/broker-api/03-limits.md` (сайт отдаёт только меню). Список (15) `ACTIVE` по тикеру: сколько записей и сколько из них условных — он уже читается для строки «Счёт у брокера», новых запросов нет.
2. **Откуда.** `AccountSnapshot.raw_margin(ticker, orders)` → `RawMargin` (сравнимый), текст — `RawMargin.told`.
3. **Когда.** `FundsWatch._once` после захода, на любом прочитанном снимке, в том числе неполном; INFO в техлог, только если `RawMargin` не равен последнему сказанному. Смена тикера — другой `RawMargin`, строка будет.
4. **Что ломается.** Исключение при сборке строки уронило бы цикл опроса денег → обёртка с `log.exception`. Нет поля → «не прочитано», не отказ. Заявки не прочитаны → «не прочитано». Список (15) мог не показывать условную заявку (`B-105`) → подпись «по списку брокера».
5. **Чем проверено.** `tests/test_raw_margin_log.py`: подставная сессия, настоящие `Account` и `FundsWatch`, `caplog`; строка на смене `lockedForFutures` и `cbplUsedForOrders`, нет строки на тех же числах, без `cbplUsedForOrders` снимок читается и строка есть.
