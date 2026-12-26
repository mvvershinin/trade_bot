"""Две вкладки под графиком: «Сделки» и «Решения робота».

Вкладка «Решения» важнее первой. Сделку видно и на графике, а вот **почему** робот
поступил именно так, не видно нигде, кроме этой таблицы. Отсюда правило, которое
здесь соблюдается буквально: **в колонке «Причина» лежит фраза, а не код.**
Текст приходит готовым из `engine/`; окно его не сочиняет, не сокращает
и не подменяет кодом ошибки брокера.

Таблицы сортируются по любой колонке — щелчком по заголовку. Числа сортируются
как числа, а не как строки: `-1 234,50` и `9,90` в текстовой сортировке
встают в неверном порядке, и журнал сделок читается неправильно ровно там,
где важнее всего.
"""

from __future__ import annotations

import html
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime

from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QSize,
    QSortFilterProxyModel,
    Qt,
    Signal,
)
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTabWidget,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from ui.export import (
    COMMISSION_COLUMN,
    DECISION_HEADERS,
    GUESSED_TOTAL,
    MAKER_COLUMN,
    MARGIN_COLUMN,
    RESULT_COLUMN,
    SPAN_FIELDS,
    account_totals,
    result_basis,
    span_totals,
    trade_headers,
)
from ui.formatting import (
    EMPTY,
    SUMMARY_FIELDS,
    fmt_datetime,
    fmt_money,
    fmt_percent,
    fmt_price,
    fmt_volume,
    summary_parts,
    to_msk,
)
from ui.models import (
    BesideInfo,
    DecisionLevel,
    DecisionRow,
    SourceFilter,
    TradeRow,
    TradeSource,
    TradesLoad,
    TradesSummary,
)
from ui.fit_scroll import FitScrollArea
from ui.theme import Theme, current as current_theme

SORT_ROLE = Qt.ItemDataRole.UserRole + 1

#: Вкладки журналов: подпись и подсказка в обычном виде.
_TAB_TITLES: tuple[tuple[str, str], ...] = (
    ("Сделки", "Что реально произошло: цены, объём, результат, комиссия."),
    ("Решения робота", "Почему робот поступил именно так. Каждая строка — причина."),
)

#: Хвост подписи вкладки, среди строк которой есть боевой режим. По данным
#: строк (`origin`), а не по режиму окна (`D-172`): журнал называет деньги
#: настоящими только тогда, когда так сказано о самой строке.
REAL_MONEY_MARK = " · бой"
REAL_MONEY_HINT = (
    "Среди строк — боевой режим: заявки уходили брокеру на ваш счёт, "
    "сделки настоящие."
)


def _any_real_money(rows: Iterable[TradeRow | DecisionRow]) -> bool:
    """Есть ли среди строк хоть одна боевого режима — по её `origin`.

    Строки вне итога (`TradeRow.outside_total`) не в счёт: боевые сделки
    рядом с симуляцией показаны для сравнения, а результат вкладки — симуляция.
    Пометка «бой» на ней читалась бы как «бой включён».
    """
    return any(
        row.origin is not None and row.origin.real_money
        and not (isinstance(row, TradeRow) and row.outside_total)
        for row in rows
    )

#: Самая длинная причина выхода движка (`engine.ExitReason.label`) —
#: по ней меряется ширина колонки «Причина выхода» (`_hold_reason_width`).
#: Причина выхода — единственная колонка таблицы с человеческим текстом,
#: и обрезанная она превращается в «обратны…».
#:
#: ⚠️ До 05.10.2026 ширина стояла числом — 200 точек. С шрифтом ×1,2 число
#: стало неверным, и меряется теперь шрифтом самой таблицы: оно верно
#: при любом кегле, включая системный крупный шрифт на машине владельца.
LONGEST_REASON = "обратный сигнал средней"

#: Подсказка на строке сделки прежнего захода боя (B-100).
EARLIER_RUN_HINT = (
    "Сделка прежнего захода боя — из базы. Приглушённые строки — прежние "
    "заходы, яркие — текущий."
)

#: Подсказка на строке «Счёта» — одной заявке на вашем счёте (решение 0076).
FROM_ACCOUNT_HINT = (
    "Одна заявка на вашем счёте у брокера — что было на бирже на самом деле. "
    "Если заявка исполнилась по частям, части сложены: объём — сумма, цена — "
    "средняя по объёму, время — первой части; части перечислены выше.\n"
    "«Этот робот» — заявку подал робот на этом компьютере; «С биржи» — нет: "
    "вручную в приложении брокера или робот на другом компьютере.\n"
    "Результат есть только у заявки, которая закрыла часть позиции: (цена заявки − "
    "средняя цена позиции) × закрытый объём минус комиссия закрытых контрактов — "
    "доля этой заявки и доля открывавших. У открывающей и доливающей заявки "
    "результата нет, а комиссия есть: это деньги, ушедшие со счёта.\n"
    "Комиссия заявки робота — настоящая, из его исполнений у брокера; со знаком "
    "«≈» — тариф из настроек. «ГО» — ГО брокера на момент заявки.\n"
    "Итог — строкой «Сделки на бирже» под таблицей. Строки курсивом "
    "и приглушённые в итог расчёта не входят."
)

#: Подсказка на боевой строке робота рядом с симуляцией (решение 0076 п. 3).
BESIDE_HINT = (
    "Настоящая сделка этого робота в боевом режиме из нашей базы — для "
    "сравнения с симуляцией. В итог симуляции не входит: её итог — строкой "
    "«Робот» под таблицей. Строки курсивом и приглушённые — вне итога."
)

#: Подсказка на строке «Прогноз» — расчёте прежнего контракта склейки.
FORECAST_HINT = (
    "Расчёт по прежнему контракту на тех же настройках — что сделал бы робот "
    "до перехода на нынешний контракт. Заявок брокеру не было. В итог "
    "под таблицей не входит. Строки курсивом и приглушённые — вне итога."
)

#: Подсказка строки «Сделки на бирже» под итогом.
ACCOUNT_HINT = (
    "Все заявки на вашем счёте у брокера по показанному контракту за период "
    "графика — и этого робота, и ручные, и с другого компьютера. Результат — "
    "сумма результатов заявок, закрывавших позицию, за вычетом комиссии "
    "закрытых контрактов; комиссия — сумма по всем заявкам, открывавшим тоже: "
    "брокера, где он её сообщил, иначе по тарифу из настроек. Комиссия "
    "открытой позиции войдёт в результат заявки, которая её закроет. "
    "«Позиция сейчас» — после последней загруженной заявки."
)

#: Подсказка строки «Робот» под итогом.
ROBOT_HINT = (
    "Боевые сделки робота этого компьютера из нашей базы за период графика. "
    "Сделки робота с другого компьютера и ручные — в «Сделках на бирже»."
)

