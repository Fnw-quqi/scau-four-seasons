# 五山校园实拍路书（L1 脱敏索引）

本目录用于存放华农五山校区实拍视频的**脱敏 L1 路书**。每份路书用轻量 JSON 记录一条视频在几分几秒走了哪段校道、沿途能看到哪几栋楼、画面是白天清晰还是夜景待补拍——既能点亮全校 606 路与 372 栋建筑的实拍覆盖地图，也能在建模开工前帮大家快速定位参考秒数。

- **按视频分片**：`routes/` 目录下**一条视频对应一个独立 JSON 文件**，多人同时提 PR 补充路线不会互相冲突。
- **格式与工具**：字段约束见 [route.v1.schema.json](schema/route.v1.schema.json)，抽帧、校验与本地地图预览命令见 [实拍路书工具说明](../../../tools/fieldwork/README.md)，AI 辅助采证流程见 [wushan-fieldwork Skill](../../../.agents/skills/wushan-fieldwork/SKILL.md)。

## 提交新路书的 5 条脱敏与诚实红线

对照 [贡献指南](../../../CONTRIBUTING.md) 的隐私与诚实要求，所有提交到 `routes/` 的路书必须遵守以下 5 条红线（`validate.py` 会自动拦截违规项）：

1. **零原片、零本机路径**：原视频、照片、九宫格、缩略图和本机盘符/用户名路径一律留在自己电脑的未入库目录（如 `<local-dir>`），公开 JSON 中只使用匿名 `video_id`，严禁出现绝对路径或原始文件名。
2. **零原始 GPS、零设备指纹**：不写手机原始经纬度，也不写手机型号、相机序列号等设备元数据。路线锚点 `anchors[].xy` 只填写校内平面米制坐标，且严禁拿漂移的单点 GPS 直接连线。
3. **零个人隐私**：只记录校园道路与建筑构造，不出现路人人脸特写描述、车牌号、学号、手机号或宿舍具体房号私人物品。
4. **三态事实、夜景降级不脑补**：每条观察事实必须显式标明 `certainty` 三态——`observed`（实拍确认，必填秒数 `t_sec`）、`estimated`（地图依据或视觉估算）、`unreadable`（看不清/遮挡/过暗留待核实）。观察类别支持路面、楼体、出入口、高差、照明及 `greenery`（行道树与绿化带泛称，夜景也可记录乔木轮廓而不猜具体树种）、`roadside_facility`（围墙、护栏、花池、岗亭、候车亭等路侧设施）。凡是夜景（`night`）或逆光晃动（`backlight_shaky`）片段，必须设 `night_degraded: true`，对招牌文字（`signage`）、材质细部（`material`）、栏杆根数（`railing_count`）、树种（`tree_species`）四类细部严禁猜写，只能标 `unreadable`。
5. **初标必写 `unverified`**：AI 辅助生成或首次编录的路书与每个片段，必须先写 `review_status: "unverified"`；待你在覆盖地图上拖动时间轴亲自核对过路线走向后，再改为 `"human_verified"`。

## 时段、五档评级与道路分级约定

为精准反映白天/夜景覆盖质量与同一条长路各子段的画面差异，`schema_version: 1` 在完全兼容旧版路书的基础上支持以下可选精细标注：

