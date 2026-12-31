# 分享路线

录出一条又快又稳的路线，欢迎提 PR，让它成为其他人的默认路线。改代码前先读 [AGENTS.md](AGENTS.md) 和[开发文档](docs/README.md)。反馈问题和功能建议请提 [issue](https://github.com/Cora093/zzz-bagel-plugin/issues)。

## 提交什么

1. 把路线文件从工作目录复制到 `bagel/assets/game_data/bagel/routes/`，文件名改成 `<route_id>.sample.route.json`。程序会核对文件名与 `route_id` 是否一致。
2. 把路线里的 `route_id` 和 `name` 改成有辨识度的名字，例如 `录像店-速刷`。`route_id` 必须去掉 `custom_` 前缀：这个前缀只用于本地自定义路线，带着它发布，用户点「复制」时会报错。
3. 需要在首次使用时自动开启的路线，按模式登记：
   - 跑刀：在 `bagel/assets/game_data/bagel/spawn_points.yml` 给对应出生点填 `initial_route`。
   - 开房卡：在 `bagel/assets/game_data/bagel/keycard_rooms.yml` 填 `initial_room_route` 和 `initial_entry_routes`，规则见[开房卡默认路线](docs/keycard.md#默认路线)。

   不需要自动开启的路线不登记。已有用户的开启选择不会因为新路线发布而改变。

PR 描述里写清楚：出生点、走法要点（为什么这样绕）、适合的练度和角色、大约能开几个箱子。附截图或录屏更好。

## 文件位置

| 内容 | 位置 |
| --- | --- |
| 默认路线（随插件发布，只读） | `bagel/assets/game_data/bagel/routes/` |
| 出生点清单 | `bagel/assets/game_data/bagel/spawn_points.yml` |
| 开房卡房间清单 | `bagel/assets/game_data/bagel/keycard_rooms.yml` |
| 自定义路线 | 工作目录 `plugin_data/bagel/routes/custom_*.route.json` |
| 当前开启的路线 | 工作目录 `plugin_data/bagel/route_settings.yml` |
| 路线数据记录（保留 7 天） | 工作目录 `plugin_data/bagel/route_records.jsonl` |
| 故障、连续失败达限及核账等业务截图（启动时清理超过 3 天的图片，总量目标 500 MiB） | 工作目录 `plugin_data/bagel/screenshots/` |

运行期数据放在工作目录的 `plugin_data/bagel/`，与插件目录分开。插件升级会替换整个插件目录，但不会动 `plugin_data/bagel/`。