#: Подсказка строки вне итога — по её источнику. Боевая строка робота
#: рядом с симуляцией — `BESIDE_HINT`, она же по умолчанию.
_OUTSIDE_HINTS: dict[TradeSource, str] = {
    TradeSource.ACCOUNT: FROM_ACCOUNT_HINT,
    TradeSource.FORECAST: FORECAST_HINT,
}


class TradesModel(QAbstractTableModel):
    """Журнал сделок: что реально произошло."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._rows: list[TradeRow] = []
        self._theme: Theme = current_theme()

    # --- содержимое ---------------------------------------------------------

    def set_rows(self, rows: Sequence[TradeRow]) -> None:
        """Заменить строки. Те же строки с другими числами — без сброса таблицы.

        Строка открытой позиции переоценивается по растущей свече (B-102):
        сброс модели на каждый шаг цены снимал бы выделение и прокрутку,
        пока человек читает таблицу. Число строк то же — меняются только
        изменившиеся.
        """
        rows = list(rows)
        if len(rows) != len(self._rows) or not rows:
            self.beginResetModel()
            self._rows = rows
            self.endResetModel()
            return
        before = result_basis(self._rows)
        changed = [
            index for index, (old, new) in enumerate(zip(self._rows, rows, strict=True))
            if old != new
        ]
        self._rows = rows
        for index in changed:
            self.dataChanged.emit(
                self.index(index, 0), self.index(index, self.columnCount() - 1)
            )
        if result_basis(self._rows) is not before:
            self.headerDataChanged.emit(Qt.Orientation.Horizontal, RESULT_COLUMN, RESULT_COLUMN)

    def append_row(self, row: TradeRow) -> None:
        """Дописать сделку — и переспросить заголовок колонки результата.

        ⚠️ `endInsertRows` заголовки не обновляет, а одна пришедшая сделка
        способна их изменить: строка без комиссии, попавшая в таблицу
        с чистыми результатами, переводит колонку в «вперемешку». Без этой
        строки подпись осталась бы от прежнего набора — то есть соврала бы
        ровно в тот момент, когда стала неправдой.
        """
        position = len(self._rows)
        before = result_basis(self._rows)
        self.beginInsertRows(QModelIndex(), position, position)
        self._rows.append(row)
        self.endInsertRows()
        if result_basis(self._rows) is not before:
            self.headerDataChanged.emit(
                Qt.Orientation.Horizontal, RESULT_COLUMN, RESULT_COLUMN
            )

    def rows(self) -> list[TradeRow]:
        return list(self._rows)

    def set_theme(self, theme: Theme) -> None:
        self._theme = theme
        if self._rows:
            top = self.index(0, 0)
            bottom = self.index(len(self._rows) - 1, self.columnCount() - 1)
            self.dataChanged.emit(top, bottom)

    # --- обязательное для QAbstractTableModel -------------------------------

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(_TRADE_CELLS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole):
        """Заголовок колонки — **по тем строкам, что лежат в таблице сейчас**.

        ⚠️ Одна колонка здесь меняет подпись, и это не украшение.
        `TradeRow.profit_rub` несёт чистый результат при заданном тарифе
        комиссии и валовый при незаданном (`app/convert.py::trade_row`).
        Тариф стирается штатно — поле комиссии в окне имеет значение
        «не задан», и это способ посмотреть валовую. Безусловная подпись
        «за вычетом комиссии» в этом случае врёт: 05.09.2026 расхождение
        валовой и чистой в прогоне владельца счёта — 4 004 ₽ на 143 сделках.

        Подпись считает `ui.export.trade_headers` — то же место, что подписывает
        колонку в выгруженном файле. Две записи одного названия разошлись бы,
        и экран говорил бы одно, а файл другое.

        Подсказка на заголовке (`ToolTipRole`) существует ровно ради этой
        колонки: подпись коротка, а сказать надо, чего в числе нет.
        """
        if orientation is not Qt.Orientation.Horizontal:
            return section + 1 if role == Qt.ItemDataRole.DisplayRole else None
        if role == Qt.ItemDataRole.DisplayRole:
            return trade_headers(self._rows)[section]
        if role == Qt.ItemDataRole.ToolTipRole:
            return _trade_header_note(self._rows, section)
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        trade = self._rows[index.row()]
        column = index.column()

        if role == Qt.ItemDataRole.DisplayRole:
            return _trade_text(trade, column)
        if role == SORT_ROLE:
            return _trade_sort_key(trade, column)
        # ⚠️ Номера колонок берутся из описания (`_TRADE_CELLS`), а не пишутся
        # числами. Числа в этом месте уже стреляли: они остаются допустимыми
        # при вставке колонки в середину и уводят выравнивание и цвет
        # на соседнюю колонку молча.
        if role == Qt.ItemDataRole.TextAlignmentRole and column in _TRADE_NUMERIC:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if trade.outside_total:
            return self._outside_data(trade, column, role)
        if role == Qt.ItemDataRole.ForegroundRole and trade.earlier_run:
            # Прежний заход боя — приглушённым целиком, включая результат:
            # знак виден минусом, а яркими остаются только сделки текущего
            # захода (B-100). Тот же приём у меток графика.
            return QColor(self._theme.text_dim)
        if (
            role == Qt.ItemDataRole.ForegroundRole
            and column in _TRADE_SIGNED
            and trade.profit_rub is not None
        ):
            return QColor(self._theme.success if trade.profit_rub >= 0 else self._theme.danger)
        if role == Qt.ItemDataRole.ToolTipRole and column == _TRADE_WIDE:
            # Длинный текст режется по ширине колонки — подсказка отдаёт его целиком.
            return trade.exit_reason
        if role == Qt.ItemDataRole.ToolTipRole and trade.earlier_run:
            return EARLIER_RUN_HINT
        return None

    def _outside_data(self, trade: TradeRow, column: int, role: int) -> object:
        """Вид строки вне итога: приглушённо и курсивом, без цвета по знаку.

        Отличие от приглушённой строки прежнего захода боя (B-100) — курсив:
        та входит в итог всей истории боя, эта — нет. Цвет по знаку снят:
        зелёный результат читался бы как часть показанной прибыли.
        """
        if role == Qt.ItemDataRole.ForegroundRole:
            return QColor(self._theme.text_dim)
        if role == Qt.ItemDataRole.FontRole:
            font = QFont()
            font.setItalic(True)
            return font
        if role == Qt.ItemDataRole.ToolTipRole:
            if column == _TRADE_WIDE and trade.exit_reason:
                return trade.exit_reason
            if column == COMMISSION_COLUMN and _tariff_fee(trade):
                return f"{TARIFF_HINT}\n\n{trade.note}" if trade.note else TARIFF_HINT
            hint = _OUTSIDE_HINTS.get(trade.source, BESIDE_HINT)
            return f"{trade.note}\n\n{hint}" if trade.note else hint
        return None


def _trade_moment(moment: datetime | None) -> str:
    """Время сделки: с секундами, если они есть.

    У прогона время сделки — начало свечи, секунд в нём нет. У боя — секунда
    исполнения у брокера (`app/live_history.py`): условная, сработавшая
    в 10:38:03, без секунд читалась бы как свеча 10:35 (бой 16.11.2026).
    """
    return fmt_datetime(moment, seconds=moment is not None and moment.second != 0)


@dataclass(frozen=True, slots=True)
class _Column[RowT]:
    """Одна колонка таблицы целиком: текст, сортировка и вид — **в одной записи**.

    Врозь эти сведения разъезжаются молча. Пара «текст и ключ сортировки»
    уже стояла вместе; номера колонок для выравнивания и раскраски стояли
    отдельными числами в `data` — `(3, 4, 5, 7, 8, 9)`, `(7, 8)`, `== 6`, —
    и с описанием колонок не были связаны ничем. Вставка колонки **в середину**
    уводила бы выравнивание и цвет на соседнюю, не уронив ничего: `IndexError`
    в этом случае не возникает, потому что номера остаются допустимыми.
    Такой шов уже стрелял 03.09.2026 на конце списка, где он хотя бы падал.

    :param text: что показать человеку.
    :param sort: значение для сортировки — **сырое**, а не показанный текст:
        «−640,00 ₽» и «+1 425,00 ₽» в текстовой сортировке встают в неверном
        порядке.
    :param numeric: число. Выравнивается вправо — иначе разряды не сравнить
        глазом по колонке.
    :param signed: величина со знаком, которую красят по знаку: прибыль
        и убыток должны различаться до чтения цифры.
    :param wide: колонка тянется на всю свободную ширину. Такая в таблице
        ровно одна — это длинный человеческий текст, который иначе режется.
    """

    text: Callable[[RowT], str]
    sort: Callable[[RowT], object]
    numeric: bool = False
    signed: bool = False
    wide: bool = False


def _numeric_columns[RowT](columns: Sequence[_Column[RowT]]) -> frozenset[int]:
    return frozenset(index for index, column in enumerate(columns) if column.numeric)


def _signed_columns[RowT](columns: Sequence[_Column[RowT]]) -> frozenset[int]:
    return frozenset(index for index, column in enumerate(columns) if column.signed)


def _wide_column[RowT](columns: Sequence[_Column[RowT]]) -> int:
    """Номер тянущейся колонки. Ноль или две — ошибка описания, и она видна.

    Отказ при сборке модуля намеренный: таблица без тянущейся колонки
    выглядит рабочей, просто с пустым полем справа, и такое не замечают.
    """
    found = [index for index, column in enumerate(columns) if column.wide]
    if len(found) != 1:
        raise ValueError(
            f"тянущаяся колонка должна быть ровно одна, описано {len(found)}: {found}"
        )
    return found[0]


#: Пометка тарифной комиссии у заявки счёта: брокер комиссию не сообщил,
#: взят тариф из настроек. Строки счёта и так курсивом (вне итога), поэтому
#: пометка — знаком в самой ячейке, а не начертанием.
TARIFF_MARK = "≈ "

#: Подсказка ячейки тарифной комиссии заявки счёта.
TARIFF_HINT = (
    "Настоящая комиссия известна только у заявок робота — из его исполнений; "
    "здесь тариф из настроек × объём."
)


def _tariff_fee(trade: TradeRow) -> bool:
    """Комиссия заявки счёта взята по тарифу: брокер её не сообщил."""
    return trade.from_account and not trade.fee_from_broker and trade.commission_rub is not None


def _fee_text(trade: TradeRow) -> str:
    """Комиссия ячейкой; тарифная у заявки счёта — с пометкой `TARIFF_MARK`."""
    text = fmt_money(trade.commission_rub)
    return TARIFF_MARK + text if _tariff_fee(trade) else text


#: Колонки журнала сделок в окне.
#:
#: ⚠️ Число колонок окна берётся **отсюда**, а не из `len(TRADE_HEADERS)`.
#: Пока `columnCount` считал заголовки выгрузки, добавленная одиннадцатая
#: колонка валила обе таблицы `IndexError` на первой же отрисовке: Qt
#: спрашивает `data` про каждую колонку, которую модель объявила.
#:
#: С решением 0076 колонки окна и выгрузки совпали: последняя — «Кто делал».
#: В таблице окна теперь бывают строки чужого происхождения (сделки счёта
#: «С биржи», боевые рядом с симуляцией), и сказать про них «про режим говорит
#: само окно» (как было в 0011) уже нельзя. Колонки окна — **начало** колонок
#: выгрузки, и заголовок обеих берётся из одного места
#: (`ui.export.trade_headers`): две записи одного названия разошлись бы.
_TRADE_CELLS: tuple[_Column[TradeRow], ...] = (
    # У заявки счёта «Вход» — время заявки (первой её части), «Выход» пуст:
    # заявка одна, пары нет.
    _Column(
        text=lambda trade: _trade_moment(trade.entry_time),
        sort=lambda trade: trade.entry_time.timestamp(),
    ),
    _Column(
        text=lambda trade: _trade_moment(trade.exit_time),
        sort=lambda trade: trade.exit_time.timestamp() if trade.exit_time else 0.0,
    ),
    _Column(text=lambda trade: trade.side_text, sort=lambda trade: trade.side_text),
    _Column(
        text=lambda trade: fmt_volume(trade.volume),
        sort=lambda trade: trade.volume,
        numeric=True,
    ),
    _Column(
        text=lambda trade: fmt_price(trade.entry_price),
        sort=lambda trade: trade.entry_price,
        numeric=True,
    ),
    _Column(
        text=lambda trade: fmt_price(trade.exit_price),
        sort=lambda trade: trade.exit_price if trade.exit_price is not None else 0.0,
        numeric=True,
    ),
    # ГО брокера на момент заявки счёта; неизвестно и у прочих строк — прочерк.
    # Рубли без копеек: копейки уширяли бы колонку (снимок 26.12.2026, 1440
    # точек). В выгрузке — с копейками. Ни у одной видимой строки ГО нет —
    # колонка скрыта (`JournalTabs._hide_empty_margin`).
    _Column(
        text=lambda trade: fmt_money(trade.margin_rub, 0),
        sort=lambda trade: trade.margin_rub if trade.margin_rub is not None else 0.0,
        numeric=True,
    ),
    # Причина выхода — тот самый человеческий текст, ради которого журнал
    # и заведён. Он длинный, режется по ширине, и потому дублируется подсказкой.
    _Column(
        text=lambda trade: trade.exit_reason or EMPTY,
        sort=lambda trade: trade.exit_reason,
        wide=True,
    ),
    _Column(
        text=lambda trade: fmt_money(trade.profit_rub, sign=True),
        sort=lambda trade: trade.profit_rub if trade.profit_rub is not None else 0.0,
        numeric=True,
        signed=True,
    ),
    _Column(
        text=lambda trade: fmt_percent(trade.profit_pct, sign=True),
        sort=lambda trade: trade.profit_pct if trade.profit_pct is not None else 0.0,
        numeric=True,
        signed=True,
    ),
    _Column(
        text=_fee_text,
        sort=lambda trade: trade.commission_rub if trade.commission_rub is not None else 0.0,
        numeric=True,
    ),
    # Кто делал (решение 0076): робот, симуляция, история, «С биржи».
    _Column(text=lambda trade: trade.maker_text, sort=lambda trade: trade.maker_text),
)

#: Номера колонок считаются из описания, а не пишутся числами.
_TRADE_NUMERIC = _numeric_columns(_TRADE_CELLS)
_TRADE_SIGNED = _signed_columns(_TRADE_CELLS)
_TRADE_WIDE = _wide_column(_TRADE_CELLS)


#: Подсказки на заголовках журнала сделок. Есть не у каждой колонки: подсказка
#: на очевидном («Сторона») приучает не наводить туда, где сказано важное.
_TRADE_HEADER_NOTES: dict[int, str] = {
    _TRADE_WIDE: "Почему позиция закрылась. Текст приходит от движка как есть.",
    COMMISSION_COLUMN: (
        "Комиссия обеих сторон за эту сделку. Пусто означает «тариф не задан "
        "в настройках», а не «комиссии не было».\n"
        "У заявки на счёте — что взяли за эту заявку, у открывающей тоже. "
        "У заявки робота — число брокера из его исполнений, у остальных — "
        "тариф из настроек со знаком «≈»."
    ),
    MARGIN_COLUMN: (
        "ГО брокера на момент сделки × контракты заявки; «—» — неизвестно\n"
        "(сделка до 26.12.2026 или пришла с опозданием)."
    ),
    MAKER_COLUMN: (
        "Кто сделал сделку. Какие строки видны — по галочкам «Слои меток» над графиком.\n"
        "Этот робот — сделку исполнил робот на этом компьютере: заявки уходили\n"
        "брокеру, сделка настоящая.\n"
        "Симуляция — расчёт на живом потоке, заявок брокеру не было.\n"
        "Прогон по истории — расчёт по прошлым свечам.\n"
        "Прогноз · контракт — расчёт по прежнему контракту склейки.\n"
        "Этот робот · контракт или С биржи · контракт — одна заявка на вашем счёте:\n"
        "подал робот этого компьютера или нет (вручную, другой компьютер).\n"
        "Неизвестно — прогон, из которого пришла строка, не назван.\n"
        "Строки курсивом и приглушённые в итог расчёта не входят."
    ),
}


def _trade_header_note(rows: Sequence[TradeRow], column: int) -> str | None:
    """Подсказка на заголовке. У колонки результата она зависит от строк."""
    if column == RESULT_COLUMN:
        return result_basis(rows).note
    return _TRADE_HEADER_NOTES.get(column)


def _trade_text(trade: TradeRow, column: int) -> str:
    return _TRADE_CELLS[column].text(trade)


def _trade_sort_key(trade: TradeRow, column: int) -> object:
    """Значение для сортировки — сырое, а не показанный текст."""
    return _TRADE_CELLS[column].sort(trade)


#: Колонки журнала решений в окне — те же три, что видит глаз: время, событие,
#: причина.
#:
#: Заголовков у выгрузки пять. Важность в окне показана цветом строки
#: и подсказкой, а не колонкой; происхождение прогона в окне не показано вовсе —
#: окно показывает журнал одного прогона за раз (решение 0011). Число колонок
#: берётся отсюда, а не из `len(DECISION_HEADERS)`, по той же причине,
#: что и у сделок: заголовок выгрузки, которому нет ячейки, валит таблицу.
_DECISION_CELLS: tuple[_Column[DecisionRow], ...] = (
    _Column(
        text=lambda row: fmt_datetime(row.time, seconds=True),
        sort=lambda row: row.time.timestamp(),
    ),
    _Column(text=lambda row: row.event, sort=lambda row: row.event),
    # Причина решения — то, ради чего вкладка существует. Тянется на всю ширину.
    _Column(text=lambda row: row.reason, sort=lambda row: row.reason, wide=True),
)

_DECISION_NUMERIC = _numeric_columns(_DECISION_CELLS)
_DECISION_WIDE = _wide_column(_DECISION_CELLS)


class DecisionsModel(QAbstractTableModel):
    """Журнал решений: событие и причина человеческим языком."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._rows: list[DecisionRow] = []
        self._theme: Theme = current_theme()

    def set_rows(self, rows: Sequence[DecisionRow]) -> None:
        self.beginResetModel()
        self._rows = list(rows)
        self.endResetModel()

    def append_row(self, row: DecisionRow) -> None:
        position = len(self._rows)
        self.beginInsertRows(QModelIndex(), position, position)
        self._rows.append(row)
        self.endInsertRows()

    def rows(self) -> list[DecisionRow]:
        return list(self._rows)

    def set_theme(self, theme: Theme) -> None:
        self._theme = theme
        if self._rows:
            top = self.index(0, 0)
            bottom = self.index(len(self._rows) - 1, self.columnCount() - 1)
            self.dataChanged.emit(top, bottom)

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(_DECISION_CELLS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole):
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if orientation is Qt.Orientation.Horizontal:
            return DECISION_HEADERS[section]
        return section + 1

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        column = index.column()

        if role == Qt.ItemDataRole.DisplayRole:
            return _DECISION_CELLS[column].text(row)
        if role == SORT_ROLE:
            return _DECISION_CELLS[column].sort(row)
        if role == Qt.ItemDataRole.TextAlignmentRole and column in _DECISION_NUMERIC:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if role == Qt.ItemDataRole.ForegroundRole:
            if row.level is DecisionLevel.ERROR:
                return QColor(self._theme.danger)
            if row.level is DecisionLevel.WARNING:
                return QColor(self._theme.warning)
            if row.level is DecisionLevel.TRADE:
                return QColor(self._theme.average)
        if role == Qt.ItemDataRole.ToolTipRole:
            return f"{row.level.label}. {row.reason}"
        return None


