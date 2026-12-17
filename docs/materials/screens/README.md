# 流程画面参考帧

本目录为 `bagel/screen_info/` 中的画面保存整屏参考帧（「贝果-卡包」除外，见下文「尚未覆盖」），用来核对区域坐标和画面状态。专题素材（角标、朝向、安全箱、出生点）见上级目录。

## 来源与限制

- 除下面列出的 3.4 画面外，本目录的帧全部采自同一次实机运行：插件 0.3.3 跑一局高危雅努斯幻境。多数帧用 MCP 截图采集；`enter_investment_zero`、`prepare_cleared`、`warehouse_after_deposit` 三张取自同一次运行的录像（1080p 窗口录制，H.264 有损），带鼠标指针。这些画面的 MCP 截图落在加载中间状态或带临时提示，所以改取录像中稳定的帧。
- 这一次运行先在两个非支持出生点退出重开，第三次入场的出生点受支持，于是完成采集、主动退出、入仓，并按自定义方案分两步出售。
- 3.4 手动操作录像帧：`hub_main`、`map_janus_high_risk`、`map_outskirts_high_risk`、`shop_keycard_counter` 取自 3.4 正式服 1080p 窗口录制（H.264 有损），带鼠标指针。
- 3.4 结算截图：`settle_auction_coin_notice` 取自 3.4 正式服雅努斯幻境高危跑刀结算（MCP 截图，无鼠标指针）。
- 3.4 MCP 截图（无鼠标指针）：`settle_auction_coin_notice_two_buttons` 取自 3.4 正式服 1080p 窗口实机验收。
- 所有图都是 1920×1080 原生分辨率，WebP q90 有损，只能作布局参考和区域坐标核对，不能作为模板裁剪源。
- 右下角 UID 已遮挡。
- 例外：`hud_backpack.webp` 和 `settle_auction_coin_notice_two_buttons.webp` 是无损 WebP（VP8L），前者另一次单独截取，可作背包页坐标与识别的离线依据。

## 画面

