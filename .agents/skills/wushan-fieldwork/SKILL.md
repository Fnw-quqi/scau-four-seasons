---
name: wushan-fieldwork
description: 五山校园实拍视频两级采证、脱敏 L1 路书编录、按需 L2 原画精抽与覆盖地图构建校验。用于把校园实拍素材转为可检索的公开路书并在开工建模前按时间窗精抽高清参考帧。单体建筑精修请用 wushan-site-edit，地形高程与通行问题请用 wushan-terrain。
---

# 五山实拍采证与路书编录

按公开层与本机私密层分离的原则处理校园实拍素材。工具说明见[实拍路书工具](../../../tools/fieldwork/README.md)，社区路书规范见[路书目录说明](../../../docs/progress/fieldwork/README.md)，字段定义以 [route.v1.schema.json](../../../docs/progress/fieldwork/schema/route.v1.schema.json) 为准。

## 严守公开层与私密层红线

- **绝不进 Git**：原始视频、实拍照片、本机映射 `manifest.local.json`、九宫格联系表、缩略图、L2 原画高清帧与逐物档案只留在未入库的本机目录（下文以 `<local-dir>` 表示）；地图构建产物默认输出到 `.wushan-parts/fieldwork/`，同样不入库。
- **可以进 Git**：`docs/progress/fieldwork/routes/<video_id>.json` 脱敏 L1 路书与通用工具、文档。
- **严禁写入公开文本**：本机盘符、用户目录或绝对路径、原始视频文件名、原始 GPS 经纬度、手机型号或设备序列号、路人人脸特写、车牌号、学号、手机号与宿舍房号私人物品。

## L1 轻量路书 SOP

每条新实拍视频先跑 L1，低成本记录「几分几秒经过哪段路、看到哪几栋楼、画质是否适合建模」。

1. **0-token 本机预处理**：在仓库根目录运行 `extract_l1.py`，调用本机 `ffprobe`/`ffmpeg` 读取基础时长与拍摄年月（丢弃设备与定位标签），默认按 `0.2 fps`（不足 60 秒自动 `0.5 fps`）生成带时间戳的 3×3 九宫格联系表、关键帧缩略图与周边道路/楼栋候选清单。

~~~sh
python3 -I tools/fieldwork/extract_l1.py \
  --input "<video-file>" \
  --video-id vid-YYYYMM-ts-route-01 \
  --title "片区 · 起点至终点" \
  --districts taishan \
  --local-dir "<local-dir>"
~~~

2. **对照候选清单看图编录**：逐张查看九宫格联系表，结合候选道路（[roads.csv](../../../docs/progress/districts/roads.csv)）与登记楼栋（[exteriors.csv](../../../docs/progress/districts/exteriors.csv)）编写 `docs/progress/fieldwork/routes/<video_id>.json`。
   - 绑定官方道路时同时填 `osm_id`、`part` 与 `segment_key`（如 `roads:<osm_id>:0` 或跨界延伸段 `context_roads:<osm_id>:<part>`），纯场地内部可填 `null`。底图编译期会自动标注 `road_tier`（`primary` 主要道路 / `secondary` 次要支路 / `foot` 步道阶梯），并将各锚点投影切分为 `road_spans` 逐处子段覆盖。
   - 可见楼栋使用标准 `building_id`（如 `TS-015`）；底图暂缺轮廓的未定位楼栋同样应照实记录。
   - 按需填写光照时段 `time_of_day`（路线级 `day`/`night`/`mixed`，片段级 `day`/`night`，须与 `quality` 一致）与五档评级 `rating`（`excellent` 很好 / `good` 好 / `fair` 中 / `poor` 差；覆盖索引中未拍为 `uncovered`）。同一条长路若各处画质或视野有差异，可在 `anchors[]` 逐点填 `rating` 与 `scenery_note`（≤ 120 字周边实景说明，严禁写入任何隐私或路径）。
