from __future__ import annotations

import re
from contextlib import suppress
from datetime import datetime
from html import escape
from typing import TYPE_CHECKING

from one_dragon.utils.log_utils import log
from one_dragon_qt.services.app_setting.app_setting_provider import GroupIdMixin
from one_dragon_qt.utils.config_utils import get_prop_adapter
from one_dragon_qt.widgets.base_interface import BaseInterface
from one_dragon_qt.widgets.fast_scroll_area import FastScrollArea
from one_dragon_qt.widgets.setting_card.setting_card_base import SettingCardBase
from PySide6.QtCore import QEvent, QSignalBlocker, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QDesktopServices,
    QHideEvent,
    QKeyEvent,
    QMouseEvent,
    QResizeEvent,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    FluentIcon,
    FluentIconBase,
    HyperlinkButton,
    IconWidget,
    ImageLabel,
    InfoBar,
    InfoBarIcon,
    InfoBarPosition,
    LineEdit,
    MessageBox,
    MessageBoxBase,
    PopUpAniStackedWidget,
    PushButton,
    RadioButton,
    ScrollArea,
    SegmentedWidget,
    SimpleCardWidget,
    SmoothScrollBar,
    StrongBodyLabel,
    SubtitleLabel,
    TransparentPushButton,
)
from qfluentwidgets.components.settings.expand_setting_card import GroupSeparator

from .. import time_limit, usage
from ..config import (
    STRATEGY_DEFAULTS,
    BagelCleanStep,
    BagelDifficulty,
    BagelMode,
    BagelSellMode,
    EmptySaleScopeError,
    scope_groups,
    sell_items_from_steps,
)
from ..const import APP_ID
from ..defs import (
    CLEAN_MODE_CUSTOM,
    CLEAN_QUALITIES,
    CLEAN_TYPE_NOTES,
    CLEAN_TYPES,
    CRAFT_DISK_TRIGGER_COUNT,
    DEFAULT_CLEAN_STEPS,
    DEFAULT_LOW_PRIORITY_ITEMS,
    DEFAULT_MAX_RUN_HOURS,
    DEFAULT_SELL_ITEMS,
    DEFAULT_SELL_MODE,
    DIFFICULTY_HARD,
    DIFFICULTY_HAZARD,
    DIFFICULTY_NORMAL,
    DIFFICULTY_RECOMMENDED_VALUES,
    KEYCARD_BUY_LIMIT_MAX,
    KEYCARD_DIFFICULTY,
    KEYCARD_KEEP_TYPES,
    KEYCARD_TOPUP,
    LOW_PRIORITY_BLUEPRINT,
    LOW_PRIORITY_TYPES,
    MAP_BLACKWATER,
    MAP_JANUS,
    MAP_OUTSKIRTS,
    MAP_RALLY,
    MAPS,
    MAX_RUN_HOURS,
    MIN_RUN_HOURS,
    MODE_DIFFICULTIES,
    MODE_KEYCARD,
    MODE_RALLY,
    MODE_RUN,
    PLUGIN_DIR,
    RALLY_ACTION_KEYCARD,
    RALLY_ACTION_RUN,
    RALLY_DIFFICULTY,
    SELECT_PAGE_MAPS,
    SELL_MODE_SAFE,
    SELL_MODE_WAREHOUSE,
    SELL_MODES,
    SELL_TYPES,
    STOP_MODE_CLOCK,
    STOP_MODE_DURATION,
    STOP_MODE_OFF,
)
from ..radar.setting_section import RadarQuickToggle, RadarSettingSection
from ..red_valuables import RedValuable, load_red_valuables, normalize_red_name
from ..route.route_store import BagelRouteConfigError, BagelRouteStore
from .setting_widgets import (
    WARN_TEXT_COLORS,
    AdvancedBackButton,
    AdvancedSection,
    AutoSaleSwitch,
    CardsOutSelector,
    ChoiceSegment,
    CountSpinBox,
    HoursSpinBox,
    MinuteSpinBox,
    ModeChoiceCard,
    NavigationEntryCard,
    QualityHintLabel,
    QualityLadder,
    RallyMapMatrix,
    RoomCheckList,
    SchemeSelector,
    SettingSwitch,
    StatePill,
    ladder_flow,
    tag_row,
)

if TYPE_CHECKING:
    from zzz_od.context.zzz_context import ZContext

    from ..config import BagelConfig
    from ..route.route_model import BagelKeycardRoom
    from .route_web_editor import BagelRouteEditor


def _quality_text(qualities: tuple[str, ...]) -> str:
    """选中品质的说明：从 C 起连续时写「X 及以下」或「全部」，否则逐个列出。"""
    if qualities == CLEAN_QUALITIES:
        return '全部'
    if len(qualities) > 1 and qualities == CLEAN_QUALITIES[:len(qualities)]:
        return f'{qualities[-1]} 及以下'
    return '、'.join(qualities)


def _sale_text(qualities: tuple[str, ...]) -> str:
    """出售品质行右侧的说明。"""
    if not qualities:
        return '不卖'
    return '全部卖' if qualities == CLEAN_QUALITIES else f'卖 {_quality_text(qualities)}'


def _toggled(qualities: tuple[str, ...], quality: str) -> tuple[str, ...]:
    """选中或取消一个品质，结果按 C B A S Z 排序。"""
    chosen = set(qualities) ^ {quality}
    return tuple(name for name in CLEAN_QUALITIES if name in chosen)


NON_HAZARD_ROUTE_HINT: str = '雅努斯幻境打困难和常规要换路线。在路线编辑器里只开「录像店-非高危」和「白鸽工地站-非高危」。'
"""雅努斯幻境非高危换路线提醒：弹窗和启动检查共用。其他地图没有非高危默认路线，不提醒。"""


_BOLD_PATTERN = re.compile(r'\*\*(.+?)\*\*')


def _linked(body: str) -> str:
    """转义弹窗正文，把 `**…**` 渲染为粗体，并把反馈入口网址做成可点击的链接。"""
    url = usage.ISSUES_URL
    html = _BOLD_PATTERN.sub(r'<b>\1</b>', escape(body))
    return html.replace(url, f'<a href="{url}">{url}</a>')


def _confirm_feedback(parent: QWidget) -> None:
    """设置页和使用说明共用确认弹窗，确认后才交给系统浏览器。"""
    dialog = MessageBox('反馈与建议', _linked(usage.FEEDBACK_CONFIRM_HINT), parent)
    dialog.yesButton.setText('前往 GitHub')
    dialog.cancelButton.setText('取消')
    accepted = dialog.exec()
    dialog.deleteLater()
    if accepted:
        QDesktopServices.openUrl(QUrl(usage.ISSUES_URL))


_WATCH_FILTER_ALL: str = 'all'
_WATCH_FILTER_GENERAL: str = '通用'
_WATCH_MAP_FILTERS: tuple[tuple[str, str], ...] = (
    (_WATCH_FILTER_ALL, '全部'),
    ('城郊幻境', '城郊幻境'),
    ('雅努斯幻境', '雅努斯幻境'),
    ('黑水基地', '黑水基地'),
    ('拉力', '拉力'),
    (_WATCH_FILTER_GENERAL, _WATCH_FILTER_GENERAL),
)


def _format_valuable_value(value: int) -> str:
    """格式化贵重物品价位：整万显示如 300万，非整万按千分位显示如 666,666。"""
    if value % 10000 == 0:
        return f'{value // 10000}万'
    return f'{value:,}'


def _valuable_map_label(map_name: str) -> str:
    """返回弹窗展示用的地图标签；跨图通用显示为「通用」。"""
    return map_name or _WATCH_FILTER_GENERAL


class _WatchItemRow(QWidget):
    """关注物品弹窗中的单项行：左侧勾选框与名称，右侧简明地图标签，悬停显示完整信息。"""

    def __init__(self, item: RedValuable, checked: bool, parent: QWidget) -> None:
        super().__init__(parent)
        self.item: RedValuable = item
        self.map_label: str = _valuable_map_label(item.map)
        self.value_label: str = _format_valuable_value(item.value)
        self.meta_text: str = f'· {self.map_label}'
        self.tooltip_text: str = f'{item.name}\n价值：{item.value:,}\n地图：{self.map_label}'
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 2, 4, 2)
        layout.setSpacing(8)
        self.box: CheckBox = CheckBox(item.name, self)
        self.box.setChecked(checked)
        self.meta: CaptionLabel = CaptionLabel(self.meta_text, self)
        self.meta.setTextColor(QColor(0, 0, 0, 150), QColor(255, 255, 255, 150))
        self.meta.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.box, 1)
        layout.addWidget(self.meta, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        for widget in (self, self.box, self.meta):
            widget.setToolTip(self.tooltip_text)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        """点击右侧地图标签时一并切换勾选状态。"""
        if event.button() == Qt.MouseButton.LeftButton and not self.box.geometry().contains(event.position().toPoint()):
            self.box.toggle()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class _WatchValueGroup(QWidget):
    """关注物品弹窗中的同价值分组：上方一行轻量标题，下方按多列网格排列组内物品。"""

    def __init__(self, value: int, columns: int, parent: QWidget) -> None:
        super().__init__(parent)
        self.value: int = value
        self.visible_count: int = 0
        self.items: list[RedValuable] = []
        self.rows: dict[str, _WatchItemRow] = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.title = CaptionLabel(self)
        self.title.setTextColor(QColor(0, 0, 0, 140), QColor(255, 255, 255, 140))
        layout.addWidget(self.title)
        self.grid = QGridLayout()
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setHorizontalSpacing(8)
        self.grid.setVerticalSpacing(2)
        self.grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        for col in range(columns):
            self.grid.setColumnStretch(col, 1)
        layout.addLayout(self.grid)

    def set_visible_count(self, count: int) -> None:
        """更新标题中的当前可见件数，并在空组时自动隐藏。"""
        self.visible_count = count
        self.title.setText(f'{_format_valuable_value(self.value)}（{count}）')
        self.setVisible(count > 0)


class _WatchDialog(MessageBoxBase):
    """按相同价值严格分组展示红色贵重物品，支持地图筛选与搜索叠加过滤，隐藏已选项完整保留。"""

    def __init__(self, parent: QWidget, names: list[str]) -> None:
        """按静态数据表顺序构建弹窗，兼容亮暗主题与窄窗排版。"""
        super().__init__(parent)
        width = min(820, max(420, parent.width() - 64))
        self.widget.setFixedWidth(width)
        self._columns = 2 if width >= 720 else 1

        self.title_label = SubtitleLabel('关注列表', self)
        self.viewLayout.addWidget(self.title_label)

        self._map_filter_key: str = _WATCH_FILTER_ALL
        self.map_filter: SegmentedWidget = SegmentedWidget(self)
        self.map_filter.setAccessibleName('按地图筛选关注物品')
        for key, label in _WATCH_MAP_FILTERS:
            self.map_filter.addItem(key, label)
        self.map_filter.setCurrentItem(_WATCH_FILTER_ALL)
        self.map_filter.currentItemChanged.connect(self._on_map_filter_changed)
        self.viewLayout.addWidget(self.map_filter)

        tools = QHBoxLayout()
        self.search = LineEdit(self)
        self.search.setPlaceholderText('搜索物品名称或地图')
        self.search.setClearButtonEnabled(True)
        tools.addWidget(self.search, 1)
        self.select_visible_button = PushButton('全选', self)
        self.select_visible_button.setToolTip('勾选当前筛选显示的全部物品')
        self.select_visible_button.clicked.connect(lambda _checked=False: self._select_visible(True))
        tools.addWidget(self.select_visible_button)
        self.clear_visible_button = PushButton('清空', self)
        self.clear_visible_button.setToolTip('取消当前筛选显示的已选物品，保留隐藏已选项')
        self.clear_visible_button.clicked.connect(lambda _checked=False: self._select_visible(False))
        tools.addWidget(self.clear_visible_button)
        self.viewLayout.addLayout(tools)

        self.scroll = ScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setFixedHeight(max(160, min(460, parent.height() - 300)))
        body = QWidget(self.scroll)
        self.body_layout = QVBoxLayout(body)
        self.body_layout.setContentsMargins(0, 4, 14, 4)
        self.body_layout.setSpacing(10)
        self.body_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        chosen = set(names)
        self.items: tuple[RedValuable, ...] = load_red_valuables()
        self._total_names: int = len(self.items)
        self.boxes: dict[str, CheckBox] = {}
        self._rows: dict[str, _WatchItemRow] = {}
        self._search_keys: dict[str, tuple[str, str]] = {}
        self._visible_names: list[str] = []
        self.groups: dict[int, _WatchValueGroup] = {}
        self._value_order: list[int] = sorted({item.value for item in self.items}, reverse=True)
        for value in self._value_order:
            group = _WatchValueGroup(value, self._columns, body)
            self.groups[value] = group
            self.body_layout.addWidget(group)
        for item in self.items:
            group = self.groups[item.value]
            row = _WatchItemRow(item, item.name in chosen, group)
            row.box.toggled.connect(self._update_count)
            group.items.append(item)
            group.rows[item.name] = row
            self.boxes[item.name] = row.box
            self._rows[item.name] = row
            self._search_keys[item.name] = (
                normalize_red_name(item.name),
                normalize_red_name(row.map_label),
            )
        self.empty = CaptionLabel('没有匹配的物品', body)
        self.body_layout.addWidget(self.empty)
        self.scroll.setWidget(body)
        self.scroll.enableTransparentBackground()
        self.viewLayout.addWidget(self.scroll)

        self.count = CaptionLabel(self)
        self.viewLayout.addWidget(self.count)

        self.yesButton.setText('保存')
        self.cancelButton.setText('取消')
        self.search.textChanged.connect(self._filter)
        self._filter('')

    def selected(self) -> list[str]:
        """按静态表顺序返回全部已勾选物品纯名称（含筛选隐藏项）。"""
        return [item.name for item in self.items if self.boxes[item.name].isChecked()]

    def selected_names(self) -> list[str]:
        """兼容旧调用方，返回全部已勾选物品纯名称。"""
        return self.selected()

    def set_map_filter(self, key: str) -> None:
        """切换当前地图筛选并刷新列表。"""
        if key not in {k for k, _ in _WATCH_MAP_FILTERS}:
            raise ValueError(f'未知地图筛选项：{key}')
        if self.map_filter.currentRouteKey() != key:
            self.map_filter.setCurrentItem(key)
        else:
            self._on_map_filter_changed(key)

    def _on_map_filter_changed(self, key: str) -> None:
        self._map_filter_key = key
        self._filter(self.search.text())

    def _matches_map(self, item: RedValuable) -> bool:
        if self._map_filter_key == _WATCH_FILTER_ALL:
            return True
        if self._map_filter_key == _WATCH_FILTER_GENERAL:
            return item.map == ''
        return item.map == self._map_filter_key

    def _update_count(self) -> None:
        total_selected = len(self.selected())
        visible_count = len(self._visible_names)
        if visible_count < self._total_names:
            self.count.setText(f'已关注 {total_selected} / {self._total_names}（当前显示 {visible_count} 项）')
        else:
            self.count.setText(f'已关注 {total_selected} / {self._total_names}')

    def _select_visible(self, checked: bool) -> None:
        """仅对当前筛选可见项全选或清空，保留隐藏已选项。"""
        for name in self._visible_names:
            box = self.boxes[name]
            with QSignalBlocker(box):
                box.setChecked(checked)
        self._update_count()

    def _filter(self, query: str) -> None:
        """叠加地图筛选与搜索词过滤（支持按物品名或地图名匹配，空格分隔多词同时满足），空组自动隐藏。"""
        terms = [key for term in query.split() if (key := normalize_red_name(term))]
        visible_names: list[str] = []
        for value in self._value_order:
            group = self.groups[value]
            while group.grid.count():
                widget = group.grid.takeAt(0).widget()
                if widget is not None:
                    widget.hide()
            group_visible = 0
            for item in group.items:
                row = group.rows[item.name]
                name_key, map_key = self._search_keys[item.name]
                matched = self._matches_map(item) and all(
                    term in name_key or term in map_key for term in terms
                )
                if matched:
                    group.grid.addWidget(
                        row,
                        group_visible // self._columns,
                        group_visible % self._columns,
                    )
                    row.show()
                    row.box.show()
                    visible_names.append(item.name)
                    group_visible += 1
                else:
                    row.hide()
                    row.box.hide()
            group.set_visible_count(group_visible)
        self._visible_names = visible_names
        self.empty.setVisible(not visible_names)
        self.scroll.verticalScrollBar().setValue(0)
        self._update_count()


class _UsageDialog(MessageBoxBase):
    """按主题折叠的使用说明，不增加启动或保存操作。"""

    def __init__(self, parent: QWidget) -> None:
        """先显示启动检查，其他规则按需展开。"""
        super().__init__(parent)
        self.widget.setFixedWidth(680)
        self.viewLayout.addWidget(SubtitleLabel('使用说明', self))
        intro = BodyLabel(f'先完成「开始前」的 {len(usage.HELP_SECTIONS[0][1])} 项准备，其他各节按需展开。', self)
        intro.setWordWrap(True)
        self.viewLayout.addWidget(intro)
        terms = CaptionLabel(
            '入箱：将物品装入局内安全箱。\n入仓：将携带物存入贝果仓库。', self
        )
        terms.setWordWrap(True)
        self.viewLayout.addWidget(terms)
        scroll = ScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFixedHeight(max(240, min(460, parent.height() - 220)))
        contents = QWidget(scroll)
        column = QVBoxLayout(contents)
        column.setContentsMargins(0, 0, 8, 0)
        column.setSpacing(10)
        for index, (title, entries) in enumerate(usage.HELP_SECTIONS):
            card = SimpleCardWidget(contents)
            layout = QVBoxLayout(card)
            layout.setContentsMargins(12, 10, 12, 12)
            heading = TransparentPushButton(FluentIcon.ARROW_DOWN, title, card)
            heading.setCheckable(True)
            heading.setChecked(index == 0)
            list_tag = 'ol' if index == 0 else 'ul'
            items = ''.join(
                f'<li style="margin-bottom: 8px;"><b>{escape(label)}</b>：{_linked(body)}</li>'
                for label, body in entries
            )
            text = BodyLabel(
                f'<{list_tag} style="margin-top: 0; margin-bottom: 0;">{items}</{list_tag}>',
                card,
            )
            text.setTextFormat(Qt.TextFormat.RichText)
            text.linkActivated.connect(lambda _url: _confirm_feedback(self))
            text.setWordWrap(True)
            text.setVisible(index == 0)
            heading.toggled.connect(text.setVisible)
            layout.addWidget(heading, 0, Qt.AlignmentFlag.AlignLeft)
            layout.addWidget(text)
            column.addWidget(card)
        column.addStretch(1)
        scroll.setWidget(contents)
        # 滚动区及内容容器透出弹窗底色，避免 Qt 默认浅色背景覆盖黑夜主题。
        scroll.enableTransparentBackground()
        self.viewLayout.addWidget(scroll)
        self.yesButton.setText('关闭')
        self.hideCancelButton()


class NonHazardNoticeDialog(MessageBoxBase):
    """非高危难度路线切换提示弹窗，倒计时结束后才能确认。"""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.widget.setFixedWidth(520)
        self.viewLayout.addWidget(SubtitleLabel('困难和常规要换路线', self))
        content = BodyLabel(
            NON_HAZARD_ROUTE_HINT,
            self,
        )
        content.setWordWrap(True)
        self.viewLayout.addWidget(content)
        self.hideCancelButton()
        self.setClosableOnMaskClicked(False)
        self.remaining_seconds: int = 3
        self.yesButton.setEnabled(False)
        self.yesButton.setText(f'确定 ({self.remaining_seconds}s)')

        self.timer: QTimer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self._on_tick)
        self.timer.start()

    def _on_tick(self) -> None:
        self.remaining_seconds -= 1
        if self.remaining_seconds > 0:
            self.yesButton.setText(f'确定 ({self.remaining_seconds}s)')
        else:
            self.timer.stop()
            self.yesButton.setEnabled(True)
            self.yesButton.setText('确定')

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if self.remaining_seconds > 0 and event.key() == Qt.Key.Key_Escape:
            event.ignore()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.remaining_seconds > 0:
            event.ignore()
            return
        self.timer.stop()
        super().closeEvent(event)


