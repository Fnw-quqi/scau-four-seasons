<!-- SPDX-License-Identifier: MIT -->
# 五山校园实拍路书与覆盖地图工具

本目录提供一套独立的校园实拍视频两级采证、脱敏 L1 路书校验与静态矢量覆盖地图构建工具，采用 **MIT** 许可，基于 **Python 3.10+ 标准库**（零第三方 Python 依赖）与零框架原生前端（零 npm 依赖），本机只需安装 `ffmpeg` 和 `ffprobe`。

> **与 `tools/terrain_survey/fieldwork.py` 的区别**：[tools/terrain_survey/](../terrain_survey/README.md) 下的 `fieldwork.py` 是 GPL-3.0-only 的地形踏勘现场核对脚本，依赖 `shapely` 等科学计算库；本目录 `tools/fieldwork/` 专职校园实拍视频路书编录与全校 606 路 / 372 栋建筑实拍覆盖地图，二者定位独立、互不冲突。覆盖地图作为独立静态页按需打开，不改动游戏运行包 `SHELL`、锁文件或首页预加载。

路书填写规范与隐私红线见 [docs/progress/fieldwork/README.md](../../docs/progress/fieldwork/README.md)，AI 采证流程见 [wushan-fieldwork Skill](../../.agents/skills/wushan-fieldwork/SKILL.md)。

## 目录与模块分工

| 文件 / 目录 | 职责 |
| --- | --- |
| `common.py` | 十区、光照时段（`time_of_day`: `day`/`night`/`mixed`）、五档评级（`excellent`/`good`/`fair`/`poor` 与未拍 `uncovered`）及观察类别常量（含 `greenery` 行道树绿化与 `roadside_facility` 路侧设施）、UTF-8 BOM 安全 CSV 读取、[base.json](../../src/campus/terrain74/inputs/geo/base.json) 与进度表映射（606 逻辑路 / 628 折线段、主要道路 `road_tier` 分级、372 栋登记楼 / 235 轮廓 / 6 处共享轮廓 / 128 栋未定位楼栋）、校内平面坐标校验与周边候选查询 |
| `extract_l1.py` | 0-token L1 预处理：调用 `ffprobe`/`ffmpeg` 读基础元信息（丢弃设备型号与原始 GPS），按 `0.2 fps`（短片 `0.5 fps`）生成带时间戳的 3×3 九宫格联系表、缩略图、本机 `manifest.local.json`、周边候选清单与含 `time_of_day`/`rating`/`scenery_note` 示例的 `.draft.json` 草稿 |
| `extract_l2.py` | L2 开工按需精抽：按 `video_id` 与起止秒从本机原片截取原分辨率高清帧到 `<local-dir>/l2_frames/<site-id>/`，用于具体楼栋或路段精修前建档 |
| `corridors.py` | 全校「主要道路走廊 + 岔路口/支路」确定性拓扑合并模型：将同名主干路（含别名归并与双幅并行路/桥面）合并为单线无折返主中轴并防重复计长，标注成员 `reversed`/`dual_lane` 与里程区间；将 `未命名` 路段按 `road_tier` 拆分为连续 2 度支链并基于连接主干与最近建筑自动命名，输出 `junctions` 岔路口刻度供地图与 OneDrive 索引复用 |
| `sync_catalog.py` | 本机素材库 Markdown 索引同步：结合公开 L1 路书、`corridors.py` 合并模型与本机 `<local-dir>/source_map.local.json`、`manifest.local.json`、`l2_*`，在素材库根目录生成总台账、在各原视频同目录生成同名 `.md` 侧记卡，并在 `按道路整理（AI维护）/` 下按「主要道路 / 岔路口与支路」生成整路档案（含里程覆盖、缺口与沿途岔路口），安全清理淘汰的旧碎段 `.md`（零物理切片、只写/删目标目录 `.md`，绝不改动原片，也不进 Git） |
| `validate.py` | 确定性门禁校验器：检查 [route.v1.schema.json](../../docs/progress/fieldwork/schema/route.v1.schema.json) 结构（向后兼容旧版路书，支持 `time_of_day`、五档 `rating`、锚点 `scenery_note`）、底图道路与楼栋主键、三态事实、夜景/晃动防脑补规则与夜景 `excellent` 提示、校内坐标边界、隐私脱敏正则，以及跨文件对向配对与单文件往返（`-rt-`）双向绑路对称性告警 |
| `build.py` | 编译期裁瘦底图（保留 `width_m`、`road_tier` 主要道路分级及 `corridors.py` 产出的 `corridors` 主干/支路合并模型）并合并 [roads.csv](../../docs/progress/districts/roads.csv)、[exteriors.csv](../../docs/progress/districts/exteriors.csv)、[buildings.csv](../../docs/progress/districts/buildings.csv) 与已校验 L1 路书，生成日/夜分桶统计、`road_spans` 逐处最优评级与 `road_passes` 逐趟索引，输出静态站点到 `.wushan-parts/fieldwork/`（不进 Git），支持 `--serve` 多线程本机只读预览、3D 引擎托管与按需 Cycles 街景接口 |
| `render_daemon.py` | 本机 Cycles 街景渲染守护模块：懒启动单个后台 Blender 进程，解析 Cycles stdout 实时进度并估算剩余时间（`stage`/`stage_label`/`progress`/`elapsed_sec`/`eta_sec`/`sample`/`total_samples`/`first_frame_done`），支持 `stop()` 主动释放显存/内存并保留再次懒启动能力 |
| `blender_streetview_worker.py` | 由 `render_daemon.py` 调用的后台 Blender 街景工作脚本：根据实拍地图坐标贴地求高、按需裁切周边场景并以 OPTIX/CUDA/CPU 渲染单帧 JPG |
| `test_fieldwork.py` | 标准库 `unittest` 回归测试：覆盖真实底图与 `road_tier` 分级、`road_spans` 投影切分、`/__local__/` 与 `/_local/` 白名单、HTTP 206 Range 流、3D 引擎 `.gz` 静态头规则与街景渲染接口，以及多类隐私泄露、时段矛盾、夜景强填细部、非法引用反例的自动拦截 |
| `web/` | 零构建纯静态 Canvas 2D 覆盖地图前端（`index.html`、`app.css`、`map.js`、`sidebar.js`、`local_mount.js`、`compare.js`、`streetview.js`、`app.js`），含独立严格 CSP，适配桌面与触屏 |

