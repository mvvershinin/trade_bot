"""Торговое окно и торговый день — по времени ЗАКРЫТИЯ свечи, строго внутри.

Одно правило, из-за которого этот файл существует отдельно
-----------------------------------------------------------
::

    now = час*60 + минута   от времени ЗАКРЫТИЯ свечи
    start == end  → окно не задано, торгуем весь день
    start <  end  → now > start && now < end
    start >  end  → now > start || now < end      (окно через полночь)

Неравенства **строгие**. Свеча, закрывшаяся ровно в 10:05, в окно 10:05–11:00
**не попадает**: первая рабочая пятиминутка — закрывшаяся в 10:10. Ошибка
на один знак здесь не падает, она просто даёт другой список сделок
(PROTOTYPE.md §4, ARCHITECTURE.md §6).

Секунды отбрасываются, и это не небрежность
-------------------------------------------
`now` собирается из **часа и минуты**, секунды и микросекунды в счёт не идут —
дословно как у прототипа. Свеча, закрывшаяся в 10:05:30, даёт `now == 605`,
то есть ровно границу, и в окно 10:05–11:00 не попадает. Сравнение объектов
времени целиком дало бы `10:05:30 > 10:05:00` и пустило бы её внутрь —
это уже другой список сделок. То же и для границ: секунды в `start` и `end`
не читаются.

Почему часовой пояс объявлен здесь заново
-----------------------------------------
`engine/` не импортирует ни один слой, кроме `strategies/` (ARCHITECTURE.md §2),
а МСК живёт в `market/`. Дублирование намеренное и стоит дешевле нарушения
направления зависимостей: смещение Москвы не менялось с 26.10.2014, данных
до этой даты продукт не обрабатывает.

Наивное время (без пояса) — отказ, а не догадка. «Наверное, это уже МСК» —
самый дешёвый способ сдвинуть торговое окно на три часа и не заметить:
сделки останутся, просто станут другими.

Второе, что здесь живёт: какой день торговый
--------------------------------------------
До 05.09.2026 ответ был один — «будни да, выходные нет», и он неверен дважды:
на рабочую субботу робот не выходил, а в праздничный понедельник выходил.
Теперь ответ считается **таблицей правил** `_DAY_RULES`, и её порядок и есть
содержание решения 0038:

1. биржа сказала «не работает» — нет, и отметка «торгуем» этого не отменяет;
2. на эту дату есть разовое дополнительное время — да, пока оно есть, даже
   на снятый владельцем день (решение 0075, ответ 25.12.2026);
3. владелец счёта пометил «не торгуем» — нет;
3а. на эту дату владелец счёта убрал всё время — плановое и повторяющееся,
   а разового нет — нет: день без единого окна торговым не бывает
   (решение 0075, п. 10);
4. владелец счёта пометил «торгуем» — да, хоть это и суббота;
5. биржа сказала «рабочий день» — да, хоть это и суббота (перенос);
6. суббота или воскресенье при выключенной торговле в выходные — нет;
7. остальное — да.

Отсюда главное свойство, которое легко потерять перестановкой двух строк:
**биржа только запрещает.** Заставить торговать может владелец счёта отметкой
или разовым временем на дату, или обычное правило будней, но не она.
Порядок сверяется тестом с документом
(`.docs/plans/F-002-calendar-of-non-working-days.md`).

Оба набора отметок пусты по умолчанию, и это в точности прототип: на пустом
календаре стоит сверка, 127 сделок из 127.

Третье: окна даты (решение 0075)
--------------------------------
Плановое время плюс дополнительное — `windows_of_day`: повторяющиеся
и разовые этой даты, по порядку, пересекающиеся **и стыкующиеся** слиты
в одно (иначе на стыке выход и вход — две комиссии впустую). Каждое
слитое окно — обычный `TradingWindow` со строгими границами по закрытию
свечи. Без дополнительного времени окно даты одно — плановое, и ответы
`window_at` дословно те же, что у `TradingWindow.running_at`.

Плановое или повторяющееся время можно **убрать на одну дату**
(`SkippedWindow`, решение 0075, п. 10): оно снимается с этой даты **до**
слияния, по совпадению начала и конца. Не осталось ни одного окна — день
не торговый, и решает это то же правило дня (`DayRule.ALL_SKIPPED`).
"""

from __future__ import annotations

import enum
import functools
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone

__all__ = [
    "MSK",
    "DayMarks",
    "NO_MARKS",
    "DayRule",
    "DayVerdict",
    "ExtraWindow",
    "SkippedWindow",
    "TradingWindow",
    "WindowDay",
    "WorkingHours",
    "minutes_of_day",
    "in_moscow",
    "is_trading_day",
    "day_verdict",
    "verdict_of_day",
    "extra_windows_for",
    "extra_windows_label",
    "extra_windows_refusal",
    "skipped_windows_label",
    "window_ahead",
    "window_at",
    "windows_of_day",
]

#: Московское время: фиксированный UTC+3 (см. пояснение в шапке модуля).
MSK = timezone(timedelta(hours=3), "MSK")