#: С какой длины подпись колонки в шапке таблицы разбивается на две строки.
#: «Результат за вычетом комиссии, ₽» — 32 знака; «Цена выхода» — 11.
#: Короче — «Сторона», «Объём»: одно слово, ломать нечего.
HEADER_WRAP_FROM = 10

#: Строка шапки короче этого не остаётся одна: «₽» на второй строке —
#: не перенос, а обломок.
SHORTEST_LINE = 3


def two_lines(caption: str) -> str:
    """Длинная подпись колонки — двумя строками, разрыв у пробела ближе к середине.

    ⚠️ Только для шапки на экране. Модель и выгрузка отдают подпись
    одной строкой (`ui.export.trade_headers`), и разбивка их не трогает.
    """
    if len(caption) < HEADER_WRAP_FROM or " " not in caption:
        return caption
    middle = len(caption) / 2
    cut = min(
        (at for at, letter in enumerate(caption) if letter == " "),
        key=lambda at: abs(at - middle),
    )
    head, tail = caption[:cut], caption[cut + 1:]
    if min(len(head), len(tail)) < SHORTEST_LINE:  # «Комиссия,» / «₽» — не разбивать
        return caption
    return head + "\n" + tail


#: С какой длины подпись шапки идёт тремя строками, а не двумя: подписи
#: колонки результата — «Результат за вычетом комиссии, ₽» (32 знака).
#: ⚠️ По снимку 26.12.2026: с колонками «Сумма, ₽» и «ГО, ₽» тринадцать
#: колонок на 1440 точках не влезали, и «Кто делал» уезжала за край.
#: В две строки эта подпись держала колонку шириной ≈190 точек при числах
#: вдвое уже; тремя — ≈110, и тринадцать колонок влезают и в 1366 точек
#: (частый экран ноутбука) — `_Header` даёт остальное.
THREE_LINES_FROM = 24