## 常用命令

以下命令均在仓库根目录运行，支持 `python3 -I` 隔离模式。`<video-file>` 与 `<local-dir>` 为你本机未入库的视频文件与本地工作目录占位路径（绝不提交到 Git）。

### 1. L1 预处理（抽九宫格联系表、缩略图与候选清单）

```sh
python3 -I tools/fieldwork/extract_l1.py \
  --input "<video-file>" \
  --video-id vid-202612-ts-route-01 \
  --title "泰山 · 路段起止示意" \
  --districts taishan \
  --local-dir "<local-dir>"
```

若 `ffmpeg` / `ffprobe` 不在系统 `PATH` 中，可追加 `--ffmpeg` / `--ffprobe` 指定可执行路径。

### 2. 校验所有公开 L1 路书

```sh
python3 -I tools/fieldwork/validate.py --routes docs/progress/fieldwork/routes
```

追加 `--strict-warnings` 可将警告升级为失败退出码。目录校验内置两类双向绑路对称性提醒（`WARN`，允许合理双幅/环线差异而不误杀）：

- **跨文件对向配对**（`n2s`↔`s2n`、`e2w`↔`w2e`、`cw`↔`ccw`、`in`↔`out`）：按 `(prefix, 方向轴)` 分组（支持跨版本后缀配对，不静默丢弃同向多文件；优先按相同后缀一一配对，剩余跨版本及单边多出文件与对端继续逐对校验），核对 `districts` 一致性、`segment_key` 集合重合度（Jaccard ≥ `0.6` 且单边独有 ≤ `2` 段）与 `road: null` 比例差（差值 ≥ `0.25` 且数量差 ≥ `2` 段时告警）。
- **单文件往返**（`-rt-` 且无跨文件配对）：核对非空绑路同时覆盖 `forward` 与 `reverse`（忽略 `stationary`），以及去回程 `segment_key` 集合 Jaccard 重合度（重合度 < `0.5` 且不满足合法闭合环线特征——前后半程各至少 `2` 个有向绑路段、跨半程共享非“未命名”路名且首尾同段或端点距离 ≤ `150m`——时告警）。

### 3. 构建覆盖地图并启动本地预览

```sh
python3 -I tools/fieldwork/build.py --out .wushan-parts/fieldwork --serve 4387
```

若本机有 `extract_l1.py` 产出的未入库素材目录，可追加 `--local-dir "<local-dir>"` 在内存中开启只读白名单媒体直连（支持 HTTP 206 `Range` 拖动播放，**绝不把本地文件拷贝到 `--out` 构建目录或写入 Git**）：

```sh
python3 -I tools/fieldwork/build.py --out .wushan-parts/fieldwork --serve 4387 --local-dir "<local-dir>"
```

顶栏「3D 同机位对比」支持直接加载含 `baseline_manifest.json` 的包目录，也可向下查找父目录中的两层子目录。重复传入 `--baseline-dir` 可合并多个目录，重复 ID 保留第一次找到的有效包，面板默认打开第一个包。

```sh
python3 -I tools/fieldwork/build.py --out .wushan-parts/fieldwork --serve 4387 --baseline-dir "<first-pack>" --baseline-dir "<more-packs>"
```

