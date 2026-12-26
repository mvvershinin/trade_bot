"""Чья позиция у брокера: робота или нет (решение 0073, `B-119`).

07.12.2026 «Включить бой» подхватил шорт 9, открытый не роботом (на счёте
торгует и программа заказчика), и робот закрыл его на первой свече вне окна.
Владелец: позиция не робота остаётся в списке и не трогается; робот торгует
своим объёмом с нуля и сверяет «у брокера минус не робота». Свою позицию
прошлого запуска — по журналу команд — подхватывает, как в 0070.

Позиция робота берётся из журнала команд (`market.RobotHolding`, проигрыш
его исполнений), позиция у брокера — из портфеля. Как они складываются —
таблица `split_position`. Не складываются — `Unsplit`: бой не включается,
пока владелец не ответит «Позиция у брокера не робота — начать с нуля?»
(`LiveDesks.start_from_zero`).
"""

from __future__ import annotations

from dataclasses import dataclass

from app.fact import position_words
from engine import in_moscow
from market import RobotHolding

__all__ = ["AdoptAsk", "Split", "Unsplit", "split_position"]


@dataclass(frozen=True, slots=True)
class Split:
    """Позиция у брокера по инструменту, разделённая на робота и не робота.

    :param robot: позиция робота со знаком.
    :param foreign: позиция не робота со знаком; у брокера — их сумма.
    :param price: цена входа робота по журналу команд; `None` — не известна.
    :param note: строка человеку — что было не робота или чего не стало; пусто — нечего.
    :param lost_by: раздел **неизвестен**: в бою при позиции робота прошла
        сделка не робота (эти слова), и она могла как закрыть позицию робота,
        так и открыть чужую (0073). Тогда `robot` и `foreign` — что робот
        считал до неё, и верить им нельзя; пусто — раздел известен.
    """

    robot: int
    foreign: int
    price: float | None = None
    note: str = ""
    lost_by: str = ""
    #: Позиция робота взята **только из журнала команд** (у брокера ровно
    #: она), а не из памяти этого запуска: подхват по ней спрашивается
    #: (решение 0073, ответ 4), бой сам её не берёт.
    from_journal: bool = False


@dataclass(frozen=True, slots=True)
class Unsplit:
    """Какая часть позиции у брокера — робота, не разобрать (решение 0073).

    Бой не включается, команд брокеру нет. Окно может спросить владельца
    «Позиция у брокера не робота — начать с нуля?»; ответ «да» —
    `LiveDesks.start_from_zero(unsplit)`, без единой команды брокеру.

    :param account: номер договора.
    :param ticker: инструмент.
    :param broker: позиция у брокера со знаком.
    :param robot: позиция робота по журналу команд.
    :param after: сделка не робота, после которой раздел стал неизвестен
        (`Split.lost_by`); пусто — не разобрать по журналу.
    """

    account: str
    ticker: str
    broker: int
    robot: RobotHolding
    after: str = ""

    def _after_words(self) -> str:
        if not self.after:
            return ""
        return (
            f"В бою прошла сделка не робота ({self.after}): она могла закрыть позицию "
            "робота, а могла открыть позицию не робота. "
        )

    @property
    def human(self) -> str:
        """Почему бой не включается — оба числа словами."""
        if self.robot.clear:
            since = ""
            if self.robot.since is not None:
                since = f" (вход {in_moscow(self.robot.since):%d.%m %H:%M} МСК)"
            journal = f"по журналу команд у робота {position_words(self.robot.signed)}{since}"
        else:
            journal = (
                f"журнал команд робота по {self.ticker} не разбирается: выход в сторону "
                "позиции робота"
            )
        return (
            f"{self._after_words()}У брокера {position_words(self.broker)} по {self.ticker}, "
            f"а {journal} — какая часть позиции у брокера робота, а какая не робота, "
            "программа не знает (решение 0073)."
        )

    @property
    def question(self) -> str:
        """Вопрос окна «начать с нуля?» — оба числа и что будет на каждый ответ (0073, ответ 1).

        Текст собирается здесь, а не в окне: числа и смысл ответа «да» — это
        `LiveDesks.start_from_zero`, и разойтись с ним текст окна не должен.
        """
        whole = position_words(self.broker)
        journal = (
            f"у робота по журналу команд — {position_words(self.robot.signed)}"
            if self.robot.clear
            else f"журнал команд робота по {self.ticker} не разбирается"
        )
        return (
            "Позиция у брокера не робота — начать с нуля?\n\n"
            f"{self._after_words()}"
            f"У брокера {whole} по {self.ticker}, {journal}. Какая часть позиции робота, "
            "программа не знает, поэтому бой не включён.\n\n"
            f"«Начать с нуля» — вся позиция у брокера ({whole}) считается не робота: "
            "робот её не ведёт и не закрывает, торгует своим объёмом с нуля, бой включится. "
            "Брокеру не уйдёт ни одной заявки. Если часть этой позиции на самом деле "
            "робота, тейка и выхода по ней не будет — закройте её сами в приложении "
            "брокера. Ответ помнится до закрытия программы.\n\n"
            "«Отмена» — бой не включается, ничего не меняется."
        )