def header_lines(caption: str) -> str:
    """Подпись колонки для шапки: самая длинная — тремя строками, прочие — `two_lines`.

    Разрыв первой строки — у пробела ближе к трети, остаток — `two_lines`.
    """
    if len(caption) < THREE_LINES_FROM:
        return two_lines(caption)
    third = len(caption) / 3
    cut = min(
        (at for at, letter in enumerate(caption) if letter == " "),
        key=lambda at: abs(at - third),
    )
    rest = two_lines(caption[cut + 1:])
    if "\n" not in rest:
        return two_lines(caption)
    return caption[:cut] + "\n" + rest


class _WrappedHeaders(QSortFilterProxyModel):
    """Прослойка сортировки, которая заодно ломает длинные подписи шапки.

    ⚠️ Заведена по снимку 05.10.2026. С шрифтом ×1,2 одна подпись
    «Результат за вычетом комиссии, ₽» занимала около трёхсот точек при
    числах в колонке втрое уже, и десять колонок журнала сделок переставали
    влезать даже в 1440 точек: колонка комиссии — отдельная строка по
    правилу 4 — уезжала за край. Разбивка здесь, а не в модели: модель
    сверяется с выгрузкой знак в знак (`tests/test_ui_journals.py`).
    """

    def headerData(
        self, section: int, orientation: Qt.Orientation,
        role: int = Qt.ItemDataRole.DisplayRole,
    ) -> object:
        """Подпись источника; длинная горизонтальная — в две-три строки (`header_lines`)."""
        shown = super().headerData(section, orientation, role)
        if (
            role == Qt.ItemDataRole.DisplayRole
            and orientation is Qt.Orientation.Horizontal
            and isinstance(shown, str)
        ):
            return header_lines(shown)
        return shown


