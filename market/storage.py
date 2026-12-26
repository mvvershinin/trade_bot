"""Хранилище свечей: одна встроенная база в одном файле.

SQLite, никакого сервера. Резервная копия = копия папки `userdata/`,
перенос на другой компьютер = копирование папки (решение 0003).
В той же базе живут журнал сделок и журнал решений — типы записи и чтения
в `market.journal`, правила хранения в разделе «Журналы» ниже.

Что хранится
------------
**Только минутные свечи.** Собранные таймфреймы не хранятся вообще — и это
не экономия места, а защита: пока в базе нет пересобранных свечей, из них
физически нельзя пересобрать следующий таймфрейм и накопить ошибку округления
границ. Любой таймфрейм строится на чтении, из минуток.

Правило источника правды
------------------------
Одна минута инструмента — **одна** строка. Если минутка пришла и из открытых
данных биржи, и от брокера, побеждает **биржа**:

================  ====  ======================================================
источник          ранг  почему так
================  ====  ======================================================
`iss`             2     итоговые данные самой биржи
`broker`          1     поток реального времени: свеча может прийти до конца
                        минуты, объём может дописаться позже. Контракты
                        считаются по приращениям оборота и сверены с биржей
                        до контракта (`app/live_feed.py`, замер 04.09.2026)
`broker_history`  0     догрузка пропущенного HTTP-запросом к брокеру
                        (`app/backfill.py`). Ранг ниже всех, потому что
                        **объём здесь выведен, а не измерен**: брокер отдаёт
                        оборот в рублях, и контракты получаются делением
                        на середину разброса минуты (`market.volume`, замер
                        05.09.2026 на 81 914 минутах: точно в 81,7 % минут,
                        медианная погрешность 0,05 %). Следствие ранга не декоративное:
                        догрузка физически не может переписать ни одну
                        существующую строку, а первая же заливка тех же
                        минут с биржи заменит её
================  ====  ======================================================

* ранг новой записи **выше** — перезаписывает;
* ранг **равный** — перезаписывает (повторная загрузка того же источника
  обновляет данные, это и есть починка испорченного отрезка);
* ранг **ниже** — запись отвергается, данные в базе не меняются, факт попадает
  в отчёт полем `kept`.

Отсюда же берётся пункт приёмки «стыка между историей и реальными свечами
не видно»: свечи брокера ложатся в ту же таблицу, а следующая загрузка с биржи
молча заменяет их итоговыми. Порядок вставки на результат не влияет.

⚠️ Строка «свеча может прийти до конца минуты» описывает **снимок минуты
нарастающим итогом**, а не сделку. На вход хранилища идут свечи; повтор одной
минуты внутри пачки заменяется целиком, последним снимком (см. `put_minutes`).
Семантика потока БКС по документации брокера на 31.08.2026 не подтверждена —
это открытый долг задачи Э1-5, и до его закрытия поток тиков сюда подавать
нельзя.

Время
-----
`ts` — **начало минуты** в секундах эпохи (UTC-шкала). Хранить строку локального
времени нельзя: сортировка по тексту и сравнение периодов начнут зависеть
от формата. Наружу время отдаётся всегда tz-aware в МСК.

Секунды у ключа отбрасываются (`market.candles.floor_to_minute`). Биржа метит
минутку ровно `10:05:00`, поток брокера может прислать ту же минутку как
`10:05:07` — без приведения это разные ключи, две строки на одну минуту
и удвоенный объём в собранном баре.

Журналы
-------
Журнал сделок и журнал решений лежат в этой же базе и подчиняются трём
правилам, которые дороже кода:

* **строка принадлежит прогону.** У прогона (`journal_session`) есть
  происхождение — боевой режим, симуляция на боевом потоке или прогон
  по истории. Строка ссылается на прогон обязательным ключом, прочитать её
  без происхождения нельзя — решение 0011 в `.docs/decisions/`;

* **строка журнала не правится, не исчезает поодиночке и не удваивается.**
  Правило держится сторожами в самой базе (`_GUARDS`), а не соглашением
  между разработчиками. Закрыты все пути, которыми запись можно подменить:

  ==========================  ===============================================
  путь                        чем закрыт
  ==========================  ===============================================
  `UPDATE` строки             `journal_*_is_append_only`
  `DELETE` строки             `journal_*_dies_with_its_run` — строка умирает
                              только вместе со своим прогоном (каскад)
  `INSERT OR REPLACE`         тот же сторож плюс `PRAGMA recursive_triggers`:
                              REPLACE в SQLite это DELETE + INSERT
  правка условий прогона      `journal_session_conditions_are_final` — все
                              восемь полей, а не только происхождение
  правка заметки о конце      `journal_session_final_note_comes_with_the_close`
                              — заметка пишется тем же действием, что
                              закрывает прогон, и другого пути к ней нет
                              ни у закрытого прогона, ни у открытого
  дозапись в закрытый прогон  `journal_*_joins_an_open_run` — законченное
                              свидетельство не дополняется задним числом
  повтор той же сделки        `journal_trade_is_written_once`: повтор
                              `write_trades` после таймаута удваивал прибыль
                              за день, не переписав ни одной строки
  ==========================  ===============================================

  ⚠️ Сторож на повторе сделки — **последний** рубеж, а не первый.
  `write_trades` узнаёт уже записанную сделку сам и пропускает её, чтобы
  не потерять соседнюю новую из той же пачки; условие у проверки и у сторожа
  общее (`_TRADE_IDENTITY`). Сторож остаётся для всех остальных путей —
  прежде всего для правки базы снаружи.

  Сверх того: прогон, который нельзя повторить, не удаляется вовсе —
  и боевой, и симуляция на боевом потоке (`journal_session_evidence_is_kept`,
  список происхождений выведен из `RunOrigin.evidence`). Время конца прогона
  пишется один раз. Сторожа **пересоздаются при каждом открытии** —
  обезвреженный снаружи сторож с тем же именем не переживает открытие.

  ⚠️ Чего это НЕ даёт. Защиты от того, у кого есть права на файл базы:
  он снимет сторожа, испортит данные и уйдёт. Возвращать данные нечем —
  от этого защищает только резервная копия папки;

* **чтение идёт по одному прогону.** Без явного `session_id`, `origin`
  или `all_runs` `decisions` и `trades` отдают последний прогон, а не всю
  базу вперемешку, и говорят про обрезку по лимиту (`JournalPage`).
  Отчёт за день, в котором боевые сделки смешаны с прогоном по истории, —
  это выбор объёма по чужому числу;

* **текст чистится от секретов на записи, а не на чтении.** Причина решения
  может прийти из отказа брокера, а в теле ответа сервера бывает токен.
  Чистка на чтении оставила бы его на диске и в резервной копии. Через чистку
  идёт **весь** текст, который слой пишет: обе таблицы журнала, прогон
  и отчёт о загрузке. Список «эти колонки чистые» не ведётся — он один раз
  уже оказался неверным сразу в семи местах.

Поток
-----
⚠️ **Соединение принадлежит потоку, который его создал.** `sqlite3.connect`
здесь без `check_same_thread=False`, и это выбор по замеру, а не недосмотр:
флаг снимает проверку принадлежности и **оставляет** гонку транзакций (голый
`BEGIN` в `_transaction`), то есть меняет понятный отказ на редкий. Сквозной
вход в базу — `market.worker`, однопоточный фасад: он создаёт `CandleStore`
внутри своего потока и наружу отдаёт ожидаемые (`await`) методы.
[Решение 0005](../.docs/decisions/0005-concurrency-model.md), раздел следствий.
"""

from __future__ import annotations

import logging
import pathlib
import re
import sqlite3
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from enum import Enum
from itertools import groupby
from types import TracebackType
from typing import Any

from market.account_trades import AccountTrade
from market.aggregate import build_bars
from market.candles import MINUTE, MSK, Candle, Timeframe, ensure_msk, floor_to_minute
from market.commands import (
    BrokerCommand,
    BrokerExecution,
    CommandAction,
    CommandSide,
    CommandStatus,
    OrderFillTimes,
    StoredCommand,
)
from market.day import (
    AttributedExecution,
    OpeningFunds,
    OrderNames,
    RobotHolding,
    TradingDay,
    day_of,
    entries_closed_date,
    execution_events,
    robot_holding,
    trade_events,
)
from market.gaps import Gap, count_missing_minutes, find_gaps
from market.journal import (
    BACKTEST_SESSIONS_KEPT,
    DecisionLevel,
    DecisionRecord,
    HaltKind,
    HaltRecord,
    JournalPage,
    JournalSession,
    JournalStats,
    PruneReport,
    RunOrigin,
    SessionRecord,
    StoredDecision,
    StoredHalt,
    StoredTrade,
    TradeRecord,
    TradeSide,
    redact,
)
from market.paper import (
    DecisionPhase,
    OrderKind,
    OrderRecord,
    PaperRows,
    PaperRun,
    PaperWritten,
    RunRowsMark,
    StoredOrder,
)
from market.paths import default_db_path, ensure_userdata_dir
from market.reports import LoadReport
from market.synthetic import (
    is_synthetic,
    refuse_synthetic_in_working_base,
)

__all__ = [
    "Source", "Coverage", "ContractRow", "WriteStats", "CandleStore", "SCHEMA_VERSION",
    "StoreRefused", "backups_of",
]

log = logging.getLogger(__name__)

#: Версия схемы. Меняется, когда меняется **смысл** записанного, а не только
#: набор колонок.
#:
#: 1 → 2 (31.08.2026). Ключ `ts` стал началом **минуты**: раньше это был момент,
#: которым свечу пометил источник, и поток брокера мог положить `10:05:07`
#: отдельной строкой рядом с биржевой `10:05:00`. Такая база при чтении даёт
#: две записи на одну минуту, и `bars()` бросает `ValueError` на весь запрос —
#: график пуст, источник свечей падает. Миграция `_migrate_minute_keys`
#: приводит ключи к минуте по тому же правилу источника правды.
#: Тогда же заведена колонка `data_load.collapsed`.
#:
#: 2 → 3 (03.09.2026). В базе поселились журнал сделок и журнал решений
#: (`journal_session`, `journal_trade`, `journal_decision`) вместе со сторожами,
#: запрещающими переписывать строку задним числом и удалять боевой прогон.
#: Данные схемы 2 миграция не трогает: свечей это не касается, и переносить
#: нечего — журналов до неё не существовало вовсе.
#:
#: 3 → 4 (03.09.2026). У прогона появилась **вторая** заметка: `note` —
#: условие открытия, `finish_note` — чем прогон кончился. Раньше вторая
#: писалась поверх первой, и условие открытия исчезало. Тогда же `CHECK`
#: на происхождение перестал быть написанным вручную списком и выводится
#: из `RunOrigin`; на базах схемы 3 он поправим только пересборкой таблицы,
#: и `_rebuild_journal_session` её делает.
#:
#: 4 → 5 (05.09.2026). У колонки `volume` появился **смысл**: контракты,
#: у любого источника. До этой версии догрузка у брокера писала туда оборот
#: в рублях как пришёл (`D-013`), то есть в одной колонке лежали величины,
#: различающиеся впятеро больше, чем на пять порядков — 2,199 × 10⁵ по замеру
#: на базе владельца счёта. Пересчитать записанное миграция не может: делить
#: надо на цену **и** на множитель «рублей за пункт», а множитель живёт
#: на бирже, и ходить в сеть при открытии базы нельзя. Поэтому строки
#: догрузки снимаются (`_drop_provisional_minutes`) — они по построению
#: временные, ранг 0, и следующий заход кладёт их заново уже в контрактах.
#:
#: 5 → 6 (07.09.2026). В базе поселилась **остановка робота** (`robot_halt`):
#: до этой версии она жила в памяти порта и стиралась перезапуском программы
#: (`D-043`). Переносить нечего — таблицы не существовало вовсе, и
#: `CREATE TABLE IF NOT EXISTS` заводит её на базе любой прежней схемы.
#:
#: ⚠️ Версия всё равно поднята, и не ради колонок. Сборка со схемой 5 открыла
#: бы базу со стоящей остановкой и **не увидела** бы её: таблицу она
#: не читает, робот пошёл бы торговать. Поднятая версия превращает это
#: в честный отказ при открытии вместо тихого обхода предохранителя.
#:
#: 6 → 7 (27.09.2026). В базе поселились **контракты с периодами жизни**
#: (`contract`): какой фьючерс на каком отрезке времени был ближним,
#: по рубежу решения 0049 (`market.contracts`, решение 0061). Переносить
#: нечего — таблицы не было, `CREATE TABLE IF NOT EXISTS` заводит её сама.
#:
#: ⚠️ Версия поднята по той же причине, что и в 5 → 6. Сборка со схемой 6
#: не знает таблицы и продолжала бы торговать тикером из настроек после
#: того, как база уже знает, что контракт закрыт. Отказ при открытии
#: честнее, чем торговля истёкшим кодом.
#:
#: 7 без подъёма (11.10.2026). В базе поселились строки прогона симуляции:
#: заявки (`journal_order`) и отметка «строки записаны» (`journal_run_rows`,
#: `market.paper`). `CREATE TABLE IF NOT EXISTS` заводит их на базе любой
#: схемы. Версия **не** поднята, и это вывод из правила выше, а не забывчивость:
#: смысл прежних строк не меняется, а сборка 0.2.4 на такой базе не теряет
#: ни предохранителя, ни строки — новых таблиц она просто не читает. Поднятая
#: версия отняла бы откат на 0.2.4 без копии `userdata/`, ничего не защитив.
#: Фаза заявки (`journal_order.phase`, 12.10.2026) — тоже без подъёма:
#: таблица не выпускалась, колонку дописывает открытие (`_add_late_columns`).
#:
#: 7 без подъёма (27.10.2026). В базе поселился журнал команд брокеру
#: и таблица исполнений (`broker_command`, `broker_execution`,
#: `market.commands`). Вывод тот же, что 11.10.2026: смысл прежних строк
#: не меняется, а сборка 0.2.5 на такой базе не теряет ни предохранителя,
#: ни строки — настоящих заявок она не подаёт, журнал команд ей не нужен,
#: а его сторожа она не трогает (`_install_guards` пересоздаёт только своих).
#: ⚠️ Вопрос встанет снова, когда журнал начнёт **держать** поведение
#: (шаг 2 Э4: запрет пересборки «факта» при незакрытой команде, сверка
#: при старте): тогда откат на сборку, которая подаёт заявки и журнала
#: не читает, станет обходом предохранителя — ровно случай 5 → 6.
#:
#: 7 без подъёма (28.10.2026, Э4 шаг 2, `D-176`). У команды появился счёт
#: (`broker_command.account`), в базе поселился счёт на утро
#: (`account_opening`, `market.day`). Вопрос выше встал и решён так же:
#: **сборки, которая подаёт заявки и журнала не читает, не существует.**
#: 0.2.5 заявок не подаёт вовсе (пишущий путь появился после неё, шаг 1),
#: сборка шага 1 — тоже (путь ничем не вызывается). Откат на любую из них
#: оставляет робота без боевого режима, а не боевой режим без журнала;
#: позиция у брокера на это время остаётся без присмотра — как при
#: закрытой программе (0066, Р10), не хуже. Поднятая версия отняла бы
#: откат на 0.2.5 без копии `userdata/`, ничего не защитив. Цена принята:
#: 0.2.5 таблиц шага 2 не знает и не трогает (`_install_guards` пересоздаёт
#: только своих), а вернувшись, эта сборка застаёт их как оставила.
#:
#: Колонка дописывается открытием по наличию (`_add_late_columns`), а не
#: цепочкой версий: `CREATE TABLE IF NOT EXISTS` таблицу шага 1 не трогает,
#: и без этого правка `_BROKER_TABLES` молча не доехала бы до базы владельца.
#: Прежнее тело сторожа `broker_command_terms_are_final` — в `_SUPERSEDED_GUARDS`.
#: ⚠️ Следующая сборка, которая сама подаёт заявки, обязана задать этот
#: вопрос заново: откат **на неё** с базы, где журнал держит больше, чем
#: она читает, — уже случай 5 → 6.
#:
#: 7 без подъёма (25.12.2026, F-004, решение 0076). В базе поселились сделки
#: счёта у брокера (`account_trade`, `market.account_trades`). Вывод тот же,
#: что 11.10.2026: таблица новая, смысл прежних строк не меняется, а сборка
#: 0.3.x на такой базе не теряет ни предохранителя, ни строки — сделок счёта
#: она не читает вовсе, итог и первый убыток дня считает по `broker_execution`,
#: куда эти строки не пишутся (0072). Поднятая версия отняла бы откат
#: на 0.3.x, ничего не защитив.
#:
#: 7 без подъёма (26.12.2026, F-004). У сделки счёта — ГО на момент сделки
#: (`_LATE_COLUMNS`). Вывод тот же: 0.3.x этой таблицы не знает и ничего
#: не теряет. Копия базы всё равно снимается — перед `ADD COLUMN`
#: к выпущенной таблице (`_guard_the_upgrade`). В базе владельца от сборки
#: того же дня остались колонка `account_trade.contract_amount` и таблица
#: `order_commission`: программа их не читает и не пишет, база с ними
#: открывается без копии (`_guard_the_upgrade` смотрит только недостающее).
#:
#: ⚠️ **Перед любым подъёмом рядом с базой ложится её копия** (решение 0076
#: п. 6, `CandleStore._copy_before_upgrade`): замена файлов программы новой
#: версией не должна стоить журналов, если миграция пошла не так.
SCHEMA_VERSION = 7

#: Начиная с этой версии ключ `ts` — гарантированно начало минуты. База
#: младше её проходит `_migrate_minute_keys`; база от неё и старше — нет,
#: и это не оптимизация: полный перебор `minute_candle` при каждом открытии
#: базы стоил бы прохода по всем свечам ради заведомо пустого результата.
_SCHEMA_WITH_MINUTE_KEYS = 2

#: Начиная с этой версии у прогона две заметки, а `CHECK` на происхождение
#: выведен из `RunOrigin`. База младше проходит `_rebuild_journal_session`:
#: `CREATE TABLE IF NOT EXISTS` существующую таблицу не трогает, и ни новая
#: колонка, ни исправленный `CHECK` до неё сами не доедут.
_SCHEMA_WITH_TWO_NOTES = 4

#: Начиная с этой версии в `volume` у всех источников контракты. База младше
#: проходит `_drop_provisional_minutes`: в ней могли остаться минуты догрузки
#: с оборотом в рублях, и отличить их от честных контрактов внутри строки
#: нечем — только по источнику.
_SCHEMA_WITH_CONTRACT_VOLUME = 5

#: Таблицы журнала. Пересборка прогонов (`_rebuild_journal_session`) обязана
#: вернуть каждую строку каждой из них — это и проверяется счётом до и после.
_JOURNAL_TABLES: tuple[str, ...] = (
    "journal_session", "journal_decision", "journal_trade",
    "journal_order", "journal_run_rows",
    "broker_command", "broker_execution",
)

#: Счётчик номеров прогонов в снимке журнала (`_journal_snapshot`): строка
#: `sqlite_sequence` таблицы прогонов. Пересборка обязана вернуть и его —
#: иначе номер удалённого прогона выдаётся заново (`_carry_the_run_counter`).
_RUN_COUNTER = "sqlite_sequence.journal_session"

_MINUTE = timedelta(minutes=1)


class Source(str, Enum):
    """Откуда пришла свеча. Ранг задаёт правило разрешения конфликта.

    Разбор каждого ранга — в шапке модуля. Здесь важно одно: значение члена
    попадает в колонку `source` как есть, и `CHECK` на неё в схеме нет, —
    поэтому новый источник не требует переезда базы, а старая база с новым
    кодом читается без единой правки.
    """

    ISS = "iss"
    BROKER = "broker"
    BROKER_HISTORY = "broker_history"
    STITCHED = "stitched"

    @property
    def rank(self) -> int:
        return _RANKS[self]


#: Ранги перечислены **таблицей на все члены** и сверяются с ней тестом:
#: источник, забытый здесь, падал бы `KeyError` не при добавлении, а при первой
#: записи из него — то есть в бою.
_RANKS: dict[Source, int] = {
    Source.ISS: 2,
    Source.BROKER: 1,
    Source.BROKER_HISTORY: 0,
    # Ряд, собранный нами из ближних контрактов (`market.chain`). Ранг выше
    # биржи не ради старшинства: под синтетическим кодом (`@…`) у биржи нет
    # и не может быть ни одной свечи, конфликтовать не с чем. Ранг назван
    # отдельным, чтобы собранная минутка **не** выглядела в базе биржевой:
    # различить их иначе нечем, а это разные вещи по происхождению.
    Source.STITCHED: 3,
}


@dataclass(frozen=True, slots=True)
class Coverage:
    """Что по инструменту уже есть в базе."""

    symbol: str
    first: datetime | None
    last: datetime | None
    count: int

    @property
    def empty(self) -> bool:
        return self.count == 0


@dataclass(frozen=True, slots=True)
class ContractRow:
    """Строка таблицы `contract`: контракт и период, когда он был ближним.

    Обе границы периода включительно, календарные дни МСК. `None` в границе —
    «не установлена», а не «бесконечность»; смысл пустот — в тексте схемы.
    """

    symbol: str
    last_trade_day: date | None = None
    active_from: date | None = None
    active_to: date | None = None
    checked_at: datetime | None = None

    @property
    def archived(self) -> bool:
        """Период закрыт. Выводится из конца периода, а не хранится отдельно."""
        return self.active_to is not None

    @property
    def current(self) -> bool:
        """Контракт ближний сейчас: начало установлено, конца нет."""
        return self.active_from is not None and self.active_to is None


@dataclass(frozen=True, slots=True)
class WriteStats:
    """Итог одной записи пачки минуток."""

    inserted: int = 0
    updated: int = 0
    kept: int = 0
    #: Сколько свечей пачки схлопнулось в уже занятую минуту. Ноль — норма;
    #: другое число означает, что источник прислал одну минуту несколько раз
    #: (например, поток брокера с секундами: `10:05:00` и `10:05:07`).
    #: В базу они лягут одной строкой — **побеждает последняя в пачке**, —
    #: и это верно ровно до тех пор, пока источник шлёт снимки минуты
    #: нарастающим итогом. Число обязано быть видно вызывающему: схлопнутая
    #: молча пачка выглядит как нормальная запись, а объём в базе при этом
    #: не сумма, а последнее значение (см. `put_minutes`).
    collapsed: int = 0

    @property
    def written(self) -> int:
        return self.inserted + self.updated


def _sql_values(values: Iterable[str]) -> str:
    """Значения перечисления списком для SQL: `'live', 'paper', 'backtest'`.

    Кавычки одинарные — других строковых в SQLite нет. Экранирование здесь
    не нужно и намеренно не делается: на вход идут **только** значения наших
    же перечислений, а не чужой текст. Значение с кавычкой внутри сломает
    схему на первом открытии базы, то есть будет замечено сразу, а не станет
    щелью в чужих руках.
    """
    return ", ".join(f"'{value}'" for value in values)


#: Допустимые значения трёх колонок журнала — **выводятся** из перечислений,
#: а не переписаны в SQL строкой. Причина та же, что у `_EVIDENCE_ORIGINS`
#: ниже: четвёртое происхождение, пятый уровень или третья сторона попадут
#: в `CHECK` сами. Написанный руками список молча остался бы прежним, и база
#: начала бы отвергать значение, которое код считает законным.
_ORIGIN_VALUES: tuple[str, ...] = tuple(origin.value for origin in RunOrigin)
_LEVEL_VALUES: tuple[str, ...] = tuple(level.value for level in DecisionLevel)
_SIDE_VALUES: tuple[str, ...] = tuple(side.value for side in TradeSide)
_HALT_KIND_VALUES: tuple[str, ...] = tuple(kind.value for kind in HaltKind)
_ORDER_KIND_VALUES: tuple[str, ...] = tuple(kind.value for kind in OrderKind)
_DECISION_PHASE_VALUES: tuple[str, ...] = tuple(phase.value for phase in DecisionPhase)

#: Колонка фазы заявки — **одним** определением на два места: `_SCHEMA`
#: создаёт с ней новую таблицу, `_add_late_columns` дописывает её в таблицу,
#: заведённую отладочной сборкой без фазы. Два текста разошлись бы молча:
#: у новой базы `CHECK` один, у дописанной — другой, и отказ записи
#: зависел бы от того, какой сборкой база создана.
#:
#: Умолчание — пересчёт, безопасная сторона: строка прежней сборки
#: не знает, вживую ли решена, и в «как было» не попадает.
#:
#: ⚠️ `CHECK` дописанной колонки после не правится ничем, кроме пересборки
#: таблицы: четвёртая фаза, заведённая в `DecisionPhase`, на такой базе
#: будет отвергнута при записи — громко, а не молча.
_ORDER_PHASE_COLUMN = (
    f"phase TEXT NOT NULL DEFAULT '{DecisionPhase.RECOUNT.value}' "
    f"CHECK (phase IN ({_sql_values(_DECISION_PHASE_VALUES)}))"
)

#: Таблица прогонов — **одним** определением на два места: `_SCHEMA` создаёт её
#: на новой базе, `_rebuild_journal_session` пересобирает по нему же старую.
#: Два текста одной таблицы разошлись бы молча, и разошлись бы именно там,
#: где расхождение не видно, — в `CHECK`.
_SESSION_TABLE = """
CREATE TABLE IF NOT EXISTS {name} (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    origin      TEXT    NOT NULL CHECK (origin IN ({origins})),
    started_at  INTEGER NOT NULL,
    finished_at INTEGER,
    symbol      TEXT    NOT NULL DEFAULT '',
    timeframe   TEXT    NOT NULL DEFAULT '',
    strategy    TEXT    NOT NULL DEFAULT '',
    settings    TEXT    NOT NULL DEFAULT '',
    app_version TEXT    NOT NULL DEFAULT '',
    note        TEXT    NOT NULL DEFAULT '',
    finish_note TEXT    NOT NULL DEFAULT ''
)"""