def in_moscow(moment: datetime) -> datetime:
    """Момент в МСК. Наивное время не принимается.

    :raises ValueError: время без часового пояса.
    """
    if not isinstance(moment, datetime):
        raise TypeError(f"ожидается datetime, получено {moment!r}")
    if moment.tzinfo is None or moment.tzinfo.utcoffset(moment) is None:
        raise ValueError(
            f"время без часового пояса: {moment!r}. Торговое окно считается "
            "по московскому времени; наивный момент молча сдвинул бы окно "
            "на разницу поясов, и список сделок стал бы другим"
        )
    return moment.astimezone(MSK)


def minutes_of_day(value: time | datetime) -> int:
    """Минуты от полуночи: `час*60 + минута`. Секунды отбрасываются.

    Дословно `Minutes(hour, minute)` прототипа. Отбрасывание секунд —
    часть правила, а не упрощение: см. шапку модуля.
    """
    return value.hour * 60 + value.minute


#: Названия дней недели для фраз журнала. Порядок — `datetime.weekday()`.
_WEEKDAYS = (
    "понедельник", "вторник", "среда", "четверг", "пятница",
    "суббота", "воскресенье",
)


@dataclass(frozen=True, slots=True)
class DayMarks:
    """Ответы про **конкретные календарные дни**: дата → торговый день или нет.

    Одна форма на два разных источника, и это не экономия: складывать волю
    владельца счёта и факт про биржу в один набор нельзя (решение 0038),
    поэтому наборов два, а форма у них общая. Кто чей — видно на месте
    хранения (`EngineSettings.calendar` и `EngineSettings.exchange_days`),
    а не по содержимому.

    Неизменяемо и хешируемо: лежит внутри `EngineSettings`, у которого
    `frozen=True`, а значит есть и `__hash__`. Словарь внутри отнял бы его
    молча — до первого `hash(settings)`.

    ⚠️ `datetime` — подкласс `date`, и `datetime(2026, 6, 12, 10, 5)` в наборе
    **никогда** не совпадёт с `date(2026, 6, 12)`: отметка выглядела бы
    поставленной и не работала. Поэтому момент времени здесь — громкий отказ,
    а не приведение к дате: приводить пришлось бы в чьём-то поясе, а «в чьём»
    — это ровно тот вопрос, из-за которого торговое окно уезжает на три часа.
    """

    #: Пары «дата → торгуем ли», отсортированные по дате и без повторов.
    #: Нормализуются в `__post_init__`: два набора с одними и теми же днями
    #: в разном порядке обязаны быть равны, иначе `changes_from` напишет
    #: в журнал изменение, которого не было.
    items: tuple[tuple[date, bool], ...] = ()

    def __post_init__(self) -> None:
        seen: dict[date, bool] = {}
        for item in self.items:
            if not isinstance(item, tuple) or len(item) != _PAIR:
                raise TypeError(
                    f"отметка календаря — пара «дата, торгуем ли», получено {item!r}"
                )
            day, trading = item
            if isinstance(day, datetime) or not isinstance(day, date):
                raise TypeError(
                    f"день календаря — datetime.date, получено {day!r}. Момент "
                    "времени сюда не годится: он не совпадёт ни с одной датой, "
                    "и отметка молча перестанет работать"
                )
            if not isinstance(trading, bool):
                raise TypeError(
                    f"отметка дня {day:%d.%m.%Y} — «да» или «нет», "
                    f"получено {trading!r}"
                )
            if day in seen and seen[day] != trading:
                raise ValueError(
                    f"день {day:%d.%m.%Y} помечен дважды и по-разному. "
                    "Какой из двух ответов верен, программа не знает"
                )
            seen[day] = trading
        object.__setattr__(self, "items", tuple(sorted(seen.items())))

    @classmethod
    def of(cls, marks: Mapping[date, bool] | Iterable[tuple[date, bool]]) -> DayMarks:
        """Набор из словаря или из пар. Порядок и повторы приводит `__post_init__`."""
        pairs = marks.items() if isinstance(marks, Mapping) else marks
        return cls(tuple(pairs))

    def answer(self, day: date) -> bool | None:
        """Что сказано про этот день. `None` — про него не сказано ничего."""
        for marked, trading in self.items:
            if marked == day:
                return trading
        return None

    def as_dict(self) -> dict[date, bool]:
        """Копия словарём — для окна и для перекладки. Сам набор неизменяем."""
        return dict(self.items)

    def __len__(self) -> int:
        return len(self.items)

    def __bool__(self) -> bool:
        return bool(self.items)

    @property
    def label(self) -> str:
        """Для журнала: «нет» или перечисление дней, длинное — с числом.

        Полный список из тридцати дат в строке «Настройки изменены» никто
        не прочтёт, поэтому длинный набор печатается началом и числом. Число
        обязательно: «и ещё» без него означало бы, что изменение видно
        не полностью и насколько — неизвестно.
        """
        if not self.items:
            return "нет"
        shown = [
            f"{day:%d.%m.%Y} {'торгуем' if trading else 'не торгуем'}"
            for day, trading in self.items[:_SHOWN_DAYS]
        ]
        if len(self.items) <= _SHOWN_DAYS:
            return ", ".join(shown)
        rest = len(self.items) - _SHOWN_DAYS
        return ", ".join(shown) + f" и ещё {rest} (всего {len(self.items)})"