class _Header(QHeaderView):
    """Шапка, которая не берёт лишнего места под стрелку сортировки.

    Qt прибавляет к ширине **каждой** колонки место под стрелку сортировки
    размером с высоту её подписи. У подписи в две строки (`two_lines`) это
    вдвое больше нужного: стрелка одна и высотой в строку. Снимок 05.10.2026,
    1280×800: лишние ~20 точек на каждой двухстрочной колонке уводили
    колонку комиссии за край таблицы.

    Стрелка стоит у одной колонки — той, по которой отсортировано; место
    под неё берёт только она. Снимок 26.12.2026, 1440 точек: тринадцать
    колонок (добавились «Сумма, ₽» и «ГО, ₽») с местом под стрелку у каждой
    уводили «Кто делал» за край. Сменили колонку сортировки — Qt пересчитывает
    ширины сам: пересортировка прослойки перекладывает строки, и колонки
    «по содержимому» меряются заново.
    """

    def sectionSizeFromContents(self, logicalIndex: int) -> QSize:  # noqa: N803 — имя задано Qt
        """Размер колонки по подписи — стрелка высотой в строку и только у сортируемой."""
        size = super().sectionSizeFromContents(logicalIndex)
        model = self.model()
        if (
            model is None or not self.isSortIndicatorShown()
            or self.orientation() is not Qt.Orientation.Horizontal
        ):
            return size
        caption = model.headerData(logicalIndex, self.orientation())
        extra = str(caption).count("\n") if caption is not None else 0
        if logicalIndex != self.sortIndicatorSection():
            extra += 1
        size.setWidth(size.width() - extra * self.fontMetrics().lineSpacing())
        return size


