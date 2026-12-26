"""Панель графика: сам график, строка сведений о свече, легенда и разбор сделок.

Панель не знает, чем нарисован график: она держит `ChartSurface`, полученный
от фабрики. Имя библиотеки отрисовки здесь не встречается — и не должно
(ARCHITECTURE.md §4).

Торговых правил здесь нет ни одного. Панель показывает то, что ей дали,
и передаёт наружу то, что нажали. В разборе сделок она **ничего не считает**:
цены, причина выхода, результат и комиссия приходят готовыми в `TradeRow`,
её дело — отобрать строки по времени и написать их словами.

Три решения, принятые здесь и названные вслух
---------------------------------------------
1. **Легенду панель строит, но не показывает.** До 25.12.2026 легенда была
   раскрыта над свечами по умолчанию и отъедала у графика высоту. Владелец
   счёта 25.12.2026: кнопка «Что на графике» — в общей верхней панели, рядом
   с «СИМУЛЯЦИЯ», одна на все инструменты, легенда — в плавающем окне,
   которое двигается и закрывается, как окно графика. Окно держит область
   окон (`ui.instrument_desk.LegendWindow`); панель держит саму легенду
   (`legend`) в согласии с галочками слоёв, темой и происхождением «факта».
2. **Четыре галочки «Слоёв меток» — четыре источника сделок** (`TradeSource`,
   владелец счёта 26.12.2026): «Прогноз», «Симуляция», «Счёт», «Робот».
   Каждая управляет сразу метками графика, строками «Сделок», блоком
   разбора участка и строкой под таблицей — одним значением `SourceFilter`
   (`sources_changed`). «Счёт» и «Робот» вместе не включаются: сделки робота
   есть в обоих. Вне боя по умолчанию — прогноз, симуляция и счёт.
   В бою «Прогноз» снят по умолчанию (решение 0070, `set_combat`): там на
   графике — сделки брокера, и полые метки модели читались как заявки. Было
   предложено гасить «Прогноз» по умолчанию — шесть видов меток сразу и есть
   причина жалобы, — и владелец счёта это отклонил прямо: «точки, где сделки,
   с графика не убирай, оставь, но сделай понятней» (05.09.2026). Значит
   понятность делается легендой, формой и разбором по правой кнопке,
   а не сокращением показанного. Галочка «Прогноз» остаётся: спрятать слой
   человек может сам, и подсказка ему об этом говорит.
3. **Итог по выделенным сделкам показывается — и первым делом.** Решение
   обратное принятому здесь же днём раньше, и отменил его владелец счёта,
   получив список из восьми сделок: «тут не хватает итоговой цифры — профит
   или проёб» (05.09.2026). Складывать столбик глазами он не должен.

   Возражение, из-за которого итога сначала не было, никуда не делось: вторая
   сумма на экране, которую никто не сверял с журналом и с движком, — это две
   правды про один день. Снято оно не словами, а двумя сторожами. Подписи,
   порядок и оформление чисел взяты из общей таблицы с итогом под журналом
   сделок (`ui.formatting.SUMMARY_FIELDS`), а не написаны вторыми словами;
   сами числа — сложение готовых `TradeRow.profit_rub` и `commission_rub`,
   и совпадение этого сложения с `backtest.summarise` на одних и тех же
   сделках проверяется отдельно (`tests/test_ui_legend.py`).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from PySide6.QtCore import QEvent, QPoint, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QCursor, QGuiApplication, QPainter, QPalette, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from ui.chart import create_surface
from ui.chart.glyphs import GlyphStyle, draw_area_sample, draw_line_sample
from ui.chart.protocol import ChartSurface
from ui.export import (
    ACCOUNT_TITLE,
    SPAN_FIELDS,
    SpanTotals,
    account_totals,
    span_totals,
)
from ui.formatting import (
    EMPTY,
    PRICE_FIELDS,
    fmt_date,
    fmt_datetime,
    fmt_level,
    fmt_money,
    fmt_percent,
    fmt_time,
    fmt_volume,
    summary_field,
    summary_parts,
    to_msk,
)
from ui.legend import (
    SOURCE_HINTS,
    LegendItem,
    LineSample,
    MarkerSample,
)
from ui.legend import (
    visible as legend_items,
)
from ui.models import (
    Candle,
    CandleInfo,
    ChartData,
    ChartSpan,
    Layer,
    LinePoint,
    Marker,
    PriceLevel,
    Shade,
    SourceFilter,
    TradePath,
    TradeRow,
    TradeSource,
)
from ui.theme import Theme
from ui.theme import current as current_theme

BAR_HINT = (
    "Сведения о свече: цена открытия, наибольшая и наименьшая цены за свечу,\n"
    "цена закрытия и изменение против предыдущей свечи.\n"
    "Время слева — время начала свечи по Москве."
)

CHANGE_HINT = (
    "Насколько закрытие этой свечи отличается от закрытия предыдущей:\n"
    "в пунктах цены и в процентах.\n"
    "Это не прибыль: прибыль зависит от объёма, стороны сделки и комиссии\n"
    "и показана в журнале сделок."
)

NO_PREVIOUS_HINT = (
    "Предыдущей свечи нет — сравнивать не с чем.\n"
    "Прочерк здесь означает «неизвестно», а не «цена не изменилась»."
)

#: Подпись под числами, когда курсор не над графиком.
LAST_CANDLE_NOTE = "последняя свеча"

#: Значок легенды в логических пикселях. Высоты хватает самой крупной метке —
#: кругу «сделка вне расчёта» радиусом `MARKER_SIZE + 3`, то есть 18 точкам
#: с запасом на обводку.
SWATCH_WIDTH = 26
SWATCH_HEIGHT = 20

#: Сколько строк легенды в ряду. Одна: легенда живёт в плавающем окне
#: (25.12.2026), и узкий столбец в углу закрывает меньше свечей, чем
#: широкая полоса в несколько колонок.
LEGEND_COLUMNS = 1
#: Ширина объяснения в средних знаках шрифта: длинные строки таблицы
#: `ui/legend.py` — около 60 знаков, они переносятся не больше чем на две строки.
LEGEND_TEXT_CHARS = 60

#: Потолок размеров окна разбора. Дальше содержимое прокручивается: сделок
#: в выделенном отрезке может оказаться много, а окно, вылезшее за экран,
#: не закрыть.
DIGEST_WIDTH = 560
DIGEST_HEIGHT = 420

#: Больше стольких пропусков данных или затенённых отрезков в участке —
#: раздел разбора сворачивается в одну строку со счётом. На весь период
#: их сотни, и до сделок пришлось бы листать несколько экранов.
DIGEST_FOLD_OVER = 3


def tail_info(candles: Sequence[Candle]) -> CandleInfo | None:
    """Последняя свеча ряда и закрытие предыдущей. Пустой ряд — `None`.

    Ряд из одной свечи даёт `previous_close is None`, то есть «сравнивать
    не с чем», а не нулевое изменение.
    """
    if not candles:
        return None
    return CandleInfo.from_pair(candles[-1], candles[-2] if len(candles) > 1 else None)


def change_text(info: CandleInfo | None) -> str:
    """«−1 150 (−0,51%)» — изменение против закрытия предыдущей свечи.

    Прочерк, когда сравнивать не с чем: ноль здесь был бы утверждением
    «цена не изменилась», которого у нас нет. Процент опускается вовсе,
    если его не посчитать (нулевое предыдущее закрытие) — показать пункты
    и умолчать о процентах честнее, чем подставить ноль.

    Знак ставится у любого ненулевого изменения, включая то, которое
    округлилось до «0,00%»: «+0,00%» говорит «выросло на копейки»,
    а «0,00%» — «не изменилось», и это разные вещи.
    """
    if info is None or info.change is None:
        return EMPTY
    body = fmt_level(abs(info.change))
    if info.change < 0:
        body = f"−{body}"
    elif info.change > 0:
        body = f"+{body}"
    percent = info.change_pct
    if percent is None:
        return body
    return f"{body} ({fmt_percent(percent, sign=percent != 0)})"


class CandleInfoBar(QWidget):
    """Строка сведений о свече над графиком — такая же, как в терминале брокера.

    `СВЕЧА 19.06.2026 10:05 МСК · ОТКР 226 650 · МАКС 226 650 · МИН 225 525 ·
    ЗАКР 225 550 · ИЗМЕНЕНИЕ −1 150 (−0,51%)`

    Строка ничего не берёт сама и ничего не решает: какая свеча под курсором —
    знает отрисовщик, он же приносит её сюда готовой.

    **Когда курсор не над свечой** строка не пустеет, а показывает последнюю
    свечу ряда и подписывает её словами «последняя свеча». Выбор из трёх:
    пустая строка мигала бы при каждом уходе мыши с графика и отнимала бы
    единственное место, где видна текущая цена; молча оставленные прежние
    числа — неправда о том, где стоит курсор; поэтому числа остаются, но
    названы своим именем. Время свечи стоит в строке слева всегда, так что
    вопрос «к какой свече это относится» без ответа не остаётся ни разу.

    **Цвет один на всю строку и означает ровно одно** — знак изменения против
    закрытия предыдущей свечи. Не направление тела свечи (`ЗАКР` против
    `ОТКР`): тогда на одной строке оказались бы два разных «падения», и цвет
    четырёх чисел спорил бы со знаком пятого. ⚠️ У брокера правило может
    оказаться другим; сверить глазами на первой же демонстрации.

    ⚠️ **Строка красит свой фон сама, цветом темы** (`B-013`). Виджет без
    собственного фона показывается на системном — в светлой системе это
    `#efefef`, — и цвета темы оказываются не на том фоне, для которого
    подобраны. Замер по снимку 04.09.2026: в тёмной теме дата и время свечи
    выводились цветом `#e6e9ef` по `#efefef`, контраст 1,06:1 при пороге
    4,5:1, то есть их не было видно вовсе; в светлой на том же сером фоне
    зелёный давал 3,87:1. Фон темы делает строку продолжением графика,
    у которого фон тот же, и возвращает цветам тот фон, на котором они
    измерены. Контраст на **нарисованной картинке** меряет
    `tests/test_ui_panel.py`.
    """

    def __init__(self, parent: QWidget | None = None, theme: Theme | None = None) -> None:
        super().__init__(parent)
        self._theme: Theme = theme if theme is not None else current_theme()
        self._info: CandleInfo | None = None
        self._hovered = False
        #: Ячейки строки. Публичные — как ячейки `StatusPanel`, и по той же
        #: причине: написанное в них и есть всё видимое состояние виджета.
        #: Ключ — имя поля свечи, то же, что во второй колонке `PRICE_FIELDS`.
        self.values: dict[str, QLabel] = {}
        self._captions: list[QLabel] = []

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 2, 8, 2)
        layout.setSpacing(4)

        self.moment = self._add_cell(layout, "СВЕЧА")
        for caption, field in PRICE_FIELDS:
            self.values[field] = self._add_cell(layout, caption)
        self.change = self._add_cell(layout, "ИЗМЕНЕНИЕ")
        self.note = QLabel()
        self._captions.append(self.note)
        layout.addWidget(self.note)
        layout.addStretch(1)

        self.setToolTip(BAR_HINT)
        paint_background(self, self._theme)
        self._refresh()

    def _add_cell(self, layout: QHBoxLayout, caption: str) -> QLabel:
        """Подпись и значение рядом — одна ячейка строки. Возвращает значение."""
        title = QLabel(caption)
        self._captions.append(title)
        value = QLabel(EMPTY)
        font = value.font()
        font.setBold(True)
        value.setFont(font)
        layout.addWidget(title)
        layout.addWidget(value)
        layout.addSpacing(10)
        return value

    # ------------------------------------------------------------------ данные

    def show_candle(self, info: CandleInfo, *, hovered: bool = True) -> None:
        """Показать сведения об этой свече.

        `hovered=False` — свеча показана не потому, что на неё навели, а как
        последняя в ряду; строка подписывает это словами.
        """
        self._info = info
        self._hovered = hovered
        self._refresh()

    def clear(self) -> None:
        """Свечей нет вовсе — график ещё пуст. Прочерки вместо чисел."""
        self._info = None
        self._hovered = False
        self._refresh()

    def set_theme(self, theme: Theme) -> None:
        """Перекрасить строку под новую тему — фон, подписи и числа."""
        self._theme = theme
        paint_background(self, theme)
        self._refresh()

    # ------------------------------------------------------------------ отрисовка

    def _color(self) -> str:
        """Цвет чисел: рост — зелёный, падение — красный, иначе обычный текст.

        Оттенки берутся у свечей (`ui/theme.py`), а не подбираются здесь:
        число и свеча, которую оно описывает, обязаны быть одного цвета.
        Контраст к фону обеих тем меряет `tests/test_ui_panel.py` — на тёмном
        фоне «зелёный» и «красный» из светлой темы нечитаемы, и это не
        косметика, а невидимый знак изменения.
        """
        change = self._info.change if self._info is not None else None
        if change is None or change == 0:
            return self._theme.text
        return self._theme.bull if change > 0 else self._theme.bear

    def _refresh(self) -> None:
        """Переписать всю строку целиком — числа, цвет, подсказки и примечание.

        Целиком, а не по изменившемуся: строка коротка, а частичное обновление
        оставляет на экране числа прошлой свечи рядом с цветом новой.
        """
        info = self._info
        color = self._color()
        for _, field in PRICE_FIELDS:
            label = self.values[field]
            label.setText(fmt_level(getattr(info.candle, field) if info is not None else None))
            label.setStyleSheet(f"color: {color};")
        self.moment.setText(
            f"{fmt_datetime(info.candle.opens_at)} МСК" if info is not None else EMPTY
        )
        self.moment.setStyleSheet(f"color: {self._theme.text};")
        self.change.setText(change_text(info))
        self.change.setStyleSheet(f"color: {color};")
        self.change.setToolTip(
            NO_PREVIOUS_HINT if info is not None and info.change is None else CHANGE_HINT
        )
        self.note.setText("" if info is None or self._hovered else LAST_CANDLE_NOTE)
        for caption in self._captions:
            caption.setStyleSheet(f"color: {self._theme.text_dim};")


def paint_background(widget: QWidget, theme: Theme) -> None:
    """Залить виджет фоном темы — тем же, что у графика.

    Палитрой, а не таблицей стилей: правило `background-color` на обычном
    `QWidget` Qt не рисует вовсе, пока виджету не выставлен признак
    `WA_StyledBackground`, и молчаливо не рисует — фон остаётся системным.
    Ровно так выглядели `B-013` (строка сведений) и `D-016` (полоса
    с галочками и легендой): светлый рубец поперёк тёмного окна.

    Цвет надписей (`WindowText`) ставится заодно, хотя каждая надпись красится
    ещё и своей таблицей стилей: надпись, добавленная сюда завтра без стиля,
    иначе взяла бы системный тёмный цвет и пропала бы на тёмном фоне.
    """
    palette = widget.palette()
    palette.setColor(QPalette.ColorRole.Window, QColor(theme.background))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(theme.text))
    widget.setPalette(palette)
    widget.setAutoFillBackground(True)


def swatch(item: LegendItem, theme: Theme, surface: ChartSurface, widget: QWidget) -> QPixmap:
    """Значок строки легенды — картинкой, нарисованной тем же кодом, что график.

    Метку рисует **отрисовщик** (`ChartSurface.draw_marker_glyph`), а не эта
    функция: пока форм было две — одна на графике, другая в легенде, — правка
    одной оставляла вторую старой, и рядом на экране оказывались метка и её
    объяснение, изображающие разное.

    Фон значка — фон темы, тот же, что у графика: полупрозрачные заливки
    (круг «вне расчёта», затенение) на прозрачном фоне выглядят иначе, чем
    на графике, а значок обязан выглядеть ровно так же.
    """
    ratio = widget.devicePixelRatioF()
    pixmap = QPixmap(int(SWATCH_WIDTH * ratio), int(SWATCH_HEIGHT * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(QColor(theme.background))
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    box = QRectF(0, 0, SWATCH_WIDTH, SWATCH_HEIGHT)
    if isinstance(item.sample, MarkerSample):
        surface.draw_marker_glyph(
            painter,
            box.center(),
            item.sample.kind,
            item.sample.layer,
            GlyphStyle(theme, widget.font()),
        )
    elif isinstance(item.sample, LineSample):
        draw_line_sample(
            painter, box, getattr(theme, item.sample.colour), dashed=item.sample.dashed
        )
    else:
        draw_area_sample(
            painter, box, theme, getattr(theme, item.sample.colour), filled=item.sample.filled
        )
    painter.end()
    return pixmap


class LegendPanel(QWidget):
    """Легенда: значок, название и объяснение на каждое обозначение графика.

    Содержимое — таблица `ui/legend.py`, а не разметка руками. Панель обходит
    её и раскладывает по трём колонкам; строка, забытая в таблице, не появится
    ни здесь, ни где-либо ещё, и это ловит проверка полноты.

    Строки каждого источника показываются, только когда включена его
    галочка: легенда объясняет то, что **может появиться** на экране,
    а не всё, что бывает на свете.
    """

    #: Легенду собрали заново — число строк могло смениться, и окно,
    #: в котором она лежит, подгоняет высоту.
    rebuilt = Signal()

    def __init__(
        self, surface: ChartSurface, theme: Theme, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self._surface = surface
        self._theme = theme
        #: Что включено галочками «Слоёв меток» — по нему отбираются строки.
        self._shown = SourceFilter.default()
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(10, 2, 10, 4)
        self._grid.setHorizontalSpacing(14)
        self._grid.setVerticalSpacing(1)
        for column in range(LEGEND_COLUMNS):
            self._grid.setColumnStretch(column * 2 + 1, 1)
        #: Написанное на панели, слева направо и сверху вниз. Публичное
        #: по той же причине, что ячейки строки сведений: это всё её
        #: видимое состояние, и проверять его больше негде.
        self.rows: list[tuple[QLabel, QLabel]] = []
        paint_background(self, theme)
        self.rebuild()

    def set_filter(self, shown: SourceFilter) -> None:
        """Галочки «Слоёв меток» сменились — легенда идёт следом."""
        if shown == self._shown:
            return
        self._shown = shown
        self.rebuild()

    def set_theme(self, theme: Theme) -> None:
        self._theme = theme
        paint_background(self, theme)
        self.rebuild()

    def rebuild(self) -> None:
        """Собрать легенду заново — целиком.

        Целиком, а не по изменившемуся: строк полтора десятка, а частичное
        обновление оставляет значок прошлой темы рядом с текстом новой.
        Прежние строки прячутся сразу, а удаляются потом: до удаления они
        оставались на экране поверх новых, на своих старых местах.
        """
        while self._grid.count():
            taken = self._grid.takeAt(0)
            widget = taken.widget() if taken is not None else None
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self.rows = []
        shown = legend_items(self._shown)
        for number, item in enumerate(shown):
            row, column = divmod(number, LEGEND_COLUMNS)
            icon = QLabel()
            icon.setPixmap(swatch(item, self._theme, self._surface, self))
            icon.setToolTip(item.hint)
            text = QLabel(
                f'<b style="color:{self._theme.text}">{item.title}</b>'
                f'<span style="color:{self._theme.text_dim}"> — {item.meaning}</span>'
            )
            text.setTextFormat(Qt.TextFormat.RichText)
            text.setWordWrap(True)
            text.setToolTip(item.hint)
            self._grid.addWidget(icon, row, column * 2)
            self._grid.addWidget(text, row, column * 2 + 1)
            # Сразу, а не очередью Qt: строку, добавленную в показанную
            # легенду, Qt показывает позже, и до того раскладка её не считает —
            # окно легенды по `rebuilt` ужалось бы до одной шапки.
            icon.show()
            text.show()
            self.rows.append((icon, text))
        self.rebuilt.emit()

    def preferred_width(self) -> int:
        """Ширина, при которой объяснение строки — в одну-две строки текста.

        Считается от шрифта, а не числом точек: со шрифтом ×1,2 и на экране
        150 % те же слова шире.
        """
        margins = self._grid.contentsMargins()
        spacing = self._grid.horizontalSpacing()
        text = self.fontMetrics().averageCharWidth() * LEGEND_TEXT_CHARS
        column = SWATCH_WIDTH + spacing + text
        return (
            margins.left() + margins.right()
            + LEGEND_COLUMNS * column + (LEGEND_COLUMNS - 1) * spacing
        )


def trades_in_span(span: ChartSpan, trades: Sequence[TradeRow]) -> list[TradeRow]:
    """Сделки, задевшие выделенный отрезок времени.

    Отбор по времени, а не по номеру строки в журнале: человек выделяет кусок
    графика, а не строки таблицы. Сделка попадает в отрезок, если хоть какой-то
    её частью в него заходит — вход внутри, выход внутри или отрезок целиком
    внутри сделки. Сделка, начавшаяся до выделенного куска и закрывшаяся
    в нём, — это ровно та сделка, про которую человек и спрашивает.

    Всё время приводится к МСК обеими сторонами: `ChartSpan` приходит с оси
    (там уже МСК), а `TradeRow` — из прогона, где время может оказаться
    наивным. Сравнение наивного с зонным роняет окно исключением, а сравнение
    приведённого — нет.
    """
    since, until = to_msk(span.start), to_msk(span.end)
    picked = []
    for row in trades:
        entry = to_msk(row.entry_time)
        finish = to_msk(row.exit_time) if row.exit_time is not None else entry
        if entry < until and max(finish, entry) >= since:
            picked.append(row)
    return picked


@dataclass(frozen=True, slots=True)
class SpanFacts:
    """Всё, что известно про выделенный участок, — одним свёртком.

    Сюда попадает то, что панель уже получила от прогона и держит для графика:
    сделки, метки и затенение. Ничего нового не считается — участок только
    отбирает по времени то, что и так нарисовано на экране.
    """

    span: ChartSpan
    #: Все строки «Сделок» — по блокам их раскладывает `shown`.
    trades: tuple[TradeRow, ...] = ()
    markers: tuple[Marker, ...] = ()
    shades: tuple[Shade, ...] = ()
    #: Галочки «Слоёв меток»: блок разбора — на каждую включённую.
    shown: SourceFilter = SourceFilter.default()


def source_rows(facts: SpanFacts, source: TradeSource) -> list[TradeRow]:
    """Строки одного источника, задевшие участок (`trades_in_span`)."""
    return trades_in_span(facts.span, [row for row in facts.trades if row.source is source])


def span_summary(
    facts: SpanFacts, source: TradeSource = TradeSource.SIMULATION
) -> SpanTotals | None:
    """Итог участка по одному источнику или `None`, если складывать нечего.

    Строка открытой позиции из журнала окна (выхода нет, результат плавающий,
    `app/port.py::_open_row`) — не сделка: в деньги участка она не идёт
    (ревью 13.11.2026). У «Отчётов» её нет вовсе (`JournalTabs.closed_trades`).
    Каждый источник — своим итогом: боевая сделка рядом с симуляцией в итог
    симуляции не входит, и наоборот (решение 0076).
    """
    picked = [row for row in source_rows(facts, source) if row.exit_time is not None]
    return span_totals(picked) if picked else None


def _summary_notes(facts: SpanFacts, totals: SpanTotals) -> list[str]:
    """Оговорки к итогу: чего в нём не хватает и почему.

    Каждая строка появляется, только когда её случай наступил. Пустая
    оговорка на каждый разбор приучает не читать оговорки вовсе.
    """
    notes = []
    if totals.counted < totals.trades:
        notes.append(
            f"   Итог посчитан по {totals.counted} сделкам из {totals.trades}: "
            "по остальным прогон результата не передал."
        )
    if totals.net_profit_rub is None and totals.gross_profit_rub is not None:
        notes.append(
            "   Чистой прибыли нет: тариф комиссии не задан, и во что обошёлся "
            "участок — неизвестно. Валовая прибыль результатом не считается."
        )
    if totals.gross_profit_rub is None and totals.counted:
        notes.append(
            "   Деньги не сложены и доля прибыльных не посчитана: тариф комиссии "
            "задан не у всех сделок участка, и чистые результаты лежат в одном "
            "столбике с валовыми. «Прибыльная» в этих двух половинах означает "
            "разное — сделка с валовым плюсом бывает убыточной после комиссии."
        )
    if facts.span.holes:
        notes.append(
            "   Итог — по тем сделкам, что есть: внутри участка пропуск данных "
            "(о нём ниже отдельной строкой)."
        )
    return notes


def _summary_lines(facts: SpanFacts, source: TradeSource) -> list[str]:
    """Итог участка по источнику одной строкой — до списка сделок, а не под ним.

    Разбор открывают ради ответа «сколько», а не ради чтения восьми абзацев:
    «тут не хватает итоговой цифры — профит или проёб» (владелец счёта,
    05.09.2026). Список сделок остаётся ниже как расшифровка.

    Слова и порядок — те же, что в итоговой строке под журналом сделок,
    и берутся из одной таблицы. Два разных набора слов про одни и те же
    деньги были бы новой путаницей вместо снятой.

    Пустота называется словами, а не нулём: «0,00 ₽» — это утверждение
    «участок вышел в ноль», и в трёх случаях ниже такого утверждения у нас
    нет. Случаи разные и названы по-разному, потому что означают разное:

    * сделок этого источника в окно не передавали вовсе — прогона ещё не было,
      робот этого компьютера не торговал;
    * сделки есть, но не в этом участке;
    * сделки есть, а результат по ним прогон не передал.

    Два краевых случая итог не отменяют. **Пропуск данных** внутри участка:
    итог считается по тому, что есть, и оговорка об этом стоит тут же.
    **Часть участка вне торгового окна**: особым случаем это не является —
    сделок там нет по построению, и затенение уже говорит об этом своей
    строкой.
    """
    if not any(row.source is source for row in facts.trades):
        return [f"Итог участка: {_NOTHING_AT_ALL[source]}"]
    totals = span_summary(facts, source)
    if totals is None:
        return [f"Итог участка: в этом участке сделок нет — {_nothing_here(facts, source)}"]
    if not totals.counted:
        return [
            f"Итог участка: сделок здесь {totals.trades}, но результата по ним "
            "прогон не передал — складывать нечего."
        ]
    line = "Итог участка — " + " · ".join(summary_parts(totals, SPAN_FIELDS))
    return [line, *_summary_notes(facts, totals)]


#: Почему у источника нет ни одной строки за весь показанный период.
_NOTHING_AT_ALL: dict[TradeSource, str] = {
    TradeSource.SIMULATION: "сделок в окно ещё не передавали — складывать нечего.",
    TradeSource.ROBOT: (
        "у робота этого компьютера сделок за показанный период нет. Сделки "
        "робота с другого компьютера и ручные видны в «Счёте»."
    ),
    TradeSource.FORECAST: (
        "отдельных сделок у прогноза нет: его полые метки — решения той же "
        "модели, что «Симуляция», а сравнение расчёта с исполнением — в метках ниже."
    ),
    TradeSource.ACCOUNT: "",
}


def _nothing_here(facts: SpanFacts, source: TradeSource) -> str:
    """Почему у источника нет сделок в участке, хотя в периоде они есть."""
    if source is not TradeSource.ROBOT:
        return "складывать нечего."
    moments = sorted(
        to_msk(row.exit_time or row.entry_time)
        for row in facts.trades if row.source is source
    )
    return (
        "у робота этого компьютера сделок за участок нет: его сделки в показанном "
        f"периоде — с {fmt_date(moments[0])} по {fmt_date(moments[-1])}. Сделки "
        "робота с другого компьютера и ручные видны в «Счёте»."
    )


def _head_lines(facts: SpanFacts) -> list[str]:
    """Заголовок: какой отрезок времени разбираем.

    Дата у конца отрезка появляется, только если он в другом дне: в обычном
    случае она повторяла бы начало и мешала бы читать, а на участке через
    ночь без неё непонятно, о каком дне речь.
    """
    since, until = to_msk(facts.span.start), to_msk(facts.span.end)
    tail = fmt_time(until) if since.date() == until.date() else fmt_datetime(until)
    return [f"Разбор участка {fmt_datetime(since)} — {tail} МСК"]


def _hole_lines(facts: SpanFacts) -> list[str]:
    """Пропуски данных внутри участка — отдельной строкой и вслух.

    «Данных нет» и «сделок не было» — разные утверждения, и второе, сказанное
    вместо первого, есть ровно то, за что заведён `B-005`.

    Больше `DIGEST_FOLD_OVER` пропусков — одна строка со счётом: на весь
    период их сотни (клиринг и вечерний перерыв каждый день), и список
    заслонял сделки, ради которых разбор открывали.
    """
    holes = facts.span.holes
    if len(holes) > DIGEST_FOLD_OVER:
        minutes = sum(_minutes(since, until) for since, until in holes)
        return [
            f"⚠ Пропусков данных внутри участка: {len(holes)}, всего {fmt_minutes(minutes)}. "
            "Свечей за это время нет — это не «сделок не было»."
        ]
    return [
        f"⚠ В участок попал пропуск данных: {fmt_time(since)}–{fmt_time(until)} МСК. "
        "Свечей за это время нет — это не «сделок не было»."
        for since, until in holes
    ]


def _quiet_lines(facts: SpanFacts) -> list[str]:
    """Затенённое время внутри участка: там робот молчал, и сказано почему.

    Ответ на первый вопрос, который возникает у пустого участка: «почему
    здесь ничего не происходило». Причина уже нарисована затенением, здесь
    она названа словами. Больше `DIGEST_FOLD_OVER` отрезков — одна строка
    со счётом, по той же причине, что у пропусков.
    """
    since, until = to_msk(facts.span.start), to_msk(facts.span.end)
    inside = [
        shade for shade in facts.shades
        if to_msk(shade.start) < until and to_msk(shade.end) > since
    ]
    if len(inside) > DIGEST_FOLD_OVER:
        minutes = sum(
            _minutes(max(to_msk(shade.start), since), min(to_msk(shade.end), until))
            for shade in inside
        )
        return [
            f"Затенённых отрезков внутри участка: {len(inside)}, всего "
            f"{fmt_minutes(minutes)} — там робот сделок не совершает"
        ]
    return [
        f"Затенено: {shade.note or shade.kind.label} "
        f"({fmt_time(shade.start)}–{fmt_time(shade.end)} МСК) — там робот "
        "сделок не совершает"
        for shade in inside
    ]


def _trade_section(facts: SpanFacts, source: TradeSource) -> list[str]:
    """Сделки участка одного источника — со всеми числами, которые пришли готовыми.

    Три случая пустоты названы по-разному, и это не педантизм: «сделок
    не передавали вовсе», «сделки есть, но не здесь» и «здесь пропуск данных»
    означают разное, а молчание вместо любого из них читается как «сделок
    не было». Почему пусто — уже сказано строкой итога над списком.
    """
    if source is TradeSource.SIMULATION and not facts.trades:
        return [
            "Сделок в окно ещё не передавали: разбор появится после прогона "
            "на истории или после первой сделки робота."
        ]
    picked = source_rows(facts, source)
    if not picked:
        return []
    lines = [f"Сделок в участке: {len(picked)}"]
    for number, row in enumerate(picked, start=1):
        lines.extend(trade_lines(number, row))
    return lines


#: Заголовки блоков разбора — по одному на включённую галочку «Слоёв меток».
#: Порядок — порядок блоков: что было на бирже — первым (владелец счёта
#: 26.12.2026: «выделяю участок — на нём 2 сделки от биржи, а ты пишешь,
#: что нет ничего»).
BLOCK_TITLES: dict[TradeSource, str] = {
    TradeSource.ACCOUNT: f"{ACCOUNT_TITLE} — заявки на вашем счёте («Счёт»)",
    TradeSource.ROBOT: "Робот — сделки этого робота у брокера",
    TradeSource.SIMULATION: "Симуляция — сделки расчёта, заявок брокеру не было",
    TradeSource.FORECAST: "Прогноз — что предполагал алгоритм, заявок не было",
}


def _account_block(facts: SpanFacts) -> list[str]:
    """«Сделки на бирже»: заявки счёта участка по времени заявки, их результат и каждая.

    Результат — сумма результатов заявок, закрывших часть позиции
    (`ui.export.account_totals`) — то же сложение, что в строке под таблицей.
    """
    title = BLOCK_TITLES[TradeSource.ACCOUNT]
    if not any(row.from_account for row in facts.trades):
        return [
            title,
            "Заявок на счёте за показанный период в программе нет: список сделок "
            "счёта загружается у брокера, пока есть связь, — когда загружен, "
            "сказано строкой под таблицей «Сделки».",
        ]
    picked = source_rows(facts, TradeSource.ACCOUNT)
    totals = account_totals(picked)
    if totals is None:
        return [title, f"{ACCOUNT_TITLE} за участок: заявок на счёте здесь нет."]
    lines = [title, f"{ACCOUNT_TITLE} за участок — " + " · ".join(totals.parts())]
    if totals.guessed:
        lines.append(
            "   Позиция до первой загруженной сделки неизвестна — связи с брокером "
            "с запуска не было; счёт ведётся от нулевой позиции."
        )
    for number, row in enumerate(picked, start=1):
        lines.extend(trade_lines(number, row))
    return lines


def _source_sections(facts: SpanFacts) -> list[str]:
    """Блок на каждую включённую галочку: заголовок, итог участка, сделки."""
    lines: list[str] = []
    for source, title in BLOCK_TITLES.items():
        if not facts.shown.shows(source):
            continue
        if source is TradeSource.ACCOUNT:
            lines.extend(_account_block(facts))
            continue
        lines.append(title)
        lines.extend(_summary_lines(facts, source))
        lines.extend(_trade_section(facts, source))
    return lines or [
        "Все галочки «Слоёв меток» над графиком сняты — сделок в разборе нет."
    ]


def _marker_section(facts: SpanFacts) -> list[str]:
    """Метки участка вместе с их готовой подсказкой.

    Подсказка метки уже содержит сравнение расчёта с исполнением — расчётную
    цену, фактическую и расхождение в пунктах и рублях (`app/convert.py`).
    Считает это тот, кто знает шаг цены и стоимость пункта; здесь оно только
    показывается. Ради этих строк разбор и открывают: они отвечают на вопрос
    «почему сделка вышла такой», а не «какая она была».
    """
    since, until = to_msk(facts.span.start), to_msk(facts.span.end)
    picked = [m for m in facts.markers if since <= to_msk(m.time) < until]
    if not picked:
        return []
    lines = ["Метки на этом участке:"]
    for marker in picked:
        head = (
            f"   {marker.kind.label} · {fmt_time(marker.time)} МСК · "
            f"{fmt_level(marker.price)}"
        )
        lines.append(f"{head} · {marker.layer.label.lower()}")
        lines.extend(f"      {part}" for part in (marker.tooltip or "").splitlines() if part)
    return lines


#: Разделы разбора по порядку. Список, а не пять вызовов подряд: порядок
#: разделов — это данные, и добавление раздела не требует помнить о втором
#: месте, где перечислены все остальные.
DIGEST_SECTIONS = (
    _head_lines,
    _hole_lines,
    _quiet_lines,
    _source_sections,
    _marker_section,
)


def digest_lines(
    span: ChartSpan,
    trades: Sequence[TradeRow],
    markers: Sequence[Marker] = (),
    shades: Sequence[Shade] = (),
    shown: SourceFilter | None = None,
) -> list[str]:
    """Разбор выделенного отрезка — готовыми строками для человека.

    Ничего не считает. Причина выхода, цены, результат, комиссия и сравнение
    расчёта с фактом приходят готовыми из прогона; здесь они отбираются
    по времени и раскладываются словами — блоком на каждую включённую
    галочку «Слоёв меток» (`shown`; `None` — как по умолчанию вне боя).
    """
    facts = SpanFacts(
        span, tuple(trades), tuple(markers), tuple(shades),
        shown=SourceFilter.default() if shown is None else shown,
    )
    lines: list[str] = []
    for section in DIGEST_SECTIONS:
        lines.extend(section(facts))
    return lines


def trade_lines(number: int, row: TradeRow) -> list[str]:
    """Одна сделка словами: сторона, объём, вход, выход, причина, результат.

    Прочерк там, где числа нет, и рядом сказано, почему его нет. Молчаливый
    пропуск строки читался бы как «этого не было», хотя на деле «этого
    не передали» — разные вещи, и вторая означает недоделку, а не сделку.
    """
    if row.from_account:
        return _account_trade_lines(number, row)
    lines = [
        f"{number}. {row.side.label} · {fmt_volume(row.volume)} — "
        f"вход {fmt_datetime(row.entry_time)} по {fmt_level(row.entry_price)}",
    ]
    if row.exit_time is None:
        lines.append("   Выход: позиция ещё открыта")
    else:
        lines.append(
            f"   Выход: {fmt_datetime(row.exit_time)} по {fmt_level(row.exit_price)}"
            f" · держали {fmt_span(row.entry_time, row.exit_time)}"
        )
    lines.append(f"   Почему вышли: {row.exit_reason or 'причина не передана'}")
    lines.append(_result_line(row))
    if row.origin is not None:
        # Происхождение прогона называет тот, кто его затеял (`app/convert.py`).
        # Не назвал — строки нет: «происхождение не названо» в каждой сделке
        # заняло бы место и не сказало бы ничего.
        lines.append(f"   Откуда: {row.origin.label}")
    if row.beside:
        lines.append(
            f"   Кто делал: {row.maker_text}, боевой режим — в итог показанного "
            "прогона не входит"
        )
    if row.forecast:
        lines.append(
            f"   Кто делал: {row.maker_text} — расчёт прежнего контракта, заявок "
            "по нему не было; в итог не входит"
        )
    if row.trade_id:
        lines.append(f"   Заявка у брокера: {row.trade_id}")
    return lines


def _account_trade_lines(number: int, row: TradeRow) -> list[str]:
    """Заявка счёта словами: время, покупка или продажа, объём, цена, позиция, результат.

    Подробности (`TradeRow.note`) — готовые слова `app/`: исполнения заявки
    с номерами сделок биржи, что стало с позицией, откуда комиссия.
    """
    ticker = f" {row.symbol}" if row.symbol else ""
    result = (
        f"   Результат закрытой части: {fmt_money(row.profit_rub, sign=True)}"
        if row.profit_rub is not None
        else "   Результата нет: заявка открыла или долила позицию — он будет "
        "у заявки, которая её закроет"
    )
    lines = [
        f"{number}. {fmt_datetime(row.entry_time, seconds=True)} · {row.side_text} "
        f"{fmt_volume(row.volume)}{ticker} по {fmt_level(row.entry_price)} · "
        f"позиция {row.exit_reason}",
        f"{result} · {_order_fee_words(row)}",
        f"   Кто делал: {row.maker_text}",
    ]
    lines.extend(f"   {line}" for line in row.note.splitlines())
    return lines


def _order_fee_words(row: TradeRow) -> str:
    """Комиссия заявки счёта словами — с тем, откуда она: брокер или тариф."""
    if row.commission_rub is None:
        return "комиссия неизвестна"
    if row.fee_from_broker:
        return f"комиссия брокера за заявку {fmt_money(row.commission_rub)}"
    return f"комиссия заявки по тарифу {fmt_money(row.commission_rub)} — брокер её не сообщил"


def _result_line(row: TradeRow) -> str:
    """Строка результата сделки. Числа взяты как есть, ни одно не выводится."""
    if row.profit_rub is None:
        return "   Результат: — (прогон его не передал)"
    percent = (
        f" ({fmt_percent(row.profit_pct, sign=True)})" if row.profit_pct is not None else ""
    )
    commission = (
        f" · комиссия {fmt_money(row.commission_rub)}"
        if row.commission_rub is not None
        else " · комиссия не передана: тариф не задан"
    )
    return f"   Результат: {fmt_money(row.profit_rub, sign=True)}{percent}{commission}"


def fmt_span(since: datetime, until: datetime) -> str:
    """Сколько времени прошло между двумя отметками: «1 ч 15 мин».

    ⚠️ Вычитание здесь — то же самое действие, которое человек делает глазами
    по двум часам на экране, и разобрано оно теми же признаками, что вычитание
    закрытий в строке сведений (`ui/models.py::CandleInfo`): ни объёма, ни
    стороны, ни комиссии, ни одного торгового правила. Прибыль, процент
    и комиссию считает `engine/` и приносит готовыми.
    """
    return fmt_minutes(_minutes(since, until))


def _minutes(since: datetime, until: datetime) -> int:
    """Целых минут между двумя отметками — то же вычитание часов, что в `fmt_span`."""
    return int((to_msk(until) - to_msk(since)).total_seconds() // 60)


def fmt_minutes(minutes: int) -> str:
    """«1 ч 15 мин» из числа минут. Отрицательное — прочерк, а не «−5 мин»."""
    if minutes < 0:
        return EMPTY
    hours, rest = divmod(minutes, 60)
    return f"{hours} ч {rest} мин" if hours else f"{rest} мин"


class TradeDigest(QWidget):
    """Всплывающее окно с разбором выделенного участка.

    Всплывающее (`Qt.Popup`), а не панель под графиком: разбор нужен в ответ
    на действие мышью и тут же закрывается. Панель отняла бы высоту у графика
    навсегда ради того, что смотрят несколько секунд.

    Закрывается очевидно и без кнопок: щелчок мимо окна и клавиша Esc —
    и то и другое даёт Qt всплывающему окну само. Окно прижимается к экрану,
    чтобы разбор сделки у правого края графика не уехал за его границу.
    """

    def __init__(self, parent: QWidget | None = None, theme: Theme | None = None) -> None:
        super().__init__(parent, Qt.WindowType.Popup)
        self._theme = theme if theme is not None else current_theme()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.StyledPanel)
        self.body = QLabel()
        self.body.setTextFormat(Qt.TextFormat.RichText)
        self.body.setWordWrap(True)
        self.body.setMargin(10)
        self.body.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._scroll.setWidget(self.body)
        layout.addWidget(self._scroll)
        self.set_theme(self._theme)

    def set_theme(self, theme: Theme) -> None:
        self._theme = theme
        paint_background(self, theme)
        paint_background(self.body, theme)
        self.body.setStyleSheet(f"color: {theme.text};")

    def show_span(self, facts: SpanFacts, at: QPoint) -> None:
        """Показать разбор отрезка рядом с точкой `at` (координаты экрана)."""
        lines = digest_lines(
            facts.span, facts.trades, facts.markers, facts.shades, shown=facts.shown
        )
        titles = {lines[0], *BLOCK_TITLES.values()}
        markup = "<br>".join(
            f"<b>{_escape(line)}</b>" if line in titles
            else _escape(line).replace("   ", "&nbsp;&nbsp;&nbsp;")
            for line in lines
        )
        self.body.setText(_stress_net(markup, facts, self._theme))
        self.body.adjustSize()
        width = min(max(self.body.sizeHint().width() + 30, 320), DIGEST_WIDTH)
        height = min(self.body.heightForWidth(width - 30) + 26, DIGEST_HEIGHT)
        self.resize(width, max(height, 90))
        self.move(_fit_on_screen(at, self.size().width(), self.size().height()))
        self.show()


def _stress_net(markup: str, facts: SpanFacts, theme: Theme) -> str:
    """Выделить результат каждого блока участка среди соседних чисел.

    Ради него разбор и открывают, а в ряду «Сделок · Прибыльных · Валовая ·
    Комиссия · Чистая прибыль» он ничем не отличается от соседей.

    Кусок, который выделяется, строится тем же вызовом, что и сама строка
    (`SummaryField.part`, `AccountTotals.parts`). Разойтись со строкой он
    поэтому не может: не совпало — ничего не выделено, а не выделено чужое
    место. Блоки идут по порядку, и поиск каждого куска начинается после
    предыдущего: одинаковые суммы двух блоков не выделяются в одном месте.

    Цвет — по знаку, как в итоге под журналом сделок и в панели состояния:
    `success` на плюсе, `danger` на минусе. Знак при этом остаётся буквой
    внутри числа (`fmt_result`): цвет здесь второй носитель смысла, а не
    единственный, иначе минус исчезает на чёрно-белой печати и для того,
    кто плохо различает красное и зелёное.
    """
    cursor = 0
    for fragment, value in _nets(facts):
        place = markup.find(fragment, cursor)
        if place < 0:
            continue
        colour = theme.success if value >= 0 else theme.danger
        stressed = f'<b style="color:{colour}">{fragment}</b>'
        markup = markup[:place] + stressed + markup[place + len(fragment):]
        cursor = place + len(stressed)
    return markup


def _nets(facts: SpanFacts) -> list[tuple[str, float]]:
    """Результат каждого включённого блока — кусок разметки и число, по порядку блоков."""
    found: list[tuple[str, float]] = []
    for source in BLOCK_TITLES:
        if not facts.shown.shows(source):
            continue
        if source is TradeSource.ACCOUNT:
            orders = account_totals(source_rows(facts, source))
            if orders is not None and orders.net_rub is not None:
                found.append((
                    _escape(f"результат {fmt_money(orders.net_rub, sign=True)}"), orders.net_rub,
                ))
            continue
        totals = span_summary(facts, source)
        if totals is not None and totals.net_profit_rub is not None:
            found.append((
                _escape(summary_field("net_profit_rub").part(totals.net_profit_rub)),
                totals.net_profit_rub,
            ))
    return found


def _escape(text: str) -> str:
    """Текст сделки в разметку. Экранируется, потому что приходит из прогона."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _fit_on_screen(at: QPoint, width: int, height: int) -> QPoint:
    """Сдвинуть окно так, чтобы оно целиком осталось на экране.

    Разбор сделки у правого края графика иначе уезжает за границу экрана —
    вместе с половиной чисел, ради которых его открыли.
    """
    # `screenAt` возвращает `None`, когда точка вне всех экранов — например,
    # окно перетащили за край. Тогда берётся главный экран: он есть всегда,
    # пока есть само приложение Qt.
    screen = QGuiApplication.screenAt(at) or QGuiApplication.primaryScreen()
    area = screen.availableGeometry()
    if area.isEmpty():
        return at
    x = min(max(at.x() + 12, area.left()), max(area.right() - width, area.left()))
    y = min(max(at.y() + 12, area.top()), max(area.bottom() - height, area.top()))
    return QPoint(int(x), int(y))


