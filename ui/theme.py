"""Цвета окна и графика — одинаково читаемые в светлой и тёмной теме.

Qt 6.5+ подхватывает системную тему сам, но цвета свечей, меток лонга и шорта
и линий уровней он не знает. Здесь это не косметика: если шорт от лонга
не отличается на тёмном фоне, владелец счёта не видит, в какую сторону стоит
позиция. Поэтому каждый цвет задан для обеих тем и проверяется глазом на обеих.

Модуль не знает, чем нарисован график. Он отдаёт числа; рисуют ими и виджеты,
и отрисовщик графика (`ui/chart/`).
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtGui import QColor, QFont, QPalette
from PySide6.QtWidgets import QApplication, QWidget

from ui.models import Layer, LevelKind, MarkerKind, ShadeKind


@dataclass(frozen=True, slots=True)
class Theme:
    """Набор цветов. Все — строками `#rrggbb`, чтобы годиться и Qt, и вебу."""

    dark: bool
    background: str
    grid: str
    text: str
    text_dim: str
    badge_quiet: str     # заливка отметки «СИМУЛЯЦИЯ» — см. `QUIET_BADGE`
    axis: str
    bull: str            # свеча вверх
    bear: str            # свеча вниз
    average: str         # линия скользящей средней
    long: str            # метка входа в лонг
    short: str           # метка входа в шорт
    exit: str            # метка выхода
    reversal: str        # точка переворота — отдельный цвет, это не обычный выход
    plan: str            # слой «прогноз»
    fact: str            # слой «факт»
    unplanned: str       # сделка вне расчёта — DOMAIN.md §8
    waiting: str         # заявка подана, исполнится по открытию следующей свечи
    level_entry: str
    level_take: str
    level_trailing: str
    shade: str
    danger: str          # убыток и отказ **текстом**
    warning: str
    success: str         # прибыль текстом
    alarm: str           # заливка тревожной плашки — см. `DARK_ALARM`

    def marker_color(self, kind: MarkerKind, layer: Layer) -> str:
        """Цвет метки. Слой «прогноз» приглушён, «факт» — основной.

        Различие слоёв держится не только на цвете: форма у них тоже разная
        (`ui/chart/painter_surface.py`). Цвет один — недостаточно для человека,
        который плохо различает оттенки, и недостаточно для чёрно-белой печати
        отчёта.
        """
        if kind is MarkerKind.UNPLANNED:
            return self.unplanned
        if layer is Layer.ACCOUNT:
            # Сделка на счёте у брокера — цветом текста, а не свечей: её
            # отличает форма (`ui/chart/glyphs.py::_draw_account`).
            return self.text
        if kind is MarkerKind.MISSED:
            return self.plan
        if kind is MarkerKind.WAITING:
            return self.waiting
        if layer is Layer.PLAN:
            return self.plan
        return {
            MarkerKind.ENTRY_LONG: self.long,
            MarkerKind.ENTRY_SHORT: self.short,
            MarkerKind.EXIT: self.exit,
            MarkerKind.REVERSAL: self.reversal,
        }.get(kind, self.fact)

    def level_color(self, kind: LevelKind) -> str:
        return {
            LevelKind.ENTRY: self.level_entry,
            LevelKind.TAKE: self.level_take,
            LevelKind.TRAILING: self.level_trailing,
            # Тот же цвет, что у скользящего: это один и тот же тейк до и после
            # порога. Отличие — штрихпунктир (`painter_surface.LEVEL_PEN`).
            LevelKind.ACTIVATION: self.level_trailing,
        }[kind]

    def shade_color(self, kind: ShadeKind) -> str:
        return self.shade if kind is ShadeKind.OUTSIDE_WINDOW else self.warning

    def qcolor(self, value: str, alpha: int = 255) -> QColor:
        color = QColor(value)
        color.setAlpha(alpha)
        return color


#: Зелёный светлой темы: свеча вверх, метка лонга, прибыль. Один цвет
#: на три поля намеренно — число и свеча, которую оно описывает, обязаны
#: быть одного цвета.
#:
#: ⚠️ Значение подобрано по контрасту, а не по вкусу. Прежний `#12876f`
#: давал на белом 4,45:1 при пороге 4,5:1 для обычного текста, а на сером
#: фоне окна (`#efefef`, системная светлая тема) — 3,87:1, и знак роста
#: в строке сведений о свече читался хуже, чем знак падения. Замер
#: 04.09.2026: `#0f7a64` даёт 5,27:1 на белом и 4,58:1 на `#efefef`,
#: то есть проходит порог на обоих фонах, на которых он оказывается.
#: Порог стережёт `tests/test_ui_panel.py`.
LIGHT_GREEN = "#0f7a64"

#: Во сколько раз шрифт окна крупнее системного. Просьба владельца счёта
#: 05.10.2026 (`ROADMAP.md`, Н2): «шрифт увеличить в 1.2 раза — очень плохо
#: видно». Не торговое число, поэтому константа, а не поле настроек.
#:
#: Применяется **один раз**, ко шрифту приложения (`app/main.py::
#: _dress_application`): все виджеты наследуют его сами. Здесь же через него
#: пересчитаны немногие кегли, заданные в окне абсолютным числом, — иначе
#: они остались бы прежними и на фоне выросшего текста стали бы мельче.
FONT_SCALE = 1.2


def scaled(size: float) -> float:
    """Абсолютный кегль окна, пересчитанный на `FONT_SCALE`."""
    return size * FONT_SCALE


def scaled_font(font: QFont) -> QFont:
    """Копия шрифта, крупнее в `FONT_SCALE` раз. Исходный не меняется.

    ⚠️ Системный шрифт бывает задан в точках экрана, а не в пунктах: тогда
    `pointSizeF()` возвращает −1, и умножение дало бы отрицательный кегль.
    Такой шрифт растёт по `pixelSize()`.
    """
    bigger = QFont(font)
    if font.pointSizeF() > 0:
        bigger.setPointSizeF(font.pointSizeF() * FONT_SCALE)
    else:
        bigger.setPixelSize(round(font.pixelSize() * FONT_SCALE))
    return bigger


#: Сколько оставить от края экрана окну, которое просит размер больше
#: экрана: рамка, заголовок и панель задач. Не точный расчёт — запас.
SCREEN_MARGIN = 80


def resize_within_screen(window: QWidget, width: int, height: int) -> None:
    """Задать окну размер, но не больше доступной части его экрана.

    ⚠️ Зачем: с крупным шрифтом окна просят больше места, а у владельца
    счёта бывает экран 1280×800 с панелью задач. Окно, вылезшее за экран,
    прячет нижние кнопки «ОК» и «Применить» — и не скажет об этом.
    """
    screen = window.screen() or QApplication.primaryScreen()
    if screen is not None:
        room = screen.availableGeometry()
        width = min(width, room.width() - SCREEN_MARGIN)
        height = min(height, room.height() - SCREEN_MARGIN)
    window.resize(width, height)


#: Приглушённый текст — пояснения под полями, подписи, описания легенды.
#:
#: ⚠️ Подобран по жалобе владельца счёта 05.10.2026: «очень плохо видно».
#: Прежние `#9aa4b2` (тёмная) и `#6b7280` (светлая) давали 7,1:1 и 4,8:1
#: (на сером фоне окна `#efefef` — 4,2:1, ниже порога 4,5). Светлая
#: `#4b5563` — 7,6:1 на белом и 6,6:1 на `#efefef`. Тёмная с палитры
#: 25.12.2026 (решение 0075 п. 7) — `#d4d1d9`, серый палитры без синевы:
#: 10,2:1 на листе `#252429` и 11,7:1 на фоне графика. Приглушённый серый
#: макета `#b8b5be` (7,6:1) не взят: это ровно тот уровень, на который
#: владелец жаловался. Живой текст — 15,3:1. Порог стережёт
#: `tests/test_ui_font_and_dim.py`.
DARK_TEXT_DIM = "#d4d1d9"
LIGHT_TEXT_DIM = "#4b5563"

#: Заливка отметки «СИМУЛЯЦИЯ» — отдельным полем намеренно. Отметка
#: безопасного режима не должна читаться заметно лучше отметки боевого
#: (`tests/test_ui_window.py`, ТЗ §4.4 З). Тёмная — приглушённая кнопка
#: палитры `#4b4a4f` с белой надписью, 8,8:1 против 6,9:1 у «БОЕВОЙ РЕЖИМ»
#: на `DARK_ALARM`.
QUIET_BADGE_LIGHT = "#6b7280"
QUIET_BADGE_DARK = "#4b4a4f"

#: Тревожная плашка тёмной темы: «Робот остановлен», «БОЕВОЙ РЕЖИМ», отказ
#: токена. Тёмно-красная с белым текстом, 6,9:1. Прежняя лососевая
#: `#ef5350` совпала бы с коралловым акцентом палитры (`#fe817f`), то есть
#: тревога читалась бы как обычная кнопка. Убыток **текстом** — отдельный
#: цвет (`danger`): тёмно-красный на тёмном листе не читается (2,2:1).
DARK_ALARM = "#b3122a"

#: Шапка окна инструмента в тёмной теме — тёмный коралл макета F-003.
#: Владелец счёта 25.12.2026 выбрал её явно, вместо цвета панелей
#: (решение 0075 п. 7). Белый заголовок на ней — 12,6:1.
DARK_TITLE_BAR = "#50272b"

#: Метка «заявка подана» — жёлтый светофора: «ждите», а не «стоп» и не «едем».
#: Свой цвет, а не цвет прогноза: на фиолетовом ⊗ «сигнал пропущен» владелец
#: счёта 12.10.2026 прочёл поданную заявку как неподанную, и одной формы
#: с тем же цветом рядом мало. Контраст метки на фоне графика (замер
#: 12.10.2026): светлая `#8a6100` — 5,5:1 на белом, тёмная `#fff176` —
#: 15:1 на фоне графика. От оранжевого факта отличается и оттенком, и тем,
#: что факт залит, а эта метка полая.
LIGHT_WAITING = "#8a6100"
DARK_WAITING = "#fff176"

LIGHT = Theme(
    dark=False,
    background="#ffffff",
    grid="#e6e8ec",
    text="#1b1f24",
    text_dim=LIGHT_TEXT_DIM,
    badge_quiet=QUIET_BADGE_LIGHT,
    axis="#c2c8d0",
    bull=LIGHT_GREEN,
    bear="#c62828",
    average="#1565c0",
    long=LIGHT_GREEN,
    short="#c62828",
    exit="#455a64",
    reversal="#8e24aa",
    plan="#5e5ce6",
    fact="#ef6c00",
    unplanned="#d50000",
    waiting=LIGHT_WAITING,
    level_entry="#455a64",
    level_take="#2e7d32",
    level_trailing="#00838f",
    shade="#9aa4b2",
    danger="#c62828",
    warning="#b26a00",
    success=LIGHT_GREEN,
    alarm="#c62828",
)

#: Тёмная тема — палитра со скриншотов владельца счёта (решение 0075 п. 7).
#: Палитра меняет **оформление**; смысловые цвета остаются зелёными
#: и красными, а красный разведён с коралловым акцентом окна: свеча вниз
#: `#f2364a` (4,5:1 к фону графика), убыток текстом `#ff4f60` (4,8:1
#: к листу), прибыль текстом `#3ccf9a` (7,8:1). Свеча вверх — прежняя.
DARK = Theme(
    dark=True,
    background="#19181d",
    grid="#2a292f",
    text="#fffeff",
    text_dim=DARK_TEXT_DIM,
    badge_quiet=QUIET_BADGE_DARK,
    axis="#3b3a40",
    bull="#26a69a",
    bear="#f2364a",
    average="#64b5f6",
    long="#26a69a",
    short="#f2364a",
    exit="#b0bec5",
    reversal="#ce93d8",
    plan="#9d8cff",
    fact="#ffb74d",
    unplanned="#ff5252",
    waiting=DARK_WAITING,
    level_entry="#b0bec5",
    level_take="#66bb6a",
    level_trailing="#4dd0e1",
    shade="#6a6970",
    danger="#ff4f60",
    warning="#ffb74d",
    success="#3ccf9a",
    alarm=DARK_ALARM,
)


def _relative_luminance(color: QColor) -> float:
    """Относительная яркость по WCAG 2.1 — с гамма-коррекцией, а не «на глаз».

    Упрощённая формула без линеаризации (та, что в `is_dark`) для выбора темы
    годится: там вопрос «светлее или темнее половины». Для контраста надписи
    не годится — она ошибается как раз на насыщенных оранжевых и красных,
    то есть ровно на цветах предупреждений.
    """
    def channel(value: float) -> float:
        return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4

    return (
        0.2126 * channel(color.redF())
        + 0.7152 * channel(color.greenF())
        + 0.0722 * channel(color.blueF())
    )


def contrast(first: str, second: str) -> float:
    """Отношение контраста двух цветов по WCAG. 1,0 — неразличимы, 21,0 — предел."""
    light, dark = sorted(
        (_relative_luminance(QColor(first)), _relative_luminance(QColor(second))),
        reverse=True,
    )
    return (light + 0.05) / (dark + 0.05)


#: Тёмный цвет надписи на светлой плашке. Не чистый чёрный: на насыщенном
#: оранжевом он выглядит дырой, а выигрыш по контрасту — доли единицы.
INK = "#101418"


def text_on(background: str) -> str:
    """Цвет надписи, читаемой на этой заливке: белый или почти чёрный.

    ⚠️ Не косметика, а видимость предупреждения. Плашки рисовались белым
    по цвету заливки безусловно, и в тёмной теме `warning` — это `#ffb74d`,
    светлый оранжевый: белым по нему контраст около 1,7:1. «Токен брокера
    истекает через 6 дн.» становилось нечитаемым — то есть предупреждения
    не было вовсе, хотя код его показывал.

    Выбор не по порогу яркости, а сравнением двух контрастов: порог
    промахивается на цветах у середины шкалы, а сравнение — нет.

    ⚠️ Негодная строка цвета даёт **тёмную** надпись, а не белую. Qt на такой
    строке возвращает `QColor` с нулями, то есть «чёрный», и сравнение
    контрастов честно выбрало бы белый. Но заливка при этом не применится
    вовсе: Qt молча выбрасывает негодное правило таблицы стилей, и фон
    останется системным — в светлой теме светлым. Белая надпись на нём
    исчезает совсем, тёмная читается и там, и на чёрном.
    """
    color = QColor(background)
    if not color.isValid():
        return INK
    return max(("#ffffff", INK), key=lambda ink: contrast(ink, background))


def is_dark(palette: QPalette | None = None) -> bool:
    """Тёмная ли сейчас тема. Считается по яркости фона окна, а не по названию.

    Названия тем в Linux не стандартизованы («Adwaita-dark», «Breeze Dark»,
    «Yaru-dark», собственные сборки), и разбор строки промахивается. Яркость фона
    даёт ответ при любой теме, включая заданную пользователем вручную.
    """
    if palette is None:
        app = QApplication.instance()
        if app is None:
            return False
        palette = app.palette()
    color = palette.color(QPalette.ColorRole.Window)
    # Коэффициенты — стандартная светлота по Rec. 709.
    luma = 0.2126 * color.redF() + 0.7152 * color.greenF() + 0.0722 * color.blueF()
    return luma < 0.5


def current(palette: QPalette | None = None) -> Theme:
    """Тема под текущую системную. Вызывается при старте и при смене темы на ходу."""
    return DARK if is_dark(palette) else LIGHT


def blend(first: QColor, second: QColor, share: float) -> QColor:
    """Цвет между двумя: `share` второго, остальное — первого. Без прозрачности."""
    keep = 1.0 - share
    return QColor.fromRgbF(
        first.redF() * keep + second.redF() * share,
        first.greenF() * keep + second.greenF() * share,
        first.blueF() * keep + second.blueF() * share,
    )


#: Доли, на которые оттенки оформления отходят от фона окна к тексту
#: или к акценту. Числа, а не цвета: палитра меняется (решение 0075 п. 7),
#: а соотношения остаются — поднятая плашка светлее листа в тёмной теме
#: и темнее в светлой сама собой.
RAISED_SHARE = 0.12
HOVER_SHARE = 0.06
EDGE_SHARE = 0.30
DIM_SHARE = 0.72
ACCENT_SOFT_SHARE = 0.28


@dataclass(frozen=True, slots=True)
class Shades:
    """Оттенки оформления, выведенные из палитры окна, а не заданные числом.

    Для своих рисованных виджетов — циферблата и месяца календаря
    (`ui/time_dial.py`, `ui/calendar_dialog.py`). Акцент — роль `Highlight`:
    новая палитра (решение 0075 п. 7) приедет установкой палитры
    приложения, и эти виджеты подхватят её без единой правки.
    """

    sheet: QColor        # лист окна
    raised: QColor       # плашка, циферблат, кольцо дня
    hover: QColor        # день под мышью
    edge: QColor         # рамка «сегодня»
    text: QColor
    dim: QColor          # приглушённый текст, дуга планового времени
    faint: QColor        # «не торгуем», подписи
    accent: QColor       # выбранное, дополнительное время
    on_accent: QColor    # надпись на акценте
    accent_soft: QColor  # выбранная плашка, метка «по рабочим дням»


def shades(palette: QPalette) -> Shades:
    """Оттенки под эту палитру. Зовётся при каждой отрисовке — смена темы на ходу."""
    sheet = palette.color(QPalette.ColorRole.Window)
    text = palette.color(QPalette.ColorRole.WindowText)
    accent = palette.color(QPalette.ColorRole.Highlight)
    # Текст-подсказка бывает полупрозрачным (системная светлая палитра):
    # он накладывается на лист здесь же, чтобы рисовать сплошным цветом.
    placeholder = palette.color(QPalette.ColorRole.PlaceholderText)
    faint = blend(sheet, placeholder, placeholder.alphaF())
    return Shades(
        sheet=sheet,
        raised=blend(sheet, text, RAISED_SHARE),
        hover=blend(sheet, text, HOVER_SHARE),
        edge=blend(sheet, text, EDGE_SHARE),
        text=text,
        dim=blend(sheet, text, DIM_SHARE),
        faint=faint,
        accent=accent,
        on_accent=palette.color(QPalette.ColorRole.HighlightedText),
        accent_soft=blend(sheet, accent, ACCENT_SOFT_SHARE),
    )