| 画面（screen_info） | 文件 | 画面状态 | 相关文档 |
| --- | --- | --- | --- |
| 贝果计划-主页面 | [hub_main.webp](hub_main.webp) | 3.4 主页面，加载完成；左上「新人指南」，右上「赛季委托」，右侧商店，左下仓储枢纽总价值，右下「前往空洞」 | [贝果计划-主页面](../../entry.md#贝果计划-主页面) |
| 贝果-选图 | [map_janus_high_risk.webp](map_janus_high_risk.webp) | 3.4 选图页，已选雅努斯幻境和「高危」页签，推荐装备价值 258000，右下「前往备战」；左栏城郊幻境、雅努斯幻境和两张 LOCKED 卡片 | [选图与难度](../../entry.md#选图与难度) |
| 贝果-选图 | [map_outskirts_high_risk.webp](map_outskirts_high_risk.webp) | 3.4 选图页，已选城郊幻境和「高危」页签，推荐装备价值 258000；难度页签多出最左侧「简易」 | [选图与难度](../../entry.md#选图与难度) |
| 贝果-选图 | [map_blackwater_hard.webp](map_blackwater_hard.webp) | 3.4 实机 MCP 截图（q90 有损），黑水基地选中「困难」，推荐装备价值 72100 | [选图与难度](../../entry.md#选图与难度) |
| 贝果-选图 | [map_blackwater_high_risk.webp](map_blackwater_high_risk.webp) | 3.4 实机 MCP 截图（q90 有损），黑水基地选中「高危」，推荐装备价值 258000 | [选图与难度](../../entry.md#选图与难度) |
| 贝果-备战 | [prepare_carried.webp](prepare_carried.webp) | 清空前：代理人武备 63000、装备 138000、道具 63000；背包 0/50，安全箱 0/5 | [备战卸装](../../entry.md#备战卸装) |
| 贝果-备战 | [prepare_item_detail.webp](prepare_item_detail.webp) | 道具详情；右侧有放入背包、放入安全箱、放入仓储枢纽、拆分、出售、前往获取 | [备战卸装](../../entry.md#备战卸装) |
| 贝果-备战 | [prepare_cleared.webp](prepare_cleared.webp) | 清空后：三项价值都是 0，背包 0/20，安全箱 0/5；左侧为背包、活动背包、安全箱视图，没有操作提示 | [入场与携带核验](../../entry.md#入场与携带核验) |
| 贝果-入场确认 | [enter_confirm_low_value.webp](enter_confirm_low_value.webp) | 「当前装备价值为0，未达到推荐价值258000……是否继续前往？」 | [入场提示](../../entry.md#入场提示) |
| 贝果-入场确认 | [enter_confirm_no_team_equip.webp](enter_confirm_no_team_equip.webp) | 「未穿戴队伍装备（异体刃、抗蚀器），是否直接出战？」 | [入场提示](../../entry.md#入场提示) |
| 贝果-入场确认 | [enter_investment_zero.webp](enter_investment_zero.webp) | 高危投资页，投资金额 0 | [投资金额归零](../../entry.md#投资金额归零) |
| 贝果-局内 | [hud_spawn.webp](hud_spawn.webp) | 刚入场：计时 25:00，调查收益 0 | [出生识别与导航](../../navigation.md#出生识别与导航) |
| 贝果-局内 | [hud_big_map.webp](hud_big_map.webp) | 局内大地图，左上「可提前进入探索」，开局倒计时 00:40 | [出生识别与导航](../../navigation.md#出生识别与导航) |
| 贝果-局内 | [hud_interact_weapon_box.webp](hud_interact_weapon_box.webp) | 靠近武备箱，右侧交互条目「武备箱」；调查收益 33K | [容器交互与解锁](../../container.md#容器交互与解锁) |
| 贝果-局内 | [search_weapon_box.webp](search_weapon_box.webp) | 武备箱搜查面板，产出价值 31500，右下「全部拾取」 | [搜查面板可操作性](../../container.md#搜查面板可操作性) |
| 贝果-局内 | [safe_unlock_calibration.webp](safe_unlock_calibration.webp) | 电子保险箱信号校准，进度 1/4，中央显示 GOOD | [容器交互与解锁](../../container.md#容器交互与解锁) |
| 贝果-局内 | [search_electronic_safe.webp](search_electronic_safe.webp) | 电子保险箱搜查面板，左侧安全箱已有 2 件 | [收集与对换](../../container.md#收集与对换) |
| 贝果-局内 | [hud_backpack.webp](hud_backpack.webp) | 局内按 B 打开的背包页：背包 4/20（S、A 材料各 2 件），安全箱 5 格全空，左下「R 整理」。无损，单独采集，不属于上述那次运行 | [退出前整理背包](../../settle.md#退出前整理背包) |
| 贝果-局内 | [pause_menu.webp](pause_menu.webp) | 暂停菜单「战况」页，底栏脱离卡死、暂离、退出 | [退出与结算提示](../../settle.md#退出与结算提示) |
| 贝果-退出确认 | [exit_confirm.webp](exit_confirm.webp) | 「是否确认退出战斗？」，副文说明退出后仅保留安全箱内物资 | [退出与结算提示](../../settle.md#退出与结算提示) |
| 贝果-结算 | [result_exit_empty.webp](result_exit_empty.webp) | 非支持出生点主动退出：标题 DEFEAT，收益 0，时长 00:00:02 | [退出与结算提示](../../settle.md#退出与结算提示) |
| 贝果-结算 | [result_exit_with_safe.webp](result_exit_with_safe.webp) | 采集后主动退出：标题仍是 DEFEAT，收益 245000，撤离点「无」，时长 00:00:56 | [退出与结算提示](../../settle.md#退出与结算提示) |
| 贝果-仓库 | [warehouse_after_settle.webp](warehouse_after_settle.webp) | 结算后仓库：撤离奖励 1 件，安全箱 5 件，仓库 221/280 | [入仓核验](../../settle.md#入仓核验) |
| 贝果-竞拍卡转化提示 | [settle_auction_coin_notice.webp](settle_auction_coin_notice.webp) | 3.4 结算时带出竞拍卡的提示：「竞拍卡已转化为竞拍硬币」，下方 14 个格子里 1 个竞拍硬币 50000，底部「确认」 | [退出与结算提示](../../settle.md#退出与结算提示) |
| 贝果-竞拍卡转化提示 | [settle_auction_coin_notice_two_buttons.webp](settle_auction_coin_notice_two_buttons.webp) | 同一提示的双按钮样式：底部左「前往竞拍」、右「确认」；「确认」文字框 (1098,814)–(1158,852)。出现条件尚未确认 | [退出与结算提示](../../settle.md#退出与结算提示) |
| 贝果-仓库 | [warehouse_after_deposit.webp](warehouse_after_deposit.webp) | 入仓后、出售前：背包和安全箱为空，仓库 226/280，左下「放入仓库」，右下「返回研究站」 | [入仓核验](../../settle.md#入仓核验) |
| 贝果-仓库 | [sell_quick_select.webp](sell_quick_select.webp) | 批量出售的「快速选择」弹窗，未选条件，符合数量 0 | [筛选与出售等待](../../settle.md#筛选与出售等待) |
| 贝果-仓库 | [sell_confirm.webp](sell_confirm.webp) | 「确认出售以下道具」，2 件，预估价值 230000 | [出售与结算核验](../../settle.md#出售与结算核验) |
| 贝果-仓库 | [sell_gained.webp](sell_gained.webp) | 出售后「获得」230000 齿轮硬币 | [出售与结算核验](../../settle.md#出售与结算核验) |
| 贝果-商店 | [shop_keycard_counter.webp](shop_keycard_counter.webp) | 3.4 大富豪商店，左栏「常驻商店」，上方已选「门卡专柜」；第一页 10 张门禁卡 | [开房卡](../../keycard.md#门禁卡清单) |

「贝果-拟态单质提示」本次没有出现，参考帧见 [safe_and_notice](../safe_and_notice/README.md)。

## 尚未覆盖

这些画面本次运行没有经过，目前没有参考帧：

- 「贝果-卡包」：卡包整屏参考帧未入本目录，卡包画面截图见 [keycard](../keycard/README.md)
- 主页面达塔前与达塔对话
- 选图「常规」页签，以及雅努斯和城郊的「困难」页签
- 非零投资的投资页
- 局内电梯选项
- 满箱对换失败
- 战斗失败或超时的结算
- 满仓与撤离奖励提示弹窗
- 启动恢复时的仓库转存
- 出售后、不带「+货币」临时提示的仓库（本次运行出售后马上离开，没有稳定帧）