#: Колонки прогона — **один** список на всё, что их перечисляет: чтение
#: (`_SESSION_SELECT` и `_session_of`), заморозка (`_FROZEN_SESSION_COLUMNS`)
#: и запись (`open_journal_session`). Порядок — тот же, что в `_SESSION_TABLE`
#: выше, и это сверяется тестом по `PRAGMA table_info`.
#:
#: ⚠️ Списков было шесть, и стерёг их комментарий. Цена расхождения названа
#: там же: у колонок прогона одинаковые типы, поэтому перепутанные местами
#: `note` и `finish_note` не уронили бы ничего, кроме смысла, — прогон
#: прочитался бы с заметкой о конце вместо условия открытия, и заметил бы
#: это человек, а не программа.
_SESSION_COLUMNS: tuple[str, ...] = (
    "id", "origin", "started_at", "finished_at", "symbol", "timeframe",
    "strategy", "settings", "app_version", "note", "finish_note",
)

#: Текстовые колонки прогона: те, что приходят снаружи и идут через чистку
#: от секретов. Порядок здесь — порядок полей `SessionRecord`, и имена
#: совпадают с ними намеренно: `open_journal_session` берёт значения
#: по имени, а не по счёту.
_SESSION_TEXT_COLUMNS: tuple[str, ...] = (
    "symbol", "timeframe", "strategy", "settings", "app_version", "note",
)

#: Колонки прогона, которые пишутся при **закрытии**, и только там. Всё
#: остальное, кроме номера, — условия прогона и заморожено (см.
#: `_FROZEN_SESSION_COLUMNS` ниже, он выводится вычитанием).
_CLOSING_SESSION_COLUMNS: tuple[str, ...] = ("finished_at", "finish_note")

#: Колонки прогона, существовавшие в схеме 3. По ним идёт перенос при
#: пересборке таблицы: `finish_note` у старых прогонов взять неоткуда,
#: и она остаётся пустой — прогон закрыли молча, так и записано.
#:
#: ⚠️ Этот список **не выводится** из `_SESSION_COLUMNS` и не должен: он
#: описывает чужую, уже неизменяемую схему. Выведенный, он поехал бы вслед
#: за кодом, и перенос со схемы 3 начал бы читать колонку, которой в базе
#: схемы 3 нет, — то есть миграция сломалась бы на настоящей старой базе,
#: а тесты остались бы зелёными.
_SESSION_COLUMNS_BEFORE_TWO_NOTES: tuple[str, ...] = (
    "id", "origin", "started_at", "finished_at", "symbol", "timeframe",
    "strategy", "settings", "app_version", "note",
)

#: Естественный ключ сделки: одна сделка — одна строка в прогоне. Список
#: один на три места, и они обязаны совпадать: индекс `journal_trade_identity`,
#: сторож `journal_trade_is_written_once` и проверка перед вставкой
#: в `write_trades`. Разойдясь, проверка и сторож дали бы худшее из двух —
#: проверка пропустила бы запись, а сторож отверг бы её вместе со всей пачкой.
#:
#: Почему ключ именно такой, а не по именам заявок — см. комментарий
#: у сторожа.
_TRADE_IDENTITY: tuple[str, ...] = (
    "session_id", "symbol", "side", "entry_ts", "exit_ts",
)

#: «Та же сделка» глазами сторожа: лежащая строка против вставляемой.
_TRADE_IDENTITY_MATCH = "\n              AND ".join(
    f"{name} = new.{name}" for name in _TRADE_IDENTITY
)
#: «Та же сделка» глазами `write_trades`: лежащая строка против поданных
#: значений. Значения подставляются **в том же порядке**, потому что берутся
#: из того же списка (`_trade_values`).
_TRADE_IDENTITY_WHERE = " AND ".join(f"{name} = ?" for name in _TRADE_IDENTITY)

#: Колонки заявки прогона — в порядке записи и чтения (`_order_of`). Имена
#: совпадают с полями `market.paper.OrderRecord`: запись берёт значения
#: по имени, а не по счёту.
_ORDER_COLUMNS: tuple[str, ...] = (
    "order_id", "at", "kind", "action", "side", "volume", "reason",
    "exit_reason", "target_id", "close_price", "average", "level", "limit_price",
    "phase",
)

#: Текстовые колонки заявки — те, что идут через чистку от секретов (0011 п. 9).
#: Полноту списка сверяет тест с `PRAGMA table_info(journal_order)`:
#: текстовая колонка, не попавшая сюда, легла бы на диск нечищеной.
_ORDER_TEXT_COLUMNS: tuple[str, ...] = (
    "order_id", "action", "reason", "exit_reason", "target_id",
)

#: Текстовые колонки заявки под `CHECK` из наших перечислений. Чужого текста
#: в них не бывает — база отвергнет любое значение вне списка.
_ORDER_CHECKED_COLUMNS: tuple[str, ...] = ("kind", "side", "phase")

#: Необязательные числа заявки: `None` — числа у заявки нет, а не ноль.
_ORDER_NUMBERS: tuple[str, ...] = ("close_price", "average", "level", "limit_price")

#: Колонки команды брокеру — в порядке записи и чтения (`_command_of`).
_COMMAND_COLUMNS: tuple[str, ...] = (
    "session_id", "client_order_id", "action", "order_id", "symbol", "side",
    "volume", "price", "target_client_order_id", "at", "status", "status_at", "reason",
    "account",
)

#: Что у команды меняется после записи: статус, его время и его причина.
#: Всё остальное — условия команды и заморожено сторожем
#: `broker_command_terms_are_final`; список замороженных **выводится**
#: вычитанием, как у прогона (`_FROZEN_SESSION_COLUMNS`).
_COMMAND_STATUS_COLUMNS: tuple[str, ...] = ("status", "status_at", "reason")

_FROZEN_COMMAND_COLUMNS: tuple[str, ...] = ("id",) + tuple(
    name for name in _COMMAND_COLUMNS if name not in _COMMAND_STATUS_COLUMNS
)

#: Текст команды, идущий через чистку (`_clean`). Ключи UUID сюда не входят
#: намеренно: они **проверяются** форматом (`market.commands`), а не чистятся —
#: чистка, изменившая ключ, развела бы строку и заявку у брокера. Полноту
#: списка сверяет тест с `PRAGMA table_info(broker_command)`.
_COMMAND_TEXT_COLUMNS: tuple[str, ...] = ("order_id", "symbol", "reason", "account")
_COMMAND_KEY_COLUMNS: tuple[str, ...] = ("client_order_id", "target_client_order_id")
_COMMAND_CHECKED_COLUMNS: tuple[str, ...] = ("action", "side", "status")

#: Колонки исполнения — в порядке записи и чтения. Весь текст здесь чужой
#: (ключи брокера) и идёт через чистку.
_EXECUTION_COLUMNS: tuple[str, ...] = (
    "execution_id", "client_order_id", "volume", "price", "at", "commission",
)
_EXECUTION_TEXT_COLUMNS: tuple[str, ...] = ("execution_id", "client_order_id")

_COMMAND_ACTION_VALUES: tuple[str, ...] = tuple(action.value for action in CommandAction)
_COMMAND_SIDE_VALUES: tuple[str, ...] = tuple(side.value for side in CommandSide)
#: Закрытые статусы — **выводятся** из `CommandStatus.closed`: выбор
#: незакрытых и сторож закрытой команды держат одно правило.
_CLOSED_STATUS_VALUES: tuple[str, ...] = tuple(
    status.value for status in CommandStatus if status.closed
)

#: Журнал команд брокеру и исполнения (`market.commands`). Отдельной
#: константой, а не только внутри `_SCHEMA`: тест пересборки прогонов
#: ставит эти таблицы в базу прежней схемы тем же текстом.
#:
#: ⚠️ **Внешнего ключа на прогон нет, и это выбор, а не упущение.** Строка
#: команды обязана пережить прогон, а у внешнего ключа три поведения, и все
#: три хуже номера: `CASCADE` уносит команду вместе с прогоном — живая заявка
#: у брокера становится чужой; `SET NULL` теряет, кто её подал; запрет
#: удаления (`NO ACTION`) делает одну строку команды на прогоне по истории
#: причиной отказа чистки, а чистка идёт внутри открытия каждого прогона
#: (`open_journal_session`) — программа перестала бы открывать прогоны.
#: Номер прогона после его удаления остаётся однозначным: `AUTOINCREMENT`
#: номера не повторяет, и пересборка переносит счётчик
#: (`_carry_the_run_counter`). Что прогон существует при записи, проверяет
#: `record_broker_command`.
#:
#: Ключ команды — `UNIQUE` в самой таблице. Оговорка у `journal_trade_identity`
#: («уникальный индекс на базе с дублем не открывается») здесь не действует:
#: таблица новая, дублей в ней быть не может.
#:
#: Колонка счёта стоит **последней** и одним определением на два места
#: (`_COMMAND_ACCOUNT_COLUMN`): новая база заводит её здесь, база шага 1 —
#: `_add_late_columns`, и порядок колонок у обеих один. `CHECK` на непустоту
#: нет намеренно: `ADD COLUMN` сверяет его с лежащими строками, и база шага 1
#: со строками без счёта не открылась бы. Непустоту держит `BrokerCommand`
#: на записи и на чтении — строка без счёта роняет чтение, а не уходит
#: в сверку чужим счётом.
_COMMAND_ACCOUNT_COLUMN = "account TEXT NOT NULL DEFAULT ''"

_BROKER_TABLES = """
CREATE TABLE IF NOT EXISTS broker_command (
    id                     INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id             INTEGER NOT NULL,
    client_order_id        TEXT    NOT NULL UNIQUE,
    action                 TEXT    NOT NULL CHECK (action IN ({actions})),
    order_id               TEXT    NOT NULL,
    symbol                 TEXT    NOT NULL,
    side                   TEXT    CHECK (side IN ({sides})),
    volume                 INTEGER CHECK (volume >= 1),
    price                  REAL,
    target_client_order_id TEXT,
    at                     INTEGER NOT NULL,
    status                 TEXT    NOT NULL,
    status_at              INTEGER NOT NULL,
    reason                 TEXT    NOT NULL DEFAULT '',
    {account},
    CHECK (
        (action = '{create}' AND side IS NOT NULL AND volume IS NOT NULL
         AND target_client_order_id IS NULL)
        OR (action = '{cancel}' AND target_client_order_id IS NOT NULL
            AND side IS NULL AND volume IS NULL AND price IS NULL)
    )
);

CREATE TABLE IF NOT EXISTS broker_execution (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    execution_id    TEXT    NOT NULL UNIQUE,
    client_order_id TEXT    NOT NULL,
    volume          INTEGER NOT NULL CHECK (volume >= 1),
    price           REAL    NOT NULL,
    at              INTEGER NOT NULL,
    commission      REAL
);

CREATE INDEX IF NOT EXISTS broker_execution_of_order
    ON broker_execution (client_order_id, id);

-- Счёт на утро: первый снимок счёта календарной даты МСК (`market.day`).
-- Строка на счёт и дату, пишется один раз — следующий снимок той же даты
-- её не заменяет (`record_opening_funds`, сторожа `account_opening_*`).
-- Остальное о дне (результат, даты тейка и выхода) не хранится, а считается
-- из исполнений: разбор — в шапке `market.day`.
CREATE TABLE IF NOT EXISTS account_opening (
    account             TEXT    NOT NULL,
    day                 TEXT    NOT NULL,
    at                  INTEGER NOT NULL,
    equity              REAL    NOT NULL,
    free                REAL    NOT NULL,
    margin_per_contract REAL,
    PRIMARY KEY (account, day)
) WITHOUT ROWID;
""".format(
    actions=_sql_values(_COMMAND_ACTION_VALUES),
    sides=_sql_values(_COMMAND_SIDE_VALUES),
    create=CommandAction.CREATE.value,
    cancel=CommandAction.CANCEL.value,
    account=_COMMAND_ACCOUNT_COLUMN,
)

#: Колонки сделки счёта — в порядке записи и чтения (`AccountTrade`).
#: Текст здесь чужой — ответ брокера — и идёт через чистку (`_clean`),
#: как весь остальной текст базы. Сторона не чистится, а проверяется:
#: `CHECK` в таблице и `CommandSide` на чтении.
_ACCOUNT_TRADE_COLUMNS: tuple[str, ...] = (
    "account", "trade_num", "order_num", "ticker", "class_code",
    "side", "volume", "price", "at", "go",
)
_ACCOUNT_TRADE_TEXT_COLUMNS: tuple[str, ...] = ("account", "ticker", "class_code")

#: ГО сделки счёта на момент сделки (26.12.2026, ответ владельца счёта:
#: «цена 220 125, а платили около 22 тысяч»). Дописано к выпущенной таблице —
#: одним определением на два места (`_LATE_COLUMNS`), как счёт команды.
#: Пусто — неизвестно (`market.account_trades.AccountTrade.go`).
_TRADE_GO_COLUMN = "go REAL CHECK (go >= 0)"

#: Сделки счёта у брокера (`market.account_trades`, решение 0076): **все**,
#: робота тоже. Отделение сделок робота — при чтении, сверкой с исполнениями.
#:
#: ⚠️ Отдельная таблица, а не `broker_execution`: оттуда читают итог дня
#: и первый убыток дня (0072), и чужая сделка, легшая туда, сдвинула бы
#: деньги дня робота. Номер схемы не поднят — шапка `SCHEMA_VERSION`.
#:
#: Ключ — счёт и номер сделки биржи: повтор той же сделки второй строки
#: не даёт (`record_account_trades`, `ON CONFLICT DO NOTHING`). Время —
#: секунды эпохи, как у `broker_execution.at` (`_to_ts`).
_ACCOUNT_TRADE_TABLE = """
CREATE TABLE IF NOT EXISTS account_trade (
    account    TEXT    NOT NULL,
    trade_num  INTEGER NOT NULL,
    order_num  INTEGER,
    ticker     TEXT    NOT NULL,
    class_code TEXT,
    side       TEXT    NOT NULL CHECK (side IN ({sides})),
    volume     INTEGER NOT NULL CHECK (volume >= 1),
    price      REAL    NOT NULL,
    at         INTEGER NOT NULL,
    {go},
    PRIMARY KEY (account, trade_num)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS account_trade_by_time
    ON account_trade (account, at);
""".format(
    sides=_sql_values(_COMMAND_SIDE_VALUES),
    go=_TRADE_GO_COLUMN,
)


#: Колонки, дописанные к уже выпущенной таблице: таблица, колонка, определение.
#: Определение — то же, по которому новую таблицу заводит `_SCHEMA`, одной
#: константой на два места: два текста разошлись бы молча, и отказ записи
#: зависел бы от того, какой сборкой база создана.
#:
#: * фаза заявки (12.10.2026) — таблица заявок не выпускалась, откат на 0.2.4
#:   обязан остаться целым; строки прежней сборки получают пересчёт —
#:   безопасную сторону (`_ORDER_PHASE_COLUMN`);
#: * счёт команды (28.10.2026, `D-176`) — журнал команд шага 1 уже стоит
#:   в базе владельца; строки прежней сборки получают пустой счёт и роняют
#:   чтение (`BrokerCommand`), а не уходят в сверку чужим счётом.
#: * ГО сделки счёта (26.12.2026) — `account_trade` уже стоит в базе
#:   владельца (205 строк); строки прежней сборки получают пустое ГО.
_LATE_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("journal_order", "phase", _ORDER_PHASE_COLUMN),
    ("broker_command", "account", _COMMAND_ACCOUNT_COLUMN),
    ("account_trade", "go", _TRADE_GO_COLUMN),
)

def _session_table(name: str) -> str:
    """Текст `CREATE TABLE` прогонов под нужным именем и с текущим `CHECK`."""
    return _SESSION_TABLE.format(name=name, origins=_sql_values(_ORIGIN_VALUES))


_SCHEMA = """
CREATE TABLE IF NOT EXISTS minute_candle (
    symbol      TEXT    NOT NULL,
    ts          INTEGER NOT NULL,
    open        REAL    NOT NULL,
    high        REAL    NOT NULL,
    low         REAL    NOT NULL,
    close       REAL    NOT NULL,
    volume      REAL    NOT NULL,
    source      TEXT    NOT NULL,
    source_rank INTEGER NOT NULL,
    PRIMARY KEY (symbol, ts)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS data_day (
    symbol       TEXT    NOT NULL,
    day          TEXT    NOT NULL,
    requested_at INTEGER NOT NULL,
    candles      INTEGER NOT NULL,
    settled      INTEGER NOT NULL,
    PRIMARY KEY (symbol, day)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS data_load (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    at              INTEGER NOT NULL,
    symbol          TEXT    NOT NULL,
    source          TEXT    NOT NULL,
    requested_from  TEXT,
    requested_to    TEXT,
    fetched         INTEGER NOT NULL DEFAULT 0,
    inserted        INTEGER NOT NULL DEFAULT 0,
    updated         INTEGER NOT NULL DEFAULT 0,
    kept            INTEGER NOT NULL DEFAULT 0,
    duplicates      INTEGER NOT NULL DEFAULT 0,
    collapsed       INTEGER NOT NULL DEFAULT 0,
    missing_minutes INTEGER NOT NULL DEFAULT 0,
    gap_count       INTEGER NOT NULL DEFAULT 0,
    overnight_gaps  INTEGER NOT NULL DEFAULT 0,
    pages           INTEGER NOT NULL DEFAULT 0,
    requests        INTEGER NOT NULL DEFAULT 0,
    retries         INTEGER NOT NULL DEFAULT 0,
    first_ts        INTEGER,
    last_ts         INTEGER,
    summary         TEXT    NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS data_gap (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol       TEXT    NOT NULL,
    start_ts     INTEGER NOT NULL,
    end_ts       INTEGER NOT NULL,
    minutes      INTEGER NOT NULL,
    crosses_date INTEGER NOT NULL,
    detected_at  INTEGER NOT NULL,
    load_id      INTEGER
);

CREATE UNIQUE INDEX IF NOT EXISTS data_gap_unique
    ON data_gap (symbol, start_ts, end_ts);

{session_table};

CREATE TABLE IF NOT EXISTS journal_decision (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES journal_session (id) ON DELETE CASCADE,
    at         INTEGER NOT NULL,
    event      TEXT    NOT NULL,
    reason     TEXT    NOT NULL,
    level      TEXT    NOT NULL CHECK (level IN ({levels}))
);

CREATE INDEX IF NOT EXISTS journal_decision_of_session
    ON journal_decision (session_id, id);

CREATE TABLE IF NOT EXISTS journal_trade (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id      INTEGER NOT NULL REFERENCES journal_session (id) ON DELETE CASCADE,
    symbol          TEXT    NOT NULL,
    side            TEXT    NOT NULL CHECK (side IN ({sides})),
    volume          REAL    NOT NULL,
    entry_ts        INTEGER NOT NULL,
    entry_price     REAL    NOT NULL,
    entry_order_id  TEXT    NOT NULL DEFAULT '',
    exit_ts         INTEGER NOT NULL,
    exit_price      REAL    NOT NULL,
    exit_order_id   TEXT    NOT NULL DEFAULT '',
    exit_reason     TEXT    NOT NULL DEFAULT '',
    gross           REAL    NOT NULL,
    commission      REAL,
    net             REAL,
    ruble_per_point REAL    NOT NULL DEFAULT 1.0,
    written_at      INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS journal_trade_of_session
    ON journal_trade (session_id, id);

-- Опора сторожа, стерегущего неповторимость сделки
-- (`journal_trade_is_written_once` в `_GUARDS` ниже). Сторож спрашивает базу
-- «такая сделка уже записана?» на каждой вставке, и без индекса этот вопрос
-- читал бы все сделки прогона: на прогоне по истории 266 сделок это
-- 266 проходов вместо 266 поисков.
--
-- Индекс **не** уникальный, и это выбор. `CREATE UNIQUE INDEX` на базе,
-- где дубль уже лежит, отказывает при открытии — то есть превращает базу
-- со свечами, журналами и всей историей в нечитаемую целиком, ради правила,
-- которое касается будущих записей. Сторож же останавливает новый дубль
-- и не трогает старый.
CREATE INDEX IF NOT EXISTS journal_trade_identity
    ON journal_trade ({trade_identity});

-- Заявки прогона симуляции (`market.paper`). Строка на каждое событие заявки:
-- подачу движком и касание её уровня. Уникального ключа на имя заявки нет
-- намеренно: вооружение тейка повторяется на каждом баре под тем же именем
-- (`engine.OrderAction.ARM_TAKE_PROFIT`), и все повторы — правда.
CREATE TABLE IF NOT EXISTS journal_order (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  INTEGER NOT NULL REFERENCES journal_session (id) ON DELETE CASCADE,
    order_id    TEXT    NOT NULL,
    at          INTEGER NOT NULL,
    kind        TEXT    NOT NULL CHECK (kind IN ({order_kinds})),
    action      TEXT    NOT NULL,
    side        TEXT    NOT NULL CHECK (side IN ({sides})),
    volume      REAL    NOT NULL,
    reason      TEXT    NOT NULL DEFAULT '',
    exit_reason TEXT    NOT NULL DEFAULT '',
    target_id   TEXT    NOT NULL DEFAULT '',
    close_price REAL,
    average     REAL,
    level       REAL,
    limit_price REAL,
    {order_phase}
);

CREATE INDEX IF NOT EXISTS journal_order_of_session
    ON journal_order (session_id, id);

-- Отметка «строки прогона записаны» и границы записанного (`market.paper.
-- RunRowsMark`). Нет строки — строк прогона нет вовсе: так у прогонов,
-- сделанных до сборки, которая их пишет. Пустые границы — при сборке хода
-- движку не дали ни одного бара.
CREATE TABLE IF NOT EXISTS journal_run_rows (
    session_id INTEGER PRIMARY KEY REFERENCES journal_session (id) ON DELETE CASCADE,
    kept_since INTEGER,
    live_from  INTEGER
);

-- Остановка робота. **Строка на причину, а не строка на остановку**: причин
-- бывает несколько, они не отменяют друг друга и снимаются по одной, самой
-- ранней (`app/port.py::_Halt`, `D-086`). Склеенная в одну строку остановка
-- теряла бы всё, кроме первой причины, и теряла бы молча.
--
-- Порядок появления и порядок снятия — один и тот же, и задан он `id`.
-- Отдельной колонки под порядок нет намеренно: два способа сказать одно
-- и то же разошлись бы, а разошлись бы они в снятии не той причины.
--
-- ⚠️ Сторожа на этой таблице нет, и это не упущение. Журнал — свидетельство,
-- его строку переписывать нельзя; остановка — **текущее состояние**, её
-- строки заводятся и снимаются по делу. Запрет на `UPDATE` не охранял бы
-- ничего: то же самое делается разрешённой парой `DELETE` + `INSERT`.
--
-- Таблица не ссылается на прогон (`journal_session`) намеренно: остановка
-- переживает не только живой ход, но и сам прогон — она снимается рукой
-- человека, а не концом прогона (решение 0045).
CREATE TABLE IF NOT EXISTS robot_halt (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    kind      TEXT    NOT NULL CHECK (kind IN ({halt_kinds})),
    event     TEXT    NOT NULL DEFAULT '',
    reason    TEXT    NOT NULL,
    raised_at INTEGER NOT NULL
);

-- Одна и та же причина второй строкой не ложится. Правило то же, что
-- в памяти порта (`_Halt.add`): опрос счёта повторяет заход каждые полминуты,
-- и без этого база копила бы по сто двадцать одинаковых причин в час.
CREATE UNIQUE INDEX IF NOT EXISTS robot_halt_reason_is_one
    ON robot_halt (reason);

-- Контракты и периоды их ближней жизни (решение 0061, `market.contracts`).
-- Даты — строкой ISO, как в `data_day`: это календарные дни МСК, не моменты.
--
-- `active_from` пуст — начало не установлено: первый контракт цепочки
-- (его датировал бы предыдущий, которого в базе нет) либо следующий,
-- ещё не обогнавший ближний. `active_to` пуст — период не закрыт.
-- Действующий — ровно тот, у кого начало есть, а конца нет.
--
-- `archived` повторяет «конец есть» намеренно — так просил владелец счёта,
-- и `CHECK` не даёт двум способам сказать одно и то же разойтись.
-- Строки не удаляются: архивный контракт — это история, а не мусор.
CREATE TABLE IF NOT EXISTS contract (
    symbol         TEXT    NOT NULL PRIMARY KEY,
    last_trade_day TEXT,
    active_from    TEXT,
    active_to      TEXT,
    archived       INTEGER NOT NULL
        CHECK (archived = (active_to IS NOT NULL)),
    checked_at     INTEGER NOT NULL,
    CHECK (active_to IS NULL OR active_from IS NULL OR active_from <= active_to)
) WITHOUT ROWID;

{broker_tables}

{account_trade_table}

-- Сторожа журнала вынесены в `_GUARDS` (ниже по файлу) и **пересоздаются
-- при каждом открытии базы**: тело сторожа принадлежит коду, а не файлу.
-- `CREATE TRIGGER IF NOT EXISTS` здесь стоял бы напрасно — обезвреженный
-- сторож с тем же именем пережил бы открытие, и это проверено пробой.
""".format(
    session_table=_session_table("journal_session"),
    levels=_sql_values(_LEVEL_VALUES),
    sides=_sql_values(_SIDE_VALUES),
    halt_kinds=_sql_values(_HALT_KIND_VALUES),
    order_kinds=_sql_values(_ORDER_KIND_VALUES),
    order_phase=_ORDER_PHASE_COLUMN,
    trade_identity=", ".join(_TRADE_IDENTITY),
    broker_tables=_BROKER_TABLES,
    account_trade_table=_ACCOUNT_TRADE_TABLE,
)