class _Table(QTableView):
    """Таблица журнала: сортировка по колонкам, выделение строкой, только чтение."""

    def __init__(self, model: QAbstractTableModel, stretch_column: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setHorizontalHeader(_Header(Qt.Orientation.Horizontal, self))
        proxy = _WrappedHeaders(self)
        proxy.setSourceModel(model)
        proxy.setSortRole(SORT_ROLE)
        self.setModel(proxy)
        self.proxy = proxy

        self.setSortingEnabled(True)
        self.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setAlternatingRowColors(True)
        self.verticalHeader().setVisible(False)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.horizontalHeader().setSectionResizeMode(stretch_column, QHeaderView.ResizeMode.Stretch)
        self.horizontalHeader().setHighlightSections(False)

    #: Сколько строк таблица показывает при любой тесноте окна.
    MIN_ROWS = 3

    def minimumSizeHint(self) -> QSize:
        """Шапка, `MIN_ROWS` строк и полоса прокрутки — меньше не сжимается.

        ⚠️ По снимку 05.10.2026: с шрифтом ×1,2 на экране 1280×800 раскладка
        отдавала место итогу под таблицей, а самой таблице не оставалось
        ни одной видимой строки — журнал сделок был, а сделок в нём не было.
        """
        hint = super().minimumSizeHint()
        rows = self.verticalHeader().defaultSectionSize() * self.MIN_ROWS
        height = (
            self.horizontalHeader().sizeHint().height() + rows
            + self.horizontalScrollBar().sizeHint().height() + 2 * self.frameWidth()
        )
        return QSize(hint.width(), max(hint.height(), height))


def trades_view(
    rows: Sequence[TradeRow], parent: QWidget | None = None
) -> QTableView:
    """Готовая таблица сделок — теми же колонками, что и журнал под графиком.

    Нужна отчёту о прогоне (`ui/backtest_report.py`). Собственное описание
    колонок там означало бы две таблицы про одни и те же сделки: подпись,
    поправленная в одной, разошлась бы со второй молча, а числа в них должны
    совпадать до знака — на них человек и смотрит, решая, чем торговать.

    Модель держится самой таблицей (`setParent`), иначе Python унесёт её
    сборщиком мусора сразу после возврата: у Qt-объекта останется живой
    указатель на мёртвую обёртку.

    ⚠️ Колонка причины выхода здесь **не тянется**, в отличие от журнала под
    графиком, и это правка по снимку экрана 06.09.2026. Тянущаяся колонка
    берёт свободную ширину — а в окне отчёта её нет: девять колонок не влезают
    даже в 1180 точек, и Qt ужимает тянущуюся до того, что режется сам
    заголовок («ичина выход»). Здесь ей задана ширина, которой хватает самой
    длинной причине движка («обратный сигнал средней»), а не влезшее уезжает
    под горизонтальную полосу — там оно хотя бы читается целиком.
    """
    model = TradesModel()
    model.set_rows(rows)
    view = _Table(model, stretch_column=_TRADE_WIDE, parent=parent)
    model.setParent(view)
    _hold_reason_width(view)
    return view


def _hold_reason_width(view: QTableView) -> None:
    """Колонка причины выхода — постоянной ширины, лишнее — под полосу прокрутки.

    Тянущаяся колонка берёт **остаток** ширины, и там, где остатка нет,
    Qt ужимает её до обрезков («ина вы»). В отчёте о прогоне так было
    с 06.09.2026 (см. `trades_view`); в журнале под графиком — с шрифтом
    ×1,2 на экране 1280×800 (снимок 05.10.2026). Свободную ширину на широком
    экране забирает последняя колонка.
    """
    header = view.horizontalHeader()
    header.setSectionResizeMode(_TRADE_WIDE, QHeaderView.ResizeMode.Interactive)
    metrics = view.fontMetrics()
    view.setColumnWidth(_TRADE_WIDE, metrics.horizontalAdvance(LONGEST_REASON) + metrics.height())
    header.setStretchLastSection(True)


def _summary_label() -> QLabel:
    """Ярлык итога расчёта под таблицей.

    Перенос строк — не косметика: без него строка итога (≈1400 точек
    при шрифте ×1,2) задавала **наименьшую ширину главного окна**,
    и на экране 1280×800 окно вылезало за край (снимок 05.10.2026).
    """
    label = QLabel()
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    label.setContentsMargins(6, 4, 6, 4)
    return label


def _assumptions_label() -> QLabel:
    """Ярлык оговорки под итогом: перенос строк, основной шрифт.

    Несколько строк подряд («это расчёт, а не выписка со счёта» и три факта
    с числами) в одну строку не помещаются ни на каком окне, поэтому перенос
    обязателен. Шрифт основной: это единственное место, где сказано, чего
    в показанной прибыли нет, а «на пункт меньше» (до 05.10.2026) владелец
    счёта назвал «очень плохо видно».
    """
    label = QLabel()
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    label.setContentsMargins(6, 0, 6, 6)
    return label


def _account_label() -> QLabel:
    """Ярлык под итогом: «По счёту, не робот: N» и загрузка сделок счёта (F-004).

    Размеченный текст — ради одного куска цветом предупреждения: отказ брокера
    отдавать список сделок (`TradesLoad.trouble`). Перенос — как у соседей.
    """
    label = QLabel()
    label.setContentsMargins(6, 0, 6, 4)
    label.setWordWrap(True)
    label.setTextFormat(Qt.TextFormat.RichText)
    return label


def _period_words(rows: Sequence[TradeRow], source: TradeSource) -> str:
    """« за 13.11–25.12» — от первой до последней строки источника; строк нет — пусто.

    Даты самих сделок, а не период графика: график склейки начинается
    с 27.09, а первая сделка счёта — 13.11, и «за 27.09–25.12» читалось
    как «сделок с 27.09 было столько».
    """
    moments = [
        moment
        for row in rows if row.source is source
        for moment in (row.entry_time, row.exit_time) if moment is not None
    ]
    if not moments:
        return ""
    return f" за {to_msk(min(moments)):%d.%m}–{to_msk(max(moments)):%d.%m}"


def _below_table(*labels: QLabel) -> FitScrollArea:
    """Итог и оговорка под таблицей сделок — в прокрутке (`ui/fit_scroll.py`).

    На тесном экране они сжимаются до двух строк с полосой прокрутки,
    а не оставляют таблицу без единой видимой сделки (снимок 1280×800,
    05.10.2026, шрифт ×1,2).
    """
    below = QWidget()
    layout = QVBoxLayout(below)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)
    for label in labels:
        layout.addWidget(label)
    return FitScrollArea(below, min_lines=2)


