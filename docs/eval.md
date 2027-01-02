# 小地图批量评测集（v2）

批量评测集作为本仓库预发布 Release 附件分发，不进 git 历史；登记表在 `tests/datasets.json`，记录 tag、下载地址、SHA256、样本数与基线门槛。

## 下载与缓存

```bash
python tests/tools/dataset.py list
python tests/tools/dataset.py download minimap
```

默认解压到 `.dataset/minimap-v2/`，可通过环境变量 `BAGEL_DATASET_DIR` 指定独立缓存目录；下载强制校验 SHA256 与 `schema_version == 2`，失败自动删除坏包。

## v2 清单格式（`manifest.json`）

顶层目录为 `minimap-v2/`，含 `manifest.json` 与 `images/*.webp`（全部为 201×201 无损 WebP 裁图）：

```json
{
  "schema_version": 2,
  "version": "minimap-v2",
  "samples": [
    {"id": "locate-00001", "file": "images/locate-00001.webp", "map": "城郊幻境",
     "has_minimap": true, "heading": null,
     "locate": {"layer": "城郊幻境/Custom3", "x": 161, "y": 337, "hard": false},
     "tags": ["locate"]},
    {"id": "heading-00742", "file": "images/heading-00742.webp", "map": "黑水基地",
     "has_minimap": true, "heading": 274.0, "locate": null,
     "tags": ["heading", "human_labeled"]},
    {"id": "negative-00001", "file": "images/negative-00001.webp", "map": "黑水基地",
     "has_minimap": false, "heading": null, "locate": null,
     "tags": ["no_minimap"]}
  ],
  "sequences": []
}
```

- `has_minimap`：`false` 表示无图负例，此时 `heading` 与 `locate` 均为 `null`，期望算法拒答。
- `heading`：镜头朝向真值（度，右为 0°，逆时针为正）；未标注时为 `null`。
- `locate`：定位真值（`layer`、`x`、`y`、`hard`）；未标注时为 `null`。
- `sequences`：预留连续帧序列列表，当前为空时评测自动跳过。

## 运行评测与基线回归

```bash
# 输出 4 块指标（朝向正例、无图负例、定位、连续序列），支持 --json
python tests/tools/eval_minimap.py
python tests/tools/eval_minimap.py --json report.json

# 未下载评测集时仅跳过实包基线回归，其余单测全量运行
pytest tests/test_minimap_dataset.py -v
```
