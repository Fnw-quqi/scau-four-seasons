---
name: wushan-fieldwork
description: 五山校园实拍视频两级采证、脱敏 L1 路书编录、按需 L2 原画精抽与覆盖地图构建校验。用于把校园实拍素材转为可检索的公开路书并在开工建模前按时间窗精抽高清参考帧。单体建筑精修请用 wushan-site-edit，地形高程与通行问题请用 wushan-terrain。
---

# 五山实拍采证与路书编录

按公开层与本机私密层分离的原则处理校园实拍素材。工具说明见[实拍路书工具](../../../tools/fieldwork/README.md)，社区路书规范见[路书目录说明](../../../docs/progress/fieldwork/README.md)；现行公开路书统一采用 **Schema v2（视频主线：顶层连续 `track` + 语义大段 `segments`）**，校验规则以 `tools/fieldwork/validate.py` 为准（向下兼容旧版 [route.v1.schema.json](../../../docs/progress/fieldwork/schema/route.v1.schema.json)）。

## 严守公开层与私密层红线

- **绝不进 Git**：原始视频、实拍照片、原始 `.gpx` 轨迹文件、本机映射 `manifest.local.json`、`source_map.local.json`、九宫格联系表、缩略图、480p 预览片、L2 原画高清帧与逐物档案只留在未入库的本机目录（下文以 `<local-dir>` 表示）；地图构建产物默认输出到 `.wushan-parts/fieldwork/`，同样不入库。
- **可以进 Git**：`docs/progress/fieldwork/routes/<video_id>.json` 脱敏 L1 路书与通用工具、文档。
- **严禁写入公开文本**：本机盘符、用户目录或绝对路径、原始视频文件名、`.gpx` 文件名或路径、原始 GPS 经纬度、手机型号或设备序列号、路人人脸特写、车牌号、学号、手机号与宿舍房号私人物品。

## L1 轻量路书 SOP（Schema v2）

一条视频 = 一条完整连续 `track`（轨迹点列，承载时间、校内平面坐标与画质/周边实景说明）+ 若干语义大段 `segments`（按路口、片区或画质变化划分，承载可见楼栋、永久主构造与观察记录）。**不再强制按 60 m 碎 OSM 路切段，也无需手填 `road.segment_key`**；道路覆盖与趟次方向由 `build.py` 按紧阈值自动几何匹配算出（横向 ≤ 4 m、航向角 ≤ 30°、双路歧义差 ≥ 1.5 m）。

### 定轨优先级（新拍视频必看）

1. **优先本机导入 WGS84 `.gpx`（0-token 生成连续轨迹）**：拍摄时同步记录 WGS84 原始坐标 `.gpx`，在 `extract_l1.py` 传入 `--gpx`（或将同名 `.gpx` 放在原视频同目录自动探测；视频缺少 `creation_time` 时可用 `--gpx-offset` 指定首点对齐到第几秒）。脚本会自动拦截 GCJ-02 火星坐标，仅将脱敏后的校内平面米制坐标 `xy` 与秒数写入本机 `<local-dir>/gpx_tracks/<video_id>.track.json`（`track_source: "gpx"`），**严禁把 `.gpx` 提交进 Git 或在公开 JSON 中提及 `.gpx` 文件名**。
2. **无 GPX 时（大白话骨架 + AI 初稿 + 网页拉线纠偏）**：先由作者口述大白话路线骨架，再由 AI 对照联系表与候选清单产出连续轨迹初稿（`track_source: "ai_draft"`，全部标 `review_status: "unverified"`），最后在本机覆盖地图网页用「点图拉线纠偏」拖动节点对齐视频画面，消除全部物理异常后再锁定 `human_verified`。

### 编录四步流程

1. **0-token 本机预处理**：在仓库根目录运行 `extract_l1.py`，调用本机 `ffprobe`/`ffmpeg` 读取基础时长与拍摄年月（丢弃设备与定位标签），默认按 `0.2 fps`（不足 60 秒自动 `0.5 fps`）生成带时间戳的 3×3 九宫格联系表、缩略图与周边道路（含校外 500 m 邻近路）/楼栋候选清单。需要网页看片或加密复核转弯处时，追加 `--preview-video` 生成本机 480p 预览片。

~~~sh
python3 -I tools/fieldwork/extract_l1.py \
  --input "<video-file>" \
  --video-id vid-YYYYMM-ts-route-01 \
  --title "片区 · 起点至终点" \
  --districts taishan \
  --local-dir "<local-dir>" \
  --preview-video \
  --gpx "<optional-wgs84.gpx>"
~~~