3. **强制三态与夜景降级防脑补**：
   - 每条观察项必填 `certainty`：`observed`（画面清楚可见，必填 `t_sec` 且 `basis: "video_frame"`）、`estimated`（地图依据 `map` 或视觉估算 `visual_estimate`）、`unreadable`（过暗、过远或遮挡，`basis: "occluded_or_dark"`）。
   - 周边绿化与路侧构造优先使用 `greenery`（行道树与绿化带泛称，不猜具体树种）与 `roadside_facility`（围墙、护栏、路缘花池、路柱、岗亭、围网、候车亭等）。
   - 当片段 `quality` 为 `night` 或 `backlight_shaky` 时，必须设 `night_degraded: true`；**只允许记录**路线走向、可见建筑大体量与位置关系、显著光源，以及轮廓清楚的泛称绿化（`greenery`）或路侧设施（`roadside_facility`）。对 `signage`、`material`、`railing_count`、`tree_species` 四类细部严禁猜写，若需登记待核则 `certainty` 必须为 `unreadable`。夜景段若标 `rating: "excellent"`，`validate.py` 会发出警告，须确认近距离照明确实清晰无暗部脑补。
   - AI 初标时，路线顶层与所有片段的 `review_status` 一律写 `"unverified"`。
4. **门禁校验与人工复核**：运行 `validate.py` 通过 Schema、底图主键、三态防致幻与隐私正则检查；再运行 `build.py --out .wushan-parts/fieldwork --serve 4387 --local-dir "<local-dir>"` 在本机 `127.0.0.1` 只读直连缩略图与原视频（白名单 HTTP 206 流，不写入 `--out` 且绝不进 Git）拖动时间轴核对路线走向，经拍摄者或作者人工核对后，方可将对应条目的 `review_status` 改为 `"human_verified"`。

## 单点手机 GPS 防误导

手机视频元数据通常只记录一个静止起点坐标，且校园内实测漂移可达数米至三百余米，不能代表真实路线。

- 原始经纬度仅允许在 `extract_l1.py` 本机内存中换算为粗略候选片区提示，**严禁写入公开 JSON**。
- **严禁由单点 GPS 直接生成起点或自动吸附轨迹**。公开 `anchors[].xy` 必须采用校内平面米制坐标（范围 `x ∈ [-1600, 1700]`、`y ∈ [-900, 1300]`，自动拦截经纬度形态），依据时间锚点、沿途可辨地标、官方道路折线与人工校准确定。

## L2 开工按需精抽 SOP

只有当具体楼栋或路段排期开工精修时，才触发 L2，避免全校铺开时过度抽帧与数据膨胀。

1. 先在覆盖地图或公开 L1 路书中查出目标站点对应的 `video_id` 与起止秒。
2. 运行 `extract_l2.py` 按需抽取 10–30 张原分辨率高清帧到 `<local-dir>/l2_frames/<site-id>/`：

~~~sh
python3 -I tools/fieldwork/extract_l2.py \
  --local-dir "<local-dir>" \
  --video-id vid-YYYYMM-ts-route-01 \
  --site-id TS-013 \
  --start 75 --end 100 --fps 1.0
~~~

3. 在 `<local-dir>` 内编写本地逐物档案，每条记录绑定精确 `t_sec`、帧文件与三态事实，并**严格区分 `permanence`**：
   - `permanent`：建筑本体、门窗分格、屋檐、台阶、坡道、护栏、固定铺装、灯杆与乔木主干等永久构造。
   - `temp`：商铺招牌、横幅、流动摊点、临时堆物、停放单车等易变物体，建模时按需取舍，绝不把临时物写死成永久建筑。
4. 进入 Blender 单体精修请转用 [wushan-site-edit](../wushan-site-edit/SKILL.md)；排查地形接缝、高程与通行请转用 [wushan-terrain](../wushan-terrain/SKILL.md)。

## 提交前自检

从仓库根目录运行以下全部命令，确认零报错且暂存区不含 `<local-dir>`、`.wushan-parts/` 或本机媒体文件（投稿流程另见 [CONTRIBUTING.md](../../../CONTRIBUTING.md)）：

~~~sh
python3 -I tools/fieldwork/validate.py --routes docs/progress/fieldwork/routes
python3 -I tools/fieldwork/test_fieldwork.py -v
python3 -I tools/fieldwork/build.py --out .wushan-parts/fieldwork
git diff --cached --check
python3 -I tools/ci/check_contributions.py
~~~

---

本 Skill 文档采用 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/deed.zh-hans)（`CC-BY-4.0`）许可。