_CHECK_STYLES: dict[str, tuple[InfoBarIcon, str, str]] = {
    'ok': (InfoBarIcon.SUCCESS, '#0f7b3f', '#8fd6a8'),
    'error': (InfoBarIcon.ERROR, '#a4262c', '#f0b6bb'),
    'warn': (InfoBarIcon.WARNING, '#805000', '#e9c986'),
}
"""启动检查各级别的图标与文字颜色（亮色、暗色）。"""

_PICKUP_KEYS: tuple[str, ...] = ('blueprint_priority', 'low_priority_mode', 'skip_low_yield')
_SALE_KEYS: tuple[str, ...] = ('sell_mode', 'sell_interval', 'clean_mode', 'auto_craft_disk')
_STOP_KEYS: tuple[str, ...] = ('max_consecutive_failures',)
"""高级设置里各分组对照 ``STRATEGY_DEFAULTS`` 判断「已修改」的配置键。"""
_ADVANCED_KEYS: tuple[str, ...] = (*_PICKUP_KEYS, *_SALE_KEYS, *_STOP_KEYS)
"""「高级设置」入口和二级页面统计的配置键：三组合计。"""
_TRACKED_KEYS: tuple[str, ...] = ('auto_clean_warehouse', 'read_red_names', *_ADVANCED_KEYS)
"""页头「已修改 N 项」统计的配置键：高级设置三组和主页面的运行开关。"""
_KEY_NAMES: dict[str, str] = {
    'auto_clean_warehouse': '自动出售',
    'read_red_names': '出红记录与提醒',
    'blueprint_priority': '蓝图优先',
    'low_priority_mode': '低优先级物品',
    'skip_low_yield': '低出货跳过',
    'sell_mode': '出售方式',
    'sell_interval': '出售间隔',
    'clean_mode': '出售范围',
    'auto_craft_disk': '自动管理迷宫存盘',
    'max_consecutive_failures': '连续失败上限',
}
"""恢复默认确认框里各配置键的显示名。"""


class _StartCheckCard(SimpleCardWidget):
    """启动检查：路线、房间和出售方案的就绪情况集中成几行。只是提示，启动检查仍按原规则拦截。"""

    def __init__(self, parent: QWidget) -> None:
        """空卡片，内容由 ``set_items`` 填。"""
        super().__init__(parent)
        self._layout: QVBoxLayout = QVBoxLayout(self)
        self._layout.setContentsMargins(16, 10, 16, 10)
        self._layout.setSpacing(6)
        self._rows: list[QWidget] = []

    def set_items(self, items: list[tuple[str, str]]) -> None:
        """按 (级别, 文字) 重建各行；级别取 ``_CHECK_STYLES`` 的键。没有内容时隐藏整张卡片。"""
        for row in self._rows:
            row.hide()
            row.deleteLater()
        self._rows = []
        for level, text in items:
            icon, light, dark = _CHECK_STYLES[level]
            row = QWidget(self)
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 0, 0, 0)
            line.setSpacing(8)
            icon_widget = IconWidget(icon, row)
            icon_widget.setFixedSize(16, 16)
            line.addWidget(icon_widget, 0, Qt.AlignmentFlag.AlignTop)
            label = BodyLabel(text, row)
            label.setWordWrap(True)
            label.setTextColor(light, dark)
            line.addWidget(label, 1)
            self._layout.addWidget(row)
            self._rows.append(row)
        self.setVisible(bool(items))


def _group_title(title: str, hint: str | None, parent: QWidget) -> QWidget:
    """分组小标题，可带一句灰字说明。"""
    widget = QWidget(parent)
    row = QHBoxLayout(widget)
    row.setContentsMargins(2, 14, 0, 4)
    row.setSpacing(8)
    row.addWidget(StrongBodyLabel(title, widget))
    if hint:
        row.addWidget(CaptionLabel(hint, widget))
    row.addStretch(1)
    return widget


_ROW_INDENT: int = 32
"""子行相对父行的缩进：行图标对齐父行标题文字。"""
_ROW_TEXT_LEFT: int = 48
"""行卡标题文字的左边距：左边距 16、图标 16、间距 16。"""


def _row_card(
    icon: FluentIconBase, title: str, content: str, parent: QWidget, widgets: list[QWidget], indent: int = 0,
) -> SettingCardBase:
    """一行设置：左侧图标、标题和说明，右侧依次放 ``widgets``。``indent`` 为额外左缩进。"""
    card = SettingCardBase(icon=icon, title=title, content=content, parent=parent)
    card.setFixedHeight(64)
    if indent:
        margins = card.hBoxLayout.contentsMargins()
        margins.setLeft(margins.left() + indent)
        card.hBoxLayout.setContentsMargins(margins)
    for widget in widgets:
        card.hBoxLayout.addWidget(widget, 0, Qt.AlignmentFlag.AlignRight)
        card.hBoxLayout.addSpacing(8)
    card.hBoxLayout.addSpacing(8)
    return card


def _panel_card(
    icon: FluentIconBase,
    title: str,
    content: str,
    parent: QWidget,
    widgets: list[QWidget],
    body_widgets: list[QWidget],
) -> tuple[SimpleCardWidget, SettingCardBase]:
    """带展开详情区的组合卡片：上方为设置行，分隔线下直接展示详情内容。"""
    card = SimpleCardWidget(parent)
    card.setBorderRadius(6)
    layout = QVBoxLayout(card)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)
    header = _row_card(icon, title, content, card, widgets)
    header.paintEvent = lambda _event: None
    layout.addWidget(header)
    layout.addWidget(GroupSeparator(card))
    for body in body_widgets:
        body.setParent(card)
        layout.addWidget(body)
    return card, header


class _GroupBody(QWidget):
    """卡片里的自由内容区。

    内容里有自动换行的文字或流式布局时，默认 ``sizeHint`` 按较窄宽度估算，会多留空白。
    这里改按当前宽度计算高度。
    """

    def sizeHint(self) -> QSize:
        """按当前宽度给出布局实际需要的高度。"""
        hint = super().sizeHint()
        layout = self.layout()
        if layout is not None and layout.hasHeightForWidth() and self.width() > 0:
            hint.setHeight(layout.totalHeightForWidth(self.width()))
        return hint

    def resizeEvent(self, event: QResizeEvent) -> None:
        """宽度变了，换行和流式布局的高度也会变；让父布局丢掉缓存的 ``sizeHint`` 重新算。"""
        super().resizeEvent(event)
        if event.oldSize().width() != event.size().width():
            self.updateGeometry()


def _group_body(parent: QWidget, left: int = _ROW_TEXT_LEFT) -> tuple[QWidget, QVBoxLayout]:
    """卡片里的自由内容区；默认左边距与行卡标题文字对齐。"""
    body = _GroupBody(parent)
    layout = QVBoxLayout(body)
    layout.setContentsMargins(left, 14, 20, 16)
    layout.setSpacing(12)
    return body, layout


def _default_item_scope(
    parent: QWidget, items: dict[str, tuple[str, ...]],
) -> tuple[QWidget, QVBoxLayout]:
    """低优先级和仅卖本局共用两行标签。仅合并品质相同的物品，避免显示未选中的组合。"""
    body, column = _group_body(parent)
    column.setSpacing(10)
    groups: dict[tuple[str, ...], list[str]] = {}
    for name, qualities in items.items():
        groups.setdefault(qualities, []).append(name)
    for qualities, names in groups.items():
        for title, values in (('物品', tuple(names)), ('品质', qualities)):
            row = QHBoxLayout()
            row.setSpacing(6)
            label = CaptionLabel(title, body)
            label.setTextColor('#616161', '#dddddd')
            label.setFixedWidth(36)
            row.addWidget(label)
            row.addWidget(tag_row(values, body), 1)
            column.addLayout(row)
    return body, column


def _make_scroll_pane(content: QWidget, parent: QWidget) -> tuple[QWidget, FastScrollArea]:
    """一级页签内的独立垂直滚动容器，复用主设置页边距与透明底色。"""
    pane = QWidget(parent)
    pane.setObjectName('bagelTabPane')
    pane.setStyleSheet('QWidget#bagelTabPane { background-color: transparent; }')
    layout = QVBoxLayout(pane)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)
    scroll_area = FastScrollArea(orient=Qt.Orientation.Vertical, parent=pane)
    scroll_area.setViewportMargins(11, 0, 11, 0)
    layout.addWidget(scroll_area, stretch=1)
    wrapper = QWidget()
    wrapper.setObjectName('bagelScrollWrapper')
    wrapper.setStyleSheet('QWidget#bagelScrollWrapper { background-color: transparent; }')
    wrapper_layout = QVBoxLayout(wrapper)
    wrapper_layout.setContentsMargins(0, 0, 0, 11)
    wrapper_layout.setSpacing(0)
    content.setObjectName('bagelScrollContent')
    content.setStyleSheet('QWidget#bagelScrollContent { background-color: transparent; }')
    content.setParent(wrapper)
    wrapper_layout.addWidget(content)
    scroll_area.setWidget(wrapper)
    return pane, scroll_area


_TOP_TAB_AUTO: str = 'auto'
_TOP_TAB_RADAR: str = 'radar'


