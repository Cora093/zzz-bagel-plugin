"""插件自有白名单局外复位：仅在明确识别的已知局外页逐层退回贝果主页面或大世界。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from one_dragon.base.operation.operation_node import operation_node
from one_dragon.utils.log_utils import log

from ..vision.keycard_pack import PACK_CLOSE_POS
from ..vision.screen import warehouse_sale_state
from .buy_keycard import DIALOG_HEADER_RECT, GAIN_TITLE_RECT, SHOP_BACK_POS
from .open_compendium import count_compendium_tabs
from .operation import (
    SETTLE_NOTICE_SCREENS,
    BagelOperation,
    is_context_paused,
    is_context_stopped,
)

if TYPE_CHECKING:
    from one_dragon.base.geometry.rectangle import Rect
    from one_dragon.base.operation.operation_round_result import OperationRoundResult
    from zzz_od.context.zzz_context import ZContext


class BagelBackToHome(BagelOperation):
    """按插件已知页面白名单逐层关闭/返回，回到贝果主页面或普通大世界。

    - 绝不调用主仓 ``BackToNormalWorld``；
    - 绝不点击任何「确认」按钮或加量按钮；
    - 命中战斗、入场确认、结算仓库、出售态、获得弹窗或任何未知画面时零点击立即停止；
    - 每次点击后等待新截图核验页面推进，结束时必须在新截图上确认已落地到目标安全页。
    """

    STATUS_AT_HOME: str = '已回到贝果主页面'
    STATUS_AT_WORLD: str = '已回到大世界'
    TIMEOUT_SECONDS: float = 18.0
    MAX_STEPS: int = 6
    MAX_CLICKS_PER_LAYER: int = 2
    STEP_SETTLE_SECONDS: float = 2.0
    TRANSITION_WAIT_SECONDS: float = 2.5

    def __init__(
        self,
        ctx: ZContext,
        *,
        allow_normal_world: bool = True,
        allow_shop_dialog: bool = True,
    ) -> None:
        """
        Args:
            ctx: 运行上下文。
            allow_normal_world: 是否允许从快捷手册退回并落地到 ``大世界-普通``。
            allow_shop_dialog: 是否允许关闭未提交的商店兑换确认弹窗（仅点关闭，绝不点确认或加量）。
        """
        super().__init__(ctx, op_name='贝果-白名单回到主页', timeout_seconds=self.TIMEOUT_SECONDS)
        self.allow_normal_world: bool = allow_normal_world
        self.allow_shop_dialog: bool = allow_shop_dialog
        self._paused_usage_time: float | None = None
        self._first_pause_start_time: float | None = None
        self._paused_frame: float | None = None
        self._steps: int = 0
        self._layer_clicks: dict[str, int] = {}
        self._pending_layer: str | None = None
        self._last_action_at: float | None = None
        self._last_action_frame: float | None = None
        self._loading_started_at: float | None = None

    @property
    def operation_usage_time(self) -> float:
        """暂停期间冻结有效运行计时。"""
        if self._paused_usage_time is not None:
            return self._paused_usage_time
        return super().operation_usage_time

    def handle_init(self) -> None:
        """每次执行重置步数与页面推进记录。"""
        super().handle_init()
        self._paused_usage_time = None
        self._first_pause_start_time = None
        self._paused_frame = None
        self._steps = 0
        self._layer_clicks.clear()
        self._pending_layer = None
        self._last_action_at = None
        self._last_action_frame = None
        self._loading_started_at = None

    def handle_pause(self) -> None:
        """暂停时冻结计时，恢复后必须在新截图上重新核验画面。"""
        if self._paused_usage_time is None:
            self._paused_usage_time = self.operation_usage_time
            self._first_pause_start_time = self.pause_start_time
        elif self._first_pause_start_time is not None:
            self.pause_start_time = self._first_pause_start_time
        super().handle_pause()
        self._paused_frame = self.last_screenshot_time

    def handle_resume(self) -> None:
        """恢复后解除计时冻结。"""
        self._paused_usage_time = None
        self._first_pause_start_time = None
        super().handle_resume()

    def _ocr_texts(self, rect: Rect) -> list[str]:
        """读取指定区域内的 OCR 文本列表。"""
        matches = self.ctx.ocr_service.get_ocr_result_list(
            image=self.last_screenshot, rect=rect, crop_first=True,
        )
        return [str(item.data) for item in matches]

    def _at_compendium(self) -> bool:
        """无颜色过滤识别快捷手册页签，兼容亮黄页签环境。"""
        area = self.ctx.screen_loader.get_area('快捷手册', 'TAB列表')
        if area is None:
            return False
        matches = self.ctx.ocr_service.get_ocr_result_list(
            image=self.last_screenshot, rect=area.rect,
        )
        return count_compendium_tabs(matches) >= 2

    _CRITICAL_MINEFIELD_AREAS: tuple[tuple[str, str], ...] = (
        ('战斗画面', '按键-普通攻击'),
        ('贝果-结算', '失败'),
        ('贝果-退出确认', '提示'),
        ('贝果-退出确认', '确认'),
        ('贝果-局内', '大地图图例'),
        ('贝果-局内', '玩法引导标题'),
        ('贝果-局内', '搜查安全箱'),
        ('贝果-入场确认', '投资标题'),
        ('贝果-入场确认', '投资风险提示'),
        ('贝果-入场确认', '零投资前往空洞'),
        ('贝果-入场确认', '确认'),
        ('贝果-入场确认', '投资最小值'),
        ('贝果-仓库', '返回研究站'),
        ('贝果-仓库', '放入仓库'),
        ('贝果-仓库', '批量出售'),
        ('贝果-仓库', '取消出售'),
        ('贝果-仓库', '批量选择'),
        ('贝果-仓库', '取消选择'),
        ('贝果-仓库', '确认出售'),
        ('贝果-仓库', '快速选择标题'),
        ('贝果-仓库', '出售确认标题'),
        ('贝果-仓库', '出售获得标题'),
        ('贝果-仓库', '出售获得货币'),
        ('贝果-仓库', '撤离奖励标题'),
        ('贝果-仓库', '撤离奖励说明'),
        *((name, '标题') for name in SETTLE_NOTICE_SCREENS),
        ('贝果-拍卖大亨', '标题'),
        ('贝果-拍卖大亨', '获得标题'),
        ('贝果-解算中心', '标题'),
        ('贝果-存盘仓库', '标题'),
        ('贝果-存盘仓库', '一键合成预览标题'),
        ('贝果-存盘仓库', '获得标题'),
        ('快捷手册', '传送确认'),
        ('快捷手册', '活跃度奖励-确认'),
        ('菜单', '更多登出确认'),
        ('菜单', '返回'),
        ('大世界-普通', '快捷手册'),
        ('快捷手册', 'TAB列表'),
        ('贝果计划-主页面', '标题'),
        ('贝果计划-主页面', '前往空洞'),
        ('贝果-选图', '前往备战'),
        ('贝果-备战', '预设组合'),
        ('贝果-卡包', '标题'),
        ('贝果-商店', '标题'),
        ('贝果-商店', '常驻商店'),
        ('贝果-商店', '兑换确认'),
        ('贝果-商店', '确认购买'),
    )
    _SALE_BAR_AND_POPUP_AREAS: tuple[str, ...] = (
        '取消出售', '批量选择', '取消选择', '确认出售', '快速选择标题', '出售确认标题', '出售获得货币',
    )

    def _missing_critical_area(self) -> str | None:
        """排雷与退层依赖的关键区域缺失时立即停机，避免漏判或盲点。"""
        required = list(self._CRITICAL_MINEFIELD_AREAS)
        if self.allow_normal_world:
            required.append(('快捷手册', '按钮-退出'))
        if self.allow_shop_dialog:
            required.append(('贝果-商店', '关闭兑换'))
        for screen_name, area_name in required:
            if self.ctx.screen_loader.get_area(screen_name, area_name) is None:
                return f'{screen_name}/{area_name}'
        return None

    def _in_shop(self) -> bool:
        """确认是否在大富豪商店页面。"""
        return any(self._has(name, '贝果-商店') for name in ('标题', '常驻商店'))

    def _shop_dialog_open(self) -> bool:
        """确认是否打开商店兑换确认弹窗。"""
        if self._has('兑换确认', '贝果-商店'):
            return True
        if self._in_shop() or self.allow_shop_dialog:
            return any('兑换确认' in text for text in self._ocr_texts(DIALOG_HEADER_RECT))
        return False

    def _has_shop_gain_popup(self) -> bool:
        """检测商店购买后的获得提示弹窗，避免误关已提交交易回执。"""
        return any('获得' in text for text in self._ocr_texts(GAIN_TITLE_RECT))

    def _minefield_reason(self) -> str | None:
        """强制排雷：命中关键区域缺失、战斗、入场确认、结算仓库、出售态、未授权弹层或获得弹窗时立即停止且零点击。"""
        missing = self._missing_critical_area()
        if missing is not None:
            return f'缺少关键画面区域（{missing}）'
        if self._has('按键-普通攻击', '战斗画面'):
            return '检测到战斗画面'
        if self.is_bagel_result():
            return '检测到贝果失败结算画面'
        if any(self._has(name, '贝果-退出确认') for name in ('提示', '确认')):
            return '检测到贝果退出确认弹窗'
        if any(self._has(name, '贝果-局内') for name in ('大地图图例', '玩法引导标题', '搜查安全箱')):
            return '检测到贝果局内画面'
        if any(self._has(name, '贝果-入场确认') for name in ('投资标题', '投资风险提示', '零投资前往空洞', '确认', '投资最小值')):
            return '检测到贝果入场确认弹窗'
        sale_state = warehouse_sale_state(self.ctx, self.last_screenshot)
        if sale_state is not None:
            return f'检测到仓库出售状态（{sale_state}）'
        for name in self._SALE_BAR_AND_POPUP_AREAS:
            if self._has(name, '贝果-仓库'):
                return f'检测到仓库出售状态（{name}）'
        if self._has('出售获得标题', '贝果-仓库'):
            return '检测到仓库出售获得弹窗'
        if self._has('返回研究站', '贝果-仓库'):
            return '检测到结算仓库画面'
        if any(self._has(name, '贝果-仓库') for name in ('撤离奖励标题', '撤离奖励说明')):
            return '检测到撤离奖励提示'
        notice = self._settle_notice()
        if notice is not None:
            return f'检测到结算提示（{notice}）'
        if any(self._has(name, '贝果-拍卖大亨') for name in ('标题', '获得标题')):
            return '检测到未授权的拍卖大亨页面或弹窗'
        if self._has('标题', '贝果-解算中心'):
            return '检测到未授权的解算中心页面'
        if any(self._has(name, '贝果-存盘仓库') for name in ('标题', '一键合成预览标题', '获得标题')):
            return '检测到未授权的存盘仓库页面或弹窗'
        if any(self._has(name, '快捷手册') for name in ('传送确认', '活跃度奖励-确认')):
            return '检测到未授权的快捷手册确认弹窗'
        if self._has('更多登出确认', '菜单'):
            return '检测到未授权的菜单确认弹窗'
        if (self.allow_shop_dialog or self._in_shop()) and self._has_shop_gain_popup():
            return '检测到商店获得提示弹窗'
        return None

    def _at_main_page_loading(self) -> bool:
        """主页面标题已出、前往空洞仍在渐显时的过渡帧，不发点击只等待。"""
        return (
            self._has('标题', '贝果计划-主页面')
            and not self._has('前往空洞', '贝果计划-主页面')
            and not self._has('投资风险提示', '贝果-入场确认')
        )

    def _collect_candidates(self) -> set[str]:
        """全量采集当前帧命中的所有候选安全页与白名单层，避免顺序命中遮蔽冲突。"""
        candidates: set[str] = set()
        if self._at_main_page():
            candidates.add('贝果主页面')
        elif self._at_main_page_loading():
            candidates.add('贝果主页面加载中')
        if self._has('快捷手册', '大世界-普通'):
            candidates.add('大世界-普通')
        if self._at_compendium():
            candidates.add('快捷手册')
        if self._has('前往备战', '贝果-选图'):
            candidates.add('贝果选图')
        if self._has('预设组合', '贝果-备战'):
            candidates.add('贝果备战')
        if self._has('放入仓库', '贝果-仓库'):
            candidates.add('贝果仓库')
        if self._has('标题', '贝果-卡包'):
            candidates.add('邦邦卡包')
        if self._in_shop():
            candidates.add('贝果商店')
        if self._shop_dialog_open():
            candidates.add('商店兑换弹窗')
        elif self._has('确认购买', '贝果-商店'):
            candidates.add('未知确认弹窗')
        return candidates

    def _resolve_screen(self) -> tuple[str, str]:
        """对全量候选层做互斥与正向控件核验，仅接受单一页或明确父子叠层。"""
        candidates = self._collect_candidates()
        if not candidates:
            if self._steps == 0:
                return 'fail', '当前画面不在已知局外页面白名单内，停止复位并保留现场'
            return 'fail', '复位切换后页面无法识别，停止并保留现场'
        if candidates == {'贝果主页面'}:
            return 'goal', self.STATUS_AT_HOME
        if candidates == {'大世界-普通'}:
            if self.allow_normal_world:
                return 'goal', self.STATUS_AT_WORLD
            return 'fail', '当前画面不在允许的局外页面白名单内，停止复位并保留现场'
        if candidates == {'贝果主页面加载中'}:
            return 'loading', '贝果主页面加载中'
        if candidates in ({'邦邦卡包'}, {'邦邦卡包', '贝果仓库'}):
            return 'layer', '邦邦卡包'
        if candidates == {'商店兑换弹窗', '贝果商店'}:
            if self.allow_shop_dialog:
                return 'layer', '商店兑换弹窗'
            return 'fail', '白名单复位中止：检测到未授权关闭的商店兑换弹窗，停止并保留现场'
        if candidates == {'贝果商店'}:
            return 'layer', '贝果商店'
        if candidates == {'贝果仓库'}:
            if not (self._has('批量出售', '贝果-仓库') and self._has('返回', '菜单')):
                return 'fail', '普通仓库缺少批量出售或返回控件正向证据，停止复位并保留现场'
            return 'layer', '贝果仓库'
        if candidates == {'贝果备战'}:
            if not self._has('返回', '菜单'):
                return 'fail', '贝果备战缺少返回控件正向证据，停止复位并保留现场'
            return 'layer', '贝果备战'
        if candidates == {'贝果选图'}:
            if not self._has('返回', '菜单'):
                return 'fail', '贝果选图缺少返回控件正向证据，停止复位并保留现场'
            return 'layer', '贝果选图'
        if candidates in ({'快捷手册'}, {'快捷手册', '大世界-普通'}):
            if self.allow_normal_world:
                return 'layer', '快捷手册'
            return 'fail', '当前画面不在允许的局外页面白名单内，停止复位并保留现场'
        conflict = ' + '.join(sorted(candidates))
        return 'fail', f'检测到冲突页面识别结果（{conflict}），停止复位并保留现场'

    def _click_layer_exit(self, layer: str) -> bool:
        """按白名单页面的插件精确坐标或区域点击关闭/返回，绝不点确认。"""
        if layer == '邦邦卡包':
            return bool(self.ctx.controller.click(PACK_CLOSE_POS, press_time=0.05))
        if layer == '商店兑换弹窗':
            return self.round_by_click_area('贝果-商店', '关闭兑换').is_success
        if layer == '贝果商店':
            return bool(self.ctx.controller.click(SHOP_BACK_POS, press_time=0.05))
        if layer in ('贝果仓库', '贝果备战', '贝果选图'):
            return self.round_by_click_area('菜单', '返回').is_success
        if layer == '快捷手册':
            return self.round_by_click_area('快捷手册', '按钮-退出').is_success
        return False

    @operation_node(name='白名单退回安全入口', is_start_node=True, timeout_seconds=TIMEOUT_SECONDS)
    def step_back(self) -> OperationRoundResult:
        """排雷后在已知白名单页面逐层返回，并在新截图上核验真实落地。"""
        if is_context_stopped(self.ctx):
            return self.round_fail('人工结束')
        if is_context_paused(self.ctx):
            return self.round_wait('白名单复位暂停中，等待恢复', wait=0.25)

        now = self.operation_usage_time
        stamp = self.last_screenshot_time

        if self._paused_frame is not None:
            if stamp <= self._paused_frame:
                return self.round_wait('复位暂停恢复后等待新截图', wait=0.25)
            self._paused_frame = None

        if self._last_action_frame is not None and stamp <= self._last_action_frame:
            if self._last_action_at is not None and now - self._last_action_at >= self.STEP_SETTLE_SECONDS:
                return self.round_fail('复位点击后未收到新截图，停止并保留现场')
            return self.round_wait('等待复位点击后的新截图', wait=0.25)

        minefield = self._minefield_reason()
        if minefield is not None:
            log.warning('贝果局外复位排雷中止：%s', minefield)
            return self.round_fail(f'白名单复位中止：{minefield}，停止并保留现场')

        kind, detail = self._resolve_screen()
        if kind == 'goal':
            if detail == self.STATUS_AT_HOME:
                log.info('贝果局外复位完成：已回到贝果主页面（步数=%s）', self._steps)
            else:
                log.info('贝果局外复位完成：已回到大世界（步数=%s）', self._steps)
            return self.round_success(detail)
        if kind == 'loading':
            if self._loading_started_at is None:
                self._loading_started_at = now
            if now - self._loading_started_at >= self.TRANSITION_WAIT_SECONDS:
                return self.round_fail('等待贝果主页面加载完整超时，停止复位并保留现场')
            return self.round_wait('等待贝果主页面加载完整', wait=0.25)
        if kind != 'layer':
            return self.round_fail(detail)

        layer = detail
        self._loading_started_at = None

        if self._pending_layer == layer:
            if self._last_action_at is not None and now - self._last_action_at < self.STEP_SETTLE_SECONDS:
                return self.round_wait(f'等待退出{layer}', wait=0.25)
            if self._layer_clicks.get(layer, 0) >= self.MAX_CLICKS_PER_LAYER:
                return self.round_fail(f'未能离开{layer}，停止复位并保留现场')
        else:
            self._pending_layer = None

        if self._steps >= self.MAX_STEPS:
            return self.round_fail('白名单复位步数达到上限，停止并保留现场')

        if is_context_stopped(self.ctx):
            return self.round_fail('人工结束')
        if is_context_paused(self.ctx):
            return self.round_wait('白名单复位暂停中，等待恢复', wait=0.25)

        if not self._click_layer_exit(layer):
            return self.round_fail(f'复位点击离开{layer}失败，停止并保留现场')

        self._steps += 1
        self._layer_clicks[layer] = self._layer_clicks.get(layer, 0) + 1
        self._pending_layer = layer
        self._last_action_at = self.operation_usage_time
        self._last_action_frame = self.last_screenshot_time
        log.info('贝果局外复位：已退出%s（第 %s/%s 步）', layer, self._steps, self.MAX_STEPS)
        return self.round_wait(f'已点击退出{layer}，等待页面切换', wait=0.5)