#: Сколько дней печатается в строке журнала целиком.
_SHOWN_DAYS = 4

#: Длина пары «дата → торгуем ли». Отдельным именем этого требует линтер,
#: и он прав: голая двойка в проверке длины ничего не объясняет.
_PAIR = 2

#: Первый выходной день недели по `datetime.weekday()` — суббота.
_FIRST_WEEKEND_DAY = 5

#: Пустой набор отметок: «про дни ничего не сказано». Отдельным именем,
#: потому что значение по умолчанию у довода вычисляется один раз, и общий
#: неизменяемый набор здесь честнее нового объекта на каждый вызов.
NO_MARKS = DayMarks()


class DayRule(enum.Enum):
    """Правило, по которому решено про день. Значение — ключ строки журнала.

    Ключ попадает в `writer.quiet(f"outside-{...}")`, то есть решает, будет ли
    новая строка в журнале решений или повтор прежней. Поэтому «биржа закрыта»
    и «вы пометили день нерабочим» — разные ключи: одинаковый склеил бы два
    разных события в одно.
    """

    EXCHANGE_CLOSED = "exchange_closed"
    EXTRA_ONCE = "extra_once"
    OWNER_OFF = "owner_off"
    ALL_SKIPPED = "all_skipped"
    OWNER_ON = "owner_on"
    EXCHANGE_OPEN = "exchange_open"
    WEEKEND = "weekend"
    ORDINARY = "ordinary"


@dataclass(frozen=True, slots=True)
class DayVerdict:
    """Торговый ли это день, по какому правилу и как сказать это человеку."""

    day: date
    trading: bool
    rule: DayRule
    why: str


@dataclass(frozen=True, slots=True)
class _Day:
    """Всё, что известно про день, — довод правил ниже."""

    day: date
    trade_in_weekend: bool
    #: Что сказал владелец счёта. `None` — ничего не говорил.
    owner: bool | None
    #: Что сказала биржа. `None` — не знаем, и это НЕ «закрыто»
    #: (`broker/schedule.py`, решение 2).
    exchange: bool | None
    #: Разовое дополнительное время этой даты (решение 0075). Повторяющееся
    #: сюда не входит: оно действует только в торговые дни и само день
    #: торговым не делает.
    once: tuple[ExtraWindow, ...] = ()
    #: На эту дату владелец счёта убрал всё время, и окон у даты не осталось
    #: (`SkippedWindow`, решение 0075, п. 10). Считает `verdict_of_day`.
    bare: bool = False

    @property
    def named(self) -> str:
        """«12.06.2026, пятница» — начало каждой фразы про этот день."""
        return f"{self.day:%d.%m.%Y}, {_WEEKDAYS[self.day.weekday()]}"

    @property
    def weekend(self) -> bool:
        """Суббота или воскресенье по календарю — без учёта чьих-либо отметок."""
        return self.day.weekday() >= _FIRST_WEEKEND_DAY


def _exchange_closed(day: _Day) -> str | None:
    if day.exchange is not False:
        return None
    if day.once:
        return (
            f"{day.named}: биржа в этот день не работает. Разовое время "
            f"{_spans(day.once)} не действует — заявку принимать некому"
        )
    if day.owner is True:
        # Решение 0038, следствие 3: расхождение объясняется словами.
        # Молчаливое подчинение бирже читается как поломка программы.
        return (
            f"{day.named}: биржа в этот день не работает. Вы пометили день "
            "торговым, но отметка сильнее биржи не бывает — заявку принимать "
            "некому"
        )
    return f"{day.named}: биржа в этот день не работает"


def _extra_once(day: _Day) -> str | None:
    """Разовое время делает день торговым, пока оно есть (ответ владельца 25.12.2026).

    Правило, а не отметка календаря: удалили время — день снова такой,
    каким был, без второго действия владельца счёта. Стоит выше его отметки
    «не торгуем» (0075, п. 3: добавленное на снятый день делает его торговым)
    и ниже закрытой биржи — та сильнее всех.
    """
    if not day.once:
        return None
    added = f"на этот день добавлено разовое время {_spans(day.once)}"
    if day.owner is False:
        return (
            f"{day.named}: вы снимали этот день с торговли, но {added} — "
            "пока оно есть, день торговый"
        )
    if day.weekend:
        return f"{day.named}: обычно выходной, но {added} — пока оно есть, день торговый"
    return f"{day.named}: {added}"


def _spans(windows: tuple[ExtraWindow, ...]) -> str:
    """«18:00–19:00, 20:00–21:00» — часы разового времени для фраз про день."""
    return ", ".join(f"{window.start:%H:%M}–{window.end:%H:%M}" for window in windows)


def _owner_off(day: _Day) -> str | None:
    if day.owner is not False:
        return None
    if day.exchange is True:
        return (
            f"{day.named}: вы пометили этот день нерабочим. Биржа работает, "
            "но ваше решение сильнее — робот не торгует"
        )
    return f"{day.named}: вы пометили этот день нерабочим — робот не торгует"


