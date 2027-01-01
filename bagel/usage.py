"""给玩家看的使用说明、启动摘要和停止建议；不参与操作、计数或状态流转。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from one_dragon.utils.log_utils import log

from .config import sell_items_from_steps
from .defs import (
    CLEAN_MODE_CUSTOM,
    CLEAN_QUALITIES,
    CLEAN_TYPES,
    CRAFT_DISK_TRIGGER_COUNT,
    DEFAULT_SELL_MODE,
    KEYCARD_KEEP_TYPES,
    KEYCARD_TOPUP,
    LOW_PRIORITY_TYPES,
    MAPS,
    RALLY_ACTION_KEYCARD,
    RALLY_ACTION_RUN,
    SELL_DISK,
    SELL_MODE_WAREHOUSE,
    SELL_TYPES,
    STOP_MODE_CLOCK,
)
from .time_limit import format_span

if TYPE_CHECKING:
    from .config import BagelConfig
    from .time_limit import TimeLimitPlan


ROLE_HINT: str = (
    '推荐角色：安比、11号、琉音、青衣。'
    '**不推荐有特殊移动方式的角色，可能会提高失败率**，如蕾米埃尔、赛维里安等。'
)
LOADOUT_HINT: str = (
    '首次入场前，程序把背包和安全箱里的物品转存到仓库，并卸下装备。'
    '从贝果局内启动时，程序先退出本局，**只保留安全箱里的物品**。'
)
INCOMPLETE_SALE_HINT: str = '自定义出售范围没选全，任务无法启动。请在设置页重新点选品质，或改用默认范围。'
ISSUES_URL: str = 'https://github.com/Cora093/zzz-bagel-plugin/issues'
"""反馈问题和功能建议的入口。"""
FEEDBACK_HINT: str = f'反馈问题或提功能建议，请到 GitHub 提 issue：{ISSUES_URL}'
FEEDBACK_CONFIRM_HINT: str = '问题反馈请带上**问题日志**和**对应截图**！'
FEEDBACK_ATTACH_HINT: str = '反馈问题时，请附上日志、现场截图、所用角色和设置页截图。'

# 每节由标题和若干「短标题，正文」组成，正文里的 **…** 在弹窗中显示为粗体；会写进日志的常量不要用 **。第一节「开始前」用有序列表并默认展开，其余按需展开。
HELP_SECTIONS: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    (
        '开始前',
        (
            ('解锁入口', '解锁贝果计划的快捷手册入口和「录像店－房间」传送点。'),
            ('留出空位', '给仓库留出空位。'),
            ('清空携带', LOADOUT_HINT),
            ('游戏在前台', '**游戏窗口必须在前台**；一条龙开着后台模式也不用关，贝果运行时自动改用键鼠。'),
            ('选择角色', ROLE_HINT),
        ),
    ),
    (
        '跑刀',
        (
            ('地图与路线', '雅努斯幻境和黑水基地自带默认路线。**城郊幻境没有默认跑刀路线**，要自己录。'),
            (
                '困难和常规',
                '雅努斯幻境要在路线编辑器里**只开「录像店-非高危」和「白鸽工地站-非高危」**，程序不会自动切换。'
                '高危路线在低难度下可能卡在助战物资上。天赋没点满时，可能撑不完长路线。',
            ),
            ('出生点没开路线', '程序退出重开，不计成功也不计失败。'),
        ),
    ),
    (
        '开房卡',
        (
            ('用途', '切到城郊幻境时默认选「开房卡」，消耗门禁卡，适合补图鉴。**总体不赚钱。**'),
            ('门禁卡', '留在仓库即可，不用放进安全箱。'),
            ('选房间', '每局开 1 个房间，优先去剩卡多的。出生点去不了已选房间时，程序退出重开。'),
            (
                '卡用完后',
                '选「结束任务」时，任务结束。选「自动购买」时，每个房间补到 3 张，**会花齿轮硬币**。'
                '买满「本次最多买」或仓库没有空位时不再买。',
            ),
        ),
    ),
    (
        '拉力模式',
        (
            ('三图随机', '入场选择「拉力调查模式」（固定高危），局内自动识别随机到的地图与出生点。'),
            ('默认路线', '三张地图默认都跑刀，城郊幻境还会开房卡。绮梦沙滩和商业步道的跑刀路线默认开启，仅在拉力模式生效。'),
            (
                '按图策略',
                '每张地图可分别选择跑刀、开房卡或跳过；同一地图可同时开启跑刀与开房卡，'
                '**同一个出生点两种路线都开启时优先使用跑刀路线**。',
            ),
            ('未开路线置灰', '某张地图在路线编辑器中未开启对应模式的路线时，该选项置灰无法开启；设为跳过的地图抽到后会退出重开。'),
        ),
    ),
    (
        '路线',
        (
            ('打开编辑器', '点设置页右上角的「打开路线编辑器」，会在系统默认浏览器中打开。'),
            ('改默认路线', '默认路线只读。先点「复制」，再改副本。'),
            (
                '录路线',
                '点「录制路线」，选出生点，切到游戏。**先在出生点按 1 打首点**，再边走边按数字键打点，退格删上一点。',
            ),
            ('试跑与开启', '点「试跑」，走通后打开路线开关。每个出生点只能开一条路线。'),
        ),
    ),
    (
        '运行设置',
        (
            (
                '出红记录与提醒',
                '默认关闭。开启后需保持**简体中文、1080p 与游戏窗口在前台**，读名约数秒，期间请勿移动鼠标。'
                '单局通知和任务汇总只列出本次新带出的红色贵重物品，同名物品重复列出，读不到名称时显示「未识别」；'
                '失败局有物品入仓时也会列出，仍按失败统计。'
                '点「关注列表」可按地图筛选、搜索并多选。符合节点通知条件时，每局额外发送一条只含关注物品的文字提醒；'
                '任务结束或中途停止时，收益汇总另列本次获得的关注物品。全不选仍保留红色物品明细。'
                '列表里可勾选「没选中的红色卖掉」（仅卖本局模式下生效）：结算时勾选的红色贵重物品保留，'
                '未勾选的出售；名字没读出来的红色一律保留，清单为空时读到名字的红色全部出售。',
            ),
        ),
    ),
    (
        '带什么',
        (
            ('只带出安全箱', '插件不走撤离点，从暂停菜单退出。**搜到的物品只有放进安全箱才能带出。**'),
            ('蓝图优先', '默认开启，安全箱优先放蓝图。'),
            (
                '低优先级物品',
                '默认是 A 及以下的装备、战术道具和材料。它们先进背包，安全箱最后有空位才放，'
                '给贵重物品和门禁卡留位置。',
            ),
            (
                '低出货跳过',
                '默认关闭。打开后不搜出货少的容器：机械保险箱和数据机箱 3 格以内，'
                '公文包 1 格，或 2 格且第 1 格是紫色材料。公文包要在路线里标成「公文包」。',
            ),
        ),
    ),
    (
        '卖什么',
        (
            (
                '仅卖本局（默认）',
                '每局入仓前，**只卖安全箱和本局撤离奖励中符合范围的物品。**'
                '安全箱为空时也会处理撤离奖励。仓库旧库存和启动时已有的物品不卖。'
                '默认只卖 C 至 S 级贵重物品、战术棱镜和材料。自定义范围中的数据存盘和门禁卡只可选 S、Z 品质。'
                '撤离奖励中的 Z 级物品、菲林和零号业绩始终保留。仓库空位不足时停止。',
            ),
            (
                '批量出售',
                '保留原有方式：先入仓，按出售间隔用仓库「快速选择」批量清理整个仓库，**已有库存也会出售。**'
                '带回物品的入仓每满间隔局数、仓库满了或达到成功上限时自动清理。勾选「其他」的 S 品质时，**S 级数据存盘、材料和蓝图都会出售。**',
            ),
            (
                '开房卡保护',
                '开房卡或拉力开房卡模式不卖门禁卡；两种模式下自定义范围为空时均无法启动。',
            ),
            (
                '自动管理迷宫存盘',
                f'默认关闭，与自动出售独立。开启后，每次运行累计入仓满 {CRAFT_DISK_TRIGGER_COUNT} 张数据存盘时，'
                '返回入口后前往解算中心一键领取、一键合成高速迷宫存盘，再出售用完的红数据存盘。'
                '合成会合并仓库存盘并消耗齿轮硬币。同局需要自动买房卡时，先买房卡再管理存盘。',
            ),
        ),
    ),
    (
        '何时结束',
        (
            (
                '结束条件（三选一）',
                '设置页「运行设置」里按局数、指定时刻、运行时长三选一；切换时各自填过的值会保留。',
            ),
            ('按局数', '成功局数达到目标后停止，也可选择「不限局数」。走完路线并完成结算就算成功 1 局，带回 0 件也算。'),
            (
                '指定时刻',
                '填 HH:mm，程序按启动时刻找下一个该时刻（1 分钟～24 小时内）；超过 12 小时或不足 5 分钟会在设置页与日志提醒，不拒绝启动。'
                '到点后跑完当前这局回入口正常结束，成功、失败、出生点没开路线都算一整局。',
            ),
            (
                '运行时长',
                '从应用启动算起，精确到分钟，0.1～24 小时（步进 0.5），跑满后跑完当前这局结束；超过 12 小时提醒确认。',
            ),
            (
                '到点后的行为',
                '时间条件只在本该开下一局或买卡时生效：到点后不再买卡、不再入场，'
                '连续失败上限、门禁卡用完和出错停止仍然按原规则生效。',
            ),
            ('连续失败上限', '连续失败达到上限就停止，成功一局后清零。'),
            ('提前停止', '退出、入仓、出售或返回出错，或仓库满了存不进去时，程序停止。'),
        ),
    ),
    (
        '停止与反馈',
        (
            ('看原因', '日志里有停止原因和处理建议。保存了现场截图时，日志会列出路径。'),
            ('反馈与建议', f'反馈问题或提功能建议，都到 GitHub 提 issue：{ISSUES_URL}。{FEEDBACK_ATTACH_HINT}'),
        ),
    ),
)


WARN_FROM_S: tuple[str, ...] = ('蓝图', SELL_DISK, '门禁卡')
"""这些物品从 S 级起提醒，其余物品只提醒 Z 级。"""

CRAFT_DISK_SELL_INLINE_NOTICE: str = '出售范围已勾选 S 级数据存盘，卖掉的存盘不会计入合成计数。'
CRAFT_DISK_KEYCARD_INLINE_NOTICE: str = '已同时开启自动买房卡：同局优先买房卡再合成，请预留足够齿轮硬币。'
CRAFT_DISK_SELL_CHECK_NOTICE: str = '提醒：出售范围已勾选 S 级数据存盘，卖掉的存盘不计入入仓数量。'
CRAFT_DISK_KEYCARD_CHECK_NOTICE: str = '提醒：已同时开启自动买房卡与自动管理迷宫存盘，同局优先买房卡再合成，请预留足够齿轮硬币。'


def craft_disk_sell_conflict(config: BagelConfig) -> bool:
    """开启自动合成时，当前自动出售配置是否会卖掉 S 级数据存盘。"""
    if getattr(config, 'auto_craft_disk', False) is not True:
        return False
    if getattr(config, 'auto_clean_warehouse', False) is not True:
        return False
    if getattr(config, 'clean_mode', None) != CLEAN_MODE_CUSTOM:
        return False
    sell_mode = getattr(config, 'sell_mode', DEFAULT_SELL_MODE)
    try:
        items = sell_items_from_steps(config.clean_steps) if sell_mode == SELL_MODE_WAREHOUSE else config.active_sell_items
    except ValueError:
        return False
    return isinstance(items, dict) and 'S' in items.get(SELL_DISK, ())


def craft_disk_keycard_conflict(config: BagelConfig) -> bool:
    """开启自动合成时，当前是否同时启用了自动购买房卡。"""
    return (
        getattr(config, 'auto_craft_disk', False) is True
        and getattr(config, 'uses_keycard', False) is True
        and getattr(config, 'auto_buy_keycard', False) is True
    )


def craft_disk_warnings(config: BagelConfig) -> list[str]:
    """启动检查和启动日志共用的自动合成冲突提醒。"""
    warnings: list[str] = []
    if craft_disk_sell_conflict(config):
        warnings.append(CRAFT_DISK_SELL_CHECK_NOTICE)
    if craft_disk_keycard_conflict(config):
        warnings.append(CRAFT_DISK_KEYCARD_CHECK_NOTICE)
    return warnings


def sale_warnings(
    items: dict[str, tuple[str, ...]], *, warehouse: bool, uses_keycard: bool,
) -> list[str]:
    """启动检查、出售设置和启动日志共用的出售提醒，同一物品只列一次。"""
    prefix = '将出售' if warehouse else '本局将出售'
    suffix = '，含仓库旧库存' if warehouse else ''
    warnings: list[str] = []
    selected = []
    for name in WARN_FROM_S:
        if uses_keycard and name in KEYCARD_KEEP_TYPES:
            continue
        qualities = '、'.join(q for q in ('S', 'Z') if q in items.get(name, ()))
        if qualities:
            selected.append(f'{name}（{qualities}）')
    if selected:
        warnings.append(f'{prefix}{"、".join(selected)}{suffix}，请注意确认。')
    z_types = '、'.join(name for name in SELL_TYPES if name not in WARN_FROM_S and 'Z' in items.get(name, ()))
    if z_types:
        warnings.append(f'{prefix}红色（Z）「{z_types}」{suffix}，请注意确认。')
    return warnings


def log_start(
    config: BagelConfig, room_names: list[str] | None = None, *, time_limited: bool = False,
) -> None:
    """配置和资源校验通过后，记一份本次任务的设置摘要。

    Args:
        config: 本次任务的配置。
        room_names: 开房卡模式的房间显示名称，按房间清单顺序；跑刀为 None。
        time_limited: 本次启用了时间结束条件。启用后成功局数上限不参与判定，摘要里按接管写法。
    """
    limit = (
        '不限（时间条件接管）' if time_limited
        else (str(config.max_success_rounds) if config.max_success_rounds else '不限')
    )
    is_rally = getattr(config, 'is_rally', False) is True
    uses_keycard = getattr(config, 'uses_keycard', config.is_keycard) is True
    if is_rally:
        plan_parts: list[str] = []
        rally_modes = config.rally_map_modes
        for map_id in MAPS:
            actions = rally_modes.get(map_id, ())
            if not actions:
                label = '跳过'
            else:
                names = [
                    '跑刀' if action == RALLY_ACTION_RUN else '开房卡'
                    for action in actions
                    if action in (RALLY_ACTION_RUN, RALLY_ACTION_KEYCARD)
                ]
                label = '+'.join(names)
            plan_parts.append(f'{map_id}({label})')
        room_suffix = f' · 房间 {"、".join(room_names or config.keycard_rooms)}' if uses_keycard else ''
        log.info(
            '贝果计划：拉力模式 · %s · %s%s · 成功局数上限 %s · 连续失败上限 %s',
            config.run_difficulty, ' / '.join(plan_parts), room_suffix,
            limit, config.max_consecutive_failures,
        )
        if uses_keycard:
            reserve = f'每个房间保留 {config.keycard_reserve} 张；' if config.keycard_reserve > 0 else ''
            if config.auto_buy_keycard:
                log.info(
                    '%s卡用完后：自动购买，每次补到 %s 张可用，本次最多买 %s 张。',
                    reserve, KEYCARD_TOPUP, config.buy_keycard_limit,
                )
            else:
                log.info('%s卡用完后：不再去对应房间（无剩余跑刀路线时结束任务）。', reserve)
    elif config.is_keycard:
        log.info(
            '贝果计划：开房卡 · %s%s · 房间 %s · 成功局数上限 %s · 连续失败上限 %s',
            config.map_name, config.run_difficulty, '、'.join(room_names or config.keycard_rooms),
            limit, config.max_consecutive_failures,
        )
        reserve = f'每个房间保留 {config.keycard_reserve} 张；' if config.keycard_reserve > 0 else ''
        if config.auto_buy_keycard:
            log.info(
                '%s卡用完后：自动购买，每次补到 %s 张可用，本次最多买 %s 张。',
                reserve, KEYCARD_TOPUP, config.buy_keycard_limit,
            )
        else:
            log.info('%s卡用完后：结束任务。', reserve)
    else:
        log.info(
            '贝果计划：跑刀 · %s%s · 成功局数上限 %s · 连续失败上限 %s',
            config.map_name, config.run_difficulty, limit, config.max_consecutive_failures,
        )
    low_priority = config.active_low_priority_items
    low_priority_text = '；'.join(
        f'{name} {"、".join(low_priority[name])}' for name in LOW_PRIORITY_TYPES if name in low_priority
    ) or '无'
    log.info(
        '带什么：蓝图优先 %s · 低出货跳过 %s · 低优先级物品 %s',
        '开' if config.blueprint_priority else '关',
        '开' if config.skip_low_yield else '关',
        low_priority_text,
    )
    if config.auto_clean_warehouse:
        sell_mode = getattr(config, 'sell_mode', DEFAULT_SELL_MODE)
        custom = config.clean_mode == CLEAN_MODE_CUSTOM
        if sell_mode == SELL_MODE_WAREHOUSE:
            groups = config.clean_filter_groups()
            log.info(
                '自动出售：批量出售，每入仓 %s 次出售一次，%s范围，共 %s 步。已有库存也会出售。',
                config.sell_interval, '自定义' if custom else '默认', len(groups),
            )
            for index, areas in enumerate(groups, start=1):
                types = '、'.join(name for name in CLEAN_TYPES if f'筛选-{name}' in areas)
                qualities = '/'.join(name for name in CLEAN_QUALITIES if f'筛选-{name}' in areas)
                log.info('第 %s 步：%s %s', index, types, qualities)
            skipped = config.keycard_skipped_steps()
            if skipped:
                log.info('已启用开房卡，不卖门禁卡：第 %s 步只含门禁卡，整步跳过。', '、'.join(map(str, skipped)))
            elif uses_keycard and custom:
                log.info('已启用开房卡，不卖门禁卡：已从出售范围中去掉门禁卡。')
        else:
            sell_items = config.active_sell_items
            sell_text = '；'.join(
                f'{name} {"/".join(sell_items[name])}' for name in SELL_TYPES if sell_items.get(name)
            ) or '无'
            log.info(
                '自动出售：仅卖本局安全箱物品和撤离奖励，仓库旧库存不卖 · %s范围（%s）。',
                '自定义' if custom else '默认', sell_text,
            )
            if uses_keycard and custom and any(config.sell_items.get(name) for name in KEYCARD_KEEP_TYPES):
                log.info('已启用开房卡，不卖门禁卡：已从本局出售范围中去掉门禁卡。')
        if custom:
            warehouse = sell_mode == SELL_MODE_WAREHOUSE
            items = sell_items_from_steps(config.clean_steps) if warehouse else config.active_sell_items
            for warning in sale_warnings(items, warehouse=warehouse, uses_keycard=uses_keycard):
                log.warning(warning)
    else:
        log.info('自动出售：关闭，只入仓。')
    if getattr(config, 'auto_craft_disk', False) is True:
        log.info('自动管理迷宫存盘：每入仓满 %s 张数据存盘，一键领取、合成并出售用完的红数据存盘。', CRAFT_DISK_TRIGGER_COUNT)
        for warning in craft_disk_warnings(config):
            log.warning(warning)
    log.info('首次入场会清空携带物：背包和安全箱里的物品转存到仓库，再卸下装备。')
    if is_rally:
        log.info('抽到设为跳过的地图或未开启对应路线的出生点时，退出重开，不计成功也不计失败。')
    elif config.is_keycard:
        log.info('抽到的出生点没开去已选房间的入口段时，退出重开，不计成功也不计失败。')
    else:
        log.info('抽到没开路线的出生点时，退出重开，不计成功也不计失败。')


def log_time_limit(plan: TimeLimitPlan | None) -> None:
    """启动日志里说明本次的结束条件，以及到点后会怎么停。

    Args:
        plan: 启动时算好的结束计划；未启用时间结束条件为 None。
    """
    if plan is None:
        log.info('结束条件：不限时（仍受成功局数上限、连续失败上限约束）。')
        return
    now = datetime.now()
    if plan.mode == STOP_MODE_CLOCK:
        log.info('结束条件：指定时刻，%s。', plan.describe(now))
    else:
        log.info('结束条件：运行时长 %s，%s。', format_span(plan.planned_seconds), plan.describe(now))
    if plan.is_long:
        log.warning('贝果预计运行 %s，超过 12 小时，请确认是否为次日或填错。', format_span(plan.planned_seconds))
    elif plan.is_soon:
        log.warning('贝果预计 %s 后停止（不足 5 分钟），可能跑完第 1 局就结束。', format_span(plan.planned_seconds))
    log.info('成功局数上限本次不参与判定，一直跑到结束时间；连续失败上限、门禁卡用完、出错停止仍然生效。')
    log.info('到点后跑完当前这局再停：不再买卡、不再入场。')


def stop_guidance(status: str | None) -> str:
    """按停止原因给出处理建议，不改变成功与失败判定。"""
    reason = status or ''
    if '撤离奖励无法全部转存' in reason:
        return '仓库空位不足。请先腾出空位，确认撤离奖励已转存后再启动。'
    if '买的门禁卡放不下' in reason:
        return '仓库没有空位放置要购买的门禁卡。请先腾出仓库空位，再重新启动。'
    if '视为爆仓' in reason or '自动出售关闭' in reason or '仓库已满' in reason:
        return '安全箱里还有物品没存进仓库。请腾出仓库空位，再重新启动。'
    if '仅部分入仓' in reason and '安全箱' in reason:
        return '只存进了部分物品，安全箱里还有剩余。请核对安全箱和仓库，腾出空位后再重新启动。'
    if '仅部分入仓' in reason:
        return '只存进了部分物品，携带物还有剩余。请核对安全箱、背包和仓库，腾出空位后再重新启动。'
    if '已完成仓库结算，停止自动重开' in reason:
        return '连续失败达到上限，任务已停止。请根据日志和现场截图检查失败原因。'
    if '自定义出售每一步都要同时选择类型和品质' in reason:
        return INCOMPLETE_SALE_HINT
    if reason == '人工结束':
        return '任务已手动停止。'
    return '请先处理上面的停止原因，再重新启动。'


def log_screenshot(path: Path | None) -> None:
    """只展示确实保存下来的现场截图路径。"""
    try:
        if path is not None and path.is_file() and path.stat().st_size > 0:
            log.info('现场截图：%s', path.resolve())
            return
    except OSError:
        log.warning('无法核对现场截图文件。', exc_info=True)
    log.warning('现场截图没有保存成功。')


def log_feedback() -> None:
    """从实际日志处理器读取路径，兼容自定义日志位置。"""
    log.info(FEEDBACK_HINT)
    log.info(FEEDBACK_ATTACH_HINT)
    paths = {
        str(handler.baseFilename)
        for handler in log.handlers
        if hasattr(handler, 'baseFilename')
    }
    if paths:
        log.info('当前日志：%s', '、'.join(sorted(paths)))
    else:
        log.info('日志默认在程序目录的 .log/ 下。')