#: Поля прогона, которые не меняются после его открытия. **Выводятся
#: вычитанием**, а не перечисляются: всё, кроме номера и двух колонок
#: закрытия, — условие прогона. Двенадцатая колонка, заведённая завтра,
#: окажется замороженной сама, и это верное умолчание: незамеченная щель
#: в охране дороже лишнего отказа на правке.
#:
#: ⚠️ `note` попал сюда не сразу. Он был единственным правимым текстом
#: прогона: `finish_journal_session(note=…)` писал `SET note = ?` поверх
#: заметки, с которой прогон открыли. Прогон, открытый с «автозапуск,
#: догрузка 3 дня», после Ctrl+C нёс «закрыто по Ctrl+C» — условие открытия
#: исчезало, и восстановить его было нечем: строки журнала неизменяемы,
#: а заметка одна.
#:
#: ⚠️ Заметок стало две, и правимой не осталось ни одной — но это стало
#: правдой только после правки 03.09.2026. До неё `finish_note`
#: у **открытого** прогона правился обычным `UPDATE` сколько угодно раз;
#: см. сторожа `journal_session_final_note_comes_with_the_close`.
_FROZEN_SESSION_COLUMNS: tuple[str, ...] = tuple(
    name
    for name in _SESSION_COLUMNS
    if name != "id" and name not in _CLOSING_SESSION_COLUMNS
)

# Два списка происхождений — две половины одного правила, и оба **выводятся**
# из `RunOrigin.evidence`, а не переписаны сюда строками. Иначе четвёртое
# происхождение однажды заведут, а сюда добавить забудут — и оно окажется
# либо без сторожа, либо без чистки, в зависимости от того, куда не дописали.
#
# Что нельзя повторить — то не удаляется (сторож в базе, ниже).
_EVIDENCE_ORIGINS: tuple[str, ...] = tuple(
    origin.value for origin in RunOrigin if origin.evidence
)
# Что можно повторить командой — то чистка вправе трогать.
_PRUNABLE_ORIGINS: tuple[str, ...] = tuple(
    origin.value for origin in RunOrigin if not origin.evidence
)

#: Три сторожа на каждую таблицу строк прогона — **одной таблицей**, а не
#: двенадцатью телами руками (правило 9). Формы у них общие, различаются они
#: только именем таблицы и словами отказа; четвёртая таблица строк получает
#: всех трёх сторожей одной строкой в `_ROW_TABLES`, а забыть одного из трёх
#: нельзя по построению.
#:
#: ⚠️ Тела двух прежних таблиц (решения и сделки) обязаны совпасть с теми,
#: что уже лежат в базах владельца, — иначе каждое открытие объявило бы их
#: подменёнными снаружи (`replaced_guards`). Совпадение стережёт тест на базе
#: прежней сборки: открытие обязано пройти с пустым `replaced_guards`.
#:
#: **Строка не переписывается задним числом.** Никакая: правило не знает
#: происхождения, потому что переписанная строка прогона по истории — это
#: тоже неправда, просто дешевле.
_APPEND_ONLY = """
        CREATE TRIGGER {table}_is_append_only
        BEFORE UPDATE ON {table}
        BEGIN
            SELECT RAISE(
                ABORT,
                '{rewrite} переписать нельзя: журнал — свидетельство'
            );
        END
    """

#: **Строка живёт ровно столько, сколько её прогон.** Условие `WHEN EXISTS`
#: разделяет два удаления, которые для SQLite выглядят одинаково: прямое
#: `DELETE` (прогон на месте — отказ) и каскад от удаления прогона (прогона
#: уже нет — пропускаем). Проверено пробой: каскад проходит, прямое удаление
#: и REPLACE — нет.
_DIES_WITH_ITS_RUN = """
        CREATE TRIGGER {table}_dies_with_its_run
        BEFORE DELETE ON {table}
        WHEN EXISTS (SELECT 1 FROM journal_session WHERE id = old.session_id)
        BEGIN
            SELECT RAISE(
                ABORT,
                '{delete} удалить нельзя: она живёт, пока жив её прогон'
            );
        END
    """

#: **Дозапись идёт только в открытый прогон.** Закрытый — законченное
#: свидетельство: строка, приписанная к нему задним числом, ничем
#: не отличается от переписанной, только следов от неё ещё меньше.
#:
#: ⚠️ Чего сторож не делает: он не отличает нашу запись от чужой, пока
#: прогон открыт. Открытый прогон обязан принимать строки — в этом его
#: работа, и правило «дописывать может только движок» на уровне базы
#: не выражается вовсе.
#:
#: Прогона с таким номером может не быть вовсе: тогда подзапрос даёт NULL,
#: условие ложно, и вставку отвергает внешний ключ — с ошибкой про него,
#: а не про закрытый прогон.
_JOINS_AN_OPEN_RUN = """
        CREATE TRIGGER {table}_joins_an_open_run
        BEFORE INSERT ON {table}
        WHEN (
            SELECT finished_at FROM journal_session WHERE id = new.session_id
        ) IS NOT NULL
        BEGIN
            SELECT RAISE(
                ABORT,
                'прогон закрыт: {join} в него больше не дописать'
            );
        END
    """


@dataclass(frozen=True, slots=True)
class _RowTable:
    """Таблица строк прогона и как назвать её строку в трёх отказах сторожей.

    Слов три, а не одно, потому что так уже стоит в базах владельца:
    у сделки отказ на правку — «строку журнала сделок», на удаление —
    «сделку из журнала», на дозапись — «сделку». Свести их к одному слову
    значило бы поменять тело сторожа, а смена тела без записи в
    `_SUPERSEDED_GUARDS` читается при открытии как подмена снаружи.
    """

    table: str
    rewrite: str
    delete: str
    join: str


_ROW_TABLES: tuple[_RowTable, ...] = (
    _RowTable(
        "journal_decision",
        rewrite="строку журнала решений",
        delete="строку журнала решений",
        join="строку журнала решений",
    ),
    _RowTable(
        "journal_trade",
        rewrite="строку журнала сделок",
        delete="сделку из журнала",
        join="сделку",
    ),
    _RowTable(
        "journal_order",
        rewrite="заявку прогона",
        delete="заявку прогона",
        join="заявку",
    ),
    _RowTable(
        "journal_run_rows",
        rewrite="отметку о строках прогона",
        delete="отметку о строках прогона",
        join="отметку о строках",
    ),
)


def _row_guards() -> dict[str, str]:
    """Три сторожа на каждую таблицу строк: имя → тело."""
    found: dict[str, str] = {}
    for row in _ROW_TABLES:
        for body in (_APPEND_ONLY, _DIES_WITH_ITS_RUN, _JOINS_AN_OPEN_RUN):
            text = body.format(
                table=row.table, rewrite=row.rewrite, delete=row.delete, join=row.join
            )
            found[text.split()[2]] = text
    return found


#: Сторожа журнала: имя → тело. Пересоздаются при **каждом** открытии базы
#: (`_install_guards`), поэтому тело всегда то, которое написано здесь.
#:
#: ⚠️ Что эти сторожа делают и чего они не делают.
#:
#: **Делают.** Останавливают правку журнала изнутри программы и снаружи —
#: из `sqlite3`, из просмотрщика баз, из чужого скрипта, — пока сторож на
#: месте. Ловят и `INSERT OR REPLACE`, который в SQLite есть DELETE + INSERT
#: (для этого включён `PRAGMA recursive_triggers`, см. `CandleStore.__init__`).
#:
#: **Не делают.** Не защищают от того, у кого есть права на сам файл: сторожа
#: можно снять `DROP TRIGGER`, испортить данные и уйти. Пересоздание при
#: открытии вернёт сторожа, но не данные. Это защита от нашей же ошибки
#: и от неосторожной правки руками, а не от злоумышленника с доступом к диску;
#: от него защищает резервная копия папки, а не база.
_GUARDS: dict[str, str] = {
    # Правка, удаление и дозапись строк прогона — таблицей выше.
    **_row_guards(),
    # Условия прогона задаются при открытии и дальше не меняются. Иначе отчёт
    # о боевом дне можно было бы задним числом объявить прогоном по истории,
    # переписать инструмент или подменить снимок настроек.
    "journal_session_conditions_are_final": """
        CREATE TRIGGER journal_session_conditions_are_final
        BEFORE UPDATE OF {frozen} ON journal_session
        BEGIN
            SELECT RAISE(
                ABORT,
                'условия прогона не меняются после его открытия — ни одно из {count} полей'
            );
        END
    """.format(
        frozen=", ".join(_FROZEN_SESSION_COLUMNS),
        # Число в сообщении — счётом, а не словом. Слово «семи» уже один раз
        # осталось прежним, когда полей стало восемь.
        count=len(_FROZEN_SESSION_COLUMNS),
    ),
    # Время конца пишется один раз. Второе закрытие того же прогона — это
    # либо ошибка в номере, либо попытка задним числом объявить аварийное
    # завершение штатным.
    "journal_session_finishes_once": """
        CREATE TRIGGER journal_session_finishes_once
        BEFORE UPDATE OF finished_at ON journal_session
        WHEN old.finished_at IS NOT NULL
        BEGIN
            SELECT RAISE(
                ABORT,
                'прогон уже закрыт: время его конца не переписывается'
            );
        END
    """,
    # Заметка о завершении пишется тем же действием, что закрывает прогон,
    # и другого пути к ней нет. Без этого сторожа она осталась бы дырой,
    # через которую текст прогона правится задним числом: `finished_at`
    # уже под охраной, условия открытия заморожены, а `finish_note`
    # правился бы обычным `UPDATE` сколько угодно раз.
    #
    # ⚠️ Условие из двух половин, и вторая появилась после ревью 03.09.2026.
    # С одним лишь `old.finished_at IS NOT NULL` сторож стерёг **закрытый**
    # прогон и пропускал `UPDATE journal_session SET finish_note = '…'`
    # у открытого — сколько угодно раз. Дальше программу убивали, и в журнале
    # оставался прогон, который «не закончился» (`finished_at IS NULL`)
    # и одновременно несёт «закрыто штатно». Поверить пришлось бы одному
    # из двух, а какому — из журнала не видно.
    #
    # `new.finished_at IS NULL` пропускает ровно тот `UPDATE`, который
    # закрывает прогон: там `finished_at` получает время, то есть
    # перестаёт быть пустым. Правка одной заметки закрытия не меняет
    # (`new.finished_at` = `old.finished_at` = NULL) и отвергается.
    # Проверено пробой на всех четырёх сочетаниях.
    "journal_session_final_note_comes_with_the_close": """
        CREATE TRIGGER journal_session_final_note_comes_with_the_close
        BEFORE UPDATE OF finish_note ON journal_session
        WHEN old.finished_at IS NOT NULL OR new.finished_at IS NULL
        BEGIN
            SELECT RAISE(
                ABORT,
                'заметка о завершении пишется один раз, вместе с закрытием прогона'
            );
        END
    """,
    # Одна сделка — одна строка. Повтор `write_trades` после таймаута (сеть
    # промолчала, вызывающий послал пачку заново) превращал четыре сделки
    # боевого дня в восемь. Журнал при этом формально не переписан — сторожа
    # на `UPDATE` целы, — а «прибыль за день» удвоена.
    #
    # Ключ — **естественный**: прогон, инструмент, сторона, время входа
    # и время выхода. Не `(session_id, entry_order_id, exit_order_id)`:
    # у прогона по истории имена заявок пусты все до одного, и такой ключ
    # схлопнул бы все его сделки в одну — то есть отверг бы вторую же
    # законную запись. Две разные сделки одного прогона совпасть и по входу,
    # и по выходу не могут: позиция в этой системе одна
    # (`backtest.execution`, `self._open: OpenLeg | None`), а значит
    # интервалы сделок не пересекаются.
    "journal_trade_is_written_once": """
        CREATE TRIGGER journal_trade_is_written_once
        BEFORE INSERT ON journal_trade
        WHEN EXISTS (
            SELECT 1 FROM journal_trade
            WHERE {identity}
        )
        BEGIN
            SELECT RAISE(
                ABORT,
                'эта сделка в прогоне уже записана: тот же вход и тот же выход'
            );
        END
    """.format(identity=_TRADE_IDENTITY_MATCH),
    # ⚠️ Второго сторожа — по паре имён заявок — здесь **нет намеренно**,
    # и это не забывчивость: он был написан и снят пробой. Пара имён ловит
    # больше (повтор, собранный заново из ответа брокера, где времена
    # пересчитаны), но ошибается в сторону отказа: любой источник, кладущий
    # в имя заявки заглушку — постоянную строку, «неизвестно», номер попытки, —
    # получает отказ на второй же законной сделке дня, и вся пачка
    # откатывается. Потерянная боевая сделка дороже записанной дважды:
    # дубль виден в отчёте и снимается, пропажа не видна вовсе.
    #
    # Неповторимый прогон не удаляется ничем: ни чисткой, ни прямым `DELETE`,
    # ни `forget_journal_sessions`. Список происхождений **выводится**
    # из `RunOrigin.evidence`, а не написан здесь строкой: правило «нельзя
    # удалять то, что нельзя повторить» живёт в одном месте, иначе четвёртое
    # происхождение однажды заведут, а сюда добавить забудут.
    #
    # ⚠️ Прежде сторож стоял только на боевом прогоне (`origin = 'live'`),
    # хотя `evidence` объявляет неповторимой и симуляцию на боевом потоке.
    # Симуляцию защищала только чистка — то есть код, а код переписывают.
    "journal_session_evidence_is_kept": """
        CREATE TRIGGER journal_session_evidence_is_kept
        BEFORE DELETE ON journal_session
        WHEN old.origin IN ({evidence})
        BEGIN
            SELECT RAISE(
                ABORT,
                'прогон не удаляется: повторить его нельзя — настоящие деньги или живой рынок'
            );
        END
    """.format(evidence=_sql_values(_EVIDENCE_ORIGINS)),
    # -- журнал команд брокеру и исполнения (`market.commands`) --------------
    #
    # Команда и исполнение не удаляются **ничем** — ни поодиночке, ни вместе
    # с прогоном (внешнего ключа на прогон нет, см. `_BROKER_TABLES`). Сторож
    # на удалении ловит и `INSERT OR REPLACE` по ключу: замена в SQLite — это
    # DELETE + INSERT, а `PRAGMA recursive_triggers` включён.
    **{
        f"{table}_is_kept": f"""
        CREATE TRIGGER {table}_is_kept
        BEFORE DELETE ON {table}
        BEGIN
            SELECT RAISE(
                ABORT,
                '{what} удалить нельзя: по ней сверяют заявки у брокера и деньги на счёте'
            );
        END
    """
        for table, what in (
            ("broker_command", "команду брокеру"),
            ("broker_execution", "строку исполнения"),
        )
    },
    # Условия команды — то, что ушло брокеру, — после записи не меняются.
    # Меняются статус, его время и причина (`_COMMAND_STATUS_COLUMNS`).
    "broker_command_terms_are_final": """
        CREATE TRIGGER broker_command_terms_are_final
        BEFORE UPDATE OF {frozen} ON broker_command
        BEGIN
            SELECT RAISE(
                ABORT,
                'условия команды брокеру не меняются после записи: только её статус'
            );
        END
    """.format(frozen=", ".join(_FROZEN_COMMAND_COLUMNS)),
    # Закрытая команда не открывается и не переписывается: у брокера по ней
    # больше ничего не случится, и строка — свидетельство, а не состояние.
    # Противоречие (закрытую объявили живой) — повод остановиться, а не тихо
    # поправить строку.
    "broker_command_closed_is_final": """
        CREATE TRIGGER broker_command_closed_is_final
        BEFORE UPDATE OF {status} ON broker_command
        WHEN old.status IN ({closed})
        BEGIN
            SELECT RAISE(
                ABORT,
                'команда брокеру закрыта: её статус и причина больше не меняются'
            );
        END
    """.format(
        status=", ".join(_COMMAND_STATUS_COLUMNS),
        closed=_sql_values(_CLOSED_STATUS_VALUES),
    ),
    # Исполнение — факт биржи: не правится вовсе.
    "broker_execution_is_append_only": """
        CREATE TRIGGER broker_execution_is_append_only
        BEFORE UPDATE ON broker_execution
        BEGIN
            SELECT RAISE(ABORT, 'строку исполнения переписать нельзя: это факт биржи');
        END
    """,
    # Счёт на утро пишется один раз. Заменённый — правкой или парой
    # DELETE + INSERT (`INSERT OR REPLACE`) — сдвинул бы базу дня на снимок
    # после убытка, и после перезапуска день начинался бы с меньших денег.
    "account_opening_is_final": """
        CREATE TRIGGER account_opening_is_final
        BEFORE UPDATE ON account_opening
        BEGIN
            SELECT RAISE(ABORT, 'счёт на утро не переписывается: первый снимок даты один');
        END
    """,
    "account_opening_is_kept": """
        CREATE TRIGGER account_opening_is_kept
        BEFORE DELETE ON account_opening
        BEGIN
            SELECT RAISE(ABORT, 'счёт на утро не удаляется: первый снимок даты один');
        END
    """,
}

#: Сторожа, которых больше нет под этими именами. Перечислены, чтобы снять их
#: с баз, открытых прежней сборкой: `_install_guards` пересоздаёт только тех,
#: кто есть в `_GUARDS`, и снятый с довольствия триггер остался бы в файле
#: навсегда — невидимым для кода, непроверяемым и уже неверным.
#:
#: `journal_session_live_is_kept` заменён на `journal_session_evidence_is_kept`:
#: тот стерёг одно происхождение из двух неповторимых.
_RETIRED_GUARDS: tuple[str, ...] = ("journal_session_live_is_kept",)

#: Прежние тела наших же сторожей: имя → тело, которое ставила прошлая сборка.
#: Служат ровно одному — **не поднимать тревогу на собственной правке**.
#: `replaced_guards` отвечает на вопрос «базу правили мимо программы?»,
#: и подмена, случившаяся от обновления программы, обесценила бы ответ:
#: поле было бы полным при первом открытии каждой старой базы.
#:
#: Тело всё равно заменяется на нынешнее — прощается тревога, а не сторож.
#: Цена известна и принята: тот, кто вернёт в базу **прежнее** тело сторожа,
#: останется неназванным. Прежнее тело — наше и слабее нынешнего, а нынешнее
#: встанет на место при первом же открытии, так что выигрыш от такой подмены
#: живёт до перезапуска программы.
_SUPERSEDED_GUARDS: dict[str, tuple[str, ...]] = {
    # Семь замороженных полей вместо восьми: `note` встал под охрану вместе
    # со второй заметкой (схема 4), а число в сообщении было словом.
    # Тело — дословно из базы, созданной сборкой `4337561`; перенос строки
    # в списке колонок для SQL ничего не меняет, сравнение (`_same_sql`)
    # к пробелам нечувствительно.
    "journal_session_conditions_are_final": (
        """
        CREATE TRIGGER journal_session_conditions_are_final
        BEFORE UPDATE OF origin, started_at, symbol, timeframe, strategy,
                         settings, app_version ON journal_session
        BEGIN
            SELECT RAISE(
                ABORT,
                'условия прогона не меняются после его открытия — ни одно из семи полей'
            );
        END
    """,
    ),
    # Стерёг только закрытый прогон; у открытого заметка о завершении
    # правилась обычным `UPDATE` (ревью 03.09.2026).
    "journal_session_final_note_comes_with_the_close": (
        """
        CREATE TRIGGER journal_session_final_note_comes_with_the_close
        BEFORE UPDATE OF finish_note ON journal_session
        WHEN old.finished_at IS NOT NULL
        BEGIN
            SELECT RAISE(
                ABORT,
                'прогон уже закрыт: заметка о завершении пишется один раз, вместе с закрытием'
            );
        END
    """,
    ),
    # Условия команды без счёта: колонка `account` появилась на шаге 2
    # (`D-176`). Тело — дословно из базы владельца счёта, созданной сборкой
    # шага 1 (`547346c`), снято с её копии 28.10.2026.
    "broker_command_terms_are_final": (
        """
        CREATE TRIGGER broker_command_terms_are_final
        BEFORE UPDATE OF id, session_id, client_order_id, action, order_id,
                         symbol, side, volume, price, target_client_order_id,
                         at ON broker_command
        BEGIN
            SELECT RAISE(
                ABORT,
                'условия команды брокеру не меняются после записи: только её статус'
            );
        END
    """,
    ),
}


def _same_sql(stored: str | None, wanted: str) -> bool:
    """Одно ли это тело сторожа. Сравнение без оглядки на пробелы и переносы.

    `sqlite_master` хранит текст `CREATE TRIGGER` ровно таким, каким его подали,
    а подаём мы его с отступами исходника. Сравнивать посимвольно значило бы
    пересоздавать всех сторожей при каждом открытии и никогда не узнать, что
    один из них правда подменён.
    """
    if stored is None:
        return False
    return " ".join(stored.split()) == " ".join(wanted.split())


def _ours_before(name: str, stored: str) -> bool:
    """Это тело сторожа ставила прошлая сборка программы?

    Отделяет собственную правку от подмены снаружи. Без этого поле
    `replaced_guards` заполнялось бы при первом открытии каждой базы,
    созданной прошлой сборкой, — то есть перестало бы значить что-либо
    ровно там, где на него смотрят.
    """
    return any(_same_sql(stored, body) for body in _SUPERSEDED_GUARDS.get(name, ()))


def _to_ts(moment: datetime) -> int:
    return int(ensure_msk(moment).timestamp())


def _minute_ts(moment: datetime) -> int:
    """Ключ минутной свечи: секунды отброшены (см. «Время» в шапке модуля)."""
    return int(floor_to_minute(moment).timestamp())


def _from_ts(ts: int) -> datetime:
    return datetime.fromtimestamp(ts, timezone.utc).astimezone(MSK)


def _day_end(day: date) -> datetime:
    """Полночь МСК после календарной даты: первый момент, которого в ней нет."""
    return datetime.combine(day + timedelta(days=1), datetime.min.time(), MSK)


#: Прогоны по истории, кроме последних `?` штук. Подзапрос, а не список
#: номеров: чистка бывает длинной, а `IN (?, ?, …)` на тысячу прогонов упрётся
#: в предел числа параметров SQLite.
_OLD_BACKTEST_SESSIONS = (
    "SELECT id FROM journal_session "
    f"WHERE origin IN ({', '.join('?' * len(_PRUNABLE_ORIGINS))}) "
    "ORDER BY id DESC LIMIT -1 OFFSET ?"
)


def _halt_of(row: tuple[Any, ...]) -> StoredHalt:
    """Собрать причину остановки из строки таблицы. Порядок задан запросом."""
    return StoredHalt(
        id=int(row[0]),
        kind=HaltKind(str(row[1])),
        event=str(row[2]),
        reason=str(row[3]),
        raised_at=_from_ts(int(row[4])),
    )


def _session_of(row: tuple[Any, ...]) -> JournalSession:
    """Собрать прогон из строки таблицы. Порядок колонок задан запросом.

    Тип строки — `tuple[Any, ...]`, потому что ровно это отдаёт `sqlite3`:
    колонка типизирована схемой базы, а не питоном. Приведение к нужному типу
    делается здесь явными `int`/`str`, и это единственное место в слое, где
    порядок колонок журнала знает не запрос, а код.
    """
    return JournalSession(
        id=int(row[0]),
        origin=RunOrigin(str(row[1])),
        started_at=_from_ts(int(row[2])),
        finished_at=None if row[3] is None else _from_ts(int(row[3])),
        symbol=str(row[4]),
        timeframe=str(row[5]),
        strategy=str(row[6]),
        settings=str(row[7]),
        app_version=str(row[8]),
        note=str(row[9]),
        finish_note=str(row[10]),
    )


def _maybe_moment(ts: int | None) -> datetime | None:
    """Время из необязательной колонки. Пусто — `None`, а не начало эпохи."""
    return None if ts is None else _from_ts(int(ts))


def _maybe_number(value: float | None) -> float | None:
    """Необязательное число заявки. Пусто — `None`, а не ноль."""
    return None if value is None else float(value)


def _order_of(row: tuple[Any, ...]) -> StoredOrder:
    """Собрать заявку из строки `orders`: номер, прогон, происхождение, колонки."""
    named = dict(zip(_ORDER_COLUMNS, row[3:], strict=True))
    return StoredOrder(
        id=int(row[0]),
        session_id=int(row[1]),
        origin=RunOrigin(str(row[2])),
        order_id=str(named["order_id"]),
        at=_from_ts(int(named["at"])),
        kind=OrderKind(str(named["kind"])),
        action=str(named["action"]),
        side=TradeSide(str(named["side"])),
        volume=float(named["volume"]),
        reason=str(named["reason"]),
        exit_reason=str(named["exit_reason"]),
        target_id=str(named["target_id"]),
        close_price=_maybe_number(named["close_price"]),
        average=_maybe_number(named["average"]),
        level=_maybe_number(named["level"]),
        limit_price=_maybe_number(named["limit_price"]),
        phase=DecisionPhase(str(named["phase"])),
    )


_COMMAND_SELECT = "SELECT id, " + ", ".join(_COMMAND_COLUMNS) + " FROM broker_command"


def _command_of(row: tuple[Any, ...]) -> StoredCommand:
    """Собрать команду из строки `_COMMAND_SELECT`: номер, затем колонки.

    Команда собирается заново, а не берётся как лежит: `BrokerCommand`
    проверяет форму, и строка, правленная снаружи в обход `CHECK`, роняет
    чтение, а не уезжает в сверку с брокером. Незнакомый статус роняет
    чтение тем же путём (`CommandStatus`).
    """
    named = dict(zip(_COMMAND_COLUMNS, row[1:], strict=True))
    volume = named["volume"]
    return StoredCommand(
        id=int(row[0]),
        session_id=int(named["session_id"]),
        command=BrokerCommand(
            client_order_id=str(named["client_order_id"]),
            action=CommandAction(str(named["action"])),
            order_id=str(named["order_id"]),
            symbol=str(named["symbol"]),
            side=None if named["side"] is None else CommandSide(str(named["side"])),
            volume=None if volume is None else int(volume),
            price=_maybe_number(named["price"]),
            target_client_order_id=(
                None
                if named["target_client_order_id"] is None
                else str(named["target_client_order_id"])
            ),
            account=str(named["account"]),
        ),
        at=_from_ts(int(named["at"])),
        status=CommandStatus(str(named["status"])),
        status_at=_from_ts(int(named["status_at"])),
        reason=str(named["reason"]),
    )


