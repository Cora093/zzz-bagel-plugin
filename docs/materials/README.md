# 画面素材

本目录保存开发文档引用的画面截图、裁剪图和离线对比基准。`docs/` 不进 `bagel.zip`，素材不影响用户安装。

## 目录

| 目录 | 内容 |
| --- | --- |
| [screens](screens/README.md) | 每个 screen_info 画面的整屏参考帧 |
| [item_badges](item_badges/README.md) | 物品角标源图、局内参考帧、品质取样与模板重建参数 |
| [minimap_heading](minimap_heading/README.md) | 小地图镜头朝向识别的离线对比基准 |
| [safe_and_notice](safe_and_notice/README.md) | 安全箱锁定格、时钟空格与拟态单质提示 |
| [spawn_points](spawn_points/README.md) | 出生位置代表帧与小地图定位对照 |
| [minimap_locate](minimap_locate/README.md) | 小地图定位难例裁图 |
| [keycard](keycard/README.md) | 门禁卡浮窗与房卡门刷卡提示 |
| [energy_barrier](energy_barrier/README.md) | 能量屏障识别的受阻画面裁图 |
| [misc](misc/README.md) | 不成专题的单张画面 |

## 素材规范

新增或替换素材时按以下规则处理。

### 格式

| 用途 | 格式 |
| --- | --- |
| 模板裁剪源、识别基准、离线对比素材 | 无损 WebP |
| 裁剪图、拼图、标注图 | 无损 WebP |
| 只做文档插图、不做识别依据的整屏图 | 可以用 WebP q90 |
| 原样引用的外部图片，例如 issue 附件 | 保留原文件和原字节 |
| 视频 | 不收；需要时序证据时存关键帧，并写明帧时间 |

- 不确定用途时用无损。有损文件无法恢复精度。
- 已有的有损文件不重新编码，在目录 README 中标明“有损”，并说明不能作为模板裁剪源。
- 写文件用 `cv2.imencode('.webp', img, [cv2.IMWRITE_WEBP_QUALITY, 101])` 加 `ndarray.tofile(path)`，质量值 101 表示无损；q90 写 90。不用 `cv2.imwrite`，它在 Windows 中文路径下会失败。

主仓测试仓的截图规范以 WebP q90 为默认，精度敏感的图另存 PNG。本仓不另存 PNG 原图，所以默认无损；判断哪些图可以有损的标准与主仓一致。

### 尺寸

- 整屏图保存 1920×1080 原生分辨率，不缩放，坐标与 `screen_info` 的 `pc_rect` 一致。
- 缩放过的图只做插图，并在目录 README 中注明缩放来源。
- 裁剪图在目录 README 或 JSON 中写明裁剪矩形。

### 目录与命名

- 素材放在 `docs/materials/<专题>/`，不放进 `bagel/`。
- 文件名用小写英文和下划线，写清画面状态，例如 `warehouse_after_notice.webp`。
- 每个专题目录有 `README.md`，写用途和整体来源。以下三类图在 README 中逐个注明：有损、缩放、外部原样引用。

### 隐私与体量

- 遮挡账号标识（UID）后再入库，遮挡区域不能覆盖识别要用的像素。
- 单个文件不超过 2 MB，本目录总量不超过 30 MB。大批量回归素材不进本仓，改放本仓 Release 附件（见下文「批量回归评测集」）；本目录只保留少量难例和临界样本。
- 快到上限时，测试和识别都不用、只在重建模板或人工复核时才用的源图，可以从仓内删除，原文件留在 git 历史中。所在目录的 README 写明删除了哪些文件，以及用 `git restore --source=<tag> -- <路径>` 取回的方法。现有例子见 [item_badges](item_badges/README.md#已移出仓库的源图)。

## 批量回归评测集

需要用大量带标注样本对比识别算法效果时，把评测集打成 zip 作为本仓 GitHub Release 附件发布，不进 git 历史。登记表在 `tests/datasets.json`，由 `tests/tools/dataset.py` 下载、校验 SHA256 并解压到本机 `.dataset/`（可通过 `BAGEL_DATASET_DIR` 修改）。

### 命名与版本

- Release tag：`dataset-<专题>-<序号>`，序号从 `1` 起递增（如 `dataset-minimap-1`）。不能以 `v` 开头，避免触发插件发版工作流。
- Release 属性：必须标记为预发布（Pre-release），且不设为 Latest，避免影响插件正式版本的 Release。
- 压缩包与目录名：`<专题>-<序号>.zip`，解压后顶层目录为 `<专题>-<序号>/`。
- 首批专题：`minimap`（含小地图定位与镜头朝向）。黑水屏障识别不做批量评测集。

### 标注清单格式

压缩包内包含 `<名称>/manifest.json` 与 `<名称>/frames/*.webp`（无损 WebP）。`manifest.json` 字段如下：

- 顶层：`name`（评测集名称）、`minimap_rect`（1080p 小地图裁剪矩形 `[left, top, right, bottom]`）、`conventions`（坐标与角度约定说明）、`samples`（样本列表）。
- 每条样本：
  - `id`：样本编号，如 `locate-00001`、`heading-00001`。
  - `file`：相对评测集目录的图片路径，如 `frames/locate-00001.webp`。
  - `task`：任务类型，`locate`（定位）或 `heading`（镜头朝向）。
  - `map` / `layer`：地图名与带地图前缀的分层名。
  - `x` / `y`：地图全局坐标。
  - `source`：来源信息，`run`（实机会话名）与 `time`（时间戳）。
  - `hard`（仅 `locate`）：布尔值，是否为定位丢失难例。
  - `angle`（仅 `heading`）：镜头朝向标签（度，右为 0 度、逆时针为正，取 1 秒直线位移方向）。