服务仅监听本机 `127.0.0.1`，在浏览器打开 `http://127.0.0.1:4387/` 即可按白天/夜景、主要道路分级（`road_tier`）与五档评级（很好/好/中/差/未拍）浏览全校 606 路逐处子段覆盖（`road_spans`）、372 栋建模盲区与视频时间轴。

默认「多线轨迹」每趟一线，顺向和逆向各靠行进方向右侧，箭头指向拍摄者的行进方向，原地环拍用居中虚线。颜色随锚点画质变化。每侧最多展开 4 趟，`+N` 表示该侧另有 N 趟。悬停某条线可追踪整条视频路线，点击线或角标可查看该折线全部趟次并跳播。顶栏「单线总览」切回各处最优画质。

`routes.bundle.json` 的 `road_passes[segment_key]` 按 `day`、`night` 分组，每个绑路片段生成唯一的 `video_id#seg_idx`。每趟保留起止秒、方向、整趟评级及按锚点切分的 `spans`，其中 `u0` 到 `u1` 为沿底图折线的里程占比。各组按画质从好到差、视频 ID 和片段序号排序，选「全部」时合并两组并按相同规则重排。`road_spans` 和 `road_coverage` 仍分别用于单线总览和道路统计。

> **逐秒对照隐私红线**：`--baseline-dir` 仅提供只读内存接口 `/_local/baseline/status.json`（未挂载时返回 `200 {"enabled":false,"packs":[]}`，不产生 404）与 `/_local/baseline/<id>/<relpath>`（严格校验 `baseline_manifest.json` 白名单、扩展名白名单 `.json/.jpg/.jpeg/.png/.webp/.mp4`、`Path.resolve().is_relative_to()` 与 MP4 `Range 206`），**绝不向 `--out` 拷贝任何图片/视频或写入任何本机路径**。非本机公开部署不会探测 `/_local/baseline/`，仍可在浏览器内通过「挂载目录」零服务器只读加载本地对照包。

#### 实景对比（实时 3D 校园引擎 + 本机 Cycles 按需渲染）

在 `--serve` 模式下可挂载已构建的 3D 校园引擎静态目录（默认若检测到 `engine/dist/index.html` 会自动挂载，传 `--engine-dir ""` 可关闭）及整校 `.blend` 底本，在地图顶栏「实景对比」中实现「实拍路况 vs 实时 3D / Cycles 渲染」左右分屏与卷帘/差值叠图：

```sh
python3 -I tools/fieldwork/build.py \
  --out .wushan-parts/fieldwork \
  --serve 4387 \
  --local-dir "<local-dir>" \
  --engine-dir engine/dist \
  --blend-file "<campus-blend>"
```

常用街景相关参数（均仅在 `--serve` 生效，**绝不向 `--out` 拷贝任何引擎文件或缓存图**）：

- `--engine-dir <dir>`：已构建的 3D 校园引擎静态目录，以只读方式挂载到 `/_local/engine/`，沿用 `engine/scripts/serve.mjs` 的 MIME 与预压缩 `.gz` 规则（引擎自行解压的 `.gz` 资产绝不误加 `Content-Encoding: gzip`）；
- `--blend-file <path>`：整校 `.blend` 底本路径，启用 `/_local/streetview/status`（含分段进度与预估倒计时字段）、`/warmup`、`/render`、`/stop`（主动停止后台 Blender 释放内存与显存，可再次懒启动）与 `/cache/<key>.jpg` 本机只读/缓存接口（服务退出时自动回收后台 Blender 进程）；
- `--blender <exe>`：可选，显式指定 Blender 可执行文件路径（不传则自动探测 `PATH` 与系统标准安装目录）；
- `--streetview-cache <dir>`：可选，街景 Cycles 渲染缓存目录（默认 `<local-dir>/streetview_renders`，未传 `--local-dir` 时默认构建目录同级 `streetview_renders`；传空字符串禁用）。

### 4. L2 开工按需精抽高清原画帧

```sh
python3 -I tools/fieldwork/extract_l2.py \
  --local-dir "<local-dir>" \
  --video-id vid-202612-ts-route-01 \
  --site-id TS-013 \
  --start 75 --end 100 --fps 1.0
```

默认输出到 `<local-dir>/l2_frames/<site-id>/`，可用 `--out` 覆盖输出目录，`--fps` 默认 `1.0`。

### 5. 同步本机素材库总台账、逐片侧记卡与按道路档案