2. **编录 Schema v2 连续轨迹与语义大段**：结合联系表、候选清单（[roads.csv](../../../docs/progress/districts/roads.csv) / [exteriors.csv](../../../docs/progress/districts/exteriors.csv)）编写 `docs/progress/fieldwork/routes/<video_id>.json`。
   - 顶层写入 `schema_version: 2`、`track_source`（`gpx` / `ai_draft` / `human_edit` / `migrated_v1`）、`edit_version`（正整数乐观锁）与完整连续的 `track[]`。每个点必填 `t_sec` 与校内平面米制 `xy`，按需保留 `label`、`certainty`、`rating`、`scenery_note`（≤ 120 字周边实景说明，严禁写入任何隐私或路径）、`locked`（时间锁，避免网页拉线时被改写时间）、`t_end_sec`（原地停留离开秒数）与 `break_before`（显式断轨，仅用于真实跳段且禁止插值）。
   - `segments[]` 按真实路口、大段或画质变化划分，可选填 `label` 标注语义段名，无需填写 `road` 或 `anchors`。可见楼栋使用标准 `building_id`（如 `TS-015`）；底图暂缺轮廓的未定位楼栋同样照实记录。
   - 按需填写光照时段 `time_of_day`（路线级 `day`/`night`/`mixed`，片段级 `day`/`night`，须与 `quality` 一致）与五档评级 `rating`（`excellent` 很好 / `good` 好 / `fair` 中 / `poor` 差；覆盖索引中未拍为 `uncovered`）。
3. **强制三态、夜景降级与 12-29 编录硬纪律**：
   - 每条观察项必填 `certainty`：`observed`（画面清楚可见，必填 `t_sec` 且 `basis: "video_frame"`）、`estimated`（地图依据 `map` 或视觉估算 `visual_estimate`）、`unreadable`（过暗、过远或遮挡，`basis: "occluded_or_dark"`）。
   - 周边绿化与路侧构造优先使用 `greenery`（行道树与绿化带泛称，不猜具体树种）与 `roadside_facility`（围墙、护栏、路缘花池、路柱、岗亭、围网、候车亭等）。
   - 当片段 `quality` 为 `night` 或 `backlight_shaky` 时，必须设 `night_degraded: true`；**只允许记录**路线走向、可见建筑大体量与位置关系、显著光源，以及轮廓清楚的泛称绿化（`greenery`）或路侧设施（`roadside_facility`）。对 `signage`、`material`、`railing_count`、`tree_species` 四类细部严禁猜写，若需登记待核则 `certainty` 必须为 `unreadable`。夜景段若标 `rating: "excellent"`，`validate.py` 会发出警告，须确认近距离照明确实清晰无暗部脑补。
   - AI 初标时，路线顶层与所有片段的 `review_status` 一律写 `"unverified"`。
   - **严禁把未人工核验（`unverified`）的旧路书当硬防坑规则灌给子代理**：未核验旧稿可能含错绑或跳点，喂给下游代理会造成先验毒化、错上加错。
   - **严禁脑补“视频剪辑跳接”圆场**：遇到轨迹瞬移、同秒异位、超速或断轨，必须立即停下重查画面与底图，查明真实路线或标出待作者核对，绝不编造“视频被剪辑过”来强行解释。
   - **长视频拆段与转弯加密复核**：超过 **6 分钟**的长视频必须拆段编录，防止后半段注意力衰减飘移；当 5 秒联系表看不清路口转弯方向时，允许从本机 480p 预览片按 **1 fps** 做局部加密复核，不得凭猜转弯。
4. **物理连续性体检与网页拉线核验**：交付前必跑 `validate.py` 做 Schema、主键、三态防致幻、隐私正则与**物理连续性体检**（步行 ≤ 4.5 m/s、骑行/混合 ≤ 15.0 m/s、定点环拍 ≤ 6.0 m/s，检测超速、跳变、同秒异位、显式断轨与越界）。`unverified` 草稿阶段物理异常会报警告并在地图标红；再运行 `build.py --out .wushan-parts/fieldwork --serve 4387 --local-dir "<local-dir>"` 在本机 `127.0.0.1` 打开网页，结合只读视频流用「点图拉线纠偏」把红点逐一拖顺，经作者人工核对且零物理异常后，方可锁定 `review_status: "human_verified"`（已核验路书存在任何物理异常都会被 `validate.py` 硬拦截）。

## 单点手机 GPS 防误导

手机视频元数据通常只记录一个静止起点坐标，且校园内实测漂移可达数米至三百余米，不能代表真实路线。

- 原始经纬度仅允许在 `extract_l1.py` 本机内存中换算为粗略候选片区提示与本机起点校验提示，**严禁写入公开 JSON**。
- **严禁由单点 GPS 直接生成起点或自动吸附轨迹**。公开 `track[].xy` 必须采用校内平面米制坐标（允许主底图包围盒外扩 800 m 以容纳校外接驳段，自动拦截广州经纬度形态），依据 WGS84 `.gpx` 脱敏转换或沿途可辨地标、官方道路与网页人工校准确定。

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

从仓库根目录运行以下全部命令，确认零报错且暂存区不含 `<local-dir>`、`.gpx`、`.wushan-parts/` 或本机媒体文件（投稿流程另见 [CONTRIBUTING.md](../../../CONTRIBUTING.md)）：

~~~sh
python3 -I tools/fieldwork/validate.py --routes docs/progress/fieldwork/routes
python3 -I tools/fieldwork/test_fieldwork.py -v
python3 -I tools/fieldwork/build.py --out .wushan-parts/fieldwork
git diff --cached --check
python3 -I tools/ci/check_contributions.py
~~~

---

本 Skill 文档采用 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/deed.zh-hans)（`CC-BY-4.0`）许可。