def _execution_of(row: tuple[Any, ...]) -> BrokerExecution:
    """Собрать исполнение из строки в порядке `_EXECUTION_COLUMNS`."""
    named = dict(zip(_EXECUTION_COLUMNS, row, strict=True))
    return BrokerExecution(
        execution_id=str(named["execution_id"]),
        client_order_id=str(named["client_order_id"]),
        volume=int(named["volume"]),
        price=float(named["price"]),
        at=_from_ts(int(named["at"])),
        commission=_maybe_number(named["commission"]),
    )


def _account_trade_of(row: tuple[Any, ...]) -> AccountTrade:
    """Собрать сделку счёта из строки в порядке `_ACCOUNT_TRADE_COLUMNS`."""
    named = dict(zip(_ACCOUNT_TRADE_COLUMNS, row, strict=True))
    order_num = named["order_num"]
    class_code = named["class_code"]
    return AccountTrade(
        trade_num=int(named["trade_num"]),
        order_num=None if order_num is None else int(order_num),
        ticker=str(named["ticker"]),
        side=CommandSide(str(named["side"])),
        volume=int(named["volume"]),
        price=float(named["price"]),
        at=_from_ts(int(named["at"])),
        account=str(named["account"]),
        class_code=None if class_code is None else str(class_code),
        go=_maybe_number(named["go"]),
    )


#: Колонки прогона для чтения — в том же порядке, которого ждёт `_session_of`.
#: Собирается из `_SESSION_COLUMNS`, а не пишется отдельной строкой: два
#: списка одних и тех же колонок разошлись бы молча.
_SESSION_SELECT = ", ".join(_SESSION_COLUMNS)


def _limit_probe(limit: int) -> int:
    """Сколько строк запросить, чтобы узнать, была ли обрезка. На одну больше.

    Лишняя строка — единственный способ отличить «строк ровно столько»
    от «строк больше, остальные отрезаны», не считая их вторым запросом.
    Она читается и выбрасывается: цена — одна строка на чтение.

    :raises ValueError: лимит меньше единицы. `LIMIT 0` вернул бы пустую
        выдачу, а `LIMIT -1` в SQLite означает «без предела» — два разных
        молчаливых ответа на одну опечатку.
    """
    if limit < 1:
        raise ValueError(
            f"лимит выдачи журнала {limit} меньше единицы: "
            "чтение без строк — не чтение, а ноль в SQLite означает не то же, "
            "что минус один"
        )
    return limit + 1


def _journal_filter(
    *,
    session_id: int | None,
    origin: RunOrigin | None,
    since: datetime | None,
    until: datetime | None,
    column: str,
) -> tuple[list[str], list[object]]:
    """Условия отбора строк журнала и их значения.

    Границы по времени полуоткрыты — `[since, until)`, как у минуток: так
    соседние периоды стыкуются без пересечения и без пропуска одной строки
    на границе.
    """
    where: list[str] = []
    args: list[object] = []
    if session_id is not None:
        where.append("s.id = ?")
        args.append(session_id)
    if origin is not None:
        where.append("s.origin = ?")
        args.append(origin.value)
    if since is not None:
        where.append(f"{column} >= ?")
        args.append(_to_ts(since))
    if until is not None:
        where.append(f"{column} < ?")
        args.append(_to_ts(until))
    return where, args


# -- копия перед подъёмом схемы и отказ открыть базу (решение 0076 п. 6) -----


class StoreRefused(RuntimeError):
    """База не открыта, и данные в ней не тронуты. Текст — для человека.

    Говорит, что случилось, где файл и что делать: `app/main.py` показывает
    его окном как есть. Наследник `RuntimeError`, потому что прежний отказ
    «база новее программы» был им, и ловящие его места остаются верными.
    """


#: Сколько копий базы, сделанных перед подъёмом схемы, лежит рядом с ней.
#: Две, а не одна: копия последнего подъёма бывает уже копией базы, которую
#: этот подъём и испортил бы, — тогда нужна предыдущая.
_KEPT_BACKUPS = 2


@dataclass(frozen=True, slots=True)
class _Backup:
    """Копия базы рядом с ней: файл, схема, с которой её сняли, и порядок."""

    path: pathlib.Path
    version: int
    order: tuple[str, int]


def _backup_pattern(db: pathlib.Path) -> re.Pattern[str]:
    """Имя копии: `candles.backup-v6-20261225-143005.sqlite3`.

    Прежняя схема и момент МСК; при совпадении секунды — `-2`, `-3`. Чужой
    файл рядом с базой (свою копию человек называет как угодно) этому
    образцу не подходит и чисткой копий не удаляется.
    """
    return re.compile(
        re.escape(db.stem) + r"\.backup-v(\d+)-(\d{8}-\d{6})(?:-(\d+))?"
        + re.escape(db.suffix) + r"\Z"
    )


def _backups(db: pathlib.Path) -> list[_Backup]:
    """Копии этой базы рядом с ней, новые первыми."""
    pattern = _backup_pattern(db)
    try:
        names = [path for path in db.parent.iterdir() if path.is_file()]
    except OSError:
        return []
    found = [
        _Backup(path, int(match[1]), (match[2], int(match[3] or 1)))
        for path in names
        if (match := pattern.match(path.name))
    ]
    return sorted(found, key=lambda backup: backup.order, reverse=True)


def backups_of(db: pathlib.Path | str) -> tuple[pathlib.Path, ...]:
    """Копии базы, сделанные перед подъёмом схемы, новые первыми."""
    return tuple(backup.path for backup in _backups(pathlib.Path(db)))


def _backup_target(db: pathlib.Path, version: int, moment: datetime) -> pathlib.Path:
    """Свободное имя под копию базы схемы `version`, снятую в `moment`."""
    base = f"{db.stem}.backup-v{version}-{ensure_msk(moment):%Y%m%d-%H%M%S}"
    target = db.with_name(base + db.suffix)
    taken = 1
    while target.exists():
        taken += 1
        target = db.with_name(f"{base}-{taken}{db.suffix}")
    return target


def _drop_old_backups(db: pathlib.Path, kept: pathlib.Path) -> None:
    """Оставить рядом с базой `_KEPT_BACKUPS` копий: только что снятую и новейшие.

    Только что снятая не удаляется ни при каком порядке имён: часы машины,
    переведённые назад, дали бы ей самый старый момент, и чистка снесла бы
    ровно ту копию, ради которой всё делалось. Неудача удаления — строка
    в лог, а не отказ: данные целы, лишний файл занимает место, и только.
    """
    others = [backup for backup in _backups(db) if backup.path != kept]
    for old in others[_KEPT_BACKUPS - 1:]:
        try:
            old.path.unlink()
        except OSError as error:
            log.warning("старая копия базы %s не удалена: %s", old.path, error)


def _newer_refusal(db: pathlib.Path, version: int) -> StoreRefused:
    """Отказ «база от более новой версии программы» — с тем, что делать."""
    fitting = [backup for backup in _backups(db) if backup.version <= SCHEMA_VERSION]
    if fitting:
        back = (
            "Или верните копию, сделанную до обновления: закройте программу, "
            f"переложите {db.name} в другую папку (в нём журналы новой версии) "
            f"и переименуйте {fitting[0].path.name} в {db.name}."
        )
    else:
        back = "Копии базы, сделанной до обновления, рядом с ней нет."
    return StoreRefused(
        f"База {db} создана более новой версией программы (схема {version}, "
        f"а эта версия понимает схему не новее {SCHEMA_VERSION}). Открывать её "
        "нельзя: старый код перезапишет то, чего не понимает. Данные в базе "
        "не тронуты.\nЧто делать: запустите ту версию программы, которой база "
        f"создана. {back}"
    )