可在任意本机原片素材库目录运行 `sync_catalog.py`，结合公开 L1 路书、`corridors.py` 全校走廊合并模型与 `<local-dir>`（含私密原片映射 `source_map.local.json`、`manifest.local.json` 及 `l2_frames/`、`l2_dossiers/`），在素材库根目录生成 `视频索引与状态总览.md`，在每条视频同目录生成同名 `.md` 侧记卡（若同目录存在同名不同后缀视频，自动退化为 `<名>.<后缀>.md` 防覆盖），并在 `按道路整理（AI维护）/` 目录按合并后的「主要道路（主干走廊）」与「岔路口与支路」生成 `道路实拍索引总览.md` 与整路 `.md` 档案（零物理切片，按走廊主中轴换算正向/反向里程、`mm:ss–mm:ss` 时间窗、待补拍缺口与沿途岔路口；非 `--dry-run` 时安全清理该目录内已淘汰的旧碎段 `.md`）：

```sh
python3 -I tools/fieldwork/sync_catalog.py \
  --media-root "<media-root>" \
  --local-dir "<local-dir>"
```

常用可选参数：

- `--routes <dir>`：公开 L1 路书目录（默认 `docs/progress/fieldwork/routes`）；
- `--source-map <file>`：显式指定原片相对路径与 `video_id` 的映射 JSON（覆盖 `<local-dir>/source_map.local.json`，格式为 `{"schema_version": 1, "mappings": {"subdir/clip_a.mp4": "vid-202612-demo-01"}}`）；
- `--catalog-name <name>`：根目录总台账文件名（默认 `视频索引与状态总览.md`）；
- `--dry-run`：仅输出将新建/更新/无变化/删除的 `.md` 文件列表与统计，不实际写盘或删除。

> **安全与隐私边界**：`sync_catalog.py` 仅写入素材库目录内的 `.md` 文本（清理旧碎段时仅限删除 `按道路整理（AI维护）/` 下已淘汰的 `.md` 且拦截软链接与非 `.md` 文件），绝不修改、移动或重命名任何视频或照片原文件；`source_map.local.json` 与生成的总台账/侧记卡均只留存本机，**绝不提交到 Git**。

### 6. 运行单元测试与仓库共建检查

```sh
python3 -I tools/fieldwork/test_fieldwork.py -v
git diff --cached --check
python3 -I tools/ci/check_contributions.py
```

提交 PR 前请按 [CONTRIBUTING.md](../../CONTRIBUTING.md) 核对暂存区，确认未混入 `<local-dir>` 或 `.wushan-parts/` 产物。

## 在浏览器安全预览本机缩略图与原视频

公开页面默认只加载脱敏后的矢量底图与 L1 路书，**不会探测任何本机绝对路径**；未提供本机素材时只展示路线与笔记，不出现报错或失效播放器。

如果你在本机保留了 `extract_l1.py` 生成的 `manifest.local.json`、`thumbs/` 和原视频（或 `--preview-video` 预览片），支持两种纯本机只读预览方式（均不上传、不拷贝入 `--out`、不进 Git）：

1. **推荐：`--serve` 配合 `--local-dir` 本机只读直连**：运行 `python3 -I tools/fieldwork/build.py --out .wushan-parts/fieldwork --serve 4387 --local-dir "<local-dir>"`。服务仅在 `127.0.0.1` 内存中提供 `/__local__/manifest.json`（剔除一切本机路径提示）与 `/__local__/media/<relpath>`（严格核对 `manifest.local.json` 已登记的 `media_relpath` / `thumb_files[].relpath` 白名单并拦截软链接与目录越界，支持 HTTP `206 Partial Content` 字节范围流式跳秒）。
2. **备选：浏览器手动授权只读目录**：仅运行 `--serve 4387`（不带 `--local-dir`）时，可点击页面顶栏「挂载本地素材」按钮，在系统文件夹弹窗选中 `<local-dir>`。所选文件仅在当前标签页内存生成临时 `Blob URL`；点击「卸载」或关闭页面即释放内存。

## 许可与第三方署名

| 内容范围 | 许可 | 说明 |
| --- | --- | --- |
| 本目录工具脚本、前端源码与测试（`tools/fieldwork/`） | [MIT](../../LICENSE-MIT) | 各源码文件首行标有 `SPDX-License-Identifier: MIT`，分发时保留版权与许可声明 |
| 地图底图几何（衍生自 [base.json](../../src/campus/terrain74/inputs/geo/base.json)） | [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/) | 地图数据 © [OpenStreetMap 贡献者](https://www.openstreetmap.org/copyright) |
| 补充建筑轮廓参考 | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) | [East Asian Buildings](https://doi.org/10.5281/zenodo.8174931)（`doi:10.5281/zenodo.8174931`） |
| 公开 L1 路书文本与采证 Skill | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/deed.zh-hans) | 详见 [docs/progress/fieldwork/README.md](../../docs/progress/fieldwork/README.md) |

更多校园底图数据来源与署名详见 [src/campus/terrain74/CREDITS.md](../../src/campus/terrain74/CREDITS.md)。