def _all_skipped(day: _Day) -> str | None:
    """Всё время даты убрано — окон нет, день не торговый (решение 0075, п. 10).

    Стоит выше отметки «торгуем»: день, помеченный торговым, но без единого
    окна, торговым быть не может — робот в него всё равно не войдёт, а позиция,
    оставленная на такой день, жила бы без окна, в котором её закрыть.
    """
    if not day.bare:
        return None
    return f"{day.named}: на эту дату всё время убрано — робот не торгует"


def _owner_on(day: _Day) -> str | None:
    if day.owner is not True:
        return None
    if day.weekend:
        return f"{day.named}: обычно выходной, но вы пометили день торговым"
    return f"{day.named}: вы пометили этот день торговым"


def _exchange_open(day: _Day) -> str | None:
    if day.exchange is not True:
        return None
    if day.weekend:
        return f"{day.named}: биржа объявила день рабочим — перенос выходного"
    return f"{day.named}: биржа объявила день рабочим"


def _weekend(day: _Day) -> str | None:
    if day.trade_in_weekend or not day.weekend:
        return None
    # ⚠️ Фраза дословно та же, что была до появления календаря: на ней стоят
    # строки журнала и сторожа, а менять текст заодно с поведением — верный
    # способ не понять потом, что именно изменилось.
    return (
        f"{day.day:%d.%m.%Y} — {_WEEKDAYS[day.day.weekday()]}, "
        "торговля в выходные выключена"
    )


def _ordinary(day: _Day) -> str | None:
    return f"{day.named} — обычный торговый день"


#: **Порядок правил — это данные, а не последовательность `if`.** Первое
#: подошедшее решает; каждое отвечает фразой или `None` («правило не про этот
#: день»). Порядок проверяется тестом по документу
#: (`.docs/plans/F-002-calendar-of-non-working-days.md`), потому что он и есть
#: содержание решения 0038: биржа запрещает сильнее всех и **только
#: запрещает**, заставить торговать она не может — заставляет либо владелец
#: счёта отметкой или разовым временем на дату, либо обычное правило будней.
_DAY_RULES: tuple[tuple[DayRule, bool, Callable[[_Day], str | None]], ...] = (
    (DayRule.EXCHANGE_CLOSED, False, _exchange_closed),
    (DayRule.EXTRA_ONCE, True, _extra_once),
    (DayRule.OWNER_OFF, False, _owner_off),
    (DayRule.ALL_SKIPPED, False, _all_skipped),
    (DayRule.OWNER_ON, True, _owner_on),
    (DayRule.EXCHANGE_OPEN, True, _exchange_open),
    (DayRule.WEEKEND, False, _weekend),
    (DayRule.ORDINARY, True, _ordinary),
)


def verdict_of_day(
    day: date,
    *,
    trade_in_weekend: bool,
    calendar: DayMarks = NO_MARKS,
    exchange: DayMarks = NO_MARKS,
    hours: WorkingHours | None = None,
) -> DayVerdict:
    """Решение про календарный день: торгуем ли, по какому правилу и почему.

    :param calendar: отметки владельца счёта — его воля, снимается им же.
    :param exchange: что сказала биржа. **Только запрещает**: «рабочий день»
        отсюда отменяет выходной по календарю, но не отменяет отметку
        владельца счёта «не торгуем» (решение 0038, следствие 4).
    :param hours: время работы из настроек целиком (`WorkingHours`,
        решение 0075). Из дополнительного читается только разовое этой даты:
        оно делает день торговым, пока есть. Убрано на дату всё время —
        плановое и повторяющееся, а разового нет (п. 10) — день не торговый.
        `None` по умолчанию — вызовы без него отвечают как до 0075.

    Оба набора пусты по умолчанию — и это ровно поведение прототипа:
    суббота с воскресеньем при выключенной торговле в выходные, все прочие
    дни торговые. На этом умолчании стоит сверка, 127 сделок из 127.
    """
    if isinstance(day, datetime) or not isinstance(day, date):
        raise TypeError(
            f"день — datetime.date, получено {day!r}. Момент времени приводит "
            "к дате `day_verdict`, и приводит его в МСК"
        )
    context = _Day(
        day=day,
        trade_in_weekend=trade_in_weekend,
        owner=calendar.answer(day),
        exchange=exchange.answer(day),
        once=() if hours is None else tuple(
            window for window in hours.extra if window.day == day
        ),
        bare=hours is not None and not hours.left_on(day),
    )
    for rule, trading, speak in _DAY_RULES:
        why = speak(context)
        if why is not None:
            return DayVerdict(day=day, trading=trading, rule=rule, why=why)
    raise AssertionError(  # pragma: no cover — последнее правило отвечает всегда
        "ни одно правило дня не подошло: последнее обязано отвечать всегда"
    )