def _scroll_page(
    content: QWidget, parent: QWidget, top_widget: QWidget | None = None,
) -> tuple[QWidget, FastScrollArea]:
    """垂直滚动页容器，边距与 ``VerticalScrollInterface`` 保持一致；可选固定顶栏。"""
    page = QWidget(parent)
    page.setObjectName('bagelScrollPage')
    page.setStyleSheet('QWidget#bagelScrollPage { background-color: transparent; }')
    layout = QVBoxLayout(page)
    layout.setContentsMargins(0, 11, 0, 0)
    layout.setSpacing(0)
    if top_widget is not None:
        top_wrapper = QWidget(page)
        top_wrapper.setObjectName('bagelTopWrapper')
        top_wrapper.setStyleSheet('QWidget#bagelTopWrapper { background-color: transparent; }')
        top_layout = QVBoxLayout(top_wrapper)
        top_layout.setContentsMargins(11, 0, 11, 8)
        top_layout.setSpacing(0)
        top_widget.setParent(top_wrapper)
        top_layout.addWidget(top_widget)
        layout.addWidget(top_wrapper, stretch=0)
    scroll_area = FastScrollArea(orient=Qt.Orientation.Vertical, parent=page)
    scroll_area.setViewportMargins(11, 0, 11, 0)
    layout.addWidget(scroll_area, stretch=1)
    wrapper = QWidget()
    wrapper.setObjectName('bagelScrollWrapper')
    wrapper.setStyleSheet('QWidget#bagelScrollWrapper { background-color: transparent; }')
    wrapper_layout = QVBoxLayout(wrapper)
    wrapper_layout.setContentsMargins(0, 0, 0, 11)
    wrapper_layout.setSpacing(0)
    content.setObjectName('bagelScrollContent')
    content.setStyleSheet('QWidget#bagelScrollContent { background-color: transparent; }')
    content.setParent(wrapper)
    wrapper_layout.addWidget(content)
    scroll_area.setWidget(wrapper)
    return page, scroll_area