class JournalTabs(QWidget):
    """Обе вкладки и кнопка выгрузки.

    Кнопка одна на оба журнала — так и записано в ТЗ §4.6. Куда сохранять,
    спрашивает главное окно: диалог выбора файла — не дело таблицы.
    """

    export_requested = Signal()
    reports_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._theme: Theme = current_theme()
        self._summary: TradesSummary | None = None
        # Все строки от порта; в модели — только видимые по галочкам слоёв
        # (`set_filter`). Выгрузка и «Отчёты» берут все, а не видимые.
        self._all_rows: list[TradeRow] = []
        self._shown = SourceFilter.default()
        self.trades_model = TradesModel(self)
        self.decisions_model = DecisionsModel(self)

        # Тянущаяся колонка берётся из описания колонок, а не числом:
        # у сделок это «Причина выхода», у решений — «Причина».
        self.trades_table = _Table(self.trades_model, stretch_column=_TRADE_WIDE)
        _hold_reason_width(self.trades_table)
        self.decisions_table = _Table(self.decisions_model, stretch_column=_DECISION_WIDE)
        self.decisions_table.sortByColumn(0, Qt.SortOrder.AscendingOrder)

        self.summary_label = _summary_label()

        # Оговорка про итог: чем он отличается от выписки со счёта. Стоит
        # вплотную под числом намеренно — она приезжает тем же полем того же
        # объекта (`TradesSummary.headline`) и разъехаться с ним не может.
        self.assumptions_label = _assumptions_label()

        # «Сделки на бирже за …» и «Робот за …» — отдельными строками под
        # итогом расчёта, а не в нём (решение 0076). Последней строкой —
        # загружаются ли сделки счёта у брокера (`show_trades_load`).
        self.account_label = _account_label()
        self._trades_load = TradesLoad()

        trades_tab = QWidget()
        trades_layout = QVBoxLayout(trades_tab)
        trades_layout.setContentsMargins(0, 0, 0, 0)
        trades_layout.setSpacing(0)
        trades_layout.addWidget(self.trades_table, 1)
        trades_layout.addWidget(
            _below_table(self.summary_label, self.account_label, self.assumptions_label)
        )

        decisions_tab = QWidget()
        decisions_layout = QVBoxLayout(decisions_tab)
        decisions_layout.setContentsMargins(0, 0, 0, 0)
        decisions_layout.addWidget(self.decisions_table)

        self.tabs = QTabWidget()
        self.tabs.addTab(trades_tab, _TAB_TITLES[0][0])
        self.tabs.addTab(decisions_tab, _TAB_TITLES[1][0])
        self._mark_real_money()

        self.export_button = QPushButton("Выгрузить оба журнала…")
        self.export_button.setToolTip(
            "Сохранить обе вкладки в файлы CSV — открываются в Excel двойным щелчком."
        )
        self.export_button.clicked.connect(self.export_requested)
        self.tabs.setCornerWidget(self._corner())

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.tabs)

        self.set_summary(None)
        self._show_account_only()
        self._hide_empty_margin()

    def _corner(self) -> QWidget:
        """Полка в углу вкладок: «Отчёты…» и выгрузка.

        Угол вкладок держит один виджет — обе кнопки едут в общей полке.
        Окно «Отчёты» (Н5): итог за период и разбор каждой сделки.
        """
        self.reports_button = QPushButton("Отчёты…")
        self.reports_button.setToolTip(
            "Финансовый результат за выбранный период и разбор каждой сделки: "
            "почему вошёл, почему вышел, сколько вышло."
        )
        self.reports_button.clicked.connect(self.reports_requested)
        corner = QWidget()
        corner_layout = QHBoxLayout(corner)
        corner_layout.setContentsMargins(0, 0, 0, 0)
        corner_layout.addWidget(self.reports_button)
        corner_layout.addWidget(self.export_button)
        return corner

    # ------------------------------------------------------------------ данные

    def set_trades(self, rows: Sequence[TradeRow], summary: TradesSummary | None = None) -> None:
        self._all_rows = list(rows)
        self.trades_model.set_rows(self._visible())
        self._hide_empty_margin()
        self.set_summary(summary)
        self._mark_real_money()
        self._show_account_only()

    def set_filter(self, shown: SourceFilter) -> None:
        """Галочки «Слоёв меток» над графиком: какие строки и итоги видны.

        Тот же фильтр, что у меток графика и блоков разбора участка
        (`SourceFilter`, одна таблица на всех): снятая галочка убирает
        источник отовсюду разом, а не с графика при живой таблице.
        """
        self._shown = shown
        self.trades_model.set_rows(self._visible())
        self._hide_empty_margin()
        self.set_summary(self._summary)
        self._show_account_only()

    def _visible(self) -> list[TradeRow]:
        return [row for row in self._all_rows if self._shown.shows_row(row)]

    def _hide_empty_margin(self) -> None:
        """«ГО, ₽» видна, только если ГО есть хоть у одной видимой строки.

        Колонка из одних «—» — шум (владелец счёта 26.12.2026: у всех 205
        сделок того дня ГО неизвестно). Выгрузка колонку держит всегда.
        """
        empty = all(row.margin_rub is None for row in self.trades_model.rows())
        self.trades_table.setColumnHidden(MARGIN_COLUMN, empty)

    def show_trades_load(self, state: TradesLoad) -> None:
        """Загружаются ли сделки счёта — в ту же строку под итогом (правило 13)."""
        self._trades_load = state
        self._show_account_only()

    def _show_account_only(self) -> None:
        """Строки под итогом по галочкам: «Сделки на бирже», «Робот», загрузка.

        «Сделки на бирже за …» — при «Счёте», «Робот за …» — при «Роботе» вне
        боя (в бою итог робота — сам итог расчёта выше). Деньги складываются
        из показанных строк (`ui.export`), результат цветом по знаку, как итог
        прогона. Состояние загрузки — всегда: без него заявки счёта молча
        устаревают, когда брокер перестал отдавать список. Отказ — цветом
        предупреждения. Обычный шрифт и цвет текста: это итог, его читают.
        """
        theme, load, shown = self._theme, self._trades_load, self._shown
        rows = self.trades_model.rows()
        info = (self._summary.beside if self._summary is not None else None) or BesideInfo()
        lines: list[str] = []
        hints: list[str] = []
        if shown.shows(TradeSource.ACCOUNT):
            lines.extend(self._account_lines(rows, info))
            hints.append(ACCOUNT_HINT)
        if shown.shows(TradeSource.ROBOT) and not shown.combat:
            lines.append(self._robot_line(rows))
            hints.append(ROBOT_HINT)
        state_colour = theme.warning if load.trouble else theme.text
        state = load.text[:1].upper() + load.text[1:]
        lines.append(f'<span style="color:{state_colour}">{html.escape(state)}</span>')
        hints.append(load.tooltip)
        self.account_label.setText("<br>".join(lines))
        self.account_label.setToolTip("\n\n".join(hints))
        self.account_label.setStyleSheet(f"color: {theme.text};")

    def _account_lines(self, rows: Sequence[TradeRow], info: BesideInfo) -> list[str]:
        """«Сделки на бирже за 18.12–25.12: заявок 12 · результат … · позиция сейчас …»."""
        head = f"Сделки на бирже{_period_words(rows, TradeSource.ACCOUNT)}"
        totals = account_totals(rows)
        if totals is None:
            return [f"<b>{html.escape(head)}: заявок нет</b>"]
        parts = totals.parts()
        if info.position:
            parts.append(f"позиция сейчас {info.position}")
        words = html.escape(f"{head}: " + " · ".join(parts))
        if totals.net_rub is not None:
            words = self._paint_money(words, totals.net_rub)
        lines = [f"<b>{words}</b>"]
        if totals.guessed:
            lines.append(
                f'<span style="color:{self._theme.warning}">{html.escape(GUESSED_TOTAL)}</span>'
            )
        return lines

    def _robot_line(self, rows: Sequence[TradeRow]) -> str:
        """«Робот за 18.12–25.12: сделок N · прибыльных X% · …» — боевые из базы."""
        head = f"Робот{_period_words(rows, TradeSource.ROBOT)}"
        robot = [
            row for row in rows
            if row.source is TradeSource.ROBOT and row.exit_time is not None
        ]
        if not robot:
            return f"<b>{html.escape(head)}: закрытых сделок нет</b>"
        totals = span_totals(robot)
        words = html.escape(f"{head}: " + " · ".join(summary_parts(totals, SPAN_FIELDS)))
        if totals.net_profit_rub is not None:
            words = self._paint_money(words, totals.net_profit_rub)
        return f"<b>{words}</b>"

    def _paint_money(self, words: str, net: float) -> str:
        """Покрасить первое вхождение суммы `net` цветом по знаку."""
        colour = self._theme.success if net >= 0 else self._theme.danger
        money = html.escape(fmt_money(net, sign=True))
        return words.replace(money, f'<span style="color:{colour}">{money}</span>', 1)

    def append_trade(self, row: TradeRow) -> None:
        self._all_rows.append(row)
        if not self._shown.shows_row(row):
            return
        self.trades_model.append_row(row)
        self._hide_empty_margin()
        if _any_real_money((row,)):
            self._mark_tab(0, real=True)

    def set_decisions(self, rows: Sequence[DecisionRow]) -> None:
        self.decisions_model.set_rows(rows)
        self.decisions_table.scrollToBottom()
        self._mark_real_money()

    def _mark_real_money(self) -> None:
        """Вкладка, где есть строки боевого режима, говорит это подписью и цветом.

        Итог вкладки — по одному прогону (решение 0011); пометка — о нём же:
        строки вне итога её не включают (`_any_real_money`). Про каждую
        строку говорит колонка «Кто делал» (решение 0076).
        """
        self._mark_tab(0, real=_any_real_money(self._all_rows))
        self._mark_tab(1, real=_any_real_money(self.decisions_model.rows()))

    def _mark_tab(self, index: int, *, real: bool) -> None:
        """Подпись, подсказка и цвет одной вкладки. Без боя — как были."""
        title, hint = _TAB_TITLES[index]
        self.tabs.setTabText(index, title + (REAL_MONEY_MARK if real else ""))
        self.tabs.setTabToolTip(index, f"{hint}\n{REAL_MONEY_HINT}" if real else hint)
        # Пустой цвет — цвет оформления по умолчанию, а не «чёрный».
        self.tabs.tabBar().setTabTextColor(
            index, QColor(self._theme.danger) if real else QColor()
        )

    def closed_trades(self) -> list[TradeRow]:
        """Сделки показанного прогона без строки открытой позиции — для «Отчётов».

        Строка открытой позиции (выхода нет, результат плавающий) живёт только
        в окне (задача владельца 13.11.2026): в отчёт идут сделки, а не позиция,
        которая ещё не кончилась. Строки вне итога (`TradeRow.outside_total`)
        сюда не идут: «Отчёты» складывают деньги прогона сами (`period_totals`),
        и боевая сделка рядом с симуляцией легла бы в её итог. Берутся все
        строки, а не видимые по галочкам: отчёт — о прогоне, а не о том,
        что сейчас отмечено над графиком.
        """
        return [
            row for row in self._all_rows
            if row.exit_time is not None and not row.outside_total
        ]

    def export_trades(self) -> list[TradeRow]:
        """Строки для выгрузки: закрытые сделки и все заявки счёта.

        Без строки открытой позиции прогона, как и в «Отчётах». Заявки счёта —
        все, и открывающие: это то, что было на счёте. Строки вне итога в файле
        остаются — их «Кто делал» стоит в каждой строке (решение 0076). Все
        строки, а не видимые по галочкам: выгрузка — полная запись.
        """
        return [
            row for row in self._all_rows
            if row.exit_time is not None or row.from_account
        ]

    def append_decision(self, row: DecisionRow) -> None:
        at_bottom = not self.decisions_table.verticalScrollBar().isVisible() or (
            self.decisions_table.verticalScrollBar().value()
            >= self.decisions_table.verticalScrollBar().maximum() - 2
        )
        self.decisions_model.append_row(row)
        if _any_real_money((row,)):
            self._mark_tab(1, real=True)
        # Прокрутка вниз — только если пользователь и так смотрел на конец списка.
        # Иначе строка, приехавшая в разгар чтения журнала, утаскивала бы экран.
        if at_bottom:
            self.decisions_table.scrollToBottom()

    def summary(self) -> TradesSummary | None:
        """Последний показанный итог — он же уходит в выгрузку."""
        return self._summary

    def set_summary(self, summary: TradesSummary | None) -> None:
        """Итог под таблицей сделок. Числа приходят готовыми, окно их не считает.

        ⚠️ Вместе с числом показывается **оговорка** — чем этот итог отличается
        от выписки со счёта (`backtest.headline`, решение 0030). До 05.09.2026
        она считалась и никуда не выводилась: владелец счёта видел «+9 908 ₽»
        и ни слова о том, что проскальзывание в этой цифре нулевое, а один шаг
        цены забирает её половину.

        Оговорка приезжает полем того же объекта, что и деньги, поэтому
        показать одно без другого нельзя даже по невнимательности.
        """
        self._summary = summary
        # Итог расчёта — при галочке его источника: «Симуляция» вне боя,
        # «Робот» в бою. Снятая галочка убирает и строки, и их итог.
        run_shown = self._shown.shows(self._shown.run_source)
        self.summary_label.setVisible(run_shown)
        if not run_shown:
            self._show_assumptions("")
            return
        if summary is None:
            self.summary_label.setText(
                f"Итог за период: {EMPTY} — движок ещё не отдавал сводку"
            )
            self.summary_label.setStyleSheet(f"color: {self._theme.text_dim};")
            self._show_assumptions("")
            return
        # Подписи, порядок и оформление чисел — из общей таблицы
        # (`ui.formatting.SUMMARY_FIELDS`). Второй потребитель этой же
        # таблицы — итог выделенного участка графика: два разных набора
        # слов про одни и те же деньги были бы новой путаницей.
        colour = self._theme.text
        if summary.net_profit_rub is not None:
            colour = self._theme.success if summary.net_profit_rub >= 0 else self._theme.danger
        # В бою строк две: вся история боя и текущий заход (B-100).
        lines = [summary, *(() if summary.current is None else (summary.current,))]
        self.summary_label.setText("\n".join(
            f"{one.title or 'Итог за период'} — "
            + " · ".join(summary_parts(one, SUMMARY_FIELDS))
            for one in lines
        ))
        self.summary_label.setStyleSheet(f"color: {colour}; font-weight: 600;")
        self._show_assumptions(summary.headline)

    def _show_assumptions(self, text: str) -> None:
        """Оговорка под итогом. Пусто — строки нет вовсе, а не пустая полоса.

        Цвет обычный, а не тревожный и не приглушённый, и оба края выбраны
        осознанно. Красным она была бы тревогой на каждом прогоне — а тревога,
        которая горит всегда, перестаёт читаться. Серым мелким её не читают
        вовсе, а это единственное место, где сказано, чего в показанной
        прибыли нет.
        """
        self.assumptions_label.setText(text)
        self.assumptions_label.setStyleSheet(f"color: {self._theme.text};")
        self.assumptions_label.setVisible(bool(text))

    def set_theme(self, theme: Theme) -> None:
        self._theme = theme
        self.trades_model.set_theme(theme)
        self.decisions_model.set_theme(theme)
        self._mark_real_money()
        self._show_account_only()
        # ⚠️ Итоговая строка перекрашивается пересчётом, а не сама: её цвет
        # прописан в таблице стилей в момент показа. Без этой строки после
        # смены темы под таблицей оставался цвет прежней — зелёный светлой
        # темы на тёмном фоне даёт 3,0:1, красный 3,16:1. Это единственная
        # строка с чистой прибылью за период.
        self.set_summary(self._summary)