class CandleStore:
    """Единственный файл-база со свечами.

    Открывается как контекстный менеджер либо закрывается явно.
    Файл создаётся сам при первом открытии — установщика у продукта нет
    (решение 0001), база обязана появляться на пустом месте.

    ⚠️ **Соединение принадлежит потоку, который создал этот объект.**
    Обращение из другого потока — `sqlite3.ProgrammingError` с прямым текстом
    про поток, и это лучший из возможных отказов: он случается на первом же
    вызове и называет причину. `check_same_thread=False` отвергнут замером
    (решение 0005): он снимает проверку принадлежности и оставляет гонку
    транзакций из `_transaction`, то есть меняет понятный отказ на редкий
    `cannot start a transaction within a transaction`.

    Из окна и из движка база открывается не напрямую, а через
    `market.worker.MarketWorker` — однопоточный фасад, который создаёт
    `CandleStore` внутри своего потока.
    """

    def __init__(
        self,
        path: pathlib.Path | str,
        *,
        sanitize: Callable[[str], str] | None = None,
    ) -> None:
        """Открыть базу. Файл создаётся сам, если его ещё нет.

        :param sanitize: чистка текста, уходящего в журналы и в отчёт
            о загрузке. Умолчание — `market.journal.redact`: она знает только
            формы токена (`Bearer …`, поля `*_token`, голый JWT) и не знает
            живых значений. `app/` обязан передать сюда
            `broker.redaction.scrub` — у него есть оба рубежа.

            Через чистку идёт **весь** текст, который слой кладёт на диск:
            все текстовые колонки обоих журналов, включая обе заметки прогона,
            и строка отчёта о загрузке.
            Список «сюда снаружи ничего не приходит» вести нельзя — он устареет
            молча: `LoadReport.note` уже собирается из текста исключения
            (`market.sync`), а `entry_order_id` заполнится ответом брокера
            на Э1-5. Единственные нетронутые поля — числа и время.
        """
        self.path = pathlib.Path(path)
        #: Сколько строк починила миграция ключей при открытии. Ноль — норма.
        #: Число не прячется: база, в которой минутка лежала с секундами,
        #: до починки роняла чтение баров целиком.
        self.migrated_minutes = 0
        #: Сколько минут догрузки сняла миграция 4 → 5. Ноль — норма: путь
        #: догрузки у брокера заработал 05.09.2026, и в большинстве баз таких
        #: строк нет вовсе. Число не прячется: снятая минута — это дыра
        #: до следующего захода догрузки, и о ней надо сказать.
        self.dropped_minutes = 0
        #: Что убрала чистка журнала при открытии последнего прогона.
        #: Пустой отчёт — норма; см. `open_journal_session`.
        self.pruned_journal = PruneReport()
        #: Номера строк, которые последний `write_trades` **не** записал:
        #: такие сделки в журнале уже были. Пусто — норма. Не пусто означает,
        #: что пачку подали повторно, и число здесь — единственный след этого:
        #: длина ответа `write_trades` не меняется, в ней и повторы тоже.
        self.repeated_trades: tuple[int, ...] = ()
        self._sanitize = sanitize if sanitize is not None else redact
        if str(self.path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(self.path), isolation_level=None)
        # ⚠️ Отказ ниже — «база новее программы» в `_check_version`, отказ
        # пересборки в `_rebuild_journal_session` — оставлял соединение
        # открытым: объект не создан, `close()` не позовут никогда. На Windows
        # открытый дескриптор не даёт переименовать и удалить файл базы —
        # то есть мешает ровно той ручной починке, которая после отказа
        # остаётся единственной (ревью 03.09.2026).
        try:
            self._db.execute("PRAGMA foreign_keys = ON")
            # WAL + FULL: свечи и журналы пишутся раз в минуту, скорость здесь
            # ничего не решает, а «записи не теряются при перезапуске» — пункт
            # приёмки. Дешёвая долговечность против дорогого расследования.
            if str(self.path) != ":memory:":
                self._db.execute("PRAGMA journal_mode = WAL")
            self._db.execute("PRAGMA synchronous = FULL")
            # ⚠️ Обязателен для сторожей журнала, а не для удобства.
            # `INSERT OR REPLACE` в SQLite — это DELETE + INSERT, и без этого
            # флага неявный DELETE **не поднимает** `BEFORE DELETE`: строка
            # журнала подменяется молча. Проверено пробой в обе стороны.
            self._db.execute("PRAGMA recursive_triggers = ON")
            #: Копия базы, снятая этим открытием перед подъёмом схемы. `None` —
            #: норма: подъёма не было или база была пустой.
            self.backup: pathlib.Path | None = None
            # ⚠️ До `_SCHEMA`, а не после: отказ «база новее» не дописывает
            # в чужую схему ни таблицы, а копия снимается с базы, какой её
            # оставила прежняя сборка, без таблиц этой.
            self._guard_the_upgrade()
            self._db.executescript(_SCHEMA)
            # ⚠️ Миграции идут **до** установки сторожей, а не после. Пересборка
            # таблицы прогонов (3 → 4) сносит вместе со старой таблицей и её
            # триггеры; поставленные до неё сторожа исчезли бы молча, и база
            # осталась бы открытой без охраны до следующего запуска.
            taken_down = self._check_version()
            self._add_late_columns()
            self._forget_broker_zero_margins()
            #: Сторожа, чьё тело в базе разошлось с телом в коде и было заменено
            #: при открытии. Пусто — норма. Не пусто означает, что базу правили
            #: мимо программы: сторожа вернули, данные — нет.
            self.replaced_guards: tuple[str, ...] = self._install_guards(taken_down)
        except BaseException:
            self._db.close()
            raise

    # -- служебное ---------------------------------------------------------

    @classmethod
    def open_default(cls) -> "CandleStore":
        """База в папке `userdata/` рядом с программой (решение 0003)."""
        ensure_userdata_dir()
        return cls(default_db_path())

    def _install_guards(self, taken_down: Mapping[str, str]) -> tuple[str, ...]:
        """Поставить сторожей журнала заново. Возвращает имена расходившихся.

        Пересоздание, а не `CREATE TRIGGER IF NOT EXISTS`: тело сторожа
        принадлежит коду, а не файлу. Проверено пробой — сторож, подменённый
        снаружи на пустой (`BEGIN SELECT 1; END`) и оставленный под тем же
        именем, переживал открытие программой, и журнал после этого правился
        обычным `UPDATE`.

        Что это **не** даёт: защиты от того, у кого есть права на файл. Он
        снимет сторожа, испортит данные и уйдёт; пересоздание вернёт сторожа,
        но не данные. Единственная защита от такого — резервная копия папки.

        :param taken_down: сторожа, снятые миграцией **до** этого вызова,
            имя → тело, каким оно лежало в файле. Пересборка таблицы
            прогонов снимает пятерых из семи сторожей схемы 3 раньше, чем
            их прочитает этот метод, — и подменённый снаружи сторож исчезал
            бы прежде, чем его заметят: `replaced_guards` пустел ровно на том
            открытии, где подмена свежая (ревью 03.09.2026). Снятое тело
            судится тем же разбором, что и лежащее в базе. Пересоздаётся
            сторож при этом всегда: в файле его уже нет.
        """
        found = {
            str(name): str(body or "")
            for name, body in self._db.execute(
                "SELECT name, sql FROM sqlite_master WHERE type = 'trigger'"
            )
        }
        # Сторожа, отменённые новой сборкой, снимаются молча и в
        # `replaced_guards` не попадают: это наша собственная смена схемы,
        # а поле `replaced_guards` отвечает на другой вопрос — «базу правили
        # мимо программы?». Тревога от собственной миграции обесценила бы его.
        for retired in _RETIRED_GUARDS:
            if retired in found:
                self._db.execute(f"DROP TRIGGER {retired}")
        # Тело, каким сторожа застало открытие: лежащее в базе, а если
        # миграция его уже сняла — снятое.
        at_open = {**taken_down, **found}
        replaced: list[str] = []
        for name, body in _GUARDS.items():
            stored = found.get(name)
            if stored is not None and _same_sql(stored, body):
                continue
            before = at_open.get(name)
            if (
                before is not None
                and not _same_sql(before, body)
                and not _ours_before(name, before)
            ):
                replaced.append(name)
            self._db.execute(f"DROP TRIGGER IF EXISTS {name}")
            self._db.execute(body)
        return tuple(replaced)

    def _guard_the_upgrade(self) -> None:
        """Пустить базу к миграциям: новее программы — отказ, старше — сперва копия.

        Свежая пустая база (таблиц нет) копии не требует: терять в ней нечего.

        Копия снимается и без подъёма номера, если выпущенной таблице недостаёт
        колонки из `_LATE_COLUMNS` (26.12.2026, сумма и ГО сделок счёта):
        `ADD COLUMN` строк не трогает, но правка схемы базы владельца без копии
        против решения 0076 п. 6, а номер не поднят по п. 5 — откат на 0.3.x.
        """
        version = int(self._db.execute("PRAGMA user_version").fetchone()[0])
        if version > SCHEMA_VERSION:
            raise _newer_refusal(self.path, version)
        if str(self.path) == ":memory:":
            return
        if version == SCHEMA_VERSION:
            missing = self._missing_late_columns()
            if missing:
                self.backup = self._copy_before_upgrade(
                    version, what=f"новые колонки {', '.join(missing)}"
                )
            return
        tables = self._db.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' LIMIT 1"
        ).fetchone()
        if tables is not None:
            self.backup = self._copy_before_upgrade(version)

    def _missing_late_columns(self) -> list[str]:
        """Колонки `_LATE_COLUMNS`, которых нет у **существующей** таблицы: `таблица.колонка`.

        Таблицы нет вовсе — не в счёт: её заведёт `_SCHEMA` сразу с колонкой.
        """
        missing: list[str] = []
        for table, column, _ in _LATE_COLUMNS:
            present = {
                str(row[1]) for row in self._db.execute(f"PRAGMA table_info({table})")
            }
            if present and column not in present:
                missing.append(f"{table}.{column}")
        return missing

    def _copy_before_upgrade(self, version: int, *, what: str = "") -> pathlib.Path:
        """Снять копию базы рядом с ней. Не вышло — отказ, и миграции не будет.

        Прежние данные важнее новой схемы: миграция без копии, упавшая
        на середине, оставила бы человеку после обновления пустые журналы
        и нечего вернуть.

        `VACUUM INTO`, а не `Connection.backup`: тот же согласованный снимок,
        но одним оператором на уже открытом соединении. Второе соединение
        держало бы ещё один дескриптор файла (на Windows он мешает переложить
        файлы после отказа) и обходило бы единственный вход в базу, через
        который её открытие проверяется подменой соединения.

        :raises StoreRefused: копия не легла — нет места, нет прав на папку.
            Недописанный файл копии убирается.
        """
        change = what or f"схема {version} → {SCHEMA_VERSION}"
        target: pathlib.Path | None = None
        try:
            target = _backup_target(self.path, version, datetime.now(MSK))
            self._db.execute("VACUUM INTO ?", (str(target),))
        except (sqlite3.Error, OSError) as error:
            if target is not None:
                with suppress(OSError):
                    target.unlink(missing_ok=True)
            # Нет места, нет прав — `OperationalError` и `OSError`; прочее
            # от SQLite при чтении всей базы подряд — повреждённый файл.
            disk = isinstance(error, sqlite3.OperationalError | OSError)
            todo = (
                "освободите место на диске и проверьте, что в папку "
                f"{self.path.parent} можно писать, затем запустите программу снова."
                if disk else
                "база, похоже, повреждена: верните копию, снятую перед прошлым "
                "обновлением, или резервную копию папки с данными."
            )
            raise StoreRefused(
                f"Перед обновлением базы {self.path} ({change}) не удалось сделать её копию"
                f"{'' if target is None else f' {target.name}'}: {error}. "
                f"Обновление не сделано, данные в базе не тронуты.\nЧто делать: {todo}"
            ) from error
        log.info("перед обновлением базы (%s) снята копия: %s", change, target)
        _drop_old_backups(self.path, target)
        return target

    def _check_version(self) -> dict[str, str]:
        """Довести схему базы до текущей. Возвращает сторожей, снятых миграцией.

        Снятые сторожа (имя → тело из файла) идут в `_install_guards`: без
        них подмена, сделанная до обновления программы, исчезала бы вместе
        с пересборкой таблицы и в `replaced_guards` не попадала.

        База новее программы сюда не доходит: её отвергает `_guard_the_upgrade`
        раньше, чем `_SCHEMA` что-либо в ней заведёт.
        """
        version = int(self._db.execute("PRAGMA user_version").fetchone()[0])
        if version >= SCHEMA_VERSION:
            return {}
        # Миграции идут цепочкой, каждая от своей отметки. Раньше здесь стояло
        # безусловное «сделать всё»: пока версия была одна, это совпадало
        # с правильным поведением, а со второй миграцией начало означать
        # полный проход по `minute_candle` при каждом открытии базы схемы 2.
        #
        # Ноль — либо пустая база, либо созданная до появления версии; в обоих
        # случаях миграция ключей безвредна: на чистой базе она не находит строк.
        if version < _SCHEMA_WITH_MINUTE_KEYS:
            self._add_missing_columns()
            self.migrated_minutes = self._migrate_minute_keys()
        # 2 → 3: журналы. Таблицы и сторожа созданы `_SCHEMA` выше — переносить
        # нечего, до этой версии журналов в базе не существовало.
        taken_down: dict[str, str] = {}
        if version < _SCHEMA_WITH_TWO_NOTES:
            taken_down = self._rebuild_journal_session()
        # 4 → 5: в `volume` теперь контракты у всех источников. Ноль здесь —
        # обычное дело: догрузка у брокера успела записать что-то лишь в тех
        # базах, где она вообще отработала (путь заработал 05.09.2026).
        if version < _SCHEMA_WITH_CONTRACT_VOLUME:
            self.dropped_minutes = self._drop_provisional_minutes()
        self._db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        return taken_down

    def _add_missing_columns(self) -> None:
        """Дописать колонки журнала, появившиеся позже самой таблицы.

        `CREATE TABLE IF NOT EXISTS` существующую таблицу не трогает: в базе
        прежней сборки колонки просто нет, и запись отчёта падает на вставке.
        """
        existing = {
            str(row[1])
            for row in self._db.execute("PRAGMA table_info(data_load)")
        }
        for column in ("collapsed", "overnight_gaps"):
            if column not in existing:
                self._db.execute(
                    f"ALTER TABLE data_load ADD COLUMN {column} "
                    "INTEGER NOT NULL DEFAULT 0"
                )

    def _add_late_columns(self) -> None:
        """Дописать колонки, появившиеся у таблицы после её выпуска (`_LATE_COLUMNS`).

        Вне цепочки версий, при **каждом** открытии и по наличию колонки:
        номер схемы не поднят (шапка `SCHEMA_VERSION`, «7 без подъёма»),
        а `CREATE TABLE IF NOT EXISTS` таблицу прежней сборки не трогает —
        без этого колонка молча не доехала бы до базы владельца (`D-176`).
        `ADD COLUMN` не пересобирает таблицу: строки, сторожа и индексы
        остаются на месте, `CHECK` SQLite сверяет с лежащими строками сама,
        и умолчание его проходит. Повторное открытие колонку уже застаёт
        и ничего не делает.

        ⚠️ Индекс по дописанной колонке в `_SCHEMA` ставить нельзя: схема
        исполняется **до** этого метода, и на базе прежней сборки индекс
        упал бы на отсутствующей колонке — программа не открыла бы базу.
        """
        for table, column, definition in _LATE_COLUMNS:
            present = {
                str(row[1]) for row in self._db.execute(f"PRAGMA table_info({table})")
            }
            if column not in present:
                self._db.execute(f"ALTER TABLE {table} ADD COLUMN {definition}")

    def _forget_broker_zero_margins(self) -> None:
        """Стереть ГО 0 у сделок счёта: это ноль брокера, а не ГО (F-004, 26.12.2026).

        Сборка того же дня писала поле `go` списка сделок, а живьём оно 0
        у всех 205 сделок. Ноль, оставленный в базе, стоял бы в «Сделках»
        как «0 ₽» и по правилу «первое значение навсегда» не пускал бы
        настоящее ГО. Своё ГО программа пишет только больше нуля, поэтому
        стирание идемпотентно; номер схемы не трогается (шапка `SCHEMA_VERSION`).
        """
        self._db.execute("UPDATE account_trade SET go = NULL WHERE go = 0")

    def _drop_provisional_minutes(self) -> int:
        """Снять минуты догрузки у брокера: в них оборот, а не контракты.

        Почему снять, а не пересчитать
        ------------------------------
        Пересчёт — это деление на цену **и** на множитель «рублей
        за пункт». Цены в строке есть, множителя нет: он живёт на бирже
        и плавает (решение 0041), а ходить в сеть при открытии базы нельзя —
        программа не откроется без интернета. Пересчёт «по цене и единице»
        был бы верен для фьючерса на индекс и молча неверен для РТС и Брента,
        то есть завёл бы вторую тихую ошибку вместо первой.

        Почему это безопасно
        --------------------
        Ранг `broker_history` — ноль: такая строка по построению временная,
        она стоит на месте дыры до первой заливки тех же минут с биржи.
        Снятая строка возвращает дыру, а дыру догрузка ищет заново при каждом
        подключении (`market.backfill.holes`) и закрывает — теперь уже
        контрактами.

        ⚠️ Чего это НЕ закрывает: дыра старше окна догрузки (`MAX_SPAN`,
        четверо суток) сама не закроется — её закрывает только загрузка
        истории с биржи. На 05.09.2026 таких строк быть не может: путь
        догрузки у брокера впервые ответил в этот же день.
        """
        cursor = self._db.execute(
            "DELETE FROM minute_candle WHERE source = ?",
            (Source.BROKER_HISTORY.value,),
        )
        # `rowcount` у SQLite после `DELETE` — число снятых строк; −1 означает
        # «неизвестно» и в норме здесь не встречается. Ноль наружу честнее
        # минус единицы: строка «снято −1 минут» не значит ничего.
        return max(cursor.rowcount, 0)

    def _rebuild_journal_session(self) -> dict[str, str]:
        """Пересобрать таблицу прогонов: вторая заметка и `CHECK` из кода.

        Возвращает сторожей, снятых перед пересборкой (имя → тело из файла),
        для `_install_guards`. Пустой словарь — пересборка не понадобилась.

        Зачем пересборка, а не `ALTER TABLE ADD COLUMN`
        ----------------------------------------------
        Колонку `finish_note` дописать можно, а `CHECK (origin IN …)` —
        нельзя: в SQLite ограничение таблицы не правится ничем, кроме
        пересборки. На базе схемы 3 список происхождений остался бы
        написанным вручную — ровно тем, от чего уходили: четвёртое
        происхождение завели бы в `RunOrigin`, оба следствия подхватили бы
        его сами, а база молча отвергала бы вставку.

        Порядок — 12 шагов из документации SQLite, и первый из них важнее
        остальных: **внешние ключи выключаются до начала**. С включёнными
        `DROP TABLE journal_session` выполняет неявный `DELETE FROM`,
        а у строк журнала стоит `ON DELETE CASCADE` — то есть миграция
        унесла бы весь журнал решений и сделок. `PRAGMA foreign_keys`
        внутри транзакции не действует, поэтому переключение снаружи.

        Триггеры старой таблицы исчезают вместе с ней; сторожа ставятся
        заново после миграции (`__init__`), а тела, снятые перед ней,
        передаются туда же. Иначе `replaced_guards` — единственный след
        правки базы снаружи — пустел бы ровно на том открытии, где подмена
        свежая: пересборка сносила сторожа раньше, чем его успевали
        прочитать (ревью 03.09.2026). Собственная смена тела за подмену
        не выдаётся: прежние тела перечислены в `_SUPERSEDED_GUARDS`.

        Пересборка **ничего не меняет в журнале**: ни числа строк в трёх
        таблицах, ни счётчика номеров прогонов. Снимок берётся до и после
        (`_journal_snapshot`, `_refuse_if_the_journal_changed`); расхождение —
        отказ и откат всей транзакции. Счётчик при этом приходится переносить
        руками (`_carry_the_run_counter`): `DROP TABLE` уносит его вместе
        со старой таблицей.

        ⚠️ **Чужие сторожа снимаются до пересборки, и без этого миграция
        не работала вовсе.** Найдено ревью 03.09.2026, воспроизведено
        на настоящей базе от коммита `4337561`, а не на фикстуре.

        `DROP TABLE journal_session` уносит триггеры **самой** таблицы.
        Но два сторожа стоят на ДРУГИХ таблицах и ссылаются на эту в своём
        `WHEN`: `journal_decision_dies_with_its_run`
        и `journal_trade_dies_with_its_run`. Они остаются и указывают
        на несуществующую таблицу. Следующей строкой идёт
        `ALTER TABLE … RENAME`, а SQLite начиная с 3.25 при переименовании
        **переразбирает все триггеры схемы**, чтобы переписать в них ссылки.
        Разбор упирается в отсутствующую таблицу::

            sqlite3.OperationalError: error in trigger
            journal_decision_dies_with_its_run: no such table: main.journal_session

        Исключение поднимается из `CandleStore.__init__`, то есть **программа
        не открывает свою базу вообще, при каждом запуске**. Данные целы,
        но взять их нечем. Это ровно тот исход, ради недопущения которого
        выше отвергнут `CREATE UNIQUE INDEX`, — и та же ошибка, повторённая
        собственной миграцией.

        Снимаются все триггеры, чьё тело ссылается на `journal_session`,
        а не список по именам: имена меняются (`_RETIRED_GUARDS` тому
        свидетель), а условие «ссылается на пересобираемую таблицу» —
        нет. Все они пересоздаются после миграции в `_install_guards`.
        """
        columns = {
            str(row[1])
            for row in self._db.execute("PRAGMA table_info(journal_session)")
        }
        if "finish_note" in columns:
            return {}
        kept = ", ".join(_SESSION_COLUMNS_BEFORE_TWO_NOTES)
        self._db.execute("PRAGMA foreign_keys = OFF")
        try:
            with self._transaction():
                before = self._journal_snapshot()
                taken_down = self._drop_guards_referring_to_session()
                self._db.execute(_session_table("journal_session_new"))
                self._db.execute(
                    f"INSERT INTO journal_session_new ({kept}) "
                    f"SELECT {kept} FROM journal_session"
                )
                self._db.execute("DROP TABLE journal_session")
                self._db.execute(
                    "ALTER TABLE journal_session_new RENAME TO journal_session"
                )
                self._carry_the_run_counter(before[_RUN_COUNTER])
                self._refuse_if_the_journal_changed(before)
        finally:
            self._db.execute("PRAGMA foreign_keys = ON")
        return taken_down

    def _journal_snapshot(self) -> dict[str, int]:
        """Число строк в таблицах журнала и счётчик номеров прогонов.

        Опора проверки пересборки: до и после обязано совпасть всё. Счётчик
        без строки в `sqlite_sequence` (в таблицу ещё не писали) считается
        нулём — столько же ставит и сама SQLite при первой вставке.
        """
        snapshot = {
            table: int(self._db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in _JOURNAL_TABLES
        }
        snapshot[_RUN_COUNTER] = int(
            self._db.execute(
                "SELECT COALESCE("
                "(SELECT seq FROM sqlite_sequence WHERE name = 'journal_session'), 0)"
            ).fetchone()[0]
        )
        return snapshot

    def _carry_the_run_counter(self, seq: int) -> None:
        """Вернуть счётчик номеров прогонов, который `DROP TABLE` унёс.

        `AUTOINCREMENT` существует ровно затем, чтобы номер **никогда**
        не выдавался повторно, и держится на строке `sqlite_sequence`.
        `DROP TABLE` эту строку удаляет, а `INSERT … SELECT` в новую таблицу
        ставит счётчик по наибольшему **живому** номеру. Проверено пробой
        (SQLite 3.45): счётчик 3 при прогонах [1, 2] после пересборки
        становился 2, и следующий прогон получал номер удалённого. Состояние
        «счётчик выше наибольшего номера» — обычное: чистка прогонов
        по истории удаляет старые по замыслу. Для журнала-свидетельства два
        разных «прогона №3» — двусмысленность в каждой внешней ссылке
        на номер: в выгруженном отчёте, в заметке, в вопросе в поддержку.

        Строка пишется заново, а не правится: у `sqlite_sequence` нет
        ограничения уникальности, `UPDATE` по отсутствующей строке промолчал
        бы, а вторая строка с тем же именем сделала бы счётчик неопределённым.
        Правка `sqlite_sequence` обычными `DELETE` и `INSERT` документирована
        SQLite. Что перенос удался, проверяет тот же снимок, что и строки
        (`_refuse_if_the_journal_changed`).
        """
        self._db.execute("DELETE FROM sqlite_sequence WHERE name = 'journal_session'")
        self._db.execute(
            "INSERT INTO sqlite_sequence (name, seq) VALUES ('journal_session', ?)",
            (seq,),
        )

    def _refuse_if_the_journal_changed(self, before: Mapping[str, int]) -> None:
        """Отказать, если снимок журнала после пересборки не совпал со снимком до.

        Почему счёт строк, а не `PRAGMA foreign_key_check` (шаг 10 процедуры
        из документации SQLite). Он здесь **не ловит ничего**, и это найдено
        ревью 03.09.2026 прогоном, а не рассуждением. Перенос идёт
        `INSERT … SELECT` с сохранением номеров, и висячую ссылку миграция
        создать не способна. А беда, ради которой проверка ставилась, сирот
        не оставляет вовсе: если выключение внешних ключей не подействовало,
        `DROP TABLE` уносит журнал **каскадом** — строки удаляются, а не
        остаются без прогона. Сирот ноль, проверка проходит, транзакция
        фиксируется, журнал уничтожен. Мутация `OFF` → `ON`: проверка
        молчала, падал только тест.

        Сработать `foreign_key_check` мог только на **чужих** сиротах:
        владелец удалил прогон по истории сторонним просмотрщиком, где
        внешние ключи по умолчанию выключены, и строки прогона остались.
        Такая база читается нормально — чтение идёт через `JOIN`, сироты
        невидимы, — а после обновления программы не открылась бы **никогда**,
        при каждом запуске, без пути починки. Текст отказа при этом врал бы:
        сироты лежали там до миграции.

        Снимок свободен от обоих изъянов: он сравнивает базу с ней же самой
        до и после, ловит и каскад, и потерянный прогон, и сбитый счётчик
        номеров, а к прошлому базы безразличен. Отказ поднимается **внутри**
        транзакции: миграция откатывается целиком, база остаётся схемы 3
        и открывается прежней сборкой. Требование `/risk` от 03.09.2026 —
        проверка после пересборки — выполняется этим, а не шагом 10.
        """
        after = self._journal_snapshot()
        changed = [
            f"{key} {before[key]} → {after[key]}"
            for key in before
            if after[key] != before[key]
        ]
        if changed:
            raise RuntimeError(
                "пересборка таблицы прогонов изменила бы журнал, "
                "поэтому отменена: " + ", ".join(changed)
            )

    def _drop_guards_referring_to_session(self) -> dict[str, str]:
        """Снять сторожей, чьё тело ссылается на пересобираемую таблицу.

        Возвращает снятых, имя → тело из файла: по нему `_install_guards`
        судит, не подменяли ли сторожа снаружи, — сам он снятого уже
        не увидит. Отдельным методом, а не строкой внутри миграции: у операции
        своя причина и своя цена, и обе объяснены в `_rebuild_journal_session`.
        """
        taken_down = {
            str(name): str(body or "")
            for name, body in self._db.execute(
                "SELECT name, sql FROM sqlite_master WHERE type = 'trigger' "
                "AND sql LIKE '%journal_session%'"
            )
        }
        for name in taken_down:
            self._db.execute(f'DROP TRIGGER IF EXISTS "{name}"')
        return taken_down

    def _migrate_minute_keys(self) -> int:
        """Свести ключи со секундами к началу минуты. Возвращает число строк.

        Схема 1 хранила `ts` таким, каким его прислал источник. Поток брокера
        мог положить `10:05:07` рядом с биржевой `10:05:00` — две строки на одну
        минуту. При чтении такая пара роняет `bars()` целиком (`on_duplicate`
        в сборке — отказ), то есть график пуст и источник свечей не работает.

        **Правило выбора при слипании то же, что при записи:** выше ранг
        источника; при равном ранге побеждает более поздняя исходная отметка.
        Порядок строк в таблице на результат не влияет.
        """
        rows = self._db.execute(
            "SELECT symbol, ts, open, high, low, close, volume, source, source_rank "
            "FROM minute_candle WHERE ts % 60 <> 0"
        ).fetchall()
        if not rows:
            return 0

        best: dict[tuple[str, int], tuple[object, ...]] = {}
        for row in rows:
            symbol, ts = str(row[0]), int(row[1])
            key = (symbol, ts - ts % 60)
            current = best.get(key)
            if current is None or (int(row[8]), ts) >= (int(current[8]), int(current[1])):
                best[key] = row

        with self._transaction():
            self._db.execute("DELETE FROM minute_candle WHERE ts % 60 <> 0")
            self._db.executemany(
                """
                INSERT INTO minute_candle
                    (symbol, ts, open, high, low, close, volume, source, source_rank)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, ts) DO UPDATE SET
                    open = excluded.open,
                    high = excluded.high,
                    low = excluded.low,
                    close = excluded.close,
                    volume = excluded.volume,
                    source = excluded.source,
                    source_rank = excluded.source_rank
                WHERE excluded.source_rank >= minute_candle.source_rank
                """,
                [
                    (symbol, minute, row[2], row[3], row[4], row[5], row[6], row[7], row[8])
                    for (symbol, minute), row in best.items()
                ],
            )
        return len(rows)

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        """Одна транзакция на пачку записей.

        Соединение открыто в режиме автокоммита, и без явной транзакции
        каждая строка `executemany` фиксируется отдельно — при
        `synchronous = FULL` это отдельный сброс на диск на каждую свечу.
        Замер: 20 000 минуток вставлялись 22 секунды вместо десятых долей.

        ⚠️ Голый `BEGIN` требует **единственного владельца соединения**.
        Транзакция здесь принадлежит соединению, а не вызову: два потока
        на одном соединении дают `OperationalError: cannot start a transaction
        within a transaction` — замерено (решение 0005). Владелец обеспечен
        не соглашением, а тем, что соединение создаётся внутри потока данных
        (`market.worker`) и наружу не отдаётся.

        ⚠️ `COMMIT` стоит **внутри** `try`. Снаружи он оставлял соединение
        внутри транзакции при своём собственном отказе (диск полон, база
        занята): следующий `_transaction()` получал `cannot start a transaction
        within a transaction` — сообщение, объявленное признаком нарушения
        потоковой модели. Расследование уходило в потоки, а причина была
        на диске.
        """
        self._db.execute("BEGIN")
        try:
            yield
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            raise

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> "CandleStore":
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    # -- запись ------------------------------------------------------------

    def put_minutes(self, symbol: str, candles: Iterable[Candle], source: Source) -> WriteStats:
        """Записать минутные свечи. Дубли и конфликт источников — по правилу выше.

        Одна минута — один ключ, **независимо от секунд** в отметке источника:
        `10:05:00` от биржи и `10:05:07` из потока брокера это одна минутка.

        Что происходит с повтором внутри пачки
        --------------------------------------
        **Побеждает последняя свеча минуты. Целиком — вместе с `high`, `low`
        и объёмом.** Ничего не складывается и не пересчитывается.

        Это правильно ровно для одного вида входа: **снимков минуты нарастающим
        итогом**, когда каждый следующий снимок уже содержит всё, что было
        в минуте раньше. Так шлёт биржа (одна минутка на минуту) и так обычно
        устроен поток свечей у брокера.

        ⚠️ Если источник шлёт **сделки** (тики), правило неверно: четыре тика
        минуты с объёмом 1 дадут в базе объём 1 вместо 4, а `high`/`low` станут
        экстремумами последнего тика, а не минуты. Сторожимый уровень
        проверяется касанием — `high >= уровень` либо `low <= уровень`, смотря
        с какой стороны до него доходят (`engine.LevelTouch`), — и по
        испорченным экстремумам он не сработает в прогоне, зато сработает
        в бою. Порча задевает **обе** стороны касания, а не только верхнюю.
        Семантика потока БКС на 31.08.2026 не подтверждена
        по документации брокера; долг записан в `ROADMAP` (задача Э1-5).
        Пока она не подтверждена, сюда подаются **свечи**, а не тики.

        Сколько свечей схлопнулось, видно в `WriteStats.collapsed` и в строке
        журнала загрузки.

        :raises ValueError: свеча не минутная либо собранный нами ряд (`@…`)
            кладут в рабочую базу программы — см. `market.synthetic`.
        """
        refuse_synthetic_in_working_base(symbol, self.path)
        batch: dict[int, Candle] = {}
        received = 0
        for candle in candles:
            if candle.timeframe.minutes != 1:
                raise ValueError(
                    f"в хранилище кладутся только минутные свечи, а не {candle.timeframe.name}: "
                    "собранные таймфреймы не хранятся принципиально"
                )
            received += 1
            batch[_minute_ts(candle.time)] = candle
        collapsed = received - len(batch)
        if not batch:
            return WriteStats()

        rank = source.rank
        low, high = min(batch), max(batch)
        existing: dict[int, int] = {
            int(ts): int(existing_rank)
            for ts, existing_rank in self._db.execute(
                "SELECT ts, source_rank FROM minute_candle "
                "WHERE symbol = ? AND ts BETWEEN ? AND ?",
                (symbol, low, high),
            )
        }

        inserted = updated = kept = 0
        rows: list[tuple[object, ...]] = []
        for ts, candle in batch.items():
            previous = existing.get(ts)
            if previous is None:
                inserted += 1
            elif rank >= previous:
                updated += 1
            else:
                kept += 1
                continue
            rows.append(
                (
                    symbol,
                    ts,
                    candle.open,
                    candle.high,
                    candle.low,
                    candle.close,
                    candle.volume,
                    source.value,
                    rank,
                )
            )

        with self._transaction():
            self._db.executemany(
                """
                INSERT INTO minute_candle
                    (symbol, ts, open, high, low, close, volume, source, source_rank)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, ts) DO UPDATE SET
                    open = excluded.open,
                    high = excluded.high,
                    low = excluded.low,
                    close = excluded.close,
                    volume = excluded.volume,
                    source = excluded.source,
                    source_rank = excluded.source_rank
                WHERE excluded.source_rank >= minute_candle.source_rank
                """,
                rows,
            )
        return WriteStats(
            inserted=inserted, updated=updated, kept=kept, collapsed=collapsed
        )

    # -- учёт запрошенных дней ---------------------------------------------

    def mark_days_requested(
        self,
        symbol: str,
        days: Iterable[date],
        *,
        counts: dict[date, int] | None = None,
        now: datetime,
    ) -> None:
        """Отметить, что за эти дни у источника уже спрашивали.

        Отмечается именно **факт запроса**, а не наличие свечей. Разница
        принципиальная: у выходного дня свечей нет и не будет, и без такой
        отметки программа переспрашивала бы про каждый выходной при каждом
        запуске — за год это сотни бесполезных запросов к бирже.

        День помечается `settled = 1`, только если он уже закончился по МСК.
        День, запрошенный посреди торгов, закрытым не считается и будет
        перезапрошен: иначе половина сегодняшней сессии осталась бы недокачанной
        навсегда, и в базе это выглядело бы как обычный вечерний перерыв.
        """
        today = ensure_msk(now).date()
        counts = counts or {}
        at = _to_ts(now)
        rows = [
            (symbol, day.isoformat(), at, int(counts.get(day, 0)), int(day < today))
            for day in days
        ]
        if not rows:
            return
        with self._transaction():
            self._db.executemany(
                """
                INSERT INTO data_day (symbol, day, requested_at, candles, settled)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(symbol, day) DO UPDATE SET
                    requested_at = excluded.requested_at,
                    candles = excluded.candles,
                    settled = excluded.settled
                """,
                rows,
            )

    def settled_days(self, symbol: str) -> set[date]:
        """Дни, за которые уже спрашивали и которые уже закончились."""
        return {
            date.fromisoformat(str(day))
            for (day,) in self._db.execute(
                "SELECT day FROM data_day WHERE symbol = ? AND settled = 1",
                (symbol,),
            )
        }

    def forget_day_marks(self, symbol: str, since: date, until: date) -> int:
        """Забыть отметки «за эти дни у источника уже спрашивали». Сколько сняло.

        Нужно ровно для одного случая: человек просит **загрузить отрезок
        заново**. Без снятия отметок такая просьба выполнялась бы молча
        наполовину — `days_to_request` выкинул бы из запроса всё, за что уже
        спрашивали, то есть почти весь отрезок, и загрузка «заново» не сделала
        бы ничего.

        ⚠️ **Свечи не трогаются ни одной.** Стирается только учёт запросов
        (`data_day`), а он говорит «спрашивали», а не «в базе всё есть». Худшее
        последствие снятой отметки — лишние запросы к бирже; потерять данные
        этим нельзя. Пути удаления настоящих свечей у хранилища нет вовсе
        (`forget_minutes` работает только по собранным нами рядам), и заводить
        его ради этой кнопки не потребовалось.

        :raises ValueError: период задом наперёд.
        """
        if until < since:
            raise ValueError(f"период задом наперёд: {since} .. {until}")
        with self._transaction():
            cursor = self._db.execute(
                "DELETE FROM data_day WHERE symbol = ? AND day BETWEEN ? AND ?",
                (symbol, since.isoformat(), until.isoformat()),
            )
        return int(cursor.rowcount)

    def days_to_request(self, symbol: str, since: date, until: date) -> list[date]:
        """Какие дни периода ещё не закрыты запросом — по возрастанию."""
        if until < since:
            raise ValueError(f"период задом наперёд: {since} .. {until}")
        known = self.settled_days(symbol)
        span = (until - since).days + 1
        return [day for i in range(span) if (day := since + timedelta(days=i)) not in known]

    # -- чтение ------------------------------------------------------------

    def symbols(self) -> list[str]:
        return [row[0] for row in self._db.execute(
            "SELECT DISTINCT symbol FROM minute_candle ORDER BY symbol"
        )]

    def coverage(self, symbol: str) -> Coverage:
        """Первая и последняя минутка инструмента и сколько их всего."""
        row = self._db.execute(
            "SELECT MIN(ts), MAX(ts), COUNT(*) FROM minute_candle WHERE symbol = ?",
            (symbol,),
        ).fetchone()
        first, last, count = row
        return Coverage(
            symbol=symbol,
            first=_from_ts(int(first)) if first is not None else None,
            last=_from_ts(int(last)) if last is not None else None,
            count=int(count),
        )

    def minutes(
        self,
        symbol: str,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> list[Candle]:
        """Минутные свечи в полуинтервале `[since, until)`, по возрастанию времени.

        Границы полуоткрыты намеренно: так соседние периоды стыкуются
        без пересечения и без пропуска ровно одной свечи на границе.
        """
        sql = ["SELECT ts, open, high, low, close, volume FROM minute_candle WHERE symbol = ?"]
        args: list[object] = [symbol]
        if since is not None:
            sql.append("AND ts >= ?")
            args.append(_to_ts(since))
        if until is not None:
            sql.append("AND ts < ?")
            args.append(_to_ts(until))
        sql.append("ORDER BY ts")
        return [
            Candle(
                time=_from_ts(int(ts)),
                open=float(o),
                high=float(h),
                low=float(l),
                close=float(c),
                volume=float(v),
                timeframe=MINUTE,
                filled_minutes=1,
            )
            for ts, o, h, l, c, v in self._db.execute(" ".join(sql), args)
        ]

    def minute_times(
        self,
        symbol: str,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> list[datetime]:
        """Только **времена** минуток периода, по возрастанию.

        Отдельно от `minutes()` ради отчёта о загрузке: он считает по временам
        и пропуски, и разрывы, и границы ряда — а собирал ради этого 74 тысячи
        объектов `Candle` со всеми ценами. Здесь один столбец.
        """
        sql = ["SELECT ts FROM minute_candle WHERE symbol = ?"]
        args: list[object] = [symbol]
        if since is not None:
            sql.append("AND ts >= ?")
            args.append(_to_ts(since))
        if until is not None:
            sql.append("AND ts < ?")
            args.append(_to_ts(until))
        sql.append("ORDER BY ts")
        return [_from_ts(int(ts)) for (ts,) in self._db.execute(" ".join(sql), args)]

    def has_minutes_after(self, symbol: str, moment: datetime) -> bool:
        """Есть ли в базе хоть одна минутка не раньше `moment`.

        Один индексный поиск, не счёт. Нужен догрузке: если данные следующего
        дня уже лежат в базе, обрыв выдачи **внутри** предыдущего дня исключён —
        ISS отдаёт свечи по возрастанию времени, и до следующего дня обход
        дошёл бы только через весь предыдущий.
        """
        row = self._db.execute(
            "SELECT 1 FROM minute_candle WHERE symbol = ? AND ts >= ? LIMIT 1",
            (symbol, _to_ts(moment)),
        ).fetchone()
        return row is not None

    def minute_volumes(
        self,
        symbol: str,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> list[tuple[datetime, float]]:
        """Времена и объёмы минуток периода, по возрастанию.

        Отдельно от `minutes()` ради подсчёта дневных объёмов по цепочке
        контрактов (`market.chain`): рубеж считается по объёму, и собирать
        ради него шесть контрактов по 80 тысяч `Candle` со всеми ценами —
        полмиллиона объектов на одно сравнение двух чисел в день.
        """
        sql = ["SELECT ts, volume FROM minute_candle WHERE symbol = ?"]
        args: list[object] = [symbol]
        if since is not None:
            sql.append("AND ts >= ?")
            args.append(_to_ts(since))
        if until is not None:
            sql.append("AND ts < ?")
            args.append(_to_ts(until))
        sql.append("ORDER BY ts")
        return [
            (_from_ts(int(ts)), float(volume))
            for ts, volume in self._db.execute(" ".join(sql), args)
        ]

    def forget_minutes(self, symbol: str) -> int:
        """Стереть все минутки собранного нами ряда. Отдаёт, сколько сняло.

        **Стирается только синтетический ряд** (`@…`), и это не оговорка,
        а единственная причина, по которой метод вообще существует. Пересборка
        со сменившимся рубежом обязана снять прошлый ряд целиком: иначе за
        границей новых отрезков остался бы хвост прошлой сборки, и в ряду
        оказались бы дни двух контрактов сразу.

        Настоящие свечи не стираются никогда и ничем: у продукта нет ни одного
        случая, где это нужно, а метод «удалить свечи инструмента» — это
        тихая потеря истории на одну опечатку в коде.

        :raises ValueError: код не синтетический.
        """
        if not is_synthetic(symbol):
            raise ValueError(
                f"«{symbol}» — инструмент биржи, и его свечи не стираются. "
                "Стереть можно только собранный нами ряд (код с «@»): "
                "загруженную историю вернуть будет неоткуда"
            )
        with self._transaction():
            cursor = self._db.execute(
                "DELETE FROM minute_candle WHERE symbol = ?", (symbol,)
            )
        return int(cursor.rowcount)

    def trading_days(self, symbol: str) -> list[date]:
        """Дни, в которых есть хотя бы одна минутка — по возрастанию.

        Именно это и есть «сколько торговых дней истории у нас реально есть».
        Считается по данным, а не по календарю: календаря у слоя нет.
        """
        return [
            date.fromisoformat(str(day))
            for (day,) in self._db.execute(
                # unixepoch → localtime не годится: он возьмёт зону машины,
                # а торговый день считается по МСК. Смещение задаётся явно.
                "SELECT DISTINCT date(ts + 3 * 3600, 'unixepoch') FROM minute_candle "
                "WHERE symbol = ? ORDER BY 1",
                (symbol,),
            )
        ]

    def source_counts(
        self,
        symbol: str,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> dict[str, int]:
        """Сколько минуток какого источника лежит в периоде — для журнала."""
        sql = ["SELECT source, COUNT(*) FROM minute_candle WHERE symbol = ?"]
        args: list[object] = [symbol]
        if since is not None:
            sql.append("AND ts >= ?")
            args.append(_to_ts(since))
        if until is not None:
            sql.append("AND ts < ?")
            args.append(_to_ts(until))
        sql.append("GROUP BY source")
        return {str(name): int(count) for name, count in self._db.execute(" ".join(sql), args)}

    def bars(
        self,
        symbol: str,
        timeframe: Timeframe,
        since: datetime | None = None,
        until: datetime | None = None,
        *,
        drop_unsettled: bool = False,
        known_until: datetime | None = None,
    ) -> list[Candle]:
        """Свечи таймфрейма — собираются на чтении, из минуток.

        Откуда берётся «докуда мы знаем минутки»
        ----------------------------------------
        Из **учёта загруженного** (`data_day`), а не из самих данных, и это
        разные вещи. Раньше здесь стояло `known_until = последняя минутка + 1`
        на весь запрошенный период. Такой признак верен только для хвоста ряда:
        после дыры в середине истории последняя минутка лежит далеко за дырой,
        и огрызок бара **на краю дыры** объявлялся закрытым. Он входил в среднюю
        как полноценная свеча, сверка с прототипом расходилась на одной свече —
        и искать это пошли бы в стратегии.

        Бар не пересекает границу суток ни при одном допустимом таймфрейме
        (делители часа и кратные часу делители суток), поэтому знание считается
        **по дням**:

        * день **отмечен загруженным** (`settled_days`: за него спрашивали
          и он уже закончился) — знаем весь день, до его конца. Отсутствие
          минуток внутри дня в этом случае означает «сделок не было», а не
          «не докачали»;
        * день **не отмечен** (не спрашивали, ответ не дошёл, или день ещё
          идёт) — знаем ровно по последнюю имеющуюся минутку этого дня.
          Бар, чей интервал заканчивается позже, помечается незакрытым.

        Отсюда свойство, которое и требовалось: **признак закрытости бара
        никогда не сильнее, чем учёт загрузки.** В базе, наполненной мимо учёта
        (например, только потоком брокера), признак строже прежнего, а не мягче:
        хвостовой бар каждого дня остаётся незакрытым, пока догрузка день
        не подтвердит. «Данные кончились» и «торги кончились» по самому ряду
        неразличимы, и разрешать это сомнение в свою пользу нельзя.

        Когда правила по дням мало: параметр `known_until`
        -------------------------------------------------
        Правило по дням умеет сказать «дальше не знаем», но не умеет сказать
        «знаем до вот этого момента». Для дня **без** отметки в `data_day` оно
        всегда останавливается на последней имеющейся минутке — и это бьёт
        по двум местам сразу:

        * **в бою.** Сегодняшний день не отмечен никогда. Бар 10:55 (закрытие
          11:00 — граница торгового окна) становится закрытым только когда
          придёт минутка 11:00 или позже. На неликвидном инструменте 26 %
          минутных слотов пусты: сделок в 11:00…11:07 может не быть,
          и принудительный выход подаётся с опозданием, а при
          `drop_unsettled=True` бара просто нет. На вечернем клиринге
          эффект детерминированный: бар с закрытием 18:50 незакрыт все
          пятнадцать минут перерыва;
        * **в тестере и сверке.** Правая граница отрезка начинает зависеть
          от того, была ли сделка в последние две минуты.

        Поэтому источник, который **знает** границу полноты, называет её сам:
        боевой — потому что подписан на поток и получает подтверждения,
        тестер — потому что сам задал отрезок. Знание только **усиливается**:
        берётся `max` от правила по данным и от заявленного момента,
        обрезанного концом суток. Соврать в слабую сторону параметр не может,
        а `None` — сегодняшнее поведение слово в слово.

        ⚠️ `since` и `until` режут **минутки**, а не бары. Если `since`
        не лежит на сетке таймфрейма, первый бар соберётся из огрызка
        интервала — он будет помечен `is_partial`, но существовать будет.
        Границы задаёт вызывающий: обрезать их здесь молча значило бы
        отдавать не тот период, который запросили.

        :param known_until:
            момент, до которого вызывающий **знает**, что минутки полны.
            Действует только на дни без отметки в `data_day`: отметка о
            загрузке и так означает знание до конца суток.
        """
        minutes = self.minutes(symbol, since, until)
        if not minutes:
            return []
        settled = self.settled_days(symbol)
        limit = ensure_msk(until) if until is not None else None
        claimed = ensure_msk(known_until) if known_until is not None else None

        bars: list[Candle] = []
        for day, group in groupby(minutes, key=lambda candle: candle.time.date()):
            of_day = list(group)
            day_end = datetime.combine(
                day + timedelta(days=1), datetime.min.time(), MSK
            )
            if day in settled:
                known = day_end
            else:
                known = of_day[-1].time + _MINUTE
                if claimed is not None:
                    known = max(known, min(day_end, claimed))
            if limit is not None:
                known = min(known, limit)
            bars.extend(
                build_bars(
                    of_day,
                    timeframe,
                    known_until=known,
                    drop_unsettled=drop_unsettled,
                    on_duplicate="error",
                )
            )
        return bars

    def gaps(
        self,
        symbol: str,
        since: datetime | None = None,
        until: datetime | None = None,
        *,
        min_minutes: int = 1,
        crossing_date: bool | None = None,
    ) -> list[Gap]:
        """Разрывы в минутном ряду по данным базы.

        :param crossing_date: `None` — все; `False` — только внутри одного дня;
            `True` — только перешагнувшие сутки. Ночь и выходные дают разрыв
            каждый календарный день, и в общей куче они топят те несколько,
            ради которых счёт и ведётся.
        """
        return find_gaps(
            self.minute_times(symbol, since, until),
            min_minutes=min_minutes,
            crossing_date=crossing_date,
        )

    def missing_minutes(
        self,
        symbol: str,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> int:
        return count_missing_minutes(self.minute_times(symbol, since, until))

    # -- журнал ------------------------------------------------------------

    def write_load_report(self, report: LoadReport, *, now: datetime | None = None) -> int:
        """Записать отчёт о загрузке и найденные разрывы. Возвращает id записи.

        В `data_gap` попадает ровно то, что лежит в `report.gaps`. Догрузка
        кладёт туда **разрывы внутри дня** (`market.sync`): ночной перерыв
        и выходные дают разрыв каждый календарный день, и в журнале они топят
        те несколько, ради которых журнал и ведётся. Их число уходит
        отдельной колонкой `overnight_gaps`.
        """
        at = _to_ts(now or datetime.now(MSK))
        with self._transaction():
            cursor = self._db.execute(
                """
                INSERT INTO data_load
                    (at, symbol, source, requested_from, requested_to, fetched,
                     inserted, updated, kept, duplicates, collapsed,
                     missing_minutes, gap_count, overnight_gaps,
                     pages, requests, retries, first_ts, last_ts, summary)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    at,
                    # Инструмент и источник — тоже текст, и тоже с улицы:
                    # инструмент вводит владелец счёта. Список «эти колонки
                    # чистые» здесь однажды уже оказался неверным.
                    self._clean(report.symbol),
                    self._clean(report.source),
                    report.requested_from.isoformat() if report.requested_from else None,
                    report.requested_to.isoformat() if report.requested_to else None,
                    report.fetched,
                    report.inserted,
                    report.updated,
                    report.kept,
                    report.duplicates,
                    report.collapsed,
                    report.missing_minutes,
                    len(report.gaps),
                    report.overnight_gaps,
                    report.pages,
                    report.requests,
                    report.retries,
                    _to_ts(report.first_time) if report.first_time else None,
                    _to_ts(report.last_time) if report.last_time else None,
                    # ⚠️ Не «свой текст из чисел и дат», как здесь считалось:
                    # `LoadReport.note` собирается в `market.sync` из
                    # `f"{type(error).__name__}: {error}"` и вклеивается
                    # в `summary()`. Сегодня источник один и он без токена,
                    # но `sync_minutes` уже принимает `source` — путь написан
                    # под приход брокерского источника.
                    self._clean(report.summary()),
                ),
            )
            load_id = int(cursor.lastrowid or 0)
            self._db.executemany(
                """
                INSERT OR IGNORE INTO data_gap
                    (symbol, start_ts, end_ts, minutes, crosses_date, detected_at, load_id)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        self._clean(report.symbol),
                        _to_ts(gap.start),
                        _to_ts(gap.end),
                        gap.minutes,
                        int(gap.crosses_date),
                        at,
                        load_id,
                    )
                    for gap in report.gaps
                ],
            )
        return load_id

    def load_log(self, symbol: str | None = None, limit: int = 50) -> list[dict[str, object]]:
        """Последние записи журнала загрузок, свежие первыми."""
        sql = "SELECT * FROM data_load"
        args: list[object] = []
        if symbol is not None:
            sql += " WHERE symbol = ?"
            args.append(symbol)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(limit)
        cursor = self._db.execute(sql, args)
        names: Sequence[str] = [column[0] for column in cursor.description]
        return [dict(zip(names, row)) for row in cursor.fetchall()]

    def gap_log(
        self,
        symbol: str | None = None,
        limit: int = 200,
        *,
        crossing_date: bool | None = None,
    ) -> list[Gap]:
        """Разрывы из журнала — **свежие первыми**, как и записи о загрузках.

        Здесь стояло `ORDER BY start_ts` по возрастанию. При лимите 200
        и трёх сотнях записей читатель получал двести **самых старых** —
        ночные перерывы прошлого сентября, — а дыра внутри торгового окна,
        ради которой порог разрыва и опускали, в выдачу не попадала вовсе.
        Рядом `load_log` всё это время был отсортирован правильно.

        :param crossing_date: `None` — все; `False` — только внутри одного дня;
            `True` — только перешагнувшие сутки. Догрузка ночные разрывы
            в журнал не пишет, но базы прежней сборки их содержат.
        """
        sql = "SELECT start_ts, end_ts, minutes, crosses_date FROM data_gap"
        where: list[str] = []
        args: list[object] = []
        if symbol is not None:
            where.append("symbol = ?")
            args.append(symbol)
        if crossing_date is not None:
            where.append("crosses_date = ?")
            args.append(int(crossing_date))
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY start_ts DESC LIMIT ?"
        args.append(limit)
        return [
            Gap(
                start=_from_ts(int(start)),
                end=_from_ts(int(end)),
                minutes=int(minutes),
                crosses_date=bool(crosses),
            )
            for start, end, minutes, crosses in self._db.execute(sql, args)
        ]

    # -- журналы сделок и решений -------------------------------------------

    def open_journal_session(
        self,
        run: SessionRecord,
        *,
        now: datetime | None = None,
        keep_backtest_sessions: int = BACKTEST_SESSIONS_KEPT,
    ) -> JournalSession:
        """Начать прогон и получить его. Строки журналов ссылаются на него.

        Происхождение (`run.origin`) задаётся здесь и больше не меняется
        никогда: смену отвергает сторож в самой базе. Прогон не бывает
        наполовину боевым, поэтому признак стоит у прогона, а не у каждой
        строки (решение 0011).

        Сразу после создания прогона чистятся **старые прогоны по истории**:
        их хранится последние `keep_backtest_sessions` штук. Боевой журнал
        и симуляция на боевом потоке не чистятся вовсе — они неповторимы.
        Что именно удалено, лежит в `self.pruned_journal`: молча выбрасывать
        записи нельзя, даже воспроизводимые.

        :raises ValueError: `keep_backtest_sessions` меньше единицы —
            это удалило бы и только что открытый прогон.
        """
        if keep_backtest_sessions < 1:
            raise ValueError(
                f"хранить {keep_backtest_sessions} прогонов по истории нельзя: "
                "чистка удалила бы и тот, который сейчас открывается. "
                "Чтобы убрать все, зовите prune_journal(0) отдельно"
            )
        started = ensure_msk(now) if now is not None else datetime.now(MSK)
        # Чистятся ВСЕ текстовые поля, а не только те, куда «может» прийти
        # чужой текст. Список исключений устаревает молча: инструмент
        # владелец счёта вводит руками и вставить туда способен что угодно,
        # а `strategy` и `app_version` завтра начнут собираться из чужих строк.
        #
        # Список полей — один (`_SESSION_TEXT_COLUMNS`), и имена в нём те же,
        # что у `SessionRecord`: поле, заведённое завтра, попадёт и в чистку,
        # и в запись само. Перечисленное руками попало бы туда, куда дописали,
        # а полнота списка теперь проверяется тестом.
        values: dict[str, object] = {
            "origin": run.origin.value,
            "started_at": _to_ts(started),
        }
        for name in _SESSION_TEXT_COLUMNS:
            values[name] = self._clean(str(getattr(run, name)))
        # Имена колонок в запрос подставляются из словаря выше — из нашего
        # же кода, а не из чужого текста. Значения идут параметрами, как
        # везде: подставлять их в текст запроса нельзя (`settings` и `note`
        # приходят от человека).
        columns = ", ".join(values)
        with self._transaction():
            cursor = self._db.execute(
                f"INSERT INTO journal_session ({columns}) "
                f"VALUES ({', '.join('?' * len(values))})",
                tuple(values.values()),
            )
            session_id = int(cursor.lastrowid or 0)
            # ⚠️ Чистка — В ТОЙ ЖЕ транзакции, что и вставка. Раньше она шла
            # после коммита, и её отказ (диск полон, база занята) оставлял
            # прогон без строк и без `finished_at` — то есть неотличимый
            # от аварийно завершённого. Ложный факт ровно там, где человек
            # ищет, что случилось.
            self.pruned_journal = self._prune_journal(keep_backtest_sessions)
            # Прогон читается обратно, а не собирается здесь вторым набором
            # полей. Собранный руками, он разошёлся бы с записанным молча:
            # у колонок прогона одинаковые типы. Прочитанный — это то,
            # что в базе, и путь чтения тот же самый (`_session_of`).
            (row,) = self._db.execute(
                f"SELECT {_SESSION_SELECT} FROM journal_session WHERE id = ?",
                (session_id,),
            )
        return _session_of(row)

    def finish_journal_session(
        self, session_id: int, *, now: datetime | None = None, note: str | None = None
    ) -> bool:
        """Отметить, что прогон закончился. Отвечает, случилось ли закрытие.

        Незакрытый прогон (`finished_at is None`) — это не дефект записи,
        а факт: программу закрыли аварийно, и строки журнала при этом
        остались на месте. Такой прогон видно в списке, и это правильнее,
        чем проставить ему время закрытия задним числом.

        ⚠️ **Неизвестный номер — отказ, а не тихий ноль строк.** Прежде вызов
        с чужим номером проходил молча, и настоящий прогон оставался
        незакрытым навсегда: в журнале он читается как «программу закрыли
        аварийно», то есть ошибка в номере превращается в ложный факт
        о торговом дне.

        Повторное закрытие уже закрытого прогона — не отказ, а `False`:
        завершение программы бывает вызвано дважды, и падать на этом нельзя.
        Время конца при этом **не** переписывается — это сторожит и база.

        ⚠️ **`True` означает «закрыл я», а не «прогон закрыт».** Ответ берётся
        из числа задетых строк, а не из проверки перед `UPDATE`. Между
        проверкой и записью прогон успевает закрыть кто-то ещё — второе
        подключение к тому же файлу или правка снаружи, — и тогда `UPDATE`
        не задевает ни одной строки: в базе стоит чужое время конца и чужая
        заметка, а поданная сюда выброшена. Прежде вызывающему в этом случае
        отвечали `True`, то есть говорили, что записана его.

        ⚠️ `note` ложится в **отдельную** колонку `finish_note` и заметку,
        с которой прогон открыли, не трогает. Прежде здесь стояло
        `SET note = ?`: прогон, открытый с «автозапуск, догрузка 3 дня»,
        после Ctrl+C нёс только «закрыто по Ctrl+C», и условие открытия
        было утрачено безвозвратно. Заметок стало две, и `note` с этой
        правкой переехал в замороженные поля прогона.

        ⚠️ **Закрытие идёт последним действием прогона.** После него дозапись
        отвергает сторож (`journal_*_joins_an_open_run`): закрытый прогон —
        законченное свидетельство. Строку «работа окончена» пишите **до**
        этого вызова, иначе получите отказ на завершении программы.

        :param note: чем прогон кончился. `None` — закрыть молча; так
            и записывается, пустой строкой, а не выдумкой про штатный конец.
        :raises LookupError: прогона с таким номером в журнале нет.
        """
        moment = ensure_msk(now) if now is not None else datetime.now(MSK)
        row = self._db.execute(
            "SELECT finished_at FROM journal_session WHERE id = ?", (session_id,)
        ).fetchone()
        if row is None:
            raise LookupError(
                f"прогона {session_id} в журнале нет, закрывать нечего. "
                "Номер прогона берётся у open_journal_session и живёт "
                "до конца работы: чужой номер здесь означает, что настоящий "
                "прогон останется незакрытым и будет прочитан как аварийный"
            )
        if row[0] is not None:
            return False
        with self._transaction():
            cursor = self._db.execute(
                "UPDATE journal_session SET finished_at = ?, finish_note = ? "
                "WHERE id = ? AND finished_at IS NULL",
                (_to_ts(moment), self._clean(note or ""), session_id),
            )
            # `AND finished_at IS NULL` — не украшение запроса, а условие
            # гонки: оно не даёт переписать чужое закрытие. Ноль задетых
            # строк означает, что прогон закрыли между `SELECT` и `UPDATE`.
            closed = cursor.rowcount == 1
        return closed

    def write_decision(self, session_id: int, record: DecisionRecord) -> int:
        """Записать одну строку журнала решений. Возвращает её id.

        Вход для **боевого** режима: движок отдаёт строку по мере событий,
        и каждая ложится своей транзакцией. При `synchronous = FULL` это
        отдельный сброс на диск на строку — здесь это ровно то, что нужно:
        строк за торговый день десятки, а «запись не теряется при аварийном
        завершении» — пункт приёмки.
        """
        (written,) = self.write_decisions(session_id, (record,))
        return written

    def write_decisions(
        self, session_id: int, records: Iterable[DecisionRecord]
    ) -> list[int]:
        """Записать пачку строк журнала решений. Возвращает их id по порядку.

        Вход для **прогона по истории**: тысячи строк одной транзакцией,
        один сброс на диск вместо тысячи.

        Порядок строк сохраняется и держится на `id`, а не на времени:
        у десяти строк одной свечи время закрытия одно и то же, и сортировка
        по нему перемешала бы их. Секунды у времени хранятся, доли секунды —
        нет; порядку это не мешает по той же причине.

        ⚠️ Сторожа на повтор здесь **нет**, в отличие от сделок. Естественного
        ключа у строки решения не существует: две одинаковые строки в одну
        секунду законны (один и тот же отказ, названный дважды), и правило
        «второй такой не бывает» отвергало бы правду. Цена известна: повтор
        пачки после таймаута удвоит строки журнала решений. Это шум в чтении,
        а не удвоенная прибыль за день, и отвергнутая правдивая строка дороже.

        :raises sqlite3.IntegrityError: прогон уже закрыт — дозапись
            в законченное свидетельство отвергает сторож.
        """
        with self._transaction():
            return self._put_decisions(session_id, records)

    def _put_decisions(
        self, session_id: int, records: Iterable[DecisionRecord]
    ) -> list[int]:
        """Строки журнала решений — **внутри уже открытой** транзакции."""
        written: list[int] = []
        for record in records:
            cursor = self._db.execute(
                """
                INSERT INTO journal_decision (session_id, at, event, reason, level)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    _to_ts(record.at),
                    self._clean(record.event),
                    self._clean(record.reason),
                    DecisionLevel(record.level).value,
                ),
            )
            written.append(int(cursor.lastrowid or 0))
        return written

    def _trade_values(
        self, session_id: int, record: TradeRecord, written_at: int
    ) -> dict[str, object]:
        """Строка сделки по колонкам: имя → значение, готовое к записи.

        Один словарь на три дела: вставка, поиск уже записанной такой же
        и сверка её содержимого. Порядок колонок нигде не участвует — только
        имена, поэтому переставить местами `entry_price` и `exit_price`
        незаметно нельзя.
        """
        return {
            "session_id": session_id,
            "symbol": self._clean(record.symbol),
            "side": TradeSide(record.side).value,
            "volume": float(record.volume),
            "entry_ts": _to_ts(record.entry_time),
            "entry_price": float(record.entry_price),
            # ⚠️ Имя заявки на Э1-5 придёт из ответа брокера, то есть станет
            # чужим текстом. Чистить его позже, когда это случится, — значит
            # не почистить.
            "entry_order_id": self._clean(record.entry_order_id),
            "exit_ts": _to_ts(record.exit_time),
            "exit_price": float(record.exit_price),
            "exit_order_id": self._clean(record.exit_order_id),
            "exit_reason": self._clean(record.exit_reason),
            "gross": float(record.gross),
            "commission": None if record.commission is None else float(record.commission),
            "net": None if record.net is None else float(record.net),
            "ruble_per_point": float(record.ruble_per_point),
            "written_at": written_at,
        }

    def _same_trade_already(self, values: dict[str, object]) -> int | None:
        """Номер строки, в которой эта сделка уже записана. `None` — новой нет.

        Ищется по естественному ключу (`_TRADE_IDENTITY`) — тому же, которым
        сторож `journal_trade_is_written_once` отвергает вторую такую же
        строку. Список колонок один на оба места, поэтому «нашлась» здесь
        и «отвергнет» там — это одно и то же условие.

        ⚠️ Совпадения ключа мало: сверяются **все** остальные колонки, кроме
        времени записи. Ключ грубый по построению (прогон, инструмент,
        сторона, вход, выход), и две строки с одним ключом, но разной ценой —
        это не повтор, а две разные сделки, из которых вторая молча пропала бы.

        :raises ValueError: ключ совпал, содержимое — нет.
        """
        columns = ", ".join(values)
        row = self._db.execute(
            f"SELECT id, {columns} FROM journal_trade WHERE {_TRADE_IDENTITY_WHERE}",
            tuple(values[name] for name in _TRADE_IDENTITY),
        ).fetchone()
        if row is None:
            return None
        stored = dict(zip(values, row[1:], strict=True))
        # Время записи сравнивать нельзя: у повтора оно своё, и совпасть
        # с прежним не должно.
        differs = tuple(
            name
            for name, value in values.items()
            if name != "written_at" and stored[name] != value
        )
        if differs:
            raise ValueError(
                f"сделка {values['symbol']} в прогоне {values['session_id']} уже "
                f"записана строкой {int(row[0])}, но поданная отличается от неё "
                f"полями: {', '.join(differs)}. Вход и выход у них общие, значит "
                "это не повтор пачки, а две разные сделки с одним ключом — "
                "записать вторую поверх первой значило бы потерять одну из них"
            )
        return int(row[0])

    def write_trades(self, session_id: int, records: Iterable[TradeRecord]) -> list[int]:
        """Записать закрытые сделки. Возвращает номер строки на каждую поданную.

        В журнал сделок попадает **закрытая** сделка: у неё есть и вход,
        и выход. Открытая позиция сделкой не является — про неё говорит
        журнал решений строкой «позиция открыта», и она же восстанавливается
        сверкой со счётом после перезапуска.

        ⚠️ **Уже записанная сделка пропускается, соседняя новая — пишется.**
        Правка ревью 03.09.2026; прежде повтор пачки отвергался сторожем
        целиком, вместе с новыми сделками, которые в ней были. Цена прежнего
        поведения считалась в боевом дне: `write_trades` поднимал отказ,
        и единственная запись о сделке на настоящие деньги не появлялась
        вовсе. Отвергнутый дубль виден в отчёте и снимается, пропавшая
        сделка не видна никак.

        Пропуск не молчаливый и не на глазок:

        * повтором считается строка, у которой совпал естественный ключ
          **и** все остальные колонки, кроме времени записи. Совпал ключ,
          а цена нет — это две разные сделки, и вызов отказывает
          (`ValueError`), а не выбирает за владельца счёта, какую потерять;
        * номера пропущенных лежат в `self.repeated_trades` — пачка,
          записавшаяся наполовину, не должна выглядеть как обычная;
        * в ответе на каждую поданную сделку стоит номер её строки —
          у повтора прежний. После возврата **каждая** поданная сделка лежит
          в журнале, и ровно одной строкой.

        Пачка идёт одной транзакцией, поэтому «половина записалась» не бывает
        и здесь: либо все, либо ни одной.

        ⚠️ Сторож `journal_trade_is_written_once` остался и не подменён этой
        проверкой. Проверка вежливая — она стоит на нашем пути; сторож стоит
        на всех, включая правку базы снаружи, и условие у них общее
        (`_TRADE_IDENTITY`).

        ⚠️ **Закрытый прогон отвергается по-прежнему, и сделка пропадает.**
        Это не лечится здесь: куда девать сделку, пришедшую после закрытия
        прогона, — решение вызывающего (открыть новый прогон), а хранилище
        не вправе ни дописать её в законченное свидетельство, ни промолчать.
        Пачка, целиком состоящая из уже записанных сделок, проходит и в
        закрытый прогон: писать нечего.

        :raises ValueError: у поданной сделки ключ совпал с записанной,
            а содержимое разошлось.
        :raises sqlite3.IntegrityError: прогон уже закрыт.
        """
        at = _to_ts(datetime.now(MSK))
        # Отчёт о повторах обнуляется до работы, а не после: отказ посреди
        # пачки не должен оставить в поле след прошлого вызова.
        self.repeated_trades = ()
        with self._transaction():
            written, repeats = self._put_trades(session_id, records, at)
        self.repeated_trades = tuple(repeats)
        return written

    def _put_trades(
        self, session_id: int, records: Iterable[TradeRecord], at: int
    ) -> tuple[list[int], list[int]]:
        """Сделки — **внутри уже открытой** транзакции. Повтор пропускается.

        Отдаёт номер строки на каждую поданную сделку и, отдельно, номера
        тех, что уже лежали (правило — у `write_trades`).
        """
        written: list[int] = []
        repeats: list[int] = []
        for record in records:
            values = self._trade_values(session_id, record, at)
            already = self._same_trade_already(values)
            if already is not None:
                repeats.append(already)
                written.append(already)
                continue
            columns = ", ".join(values)
            cursor = self._db.execute(
                f"INSERT INTO journal_trade ({columns}) "
                f"VALUES ({', '.join('?' * len(values))})",
                tuple(values.values()),
            )
            written.append(int(cursor.lastrowid or 0))
        return written, repeats

    # -- строки прогона симуляции (`market.paper`) --------------------------

    def write_paper_rows(self, session_id: int, rows: PaperRows) -> PaperWritten:
        """Записать пачку строк прогона **одной транзакцией**: всё или ничего.

        Пачка — отметка (с первой пачкой), строки решений, заявки и сделки.
        Половина пачки в базе не бывает: отказ на любой строке откатывает
        все, и вызывающий повторит пачку целиком, не гадая, что из неё легло.

        Сделка, уже лежащая в прогоне, второй строкой не пишется и пачку
        не отвергает — правило и ключ те же, что у `write_trades`
        (`_TRADE_IDENTITY`); сколько отсеяно, сказано в ответе. Решения
        и заявки естественного ключа не имеют (`write_decisions`), и от их
        повтора вызывающего держит его собственный курсор.

        :raises LookupError: прогона с таким номером нет.
        :raises ValueError: прогон повторимый (по истории) — его строки
            не пишутся вовсе, на этом стоит хранение двухсот его прогонов;
            строки поданы без отметки, а отметки в базе нет — прогон
            со строками читался бы как «сделки не записывались»; отметка
            подана снова и с другими границами; сделка с ключом записанной
            и другим содержимым (`_same_trade_already`).
        :raises sqlite3.IntegrityError: прогон уже закрыт — дозапись
            отвергает сторож.
        """
        at = _to_ts(datetime.now(MSK))
        with self._transaction():
            self._refuse_repeatable_run(session_id)
            marked = self._put_mark(session_id, rows.mark)
            if not (marked or self._has_mark(session_id)) and not rows.empty:
                raise ValueError(
                    f"строки прогона {session_id} поданы без отметки «строки "
                    "записаны», а отметки в базе нет: такой прогон читался бы "
                    "как «сделки не записывались». Отметка подаётся с первой пачкой"
                )
            decisions = self._put_decisions(session_id, rows.decisions)
            orders = self._put_orders(session_id, rows.orders)
            trades, repeats = self._put_trades(session_id, rows.trades, at)
        return PaperWritten(
            decisions=len(decisions),
            orders=len(orders),
            trades=len(trades) - len(repeats),
            repeated_trades=len(repeats),
            marked=marked,
        )

    def _refuse_repeatable_run(self, session_id: int) -> None:
        """Отказ, если прогона нет или его можно повторить командой."""
        row = self._db.execute(
            "SELECT origin FROM journal_session WHERE id = ?", (session_id,)
        ).fetchone()
        if row is None:
            raise LookupError(f"прогона {session_id} в журнале нет, писать строки некуда")
        origin = RunOrigin(str(row[0]))
        if not origin.evidence:
            raise ValueError(
                f"прогон {session_id} — {origin.label}: его строки не пишутся. "
                "Он повторяется командой, а двести прогонов со строками — это "
                "сотни мегабайт (`app.runs.RUNS_KEPT`)"
            )

    def _has_mark(self, session_id: int) -> bool:
        return self._db.execute(
            "SELECT 1 FROM journal_run_rows WHERE session_id = ?", (session_id,)
        ).fetchone() is not None

    def _put_mark(self, session_id: int, mark: RunRowsMark | None) -> bool:
        """Отметка «строки записаны». Отвечает, легла ли она сейчас.

        Повтор той же отметки — не отказ, а `False`: пачку повторяют после
        таймаута целиком. Другая граница у того же прогона — отказ: отметка
        одна, и какой из двух верить, из базы не видно.
        """
        if mark is None:
            return False
        wanted = (
            None if mark.kept_since is None else _to_ts(mark.kept_since),
            None if mark.live_from is None else _to_ts(mark.live_from),
        )
        row = self._db.execute(
            "SELECT kept_since, live_from FROM journal_run_rows WHERE session_id = ?",
            (session_id,),
        ).fetchone()
        if row is not None:
            if tuple(row) != wanted:
                raise ValueError(
                    f"отметка строк прогона {session_id} уже лежит с другими "
                    f"границами: {tuple(row)} против поданных {wanted}"
                )
            return False
        self._db.execute(
            "INSERT INTO journal_run_rows (session_id, kept_since, live_from) "
            "VALUES (?, ?, ?)",
            (session_id, *wanted),
        )
        return True

    def _put_orders(self, session_id: int, records: Iterable[OrderRecord]) -> list[int]:
        """Заявки прогона — **внутри уже открытой** транзакции."""
        written: list[int] = []
        for record in records:
            values = self._order_values(session_id, record)
            columns = ", ".join(values)
            cursor = self._db.execute(
                f"INSERT INTO journal_order ({columns}) "
                f"VALUES ({', '.join('?' * len(values))})",
                tuple(values.values()),
            )
            written.append(int(cursor.lastrowid or 0))
        return written

    def _order_values(self, session_id: int, record: OrderRecord) -> dict[str, object]:
        """Заявка по колонкам: имя → значение, готовое к записи.

        Текст чистится **списком** `_ORDER_TEXT_COLUMNS`, а не перечислением
        здесь: колонку, заведённую завтра, достаточно дописать в список,
        а его полноту сверяет тест с самой таблицей.
        """
        values: dict[str, object] = {
            "session_id": session_id,
            "at": _to_ts(record.at),
            "kind": OrderKind(record.kind).value,
            "side": TradeSide(record.side).value,
            "volume": float(record.volume),
            "phase": DecisionPhase(record.phase).value,
        }
        for name in _ORDER_TEXT_COLUMNS:
            values[name] = self._clean(str(getattr(record, name)))
        for name in _ORDER_NUMBERS:
            number = getattr(record, name)
            values[name] = None if number is None else float(number)
        return values

    # -- чтение журналов ----------------------------------------------------

    def journal_sessions(
        self, *, origin: RunOrigin | None = None, limit: int = 50
    ) -> JournalPage[JournalSession]:
        """Прогоны, **свежие первыми**. `origin` сужает до одного вида.

        ⚠️ Обрезка по лимиту **названа** (`JournalPage.truncated`), а не
        оставлена на догадку. Прежде отсюда возвращался список: при пятидесяти
        прогонах в базе и пятидесяти в выдаче пятьдесят первый исчезал молча,
        и список выглядел ровно как полный. Тот же дефект уже закрыт
        у `decisions` и у `trades`, и цена у него та же: выбор по неполному
        числу.

        Читателю, которому полнота не нужна, менять нечего: `JournalPage` —
        последовательность, и длина, перебор, распаковка и обращение
        по номеру работают как у списка.
        """
        sql = [f"SELECT {_SESSION_SELECT}", "FROM journal_session"]
        args: list[object] = []
        if origin is not None:
            sql.append("WHERE origin = ?")
            args.append(origin.value)
        sql.append("ORDER BY id DESC LIMIT ?")
        args.append(_limit_probe(limit))
        rows = list(self._db.execute(" ".join(sql), args))
        truncated = len(rows) > limit
        del rows[limit:]
        return JournalPage(
            rows=tuple(_session_of(row) for row in rows),
            limit=limit,
            truncated=truncated,
        )

    def journal_session(self, session_id: int) -> JournalSession | None:
        """Один прогон по его номеру. `None` — такого прогона нет."""
        row = self._db.execute(
            f"SELECT {_SESSION_SELECT} FROM journal_session WHERE id = ?",
            (session_id,),
        ).fetchone()
        return None if row is None else _session_of(row)

    def _one_run(
        self, *, session_id: int | None, origin: RunOrigin | None, all_runs: bool
    ) -> int | None:
        """К какому прогону сузить чтение. `None` — сужения по прогону нет.

        Правило одно на оба журнала:

        * назван прогон — он и читается;
        * названо происхождение — читаются все прогоны этого происхождения;
          происхождения при этом не смешиваются, а прогоны одного вида
          смешиваются намеренно: боевой день, разорванный перезапуском
          программы, — это по-прежнему один отчёт;
        * сказано `all_runs` — читается всё, что есть, и смешение объявлено
          вслух самим вызовом;
        * не названо ничего — читается **последний** прогон. Умолчанием
          здесь была вся база вперемешку: владелец счёта видел сорок сделок
          вместо четырёх настоящих и от этого числа выбирал объём.

        :raises ValueError: назван и прогон, и `all_runs` — просьба
            противоречива, и любое её толкование было бы догадкой.
        """
        if all_runs and session_id is not None:
            raise ValueError(
                f"нельзя просить сразу прогон {session_id} и все прогоны: "
                "уберите all_runs либо session_id"
            )
        if session_id is not None:
            return session_id
        if origin is not None or all_runs:
            return None
        latest = self._db.execute("SELECT MAX(id) FROM journal_session").fetchone()[0]
        return None if latest is None else int(latest)

    def decisions(
        self,
        *,
        session_id: int | None = None,
        origin: RunOrigin | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = 5000,
        all_runs: bool = False,
    ) -> JournalPage[StoredDecision]:
        """Строки журнала решений — **по порядку записи**, старые первыми.

        ⚠️ Без `session_id`, `origin` и `all_runs` отдаётся **последний
        прогон**, а не вся база: журнал показывается по одному прогону за раз.
        Смешать боевые строки с прогоном по истории можно только назвав
        `all_runs` — разбор в `_one_run` и в решении 0011.

        ⚠️ Ограничение `limit` отсекает **старые** строки, а не свежие:
        выдача берётся с конца и разворачивается. Иначе читатель с лимитом
        получал бы первые пятьсот строк прошлогоднего прогона, а то, ради
        чего он открыл журнал, в выдачу не попадало бы вовсе — ровно этот
        дефект уже был у `gap_log`. Про саму обрезку выдача говорит:
        `JournalPage.truncated`.

        Происхождение приходит вместе со строкой и полем без умолчания:
        прочитать строку, не узнав, боевая она или из прогона, нельзя.
        """
        chosen = self._one_run(
            session_id=session_id, origin=origin, all_runs=all_runs
        )
        sql = [
            "SELECT d.id, d.session_id, s.origin, d.at, d.event, d.reason, d.level",
            "FROM journal_decision AS d",
            "JOIN journal_session AS s ON s.id = d.session_id",
        ]
        where, args = _journal_filter(
            session_id=chosen, origin=origin, since=since, until=until, column="d.at"
        )
        if where:
            sql.append("WHERE " + " AND ".join(where))
        sql.append("ORDER BY d.id DESC LIMIT ?")
        args.append(_limit_probe(limit))
        rows = list(self._db.execute(" ".join(sql), args))
        truncated = len(rows) > limit
        del rows[limit:]
        rows.reverse()
        return JournalPage(
            rows=tuple(
                StoredDecision(
                    id=int(row[0]),
                    session_id=int(row[1]),
                    origin=RunOrigin(str(row[2])),
                    at=_from_ts(int(row[3])),
                    event=str(row[4]),
                    reason=str(row[5]),
                    level=DecisionLevel(str(row[6])),
                )
                for row in rows
            ),
            limit=limit,
            truncated=truncated,
            session_id=chosen,
        )

    def trades(
        self,
        *,
        session_id: int | None = None,
        origin: RunOrigin | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = 5000,
        all_runs: bool = False,
    ) -> JournalPage[StoredTrade]:
        """Закрытые сделки — по порядку записи, старые первыми.

        Отбор по времени идёт по **выходу**: сделка попала в период, если
        в нём она закрылась. Иначе сделка, открытая в пятницу и закрытая
        в понедельник, попадала бы в отчёт за пятницу результатом, которого
        в пятницу ещё не было.

        Сужение до прогона и признак обрезки — как у `decisions`: отчёт
        за день, собранный из сделок двух происхождений вперемешку, и есть
        та цена, ради которой это правило написано.
        """
        chosen = self._one_run(
            session_id=session_id, origin=origin, all_runs=all_runs
        )
        sql = [
            "SELECT t.id, t.session_id, s.origin, t.symbol, t.side, t.volume,",
            "       t.entry_ts, t.entry_price, t.entry_order_id,",
            "       t.exit_ts, t.exit_price, t.exit_order_id, t.exit_reason,",
            "       t.gross, t.commission, t.net, t.ruble_per_point, t.written_at",
            "FROM journal_trade AS t",
            "JOIN journal_session AS s ON s.id = t.session_id",
        ]
        where, args = _journal_filter(
            session_id=chosen,
            origin=origin,
            since=since,
            until=until,
            column="t.exit_ts",
        )
        if where:
            sql.append("WHERE " + " AND ".join(where))
        sql.append("ORDER BY t.id DESC LIMIT ?")
        args.append(_limit_probe(limit))
        rows = list(self._db.execute(" ".join(sql), args))
        truncated = len(rows) > limit
        del rows[limit:]
        rows.reverse()
        return JournalPage(
            rows=tuple(
                StoredTrade(
                    id=int(row[0]),
                    session_id=int(row[1]),
                    origin=RunOrigin(str(row[2])),
                    symbol=str(row[3]),
                    side=TradeSide(str(row[4])),
                    volume=float(row[5]),
                    entry_time=_from_ts(int(row[6])),
                    entry_price=float(row[7]),
                    entry_order_id=str(row[8]),
                    exit_time=_from_ts(int(row[9])),
                    exit_price=float(row[10]),
                    exit_order_id=str(row[11]),
                    exit_reason=str(row[12]),
                    gross=float(row[13]),
                    commission=None if row[14] is None else float(row[14]),
                    net=None if row[15] is None else float(row[15]),
                    ruble_per_point=float(row[16]),
                    written_at=_from_ts(int(row[17])),
                )
                for row in rows
            ),
            limit=limit,
            truncated=truncated,
            session_id=chosen,
        )

    def orders(self, *, session_id: int, limit: int = 5000) -> JournalPage[StoredOrder]:
        """Заявки **одного** прогона по порядку записи, старые первыми.

        Номер прогона обязателен и умолчания не имеет: заявки разных прогонов
        вперемешку — это разбор сделки по чужим заявкам. Происхождение едет
        со строкой обязательным полем (решение 0011 п. 4). Обрезка по лимиту
        отсекает старые строки и названа (`JournalPage.truncated`).
        """
        columns = ", ".join(f"o.{name}" for name in _ORDER_COLUMNS)
        rows = list(self._db.execute(
            f"SELECT o.id, o.session_id, s.origin, {columns} "
            "FROM journal_order AS o "
            "JOIN journal_session AS s ON s.id = o.session_id "
            "WHERE o.session_id = ? ORDER BY o.id DESC LIMIT ?",
            (session_id, _limit_probe(limit)),
        ))
        truncated = len(rows) > limit
        del rows[limit:]
        rows.reverse()
        return JournalPage(
            rows=tuple(_order_of(row) for row in rows),
            limit=limit,
            truncated=truncated,
            session_id=session_id,
        )

    def paper_runs(self, symbols: Iterable[str]) -> tuple[PaperRun, ...]:
        """Прогоны симуляции по кодам инструмента, старые первыми, с отметкой.

        Коды — списком, а не одним: отчёт идёт по инструменту на экране,
        и все его контракты стоят одним рядом (ответ владельца счёта В3).
        Какие коды принадлежат одному инструменту, решает вызывающий
        по таблице контрактов — слой хранения цепочек не знает.

        Порядок — по началу прогона, равные — по номеру: «последний прогон
        дня» выбирается по этому порядку.
        """
        wanted = list(dict.fromkeys(symbols))
        if not wanted:
            return ()
        session = ", ".join(f"s.{name}" for name in _SESSION_COLUMNS)
        marks = ", ".join("?" * len(wanted))
        rows = self._db.execute(
            f"SELECT {session}, m.session_id, m.kept_since, m.live_from, "
            "MAX("
            "  COALESCE((SELECT MAX(at) FROM journal_order WHERE session_id = s.id), 0),"
            "  COALESCE((SELECT MAX(at) FROM journal_decision WHERE session_id = s.id), 0)"
            ") "
            "FROM journal_session AS s "
            "LEFT JOIN journal_run_rows AS m ON m.session_id = s.id "
            f"WHERE s.origin = ? AND s.symbol IN ({marks}) "
            "ORDER BY s.started_at, s.id",
            (RunOrigin.PAPER.value, *wanted),
        )
        width = len(_SESSION_COLUMNS)
        return tuple(
            PaperRun(
                session=_session_of(row[:width]),
                mark=None if row[width] is None else RunRowsMark(
                    kept_since=_maybe_moment(row[width + 1]),
                    live_from=_maybe_moment(row[width + 2]),
                ),
                last_at=_from_ts(int(row[width + 3])) if row[width + 3] else None,
            )
            for row in rows
        )

    # -- остановка робота ---------------------------------------------------

    def put_contracts(
        self, rows: Iterable[ContractRow], *, now: datetime | None = None
    ) -> None:
        """Записать контракты. Известное **не стирается** пустым.

        Пустая дата в строке значит «в этом заходе не узнали», а не «не было».
        Уточнение цепочки по двум последним контрактам не знает начала первого
        из них — и не имеет права стереть начало, которое записал перенос
        всей цепочки. Поэтому каждая дата ложится через `COALESCE`: новое
        значение заменяет старое, пустое оставляет старое на месте.

        Строки не удаляются вовсе: закрытый контракт — история (решение 0061).
        `archived` выводится из конца периода в самом запросе, а `CHECK`
        в схеме не даёт ему разойтись с концом.
        """
        at = _to_ts(now or datetime.now(MSK))

        def day(value: date | None) -> str | None:
            return value.isoformat() if value is not None else None

        values = [
            (
                row.symbol,
                day(row.last_trade_day),
                day(row.active_from),
                day(row.active_to),
                int(row.active_to is not None),
                at,
            )
            for row in rows
        ]
        with self._transaction():
            self._db.executemany(
                """
                INSERT INTO contract (symbol, last_trade_day, active_from,
                                      active_to, archived, checked_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol) DO UPDATE SET
                    last_trade_day = COALESCE(excluded.last_trade_day,
                                              contract.last_trade_day),
                    active_from = COALESCE(excluded.active_from, contract.active_from),
                    active_to = COALESCE(excluded.active_to, contract.active_to),
                    archived = (COALESCE(excluded.active_to, contract.active_to)
                                IS NOT NULL),
                    checked_at = excluded.checked_at
                """,
                values,
            )

    def contracts(self) -> list[ContractRow]:
        """Все контракты таблицы, по коду. Порядок во времени задаёт вызывающий."""

        def day(value: object) -> date | None:
            return date.fromisoformat(str(value)) if value is not None else None

        return [
            ContractRow(
                symbol=str(symbol),
                last_trade_day=day(last),
                active_from=day(since),
                active_to=day(until),
                checked_at=_from_ts(int(checked)),
            )
            for symbol, last, since, until, checked in self._db.execute(
                "SELECT symbol, last_trade_day, active_from, active_to, checked_at "
                "FROM contract ORDER BY symbol"
            )
        ]

    def standing_halt(self) -> tuple[StoredHalt, ...]:
        """Причины остановки, стоящие сейчас, **в порядке появления**.

        Пустой кортеж означает «робот не остановлен», и другого способа
        сказать это здесь нет: остановка без причины — не остановка,
        а невидимый запрет.

        ⚠️ Порядок здесь не для красоты. Снимается **самая ранняя** причина
        (`app/port.py::HistoryPort.resume`, `D-086`): разбираются с того,
        с чего всё началось. `ORDER BY id DESC` снимал бы не ту причину,
        и заметить это можно было бы только по тому, какая надпись осталась
        в окне.
        """
        return tuple(
            _halt_of(row)
            for row in self._db.execute(
                "SELECT id, kind, event, reason, raised_at "
                "FROM robot_halt ORDER BY id"
            )
        )

    def raise_halt(
        self, cause: HaltRecord, *, now: datetime | None = None
    ) -> StoredHalt | None:
        """Поднять причину остановки. `None` — такая уже стоит.

        Правило повтора то же, что в памяти порта (`_Halt.add`), и это
        не совпадение: опрос счёта повторяет заход каждые полминуты и после
        остановки его не прекращает. Сто двадцать одинаковых строк в час
        похоронили бы под собой всё остальное — и в журнале, и здесь.

        Сравнение идёт по **очищенному** тексту, а не по поданному: на диск
        ложится очищенный, и сравнивать надо то, что там лежит. Чистка
        идемпотентна (`market.journal.redact`), поэтому причина, прочитанная
        из базы и поданная обратно, узнаётся как та же самая.

        ⚠️ Текст проходит **ту же** чистку, что и журнал (`_clean`). Причина
        остановки приходит из отказа брокера и уезжает на диск, в резервную
        копию и в файл, который владелец счёта пришлёт в переписку.

        :param now: когда причина поднята. `None` — сейчас, по московским
            часам. Довод существует ради проверок: время «вчера в 11:20»
            иначе не изобразить.
        """
        raised = ensure_msk(now) if now is not None else datetime.now(MSK)
        reason = self._clean(cause.reason)
        with self._transaction():
            standing = self._db.execute(
                "SELECT id FROM robot_halt WHERE reason = ?", (reason,)
            ).fetchone()
            if standing is not None:
                return None
            cursor = self._db.execute(
                "INSERT INTO robot_halt (kind, event, reason, raised_at) "
                "VALUES (?, ?, ?, ?)",
                (
                    cause.kind.value,
                    self._clean(cause.event),
                    reason,
                    _to_ts(raised),
                ),
            )
            # Причина читается обратно, а не собирается здесь вторым набором
            # полей: собранная руками, она разошлась бы с записанной молча.
            # Тот же приём, что у `open_journal_session`.
            (row,) = self._db.execute(
                "SELECT id, kind, event, reason, raised_at FROM robot_halt "
                "WHERE id = ?",
                (int(cursor.lastrowid or 0),),
            )
        return _halt_of(row)

    def lift_halt(self, reason: str) -> bool:
        """Снять названную причину. `False` — такой причины не стояло.

        Снимается **одна названная**, а не всё разом, и вызывающего это
        касается напрямую: причины бывают про разные беды. Дневной лимит
        убытка — про деньги, «исход команды брокеру неизвестен» — про
        позицию, которой программа не знает. Снять их одним движением
        значило бы позволить владельцу счёта согласиться с убытком
        и **заодно**, не читая, снять требование сходить к брокеру
        (`D-086`, аудит 06.09.2026).

        Метода «снять всё» здесь нет намеренно. Он понадобился бы ровно
        одному вызывающему — тому, который ломает правило выше.
        """
        with self._transaction():
            cursor = self._db.execute(
                "DELETE FROM robot_halt WHERE reason = ?", (self._clean(reason),)
            )
        return int(cursor.rowcount or 0) > 0

    # -- журнал команд брокеру (`market.commands`) --------------------------

    def record_broker_command(
        self,
        session_id: int,
        command: BrokerCommand,
        *,
        reason: str = "",
        now: datetime | None = None,
    ) -> StoredCommand:
        """Записать команду **до** отправки. Возврат — только после фиксации.

        Отправку брокеру разрешает возврат отсюда, и ничто другое (план Э4,
        С5). Поэтому метод не знает «тихих» исходов: не записалось — исключение
        наружу, и заявка не уходит. Возврат происходит после `COMMIT`
        (`_transaction`), а `synchronous = FULL` делает зафиксированное
        долговечным: строку видит любое другое соединение с базой и она
        переживает падение программы сразу после возврата.

        Повтор ключа — **отказ**, а не замена и не пропуск. Заменённая строка —
        заявка у брокера, о которой журнал забыл; пропущенная — то же самое,
        только без следа. Последний рубеж — `UNIQUE` ключа и сторож
        `broker_command_is_kept`, который не даёт `INSERT OR REPLACE`.

        :param session_id: прогон, подающий команду. Строка его переживает
            (`_BROKER_TABLES`), но записать команду несуществующему прогону
            нельзя: номер, не выданный базой, ничего не связывает.
        :param reason: причина, с которой команда записана; проходит чистку.
        :param now: момент записи. `None` — сейчас, по московским часам.
        :raises LookupError: прогона с таким номером нет.
        :raises ValueError: команда с этим ключом уже записана.
        :raises sqlite3.Error: база не приняла запись — диск, блокировка,
            сторож. Не перехватывается здесь нигде.
        """
        at = _to_ts(ensure_msk(now) if now is not None else datetime.now(MSK))
        values = self._command_values(session_id, command, reason, at)
        with self._transaction():
            self._refuse_missing_run(session_id)
            if self._command_row(command.client_order_id) is not None:
                raise ValueError(
                    f"команда с ключом {command.client_order_id} уже записана: "
                    "повтор ключа — отказ, а не замена. Новой заявке — новый ключ"
                )
            self._db.execute(
                f"INSERT INTO broker_command ({', '.join(values)}) "
                f"VALUES ({', '.join('?' * len(values))})",
                tuple(values.values()),
            )
            stored = self._stored_command(command.client_order_id)
        return stored

    def _command_values(
        self, session_id: int, command: BrokerCommand, reason: str, at: int
    ) -> dict[str, object]:
        """Команда по колонкам. Текст чистится списком `_COMMAND_TEXT_COLUMNS`."""
        values: dict[str, object] = {
            "session_id": int(session_id),
            "client_order_id": command.client_order_id,
            "action": CommandAction(command.action).value,
            "side": None if command.side is None else CommandSide(command.side).value,
            "volume": command.volume,
            "price": None if command.price is None else float(command.price),
            "target_client_order_id": command.target_client_order_id,
            "at": at,
            "status": CommandStatus.RECORDED.value,
            "status_at": at,
        }
        texts = {
            "order_id": command.order_id,
            "symbol": command.symbol,
            "reason": reason,
            "account": command.account,
        }
        for name in _COMMAND_TEXT_COLUMNS:
            values[name] = self._clean(texts[name])
        return values

    def _refuse_missing_run(self, session_id: int) -> None:
        if self._db.execute(
            "SELECT 1 FROM journal_session WHERE id = ?", (session_id,)
        ).fetchone() is None:
            raise LookupError(
                f"прогона {session_id} в журнале нет: команду брокеру не к чему привязать"
            )

    def _command_row(self, client_order_id: str) -> StoredCommand | None:
        row = self._db.execute(
            f"{_COMMAND_SELECT} WHERE client_order_id = ?", (client_order_id,)
        ).fetchone()
        return None if row is None else _command_of(row)

    def _stored_command(self, client_order_id: str) -> StoredCommand:
        stored = self._command_row(client_order_id)
        if stored is None:
            raise LookupError(f"команды с ключом {client_order_id} в журнале нет")
        return stored

    def broker_command(self, client_order_id: str) -> StoredCommand | None:
        """Команда по её ключу. `None` — такой команды журнал не знает."""
        return self._command_row(client_order_id)

    def set_broker_command_status(
        self,
        client_order_id: str,
        status: CommandStatus,
        *,
        reason: str = "",
        now: datetime | None = None,
    ) -> StoredCommand:
        """Сменить статус команды. Возврат — после фиксации, как у записи.

        * тот же статус — ничего не пишется, возвращается лежащая строка:
          поток статусов повторяет события, и время статуса обязано остаться
          временем, **когда** он наступил;
        * закрытая команда (`CommandStatus.closed`) не меняется вовсе:
          противоречие брокера и журнала — повод остановиться, а не тихо
          переписать свидетельство. То же держит сторож
          `broker_command_closed_is_final`;
        * `recorded` ставит только запись: вернуть команду «в до отправки»
          значило бы объявить, что брокер о ней не слышал.

        :param reason: причина нового статуса — отказ брокера, текст
            исключения. Проходит чистку: в теле ответа сервера бывает токен.
        :raises LookupError: команды с таким ключом журнал не знает.
        :raises ValueError: команда закрыта, или запрошен `recorded`.
        """
        wanted = CommandStatus(status)
        if wanted is CommandStatus.RECORDED:
            raise ValueError(
                f"команда {client_order_id}: статус «записана» ставит только запись"
            )
        at = _to_ts(ensure_msk(now) if now is not None else datetime.now(MSK))
        with self._transaction():
            stored = self._stored_command(client_order_id)
            if stored.status is not wanted:
                if stored.status.closed:
                    raise ValueError(
                        f"команда {client_order_id} закрыта со статусом "
                        f"{stored.status.value}: {wanted.value} поверх неё — "
                        "противоречие с брокером, а не обновление"
                    )
                self._db.execute(
                    "UPDATE broker_command SET status = ?, status_at = ?, reason = ? "
                    "WHERE client_order_id = ?",
                    (wanted.value, at, self._clean(reason), client_order_id),
                )
                stored = self._stored_command(client_order_id)
        return stored

    def open_broker_commands(self) -> tuple[StoredCommand, ...]:
        """Незакрытые команды всех прогонов, в порядке записи.

        Незакрытая — всё, что **не** в закрытом списке (`CommandStatus.closed`),
        а не всё, что в открытом: статус, которого программа не знает
        (записан новой сборкой или руками), попадает сюда и роняет чтение,
        а не исчезает из сверки. Прогон не сужает выдачу: живая заявка
        у брокера живёт поверх прогонов (план Э4, С4).
        """
        marks = ", ".join("?" * len(_CLOSED_STATUS_VALUES))
        return tuple(
            _command_of(row)
            for row in self._db.execute(
                f"{_COMMAND_SELECT} WHERE status NOT IN ({marks}) ORDER BY id",
                _CLOSED_STATUS_VALUES,
            )
        )

    def record_broker_execution(self, execution: BrokerExecution) -> bool:
        """Записать исполнение. `True` — легло сейчас, `False` — уже лежало.

        Повтор события с тем же `executionId` — не вторая сделка: строка одна
        (план Э4 §2.10). Повтор с **другим** содержимым — отказ: какому из двух
        верить, из базы не видно, а сделка, удвоенная или подменённая молча,
        стоит денег. Последний рубеж — `UNIQUE` на ключе в самой таблице.

        Возврат — после фиксации; сбой записи — исключение наружу.

        :raises ValueError: исполнение с этим ключом лежит с другим содержимым.
        """
        values = self._execution_values(execution)
        with self._transaction():
            row = self._db.execute(
                "SELECT " + ", ".join(_EXECUTION_COLUMNS)
                + " FROM broker_execution WHERE execution_id = ?",
                (values["execution_id"],),
            ).fetchone()
            if row is not None and tuple(row) != tuple(values.values()):
                raise ValueError(
                    f"исполнение {values['execution_id']} уже записано с другим "
                    f"содержимым: {tuple(row)} против поданного {tuple(values.values())}"
                )
            if row is None:
                self._db.execute(
                    f"INSERT INTO broker_execution ({', '.join(values)}) "
                    f"VALUES ({', '.join('?' * len(values))})",
                    tuple(values.values()),
                )
        return row is None

    def _execution_values(self, execution: BrokerExecution) -> dict[str, object]:
        """Исполнение по колонкам, в порядке `_EXECUTION_COLUMNS`; текст чищен."""
        values: dict[str, object] = {
            "execution_id": execution.execution_id,
            "client_order_id": execution.client_order_id,
            "volume": int(execution.volume),
            "price": float(execution.price),
            "at": _to_ts(execution.at),
            "commission": None if execution.commission is None else float(execution.commission),
        }
        for name in _EXECUTION_TEXT_COLUMNS:
            values[name] = self._clean(str(values[name]))
        return values

    def broker_executions(self, client_order_id: str) -> tuple[BrokerExecution, ...]:
        """Исполнения одной заявки, в порядке записи."""
        return tuple(
            _execution_of(row)
            for row in self._db.execute(
                "SELECT " + ", ".join(_EXECUTION_COLUMNS)
                + " FROM broker_execution WHERE client_order_id = ? ORDER BY id",
                (self._clean(client_order_id),),
            )
        )

    def robot_fills(
        self, start: datetime, end: datetime, *, account: str
    ) -> tuple[tuple[BrokerExecution, BrokerCommand], ...]:
        """Исполнения робота за `[start, end)` на счёте `account` — с их командами создания.

        Для отделения сделок робота от сделок счёта «С биржи» (решение 0076,
        `app.account_trades.split_by_robot`). Исполнение без команды или
        по команде другого счёта сюда не входит: это не робот этого счёта.
        Порядок — по времени исполнения.
        """
        if start.tzinfo is None or end.tzinfo is None:
            raise ValueError("период исполнений без часового пояса")
        command_columns = ", ".join(f"c.{name}" for name in _COMMAND_COLUMNS)
        rows = self._db.execute(
            "SELECT " + ", ".join(f"e.{name}" for name in _EXECUTION_COLUMNS)
            + f", c.id, {command_columns} "
            "FROM broker_execution AS e "
            "JOIN broker_command AS c ON c.client_order_id = e.client_order_id "
            "WHERE c.account = ? AND c.action = ? AND e.at >= ? AND e.at < ? "
            "ORDER BY e.at, e.id",
            (
                self._clean(account), CommandAction.CREATE.value,
                _to_ts(start), _to_ts(end),
            ),
        )
        width = len(_EXECUTION_COLUMNS)
        return tuple(
            (_execution_of(row[:width]), _command_of(row[width:]).command)
            for row in rows
        )

    def order_fill_times(self) -> tuple[OrderFillTimes, ...]:
        """Подача и исполнения заявок движка по журналу команд — строка на имя в прогоне.

        Только команды создания, у которых есть исполнения: снятие сделки
        не даёт, неисполненная заявка времени сделки не имеет. Для показа
        (время сделки в «Сделках», выход по условной у брокера); торговых
        решений по этим строкам нет.
        """
        return tuple(
            OrderFillTimes(
                session_id=int(row[0]),
                order_id=str(row[1]),
                placed_at=_from_ts(int(row[2])),
                first_at=_from_ts(int(row[3])),
                last_at=_from_ts(int(row[4])),
            )
            for row in self._db.execute(
                "SELECT c.session_id, c.order_id, MIN(c.at), MIN(e.at), MAX(e.at) "
                "FROM broker_command AS c "
                "JOIN broker_execution AS e ON e.client_order_id = c.client_order_id "
                "WHERE c.action = ? GROUP BY c.session_id, c.order_id",
                (CommandAction.CREATE.value,),
            )
        )

    # -- сделки счёта у брокера (`market.account_trades`, решение 0076) ------

    def record_account_trades(self, trades: Sequence[AccountTrade]) -> int:
        """Записать сделки счёта. Возврат — сколько легло новых.

        Сделка, уже лежащая под тем же счётом и номером, второй строки
        не даёт: догрузка по страницам с последней сохранённой сделки
        повторяет её на стыке каждый раз. Повтор внутри одной пачки — так же.
        В `broker_execution` ничего не пишется (0072).

        У лежащей строки дописывается только ГО, и только в пустое
        (26.12.2026): первая запись могла лечь до того, как программа узнала
        ГО на контракт, а перечитывание стыка приносит его следующим заходом.
        Прочие поля лежащей строки не переписываются, пустота не стирает
        записанное.

        Возврат — после фиксации; сбой записи — исключение наружу.
        """
        rows = [self._account_trade_values(trade) for trade in trades]
        if not rows:
            return 0
        names = ", ".join(_ACCOUNT_TRADE_COLUMNS)
        marks = ", ".join("?" * len(_ACCOUNT_TRADE_COLUMNS))
        count = "SELECT COUNT(*) FROM account_trade"
        with self._transaction():
            (before,) = self._db.execute(count).fetchone()
            self._db.executemany(
                f"INSERT INTO account_trade ({names}) VALUES ({marks}) "
                "ON CONFLICT (account, trade_num) DO UPDATE SET "
                # Первое значение ГО — навсегда: ГО на момент сделки (владелец
                # 26.12.2026: «ГО на сейчас или на момент подачи заявки?»).
                # Повторное чтение только дописывает пустое.
                "go = COALESCE(go, excluded.go)",
                rows,
            )
            (after,) = self._db.execute(count).fetchone()
        return int(after) - int(before)

    def _account_trade_values(self, trade: AccountTrade) -> tuple[object, ...]:
        """Сделка по колонкам, в порядке `_ACCOUNT_TRADE_COLUMNS`; текст чищен."""
        values: dict[str, object] = {
            "account": trade.account,
            "trade_num": int(trade.trade_num),
            "order_num": None if trade.order_num is None else int(trade.order_num),
            "ticker": trade.ticker,
            "class_code": trade.class_code,
            "side": CommandSide(trade.side).value,
            "volume": int(trade.volume),
            "price": float(trade.price),
            "at": _to_ts(trade.at),
            "go": _maybe_number(trade.go),
        }
        for name in _ACCOUNT_TRADE_TEXT_COLUMNS:
            if values[name] is not None:
                values[name] = self._clean(str(values[name]))
        return tuple(values[name] for name in _ACCOUNT_TRADE_COLUMNS)

    def account_trades(
        self, start: datetime, end: datetime, *, account: str
    ) -> tuple[AccountTrade, ...]:
        """Сделки счёта за `[start, end)` по времени сделки, по возрастанию.

        Граница полуоткрыта, как у прочих периодов базы: соседние запросы
        стыкуются без пересечения и без пропуска сделки на стыке. При равном
        времени — по номеру сделки биржи.
        """
        return tuple(
            _account_trade_of(row)
            for row in self._db.execute(
                "SELECT " + ", ".join(_ACCOUNT_TRADE_COLUMNS) + " FROM account_trade "
                "WHERE account = ? AND at >= ? AND at < ? ORDER BY at, trade_num",
                (self._clean(account), _to_ts(start), _to_ts(end)),
            )
        )

    def latest_account_trade_at(self, account: str) -> datetime | None:
        """Время последней сохранённой сделки счёта; `None` — сделок нет."""
        (latest,) = self._db.execute(
            "SELECT MAX(at) FROM account_trade WHERE account = ?",
            (self._clean(account),),
        ).fetchone()
        return None if latest is None else _from_ts(int(latest))

    def latest_trade_account(self) -> str | None:
        """Счёт самой поздней сохранённой сделки счёта; `None` — сделок нет.

        Окну без связи (F-004): сделки счёта лежат в базе с прошлых подключений,
        и показывать их можно сразу после запуска, не дожидаясь, пока брокер
        назовёт счёт.
        """
        row = self._db.execute(
            "SELECT account FROM account_trade ORDER BY at DESC, trade_num DESC LIMIT 1"
        ).fetchone()
        return None if row is None else str(row[0])

    def first_live_at(self) -> datetime | None:
        """Начало первого боевого прогона (`origin = 'live'`); `None` — боя не было.

        С этого момента грузятся сделки счёта в первый раз (решение 0076 п. 4).
        Боевой прогон не удаляется ничем (сторож `journal_session_evidence_is_kept`),
        поэтому ответ со временем не сдвигается вперёд.
        """
        (first,) = self._db.execute(
            "SELECT MIN(started_at) FROM journal_session WHERE origin = ?",
            (RunOrigin.LIVE.value,),
        ).fetchone()
        return None if first is None else _from_ts(int(first))

    # -- день счёта (`market.day`, решение 0066 Р7) -------------------------

    def record_opening_funds(self, funds: OpeningFunds) -> OpeningFunds:
        """Записать снимок счёта, если он первый в своей дате. Возврат — счёт на утро.

        Снимки приходят опросом портфеля каждые полминуты. Ложится только
        первый в дате МСК; следующие ничего не меняют, и возвращается лежащий —
        тот, от которого считается день. Перезапуск посреди дня поэтому
        не делает базой дня деньги после утреннего убытка. Так же устроен
        `Engine.on_funds`: база даты — первый снимок, внутри дня она
        не пересчитывается (DOMAIN.md §4).

        Возврат — после фиксации; сбой записи — исключение наружу.
        """
        account = self._clean(funds.account)
        day = funds.day.isoformat()
        margin = funds.margin_per_contract
        with self._transaction():
            self._db.execute(
                "INSERT INTO account_opening "
                "(account, day, at, equity, free, margin_per_contract) "
                "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (account, day) DO NOTHING",
                (
                    account, day, _to_ts(funds.at), float(funds.equity),
                    float(funds.free), None if margin is None else float(margin),
                ),
            )
            stored = self._opening_row(account, day)
        if stored is None:
            raise LookupError(f"счёт на утро {account} за {day} не лёг и не нашёлся")
        return stored

    def opening_funds(self, account: str, day: date) -> OpeningFunds | None:
        """Счёт на утро этой даты. `None` — снимка в эту дату не было."""
        return self._opening_row(self._clean(account), day.isoformat())

    def _opening_row(self, account: str, day: str) -> OpeningFunds | None:
        row = self._db.execute(
            "SELECT account, at, equity, free, margin_per_contract "
            "FROM account_opening WHERE account = ? AND day = ?",
            (account, day),
        ).fetchone()
        if row is None:
            return None
        return OpeningFunds(
            account=str(row[0]),
            at=_from_ts(int(row[1])),
            equity=float(row[2]),
            free=float(row[3]),
            margin_per_contract=_maybe_number(row[4]),
        )

    def executions_day(
        self,
        account: str,
        day: date,
        *,
        ruble_per_point: Mapping[str, float],
        names: OrderNames,
    ) -> TradingDay:
        """День счёта по исполнениям брокера — для боевого движка («факт»).

        Берутся все исполнения счёта до конца `day`: позиция, открытая
        вчера и закрытая сегодня, даёт результат сегодня, и цену входа
        проход находит во вчерашних строках. Сделки «закрыть всё» (сверка
        0020) входят наравне с прочими: у них такие же команда и исполнения.
        Счёт исполнения — счёт его команды. Исполнение без команды или
        по команде без счёта не учитывается и названо в `foreign`.

        Разбор и соответствие счёту движка — шапка `market.day`.

        :param ruble_per_point: рублей за пункт по тикеру.
        :param names: что значат имена заявок движка (`market.day.OrderNames`).
            «Закрыла день» спрашивается у **команд** счёта, а не у исполнений
            (`market.day.entries_closed_date`); вход начинает позицию робота
            заново (`market.day._Replay`, решение 0073).
        :raises ValueError: у тикера с выходом в `day` не назван вес пункта.
        """
        mine = self._clean(account)
        attributed: list[AttributedExecution] = []
        foreign: list[str] = []
        for row in self._db.execute(
            "SELECT " + ", ".join(f"e.{name}" for name in _EXECUTION_COLUMNS)
            + ", c.side, c.symbol, c.order_id, c.account "
            "FROM broker_execution AS e "
            "LEFT JOIN broker_command AS c ON c.client_order_id = e.client_order_id "
            "WHERE e.at < ? ORDER BY e.at, e.id",
            (_to_ts(_day_end(day)),),
        ):
            execution = _execution_of(row[: len(_EXECUTION_COLUMNS)])
            side, symbol, order_id, owner = row[len(_EXECUTION_COLUMNS):]
            if side is None or not owner:
                if ensure_msk(execution.at).date() == day:
                    foreign.append(execution.execution_id)
            elif owner == mine:
                attributed.append(AttributedExecution(
                    execution, CommandSide(str(side)), str(symbol), str(order_id)
                ))
        events = execution_events(
            attributed, ruble_per_point=ruble_per_point, is_take=names.is_take,
            is_entry=names.is_entry, day=day,
        )
        commands = (
            (str(order_id), _from_ts(int(at)))
            for order_id, at in self._db.execute(
                "SELECT order_id, at FROM broker_command "
                "WHERE account = ? AND action = ? AND at < ?",
                (mine, CommandAction.CREATE.value, _to_ts(_day_end(day))),
            )
        )
        built = day_of(
            events, account=account, day=day,
            opening=self.opening_funds(account, day), foreign=tuple(foreign),
        )
        closed = entries_closed_date(commands, day=day, closes_day=names.closes_day)
        return replace(built, entries_closed_date=closed)

    def robot_holding(
        self, account: str, symbol: str, *, is_entry: Callable[[str], bool]
    ) -> RobotHolding:
        """Позиция робота по `symbol` на этом счёте — проигрыш журнала команд (0073, `B-119`).

        Только исполнения по командам робота этого счёта, все — без границы
        по дате: позиция, открытая неделю назад, — тоже позиция робота.
        Исполнения без команды (чужие) сюда не входят. Разбор — `market.day._Replay`.

        Порядок — время исполнения у биржи (`at`), при равенстве — порядок
        записи (`id`): после обрыва исполнения добираются статусом по ключу
        не в порядке времени. Часов программы в `at` нет — исполнение без
        времени биржи встаёт на время предыдущего (`LiveExecutor._exec_at`).
        """
        mine = self._clean(account)
        attributed = [
            AttributedExecution(
                _execution_of(row[: len(_EXECUTION_COLUMNS)]),
                CommandSide(str(row[len(_EXECUTION_COLUMNS)])),
                symbol,
                str(row[len(_EXECUTION_COLUMNS) + 1]),
            )
            for row in self._db.execute(
                "SELECT " + ", ".join(f"e.{name}" for name in _EXECUTION_COLUMNS)
                + ", c.side, c.order_id "
                "FROM broker_execution AS e "
                "JOIN broker_command AS c ON c.client_order_id = e.client_order_id "
                "WHERE c.account = ? AND c.symbol = ? AND c.side IS NOT NULL "
                "ORDER BY e.at, e.id",
                (mine, symbol),
            )
        ]
        return robot_holding(attributed, symbol, is_entry=is_entry)

    def journal_day(
        self,
        session_id: int,
        day: date,
        *,
        account: str | None,
        is_take: Callable[[str], bool],
    ) -> TradingDay:
        """День по журналу сделок прогона — для симуляции («прогноз»).

        Путь тот же, что у `executions_day` (`market.day.day_of`), источник —
        закрытые сделки прогона. Какой прогон спросить, решает `app/`: после
        перезапуска это прежний прогон симуляции, в его журнале и пересчёт
        утра, и живые сделки до закрытия.

        ⚠️ Чего журнал не знает: позиция, открытая и не закрытая к концу
        прогона, сделкой не записана, и комиссии её входа в результате нет.

        :param account: чей счёт на утро приложить; `None` — без него.
        :raises LookupError: прогона с таким номером нет — пустой день вместо
            отказа выдал бы ошибку в номере за «сделок не было».
        """
        if self._db.execute(
            "SELECT 1 FROM journal_session WHERE id = ?", (session_id,)
        ).fetchone() is None:
            raise LookupError(f"прогона {session_id} в журнале нет: дня по нему не собрать")
        trades = [
            TradeRecord(
                symbol=str(row[0]),
                side=TradeSide(str(row[1])),
                volume=float(row[2]),
                entry_time=_from_ts(int(row[3])),
                entry_price=float(row[4]),
                entry_order_id=str(row[5]),
                exit_time=_from_ts(int(row[6])),
                exit_price=float(row[7]),
                exit_order_id=str(row[8]),
                exit_reason=str(row[9]),
                gross=float(row[10]),
                commission=_maybe_number(row[11]),
                net=_maybe_number(row[12]),
                ruble_per_point=float(row[13]),
            )
            for row in self._db.execute(
                "SELECT symbol, side, volume, entry_ts, entry_price, entry_order_id, "
                "exit_ts, exit_price, exit_order_id, exit_reason, gross, commission, "
                "net, ruble_per_point FROM journal_trade "
                "WHERE session_id = ? AND entry_ts < ? ORDER BY id",
                (session_id, _to_ts(_day_end(day))),
            )
        ]
        opening = None if account is None else self.opening_funds(account, day)
        return day_of(
            trade_events(trades, is_take=is_take), account=account, day=day, opening=opening
        )

    # -- объём и чистка -----------------------------------------------------

    def journal_stats(self) -> JournalStats:
        """Сколько в базе журнала: прогонов, строк, сделок и байт.

        Размер — всей базы целиком, а не одного журнала: отдельного числа
        SQLite без расширения `dbstat` не даёт, а придумывать оценку вместо
        измерения здесь незачем.
        """
        sessions = int(
            self._db.execute("SELECT COUNT(*) FROM journal_session").fetchone()[0]
        )
        decisions = int(
            self._db.execute("SELECT COUNT(*) FROM journal_decision").fetchone()[0]
        )
        trades = int(
            self._db.execute("SELECT COUNT(*) FROM journal_trade").fetchone()[0]
        )
        orders = int(
            self._db.execute("SELECT COUNT(*) FROM journal_order").fetchone()[0]
        )
        run_rows = int(
            self._db.execute("SELECT COUNT(*) FROM journal_run_rows").fetchone()[0]
        )
        by_origin = tuple(
            (RunOrigin(str(name)), int(count))
            for name, count in self._db.execute(
                "SELECT origin, COUNT(*) FROM journal_session GROUP BY origin ORDER BY origin"
            )
        )
        pages = int(self._db.execute("PRAGMA page_count").fetchone()[0])
        page_size = int(self._db.execute("PRAGMA page_size").fetchone()[0])
        return JournalStats(
            sessions=sessions,
            decisions=decisions,
            trades=trades,
            sessions_by_origin=by_origin,
            database_bytes=pages * page_size,
            orders=orders,
            run_rows=run_rows,
        )

    def prune_journal(
        self, *, keep_backtest_sessions: int = BACKTEST_SESSIONS_KEPT
    ) -> PruneReport:
        """Убрать старые прогоны **по истории**. Возвращает, сколько убрано.

        Правило одно и оно в трёх словах: **чистится только то, что можно
        повторить**. Прогон по истории повторяется командой — те же свечи
        и те же настройки дадут тот же журнал. Боевой прогон и симуляция
        на боевом потоке видели рынок, которого в базе не осталось, и
        не чистятся вовсе; боевой вдобавок нельзя удалить и напрямую —
        отвергнет сторож в базе.

        :param keep_backtest_sessions: сколько последних прогонов по истории
            оставить. `0` — убрать все.
        :raises ValueError: число отрицательное.
        """
        if keep_backtest_sessions < 0:
            raise ValueError(
                f"хранить {keep_backtest_sessions} прогонов нельзя: число отрицательное"
            )
        with self._transaction():
            return self._prune_journal(keep_backtest_sessions)

    def _prune_journal(self, keep_backtest_sessions: int) -> PruneReport:
        """Чистка **внутри уже открытой** транзакции.

        Отдельный метод, потому что `_transaction` держит транзакцию
        соединения, а не вызова: голый `BEGIN` внутри `BEGIN` даёт
        `cannot start a transaction within a transaction`. Открытие прогона
        обязано чистить в своей транзакции — см. `open_journal_session`.
        """
        victims = _OLD_BACKTEST_SESSIONS
        args = (*_PRUNABLE_ORIGINS, keep_backtest_sessions)
        decisions = int(
            self._db.execute(
                f"SELECT COUNT(*) FROM journal_decision WHERE session_id IN ({victims})",
                args,
            ).fetchone()[0]
        )
        trades = int(
            self._db.execute(
                f"SELECT COUNT(*) FROM journal_trade WHERE session_id IN ({victims})",
                args,
            ).fetchone()[0]
        )
        cursor = self._db.execute(
            f"DELETE FROM journal_session WHERE id IN ({victims})", args
        )
        sessions = int(cursor.rowcount or 0)
        return PruneReport(
            sessions=sessions,
            decisions=decisions,
            trades=trades,
            kept=keep_backtest_sessions,
        )

    def forget_journal_sessions(self, session_ids: Iterable[int]) -> PruneReport:
        """Убрать названные прогоны целиком, со всеми их строками.

        Явное удаление по просьбе человека, а не чистка по расписанию.
        Боевой прогон не удалится и отсюда: сторож в базе отвергнет `DELETE`
        и вся операция откатится — частичного удаления не бывает.

        :raises sqlite3.IntegrityError: среди названных есть боевой прогон.
        """
        wanted = list(dict.fromkeys(int(one) for one in session_ids))
        if not wanted:
            return PruneReport()
        marks = ", ".join("?" * len(wanted))
        decisions = int(
            self._db.execute(
                f"SELECT COUNT(*) FROM journal_decision WHERE session_id IN ({marks})",
                wanted,
            ).fetchone()[0]
        )
        trades = int(
            self._db.execute(
                f"SELECT COUNT(*) FROM journal_trade WHERE session_id IN ({marks})",
                wanted,
            ).fetchone()[0]
        )
        with self._transaction():
            cursor = self._db.execute(
                f"DELETE FROM journal_session WHERE id IN ({marks})", wanted
            )
            sessions = int(cursor.rowcount or 0)
        return PruneReport(sessions=sessions, decisions=decisions, trades=trades)

    def _clean(self, text: str) -> str:
        """Текст, годный для журнала: без токена, ни целиком, ни частично.

        Чистка идёт **на записи**. На чтении она была бы бесполезной: значение
        уже лежало бы на диске, в резервной копии и в файле, который владелец
        счёта пришлёт в переписку.
        """
        return self._sanitize(text)