class BagelSettingInterface(BaseInterface, GroupIdMixin):
    """贝果计划设置页：主设置页平铺常用项，高级设置以独立二级页面承接；配置按账号和应用组即时保存。"""

    def __init__(self, ctx: ZContext, parent: QWidget | None = None) -> None:
        """初始化设置页，布局在首次展示时延迟构建。"""
        BaseInterface.__init__(
            self,
            object_name='setting_interface',
            nav_text_cn='贝果计划设置',
            nav_icon='',
            parent=parent,
        )
        self.ctx: ZContext = ctx
        self.config: BagelConfig | None = None
        self._init: bool = False
        self._config_loaded: bool = False
        self._sale_error: bool = False
        self._rally_read_error: str | None = None
        self._last_single_mode: str = MODE_RUN
        self._rooms: list[BagelKeycardRoom] = []
        """开房卡房间清单；房间清单随插件发布，打开设置页时读一次。"""
        self._reset_buttons: list[tuple[HyperlinkButton, tuple[str, ...]]] = []
        """各处「恢复默认」按钮和它负责的配置键；有改动时才显示。"""
        self._route_editor: BagelRouteEditor | None = None
        """当前挂接的路线编辑器会话，用于接收路线变更事件并刷新启动检查。"""
        self._time_setting: bool = False
        """正在按配置刷新或保存时间设置：此时输入框的信号不写回配置。"""
        # 预计停止时间会随墙钟走；在 __init__ 建好定时器，避免首次推入页面栈触发 showEvent 早于懒加载内容构建。
        self._time_hint_timer: QTimer = QTimer(self)
        self._time_hint_timer.setInterval(30000)
        self._time_hint_timer.timeout.connect(self._refresh_time_hints)

    def _init_layout(self) -> None:
        """构建带固定页头和一级双页签的主设置页及高级设置页。"""
        if self._init:
            return
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._page_stack: PopUpAniStackedWidget = PopUpAniStackedWidget(self)
        self._page_stack.aniFinished.connect(self._reset_page_positions)
        self.main_page = self._make_main_page(self._page_stack)
        self.advanced_page, self.advanced_scroll = _scroll_page(
            self._make_advanced_content(),
            self._page_stack,
            top_widget=self._make_advanced_header(),
        )
        self._page_stack.addWidget(self.main_page, deltaX=-40, deltaY=0)
        self._page_stack.addWidget(self.advanced_page, deltaX=80, deltaY=0)
        self.radar_section.radar_state_changed.connect(self.header_radar_toggle.set_radar_state)
        self.header_radar_toggle.set_radar_state(*self.radar_section.radar_state())
        for info in getattr(self._page_stack, 'aniInfos', ()):
            ani = getattr(info, 'ani', None)
            if ani is not None and ani.parent() is None:
                ani.setParent(self._page_stack)
        # 第三方 SmoothScrollBar 的内部动画未设 Qt 父对象，补挂到滚动条自身以便随页面在主线程安全析构。
        for bar in self.findChildren(SmoothScrollBar):
            ani = getattr(bar, 'ani', None)
            if ani is not None and ani.parent() is None:
                ani.setParent(bar)
        self._config_error = BodyLabel('当前账号的目标成功局数无效。请在配置中填写 0 至 1000 的整数，修正后重新打开设置。', self)
        self._config_error.setWordWrap(True)
        self._config_error.hide()
        layout.addWidget(self._config_error)
        layout.addWidget(self._page_stack)
        self._refresh_clean_options()
        self._init = True

    def _make_main_page(self, parent: QWidget) -> QWidget:
        """主设置页：顶部固定页头卡与原生 Fluent 一级双页签，下方双页签独立滚动区。"""
        page = QWidget(parent)
        page.setObjectName('bagelMainPage')
        page.setStyleSheet('QWidget#bagelMainPage { background-color: transparent; }')
        root = QVBoxLayout(page)
        root.setContentsMargins(0, 11, 0, 0)
        root.setSpacing(0)

        top_wrapper = QWidget(page)
        top_wrapper.setObjectName('bagelTopWrapper')
        top_wrapper.setStyleSheet('QWidget#bagelTopWrapper { background-color: transparent; }')
        top_layout = QVBoxLayout(top_wrapper)
        top_layout.setContentsMargins(11, 0, 11, 8)
        top_layout.setSpacing(8)
        top_layout.addWidget(self._make_header(top_wrapper))
        top_layout.addWidget(self._make_top_tabs(top_wrapper))
        root.addWidget(top_wrapper, stretch=0)

        self._tab_stack: QStackedWidget = QStackedWidget(page)
        auto_pane, self.main_scroll = _make_scroll_pane(self._make_main_content(), self._tab_stack)
        self.radar_section: RadarSettingSection = RadarSettingSection(
            self.ctx, host_interface=self,
        )
        radar_pane, self.radar_scroll = _make_scroll_pane(self.radar_section, self._tab_stack)
        self._tab_stack.addWidget(auto_pane)
        self._tab_stack.addWidget(radar_pane)
        self._tab_panes: dict[str, QWidget] = {
            _TOP_TAB_AUTO: auto_pane,
            _TOP_TAB_RADAR: radar_pane,
        }
        self._tab_stack.setCurrentWidget(auto_pane)
        root.addWidget(self._tab_stack, stretch=1)
        return page

    def _make_top_tabs(self, parent: QWidget) -> SegmentedWidget:
        """页头下方一级平级双页签：默认选中「自动搜刮」，1 次点击零滚动直达「宝箱雷达」。"""
        tabs = SegmentedWidget(parent)
        tabs.setObjectName('bagelTopTabs')
        tabs.setAccessibleName('贝果计划一级页签')
        tabs.addItem(_TOP_TAB_AUTO, '自动搜刮', icon=FluentIcon.PLAY)
        tabs.addItem(_TOP_TAB_RADAR, '宝箱雷达', icon=FluentIcon.GLOBE)
        tabs.hBoxLayout.setSizeConstraint(QHBoxLayout.SizeConstraint.SetDefaultConstraint)
        tabs.hBoxLayout.setAlignment(Qt.AlignmentFlag(0))
        tabs.setFixedHeight(36)
        tabs.setCurrentItem(_TOP_TAB_AUTO)
        slide_ani = getattr(tabs, 'slideAni', None)
        if slide_ani is not None and slide_ani.parent() is None:
            slide_ani.setParent(tabs)
        tabs.currentItemChanged.connect(self._on_top_tab_changed)
        self.top_tabs: SegmentedWidget = tabs
        return tabs

    def _make_main_content(self) -> QWidget:
        """「自动搜刮」页签主体：100% 保留原主线启动检查、调查入口与设置、运行设置和高级设置入口。"""
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        self.start_check: _StartCheckCard = _StartCheckCard(widget)
        layout.addWidget(self.start_check)
        layout.addWidget(_group_title('调查入口', None, widget))
        for card in self._make_target_cards(widget):
            layout.addWidget(card)
        self.keycard_title: QWidget = _group_title('开房卡', None, widget)
        layout.addWidget(self.keycard_title)
        for card in self._make_keycard_cards(widget):
            layout.addWidget(card)
        layout.addWidget(_group_title('运行设置', None, widget))
        for card in self._make_run_cards(widget):
            layout.addWidget(card)
        layout.addSpacing(12)
        self.advanced_entry: NavigationEntryCard = NavigationEntryCard(FluentIcon.SETTING, '高级设置', widget)
        self.advanced_entry.clicked.connect(self._open_advanced_page)
        self.advanced_entry.add_action(self._make_reset_button(self.advanced_entry, _ADVANCED_KEYS, '全部恢复默认'))
        layout.addWidget(self.advanced_entry)
        layout.addStretch(1)
        return widget

    def _make_advanced_header(self) -> QWidget:
        """高级设置二级页固定顶栏：返回主设置页按钮、标题与状态胶囊、全部恢复默认。"""
        card = SimpleCardWidget()
        card.setBorderRadius(8)
        row = QHBoxLayout(card)
        row.setContentsMargins(16, 12, 20, 12)
        row.setSpacing(14)
        self.advanced_back_button = AdvancedBackButton(card)
        self.advanced_back_button.clicked.connect(self._close_advanced_page)
        row.addWidget(self.advanced_back_button, 0, Qt.AlignmentFlag.AlignVCenter)
        text = QVBoxLayout()
        text.setSpacing(2)
        title = QHBoxLayout()
        title.setSpacing(10)
        title.addWidget(SubtitleLabel('高级设置', card))
        self.advanced_page_pill: StatePill = StatePill(card)
        title.addWidget(self.advanced_page_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        title.addWidget(self._make_reset_button(card, _ADVANCED_KEYS, '全部恢复默认'), 0, Qt.AlignmentFlag.AlignVCenter)
        title.addStretch(1)
        text.addLayout(title)
        self.advanced_page_hint: CaptionLabel = CaptionLabel(card)
        self.advanced_page_hint.setWordWrap(True)
        text.addWidget(self.advanced_page_hint)
        row.addLayout(text, 1)
        return card

    def _make_advanced_content(self) -> QWidget:
        """三个分组独立折叠，页面内往返不重新创建分组。"""
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        self.pickup_section: AdvancedSection = AdvancedSection(
            '带什么', self._make_pickup_cards(widget), self._make_reset_button(widget, _PICKUP_KEYS), widget,
        )
        self.sale_section: AdvancedSection = AdvancedSection(
            '卖什么', self._make_sale_cards(widget), self._make_reset_button(widget, _SALE_KEYS), widget,
        )
        self.stop_section: AdvancedSection = AdvancedSection(
            '失败保护', self._make_stop_cards(widget), self._make_reset_button(widget, _STOP_KEYS), widget,
        )
        self._sections: tuple[AdvancedSection, ...] = (self.pickup_section, self.sale_section, self.stop_section)
        for section in self._sections:
            layout.addWidget(section)
        layout.addStretch(1)
        return widget

    def _make_header(self, parent: QWidget) -> QWidget:
        """页头卡：100% 保留原有封面、标题、状态胶囊、全部恢复默认、使用说明、反馈与建议和路线编辑器，新增雷达一键快捷开关。"""
        card = SimpleCardWidget(parent)
        card.setBorderRadius(8)
        row = QHBoxLayout(card)
        row.setContentsMargins(20, 14, 20, 14)
        row.setSpacing(16)
        cover = ImageLabel(str(PLUGIN_DIR / 'assets' / 'cover.webp'), card)
        if not cover.image.isNull():
            cover.scaledToHeight(52)
            cover.setBorderRadius(10, 10, 10, 10)
            row.addWidget(cover, 0, Qt.AlignmentFlag.AlignTop)
        else:
            cover.deleteLater()
        text = QVBoxLayout()
        text.setSpacing(4)
        title = QHBoxLayout()
        title.setSpacing(8)
        title.addWidget(SubtitleLabel('贝果计划', card))
        self.page_pill: StatePill = StatePill(card)
        title.addWidget(self.page_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        title.addStretch(1)
        text.addLayout(title)
        # 恢复按钮只在配置变动后出现，保留隐藏占位避免固定页头随显隐上下抖动。
        details = QHBoxLayout()
        details.addWidget(CaptionLabel('设置按账号和应用组分别保存。', card), 1)
        self.header_reset_button: HyperlinkButton = self._make_reset_button(
            card, _TRACKED_KEYS, '全部恢复默认',
        )
        reset_policy = self.header_reset_button.sizePolicy()
        reset_policy.setRetainSizeWhenHidden(True)
        self.header_reset_button.setSizePolicy(reset_policy)
        details.addWidget(self.header_reset_button)
        text.addLayout(details)
        row.addLayout(text, 1)
        self.help_button: TransparentPushButton = TransparentPushButton('使用说明', card)
        self.help_button.clicked.connect(self._show_usage)
        title.addWidget(self.help_button)
        # HyperlinkButton 绑定网址后会自动跳转，必须留空以免绕过确认。
        self.feedback_button: HyperlinkButton = HyperlinkButton(card)
        self.feedback_button.setText('反馈与建议')
        self.feedback_button.clicked.connect(lambda: _confirm_feedback(self.window()))
        self.feedback_button.setToolTip('到 GitHub 提 issue，反馈问题或提功能建议')
        title.addWidget(self.feedback_button)
        self.editor_button: PushButton = PushButton('打开路线编辑器', card)
        self.editor_button.clicked.connect(self._open_route_editor)
        title.addWidget(self.editor_button)
        self.header_radar_toggle: RadarQuickToggle = RadarQuickToggle(card)
        self.header_radar_toggle.clicked.connect(self._on_header_radar_clicked)
        title.addWidget(self.header_radar_toggle)
        return card

    def current_top_tab(self) -> str:
        """返回当前选中的一级页签键（``auto`` 或 ``radar``）。"""
        if not self._init:
            return _TOP_TAB_AUTO
        return self.top_tabs.currentRouteKey() or _TOP_TAB_AUTO

    def set_top_tab(self, tab_key: str) -> None:
        """切换到指定一级页签并同步下方页面栈。"""
        if not self._init or tab_key not in self._tab_panes:
            return
        with QSignalBlocker(self.top_tabs):
            self.top_tabs.setCurrentItem(tab_key)
        if not self.isVisible():
            slide_ani = getattr(self.top_tabs, 'slideAni', None)
            if slide_ani is not None:
                slide_ani.setCurrentTime(slide_ani.duration())
                slide_ani.stop()
        self._tab_stack.setCurrentWidget(self._tab_panes[tab_key])

    def _on_top_tab_changed(self, tab_key: str) -> None:
        """用户点击一级分段页签时切换主内容滚动区。"""
        pane = self._tab_panes.get(tab_key)
        if pane is not None:
            self._tab_stack.setCurrentWidget(pane)

    def _on_header_radar_clicked(self, checked: bool) -> None:
        """用户点击页头「宝箱雷达」快捷开关时直接启停雷达管理器。"""
        if not self._init:
            return
        self.radar_section.set_radar_running(checked)

    def is_advanced_page(self) -> bool:
        """当前是否位于高级设置二级页面。"""
        return self._init and self._page_stack.currentWidget() is self.advanced_page

    def _reset_page_positions(self) -> None:
        """动画结束或中断后归零页面坐标，防止连续点击造成水平偏移。"""
        self.main_page.move(0, 0)
        self.advanced_page.move(0, 0)

    def _show_page(self, page: QWidget, animate: bool = True) -> None:
        """切换设置页面。"""
        if self._page_stack.currentWidget() is page:
            return
        # 禁用动画会绕过页面栈的中断逻辑。宿主弹出时用零时长切换，避免旧动画结束后恢复高级页。
        page.move(0, 0)
        self._page_stack.setCurrentWidget(page, duration=180 if animate and self.isVisible() else 0)

    def _open_advanced_page(self) -> None:
        """进入高级设置二级页面；若自定义出售存在拦截错误，自动滚到错误提示处。"""
        self._show_page(self.advanced_page, animate=True)
        self._reveal_sale_error()

    def _reveal_sale_error(self) -> None:
        if self.is_advanced_page() and self._sale_error:
            self.sale_section.set_expanded(True)
            QTimer.singleShot(0, self._scroll_to_sale_error)

    def _scroll_to_sale_error(self) -> None:
        """等二级页完成布局后，将自定义出售的拦截提示滚入可视区域。"""
        if not self.is_advanced_page() or not self._sale_error or not self.sale_section.is_expanded():
            return
        content = self.advanced_scroll.widget()
        if content is not None:
            content.adjustSize()
        message = self.warehouse_sale_validation if self._is_warehouse_sell() else self.sale_validation
        self.advanced_scroll.ensureWidgetVisible(message, 0, 24)

    def _close_advanced_page(self) -> None:
        """从高级设置二级页面返回主设置页。"""
        self._show_page(self.main_page, animate=True)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape and self.is_advanced_page():
            self._show_page(self.main_page)
            event.accept()
            return
        super().keyPressEvent(event)

    def changeEvent(self, event: QEvent) -> None:
        """从宿主页面栈弹出时重置回主设置页与默认「自动搜刮」页签，下次打开从一级页开始。"""
        super().changeEvent(event)
        if event.type() == QEvent.Type.ParentChange and self.parent() is None and self._init:
            self._show_page(self.main_page, animate=False)
            self.set_top_tab(_TOP_TAB_AUTO)
            for section in self._sections:
                section.set_expanded(True)
            self.main_scroll.verticalScrollBar().setValue(0)
            self.radar_scroll.verticalScrollBar().setValue(0)
            self.advanced_scroll.verticalScrollBar().setValue(0)

    def _make_target_cards(self, parent: QWidget) -> list[QWidget]:
        """调查入口：与游戏选图页同序的四张入口卡（城郊、雅努斯、黑水、拉力调查模式）及下方策略配置。"""
        entries = QWidget(parent)
        row = QHBoxLayout(entries)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.entry_cards: dict[str, ModeChoiceCard] = {}
        for entry_name in SELECT_PAGE_MAPS:
            title = '拉力调查' if entry_name == MAP_RALLY else entry_name
            card = ModeChoiceCard(title, entries)
            card.setAccessibleName(f'调查入口-{entry_name}')
            card.clicked.connect(lambda value=entry_name: self._on_entry_changed(value))
            row.addWidget(card, 1)
            self.entry_cards[entry_name] = card

        self.single_header: QWidget = _group_title('调查设置', None, parent)
        self.rally_header: QWidget = _group_title(
            '首图策略', '搜完首图即退出，只保留安全箱物品', parent,
        )
        self.rally_matrix: RallyMapMatrix = RallyMapMatrix(parent)
        self.rally_matrix.changed.connect(self._on_rally_modes_changed)

        self.strategy_segment: ChoiceSegment = ChoiceSegment(
            [(MODE_RUN, BagelMode.RUN.value.ui_text), (MODE_KEYCARD, BagelMode.KEYCARD.value.ui_text)],
            '搜刮方式',
            parent,
        )
        self.strategy_segment.currentItemChanged.connect(self._on_strategy_changed)
        self.strategy_card: SettingCardBase = _row_card(
            FluentIcon.GAME, '搜刮方式', '', parent, [self.strategy_segment],
        )

        self.difficulty_segment: ChoiceSegment = ChoiceSegment(
            [(item.value.value, item.value.ui_text) for item in BagelDifficulty], '挑战难度', parent,
        )
        self.difficulty_fixed: BodyLabel = BodyLabel(f'固定{KEYCARD_DIFFICULTY}', parent)
        self.difficulty_card: SettingCardBase = _row_card(
            FluentIcon.SPEED_HIGH, '挑战难度', '', parent, [self.difficulty_fixed, self.difficulty_segment],
        )
        self.difficulty_segment.currentItemChanged.connect(self._on_difficulty_changed)
        return [
            entries, self.single_header, self.rally_header,
            self.rally_matrix, self.strategy_card, self.difficulty_card,
        ]

    def _make_run_cards(self, parent: QWidget) -> list[QWidget]:
        """运行：结束条件、自动出售和红色贵重物品名称读取。"""
        self.stop_mode_segment: ChoiceSegment = ChoiceSegment(
            [
                (STOP_MODE_OFF, '按局数'),
                (STOP_MODE_DURATION, '运行时长'),
                (STOP_MODE_CLOCK, '指定时刻'),
            ],
            '结束条件',
            parent,
        )
        self.stop_mode_segment.currentItemChanged.connect(self._on_stop_mode_changed)

        # 子面板 1：按局数
        self.stop_rounds_pane, rounds_col = _group_body(parent, _ROW_TEXT_LEFT)
        rounds_col.setSpacing(6)
        rounds_row = QHBoxLayout()
        rounds_row.setSpacing(8)
        self.limit_rounds: RadioButton = RadioButton('成功完成', self.stop_rounds_pane)
        self.limit_rounds.setAccessibleName('达到目标局数后停止')
        self.success_count: CountSpinBox = CountSpinBox(1, 1000, self.stop_rounds_pane)
        self.success_count.setAccessibleName('目标成功局数')
        self.unlimited_rounds: RadioButton = RadioButton('不限局数', self.stop_rounds_pane)
        self.limit_rounds.toggled.connect(self.success_count.setEnabled)
        self.limit_rounds.toggled.connect(self._save_round_limit)
        self.success_count.valueChanged.connect(self._save_round_limit)
        rounds_row.addWidget(self.limit_rounds)
        rounds_row.addWidget(self.success_count)
        rounds_row.addWidget(BodyLabel('局后停止', self.stop_rounds_pane))
        rounds_row.addSpacing(24)
        rounds_row.addWidget(self.unlimited_rounds)
        rounds_row.addStretch(1)
        rounds_col.addLayout(rounds_row)

        # 子面板 2：指定时刻（小时 1h 步进且 23→0 循环；分钟 15m 步进并联动小时进借位）
        self.stop_clock_pane, clock_col = _group_body(parent, _ROW_TEXT_LEFT)
        clock_col.setSpacing(6)
        clock_row = QHBoxLayout()
        clock_row.setSpacing(6)
        self.clock_hour: CountSpinBox = CountSpinBox(0, 23, self.stop_clock_pane, width=130)
        self.clock_hour.setAccessibleName('停止时刻-小时')
        self.clock_hour.setWrapping(True)
        self.clock_minute: MinuteSpinBox = MinuteSpinBox(self.clock_hour, self.stop_clock_pane)
        self.clock_minute.setAccessibleName('停止时刻-分钟')
        clock_row.addWidget(BodyLabel('停止时刻', self.stop_clock_pane))
        clock_row.addWidget(self.clock_hour)
        clock_row.addWidget(BodyLabel(':', self.stop_clock_pane))
        clock_row.addWidget(self.clock_minute)
        clock_row.addStretch(1)
        clock_col.addLayout(clock_row)
        self.clock_hint: CaptionLabel = CaptionLabel(self.stop_clock_pane)
        self.clock_hint.setWordWrap(True)
        self.clock_warn: CaptionLabel = CaptionLabel(self.stop_clock_pane)
        self.clock_warn.setWordWrap(True)
        self.clock_warn.setTextColor(*WARN_TEXT_COLORS)
        self.clock_warn.setVisible(False)
        clock_col.addWidget(self.clock_hint)
        clock_col.addWidget(self.clock_warn)

        # 子面板 3：运行时长（0.1～24 小时，步进 0.5 就近吸附）
        self.stop_duration_pane, dur_col = _group_body(parent, _ROW_TEXT_LEFT)
        dur_col.setSpacing(6)
        dur_row = QHBoxLayout()
        dur_row.setSpacing(8)
        self.max_run_hours: HoursSpinBox = HoursSpinBox(self.stop_duration_pane)
        self.max_run_hours.setAccessibleName('运行时长-小时')
        dur_row.addWidget(BodyLabel('运行时长', self.stop_duration_pane))
        dur_row.addWidget(self.max_run_hours)
        dur_row.addWidget(BodyLabel('小时', self.stop_duration_pane))
        dur_row.addWidget(
            CaptionLabel(f'（{MIN_RUN_HOURS:g}～{MAX_RUN_HOURS:g}）', self.stop_duration_pane),
        )
        dur_row.addStretch(1)
        dur_col.addLayout(dur_row)
        self.duration_hint: CaptionLabel = CaptionLabel(self.stop_duration_pane)
        self.duration_hint.setWordWrap(True)
        self.duration_warn: CaptionLabel = CaptionLabel(self.stop_duration_pane)
        self.duration_warn.setWordWrap(True)
        self.duration_warn.setTextColor(*WARN_TEXT_COLORS)
        self.duration_warn.setVisible(False)
        dur_col.addWidget(self.duration_hint)
        dur_col.addWidget(self.duration_warn)

        self.stop_condition_card: SimpleCardWidget
        self.stop_condition_header: SettingCardBase
        self.stop_condition_card, self.stop_condition_header = _panel_card(
            FluentIcon.STOP_WATCH,
            '结束条件',
            '',
            parent,
            [self.stop_mode_segment],
            [self.stop_rounds_pane, self.stop_duration_pane, self.stop_clock_pane],
        )
        self.clock_hour.valueChanged.connect(lambda _value: self._save_stop_clock())
        self.clock_minute.valueChanged.connect(lambda _value: self._save_stop_clock())
        self.max_run_hours.valueChanged.connect(lambda _value: self._save_run_hours())

        self.auto_clean_switch: AutoSaleSwitch = AutoSaleSwitch(parent)
        self.auto_clean_switch.state_changed.connect(self._refresh_clean_options)
        self.sale_card: SettingCardBase = _row_card(FluentIcon.TAG, '自动出售', ' ', parent, [self.auto_clean_switch])
        title = _KEY_NAMES['read_red_names']
        self.read_red_names: SettingSwitch = SettingSwitch(title, parent)
        self.read_red_names.state_changed.connect(self._refresh_summaries)
        self.watch_button = PushButton('关注列表', parent)
        self.watch_button.clicked.connect(self._edit_watched_names)
        names_card = _row_card(
            FluentIcon.SEARCH, title,
            '记录本局带出的红色贵重物品，命中关注单独提醒。',
            parent, [self.watch_button, self.read_red_names],
        )
        return [self.stop_condition_card, self.sale_card, names_card]

    def _sync_time_hint_timer(self) -> None:
        """只在页面可见且启用时间条件时启动 30 秒定时器，离开页面时停止以免后台空转。"""
        timer = getattr(self, '_time_hint_timer', None)
        if timer is None:
            return
        active = (
            self.isVisible()
            and self.config is not None
            and self.config.stop_mode != STOP_MODE_OFF
        )
        if active and not timer.isActive():
            timer.start()
        elif not active and timer.isActive():
            timer.stop()

    def showEvent(self, event: QShowEvent) -> None:
        """页面重新显示时刷新预计停止时间并按需恢复定时器。"""
        super().showEvent(event)
        if getattr(self, '_config_loaded', False):
            self.radar_section.connect_manager()
            self._refresh_time_hints()
        self._sync_time_hint_timer()

    def hideEvent(self, event: QHideEvent) -> None:
        """页面隐藏时停止墙钟刷新定时器。"""
        super().hideEvent(event)
        if self._init:
            self.radar_section.disconnect_manager()
        timer = getattr(self, '_time_hint_timer', None)
        if timer is not None and timer.isActive():
            timer.stop()

    def _on_stop_mode_changed(self, mode: str) -> None:
        """三选一分段切换：保存 ``stop_mode``，首次切到时间条件且无合法旧值时填入默认值。"""
        if not self._config_loaded or self.config is None or self._time_setting:
            return
        config = self.config
        self._time_setting = True
        try:
            config.stop_mode = mode
            if mode == STOP_MODE_CLOCK and time_limit.parse_clock(config.stop_at_time) is None:
                hour, minute = time_limit.default_clock(datetime.now())
                config.stop_at_time = time_limit.format_clock(hour, minute)
            elif mode == STOP_MODE_DURATION and not MIN_RUN_HOURS <= config.max_run_hours <= MAX_RUN_HOURS:
                config.max_run_hours = DEFAULT_MAX_RUN_HOURS
        finally:
            self._time_setting = False
        self._sync_time_cards()

    def _save_round_limit(self) -> None:
        """不限局数仍保存为 0，输入框保留本次设置的正数，切回时可直接恢复。"""
        if not self._config_loaded or self.config is None:
            return
        self.config.max_success_rounds = self.success_count.value() if self.limit_rounds.isChecked() else 0
        self._refresh_stop_header()

    def _refresh_stop_header(self) -> None:
        """只解释当前选项的计数方式或停止时机。"""
        if self.stop_mode_segment.currentRouteKey() != STOP_MODE_OFF:
            hint = '到点后完成当前局再结束'
        elif self.limit_rounds.isChecked():
            hint = '走完路线并完成结算才算成功 1 局'
        else:
            hint = '连续失败达到上限时仍会停止'
        self.stop_condition_header.setContent(hint)

    def _save_stop_clock(self) -> None:
        """时刻输入变化即时保存，并刷新提示行与启动检查。"""
        if not self._config_loaded or self.config is None or self._time_setting:
            return
        self.config.stop_at_time = time_limit.format_clock(
            self.clock_hour.value(), self.clock_minute.value(),
        )
        self._refresh_time_hints()

    def _save_run_hours(self) -> None:
        """运行时长输入变化即时保存，并刷新提示行与启动检查。"""
        if not self._config_loaded or self.config is None or self._time_setting:
            return
        self.config.max_run_hours = self.max_run_hours.value()
        self._refresh_time_hints()

    def _sync_time_cards(self) -> None:
        """按 ``config.stop_mode`` 切换三选一面板、同步输入值并刷新提示；屏蔽信号，不写回配置。"""
        config = self.config
        if config is None:
            return
        mode = config.stop_mode
        clock = time_limit.parse_clock(config.stop_at_time) or time_limit.default_clock(datetime.now())
        hours = config.max_run_hours
        if not MIN_RUN_HOURS <= hours <= MAX_RUN_HOURS:
            hours = DEFAULT_MAX_RUN_HOURS
        self._time_setting = True
        try:
            self.stop_mode_segment.set_value(mode)
            with QSignalBlocker(self.clock_hour), QSignalBlocker(self.clock_minute), QSignalBlocker(self.max_run_hours):
                self.clock_hour.setValue(clock[0])
                self.clock_minute.setValue(clock[1])
                self.max_run_hours.setValue(hours)
        finally:
            self._time_setting = False
        self._refresh_stop_header()
        self.stop_rounds_pane.setVisible(mode == STOP_MODE_OFF)
        self.stop_clock_pane.setVisible(mode == STOP_MODE_CLOCK)
        self.stop_duration_pane.setVisible(mode == STOP_MODE_DURATION)
        self._sync_time_hint_timer()
        self._refresh_time_hints()

    def _time_limit_check_item(self, now: datetime | None = None) -> tuple[str, str] | None:
        """为启动检查生成结束条件提示：配置非法报 error，超过 12 小时或不足 5 分钟报 warn。"""
        config = self.config
        if config is None or config.stop_mode == STOP_MODE_OFF:
            return None
        current = now or datetime.now()
        plan = time_limit.plan_stop(
            start=current, now=current, mode=config.stop_mode,
            stop_at_time=config.stop_at_time, max_run_hours=config.max_run_hours,
        )
        text, warn = time_limit.hint_text(plan, current)
        if plan is None:
            return 'error', f'结束条件：{text}'
        if warn:
            return 'warn', f'结束条件：{text}'
        return None

    def _refresh_time_hints(self) -> None:
        """刷新指定时刻与运行时长的预计停止提示，并同步更新启动检查。"""
        config = self.config
        if config is None:
            return
        now = datetime.now()
        for mode, hint_lbl, warn_lbl in (
            (STOP_MODE_CLOCK, self.clock_hint, self.clock_warn),
            (STOP_MODE_DURATION, self.duration_hint, self.duration_warn),
        ):
            if config.stop_mode != mode:
                continue
            plan = time_limit.plan_stop(
                start=now, now=now, mode=mode,
                stop_at_time=config.stop_at_time, max_run_hours=config.max_run_hours,
            )
            text, warn = time_limit.hint_text(plan, now)
            hint_lbl.setText(text)
            hint_lbl.setVisible(not warn)
            warn_lbl.setText(text)
            warn_lbl.setVisible(warn)
        self._refresh_status()

    def _normalize_time_settings(self) -> None:
        """手改配置写坏了结束条件时改回可用值：页面按能跑的值显示，启动校验才放行。

        只处理启用着的那一项；关闭时保留的输入不参与校验，改它没有意义。
        """
        config = self.config
        assert config is not None
        try:
            mode = config.stop_mode
        except ValueError:
            log.warning('贝果设置：结束条件取值无法识别，已改回不启用时间结束条件')
            config.stop_mode = STOP_MODE_OFF
            return
        if mode == STOP_MODE_CLOCK:
            try:
                valid = time_limit.parse_clock(config.stop_at_time) is not None
            except ValueError:
                valid = False
            if not valid:
                hour, minute = time_limit.default_clock(datetime.now())
                config.stop_at_time = time_limit.format_clock(hour, minute)
                log.warning('贝果设置：指定时刻无法识别，已改回 %s', config.stop_at_time)
        elif mode == STOP_MODE_DURATION:
            try:
                hours = config.max_run_hours
            except ValueError:
                hours = 0.0
            if not MIN_RUN_HOURS <= hours <= MAX_RUN_HOURS:
                config.max_run_hours = DEFAULT_MAX_RUN_HOURS
                log.warning('贝果设置：运行时长超出范围，已改回 %s 小时', DEFAULT_MAX_RUN_HOURS)

    def _make_keycard_cards(self, parent: QWidget) -> list[QWidget]:
        """开房卡和拉力模式共用房间选择、保留张数与自动购买设置。"""
        self.room_card: SettingCardBase = _row_card(FluentIcon.HOME, '房间', '', parent, [])
        self.room_list_card: SimpleCardWidget = SimpleCardWidget(parent)
        self.room_list_card.setBorderRadius(6)
        room_layout = QVBoxLayout(self.room_list_card)
        room_layout.setContentsMargins(_ROW_TEXT_LEFT, 8, 16, 8)
        self.room_list: RoomCheckList = RoomCheckList(self.room_list_card)
        self.room_list.setAccessibleName('开房卡房间')
        self.room_list.changed.connect(self._on_rooms_changed)
        room_layout.addWidget(self.room_list)
        self.keycard_reserve: CountSpinBox = CountSpinBox(0, 999, parent)
        self.keycard_reserve.setAccessibleName('每个房间保留')
        self.keycard_reserve.valueChanged.connect(lambda _value: self._refresh_status())
        reserve_card = _row_card(
            FluentIcon.LIBRARY, '每个房间保留', '填 0 不保留',
            parent, [self.keycard_reserve, BodyLabel('张', parent)],
        )
        self.auto_buy_keycard: CardsOutSelector = CardsOutSelector(parent)
        self.auto_buy_keycard.state_changed.connect(self._on_buy_keycard_changed)
        self.buy_card: SettingCardBase = _row_card(
            FluentIcon.SHOPPING_CART, '可用卡用完后', '', parent, [self.auto_buy_keycard],
        )
        self.buy_keycard_limit: CountSpinBox = CountSpinBox(1, KEYCARD_BUY_LIMIT_MAX, parent)
        self.buy_keycard_limit.setAccessibleName('本次最多买')
        self.buy_limit_card: SettingCardBase = _row_card(
            FluentIcon.SHOPPING_CART, '本次最多买', '', parent,
            [self.buy_keycard_limit, BodyLabel('张', parent)], _ROW_INDENT,
        )
        self.keycard_cards: list[QWidget] = [
            self.room_card, self.room_list_card, reserve_card, self.buy_card, self.buy_limit_card,
        ]
        """只在开房卡模式显示的行。"""
        return self.keycard_cards

    def _on_buy_keycard_changed(self) -> None:
        """切换「可用卡用完后」选项时同步购买上限、冲突提示与启动检查。"""
        self._refresh_buy_keycard_options()
        if self._init and hasattr(self, 'craft_disk_card'):
            self._refresh_craft_disk_notices()
            self._refresh_status()

    def _refresh_buy_keycard_options(self) -> None:
        """用到开房卡且选了自动购买时才显示「本次最多买」，说明随选项变。"""
        buy = self.auto_buy_keycard.is_buy()
        self.buy_limit_card.setVisible(buy and self.config is not None and self.config.uses_keycard)
        self.buy_card.setContent(f'每次补到 {KEYCARD_TOPUP} 张可用' if buy else '不再去这个房间，全部用完时结束')

    def _sync_rally_modes(self) -> None:
        """仅在成功读取路线后，才按路线编辑器的开启情况移除不可用的策略。"""
        if self.config is None:
            return
        try:
            catalog = BagelRouteStore(self.ctx).load_catalog()
        except (OSError, ValueError, BagelRouteConfigError) as error:
            # 读取失败时无法判断哪些路线已关闭，保留原策略，直到下次刷新成功。
            self._rally_read_error = f'拉力模式读取路线失败，已保留分图策略。请重新打开设置页重试。{error}'
            return

        self._rally_read_error = None
        availability: dict[str, tuple[bool, bool]] = {}
        reasons: dict[str, tuple[str, str]] = {}
        stored = self.config.rally_map_modes
        effective: dict[str, tuple[str, ...]] = {}
        for map_id in MAPS:
            can_run = catalog.active_count(map_id, RALLY_DIFFICULTY, rally=True) > 0
            can_keycard = catalog.has_active_keycard(map_id, RALLY_DIFFICULTY, rally=True)
            availability[map_id] = (can_run, can_keycard)
            reasons[map_id] = (
                f'路线编辑器中未开启{map_id}{RALLY_DIFFICULTY}的跑刀路线',
                f'路线编辑器中未开启{map_id}的开房卡路线',
            )
            actions = stored.get(map_id, ())
            effective[map_id] = tuple(
                action for action, allowed in (
                    (RALLY_ACTION_RUN, can_run),
                    (RALLY_ACTION_KEYCARD, can_keycard),
                ) if allowed and action in actions
            )
        if self.config.is_rally and effective != stored:
            self.config.rally_map_modes = effective
        self.rally_matrix.set_state(effective, availability, reasons)

    def _refresh_target(self) -> None:
        """按配置刷新四张调查入口卡、单图搜刮方式与难度或拉力分图策略表、开房卡区域与启动检查。"""
        if self.config is None:
            return
        mode = self.config.mode
        is_keycard = self.config.is_keycard
        is_rally = self.config.is_rally
        if is_rally:
            self._sync_rally_modes()
        else:
            self._last_single_mode = mode
        uses_keycard = self.config.uses_keycard
        if uses_keycard:
            self._fill_room_list()

        keycard_maps = self._keycard_maps()
        active_entry = self.config.entry_map_name
        descriptions = {
            MAP_OUTSKIRTS: '开房卡 · 跑刀需自录' if MAP_OUTSKIRTS in keycard_maps else '跑刀需自录',
            MAP_JANUS: '跑刀 · 开房卡' if MAP_JANUS in keycard_maps else '跑刀 · 全难度',
            MAP_BLACKWATER: '跑刀 · 开房卡' if MAP_BLACKWATER in keycard_maps else '跑刀 · 困难 / 高危',
            MAP_RALLY: f'随机首图 · 固定{RALLY_DIFFICULTY}',
        }
        for entry_name, card in self.entry_cards.items():
            card.set_selected(entry_name == active_entry)
            card.description.setText(descriptions[entry_name])

        self.single_header.setVisible(not is_rally)
        self.rally_header.setVisible(is_rally)
        self.rally_matrix.setVisible(is_rally and self._rally_read_error is None)
        self.strategy_card.setVisible(not is_rally)
        self.difficulty_card.setVisible(not is_rally)

        if not is_rally:
            map_name = self.config.map_name
            has_rooms = map_name in keycard_maps
            allowed_modes = (MODE_RUN, MODE_KEYCARD) if has_rooms else (MODE_RUN,)
            self.strategy_segment.set_value(mode)
            self.strategy_segment.set_allowed(allowed_modes, f'{map_name}当前没有开房卡房间')
            self.strategy_card.setContent('消耗仓库中的门禁卡' if is_keycard else '')

            difficulties = MODE_DIFFICULTIES[mode] if is_keycard else self.config.map_difficulties
            self.difficulty_segment.set_value(self.config.run_difficulty)
            self.difficulty_segment.set_allowed(difficulties, f'{map_name}可选{"、".join(difficulties)}')
            self.difficulty_segment.setVisible(not is_keycard)
            self.difficulty_fixed.setVisible(is_keycard)
            value = DIFFICULTY_RECOMMENDED_VALUES[self.config.run_difficulty]
            self.difficulty_card.setContent(f'推荐装备价值 {value}')

        self.keycard_title.setVisible(uses_keycard)
        for card in self.keycard_cards:
            card.setVisible(uses_keycard)
        self._refresh_buy_keycard_options()
        # 出售阶梯随模式变：用到开房卡时不卖门禁卡。这里会顺带刷新启动检查。
        self._refresh_clean_options()

    def _refresh_status(self) -> None:
        """重算启动检查：路线或房间就绪、非高危换路线提醒、自定义出售的问题。"""
        if self.config is None:
            return
        items: list[tuple[str, str]] = []
        if self.config.is_rally:
            items.extend(self._rally_check())
        elif self.config.is_keycard:
            items.extend(self._keycard_check())
        else:
            items.append(self._run_route_check())
            if self.config.map_name == MAP_JANUS and self.config.difficulty != DIFFICULTY_HAZARD:
                items.append((
                    'warn',
                    NON_HAZARD_ROUTE_HINT,
                ))
        if self.auto_clean_switch.isChecked() and self.clean_mode.currentRouteKey() == CLEAN_MODE_CUSTOM:
            validation, warnings = self._sale_messages(warehouse=self._is_warehouse_sell())
            if validation:
                items.append(('error', f'自动出售：{validation}'))
            items.extend(('warn', f'自动出售：{text}') for text in warnings)
        items.extend(('warn', text) for text in usage.craft_disk_warnings(self.config))
        time_item = self._time_limit_check_item()
        if time_item is not None:
            items.append(time_item)
        self.start_check.set_items(items)

    def _rally_check(self) -> list[tuple[str, str]]:
        """拉力模式启动检查：逐图校验跑刀路线与开房卡房间，汇总就绪摘要。"""
        assert self.config is not None
        if self._rally_read_error is not None:
            return [('error', self._rally_read_error)]
        try:
            catalog = BagelRouteStore(self.ctx).load_catalog()
        except (OSError, ValueError, BagelRouteConfigError) as error:
            return [('error', f'拉力模式：{error}')]
        modes = self.config.rally_map_modes
        run_maps = self.config.rally_run_maps
        keycard_maps = self.config.rally_keycard_maps
        if not run_maps and not keycard_maps:
            return [('error', '无法启动：拉力模式至少要为一张地图开启跑刀或开房卡。')]

        errors: list[str] = []
        summary: list[str] = []
        difficulty = self.config.run_difficulty
        if run_maps:
            problems = catalog.selection_problems()
            if problems:
                errors.append('；'.join(problems))
        selected_rooms = self.config.keycard_rooms
        for map_id in MAPS:
            actions = modes.get(map_id, ())
            if not actions:
                summary.append(f'{map_id} 跳过')
                continue
            parts: list[str] = []
            run_spawns: set[str] = set()
            if RALLY_ACTION_RUN in actions:
                run_spawns = {
                    spawn.spawn_id for spawn in catalog.spawns
                    if spawn.map_id == map_id
                    and spawn.appears_in(difficulty, rally=True)
                    and catalog.active_ref(spawn.spawn_id) is not None
                }
                if not run_spawns:
                    errors.append(f'{map_id}{difficulty}没有开启的跑刀路线')
                else:
                    parts.append(f'跑刀({len(run_spawns)}点)')
            if RALLY_ACTION_KEYCARD in actions:
                map_room_ids = [
                    room_id for room_id in selected_rooms
                    if (room := catalog.room(room_id)) is not None and room.map_id == map_id
                ]
                if not map_room_ids:
                    errors.append(f'{map_id}开启了开房卡，但未选择房间')
                else:
                    valid_rooms = 0
                    overlap = False
                    for room_id in map_room_ids:
                        room = catalog.room(room_id)
                        assert room is not None
                        problem = catalog.keycard_problem(room_id)
                        selection = catalog.keycard_selection(room_id)
                        spawns = [
                            spawn for spawn in catalog.spawns
                            if spawn.map_id == map_id
                            and spawn.appears_in(difficulty, rally=True)
                            and selection.entries.get(spawn.spawn_id) is not None
                        ]
                        room_problems: list[str] = []
                        if problem is not None:
                            room_problems.append(problem)
                        if selection.room is None or catalog.route(selection.room) is None:
                            room_problems.append('未开启房间段')
                        if not spawns:
                            room_problems.append('没有出生点开启入口段')
                        if room_problems:
                            errors.append(f'{room.name}：{"；".join(room_problems)}')
                        else:
                            valid_rooms += 1
                            if any(spawn.spawn_id in run_spawns for spawn in spawns):
                                overlap = True
                    if valid_rooms:
                        suffix = '，同点优先跑刀' if overlap else ''
                        parts.append(f'开房卡({valid_rooms}房{suffix})')
            if parts:
                summary.append(f'{map_id} {"+".join(parts)}')
        if errors:
            return [('error', f'无法启动：{msg}') for msg in errors]
        return [('ok', f'拉力模式高危就绪：{" · ".join(summary)}。')]

    def _run_route_check(self) -> tuple[str, str]:
        """按正式启动规则校验跑刀路线，显示错误原因或所选地图与难度下可用的出生点数。"""
        assert self.config is not None
        map_name = self.config.map_name
        difficulty = self.config.run_difficulty
        try:
            count = BagelRouteStore(self.ctx).load_catalog().validate_run_selection(map_name, difficulty)
        except BagelRouteConfigError as error:
            return 'error', f'无法启动：{error}'
        except (OSError, ValueError) as error:
            log.error('贝果设置页读取路线开启情况失败', exc_info=True)
            return 'error', f'读取路线失败：{error}'
        return 'ok', f'{map_name}{difficulty}有 {count} 个出生点开启了跑刀路线。'

    def _keycard_check(self) -> list[tuple[str, str]]:
        """开房卡：已选房间能不能跑，每个房间一行列出可用出生点或缺什么；多选时再写覆盖了几个出生点。"""
        assert self.config is not None
        try:
            catalog = BagelRouteStore(self.ctx).load_catalog()
        except (OSError, ValueError, BagelRouteConfigError) as error:
            return [('error', f'开房卡：{error}')]
        room_ids = self.config.keycard_rooms
        if not room_ids:
            return [('error', '开房卡：未选择房间')]
        items: list[tuple[str, str]] = []
        covered: set[str] = set()
        for room_id in room_ids:
            room = catalog.room(room_id)
            if room is None:
                items.append(('error', f'{room_id}：未登记'))
                continue
            problems: list[str] = []
            if room.map_id != self.config.map_name:
                problems.append(f'不在{self.config.map_name}')
            problem = catalog.keycard_problem(room_id)
            if problem is not None:
                problems.append(problem)
            selection = catalog.keycard_selection(room_id)
            if selection.room is None or catalog.route(selection.room) is None:
                problems.append('未开启房间段')
            spawns = [
                spawn for spawn in catalog.spawns
                if spawn.map_id == self.config.map_name
                and spawn.appears_in(self.config.run_difficulty)
                and selection.entries.get(spawn.spawn_id) is not None
            ]
            if not spawns:
                problems.append('没有出生点开启入口段')
            if problems:
                items.append(('error', f'{room.name}：{"；".join(problems)}'))
                continue
            covered.update(spawn.spawn_id for spawn in spawns)
            items.append(('ok', f'{room.name}：可用出生点 {"、".join(spawn.name for spawn in spawns)}'))
        if len(room_ids) > 1 and all(level == 'ok' for level, _text in items):
            total = sum(
                1 for spawn in catalog.spawns
                if spawn.map_id == self.config.map_name and spawn.appears_in(self.config.run_difficulty)
            )
            items.append(('ok', f'已选房间共覆盖 {len(covered)}/{total} 个出生点，其余出生点会退出重开'))
        return items

    def _read_rooms(self) -> None:
        """读开房卡房间清单；读不到时按没有房间处理。"""
        try:
            self._rooms = BagelRouteStore(self.ctx).load_catalog().rooms
        except (OSError, ValueError, BagelRouteConfigError):
            log.error('贝果设置页读取房间清单失败', exc_info=True)
            self._rooms = []

    def _keycard_maps(self) -> set[str]:
        """当前登记了开房卡房间的地图集合。"""
        return {room.map_id for room in self._rooms}

    def _fit_keycard_map(self) -> str | None:
        """手改配置让开房卡落在没有登记房间的地图时，自动改到第一张有房间的地图。"""
        if self.config is None or not self.config.is_keycard:
            return None
        keycard_maps = [name for name in MAPS if name in self._keycard_maps()]
        if not keycard_maps or self.config.map_name in keycard_maps:
            return None
        previous = self.config.map_name
        self.config.map_name = keycard_maps[0]
        return previous

    def _fill_room_list(self) -> None:
        """按分图策略的地图顺序列出房间，每张未选房间的地图默认选中首个房间。"""
        if self.config is None:
            return
        if self.config.is_rally:
            target_maps = self.config.rally_keycard_maps
        else:
            target_maps = (self.config.map_name,)
        groups = {
            map_id: [(room.room_id, room.name) for room in self._rooms if room.map_id == map_id]
            for map_id in target_maps
        }
        ids = {room_id for rooms in groups.values() for room_id, _name in rooms}
        stored = self.config.keycard_rooms
        selected = [room_id for room_id in stored if room_id in ids]
        for rooms in groups.values():
            if rooms and not any(room_id in selected for room_id, _name in rooms):
                selected.append(rooms[0][0])
        if self.config.uses_keycard and selected and selected != stored:
            self.config.keycard_rooms = selected
        hint = '每局开 1 个，剩卡多的先开'
        self.room_card.setContent(f'每张地图至少选 1 个房间。{hint}' if len(groups) > 1 else hint)
        self.room_list.set_rooms(groups, selected, self._room_spawns())

    def _room_spawns(self) -> dict[str, str]:
        """各房间开启了入口段的出生点，用顿号连起来；读不到路线时返回空，列表就不显示出生点。"""
        try:
            catalog = BagelRouteStore(self.ctx).load_catalog()
        except (OSError, ValueError, BagelRouteConfigError):
            log.error('贝果设置页读取房间出生点失败', exc_info=True)
            return {}
        difficulty = self.config.run_difficulty if self.config is not None else KEYCARD_DIFFICULTY
        is_rally = self.config is not None and self.config.is_rally
        spawns: dict[str, str] = {}
        for room in self._rooms:
            selection = catalog.keycard_selection(room.room_id)
            names = [
                spawn.name for spawn in catalog.spawns
                if spawn.appears_in(difficulty, rally=is_rally)
                and selection.entries.get(spawn.spawn_id) is not None
            ]
            if names:
                spawns[room.room_id] = '、'.join(names)
        return spawns

    def _on_rally_modes_changed(self, modes: dict[str, tuple[str, ...]]) -> None:
        """保存拉力模式各图策略，并同步开房卡区域与启动检查。"""
        if not self._config_loaded or self.config is None:
            return
        self.config.rally_map_modes = modes
        self._refresh_target()

    def _on_entry_changed(self, entry_name: str) -> None:
        """点击四张调查入口卡之一：拉力直接切 rally（保留单图难度），单图切地图并按房间能力选搜刮方式。"""
        if not self._config_loaded or self.config is None:
            return
        if entry_name == self.config.entry_map_name:
            return
        if entry_name == MAP_RALLY:
            self.config.mode = MODE_RALLY
            self._refresh_target()
            return
        was_rally = self.config.is_rally
        target_mode = self._last_single_mode if was_rally else self.config.mode
        # 城郊没有内置单图跑刀路线。仅切入时优先开房卡，加载配置时尊重已选的跑刀。
        if entry_name not in self._keycard_maps():
            target_mode = MODE_RUN
        elif entry_name == MAP_OUTSKIRTS:
            target_mode = MODE_KEYCARD
        self.config.map_name = entry_name
        self.config.mode = target_mode
        self._refresh_target()

    def _on_strategy_changed(self, strategy: str) -> None:
        """单图下切换跑刀或开房卡。"""
        if not self._config_loaded or self.config is None or self.config.is_rally:
            return
        if strategy == MODE_KEYCARD and self.config.map_name not in self._keycard_maps():
            return
        self.config.mode = strategy
        self._refresh_target()

    def _on_rooms_changed(self, room_ids: list[str]) -> None:
        """保存已选房间并刷新启动检查。"""
        if not self._config_loaded or self.config is None or not room_ids:
            return
        self.config.keycard_rooms = room_ids
        self._refresh_status()

    def _on_difficulty_changed(self, difficulty: str) -> None:
        """保存跑刀难度。雅努斯幻境选困难或常规时提醒切换路线。开房卡与拉力固定高危，不写入。"""
        if not self._config_loaded or self.config is None or self.config.is_keycard or self.config.is_rally:
            return
        self.config.difficulty = difficulty
        self._refresh_target()
        if self.config.map_name == MAP_JANUS and difficulty in (DIFFICULTY_HARD, DIFFICULTY_NORMAL):
            dialog = NonHazardNoticeDialog(self.window())
            dialog.exec()
            dialog.deleteLater()

    def _make_pickup_cards(self, parent: QWidget) -> list[QWidget]:
        """带什么：蓝图优先、低出货跳过、低优先级物品。"""
        self.blueprint_priority: SettingSwitch = SettingSwitch('蓝图优先', parent)
        self.skip_low_yield: SettingSwitch = SettingSwitch('低出货跳过', parent)
        self.blueprint_priority.state_changed.connect(self._refresh_low_priority)
        self.skip_low_yield.state_changed.connect(self._refresh_summaries)
        blueprint_card = _row_card(
            FluentIcon.DOCUMENT, '蓝图优先', '安全箱优先放蓝图', parent, [self.blueprint_priority],
        )
        skip_card = _row_card(
            FluentIcon.FILTER, '低出货跳过',
            '机械保险箱和数据机箱 ≤ 3 格，其余任意容器 ≤ 1 格',
            parent, [self.skip_low_yield],
        )
        return [blueprint_card, skip_card, self._make_low_priority_card(parent)]

    def _make_low_priority_card(self, parent: QWidget) -> SimpleCardWidget:
        """低优先级物品：顶部选方案，下方直接展示默认范围或自定义品质阶梯。"""
        self.low_priority_selector: SchemeSelector = SchemeSelector('低优先级物品方案', parent)
        self.low_priority_selector.state_changed.connect(self._on_low_priority_mode_changed)
        self.low_priority_default: QWidget
        self.low_priority_default, _ = _default_item_scope(parent, DEFAULT_LOW_PRIORITY_ITEMS)
        self.low_priority_custom: QWidget
        self.low_priority_custom, custom = _group_body(parent, _ROW_TEXT_LEFT)
        custom.setSpacing(10)
        hint = CaptionLabel(
            '点击品质字母可选中或取消。',
            self.low_priority_custom,
        )
        hint.setWordWrap(True)
        custom.addWidget(hint)
        self.low_priority_ladders: dict[str, QualityLadder] = {}
        for name in LOW_PRIORITY_TYPES:
            ladder = QualityLadder(name, self.low_priority_custom)
            ladder.quality_clicked.connect(
                lambda quality, item_type=name: self._on_low_priority_clicked(item_type, quality)
            )
            self.low_priority_ladders[name] = ladder
        custom.addWidget(ladder_flow(list(self.low_priority_ladders.values()), self.low_priority_custom))
        card, _header = _panel_card(
            FluentIcon.UNPIN, '低优先级物品', '先放背包，安全箱有空位再放入', parent,
            [self.low_priority_selector], [self.low_priority_default, self.low_priority_custom],
        )
        return card

    def _low_priority_items(self) -> dict[str, tuple[str, ...]]:
        """已保存的低优先级物品；手改成非对象时按空处理，启动校验会拦下。"""
        value = {} if self.config is None else self.config.low_priority_items
        return dict(value) if type(value) is dict else {}

    def _low_priority_summary(self) -> str:
        """只列实际生效的品质，蓝图优先时不展示暂时停用的蓝图规则。"""
        config = self.config
        if config is None:
            return '未设置'
        if config.low_priority_mode == CLEAN_MODE_CUSTOM and type(config.low_priority_items) is not dict:
            return '未设置'
        items = config.active_low_priority_items
        names = [name for name in LOW_PRIORITY_TYPES if items.get(name)]
        if not names:
            return '未设置'
        if len(names) > 2:
            return f'{len(names)} 类'
        return '、'.join(f'{name} {_quality_text(items[name])}' for name in names)

    def _blueprint_locked(self) -> bool:
        """蓝图优先开启时，蓝图一行不可选。"""
        return self.config is not None and self.config.blueprint_priority is True

    def _refresh_low_priority(self) -> None:
        """按方案显示或隐藏品质选择，刷新各类型的选中品质和状态摘要。"""
        custom = self.low_priority_selector.currentRouteKey() == CLEAN_MODE_CUSTOM
        self.low_priority_custom.setVisible(custom)
        self.low_priority_default.setVisible(not custom)
        items = self._low_priority_items()
        for name, ladder in self.low_priority_ladders.items():
            locked = name == LOW_PRIORITY_BLUEPRINT and self._blueprint_locked()
            ladder.setEnabled(not locked)
            if locked:
                ladder.set_state((), '蓝图优先已开')
                continue
            qualities = items.get(name, ())
            ladder.set_state(qualities, _quality_text(qualities) if qualities else '不限制')
        self._refresh_summaries()

    def _on_low_priority_mode_changed(self, user_changed: bool) -> None:
        """只有用户主动切到自定义且从未保存名单时才填入默认方案。"""
        if (
            user_changed
            and self._config_loaded
            and self.config is not None
            and self.low_priority_selector.currentRouteKey() == CLEAN_MODE_CUSTOM
            and 'low_priority_items' not in self.config.data
        ):
            self.config.low_priority_items = dict(DEFAULT_LOW_PRIORITY_ITEMS)
        self._refresh_low_priority()

    def _on_low_priority_clicked(self, item_type: str, quality: str) -> None:
        """选中或取消一个品质，整份保存。"""
        if not self._config_loaded or self.config is None:
            return
        items = self._low_priority_items()
        items[item_type] = _toggled(items.get(item_type, ()), quality)
        # 旧配置用非空名单表示自定义，先保存方案，清掉最后一项后仍停在自定义。
        self.config.low_priority_mode = CLEAN_MODE_CUSTOM
        self.config.low_priority_items = items
        self._refresh_low_priority()

    def _make_stop_cards(self, parent: QWidget) -> list[QWidget]:
        """失败保护：连续失败上限。"""
        self.failure_count: CountSpinBox = CountSpinBox(1, 10, parent)
        self.failure_count.setAccessibleName('连续失败次数')
        self.failure_count.valueChanged.connect(lambda _value: self._refresh_summaries())
        return [_row_card(
            FluentIcon.HISTORY, '连续失败上限', '成功一局后清零',
            parent, [self.failure_count, BodyLabel('次', parent)],
        )]

    def _is_warehouse_sell(self) -> bool:
        """当前是否选中「批量出售」。"""
        return self.sell_mode_selector.currentRouteKey() == SELL_MODE_WAREHOUSE

    def _make_sale_cards(self, parent: QWidget) -> list[QWidget]:
        """卖什么：出售方式（仅卖本局 / 批量出售）、批量出售间隔与出售范围；开关在主设置页「运行设置」里。"""
        self.sell_mode_selector: ChoiceSegment = ChoiceSegment(
            [(mode.value.value, mode.value.ui_text) for mode in BagelSellMode], '出售方式', parent,
        )
        self.sell_mode_selector.setFixedWidth(200)
        self.sell_mode_selector.set_value(SELL_MODE_SAFE)
        self.sell_mode_selector.currentItemChanged.connect(self._on_sell_mode_changed)
        self.sale_mode_card: SettingCardBase = _row_card(
            FluentIcon.SYNC, '出售方式', BagelSellMode.SAFE.value.desc, parent, [self.sell_mode_selector],
        )
        self.sell_interval: CountSpinBox = CountSpinBox(1, 999, parent)
        self.sell_interval.setAccessibleName('出售间隔')
        self.sell_interval.valueChanged.connect(lambda _value: self._refresh_clean_options())
        self.sale_interval_card: SettingCardBase = _row_card(
            FluentIcon.HISTORY,
            '出售间隔',
            '满仓或最后一局结束时会自动补卖',
            parent,
            [BodyLabel('每入仓', parent), self.sell_interval, BodyLabel('次批量出售一次', parent)],
            _ROW_INDENT,
        )
        self.clean_mode: SchemeSelector = SchemeSelector('出售方案', parent)
        self.clean_mode.state_changed.connect(self._on_clean_mode_changed)
        self.default_scope: QWidget = self._make_default_scope(parent)
        self.custom_scope: QWidget = self._make_custom_scope(parent)
        self.warehouse_default_scope: QWidget = self._make_warehouse_default_scope(parent)
        self.warehouse_custom_scope: QWidget = self._make_warehouse_custom_scope(parent)
        self.sale_scope_card: SimpleCardWidget
        self.sale_scope_card, _ = _panel_card(
            FluentIcon.TAG, '出售范围', '', parent,
            [self.clean_mode],
            [self.default_scope, self.custom_scope, self.warehouse_default_scope, self.warehouse_custom_scope],
        )
        self.sale_disabled_card: SettingCardBase = _row_card(
            FluentIcon.TAG, '自动出售已关闭', '在主设置页「运行设置」中开启后可配置出售方式与范围', parent, [],
        )
        self.craft_disk_card: SimpleCardWidget = self._make_craft_disk_card(parent)
        return [
            self.sale_mode_card,
            self.sale_interval_card,
            self.sale_scope_card,
            self.sale_disabled_card,
            self.craft_disk_card,
        ]

    def _make_inline_notice(self, parent: QWidget, text: str) -> QWidget:
        """卡片内联单行警告条，仅冲突时显示。"""
        row = QWidget(parent)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(_ROW_TEXT_LEFT, 8, 16, 8)
        layout.setSpacing(8)
        icon = IconWidget(InfoBarIcon.WARNING, row)
        icon.setFixedSize(14, 14)
        layout.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        label = CaptionLabel(text, row)
        label.setWordWrap(True)
        label.setTextColor('#805000', '#e9c986')
        layout.addWidget(label, 1)
        row.setVisible(False)
        return row

    def _make_craft_disk_card(self, parent: QWidget) -> SimpleCardWidget:
        """卖什么分组底部的自动合成卡片（与自动出售解耦，关闭自动出售时仍可独立开关）。"""
        card = SimpleCardWidget(parent)
        card.setBorderRadius(6)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        title = _KEY_NAMES['auto_craft_disk']
        self.auto_craft_disk: SettingSwitch = SettingSwitch(title, card)
        self.auto_craft_disk.state_changed.connect(self._refresh_craft_disk_state)
        header = _row_card(
            FluentIcon.TILES,
            title,
            f'每入仓 {CRAFT_DISK_TRIGGER_COUNT} 张数据存盘，一键领取、一键合成高速盘（消耗齿轮硬币），自动出售用完的红数据存盘',
            card,
            [self.auto_craft_disk],
        )
        header.paintEvent = lambda _event: None
        layout.addWidget(header)
        self.craft_disk_notice_sep: GroupSeparator = GroupSeparator(card)
        self.craft_disk_notice_sep.setVisible(False)
        layout.addWidget(self.craft_disk_notice_sep)
        self.craft_disk_sell_notice: QWidget = self._make_inline_notice(
            card, usage.CRAFT_DISK_SELL_INLINE_NOTICE,
        )
        self.craft_disk_keycard_notice: QWidget = self._make_inline_notice(
            card, usage.CRAFT_DISK_KEYCARD_INLINE_NOTICE,
        )
        layout.addWidget(self.craft_disk_sell_notice)
        layout.addWidget(self.craft_disk_keycard_notice)
        return card

    def _refresh_craft_disk_notices(self) -> None:
        """按当前配置刷新自动合成卡片的两条冲突提醒；无冲突时隐藏。"""
        sell_conflict = self.config is not None and usage.craft_disk_sell_conflict(self.config)
        keycard_conflict = self.config is not None and usage.craft_disk_keycard_conflict(self.config)
        self.craft_disk_sell_notice.setVisible(sell_conflict)
        self.craft_disk_keycard_notice.setVisible(keycard_conflict)
        self.craft_disk_notice_sep.setVisible(sell_conflict or keycard_conflict)

    def _refresh_craft_disk_state(self) -> None:
        """自动合成开关切换后刷新冲突提醒、摘要胶囊与启动检查。"""
        self._refresh_craft_disk_notices()
        self._refresh_summaries()
        self._refresh_status()

    def _make_default_scope(self, parent: QWidget) -> QWidget:
        """仅卖本局默认方案：展示默认出售的本局物品与明确不卖的范围。"""
        widget, column = _default_item_scope(parent, DEFAULT_SELL_ITEMS)
        label = QualityHintLabel(
            '不卖：', 'Z', ' 品质、装备、战术道具、蓝图、门禁卡、数据存盘', widget,
        )
        label.setWordWrap(True)
        column.addWidget(label)
        return widget

    def _make_custom_scope(self, parent: QWidget) -> QWidget:
        """仅卖本局按物品类型显示可选品质。"""
        widget, layout = _group_body(parent, _ROW_TEXT_LEFT)
        layout.setSpacing(10)
        layout.addWidget(CaptionLabel('点击品质字母可选中或取消。', widget))
        self.sale_ladders: dict[str, QualityLadder] = {}
        for name in SELL_TYPES:
            ladder = QualityLadder(name, widget)
            ladder.quality_clicked.connect(
                lambda quality, item_type=name: self._on_sale_clicked(item_type, quality)
            )
            self.sale_ladders[name] = ladder
        layout.addWidget(ladder_flow(list(self.sale_ladders.values()), widget))
        self.sale_validation: BodyLabel = BodyLabel(widget)
        self.sale_validation.setWordWrap(True)
        self.sale_validation.setTextColor('#a4262c', '#f0b6bb')
        layout.addWidget(self.sale_validation)
        self.sale_warning: CaptionLabel = CaptionLabel(widget)
        self.sale_warning.setWordWrap(True)
        self.sale_warning.setTextColor('#805000', '#e9c986')
        layout.addWidget(self.sale_warning)
        return widget

    def _make_warehouse_default_scope(self, parent: QWidget) -> QWidget:
        """批量出售（旧版）默认方案：两步仓库快速选择步骤表与保留说明。"""
        widget, column = _group_body(parent, _ROW_TEXT_LEFT)
        column.setSpacing(10)
        table = QGridLayout()
        table.setHorizontalSpacing(16)
        table.setVerticalSpacing(10)
        table.setColumnStretch(1, 1)
        table.setColumnStretch(2, 1)
        for index, title in enumerate(('执行顺序', '物品类型', '品质')):
            table.addWidget(CaptionLabel(title, widget), 0, index)
        for row, (types, qualities) in enumerate(DEFAULT_CLEAN_STEPS, start=1):
            table.addWidget(CaptionLabel(f'第 {row} 步', widget), row, 0)
            labels = tuple(f'{name}（{CLEAN_TYPE_NOTES[name]}）' if name in CLEAN_TYPE_NOTES else name for name in types)
            table.addWidget(tag_row(labels, widget), row, 1)
            table.addWidget(tag_row(qualities, widget), row, 2)
        column.addLayout(table)
        label = QualityHintLabel(
            '不卖：金色蓝图、', 'Z', ' 品质、装备、战术道具、门禁卡、数据存盘', widget,
        )
        label.setWordWrap(True)
        column.addWidget(label)
        return widget

    def _make_warehouse_custom_scope(self, parent: QWidget) -> QWidget:
        """批量出售（旧版）自定义方案：六类仓库快速选择品质阶梯、合并步数与风险警告。"""
        widget, layout = _group_body(parent, _ROW_TEXT_LEFT)
        layout.setSpacing(10)
        layout.addWidget(CaptionLabel('点击品质字母可选中或取消。', widget))
        self.warehouse_sale_ladders: dict[str, QualityLadder] = {}
        for name in CLEAN_TYPES:
            ladder = QualityLadder(name, widget, CLEAN_TYPE_NOTES.get(name, ''))
            ladder.quality_clicked.connect(
                lambda quality, item_type=name: self._on_warehouse_sale_clicked(item_type, quality)
            )
            self.warehouse_sale_ladders[name] = ladder
        layout.addWidget(ladder_flow(list(self.warehouse_sale_ladders.values()), widget))
        self.warehouse_sale_steps_hint: CaptionLabel = CaptionLabel(widget)
        self.warehouse_sale_steps_hint.setWordWrap(True)
        layout.addWidget(self.warehouse_sale_steps_hint)
        self.warehouse_sale_validation: BodyLabel = BodyLabel(widget)
        self.warehouse_sale_validation.setWordWrap(True)
        self.warehouse_sale_validation.setTextColor('#a4262c', '#f0b6bb')
        layout.addWidget(self.warehouse_sale_validation)
        self.warehouse_sale_warning: CaptionLabel = CaptionLabel(widget)
        self.warehouse_sale_warning.setWordWrap(True)
        self.warehouse_sale_warning.setTextColor('#805000', '#e9c986')
        layout.addWidget(self.warehouse_sale_warning)
        return widget

    def _sell_items(self) -> dict[str, tuple[str, ...]]:
        """当前仅卖本局自定义出售范围；手改成非对象时按空处理，启动校验会拦下。"""
        value = {} if self.config is None else self.config.sell_items
        return dict(value) if type(value) is dict else {}

    def _warehouse_clean_steps(self) -> list[BagelCleanStep]:
        """当前批量出售自定义步骤；格式异常时返回空，启动校验会拦下。"""
        if self.config is None:
            return []
        try:
            return self.config.clean_steps
        except ValueError:
            return []

    def _on_sell_mode_changed(self, mode: str) -> None:
        """批量出售会处理已有库存，必须先确认再写配置。"""
        if not self._config_loaded or self.config is None or mode == self.config.sell_mode:
            return
        if mode == SELL_MODE_WAREHOUSE:
            dialog = MessageBox(
                '切换到批量出售？',
                '将出售整个仓库中符合条件的物品。',
                self.window(),
            )
            dialog.contentLabel.setTextColor('#a4262c', '#f0b6bb')
            dialog.yesButton.setText('切换到批量出售')
            dialog.cancelButton.setText('保留仅卖本局')
            dialog.cancelButton.setFocus()
            accepted = dialog.exec()
            dialog.deleteLater()
            if not accepted:
                self.sell_mode_selector.set_value(self.config.sell_mode)
                return
        self.config.sell_mode = mode
        self._on_clean_mode_changed(True)

    def _on_clean_mode_changed(self, user_changed: bool) -> None:
        """只有用户主动切到自定义且对应方式从未保存范围时才填入默认方案。"""
        if (
            user_changed
            and self._config_loaded
            and self.config is not None
            and self.clean_mode.currentRouteKey() == CLEAN_MODE_CUSTOM
        ):
            if self._is_warehouse_sell():
                if 'clean_steps' not in self.config.data:
                    # 新建仓库步骤前先初始化本局范围，避免把新配置当作旧版迁移。
                    if 'sell_items' not in self.config.data:
                        self.config.sell_items = dict(DEFAULT_SELL_ITEMS)
                    self.config.clean_steps = [
                        BagelCleanStep(types, qualities) for types, qualities in DEFAULT_CLEAN_STEPS
                    ]
            elif 'sell_items' not in self.config.data and 'clean_steps' not in self.config.data:
                self.config.sell_items = dict(DEFAULT_SELL_ITEMS)
        self._refresh_clean_options()

    def _on_sale_clicked(self, item_type: str, quality: str) -> None:
        """仅卖本局模式：选中或取消一个出售品质，整份保存到 ``sell_items``。"""
        if not self._config_loaded or self.config is None:
            return
        items = self._sell_items()
        items[item_type] = _toggled(items.get(item_type, ()), quality)
        self.config.sell_items = items
        self._refresh_clean_options()

    def _on_warehouse_sale_clicked(self, item_type: str, quality: str) -> None:
        """批量出售模式：选中或取消一个品质，再按品质合并成步骤保存到 ``clean_steps``。"""
        if not self._config_loaded or self.config is None:
            return
        # 首次编辑仓库步骤之前冻结升级时继承的本局范围，避免新增仓库筛选扩大本局出售范围。
        if 'sell_items' not in self.config.data:
            self.config.sell_items = self._sell_items()
        sets = {name: group.qualities for group in scope_groups(self._warehouse_clean_steps()) for name in group.types}
        sets[item_type] = _toggled(sets.get(item_type, ()), quality)
        self.config.clean_steps = scope_groups([
            BagelCleanStep((name,), qualities) for name, qualities in sets.items() if qualities
        ])
        self._refresh_clean_options()

    def _sale_messages(self, *, warehouse: bool) -> tuple[str, list[str]]:
        """与正式启动共用自定义范围校验，提醒只列出实际可能出售的物品。"""
        if self.config is None:
            return '', []
        try:
            self.config.validate_sale_scope(warehouse=warehouse)
        except EmptySaleScopeError:
            return '还没选要卖的品质，无法启动', []
        except ValueError:
            return '出售范围不完整，无法启动。重新点选品质或改用默认', []
        items = sell_items_from_steps(self._warehouse_clean_steps()) if warehouse else self._sell_items()
        return '', usage.sale_warnings(items, warehouse=warehouse, uses_keycard=self.config.uses_keycard)

    def _refresh_clean_options(self) -> None:
        """刷新出售区的可见部分、各类型阶梯与提示，再刷新摘要和启动检查。"""
        enabled = self.auto_clean_switch.isChecked()
        warehouse = self._is_warehouse_sell()
        custom = self.clean_mode.currentRouteKey() == CLEAN_MODE_CUSTOM
        self.sale_mode_card.setVisible(enabled)
        self.sale_mode_card.setContent(
            BagelSellMode.WAREHOUSE.value.desc if warehouse else BagelSellMode.SAFE.value.desc
        )
        self.sale_interval_card.setVisible(enabled and warehouse)
        self.sale_scope_card.setVisible(enabled)
        self.sale_disabled_card.setVisible(not enabled)
        self.craft_disk_card.setVisible(True)
        self.default_scope.setVisible(not warehouse and not custom)
        self.custom_scope.setVisible(not warehouse and custom)
        self.warehouse_default_scope.setVisible(warehouse and not custom)
        self.warehouse_custom_scope.setVisible(warehouse and custom)

        uses_keycard = self.config is not None and self.config.uses_keycard
        keep_label = '开房卡不卖'

        items = self._sell_items()
        for name, ladder in self.sale_ladders.items():
            qualities = items.get(name, ())
            keep = uses_keycard and name in KEYCARD_KEEP_TYPES
            ladder.setEnabled(not keep)
            if keep:
                ladder.set_state((), keep_label)
            else:
                warn = 'Z' in qualities or (name in usage.WARN_FROM_S and 'S' in qualities)
                ladder.set_state(qualities, _sale_text(qualities), warn=warn)
        validation, warnings = self._sale_messages(warehouse=False)
        self.sale_validation.setText(validation)
        self.sale_validation.setVisible(bool(validation))
        self.sale_warning.setText('\n'.join(warnings))
        self.sale_warning.setVisible(bool(warnings))

        steps = self._warehouse_clean_steps()
        groups = scope_groups(steps)
        sets = {name: group.qualities for group in groups for name in group.types}
        for name, ladder in self.warehouse_sale_ladders.items():
            qualities = sets.get(name, ())
            keep = uses_keycard and name in KEYCARD_KEEP_TYPES
            ladder.setEnabled(not keep)
            if keep:
                ladder.set_state((), keep_label)
            else:
                warn = 'Z' in qualities or (name in ('其他', '门禁卡') and 'S' in qualities)
                ladder.set_state(qualities, _sale_text(qualities), warn=warn)
        w_validation, w_warnings = self._sale_messages(warehouse=True)
        hint = ''
        if self.config is not None and warehouse and custom and not w_validation:
            count = len(self.config.clean_filter_groups())
            hint = f'仓库批量出售将执行 {count} 步' if count else '开房卡不卖门禁卡，本次没有可执行的出售步骤'
        self.warehouse_sale_steps_hint.setText(hint)
        self.warehouse_sale_steps_hint.setVisible(bool(hint))
        self.warehouse_sale_validation.setText(w_validation)
        self.warehouse_sale_validation.setVisible(bool(w_validation))
        self.warehouse_sale_warning.setText('\n'.join(w_warnings))
        self.warehouse_sale_warning.setVisible(bool(w_warnings))
        previous_error = self._sale_error
        self._sale_error = enabled and custom and bool(w_validation if warehouse else validation)
        self._refresh_craft_disk_notices()
        self._refresh_summaries()
        self._refresh_status()
        if self._sale_error and not previous_error:
            self._reveal_sale_error()

    def _is_key_modified(self, key: str) -> bool:
        """判断单个策略键是否偏离默认；仅卖本局模式下忽略隐藏的出售间隔。"""
        assert self.config is not None
        if key == 'sell_interval' and not self.config.is_warehouse_sell:
            return False
        return getattr(self.config, key) != STRATEGY_DEFAULTS[key]

    def _modified(self, keys: tuple[str, ...]) -> int:
        """``keys`` 里与默认值不同的设置个数。"""
        assert self.config is not None
        return sum(self._is_key_modified(key) for key in keys)

    def _refresh_summaries(self) -> None:
        """刷新自动出售行、高级设置入口与二级页、三个分组和页头的摘要与状态胶囊。"""
        if self.config is None:
            return
        config = self.config
        count = len(config.watched_red_names)
        self.watch_button.setText(f'关注列表（{count}）' if count else '关注列表')
        self.watch_button.setToolTip(
            '选择获得时单独提醒的物品。'
            if config.read_red_names
            else '开启出红记录与提醒后，获得所选物品会单独提醒。'
        )
        enabled = config.auto_clean_warehouse is True
        craft_tag = f' · 满 {CRAFT_DISK_TRIGGER_COUNT} 盘自动管理' if config.auto_craft_disk is True else ''
        if enabled:
            scope = '自定义范围' if config.clean_mode == CLEAN_MODE_CUSTOM else '默认范围'
            if config.is_warehouse_sell:
                sale_summary = f'每入仓 {config.sell_interval} 次批量出售 · {scope}{craft_tag}'
            else:
                sale_summary = f'仅卖本局 · {scope}{craft_tag}'
        else:
            sale_summary = f'只入仓，不出售{craft_tag}'
        self.sale_card.setContent(sale_summary)
        self.sale_section.set_summary('出售范围未设置完整，无法启动' if self._sale_error else sale_summary)
        blueprint = '开' if config.blueprint_priority else '关'
        skip = '开' if config.skip_low_yield else '关'
        self.pickup_section.set_summary(
            f'蓝图优先 {blueprint} · 低出货跳过 {skip} · 低优先级物品 {self._low_priority_summary()}'
        )
        self.stop_section.set_summary(f'连续失败 {config.max_consecutive_failures} 次后结束')
        changed: list[str] = []
        for section, keys, name in (
            (self.pickup_section, _PICKUP_KEYS, '带什么'),
            (self.sale_section, _SALE_KEYS, '卖什么'),
            (self.stop_section, _STOP_KEYS, '失败保护'),
        ):
            count = self._modified(keys)
            section.set_modified_count(count)
            if count:
                changed.append(name)
        if self._sale_error:
            self.advanced_entry.summary.set_full_text('卖什么配置未完成，点击进入修改')
        elif changed:
            self.advanced_entry.summary.set_full_text(f'{"、".join(changed)}有改动')
        else:
            self.advanced_entry.summary.set_full_text('带什么 · 卖什么 · 失败保护')
        advanced_modified = self._modified(_ADVANCED_KEYS)
        self.advanced_entry.pill.set_modified_count(advanced_modified)
        self.advanced_page_pill.set_modified_count(advanced_modified)
        self.advanced_page_hint.setVisible(bool(changed))
        self.advanced_page_hint.setText('、'.join(changed))
        for button, keys in self._reset_buttons:
            button.setVisible(self._modified(keys) > 0)
        total = self._modified(_TRACKED_KEYS)
        if total:
            self.page_pill.set_state(f'已修改 {total} 项', 'warn')
        else:
            self.page_pill.set_state('默认设置', 'ok')

    def _make_reset_button(self, parent: QWidget, keys: tuple[str, ...], text: str = '恢复默认') -> HyperlinkButton:
        """「恢复默认」按钮：把 ``keys`` 里改过的设置改回 ``STRATEGY_DEFAULTS``；没有改动时隐藏。"""
        button = HyperlinkButton(parent)
        button.setText(text)
        button.clicked.connect(lambda: self._reset_keys(keys))
        button.setVisible(False)
        self._reset_buttons.append((button, keys))
        return button

    def _reset_keys(self, keys: tuple[str, ...]) -> None:
        """把 ``keys`` 里改过的设置改回默认；一次改多项时先确认。改完重新载入页面。"""
        if not self._config_loaded or self.config is None:
            return
        config = self.config
        changed = [key for key in keys if self._is_key_modified(key)]
        if not changed:
            return
        if len(changed) > 1:
            box = MessageBox(
                '恢复默认设置',
                f'将以下 {len(changed)} 项改回默认：{"、".join(_KEY_NAMES[key] for key in changed)}。\n'
                '自定义的选择会保留。',
                self.window(),
            )
            if not box.exec():
                return
        for key in changed:
            setattr(config, key, STRATEGY_DEFAULTS[key])
        self.init_config()

    def _edit_watched_names(self) -> None:
        """仅在确认后写回打开弹窗时的账号与应用组。"""
        config = self.config
        if not self._config_loaded or config is None:
            return
        dialog = _WatchDialog(self.window(), config.watched_red_names)
        try:
            if dialog.exec() and self._config_loaded and self.config is config:
                config.watched_red_names = dialog.selected_names()
                self._refresh_summaries()
        finally:
            dialog.deleteLater()

    def _show_usage(self) -> None:
        """在主窗口内打开说明，不启动任何游戏操作。"""
        dialog = _UsageDialog(self.window())
        dialog.exec()
        dialog.deleteLater()

    def _open_route_editor(self) -> None:
        """启动或复用本机路线编辑器服务，并在系统默认浏览器中打开。"""
        from .route_web_editor import acquire_route_editor

        try:
            editor = acquire_route_editor(self.ctx)
            url = editor.start()
        except (OSError, ValueError, RuntimeError) as error:
            log.error('打开贝果路线编辑器失败', exc_info=True)
            MessageBox('无法打开路线编辑器', str(error), self.window()).exec()
            return
        if self._route_editor is not editor:
            if self._route_editor is not None:
                with suppress(RuntimeError, TypeError):
                    self._route_editor.data_changed.disconnect(
                        self._on_route_editor_data_changed,
                    )
            self._route_editor = editor
            editor.data_changed.connect(self._on_route_editor_data_changed)
        if not editor.open_in_browser():
            app = QApplication.instance()
            if isinstance(app, QApplication):
                app.clipboard().setText(url)
            MessageBox(
                '无法自动打开浏览器',
                f'已将路线编辑器地址复制到剪贴板，请手动粘贴到浏览器打开：\n{url}',
                self.window(),
            ).exec()
            return
        InfoBar.success(
            title='已在浏览器打开路线编辑器',
            content='保存或切换路线后，设置页会自动刷新启动检查。',
            isClosable=True,
            position=InfoBarPosition.TOP_RIGHT,
            duration=4000,
            parent=self.window(),
        )

    def _on_route_editor_data_changed(self) -> None:
        """浏览器路线编辑器变更路线或开启选择后，实时刷新设置页状态。"""
        if not self._config_loaded or self.config is None:
            return
        self._read_rooms()
        self._refresh_target()

    def on_interface_shown(self) -> None:
        """进入页面后初始化布局并绑定当前账号和应用组。"""
        super().on_interface_shown()
        self._init_layout()
        self.init_config()

    def on_interface_hidden(self) -> None:
        """离开设置页时解除雷达状态与告警订阅。"""
        if self._init:
            self.radar_section.disconnect_manager()
        super().on_interface_hidden()

    def closeEvent(self, event: QCloseEvent) -> None:
        """关闭页面时断开宝箱雷达管理器信号，避免残留回调。"""
        if self._init:
            self.radar_section.disconnect_manager()
        super().closeEvent(event)

    def init_config(self) -> None:
        """加载时阻断保存信号，旧的异步加载由适配器代次机制丢弃。"""
        self._config_loaded = False
        self._page_stack.setEnabled(False)
        bindings = (
            (self.blueprint_priority, 'blueprint_priority'),
            (self.skip_low_yield, 'skip_low_yield'),
            (self.failure_count, 'max_consecutive_failures'),
            (self.sell_interval, 'sell_interval'),
            (self.auto_craft_disk, 'auto_craft_disk'),
            (self.auto_clean_switch, 'auto_clean_warehouse'),
            (self.read_red_names, 'read_red_names'),
            (self.clean_mode, 'clean_mode'),
            (self.low_priority_selector, 'low_priority_mode'),
            (self.keycard_reserve, 'keycard_reserve'),
            (self.auto_buy_keycard, 'auto_buy_keycard'),
            (self.buy_keycard_limit, 'buy_keycard_limit'),
        )
        # 先解除所有旧绑定，连同尚未执行的异步加载一起作废。
        for control, _ in bindings:
            control.setEnabled(False)
            control.init_with_adapter(None)
        previous_config = self.config
        self.radar_section.unbind_config()
        self.config = None
        config = self.ctx.run_context.get_config(
            app_id=APP_ID,
            instance_idx=self.ctx.current_instance_idx,
            group_id=self.group_id,
        )
        self.radar_section.manager.bind(config.radar_owner)
        rounds = config.max_success_rounds
        try:
            config.check_success_rounds(rounds)
        except ValueError:
            self.radar_section.manager.bind(None)
            self._page_stack.hide()
            self._config_error.show()
            return
        self.config = config
        if previous_config is not self.config:
            self._last_single_mode = MODE_RUN
        problem = self.config.stored_mode_map_problem()
        if problem is not None:
            # 手改配置写进了不认识的值：把界面按默认显示的值写回，启动校验才放行。
            log.warning('贝果设置：%s，已改回 %s · %s', problem, self.config.mode, self.config.map_name)
            self.config.mode = self.config.mode
            self.config.map_name = self.config.map_name
        self._read_rooms()
        previous = self._fit_keycard_map()
        if previous is not None:
            # 开房卡存了一张没有房间的地图（手改配置）：改到第一张有房间的地图。
            log.warning('贝果设置：开房卡没有%s的房间，已改到 %s', previous, self.config.map_name)
        self._normalize_time_settings()
        sell_mode = self.config.get('sell_mode', DEFAULT_SELL_MODE)
        if type(sell_mode) is not str or sell_mode not in SELL_MODES:
            self.config.sell_mode = DEFAULT_SELL_MODE
            log.warning('贝果设置：出售方式无法识别，已改回「仅卖本局」')
        # 切换账号或应用组时，不能把上一个账号的目标带到「不限局数」的输入框中。
        self.success_count.setValue(rounds or 1)
        self.success_count.setEnabled(rounds != 0)
        (self.limit_rounds if rounds else self.unlimited_rounds).setChecked(True)
        self.sell_mode_selector.set_value(self.config.sell_mode)
        for control, field in bindings:
            control.init_with_adapter(get_prop_adapter(self.config, field))
        self._refresh_target()
        self._refresh_low_priority()
        self.radar_section.load_config(self.config)
        self._config_loaded = True
        self._sync_time_cards()
        self._config_error.hide()
        self._page_stack.setEnabled(True)
        self._page_stack.show()
