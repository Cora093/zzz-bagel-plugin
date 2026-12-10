from __future__ import annotations

import re
from html import escape
from typing import TYPE_CHECKING

from one_dragon.utils import os_utils
from one_dragon.utils.log_utils import log
from one_dragon_qt.services.app_setting.app_setting_provider import GroupIdMixin
from one_dragon_qt.utils.config_utils import get_prop_adapter
from one_dragon_qt.widgets.base_interface import BaseInterface
from one_dragon_qt.widgets.fast_scroll_area import FastScrollArea
from one_dragon_qt.widgets.setting_card.setting_card_base import SettingCardBase
from PySide6.QtCore import QEvent, QSize, Qt, QTimer
from PySide6.QtGui import QCloseEvent, QKeyEvent, QMouseEvent, QResizeEvent
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    FluentIcon,
    FluentIconBase,
    HyperlinkButton,
    IconWidget,
    ImageLabel,
    InfoBarIcon,
    MessageBox,
    MessageBoxBase,
    PopUpAniStackedWidget,
    PushButton,
    ScrollArea,
    SimpleCardWidget,
    StrongBodyLabel,
    SubtitleLabel,
    TransparentPushButton,
)
from qfluentwidgets.components.settings.expand_setting_card import GroupSeparator

from .. import usage
from ..config import (
    STRATEGY_DEFAULTS,
    BagelCleanMode,
    BagelCleanStep,
    BagelDifficulty,
    BagelMap,
    BagelMode,
)
from ..const import APP_ID
from ..defs import (
    CLEAN_MODE_CUSTOM,
    CLEAN_QUALITIES,
    CLEAN_TYPE_NOTES,
    CLEAN_TYPES,
    DEFAULT_CLEAN_STEPS,
    DEFAULT_LOW_PRIORITY_ITEMS,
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
    MAP_JANUS,
    MODE_DEFAULT_MAPS,
    MODE_DIFFICULTIES,
    MODE_KEYCARD,
    MODE_RUN,
    PLUGIN_DIR,
)
from ..route.route_store import BagelRouteConfigError, BagelRouteStore
from .setting_widgets import (
    AutoSaleSwitch,
    CardsOutSelector,
    ChoiceSegment,
    CountSpinBox,
    ModeChoiceCard,
    NavigationEntryCard,
    QualityHintLabel,
    QualityLadder,
    RoomCheckList,
    SchemeSelector,
    SettingSwitch,
    StatePill,
    ladder_flow,
    scope_groups,
    tag_row,
)