def day_verdict(
    closes_at: datetime,
    *,
    trade_in_weekend: bool,
    calendar: DayMarks = NO_MARKS,
    exchange: DayMarks = NO_MARKS,
    hours: WorkingHours | None = None,
) -> DayVerdict:
    """То же, но от свечи. День берётся от времени ЗАКРЫТИЯ, приведённого к МСК.

    ⚠️ Приведение обязательно. Голый `.date()` дал бы день того пояса,
    в котором момент пришёл: свеча, закрывшаяся 12.06 в 00:30 МСК, в UTC
    приходится на 11.06 — и отметка календаря сработала бы на сутки раньше
    или не сработала вовсе.
    """
    return verdict_of_day(
        in_moscow(closes_at).date(),
        trade_in_weekend=trade_in_weekend,
        calendar=calendar,
        exchange=exchange,
        hours=hours,
    )


def is_trading_day(
    closes_at: datetime,
    *,
    trade_in_weekend: bool,
    calendar: DayMarks = NO_MARKS,
    exchange: DayMarks = NO_MARKS,
    hours: WorkingHours | None = None,
) -> bool:
    """Торговый ли день у свечи. День берётся от времени ЗАКРЫТИЯ, в МСК.

    Короткий ответ там, где причина не нужна; причина — у `day_verdict`,
    и считается она тем же самым набором правил. Второй реализации правила
    торгового дня в программе нет.

    Прототип умеет только «выходные или нет», и при пустых наборах отметок
    эта функция ведёт себя ровно так же (PROTOTYPE.md §4). Производственный
    календарь у него не учитывается вовсе — то есть на рабочую субботу он
    не выходит, а в праздничный понедельник выходит. Оба случая чинятся
    отметками, а не догадкой: список праздников, вкомпилированный в программу,
    устарел бы молча (решение 0038, следствие 5).
    """
    return day_verdict(
        closes_at,
        trade_in_weekend=trade_in_weekend,
        calendar=calendar,
        exchange=exchange,
        hours=hours,
    ).trading


@dataclass(frozen=True, slots=True)
class TradingWindow:
    """Часы внутри дня, когда робот может открывать позиции.

    Умолчание — из ТЗ и DOMAIN.md §4 (10:05–11:00 МСК), а не из прототипа
    (у того 09:30–11:30). Цифры ТЗ — результат подбора **на том же отрезке**,
    на котором проверялись; это подгонка, и она проговорена вслух
    (PROTOTYPE.md §1). При сверке с прототипом окно задаётся явно с обеих
    сторон, умолчания не используются.
    """

    start: time = time(10, 5)
    end: time = time(11, 0)

    def __post_init__(self) -> None:
        for name in ("start", "end"):
            value = getattr(self, name)
            if not isinstance(value, time):
                raise TypeError(
                    f"граница торгового окна `{name}` — datetime.time, "
                    f"получено {value!r}"
                )
            if value.tzinfo is not None:
                raise ValueError(
                    f"граница торгового окна `{name}` задана с часовым поясом "
                    f"({value!r}). Окно — это часы внутри московского дня, "
                    "а не момент времени"
                )

    @property
    def whole_day(self) -> bool:
        """Окно не задано: начало равно концу — торгуем весь день."""
        return minutes_of_day(self.start) == minutes_of_day(self.end)

    @property
    def over_midnight(self) -> bool:
        """Окно переходит через полночь: начало позже конца."""
        return minutes_of_day(self.start) > minutes_of_day(self.end)

    def contains(self, closes_at: datetime) -> bool:
        """Свеча, закрывшаяся в этот момент, попадает в окно.

        Три случая границ и строгие неравенства — дословно PROTOTYPE.md §4.
        """
        now = minutes_of_day(in_moscow(closes_at))
        start = minutes_of_day(self.start)
        end = minutes_of_day(self.end)
        if start == end:
            return True
        if start < end:
            return now > start and now < end
        return now > start or now < end

    @property
    def label(self) -> str:
        """Подпись для журнала: `10:05–11:00` или «весь день»."""
        if self.whole_day:
            return "весь день"
        return f"{self.start:%H:%M}–{self.end:%H:%M}"

    def running_at(self, at: datetime) -> WindowDay | None:
        """Какое окно идёт в этот момент: дата открытия и границы. Вне окна — `None`.

        Попадание — тем же `contains`, со строгими неравенствами. Дата —
        та, в которую окно **открылось**: у окна через полночь свеча 00:30
        принадлежит окну, открывшемуся накануне. Окно «весь день» — это
        календарная дата.
        """
        if not self.contains(at):
            return None
        moment = in_moscow(at)
        opened = moment.date()
        if self.over_midnight and minutes_of_day(moment) < minutes_of_day(self.end):
            opened -= timedelta(days=1)
        return WindowDay(opened=opened, window=self)