@dataclass(frozen=True, slots=True)
class AdoptAsk:
    """Позиция у брокера совпала с позицией робота по журналу — вести ли её (0073, ответ 4).

    Владелец 08.12.2026: после перезапуска программы робот берёт позицию
    только с его ответа — по совпадению чисел робот мог бы взять позицию
    не робота той же величины, если позицию робота закрыли руками. Внутри
    одного запуска («Возобновить», смена настроек) раздел помнит сборка,
    и вопроса нет. Бой не включается, брокеру ни одной команды.

    «Да» — `LiveDesks.confirm_adoption(ask)`: следующее включение подхватывает.
    «Нет» — `LiveDesks.start_from_zero(ask)`: всё у брокера — не робота.

    :param account: номер договора.
    :param ticker: инструмент.
    :param broker: позиция у брокера со знаком — она же робота по журналу.
    :param robot: позиция робота по журналу команд.
    """

    account: str
    ticker: str
    broker: int
    robot: RobotHolding

    @property
    def human(self) -> str:
        """Почему бой не включился сам — строкой журнала."""
        return (
            f"У брокера {position_words(self.broker)} по {self.ticker}, и по журналу команд "
            f"у робота {position_words(self.robot.signed)}{_since(self.robot)}. Вести ли её "
            "как позицию робота, решаете вы: по совпадению чисел робот мог бы взять позицию "
            "не робота той же величины (решение 0073)."
        )

    @property
    def question(self) -> str:
        """Вопрос окна: числа и что будет на каждый ответ."""
        whole = position_words(self.broker)
        return (
            f"У брокера {whole} по {self.ticker}, у робота по журналу команд — "
            f"{position_words(self.robot.signed)}{_since(self.robot)}. Вести как позицию "
            "робота?\n\n"
            "«Вести как позицию робота» — робот подхватывает её: тейк по настройкам "
            "от средней цены, дальше по сигналам; бой включится.\n"
            f"«Начать с нуля» — вся позиция у брокера ({whole}) считается не робота: "
            "робот её не ведёт и не закрывает, торгует своим объёмом с нуля; бой включится.\n"
            "«Отмена» — бой не включается, ничего не меняется.\n\n"
            "Брокеру ни при каком ответе не уйдёт ни одной заявки. Ответ помнится "
            "до закрытия программы."
        )


def _since(robot: RobotHolding) -> str:
    if robot.since is None:
        return ""
    return f" (вход {in_moscow(robot.since):%d.%m %H:%M} МСК)"


def split_position(
    broker: int,
    robot: RobotHolding,
    known: Split | None,
    *,
    account: str,
    ticker: str,
) -> Split | Unsplit:
    """Разделить позицию у брокера на робота и не робота. Таблица — миниплан B-119.

    Порядок — от самого надёжного сведения:

    0. Известное в этом запуске помечено неизвестным (`Split.lost_by`: в бою
       при позиции робота прошла сделка не робота) — `Unsplit`, при любой
       позиции у брокера, даже нулевой: робот её не трогает, пока владелец
       не ответит «начать с нуля» (0073, ответы 1 и 3).
    1. **Известное в этом запуске** (`known`: прошлое включение или ответ
       «начать с нуля»), если у брокера ровно их сумма, а позиция робота в нём —
       ноль или та же, что по журналу.
    2. У брокера ноль — у робота ноль: позиции нет ни у кого, что бы ни писал журнал.
    3. Журнал не разбирается — `Unsplit`.
    4. У робота по журналу ноль — всё у брокера не робота.
    5. У брокера ровно позиция робота — она робота (0070).
    6. Иначе — `Unsplit`.

    :param broker: позиция у брокера со знаком, свежее чтение.
    :param robot: позиция робота по журналу команд.
    :param known: что известно в этом запуске программы; `None` — ничего.
    """
    if known is not None and known.lost_by:
        return Unsplit(account, ticker, broker, robot, after=known.lost_by)
    if known is not None and known.robot + known.foreign == broker and (
        known.robot == 0 or (robot.clear and known.robot == robot.signed)
    ):
        price = robot.price if known.robot else None
        return Split(
            known.robot, known.foreign, price, _foreign_note(broker, known.robot, ticker)
        )
    if broker == 0:
        note = ""
        if not robot.clear or robot.signed:
            was = position_words(robot.signed) if robot.clear else "не разобрать что"
            note = (
                f"По журналу команд у робота по {ticker} {was}, а у брокера позиции нет — "
                "робот начинает без позиции."
            )
        return Split(0, 0, None, note)
    if not robot.clear or (robot.signed and robot.signed != broker):
        return Unsplit(account, ticker, broker, robot)
    if robot.signed == 0:
        return Split(0, broker, None, _foreign_note(broker, 0, ticker))
    return Split(robot.signed, 0, robot.price, from_journal=True)


def _foreign_note(broker: int, robot: int, ticker: str) -> str:
    """Строка при включении боя: сколько у брокера не робота и что робот с этим делает."""
    foreign = broker - robot
    if not foreign:
        return ""
    return (
        f"У брокера {position_words(broker)} по {ticker}: из них не робота — "
        f"{position_words(foreign)}, у робота — {position_words(robot)}. Позицию не робота "
        "робот не ведёт и не закрывает: торгует своим объёмом и сверяет «позиция у брокера "
        "минус не робота» (решение 0073)."
    )
