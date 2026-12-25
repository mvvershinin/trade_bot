"""Панель состояния сверху: инструмент, связь, режим, позиция, прибыль за день.

Панель только показывает то, что пришло в `RobotState`. Она не считает прибыль,
не определяет, есть ли позиция, и не решает, боевой сейчас режим или симуляция:
все ответы приходят готовыми. Одно место складывает два снимка: «бой просили»
из снимка боя и «исполнитель собран» из состояния — пока второго нет, панель
говорит «БОЙ: собирается», а не «СИМУЛЯЦИЯ» (`_assembling`).

Два места, где оформление — не косметика:

* **Красная отметка боевого режима.** Спутать симуляцию с боем нельзя (ТЗ §4.4 З).
* **Знак прибыли за день.** Цвет и знак ставятся по числу, которое пришло;
  «−» рисуется типографским минусом, чтобы не читался как дефис.
"""

from __future__ import annotations

import math

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ui.formatting import EMPTY, fmt_money, fmt_percent, fmt_price, fmt_volume
from ui.models import Connection, LivePositionView, LiveView, RobotState, Side
from ui.notices import Context, guard_note
from ui.theme import Theme, current as current_theme, text_on


class _Cell(QWidget):
    """Подпись и значение в столбик — одна ячейка панели."""

    def __init__(self, caption: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.caption = QLabel(caption)
        self.value = QLabel(EMPTY)
        font = self.value.font()
        font.setBold(True)
        self.value.setFont(font)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(1)
        layout.addWidget(self.caption)
        layout.addWidget(self.value)

    def set(self, text: str, color: str | None = None) -> None:
        self.value.setText(text)
        self.value.setStyleSheet(f"color: {color};" if color else "")


#: Каким цветом показано состояние связи. Таблица, а не развилка внутри
#: `apply_state`: пятое значение `Connection` появилось 05.09.2026, и словарь,
#: живший в теле метода, дал бы `KeyError` в панели — то есть падение окна
#: на добавлении значения перечисления.
#:
#: ⚠️ Закрытая биржа — **приглушённым**, а не тревожным. Суббота это обычное
#: состояние, а не сбой; тревожный цвет учил бы пугаться выходных. Различает
#: эти состояния подпись, а не окраска: «Биржа закрыта» не спутать
#: с «Восстанавливаем связь», из-за которого владелец счёта потерял полчаса
#: (`B-022`).
_CONNECTION_COLORS: dict[Connection, str] = {
    Connection.ONLINE: "success",
    Connection.RECONNECTING: "warning",
    Connection.OFFLINE: "danger",
    Connection.UNKNOWN: "text_dim",
    Connection.MARKET_CLOSED: "text_dim",
}


def _connection_color(theme: Theme, connection: Connection) -> str:
    """Цвет состояния связи в текущей теме.

    Имя роли, а не готовый цвет: цвета живут в теме и меняются вместе с ней,
    а таблица собирается один раз при импорте.
    """
    return str(getattr(theme, _CONNECTION_COLORS[connection]))


class StatusPanel(QFrame):
    """Строка состояния под заголовком окна."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._theme: Theme = current_theme()
        self.setFrameShape(QFrame.Shape.StyledPanel)

        self.instrument = _Cell("Инструмент")
        self.connection = _Cell("Связь")
        self.mode = _Cell("Режим")
        self.position = _Cell("Позиция")
        self.profit = _Cell("Прибыль за день")
        self.commission = _Cell("Комиссия за день")
        #: Позиция «факта» — то, что робот считает открытым у брокера. Видна
        #: только в бою (`apply_live`): в симуляции у брокера робот ничего
        #: не открывает, и пустая ячейка читалась бы как «позиции нет».
        self.fact = _Cell("Позиция у брокера")
        self.fact.setVisible(False)
        #: Оговорка под позицией: позиция не свежая — запомнена на момент
        #: остановки, прочитана у брокера иначе, чем считал робот, или
        #: не прочитана вовсе. Коротко, предупреждающим цветом; целиком —
        #: в подсказке. Пусто — позиция живая, строки нет.
        self.fact_note = QLabel()
        self.fact_note.setTextFormat(Qt.TextFormat.PlainText)
        self.fact_note.setVisible(False)
        fact_layout = self.fact.layout()
        if fact_layout is not None:
            fact_layout.addWidget(self.fact_note)

        self.regime = QLabel("СИМУЛЯЦИЯ")
        self.regime.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.regime.setToolTip("Заявки на биржу не отправляются.")
        font = self.regime.font()
        font.setBold(True)
        self.regime.setFont(font)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(0)
        for cell in (self.instrument, self.connection, self.mode,
                     self.position, self.fact, self.profit, self.commission):
            layout.addWidget(cell)
        layout.addStretch(1)
        layout.addWidget(self.regime)

        #: Последний снимок состояния и «бой просили» из последнего снимка боя:
        #: панель между «Включить бой» и сборкой исполнителя складывает оба
        #: (`_assembling`), а приходят они разными сигналами.
        self._state = RobotState()
        self._live_wanted = False
        self.apply_state(RobotState())

    def set_theme(self, theme: Theme) -> None:
        self._theme = theme
        for cell in (self.instrument, self.connection, self.mode,
                     self.position, self.fact, self.profit, self.commission):
            cell.caption.setStyleSheet(f"color: {theme.text_dim};")

    def apply_state(self, state: RobotState) -> None:
        theme = self._theme
        self._state = state
        self.instrument.set(f"{state.instrument} · {state.timeframe}")

        self.connection.set(
            state.connection.label, _connection_color(theme, state.connection)
        )

        self._show_mode()

        if state.position is None:
            self.position.set("Нет позиции", theme.text_dim)
            self.position.value.setToolTip("")
        else:
            side_color = theme.long if state.position.side.name == "LONG" else theme.short
            self.position.set(
                f"{state.position.side.label} {fmt_volume(state.position.volume)} "
                f"по {fmt_price(state.position.entry_price)}",
                side_color,
            )
            # ⚠️ Обстановка передаётся, а не подразумевается. `guard_note`
            # написан так, что часть его утверждений верна только там, где
            # робот перестал управлять позицией; безусловный вызов показывал
            # работающему роботу «и робот её не закроет» — в режиме переворота
            # это прямая неправда, и стоит она позиции, закрытой руками,
            # а следом — открытой в обратную сторону на полный объём.
            self.position.value.setToolTip(
                "Открытая позиция. Изменение объёма в настройках её не трогает — "
                "новый объём действует со следующей сделки.\n\n"
                + guard_note(state.position, Context.of(state))
            )

        if state.day_profit_rub is None:
            self.profit.set(EMPTY, theme.text_dim)
        else:
            color = theme.success if state.day_profit_rub >= 0 else theme.danger
            text = fmt_money(state.day_profit_rub, sign=True)
            if state.day_profit_pct is not None:
                text += f" ({fmt_percent(state.day_profit_pct, sign=True)})"
            if state.day_trades is not None:
                text += f" · сделок {state.day_trades}"
            self.profit.set(text, color)
        self.profit.value.setToolTip(
            "Чистая прибыль: комиссия уже вычтена. Валовая прибыль результатом "
            "не считается."
        )

        self.commission.set(fmt_money(state.day_commission_rub), theme.text_dim)
        self._show_regime()

    def _assembling(self) -> bool:
        """Бой просили, а исполнителя ещё нет: собирается на закрытии свечи.

        Между «Включить бой» и сборкой состояние ещё от прогона-симуляции
        (`running` ложно, `simulation` стоит), и панель говорила «робот стоит»
        и «СИМУЛЯЦИЯ» рядом с «БОЙ: заявки уходят брокеру» (бой 16.11.2026,
        08:58). Остановка главнее: остановленный бой не собирается.
        """
        state = self._state
        return self._live_wanted and not state.running and not state.halted

    def _show_mode(self) -> None:
        """Ячейка «Режим»: остановлен, бой собирается или обычное «стоит/идёт»."""
        theme, state = self._theme, self._state
        # ⚠️ «Остановлен» и «стоит» — разные вещи, и путать их нельзя.
        # «Робот стоит» — обычное состояние: его не запускали. «Остановлен» —
        # движок перестал понимать, что происходит на счёте, и ждёт человека;
        # сам он из этого состояния не выйдет. Подробности — крупной плашкой
        # в главном окне, здесь только отметка, чтобы состояние было видно
        # и после того, как плашку пролистали.
        if state.halted:
            self.mode.set(f"ОСТАНОВЛЕН · {state.mode.label}", theme.danger)
            self.mode.value.setToolTip(state.halted)
        elif self._assembling():
            self.mode.set(f"{state.mode.label} · {ASSEMBLING_MODE}", theme.warning)
            self.mode.value.setToolTip(f"{ASSEMBLING_HINT}\n\n{state.mode.hint}")
        else:
            mode_text = state.mode.label + ("" if state.running else " · робот стоит")
            self.mode.set(mode_text, theme.danger if state.mode.name == "OFF" else None)
            self.mode.value.setToolTip(state.mode.hint)

    def _show_regime(self) -> None:
        """Отметка справа: симуляция, бой собирается или боевой режим."""
        theme, state = self._theme, self._state
        if self._assembling():
            self.regime.setText(f"  {ASSEMBLING_BADGE}  ")
            self.regime.setStyleSheet(
                f"color: {text_on(theme.warning)}; background: {theme.warning};"
                " border-radius: 3px; padding: 4px 10px;"
            )
            self.regime.setToolTip(ASSEMBLING_HINT)
        elif state.simulation:
            self.regime.setText("  СИМУЛЯЦИЯ  ")
            self.regime.setStyleSheet(
                f"color: {text_on(theme.badge_quiet)}; background: {theme.badge_quiet};"
                " border-radius: 3px; padding: 4px 10px;"
            )
            self.regime.setToolTip("Заявки на биржу не отправляются.")
        else:
            # ⚠️ Цвет надписи считается по заливке, а не берётся белым.
            # Белым по прежней лососевой заливке (`#ef5350`) контраст был
            # 3,49:1, тёмным — 5,31:1, и безопасное «СИМУЛЯЦИЯ» читалось
            # лучше опасного, а спутать их нельзя (ТЗ §4.4 З). Заливка —
            # тревожная `alarm`, а не `danger`: `danger` — цвет убытка текстом.
            self.regime.setText("  БОЕВОЙ РЕЖИМ  ")
            self.regime.setStyleSheet(
                f"color: {text_on(theme.alarm)}; background: {theme.alarm};"
                " border-radius: 3px; padding: 4px 10px;"
            )
            self.regime.setToolTip("Заявки уходят на биржу. Сделки настоящие.")

    def apply_live(self, view: LiveView) -> None:
        """Позиция «факта» из снимка боя: сторона, объём, цена входа, уровень.

        Только показ: ни одно число здесь не считается. Ячейка видна, пока
        бой включён **или у брокера есть позиция робота** — в том числе после
        остановки боя (аудит /risk 01.11.2026, R4): остановленный бой с лонгом
        у брокера, показанный пустым местом, читался бы как «позиции нет».
        """
        self._live_wanted = view.wanted and not view.halted
        self._show_mode()
        self._show_regime()
        position = view.position
        note = view.position_note
        # Позиции нет, а оговорка есть — портфель у брокера не прочитан при
        # остановке: ячейка видна, позиция «не прочитана», оговорка под ней.
        self.fact.setVisible(view.on or position is not None or bool(note))
        self._show_note(note)
        if position is None and note:
            # «Не разобрать» — не «не прочитана»: портфель прочитан, а какая
            # часть позиции робота, неизвестно (решение 0073, `/review` B-119, 2).
            self.fact.set(
                "не разобрать" if view.position_unsplit else "не прочитана",
                self._theme.warning,
            )
            self.fact.value.setToolTip(f"{note}\n\n{FACT_POSITION_HINT}")
            return
        if position is None:
            self.fact.set("Нет позиции", self._theme.text_dim)
            self.fact.value.setToolTip(
                "Бой включён, позиции у робота у брокера нет."
            )
            return
        side = fact_side(position)
        full = fact_position_words(position, view.take_note)
        # Строка позиции — одна и не длиннее ~60 знаков: слова о тейке бывают
        # длинными. Целиком — в подсказке, первой строкой.
        metrics = self.fact.value.fontMetrics()
        self.fact.set(
            metrics.elidedText(full, Qt.TextElideMode.ElideRight, metrics.averageCharWidth() * 60),
            self._theme.long if side is Side.LONG else self._theme.short,
        )
        self.fact.value.setToolTip("\n\n".join(
            part for part in (full, view.position_note, FACT_POSITION_HINT) if part
        ))

    def _show_note(self, note: str) -> None:
        """Оговорка под позицией: одна строка, обрезанная по ширине; целиком — в подсказке."""
        self.fact_note.setVisible(bool(note))
        if not note:
            return
        metrics = self.fact_note.fontMetrics()
        self.fact_note.setText(metrics.elidedText(
            note, Qt.TextElideMode.ElideRight, metrics.averageCharWidth() * 34
        ))
        self.fact_note.setToolTip(note)
        self.fact_note.setStyleSheet(f"color: {self._theme.warning};")


#: Бой включён, боевой исполнитель ещё собирается (бой 16.11.2026, 08:58):
#: отметка справа, хвост ячейки «Режим» и подсказка обеих.
ASSEMBLING_BADGE = "БОЙ: собирается"
ASSEMBLING_MODE = "заявки пойдут с закрытия свечи"
ASSEMBLING_HINT = (
    "Бой включён, боевой исполнитель собирается: на закрытии ближайшей свечи "
    "программа сверится с брокером (позиция, незакрытые заявки) и досчитает "
    "среднюю. Заявки пойдут брокеру с закрытия свечи; до этого заявок нет."
)

#: Подсказка ячейки «Позиция у брокера».
FACT_POSITION_HINT = (
    "Позиция боевого режима — то, что робот считает открытым у брокера "
    "на вашем счёте. Уровень — неподвижный тейк (лимитная заявка у брокера) "
    "или скользящий тейк (условная заявка у брокера: уровень ведёт брокер, "
    "показан расчёт программы, у брокера он свой). Условную брокер не принял — "
    "скользящий сторожит программа по минуткам, и журнал решений говорит это "
    "строкой: тогда без программы и связи его не сторожит никто."
)


def fact_side(position: LivePositionView) -> Side:
    """Сторона по знаку объёма: плюс — лонг, минус — шорт."""
    return Side.LONG if position.signed > 0 else Side.SHORT


#: Что писать вместо цены входа, когда брокер её не назвал: порт отдаёт
#: `NaN` (аудит /risk, З6), и «по nan» человеку не говорит ничего.
PRICE_UNNAMED = "цена не названа"


def position_head(position: LivePositionView) -> str:
    """«Лонг 1 по 2 850,00» — сторона, объём, цена входа; без слов о тейке.

    Цены нет (`NaN`, `None`) — «цена не названа», а не число: одно место
    на шапку и на первую строку вопросов.
    """
    price = position.entry_price
    known = isinstance(price, int | float) and math.isfinite(price)
    at = f"по {fmt_price(price)}" if known else PRICE_UNNAMED
    return f"{fact_side(position).label} {fmt_volume(position.volume)} {at}"


def fact_position_words(position: LivePositionView, take_note: str = "") -> str:
    """«Лонг 1 по 2 850,0 · уровень 2 864,0» — одной строкой, для шапки и вопросов.

    `take_note` — слова порта о тейке оставшейся позиции. Непуста — стоит
    вместо уровня: «уровня нет» по пустому `take_level` здесь было бы
    неправдой, когда тейк не прочитан или жив по журналу (Н7).
    """
    if take_note:
        return f"{position_head(position)} · {take_note}"
    if position.take_level is None:
        return f"{position_head(position)} · уровня нет"
    return f"{position_head(position)} · уровень {fmt_price(position.take_level)}"