@dataclass(frozen=True, slots=True)
class ExtraWindow:
    """Дополнительное время торговли сверх планового (решение 0075).

    `day` задан — «один раз», только эта дата; `None` — «повторять по рабочим
    дням», каждый торговый день календаря, прошлые тоже: прогон на истории
    отвечает на тот же вопрос, что бой. Только внутри суток: начало раньше
    конца, через полночь и «весь день» не бывает — у такого окна нет
    однозначного слияния с плановым.
    """

    start: time
    end: time
    day: date | None = None

    def __post_init__(self) -> None:
        for name in ("start", "end"):
            value = getattr(self, name)
            if not isinstance(value, time):
                raise TypeError(
                    f"граница дополнительного времени `{name}` — datetime.time, "
                    f"получено {value!r}"
                )
            if value.tzinfo is not None:
                raise ValueError(
                    f"граница дополнительного времени `{name}` задана с часовым "
                    f"поясом ({value!r}): это часы внутри московского дня"
                )
        if self.day is not None and (
            not isinstance(self.day, date) or isinstance(self.day, datetime)
        ):
            raise TypeError(f"дата дополнительного времени — datetime.date, получено {self.day!r}")
        if minutes_of_day(self.start) >= minutes_of_day(self.end):
            raise ValueError(
                f"дополнительное время {self.start:%H:%M}–{self.end:%H:%M}: начало "
                "должно быть раньше конца, через полночь оно не задаётся"
            )

    @property
    def label(self) -> str:
        """Подпись для журнала: «18:00–19:00 по рабочим дням» или «… 28.12.2026»."""
        span = f"{self.start:%H:%M}–{self.end:%H:%M}"
        if self.day is None:
            return f"{span} по рабочим дням"
        return f"{span} {self.day:%d.%m.%Y}"


@dataclass(frozen=True, slots=True)
class SkippedWindow:
    """Время, убранное на одну дату (решение 0075, п. 10; просьба владельца 25.12.2026).

    Убирает с даты `day` плановое время или повторяющееся дополнительное
    (`ExtraWindow.day is None`) с теми же началом и концом — **до** слияния
    окон даты. Разовое время этой даты так не убирается: оно просто
    удаляется. Узнаётся время по часам, а не по роли: плановое, сдвинутое
    в настройках на другие часы, с этой отметкой больше не совпадает
    и действует снова.

    Начало и конец не проверяются на порядок: плановое бывает «весь день»
    и через полночь, и убрать его на дату можно так же.
    """

    day: date
    start: time
    end: time

    def __post_init__(self) -> None:
        if isinstance(self.day, datetime) or not isinstance(self.day, date):
            raise TypeError(f"дата убранного времени — datetime.date, получено {self.day!r}")
        for name in ("start", "end"):
            value = getattr(self, name)
            if not isinstance(value, time):
                raise TypeError(
                    f"граница убранного времени `{name}` — datetime.time, получено {value!r}"
                )
            if value.tzinfo is not None:
                raise ValueError(
                    f"граница убранного времени `{name}` задана с часовым поясом "
                    f"({value!r}): это часы внутри московского дня"
                )

    @property
    def span(self) -> tuple[time, time]:
        """Начало и конец — то, по чему узнаётся убранное время."""
        return (self.start, self.end)

    @property
    def label(self) -> str:
        """Подпись для журнала: «09:30–11:30 убрано на 25.12.2026»."""
        return f"{TradingWindow(self.start, self.end).label} убрано на {self.day:%d.%m.%Y}"


def skipped_windows_label(skipped: tuple[SkippedWindow, ...]) -> str:
    """Для журнала и снимка прогона: «нет» или перечисление по порядку."""
    if not skipped:
        return "нет"
    return ", ".join(window.label for window in skipped)


def _removed_on(day: date, skipped: tuple[SkippedWindow, ...]) -> frozenset[tuple[time, time]]:
    """Часы, убранные с этой даты: множество пар «начало, конец»."""
    return frozenset(window.span for window in skipped if window.day == day)


def _skipped(day: date, window: TradingWindow, skipped: tuple[SkippedWindow, ...]) -> bool:
    """Окно с этими часами убрано с этой даты."""
    return (window.start, window.end) in _removed_on(day, skipped)


@dataclass(frozen=True, slots=True)
class WorkingHours:
    """Время работы целиком: плановое, дополнительное и убранное на даты (0075).

    Объект-параметр правила дня (`verdict_of_day`): три набора, нужные ему
    только вместе. Убранное время узнаётся по часам планового и повторяющегося,
    и порознь его передать нельзя — было бы с чем не сравнить.
    """

    planned: TradingWindow
    extra: tuple[ExtraWindow, ...] = ()
    skipped: tuple[SkippedWindow, ...] = ()

    def left_on(self, day: date) -> bool:
        """Осталось ли у даты хоть одно окно после убранного времени.

        Без слияния: слияние пустоту не создаёт и не убирает, а отказа
        `extra_windows_refusal` здесь быть не должно — правило дня отвечает
        при любом сочетании настроек, отказ звучит при «Применить».
        """
        removed = _removed_on(day, self.skipped)
        if (self.planned.start, self.planned.end) not in removed:
            return True
        return any(
            item.day == day or (item.day is None and (item.start, item.end) not in removed)
            for item in self.extra
        )