#: Галочки, которые вместе не включаются: одна сделка робота есть и в списке
#: счёта, и в журнале робота.
_RIVALS: dict[TradeSource, TradeSource] = {
    TradeSource.ACCOUNT: TradeSource.ROBOT,
    TradeSource.ROBOT: TradeSource.ACCOUNT,
}


class ChartPanel(QWidget):
    """График со строкой сведений, легендой, слоями меток и разбором сделок."""

    #: Галочки «Слоёв меток» сменились — `SourceFilter`. Таблицу «Сделки»
    #: фильтрует по нему главное окно (`JournalTabs.set_filter`): одно значение
    #: на график, таблицу и разбор.
    sources_changed = Signal(object)

    def __init__(self, parent: QWidget | None = None, surface: ChartSurface | None = None) -> None:
        super().__init__(parent)
        self._theme: Theme = current_theme()
        if surface is None:
            self._surface, self.renderer_note = create_surface(self)
        else:
            self._surface, self.renderer_note = surface, f"График: {surface.name}"

        #: Сделки прогона — те же строки, что в журнале под графиком.
        #: Панель их не считает и не меняет: отбирает по времени для разбора.
        self._trades: list[TradeRow] = []
        #: Метки и затенение — то же самое, что ушло в отрисовку. Держатся
        #: здесь, чтобы разбор участка мог показать сравнение расчёта с фактом
        #: и назвать словами, почему на участке тихо. Своей второй правды
        #: панель не заводит: что нарисовано, то и разбирается.
        self._markers: dict[Layer, list[Marker]] = {layer: [] for layer in Layer}
        self._shades: list[Shade] = []
        #: Последняя свеча ряда и закрытие предыдущей. Не расчёт и не выбор:
        #: панель запоминает то, что через неё же и прошло, чтобы строке
        #: сведений было что показывать, пока курсор не на графике.
        self._tail: CandleInfo | None = None
        #: Курсор стоит на свече. Пока стоит — обновления ряда строку не трогают,
        #: иначе живая свеча перебивала бы то, что человек разглядывает.
        self._hovered = False
        #: Бой просили (`set_combat`): «Прогноз» снимается при входе в бой
        #: и возвращается при выходе. Между ними галочка — за человеком.
        self._combat = False

        self.info_bar = CandleInfoBar(theme=self._theme)
        #: Легенда — без родителя и вне раскладки панели: её показывает
        #: плавающее окно «Что на графике» (`ui.instrument_desk.LegendWindow`,
        #: решение 1 в докстринге модуля). Панель держит её в согласии
        #: с галочками слоёв, темой и происхождением «факта».
        self.legend = LegendPanel(self._surface, self._theme)
        self.digest = TradeDigest(self, self._theme)
        self._build_controls()
        self._listen_to_surface()
        self._build_layout()
        self._paint_strip()

    def _build_controls(self) -> None:
        """Галочки слоёв и кнопки верхней полосы — вместе с их подсказками.

        Подсказка есть у каждого управляющего элемента и написана обычными
        словами: программой пользуется владелец счёта, а не разработчик.
        """
        #: Галочки «Слоёв меток» — по одной на источник сделок (`TradeSource`).
        #: Умолчание вне боя — прогноз, симуляция и счёт (`SourceFilter.default`).
        self.source_boxes: dict[TradeSource, QCheckBox] = {}
        start = SourceFilter.default()
        for source in TradeSource:
            box = QCheckBox(source.label)
            box.setChecked(start.shows(source))
            box.setToolTip(SOURCE_HINTS[source])
            box.toggled.connect(lambda on, source=source: self._toggled(source, on=on))
            self.source_boxes[source] = box
        self.plan_box = self.source_boxes[TradeSource.FORECAST]
        self.sim_box = self.source_boxes[TradeSource.SIMULATION]
        self.account_box = self.source_boxes[TradeSource.ACCOUNT]
        self.robot_box = self.source_boxes[TradeSource.ROBOT]
        #: Раскладка галочек по умолчаниям боя идёт без промежуточных раздач.
        self._quiet = False

        self.last_button = QPushButton("К последней свече")
        self.last_button.setToolTip(
            "Вернуть график к правому краю и дальше следовать за новыми свечами."
        )
        self.last_button.clicked.connect(self._surface.scroll_to_last)
        self._build_view_buttons()
        self._layers_caption = QLabel("Слои меток:")

    def _build_view_buttons(self) -> None:
        """«Весь период», «Разбор всех сделок», «Развернуть график».

        Просьба владельца счёта 09.10.2026: «нельзя увеличить график и выделить
        ВЕСЬ период». Все три — одно нажатие, без настроек: колесом до всего
        ряда в 15 тысяч мест было больше тридцати щелчков, правой протяжкой
        через весь ряд — минуты.
        """
        self.all_button = QPushButton("Весь период")
        self.all_button.setToolTip(
            "Показать весь загруженный ряд свечей в ширину графика.\n"
            "Колесо мыши после этого приближает как обычно.\n"
            "Неактивна, пока на графике нет свечей."
        )
        self.all_button.clicked.connect(self._surface.show_all)
        self.digest_button = QPushButton("Разбор всех сделок")
        self.digest_button.setToolTip(
            "Тот же разбор, что открывает протяжка правой кнопкой по графику, —\n"
            "сразу на весь ряд: итог, пропуски данных, каждая сделка и метки.\n"
            "Неактивна, пока на графике нет свечей."
        )
        self.digest_button.clicked.connect(self._surface.select_all)
        for button in (self.all_button, self.digest_button):
            button.setEnabled(False)  # свечей ещё нет; включает `_set_tail`
        self.wide_button = QPushButton("Развернуть график")
        self.wide_button.setCheckable(True)
        self.wide_button.setToolTip(
            "Отдать графику всю высоту: журналы под ним прячутся.\n"
            "Повторное нажатие возвращает их на прежнее место.\n"
            "То же делает двойной щелчок левой кнопкой по графику."
        )
        self.wide_button.toggled.connect(self._toggle_wide)
        #: Размеры частей разделителя до разворота — чтобы вернуть их же.
        self._sizes_before_wide: list[int] = []

    def _listen_to_surface(self) -> None:
        """Подписаться на то, что отрисовщик знает, а панель — нет.

        Где на экране какая свеча и какие места оси попали под выделение,
        знает только он. Панель по координатам ничего не ищет —
        см. `ChartSurface.set_hover_handler` и `set_span_handler`.
        """
        self._surface.set_hover_handler(self.show_candle_info)
        self._surface.set_span_handler(self.show_span)
        self._surface.set_expand_handler(self._expand_by_click)
        # Состояние галочек раздаётся сразу, а не только при переключении:
        # у отрисовщика все слои видимы по умолчанию, у легенды — свои
        # умолчания, и обе стороны обязаны узнать, как оно на самом деле.
        # Иначе легенда молча объясняет не то, что нарисовано, — а именно
        # на это и жаловался владелец счёта.
        self._apply_filter()

    def _build_layout(self) -> None:
        """Сверху вниз: полоса управления, строка сведений, график."""
        #: Верхняя полоса. Публичная, как и остальные части панели: нарисованное
        #: в ней — всё её видимое состояние, и мерить контраст больше негде
        #: (`D-016`).
        self.strip = QWidget()
        paint_background(self.strip, self._theme)
        top = QHBoxLayout(self.strip)
        top.setContentsMargins(8, 4, 8, 4)
        top.addWidget(self._layers_caption)
        for box in self.source_boxes.values():
            top.addWidget(box)
        top.addStretch(1)
        top.addWidget(self.last_button)
        top.addWidget(self.all_button)
        top.addWidget(self.digest_button)
        top.addWidget(self.wide_button)
        # Разворачивать есть что, только когда панель лежит в разделителе
        # вместе с журналами. Иначе кнопка, которая ничего не делает, —
        # молчаливый отказ, и её не показываем вовсе.
        self.wide_button.setVisible(self._splitter() is not None)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.strip)
        layout.addWidget(self.info_bar)
        layout.addWidget(self._surface.widget(), 1)

    # ------------------------------------------------------------------ данные

    def show_chart(self, data: ChartData) -> None:
        self._surface.show_chart(data)
        for layer in Layer:
            self._markers[layer] = [m for m in data.markers if m.layer is layer]
        self._shades = list(data.shades)
        self._set_tail(tail_info(data.candles))

    def append_candle(self, candle: Candle) -> None:
        self._surface.append_candle(candle)
        self._set_tail(CandleInfo.from_pair(candle, self._tail.candle if self._tail else None))

    def update_last_candle(self, candle: Candle) -> None:
        self._surface.update_last_candle(candle)
        # Свеча та же самая, она ещё растёт: сравнивать её по-прежнему
        # с закрытием предыдущей, а не с самой собой минуту назад.
        self._set_tail(CandleInfo(candle, self._tail.previous_close if self._tail else None))

    def set_average(self, points: Sequence[LinePoint], label: str = "") -> None:
        self._surface.set_average(points, label)

    def set_markers(self, layer: Layer, markers: Sequence[Marker]) -> None:
        self._surface.set_markers(layer, markers)
        self._markers[layer] = list(markers)

    def set_paths(self, layer: Layer, paths: Sequence[TradePath]) -> None:
        self._surface.set_paths(layer, paths)

    def set_levels(self, levels: Sequence[PriceLevel]) -> None:
        self._surface.set_levels(levels)

    def set_shades(self, shades: Sequence[Shade]) -> None:
        self._surface.set_shades(shades)
        self._shades = list(shades)

    def set_trades(self, trades: Sequence[TradeRow]) -> None:
        """Сделки прогона — для разбора выделенного участка.

        Те же строки, что в журнале сделок под графиком. Панель их не считает
        и не переупорядочивает: одна правда на два места на экране.
        """
        self._trades = list(trades)

    def append_trade(self, trade: TradeRow) -> None:
        """Ещё одна сделка — робот закрыл позицию, пока окно открыто."""
        self._trades.append(trade)

    def scroll_to_last(self) -> None:
        self._surface.scroll_to_last()

    def show_moment(self, since: datetime, until: datetime) -> bool:
        """Перевести график к отрезку времени. `False` — его нет на графике."""
        return self._surface.show_moment(since, until)

    def set_theme(self, theme: Theme) -> None:
        self._theme = theme
        self._surface.set_theme(theme)
        self.info_bar.set_theme(theme)
        self.legend.set_theme(theme)
        self.digest.set_theme(theme)
        paint_background(self.strip, theme)
        self._paint_strip()

    # ------------------------------------------------------------------ вид

    def _paint_strip(self) -> None:
        """Перекрасить надписи верхней полосы под тему (`D-016`).

        Полоса — обычный виджет на системной подложке: свой фон она не рисует,
        пока ей не задана палитра, а надписи берут системный цвет. На тёмном
        окне это давало светлый рубец поперёк — видно на снимке
        `.docs/ui/hover-dark.png`. Контраст на нарисованной картинке меряет
        `tests/test_ui_legend.py`.
        """
        for label in (self._layers_caption,):
            label.setStyleSheet(f"color: {self._theme.text_dim};")
        for box in self.source_boxes.values():
            box.setStyleSheet(f"color: {self._theme.text};")

    def source_filter(self) -> SourceFilter:
        """Что включено галочками «Слоёв меток» сейчас."""
        return SourceFilter(
            frozenset(source for source, box in self.source_boxes.items() if box.isChecked()),
            combat=self._combat,
        )

    def _toggled(self, source: TradeSource, *, on: bool) -> None:
        """Галочку нажали: «Счёт» снимает «Робота» и наоборот, остальное — раздать.

        Вместе они показали бы одну сделку робота дважды: она есть и в списке
        счёта у брокера, и в журнале робота (владелец счёта 26.12.2026:
        «одновременно может быть нажат или счёт, или робот»). Обе снятые —
        можно.
        """
        if self._quiet:
            return
        rival = _RIVALS.get(source)
        if on and rival is not None and self.source_boxes[rival].isChecked():
            # Тихо: иначе на полпути ушёл бы лишний `sources_changed`.
            self._quiet = True
            try:
                self.source_boxes[rival].setChecked(False)
            finally:
                self._quiet = False
        self._apply_filter()

    def _apply_filter(self) -> None:
        """Галочки → слои графика, легенда и всем, кто фильтрует строки (`sources_changed`)."""
        shown = self.source_filter()
        for layer in Layer:
            self._surface.set_layer_visible(layer, shown.shows_layer(layer))
        self.legend.set_filter(shown)
        self.sources_changed.emit(shown)

    def set_combat(self, on: bool) -> None:
        """Бой просили — галочки по умолчаниям боя; бой выключили — по умолчаниям вне боя.

        В бою «Прогноз» снят (решение 0070: владелец счёта 13.11.2026 полые
        метки модели не отличал от сделок брокера), «Робот» включён — это сам
        бой, «Счёт» снят: вместе с «Роботом» он не включается. «Симуляции»
        в бою нет — её галочка недоступна. Раскладывается только на **смене**
        состояния боя: включил человек «Прогноз» в бою сам — следующий снимок
        боя его не погасит.
        """
        if on == self._combat:
            return
        self._combat = on
        defaults = SourceFilter.default(combat=on)
        self._quiet = True
        try:
            for source, box in self.source_boxes.items():
                box.setChecked(source in defaults.shown)
        finally:
            self._quiet = False
        self.sim_box.setEnabled(not on)
        self.sim_box.setToolTip(
            SOURCE_HINTS[TradeSource.SIMULATION]
            + ("\n\nСейчас бой: симуляции нет, сделки робота — галочка «Робот»." if on else "")
        )
        self._apply_filter()

    def event(self, event: QEvent) -> bool:
        """Панель переложили в другого родителя — кнопка разворота идёт следом.

        В разделитель главного окна панель попадает **после** сборки
        (`QSplitter.addWidget` перекладывает её к себе), поэтому видимость
        кнопки решается здесь, а не только в конструкторе.
        """
        if event.type() == QEvent.Type.ParentChange and hasattr(self, "wide_button"):
            self.wide_button.setVisible(self._splitter() is not None)
        return super().event(event)

    def _splitter(self) -> QSplitter | None:
        """Разделитель, в котором лежит панель, или `None`."""
        parent = self.parentWidget()
        return parent if isinstance(parent, QSplitter) else None

    def _toggle_wide(self, on: bool) -> None:
        """Развернуть график на всю высоту разделителя — или вернуть как было.

        Соседи по разделителю (журналы) схлопываются до нуля, а не прячутся:
        так их можно вытянуть обратно и мышью за ручку разделителя. Прежние
        размеры запоминаются и возвращаются повторным нажатием.
        """
        splitter = self._splitter()
        if splitter is not None:
            if on:
                self._sizes_before_wide = splitter.sizes()
                sizes = [0] * splitter.count()
                sizes[splitter.indexOf(self)] = sum(self._sizes_before_wide)
                splitter.setSizes(sizes)
            elif self._sizes_before_wide:
                splitter.setSizes(self._sizes_before_wide)
        self.wide_button.setText("Вернуть журналы" if on else "Развернуть график")

    def _expand_by_click(self) -> None:
        """Двойной щелчок левой по графику — то же, что кнопка «Развернуть график»."""
        if self._splitter() is not None:
            self.wide_button.toggle()

    # ------------------------------------------------------------------ сведения о свече

    def show_candle_info(self, info: CandleInfo | None) -> None:
        """Показать сведения о свече под курсором. **Это точка привязки наведения.**

        `None` — курсор ушёл с графика или встал мимо свечи: строка возвращается
        к последней свече ряда и говорит об этом словами (см. `CandleInfoBar`).

        Метод публичный именно для этого: отрисовщик, поймавший наведение,
        собирает `CandleInfo` из свечи под курсором и предыдущей и отдаёт сюда.
        Ни выбора свечи, ни поиска по координатам панель не делает.
        """
        self._hovered = info is not None
        if info is None:
            self._show_tail()
        else:
            self.info_bar.show_candle(info, hovered=True)

    def show_span(self, span: ChartSpan | None) -> None:
        """Показать разбор выделенного участка. **Это точка привязки выделения.**

        `None` — выделение пришлось на поле за пределами ряда: разбирать нечего,
        и окно не открывается. Пустое окно в ответ на промах читалось бы как
        «сделок не было», хотя на том месте нет и оси.
        """
        if span is None:
            self.digest.hide()
            return
        self.digest.show_span(
            SpanFacts(
                span, tuple(self._trades), self._shown_markers(), tuple(self._shades),
                shown=self.source_filter(),
            ),
            QCursor.pos(),
        )

    def _shown_markers(self) -> tuple[Marker, ...]:
        """Метки видимых слоёв — те же, что человек видит на графике.

        Слой, снятый галочкой, в разбор не попадает: разбор объясняет
        нарисованное, а не всё, что известно программе. Метки заявок счёта
        в разбор не идут: каждая заявка уже стоит строкой блока «Сделки
        на бирже», и вторая её запись только удлиняла бы разбор.
        """
        shown = self.source_filter()
        return tuple(
            marker
            for layer in Layer
            if layer is not Layer.ACCOUNT and shown.shows_layer(layer)
            for marker in self._markers[layer]
        )

    def _set_tail(self, info: CandleInfo | None) -> None:
        self._tail = info
        # Свечей нет — показывать и разбирать нечего, кнопки гаснут, а не
        # молчат после нажатия.
        for button in (self.all_button, self.digest_button):
            button.setEnabled(info is not None)
        self._show_tail()

    def _show_tail(self) -> None:
        """Показать последнюю свечу ряда, если курсор не занят разглядыванием."""
        if self._hovered:
            return
        if self._tail is None:
            self.info_bar.clear()
        else:
            self.info_bar.show_candle(self._tail, hovered=False)