if TYPE_CHECKING:
    from zzz_od.context.zzz_context import ZContext

    from ..config import BagelConfig
    from ..route.route_model import BagelKeycardRoom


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
    """转义使用说明正文，把 `**…**` 渲染为粗体，并把反馈入口网址做成可点击的链接。"""
    url = usage.ISSUES_URL
    html = _BOLD_PATTERN.sub(r'<b>\1</b>', escape(body))
    return html.replace(url, f'<a href="{url}">{url}</a>')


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
            text.setOpenExternalLinks(True)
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
    """非高危难度路线切换提示弹窗，带 10 秒强制阅读倒计时。"""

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
        self.remaining_seconds: int = 10
        self.yesButton.setEnabled(False)
        self.yesButton.setText(f'确定 ({self.remaining_seconds}s)')

        self.timer: QTimer = QTimer(self)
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
_SALE_KEYS: tuple[str, ...] = ('sell_interval', 'clean_mode')
_STOP_KEYS: tuple[str, ...] = ('max_consecutive_failures',)
"""高级设置里各分组对照 ``STRATEGY_DEFAULTS`` 判断「已修改」的配置键。"""
_ADVANCED_KEYS: tuple[str, ...] = (*_PICKUP_KEYS, *_SALE_KEYS, *_STOP_KEYS)
"""「高级设置」入口和二级页面统计的配置键：三组合计。"""
_TRACKED_KEYS: tuple[str, ...] = ('auto_clean_warehouse', *_ADVANCED_KEYS)
"""页头「已修改 N 项」统计的配置键：高级设置三组，加上平铺在外面的自动出售开关。"""
_KEY_NAMES: dict[str, str] = {
    'auto_clean_warehouse': '自动出售',
    'blueprint_priority': '蓝图优先',
    'low_priority_mode': '低优先级物品',
    'skip_low_yield': '低出货跳过',
    'sell_interval': '出售间隔',
    'clean_mode': '出售范围',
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


def _section_header(
    title: str, parent: QWidget, reset_button: HyperlinkButton, first: bool = False,
) -> tuple[QWidget, StatePill]:
    """二级页面分组标题行：左侧标题，右侧恢复默认按钮与状态胶囊。"""
    widget = QWidget(parent)
    row = QHBoxLayout(widget)
    row.setContentsMargins(2, 4 if first else 14, 0, 4)
    row.setSpacing(8)
    row.addWidget(StrongBodyLabel(title, widget))
    row.addStretch(1)
    row.addWidget(reset_button)
    pill = StatePill(widget)
    row.addWidget(pill)
    return widget, pill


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


def _set_pill(pill: StatePill, modified: int) -> None:
    """有设置与默认值不同时显示「已修改 N」，否则显示「默认」。"""
    if modified:
        pill.set_state(f'已修改 {modified}', 'warn')
    else:
        pill.set_state('默认', 'ok')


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
        self._rooms: list[BagelKeycardRoom] = []
        """开房卡房间清单；房间清单随插件发布，打开设置页时读一次。"""
        self._reset_buttons: list[tuple[HyperlinkButton, tuple[str, ...]]] = []
        """各处「恢复默认」按钮和它负责的配置键；有改动时才显示。"""

    def _init_layout(self) -> None:
        """构建双页栈：主设置页 + 高级设置二级页。"""
        if self._init:
            return
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._page_stack: PopUpAniStackedWidget = PopUpAniStackedWidget(self)
        self._page_stack.aniFinished.connect(self._reset_page_positions)
        self.main_page, self.main_scroll = _scroll_page(self._make_main_content(), self._page_stack)
        self.advanced_page, self.advanced_scroll = _scroll_page(
            self._make_advanced_content(),
            self._page_stack,
            top_widget=self._make_advanced_header(),
        )
        self._page_stack.addWidget(self.main_page, deltaX=-40, deltaY=0)
        self._page_stack.addWidget(self.advanced_page, deltaX=80, deltaY=0)
        layout.addWidget(self._page_stack)
        self._refresh_clean_options()
        self._init = True

    def _make_main_content(self) -> QWidget:
        """主设置页：页头卡、启动检查、目标、开房卡、运行、高级设置入口。"""
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(self._make_header(widget))
        layout.addSpacing(6)
        self.start_check: _StartCheckCard = _StartCheckCard(widget)
        layout.addWidget(self.start_check)
        layout.addWidget(_group_title('目标', None, widget))
        for card in self._make_target_cards(widget):
            layout.addWidget(card)
        self.keycard_title: QWidget = _group_title('开房卡', None, widget)
        layout.addWidget(self.keycard_title)
        for card in self._make_keycard_cards(widget):
            layout.addWidget(card)
        layout.addWidget(_group_title('运行', None, widget))
        for card in self._make_run_cards(widget):
            layout.addWidget(card)
        layout.addWidget(_group_title('高级', None, widget))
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
        self.advanced_back_button: PushButton = PushButton(FluentIcon.RETURN, '返回', card)
        self.advanced_back_button.setToolTip('返回贝果计划设置 (Alt+Left)')
        self.advanced_back_button.setAccessibleName('返回贝果计划设置')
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
        self.advanced_page_hint: CaptionLabel = CaptionLabel('贝果计划 / 高级设置 · 带什么、卖什么、失败保护', card)
        self.advanced_page_hint.setWordWrap(True)
        text.addWidget(self.advanced_page_hint)
        row.addLayout(text, 1)
        return card

    def _make_advanced_content(self) -> QWidget:
        """高级设置二级页内容：带什么、卖什么、失败保护全部平铺展示，无三级页面。"""
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        pickup_header, self.pickup_pill = _section_header(
            '带什么', widget, self._make_reset_button(widget, _PICKUP_KEYS), first=True,
        )
        layout.addWidget(pickup_header)
        for card in self._make_pickup_cards(widget):
            layout.addWidget(card)
        self.sale_section_header, self.sale_pill = _section_header(
            '卖什么', widget, self._make_reset_button(widget, _SALE_KEYS),
        )
        layout.addWidget(self.sale_section_header)
        for card in self._make_sale_cards(widget):
            layout.addWidget(card)
        stop_header, self.stop_pill = _section_header(
            '失败保护', widget, self._make_reset_button(widget, _STOP_KEYS),
        )
        layout.addWidget(stop_header)
        for card in self._make_stop_cards(widget):
            layout.addWidget(card)
        layout.addStretch(1)
        return widget

    def _make_header(self, parent: QWidget) -> QWidget:
        """页头卡：封面、标题和状态胶囊、作用范围，右侧是使用说明与路线编辑器入口。"""
        card = SimpleCardWidget(parent)
        card.setBorderRadius(8)
        row = QHBoxLayout(card)
        row.setContentsMargins(20, 16, 20, 16)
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
        title.setSpacing(10)
        title.addWidget(SubtitleLabel('贝果计划', card))
        self.page_pill: StatePill = StatePill(card)
        title.addWidget(self.page_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        title.addWidget(self._make_reset_button(card, _TRACKED_KEYS, '全部恢复默认'), 0, Qt.AlignmentFlag.AlignVCenter)
        title.addStretch(1)
        text.addLayout(title)
        self.page_hint: CaptionLabel = CaptionLabel(card)
        self.page_hint.setWordWrap(True)
        text.addWidget(self.page_hint)
        row.addLayout(text, 1)
        help_button = TransparentPushButton('使用说明', card)
        help_button.clicked.connect(self._show_usage)
        row.addWidget(help_button, 0, Qt.AlignmentFlag.AlignTop)
        feedback_button = HyperlinkButton(usage.ISSUES_URL, '反馈与建议', card)
        feedback_button.setToolTip('到 GitHub 提 issue，反馈问题或提功能建议')
        row.addWidget(feedback_button, 0, Qt.AlignmentFlag.AlignTop)
        # 路线编辑器依赖源码目录与网页资源，打包运行时没有这些文件，只在源码模式提供入口。
        if os_utils.run_in_exe():
            hint_row = QHBoxLayout()
            hint_row.setContentsMargins(0, 0, 0, 0)
            hint_row.setSpacing(6)
            icon = IconWidget(InfoBarIcon.INFORMATION, card)
            icon.setFixedSize(16, 16)
            hint_row.addWidget(icon)
            hint_row.addWidget(CaptionLabel('集成启动器暂不支持路线编辑器。', card))
            hint_widget = QWidget(card)
            hint_widget.setLayout(hint_row)
            hint_widget.setFixedHeight(help_button.sizeHint().height())
            row.addWidget(hint_widget, 0, Qt.AlignmentFlag.AlignTop)
        else:
            editor_button = PushButton('打开路线编辑器', card)
            editor_button.clicked.connect(self._open_route_editor)
            row.addWidget(editor_button, 0, Qt.AlignmentFlag.AlignTop)
        return card

    def is_advanced_page(self) -> bool:
        """当前是否位于高级设置二级页面。"""
        return self._init and self._page_stack.currentWidget() is self.advanced_page

    def _reset_page_positions(self) -> None:
        """动画结束或中断后归零页面坐标，防止连续点击造成水平偏移。"""
        self.main_page.move(0, 0)
        self.advanced_page.move(0, 0)

    def _show_page(self, page: QWidget, animate: bool = True) -> None:
        """切换主设置页与高级设置二级页。"""
        if self._page_stack.currentWidget() is page:
            return
        if animate and self.isVisible():
            page.move(0, 0)
            self._page_stack.setCurrentWidget(page, duration=180)
        else:
            self._page_stack.setAnimationEnabled(False)
            self._page_stack.setCurrentWidget(page)
            self._page_stack.setAnimationEnabled(True)
            self._reset_page_positions()

    def _open_advanced_page(self) -> None:
        """进入高级设置二级页面；若自定义出售存在拦截错误，自动滚到错误提示处。"""
        self._show_page(self.advanced_page, animate=True)
        self.advanced_scroll.verticalScrollBar().setValue(0)
        if self._has_sale_error():
            QTimer.singleShot(0, self._scroll_to_sale_error)

    def _scroll_to_sale_error(self) -> None:
        """等二级页完成布局后，将自定义出售的拦截提示滚入可视区域。"""
        if not self.is_advanced_page() or not self._has_sale_error():
            return
        content = self.advanced_scroll.widget()
        if content is not None:
            content.adjustSize()
        self.advanced_scroll.ensureWidgetVisible(self.sale_validation, 0, 24)

    def _close_advanced_page(self) -> None:
        """从高级设置二级页面返回主设置页。"""
        self._show_page(self.main_page, animate=True)

    def changeEvent(self, event: QEvent) -> None:
        """从宿主页面栈弹出时重置回主设置页，下次打开从一级页开始。"""
        super().changeEvent(event)
        if event.type() == QEvent.Type.ParentChange and self.parent() is None and self._init:
            self._show_page(self.main_page, animate=False)
            self.main_scroll.verticalScrollBar().setValue(0)
            self.advanced_scroll.verticalScrollBar().setValue(0)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        """在高级设置页支持 Alt+Left 返回主设置页。"""
        if (
            self.is_advanced_page()
            and event.key() == Qt.Key.Key_Left
            and bool(event.modifiers() & Qt.KeyboardModifier.AltModifier)
        ):
            self._close_advanced_page()
            event.accept()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        """在高级设置页支持鼠标侧键返回主设置页。"""
        if self.is_advanced_page() and event.button() == Qt.MouseButton.BackButton:
            self._close_advanced_page()
            event.accept()
            return
        super().mousePressEvent(event)


    def _make_target_cards(self, parent: QWidget) -> list[QWidget]:
        """目标：两张模式选择卡，地图和难度各一行。"""
        modes = QWidget(parent)
        row = QHBoxLayout(modes)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self.mode_cards: dict[str, ModeChoiceCard] = {
            MODE_RUN: ModeChoiceCard(MODE_RUN, FluentIcon.GAME, BagelMode.RUN.value.ui_text, modes),
            MODE_KEYCARD: ModeChoiceCard(MODE_KEYCARD, FluentIcon.HOME, BagelMode.KEYCARD.value.ui_text, modes),
        }
        for key, card in self.mode_cards.items():
            card.clicked.connect(lambda value=key: self._on_mode_changed(value))
            row.addWidget(card, 1)
        self.map_segment: ChoiceSegment = ChoiceSegment(
            [(item.value.value, item.value.ui_text) for item in BagelMap], '地图', parent,
        )
        self.difficulty_segment: ChoiceSegment = ChoiceSegment(
            [(item.value.value, item.value.ui_text) for item in BagelDifficulty], '挑战难度', parent,
        )
        self.difficulty_fixed: BodyLabel = BodyLabel(KEYCARD_DIFFICULTY, parent)
        self.map_card: SettingCardBase = _row_card(FluentIcon.GLOBE, '地图', '', parent, [self.map_segment])
        self.difficulty_card: SettingCardBase = _row_card(
            FluentIcon.SPEED_HIGH, '挑战难度', '', parent, [self.difficulty_fixed, self.difficulty_segment],
        )
        self.map_segment.currentItemChanged.connect(self._on_map_changed)
        self.difficulty_segment.currentItemChanged.connect(self._on_difficulty_changed)
        return [modes, self.map_card, self.difficulty_card]

    def _make_run_cards(self, parent: QWidget) -> list[QWidget]:
        """运行：成功次数、自动出售开关，以及自动出售开启时的库存提醒。"""
        self.success_count: CountSpinBox = CountSpinBox(0, 1000, parent)
        self.success_count.setAccessibleName('成功局数上限')
        success_card = _row_card(
            FluentIcon.COMPLETED, '成功局数上限', '0 为不限', parent, [self.success_count],
        )
        self.auto_clean_switch: AutoSaleSwitch = AutoSaleSwitch(parent)
        self.auto_clean_switch.state_changed.connect(self._refresh_clean_options)
        self.sale_card: SettingCardBase = _row_card(FluentIcon.TAG, '自动出售', ' ', parent, [self.auto_clean_switch])
        return [success_card, self.sale_card]

    def _make_keycard_cards(self, parent: QWidget) -> list[QWidget]:
        """开房卡：房间、每个房间保留张数、可用卡用完后结束或自动购买。只在开房卡模式显示。"""
        room_card = _row_card(FluentIcon.HOME, '房间', '每局开 1 个，剩卡多的先开', parent, [])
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
            FluentIcon.LIBRARY, '每个房间保留', '保留的卡不会用掉；0 为全部用掉',
            parent, [self.keycard_reserve, BodyLabel('张', parent)],
        )
        self.auto_buy_keycard: CardsOutSelector = CardsOutSelector(parent)
        self.auto_buy_keycard.state_changed.connect(self._refresh_buy_keycard_options)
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
            room_card, self.room_list_card, reserve_card, self.buy_card, self.buy_limit_card,
        ]
        """只在开房卡模式显示的行。"""
        return self.keycard_cards

    def _refresh_buy_keycard_options(self) -> None:
        """开房卡且选了自动购买时才显示「本次最多买」，说明随选项变。"""
        buy = self.auto_buy_keycard.is_buy()
        self.buy_limit_card.setVisible(buy and self.config is not None and self.config.is_keycard)
        self.buy_card.setContent(f'每次补到 {KEYCARD_TOPUP} 张可用' if buy else '不再去这个房间，全部用完时结束')

    def _refresh_target(self) -> None:
        """按配置刷新模式、地图、难度的选中与置灰，开房卡行的显示，以及启动检查。"""
        if self.config is None:
            return
        mode = self.config.mode
        is_keycard = self.config.is_keycard
        maps = self._allowed_maps()
        difficulties = MODE_DIFFICULTIES[mode] if is_keycard else self.config.map_difficulties
        all_maps = tuple(item.value.value for item in BagelMap)
        keycard_maps = tuple(name for name in all_maps if name in {room.map_id for room in self._rooms})
        for key, card in self.mode_cards.items():
            card.set_selected(key == mode)
            card_maps = keycard_maps if key == MODE_KEYCARD else all_maps
            card.set_content(BagelMode.KEYCARD.value.desc if key == MODE_KEYCARD else BagelMode.RUN.value.desc, (
                ' / '.join(card_maps or (MODE_DEFAULT_MAPS[key],)),
                ' / '.join(MODE_DIFFICULTIES[key]) if len(MODE_DIFFICULTIES[key]) > 1 else f'固定{MODE_DIFFICULTIES[key][0]}',
            ))
        self.map_segment.set_value(self.config.map_name)
        self.difficulty_segment.set_value(self.config.run_difficulty)
        disabled = [item.value.value for item in BagelMap if item.value.value not in maps]
        map_reason = f'{"、".join(disabled)}还没有开房卡房间' if disabled else ''
        self.map_segment.set_allowed(maps, map_reason)
        self.keycard_title.setVisible(is_keycard)
        if is_keycard:
            self.map_card.setContent('只能选有开房卡房间的地图')
        else:
            self.map_card.setContent('')
        self.difficulty_segment.set_allowed(difficulties, f'{self.config.map_name}可选{"、".join(difficulties)}')
        self.difficulty_segment.setVisible(not is_keycard)
        self.difficulty_fixed.setVisible(is_keycard)
        difficulty = self.config.run_difficulty
        value = DIFFICULTY_RECOMMENDED_VALUES[difficulty]
        self.difficulty_card.setContent(f'推荐装备价值 {value}')
        for card in self.keycard_cards:
            card.setVisible(is_keycard)
        self._refresh_buy_keycard_options()
        # 出售阶梯随模式变：开房卡不卖门禁卡。这里会顺带刷新启动检查。
        self._refresh_clean_options()

    def _refresh_status(self) -> None:
        """重算启动检查：路线或房间就绪、非高危换路线提醒、自定义出售的问题。"""
        if self.config is None:
            return
        items: list[tuple[str, str]] = []
        if self.config.is_keycard:
            items.extend(self._keycard_check())
        else:
            items.append(self._run_route_check())
            if self.config.map_name == MAP_JANUS and self.config.difficulty != DIFFICULTY_HAZARD:
                items.append((
                    'warn',
                    NON_HAZARD_ROUTE_HINT,
                ))
        if self.auto_clean_switch.isChecked() and self.clean_mode.currentRouteKey() == CLEAN_MODE_CUSTOM:
            validation, warnings = self._sale_messages(self.config.clean_steps)
            if validation:
                items.append(('error', f'自动出售：{validation}'))
            items.extend(('warn', f'自动出售：{text}') for text in warnings)
        self.start_check.set_items(items)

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

    def _allowed_maps(self) -> tuple[str, ...]:
        """当前模式能选的地图：跑刀可选全部地图，开房卡只能选登记了房间的地图。

        一个房间都读不到时，开房卡只放开默认地图，启动检查会报出具体原因。
        """
        all_maps = tuple(item.value.value for item in BagelMap)
        if self.config is None or not self.config.is_keycard:
            return all_maps
        room_maps = {room.map_id for room in self._rooms}
        maps = tuple(name for name in all_maps if name in room_maps)
        return maps or (MODE_DEFAULT_MAPS[MODE_KEYCARD],)

    def _fit_map(self) -> str | None:
        """所选地图不在当前模式能选的范围内时，改成第一张能选的地图。

        Returns:
            改动前的地图；没有改动时返回 None。
        """
        if self.config is None:
            return None
        maps = self._allowed_maps()
        previous = self.config.map_name
        if previous in maps:
            return None
        self.config.map_name = maps[0]
        return previous

    def _fill_room_list(self) -> None:
        """房间列表只列所选地图的房间。开房卡模式下去掉不在这张图上的已选房间，都去掉时选第一个，有变化就保存。"""
        if self.config is None:
            return
        rooms = [(room.room_id, room.name) for room in self._rooms if room.map_id == self.config.map_name]
        ids = [room_id for room_id, _name in rooms]
        stored = self.config.keycard_rooms
        selected = [room_id for room_id in stored if room_id in ids]
        if not selected and ids:
            selected = [ids[0]]
        if self.config.is_keycard and selected and selected != stored:
            self.config.keycard_rooms = selected
        self.room_list.set_rooms(rooms, selected, self._room_spawns())

    def _room_spawns(self) -> dict[str, str]:
        """各房间开启了入口段的出生点，用顿号连起来；读不到路线时返回空，列表就不显示出生点。"""
        try:
            catalog = BagelRouteStore(self.ctx).load_catalog()
        except (OSError, ValueError, BagelRouteConfigError):
            log.error('贝果设置页读取房间出生点失败', exc_info=True)
            return {}
        spawns: dict[str, str] = {}
        for room in self._rooms:
            selection = catalog.keycard_selection(room.room_id)
            names = [spawn.name for spawn in catalog.spawns if selection.entries.get(spawn.spawn_id) is not None]
            if names:
                spawns[room.room_id] = '、'.join(names)
        return spawns

    def _on_mode_changed(self, mode: str) -> None:
        """切换模式；切到开房卡时，所选地图没有房间就跳到第一张有房间的地图。"""
        if not self._config_loaded or self.config is None:
            return
        self.config.mode = mode
        self._fit_map()
        self._fill_room_list()
        self._refresh_target()

    def _on_map_changed(self, map_name: str) -> None:
        """保存地图；开房卡模式下房间列表跟着换成这张图的房间。"""
        if not self._config_loaded or self.config is None:
            return
        self.config.map_name = map_name
        self._fill_room_list()
        self._refresh_target()

    def _on_rooms_changed(self, room_ids: list[str]) -> None:
        """保存已选房间并刷新启动检查。"""
        if not self._config_loaded or self.config is None or not room_ids:
            return
        self.config.keycard_rooms = room_ids
        self._refresh_status()

    def _on_difficulty_changed(self, difficulty: str) -> None:
        """保存跑刀难度；选困难或常规时弹出 10 秒倒计时路线切换提醒。开房卡固定高危，不写入。"""
        if not self._config_loaded or self.config is None or self.config.is_keycard:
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
            '出货格数少的容器不搜：机械保险箱和数据机箱 3 格以内，公文包 1 格',
            parent, [self.skip_low_yield],
        )
        return [blueprint_card, skip_card, self._make_low_priority_card(parent)]

    def _make_low_priority_card(self, parent: QWidget) -> SimpleCardWidget:
        """低优先级物品：顶部选方案，下方直接展示默认范围或自定义品质阶梯。"""
        self.low_priority_selector: SchemeSelector = SchemeSelector('低优先级物品方案', parent)
        self.low_priority_selector.state_changed.connect(self._on_low_priority_mode_changed)
        self.low_priority_default: QWidget
        self.low_priority_default, default = _group_body(parent, _ROW_TEXT_LEFT)
        default_label = CaptionLabel('默认：' + '；'.join(
            f'{name} {_quality_text(qualities)}' for name, qualities in DEFAULT_LOW_PRIORITY_ITEMS.items()
        ), self.low_priority_default)
        default_label.setWordWrap(True)
        default.addWidget(default_label)
        self.low_priority_custom: QWidget
        self.low_priority_custom, custom = _group_body(parent, _ROW_TEXT_LEFT)
        custom.setSpacing(10)
        hint = CaptionLabel(
            '选中的物品先进背包，最后安全箱有空位再放入。点字母选中或取消。',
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
            FluentIcon.UNPIN, '低优先级物品', '不挤占安全箱', parent,
            [self.low_priority_selector], [self.low_priority_default, self.low_priority_custom],
        )
        return card

    def _low_priority_items(self) -> dict[str, tuple[str, ...]]:
        """已保存的低优先级物品；手改成非对象时按空处理，启动校验会拦下。"""
        value = {} if self.config is None else self.config.low_priority_items
        return dict(value) if type(value) is dict else {}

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
            FluentIcon.HISTORY, '连续失败上限', '连续失败到上限就结束；成功一局清零',
            parent, [self.failure_count, BodyLabel('次', parent)],
        )]

    def _make_sale_cards(self, parent: QWidget) -> list[QWidget]:
        """卖什么：出售间隔与出售范围；自动出售关闭时显示提示卡。开关在主设置页「运行」里。"""
        self.sell_interval: CountSpinBox = CountSpinBox(1, 999, parent)
        self.sell_interval.setAccessibleName('出售间隔')
        self.sell_interval.valueChanged.connect(lambda _value: self._refresh_clean_options())
        self.sell_interval_card: SettingCardBase = _row_card(
            FluentIcon.SYNC, '出售间隔', '失败局带回物品也计入', parent,
            [BodyLabel('每入仓', parent), self.sell_interval, BodyLabel('次批量出售一次', parent)],
        )
        self.clean_mode: SchemeSelector = SchemeSelector('出售方案', parent)
        self.clean_mode.state_changed.connect(self._on_clean_mode_changed)
        self.default_scope: QWidget = self._make_default_scope(parent)
        self.custom_scope: QWidget = self._make_custom_scope(parent)
        self.sale_scope_card: SimpleCardWidget
        self.sale_scope_header: SettingCardBase
        self.sale_scope_card, self.sale_scope_header = _panel_card(
            FluentIcon.TAG, '出售范围', '', parent,
            [self.clean_mode], [self.default_scope, self.custom_scope],
        )
        self.sale_disabled_card: SettingCardBase = _row_card(
            FluentIcon.TAG, '自动出售已关闭', '在主设置页「运行」中开启后可配置出售间隔与范围', parent, [],
        )
        return [self.sell_interval_card, self.sale_scope_card, self.sale_disabled_card]

    def _make_default_scope(self, parent: QWidget) -> QWidget:
        """默认方案：一张步骤表和一行保留说明，步骤与实际出售共用业务常量。"""
        widget, column = _group_body(parent, _ROW_TEXT_LEFT)
        table = QGridLayout()
        table.setHorizontalSpacing(16)
        table.setVerticalSpacing(12)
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
            '不卖：金色蓝图、', 'Z', ' 品质、装备、战术道具、门禁卡', widget,
        )
        label.setWordWrap(True)
        column.addWidget(label)
        return widget

    def _make_custom_scope(self, parent: QWidget) -> QWidget:
        """自定义出售：每种类型一排品质阶梯，下面是无法启动的原因和风险提示。"""
        widget, layout = _group_body(parent, _ROW_TEXT_LEFT)
        layout.setSpacing(10)
        hint = CaptionLabel(
            '点字母选中或取消', widget,
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.sale_ladders: dict[str, QualityLadder] = {}
        for name in CLEAN_TYPES:
            ladder = QualityLadder(name, widget, CLEAN_TYPE_NOTES.get(name, ''))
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

    def _on_clean_mode_changed(self, user_changed: bool) -> None:
        """只有用户主动切到自定义且从未保存步骤时才填入默认方案。"""
        if (
            user_changed
            and self._config_loaded
            and self.config is not None
            and self.clean_mode.currentRouteKey() == CLEAN_MODE_CUSTOM
            and 'clean_steps' not in self.config.data
        ):
            self.config.clean_steps = [BagelCleanStep(types, qualities) for types, qualities in DEFAULT_CLEAN_STEPS]
        self._refresh_clean_options()

    def _on_sale_clicked(self, item_type: str, quality: str) -> None:
        """选中或取消一个品质，再按品质合并成步骤保存。"""
        if not self._config_loaded or self.config is None:
            return
        sets = {name: group.qualities for group in scope_groups(self.config.clean_steps) for name in group.types}
        sets[item_type] = _toggled(sets.get(item_type, ()), quality)
        self.config.clean_steps = scope_groups([
            BagelCleanStep((name,), qualities) for name, qualities in sets.items() if qualities
        ])
        self._refresh_clean_options()

    def _sale_messages(self, steps: list[BagelCleanStep]) -> tuple[str, list[str]]:
        """自定义出售的提示：无法启动的原因（没有就是空串），以及会卖红色物品或蓝图的警告。"""
        incomplete = [
            str(index + 1)
            for index, step in enumerate(steps)
            if not step.types or not step.qualities
        ]
        if incomplete:
            validation = '出售范围不完整，无法启动。重新点选品质或改用默认'
        elif not steps:
            validation = '还没选要卖的品质，无法启动'
        else:
            validation = ''
        protected = KEYCARD_KEEP_TYPES if self.config is not None and self.config.is_keycard else ()

        def sells(name: str, quality: str) -> bool:
            return name not in protected and any(name in step.types and quality in step.qualities for step in steps)

        warnings: list[str] = []
        z_types = '、'.join(name for name in CLEAN_TYPES if sells(name, 'Z'))
        if z_types:
            warnings.append(f'红色（Z）「{z_types}」会被出售，请注意确认。')
        # 「其他」类型包含蓝图：S 品质为金色蓝图，Z 品质为红色蓝图。
        blueprint_colors = '和'.join(
            color for quality, color in (('S', '金色'), ('Z', '红色'))
            if sells('其他', quality)
        )
        if blueprint_colors:
            warnings.append(f'{blueprint_colors}蓝图会被出售，请注意确认。')
        return validation, warnings

    def _has_sale_error(self) -> bool:
        """自动出售为自定义模式且存在拦截启动的配置问题。"""
        return (
            self.config is not None
            and self.auto_clean_switch.isChecked()
            and self.clean_mode.currentRouteKey() == CLEAN_MODE_CUSTOM
            and bool(self._sale_messages(self.config.clean_steps)[0])
        )

    def _refresh_clean_options(self) -> None:
        """刷新出售区的可见部分、各类型阶梯与提示，再刷新摘要和启动检查。"""
        enabled = self.auto_clean_switch.isChecked()
        custom = self.clean_mode.currentRouteKey() == CLEAN_MODE_CUSTOM
        self.sell_interval_card.setVisible(enabled)
        self.sale_scope_card.setVisible(enabled)
        self.sale_disabled_card.setVisible(not enabled)
        self.sale_scope_header.setContent(
            BagelCleanMode.CUSTOM.value.desc if custom else '按默认两步方案出售，保留金色蓝图'
        )
        self.default_scope.setVisible(not custom)
        self.custom_scope.setVisible(custom)
        steps = [] if self.config is None else self.config.clean_steps
        sets = {name: group.qualities for group in scope_groups(steps) for name in group.types}
        is_keycard = self.config is not None and self.config.is_keycard
        for name, ladder in self.sale_ladders.items():
            qualities = sets.get(name, ())
            keep = is_keycard and name in KEYCARD_KEEP_TYPES
            ladder.setEnabled(not keep)
            if keep:
                # 不显示已存的品质：填色会被读成「要卖」。切回跑刀时恢复显示。
                ladder.set_state((), '开房卡模式不卖')
            else:
                ladder.set_state(qualities, _sale_text(qualities), warn='Z' in qualities)
        validation, warnings = self._sale_messages(steps)
        self.sale_validation.setText(validation)
        self.sale_validation.setVisible(bool(validation))
        self.sale_warning.setText('\n'.join(warnings))
        self.sale_warning.setVisible(bool(warnings))
        self._refresh_summaries()
        self._refresh_status()

    def _modified(self, keys: tuple[str, ...]) -> int:
        """``keys`` 里与默认值不同的设置个数。"""
        assert self.config is not None
        return sum(getattr(self.config, key) != STRATEGY_DEFAULTS[key] for key in keys)

    def _refresh_summaries(self) -> None:
        """刷新自动出售行、高级设置入口与二级页、三个分组和页头的摘要与状态胶囊。"""
        if self.config is None:
            return
        config = self.config
        enabled = config.auto_clean_warehouse is True
        if enabled:
            scope = '自定义范围' if config.clean_mode == CLEAN_MODE_CUSTOM else '默认范围'
            self.sale_card.setContent(f'每入仓 {config.sell_interval} 次批量出售一次 · {scope}')
        else:
            self.sale_card.setContent('只入仓，不出售')
        changed: list[str] = []
        for pill, keys, name in (
            (self.pickup_pill, _PICKUP_KEYS, '带什么'),
            (self.sale_pill, _SALE_KEYS, '卖什么'),
            (self.stop_pill, _STOP_KEYS, '失败保护'),
        ):
            count = self._modified(keys)
            _set_pill(pill, count)
            if count:
                changed.append(name)
        sale_error = self._has_sale_error()
        if sale_error:
            self.advanced_entry.summary.set_full_text('卖什么配置未完成，点击进入修改')
        elif changed:
            self.advanced_entry.summary.set_full_text(f'{"、".join(changed)}有改动')
        else:
            self.advanced_entry.summary.set_full_text('带什么 · 卖什么 · 失败保护　一般不用改')
        advanced_modified = self._modified(_ADVANCED_KEYS)
        _set_pill(self.advanced_entry.pill, advanced_modified)
        _set_pill(self.advanced_page_pill, advanced_modified)
        if changed:
            self.advanced_page_hint.setText(f'贝果计划 / 高级设置 · {"、".join(changed)}有改动')
        else:
            self.advanced_page_hint.setText('贝果计划 / 高级设置 · 带什么、卖什么、失败保护')
        for button, keys in self._reset_buttons:
            button.setVisible(self._modified(keys) > 0)
        total = self._modified(_TRACKED_KEYS)
        if total:
            self.page_pill.set_state(f'已修改 {total} 项', 'warn')
            self.page_hint.setText('按账号和应用组分别保存。')
        else:
            self.page_pill.set_state('默认设置', 'ok')
            self.page_hint.setText('按账号和应用组分别保存。默认设置可直接随一条龙运行。')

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
        changed = [key for key in keys if getattr(config, key) != STRATEGY_DEFAULTS[key]]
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

    def _show_usage(self) -> None:
        """在主窗口内打开说明，不启动任何游戏操作。"""
        dialog = _UsageDialog(self.window())
        dialog.exec()
        dialog.deleteLater()

    def _open_route_editor(self) -> None:
        """打开网页版路线编辑器；录制与写盘由 Python 负责。关闭后刷新启动检查。"""
        from .route_web_editor import BagelRouteEditor

        try:
            editor = BagelRouteEditor(self.ctx, self.window())
        except (OSError, ValueError) as error:
            log.error('打开贝果路线编辑器失败', exc_info=True)
            MessageBox('无法打开路线编辑器', str(error), self.window()).exec()
            return
        editor.exec()
        editor.deleteLater()
        self._fill_room_list()
        self._refresh_status()

    def on_interface_shown(self) -> None:
        """进入页面后初始化布局并绑定当前账号和应用组。"""
        super().on_interface_shown()
        self._init_layout()
        self.init_config()

    def init_config(self) -> None:
        """加载时阻断保存信号，旧的异步加载由适配器代次机制丢弃。"""
        self._config_loaded = False
        self.config = self.ctx.run_context.get_config(
            app_id=APP_ID,
            instance_idx=self.ctx.current_instance_idx,
            group_id=self.group_id,
        )
        self.blueprint_priority.init_with_adapter(
            get_prop_adapter(self.config, 'blueprint_priority'),
        )
        self.skip_low_yield.init_with_adapter(
            get_prop_adapter(self.config, 'skip_low_yield'),
        )
        problem = self.config.stored_mode_map_problem()
        if problem is not None:
            # 手改配置写进了不认识的值：把界面按默认显示的值写回，启动校验才放行。
            log.warning('贝果设置：%s，已改回 %s · %s', problem, self.config.mode, self.config.map_name)
            self.config.mode = self.config.mode
            self.config.map_name = self.config.map_name
        self._read_rooms()
        previous = self._fit_map()
        if previous is not None:
            # 开房卡存了一张没有房间的地图（手改配置）：改到第一张有房间的地图。
            log.warning('贝果设置：开房卡没有%s的房间，已改到 %s', previous, self.config.map_name)
        self._fill_room_list()
        for control, field in (
            (self.success_count, 'max_success_rounds'),
            (self.failure_count, 'max_consecutive_failures'),
            (self.sell_interval, 'sell_interval'),
            (self.auto_clean_switch, 'auto_clean_warehouse'),
            (self.clean_mode, 'clean_mode'),
            (self.low_priority_selector, 'low_priority_mode'),
            (self.keycard_reserve, 'keycard_reserve'),
            (self.auto_buy_keycard, 'auto_buy_keycard'),
            (self.buy_keycard_limit, 'buy_keycard_limit'),
        ):
            control.setEnabled(False)
            control.init_with_adapter(get_prop_adapter(self.config, field))
        self._refresh_target()
        self._refresh_low_priority()
        self._config_loaded = True