@dataclass(frozen=True, slots=True)
class WindowDay:
    """Одно торговое окно одного дня: дата открытия и границы, в которых оно шло.

    Метка обоих стопов — «первый убыток в окне» (`B-109`, решение 0072)
    и «стоп после тейка» (решение 0075, п. 6): одинаковые метки — то же окно,
    входы закрыты; разные — счёт заново. Границы входят в метку намеренно:
    окно, изменённое в настройках посреди дня, — это **новое окно** (слова
    владельца счёта 16.11.2026), и узнаётся оно без отдельного события
    «настройки сменились». Они же различают утреннее и вечернее окно одной
    даты: у слитого окна (`windows_of_day`) границы свои.
    """

    opened: date
    window: TradingWindow

    @property
    def label(self) -> str:
        """Подпись для журнала: «окна 12:10–12:40» или «дня 16.11.2026» для окна «весь день»."""
        if self.window.whole_day:
            return f"дня {self.opened:%d.%m.%Y}"
        return f"окна {self.window.label}"

    def ended_by(self, at: datetime) -> bool:
        """Окно этой метки к моменту `at` уже кончилось.

        Нужно фразам журнала про тейк вне окон (`window_ahead`): метка
        кончившегося окна — правда, но «новых входов до конца окна не будет»
        про окно, которое кончилось час назад, читалось бы как запрет
        на остаток дня. Окно «весь день» и через полночь здесь не кончаются:
        вне своих часов метка у них — окно, которое ещё откроется.
        """
        if self.window.whole_day or self.window.over_midnight:
            return False
        moment = in_moscow(at)
        if moment.date() != self.opened:
            return moment.date() > self.opened
        return minutes_of_day(moment) >= minutes_of_day(self.window.end)


def extra_windows_refusal(planned: TradingWindow, extra: tuple[ExtraWindow, ...]) -> str:
    """Почему дополнительное время с этим плановым не сочетается. Пусто — сочетается.

    Решение 0075, «Следствия»: дополнительное время — только при плановом
    **внутри суток**. К плановому «весь день» прибавлять нечего, а у окна
    через полночь нет однозначной даты, к которой приписать дополнительное
    время, и нет однозначного слияния: часть его принадлежит вчерашнему окну.
    """
    if not extra:
        return ""
    if planned.whole_day:
        why = (
            f"плановое время сейчас «весь день» (начало {planned.start:%H:%M} равно "
            "концу) — оно и так покрывает все часы, прибавлять к нему нечего"
        )
    elif planned.over_midnight:
        why = (
            f"плановое время сейчас {planned.label} — через полночь, и часть "
            "дополнительного времени пришлось бы приписывать вчерашнему окну"
        )
    else:
        return ""
    return (
        f"Дополнительное время ({extra_windows_label(extra)}) задаётся только "
        f"при плановом времени внутри суток: {why}. Поставьте плановое время "
        "с началом раньше конца или уберите дополнительное время"
    )


def extra_windows_for(
    planned: TradingWindow, extra: tuple[ExtraWindow, ...]
) -> tuple[ExtraWindow, ...]:
    """Дополнительное время для перебора, двигающего только плановое (решение 0075).

    Точка «весь день» покрывает все часы, и дополнительное время к ней
    ничего не прибавляет — без него та же торговля, а с ним настройки
    отвергаются (`extra_windows_refusal`). Поэтому у неё оно снимается,
    у остальных точек — остаётся как в настройках. Окно через полночь
    не снимается: там без него торговля **другая**, и отказ обязан прозвучать.
    """
    return () if planned.whole_day else extra


def extra_windows_label(extra: tuple[ExtraWindow, ...]) -> str:
    """Для журнала и снимка прогона: «нет» или перечисление по порядку записи."""
    if not extra:
        return "нет"
    return ", ".join(window.label for window in extra)


def windows_of_day(
    day: date, planned: TradingWindow, extra: tuple[ExtraWindow, ...] = (),
    *, skipped: tuple[SkippedWindow, ...] = (),
) -> tuple[TradingWindow, ...]:
    """Окна даты: плановое, повторяющееся и разовое этой даты — по порядку, слитые.

    Пересекающиеся **и стыкующиеся** окна сливаются в одно (решение 0075,
    п. 4): 09:30–11:30 и 11:30–13:00 — это одно окно 09:30–13:00, и свеча,
    закрывшаяся в 11:30, лежит строго внутри него. Порознь она не попала бы
    ни в одно (границы строгие), и робот вышел бы и вошёл заново — две
    комиссии впустую.

    Торговый ли это день — здесь не решается: это `day_verdict`, и правило
    одно. Повторяющееся время (`day is None`) прибавляется к каждой дате,
    в том числе прошлой: прогон на истории отвечает на тот же вопрос, что бой.

    Убранное на эту дату время (`skipped`, решение 0075, п. 10) снимается
    **до** слияния: плановое и повторяющееся с теми же началом и концом.
    Убрано всё — ответ пустой, и день не торговый по правилу дня
    (`DayRule.ALL_SKIPPED`), а не по догадке вызывающего.

    :raises ValueError: дополнительное время при плановом «весь день»
        или через полночь (`extra_windows_refusal`).
    """
    removed = _removed_on(day, skipped)
    if not extra:
        return () if (planned.start, planned.end) in removed else (planned,)
    refusal = extra_windows_refusal(planned, extra)
    if refusal:
        raise ValueError(refusal)
    return _merged(day, planned, extra, removed)