- **光照时段（`time_of_day`）**：片段级可选 `"day"` 或 `"night"`（须与 `quality` 一致，`night` 对应 `"night"`，`day_clear` / `backlight_shaky` 对应 `"day"`；未填时自动按 `quality` 推导）；路线顶层可选 `"day"` / `"night"` / `"mixed"`（须与各片段实际时段集合一致）。
- **五档画质与覆盖评级（`rating`）**：片段与锚点（`anchors[]`）均可选填 `"excellent"`（很好：近景清晰、构图稳、立面与周边构造可直接作精修参考）、`"good"`（好：常规白天清晰）、`"fair"`（中：逆光晃动或普通夜景，仅够看大体走向与体量）、`"poor"`（差：严重模糊、遮挡或过暗）；未拍路段在编译后的覆盖索引中自动记为第五档 `"uncovered"`（未拍）。夜景段若评为 `"excellent"`，`validate.py` 会给出非阻断提示，请确认暗部与路侧细节确实近距离照明清晰。
- **锚点周边实景笔记（`anchors[].scenery_note`）**：锚点除 `rating` 外可选填 `scenery_note`（≤ 120 字非空字符串），简记该位置处的绿化、围墙护栏或视野遮挡，同样接受全量隐私脱敏正则扫描。编译时 `build.py` 会将各锚点正交投影到道路折线上，生成 `road_spans` 逐处子段评级。
- **主要道路分级（`road_tier`）**：底图编译时结合道路等级、正式路名与路宽（`width_m`）自动划分为 `"primary"`（主干及正式命名车行校道或路宽 ≥ 6 m）、`"secondary"`（次要生活街与内部服务支路）和 `"foot"`（步道、小径、台阶与骑行道），方便优先排查校内主干道白天与夜景盲区。

## 在地图上核对往返趟次

同一视频往返经过同一段路时，请分别编录去程和回程片段。沿底图折线点序填 `forward`，逆点序填 `reverse`，原地环拍填 `stationary`。构建时按 `segment_key` 和日夜时段自动生成 `road_passes`，每个绑路片段算一趟，无需在路书里另填索引。

默认「多线轨迹」用靠右的平行线与箭头显示各趟方向，用颜色显示各处画质。悬停可认出整条视频路线，点线可查看这趟的时间和画质并跳播。单侧超过 4 趟时，点 `+N` 查看全部记录。只看每处最优画质时，切到「单线总览」。

## 命名与编号约定

- **文件名与 `video_id`**：统一使用 `vid-YYYYMM-<片区简称>-<路线简称>-NN.json`（仅允许小写字母、数字和短横线，匹配 `^vid-[0-9]{6}-[a-z0-9-]{2,40}$`），例如 `vid-202612-ts-eastfield-01.json`。
- **十区代号**：沿用 [十区地图](../districts/README.md) 的标准英文代号：`center`、`south`、`history`、`huashan`、`songshan`、`taishan`、`qilin_north`、`yanshan`、`qilin_south`、`chashan`。
- **道路与建筑编号**：道路 `osm_id` 查 [roads.csv](../districts/roads.csv)（同时在路书内写明 `part` 与 `segment_key`）；建筑 `building_id` 查 [exteriors.csv](../districts/exteriors.csv)（如 `TS-015`）。底图暂缺轮廓的未定位楼栋同样可以填进 `visible_buildings`。

## 提交前自检

在仓库根目录运行以下命令，确认路书校验通过且暂存区干净：

```sh
python3 -I tools/fieldwork/validate.py --routes docs/progress/fieldwork/routes
python3 -I tools/fieldwork/test_fieldwork.py -v
git diff --cached --check
python3 -I tools/ci/check_contributions.py
```

如需在浏览器直观检查路线是否贴合校园道路，可运行 `python3 -I tools/fieldwork/build.py --out .wushan-parts/fieldwork --serve 4387`（本机有未入库素材时可加 `--local-dir "<local-dir>"` 只读直连缩略图与视频，不会拷贝进构建目录或 Git）打开本地覆盖地图核对。

## 许可与署名

- 本目录公开路书 JSON 与说明文档采用 [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/deed.zh-hans)（`CC-BY-4.0`）许可。
- 路书引用的校园道路与建筑轮廓源自仓库底本：地图数据 © [OpenStreetMap 贡献者](https://www.openstreetmap.org/copyright)（[ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/)）；补充轮廓参考 [East Asian Buildings](https://doi.org/10.5281/zenodo.8174931)（[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)，`doi:10.5281/zenodo.8174931`）。详见 [地形数据来源](../../../src/campus/terrain74/CREDITS.md)。
