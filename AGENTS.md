# AGENTS.md（贝果计划插件）

一条龙（ZenlessZoneZero-OneDragon）的插件仓库，放在主仓 `plugins/<仓库名>/` 下。插件代码在 `bagel/`，测试在 `tests/`。主仓根 `AGENTS.md` 的约定不适用于本仓库。

## 检查

- 测试：`PYTHONPATH=<主仓>/src uv run pytest tests/`。pytest 依赖主仓，CI 不跑，提交前在本机跑。
- 小地图定位与朝向的批量评测集不在仓库里：`python tests/tools/dataset.py download minimap` 下载后，`pytest` 里的评测测试才会运行（未下载时自动跳过）；登记表 `tests/datasets.json`，何时更新与如何发布见 `tests/tools/build_minimap_dataset.py` 的说明。
- CI 同款检查：`uvx ruff@0.16.2 check .` 和 `python tests/tools/check_repo_rules.py`。后者检查相对导入、`DEFAULT_GROUP`、CHANGELOG 格式、文档链接、全仓本地绝对路径、内置静态数据与界面区域边界；插件布局与 `plugin.json` 由 CI 里官方 plugin-tools 的 `validate_plugin.py --strict` 检查。
- 新约定能写成检查的，加进 `tests/tools/check_repo_rules.py` 或 `ruff.toml`，不写进本文件。

## 需要判断的约定

- 改代码与盲审前先看根目录 `LESSONS.md`（高频返工错题本）；同一问题在不同日期复现 3 次（`Seen 3×`）且能机械判定的，优先编译进 `tests/tools/check_repo_rules.py` 或单测并从 `LESSONS.md` 移除。
- 只改本仓库。要改主仓（`src/`、`docs/`、`config/`、`pyproject.toml` 等）先问用户；框架缺的能力先在插件内解决。
- 插件必须自包含：资源路径从 `defs.PLUGIN_DIR` 取，不读工作目录里的同名副本。
- 1080p 坐标可以硬编码。注释用中文。
- 给玩家看的文字（README、`bagel/usage.py`、设置页、日志）只写结果，不写判定机制。
- 改了玩家能感知的行为，在 `CHANGELOG.md` 的 `## 未发布` 下按「新增 / 变更 / 修复」加一行面向玩家的短句。
- 发版：`bagel/plugin.json` 的 `version` 与 `versionCode` 一起递增，把 `## 未发布` 改成 `## <version> — YYYY-MM-DD`，推 tag `v<version>`，Release 由 CI 生成。
- GitHub Release 创建后，CI 将原包 `bagel.zip` 同步到 CNB 同名版本并回下载校验 SHA256。仓库 Secret `CNB_TOKEN` 仅授予 `cora093/zzz-bagel-plugin-mirror` 的 `repo-release:rw` 权限。补同步时在 Actions 的 `Sync CNB Mirror` 选择 `main`，输入已发布的 tag。哈希冲突时先排查，禁止覆盖或重打 tag。
- PR 用 squash 合入并删分支（锁定已审 SHA，防合并前远端新增未审提交）：`gh pr merge <PR> --squash --delete-branch --match-head-commit <reviewed_sha> --subject "<type>(bagel):<中文描述>（#<issue>）" --body ""`。