@functools.lru_cache(maxsize=4096)
def _merged(
    day: date, planned: TradingWindow, extra: tuple[ExtraWindow, ...],
    removed: frozenset[tuple[time, time]],
) -> tuple[TradingWindow, ...]:
    """Слияние окон даты. Кешируется: спрашивают на каждой свече, ответ — по дате.

    Сортировка устойчивая, плановое стоит первым: при равном начале оно
    остаётся основой слитого окна. Стык (`начало == конец предыдущего`)
    сливается так же, как пересечение. Убранные часы (`removed`) входят
    в ключ кеша: дата без убранного и дата с ним — разные ответы.
    Разовое время убранным не бывает — оно удаляется из настроек.
    """
    kept = () if (planned.start, planned.end) in removed else (planned,)
    windows = sorted(
        (
            *kept,
            *(
                TradingWindow(start=item.start, end=item.end)
                for item in extra
                if item.day == day
                or (item.day is None and (item.start, item.end) not in removed)
            ),
        ),
        key=lambda window: minutes_of_day(window.start),
    )
    if not windows:
        return ()
    merged = [windows[0]]
    for window in windows[1:]:
        last = merged[-1]
        if minutes_of_day(window.start) > minutes_of_day(last.end):
            merged.append(window)
        elif minutes_of_day(window.end) > minutes_of_day(last.end):
            merged[-1] = TradingWindow(start=last.start, end=window.end)
    return tuple(merged)


def window_at(
    at: datetime, planned: TradingWindow, extra: tuple[ExtraWindow, ...] = (),
    *, skipped: tuple[SkippedWindow, ...] = (),
) -> WindowDay | None:
    """Какое окно идёт в этот момент — с учётом дополнительного времени. Вне окон — `None`.

    Без дополнительного времени — дословно `TradingWindow.running_at`:
    окно «весь день» и окно через полночь остаются как были, и проверка-образец
    сходится без перезаписи. С ним — окно своей даты, строго внутри
    по закрытию свечи (`TradingWindow.contains`).

    Плановое, убранное на дату (`skipped`), не идёт в эту дату. У окна через
    полночь дата — та, в которую оно **открылось**: убранное на 25.12 окно
    22:00–02:00 не идёт ни вечером 25-го, ни ночью 26-го.
    """
    if not extra:
        running = planned.running_at(at)
        if running is not None and _skipped(running.opened, planned, skipped):
            return None
        return running
    moment = in_moscow(at)
    for window in windows_of_day(moment.date(), planned, extra, skipped=skipped):
        if window.contains(moment):
            return WindowDay(opened=moment.date(), window=window)
    return None


def window_ahead(
    at: datetime, planned: TradingWindow, extra: tuple[ExtraWindow, ...] = (),
    *, skipped: tuple[SkippedWindow, ...] = (),
) -> WindowDay | None:
    """Окно, которому принадлежит момент сделки по тейку: метка «стопа после тейка».

    Решение 0075, п. 6, и ответ владельца счёта 25.12.2026. По порядку:

    1. окно идёт — оно;
    2. момент — ровно минута начала окна этой даты — оно: сделка внутри
       первой свечи окна, которая закроется уже в окне (границы строгие
       по закрытию, `TradingWindow.contains`). Без этого тейк в 18:00:30
       при окне 18:00–19:00 отнёсся бы к утреннему окну, и вечер после
       тейка входил бы снова;
    3. окно этой даты, которое **только что кончилось**, — последнее
       с концом не позже момента. Тейк в 11:30:02, пока снимался тейк
       для выхода по концу утреннего окна, закрывает утро, а не вечер:
       «следующее окно начинается заново»;
    4. иначе — первое окно даты, ещё не открывшееся.

    При одном окне внутри суток это дословно прежнее «до конца даты»: тейк
    до окна закрывает это окно, после окна — окно, которое уже кончилось,
    то есть в эту дату не закрывает ничего лишнего. Проверка-образец
    сходится без перезаписи. Окно через полночь вне своих часов — окно,
    которое откроется в эту же дату, как и было; окно «весь день» идёт всегда.

    `None` — только у даты, с которой убрано всё время (`skipped`, решение
    0075, п. 10): окна, которое тейк закрыл бы, у неё нет, и стоп держится
    до конца даты (`engine/pipeline.py::_closed_by_take`) — входов в неё
    и так не будет.
    """
    running = window_at(at, planned, extra, skipped=skipped)
    if running is not None or planned.whole_day:
        return running
    moment = in_moscow(at)
    if planned.over_midnight:
        if _skipped(moment.date(), planned, skipped):
            return None
        return WindowDay(opened=moment.date(), window=planned)
    now = minutes_of_day(moment)
    windows = windows_of_day(moment.date(), planned, extra, skipped=skipped)
    if not windows:
        return None
    opening = [window for window in windows if minutes_of_day(window.start) == now]
    ended = [window for window in windows if minutes_of_day(window.end) <= now]
    if opening:
        chosen = opening[0]
    elif ended:
        chosen = ended[-1]
    else:
        chosen = windows[0]
    return WindowDay(opened=moment.date(), window=chosen)
