# SPDX-License-Identifier: MIT
"""五山实拍路线的公共约定、底图目录与本机候选查询（Python 3.10+）。"""

from __future__ import annotations

import csv
import functools
import json
import math
from pathlib import Path
import re

REPO_ROOT = Path(__file__).resolve().parents[2]
DISTRICTS = (
    ("center", "中心区"), ("south", "南区"), ("history", "历史建筑区"),
    ("huashan", "华山"), ("songshan", "嵩山"), ("taishan", "泰山"),
    ("qilin_north", "启林北"), ("yanshan", "燕山"), ("qilin_south", "启林南"),
    ("chashan", "茶山"),
)
DISTRICT_ID_TO_NAME = dict(DISTRICTS)
DISTRICT_NAME_TO_ID = {name: key for key, name in DISTRICTS}
VALID_DISTRICTS = frozenset(DISTRICT_ID_TO_NAME)
VALID_CAPTURE_MODES = {"walk", "bike", "fixed_pan", "mixed"}
VALID_SEGMENT_QUALITIES = {"day_clear", "backlight_shaky", "night"}
VALID_OVERALL_QUALITIES = VALID_SEGMENT_QUALITIES | {"mixed"}
VALID_REVIEW_STATUSES = {"unverified", "human_verified"}
VALID_TRACK_SOURCES = ("ai_draft", "gpx", "human_edit", "migrated_v1")
VALID_CERTAINTIES = {"observed", "estimated", "unreadable"}
VALID_BASES = {"video_frame", "map", "visual_estimate", "occluded_or_dark"}
VALID_PERMANENCES = {"permanent", "temp"}
VALID_SIDES = {"left", "right", "front", "back", "inside"}
VALID_TIMES_OF_DAY = ("day", "night")
VALID_ROUTE_TIMES_OF_DAY = ("day", "night", "mixed")
VALID_RATINGS = ("excellent", "good", "fair", "poor")
RATING_RANK = {"excellent": 0, "good": 1, "fair": 2, "poor": 3, "uncovered": 4}
PRIMARY_HIGHWAYS = {
    "motorway", "motorway_link", "secondary", "tertiary",
    "tertiary_link", "unclassified", "residential",
}
SECONDARY_HIGHWAYS = {"living_street", "service"}
FOOT_HIGHWAYS = {"footway", "path", "steps", "cycleway"}
NIGHT_RESTRICTED_CATEGORIES = {"signage", "material", "railing_count", "tree_species"}
VALID_OBSERVATION_CATEGORIES = NIGHT_RESTRICTED_CATEGORIES | {
    "road_surface", "building_mass", "entrance", "elevation", "lighting",
    "greenery", "roadside_facility",
}
VALID_OBS_CATEGORIES = VALID_OBSERVATION_CATEGORIES
EXTERIOR_STATUS_ORDER = {"独立外模": 0, "通用楼体": 1, "待对号": 2, "未匹配": 3}
EXCLUDED_CONTEXT_HIGHWAYS = frozenset({
    "motorway", "motorway_link", "trunk", "trunk_link",
})
CONTEXT_ROAD_BBOX_PAD_M = 80.0
CONTEXT_ROAD_CONNECT_M = 15.0
NEARBY_ROAD_PAD_M = 500.0
TRACK_PAD_M = 800.0
VIDEO_ID_RE = re.compile(r"^vid-[0-9]{6}-[a-z0-9-]{2,40}$")
CAPTURED_MONTH_RE = re.compile(r"^[0-9]{4}-(?:0[1-9]|1[0-2])(?:-(?:0[1-9]|[12][0-9]|3[01]))?$")

def extract_route_track(route: dict) -> list[dict]:
    """v2 只读顶层点列。v1 不按时间或位置去重，段界同秒点也各自保留。"""
    if route.get("schema_version", 2) == 2:
        return route.get("track", [])
    return [point for segment in route["segments"] for point in segment["anchors"]]


@functools.lru_cache(maxsize=1)
def campus_meta() -> dict:
    """单独校验轨迹、换算坐标时无需加载楼栋和进度表。"""
    return load_json_strict(REPO_ROOT / "src/campus/terrain74/inputs/geo/base.json")["meta"]


def looks_like_gps(xy) -> bool:
    x, y = xy
    return ((113 <= x < 114 and 23 <= y < 24)
            or (23 <= x < 24 and 113 <= y < 114))


def is_campus_xy(xy, meta=None, padding_m=TRACK_PAD_M) -> bool:
    """基于底图主 bbox 外扩，含校外接驳段。排除正反序广州经纬度。"""
    if not isinstance(xy, (list, tuple)) or len(xy) != 2:
        return False
    if any(type(n) not in (int, float) for n in xy):
        return False
    x, y = xy
    xmin, ymin, xmax, ymax = (meta or campus_meta())["bbox"]
    return (xmin - padding_m <= x <= xmax + padding_m
            and ymin - padding_m <= y <= ymax + padding_m and not looks_like_gps(xy))


def read_csv_utf8_sig(path) -> list[dict[str, str]]:
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream, strict=True))


def _finite_number(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"JSON 含非有限数字 {token}")
    return value


def load_json_strict(path):
    with Path(path).open(encoding="utf-8") as stream:
        return json.load(stream, parse_constant=_finite_number, parse_float=_finite_number)


def write_text_lf(path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.replace("\r\n", "\n").replace("\r", "\n"), encoding="utf-8", newline="\n")


def write_json_lf(path, data, indent=2) -> None:
    separators = (",", ":") if indent is None else None
    text = json.dumps(data, ensure_ascii=False, allow_nan=False, indent=indent, separators=separators)
    write_text_lf(path, text + "\n")


def wgs84_to_campus_xy(lon, lat, meta=None) -> tuple[float, float]:
    """单点仅供本机内存查候选，不能由此生成公开锚点或推断轨迹。"""
    meta = meta or campus_meta()
    lon0, lat0 = meta["origin"]
    mx, my = meta["metres_per_degree"]
    return (lon - lon0) * mx, (lat - lat0) * my


def campus_xy_to_wgs84(x, y, meta=None) -> tuple[float, float]:
    """仅用于本机换算。返回经度、纬度，禁止写入公开路书。"""
    meta = meta or campus_meta()
    lon0, lat0 = meta["origin"]
    mx, my = meta["metres_per_degree"]
    return lon0 + x / mx, lat0 + y / my


def quantize_xy_list(xy, decimals=1) -> list[list[float]]:
    return [[round(x, decimals), round(y, decimals)] for x, y in xy]


def format_timestamp(sec) -> str:
    """联系表时间标记 MM:SS，保留至多三位小数。"""
    if not math.isfinite(sec) or sec < 0:
        raise ValueError("秒数必须为非负有限数")
    minutes, rest = divmod(round(sec * 1000), 60000)
    seconds, ms = divmod(rest, 1000)
    return f"{minutes:02d}:{seconds:02d}.{ms:03d}".rstrip("0").rstrip(".")


def parse_timestamp(text: str) -> float:
    """接受秒数、MM:SS 或 HH:MM:SS，秒数可带小数。"""
    text = str(text).strip()
    if not re.fullmatch(r"(?:[0-9]+:){0,2}[0-9]+(?:\.[0-9]+)?", text):
        raise ValueError(f"时间格式错误 {text!r}")
    parts = text.split(":")
    seconds = float(parts[0])
    for component in parts[1:]:
        if float(component) >= 60:
            raise ValueError(f"时间分量超出范围 {text!r}")
        seconds = seconds * 60 + float(component)
    if not math.isfinite(seconds):
        raise ValueError("时间超出范围")
    return seconds


def classify_road_tier(highway: str, name: str, width_m: float) -> str:
    """按道路等级、正式路名与路宽划分 primary / secondary / foot 三档。"""
    has_name = bool(name) and name != "未命名"
    if (highway in PRIMARY_HIGHWAYS
            or (has_name and highway not in FOOT_HIGHWAYS)
            or width_m >= 6.0):
        return "primary"
    if highway in SECONDARY_HIGHWAYS:
        return "secondary"
    return "foot"


def infer_segment_time_of_day(segment: dict) -> str:
    """推导片段光照时段：显式 time_of_day 优先，否则 night 归夜景，其余归白天。"""
    tod = segment.get("time_of_day")
    if tod in VALID_TIMES_OF_DAY:
        return tod
    return "night" if segment.get("quality") == "night" else "day"


def infer_route_time_of_day(route: dict) -> str:
    """推导整条路线光照时段：显式 time_of_day 优先，否则按所有片段时段汇总。"""
    tod = route.get("time_of_day")
    if tod in VALID_ROUTE_TIMES_OF_DAY:
        return tod
    segments = route.get("segments") or []
    tods = {
        infer_segment_time_of_day(seg)
        for seg in segments
        if isinstance(seg, dict)
    }
    if tods == {"night"}:
        return "night"
    if tods == {"day"}:
        return "day"
    if len(tods) > 1:
        return "mixed"
    return "night" if route.get("overall_quality") == "night" else "day"


def infer_segment_rating(segment: dict) -> str:
    """推导片段五档评级：显式 rating 优先，否则按旧三态画质向后兼容映射。"""
    rating = segment.get("rating")
    if rating in VALID_RATINGS:
        return rating
    if segment.get("quality") == "day_clear":
        return "good"
    return "fair"


def infer_anchor_rating(anchor: dict, segment: dict) -> str:
    """推导锚点评级：显式 anchor['rating'] 优先，否则回退至所属片段评级。"""
    rating = anchor.get("rating")
    if rating in VALID_RATINGS:
        return rating
    return infer_segment_rating(segment)


def _index_csv(path, column, convert=str):
    rows = {}
    for row in read_csv_utf8_sig(path):
        key = convert(row[column])
        if not key or key in rows:
            raise ValueError(f"{path.name} 的{column}为空或重复 {key!r}")
        rows[key] = row
    return rows


def _road_level(line: dict) -> dict:
    tags = line.get("tags") or {}
    bridge = tags.get("bridge") not in (None, "no", "false", "0")
    tunnel = tags.get("tunnel") not in (None, "no", "false", "0")
    return {"bridge": bridge, "tunnel": tunnel,
            "layer": int(tags.get("layer", int(bridge) - int(tunnel)))}


def _load_roads(base, progress):
    rows = _index_csv(progress / "roads.csv", "底图道路编号", int)
    by_key, primary = {}, {}
    # 两个图层各自从 part=0 开始。先取校内主段，外围独有道路也有一个主段。
    for layer in ("roads", "context_roads"):
        for line in base[layer]:
            osm_id, part = line["id"], line["part"]
            if osm_id not in rows:
                continue
            row = rows[osm_id]
            key = f"{layer}:{osm_id}:{part}"
            if key in by_key:
                raise ValueError(f"重复道路折线 {key}")
            is_primary = osm_id not in primary
            raw_width = line.get("width_m", 0.0)
            width_m = round(float(0.0 if raw_width is None else raw_width), 1)
            name = row["底图路名"]
            highway = row["类型"]
            road = {
                "segment_key": key, "osm_id": osm_id, "part": part, "source_layer": layer,
                **_road_level(line),
                "primary_in_csv": is_primary,
                "scope": "primary" if is_primary else "context_extension",
                "name": name, "highway": highway,
                "width_m": width_m,
                "road_tier": classify_road_tier(highway, name, width_m),
                "district_id": DISTRICT_NAME_TO_ID[row["主责片区"]],
                "co_districts": [DISTRICT_NAME_TO_ID[s] for s in row["协同片区"].split("、") if s],
                "length_m": float(row["裁剪后线长米"]) if is_primary else line["length_m"],
                "todo": row["待办"], "xy": line["xy"],
            }
            by_key[key] = road
            if is_primary:
                primary[osm_id] = road
    missing = rows.keys() - primary.keys()
    if missing:
        raise ValueError(f"登记道路缺少底图折线 {sorted(missing)}")
    return by_key, primary


def _load_buildings(base, progress):
    exteriors = _index_csv(progress / "exteriors.csv", "编号")
    survey = _index_csv(progress / "buildings.csv", "编号")
    mismatch = exteriors.keys() ^ survey.keys()
    if mismatch:
        raise ValueError(f"外模与楼栋登记编号不一致 {sorted(mismatch)}")

    polygons = {}
    for shape in base["buildings"]:
        pid = shape["id"]
        if pid in polygons:
            raise ValueError(f"重复楼栋轮廓 {pid}")
        polygons[pid] = {
            "poly_id": pid, "registered": False, "building_ids": [], "worst_status": None,
            "district_id": None, "center": shape["center"], "xy": shape["xy"],
            "holes": shape["holes"],
        }

    index = {}
    unmapped = {key: [] for key in DISTRICT_ID_TO_NAME}
    for bid, row in exteriors.items():
        original = survey[bid]
        district = original["负责 Agent"]
        status = row["整校外模"]
        if DISTRICT_ID_TO_NAME[district] != row["片区"] or status not in EXTERIOR_STATUS_ORDER:
            raise ValueError(f"{bid} 的片区或外模状态不一致")
        ref = row["底图轮廓或候选"].strip()
        pid = int(ref) if ref else None
        index[bid] = {
            "id": bid, "name": row["主体名称"], "district_id": district,
            "district_name": row["片区"], "exterior_status": status,
            "version": row["独立外模依据版本"], "trial_note": row["12月19日试装记录"],
            "audit_note": row["本轮核对记录"], "next_step": original["证据与下一步"],
            "poly_id": pid,
        }
        if pid is None:
            unmapped[district].append(bid)
        elif pid in polygons:
            polygons[pid]["building_ids"].append(bid)
        else:
            raise ValueError(f"{bid} 引用了底图中缺失的轮廓 {pid}")

    for poly in polygons.values():
        ids = poly["building_ids"]
        if ids:
            poly["registered"] = True
            poly["district_id"] = index[ids[0]]["district_id"]
            statuses = (index[bid]["exterior_status"] for bid in ids)
            poly["worst_status"] = max(statuses, key=EXTERIOR_STATUS_ORDER.__getitem__)
    return index, list(polygons.values()), unmapped


def _near_any_point(point, points, radius: float) -> bool:
    px, py = point
    radius_sq = radius * radius
    return any((px - x) ** 2 + (py - y) ** 2 <= radius_sq for x, y in points)


def _extract_context_roads(base: dict, roads_by_id: dict,
                           roads_by_key: dict) -> list[dict]:
    """提取尚未进入 606 校道、位于包围盒外扩 80m 内且衔接校道的周边非高速连通路。"""
    xmin, ymin, xmax, ymax = base["meta"]["bbox"]
    pad = CONTEXT_ROAD_BBOX_PAD_M
    road_endpoints = []
    for road in roads_by_key.values():
        xy = road["xy"]
        if xy:
            road_endpoints.append((xy[0][0], xy[0][1]))
            road_endpoints.append((xy[-1][0], xy[-1][1]))
    result = []
    for line in base.get("context_roads", []):
        osm_id = line["id"]
        if osm_id in roads_by_id:
            continue
        highway = ((line.get("tags") or {}).get("highway") or "").strip()
        if highway in EXCLUDED_CONTEXT_HIGHWAYS:
            continue
        xy = line.get("xy") or []
        if len(xy) < 2:
            continue
        if not any(xmin - pad <= x <= xmax + pad and ymin - pad <= y <= ymax + pad
                   for x, y in xy):
            continue
        if not (_near_any_point(xy[0], road_endpoints, CONTEXT_ROAD_CONNECT_M)
                or _near_any_point(xy[-1], road_endpoints, CONTEXT_ROAD_CONNECT_M)):
            continue
        result.append({
            "osm_id": osm_id,
            "part": line["part"],
            "name": line.get("name", "") or "",
            "highway": highway,
            "xy": xy,
        })
    return result


def line_in_buffer(line, bbox, pad: float) -> bool:
    """线段与外扩矩形相交，包括两个端点都在外面的穿越。"""
    for a, b in zip(line, line[1:]):
        lo, hi = 0.0, 1.0
        for axis in (0, 1):
            low, high = bbox[axis] - pad, bbox[axis + 2] + pad
            start, delta = a[axis], b[axis] - a[axis]
            if delta == 0:
                if not low <= start <= high:
                    break
            else:
                u, v = (low - start) / delta, (high - start) / delta
                lo, hi = max(lo, min(u, v)), min(hi, max(u, v))
                if lo > hi:
                    break
        else:
            return True
    return False


def _nearby_context_roads(base, by_key):
    """另供底图、吸附和候选使用，不增加登记道路分母。"""
    for line in base["context_roads"]:
        key = f"context_roads:{line['id']}:{line['part']}"
        if key in by_key or not line_in_buffer(line["xy"], base["meta"]["bbox"], NEARBY_ROAD_PAD_M):
            continue
        yield {
            "segment_key": key, "osm_id": line["id"], "part": line["part"],
            "name": line.get("name") or "", "highway": line.get("tags", {}).get("highway", ""),
            "xy": line["xy"], **_road_level(line),
        }


def load_campus_catalog(repo_root=REPO_ROOT) -> dict:
    """读取全精度目录。roads_by_id 只含主段，roads_by_key 可查全部折线。"""
    geo = Path(repo_root) / "src/campus/terrain74/inputs/geo"
    progress = Path(repo_root) / "docs/progress/districts"
    base = load_json_strict(geo / "base.json")
    extension = load_json_strict(geo / "extension.json")
    by_key, primary = _load_roads(base, progress)
    buildings, polygons, groups = _load_buildings(base, progress)
    unmapped = [bid for ids in groups.values() for bid in ids]
    registered = sum(poly["registered"] for poly in polygons)
    primary_tier_roads = [
        r for r in primary.values()
        if r["primary_in_csv"] and r["road_tier"] == "primary"
    ]
    counts = {
        "roads_logical": len(primary), "roads_segments": len(by_key),
        "roads_extensions": len(by_key) - len(primary),
        "primary_roads": len(primary_tier_roads),
        "primary_road_m": round(sum(r["length_m"] for r in primary_tier_roads), 1),
        "buildings_registered": len(buildings), "buildings_mapped": len(buildings) - len(unmapped),
        "buildings_polygons": registered, "buildings_unmapped": len(unmapped),
        "buildings_shared": sum(len(poly["building_ids"]) > 1 for poly in polygons),
        "buildings_background": len(polygons) - registered,
    }
    districts = []
    for key, name in DISTRICTS:
        roads = [r for r in primary.values() if r["district_id"] == key]
        dist_primary_roads = [
            r for r in roads if r["primary_in_csv"] and r["road_tier"] == "primary"
        ]
        blocks = [b for b in buildings.values() if b["district_id"] == key]
        districts.append({
            "id": key, "name": name, "total_roads": len(roads),
            "total_road_m": round(sum(r["length_m"] for r in roads), 1),
            "primary_roads": len(dist_primary_roads),
            "primary_road_m": round(sum(r["length_m"] for r in dist_primary_roads), 1),
            "total_buildings": len(blocks), "unmapped_buildings": len(groups[key]),
            "independent_buildings": sum(b["exterior_status"] == "独立外模" for b in blocks),
        })
    backdrop = {}
    for layer in ("boundary", "water", "sport", "plazas", "extension"):
        shapes = extension if layer == "extension" else base[layer]
        backdrop[layer] = [
            {k: shape[k] for k in ("name", "kind", "xy", "holes") if k in shape}
            for shape in shapes
        ]
    backdrop["context_roads"] = _extract_context_roads(base, primary, by_key)
    return {
        "meta": base["meta"], "counts": counts, "districts": districts,
        "roads": list(by_key.values()), "roads_by_key": by_key, "roads_by_id": primary,
        "context_roads_nearby": list(_nearby_context_roads(base, by_key)),
        "buildings_index": buildings, "buildings_geo": polygons,
        "unmapped_buildings": unmapped, "unmapped_by_district": groups, "backdrop": backdrop,
    }


def _near_line(point, line, radius):
    """测试到线段（含两个端点）的距离，避免漏掉经过查询圆的长路。"""
    x, y = point
    for (ax, ay), (bx, by) in zip(line, line[1:]):
        dx, dy = bx - ax, by - ay
        length_sq = dx * dx + dy * dy
        t = ((x - ax) * dx + (y - ay) * dy) / length_sq if length_sq else 0
        t = max(0, min(1, t))
        if math.hypot(x - ax - t * dx, y - ay - t * dy) <= radius:
            return True
    return False


def find_nearby_candidates(catalog, xy=None, radius_m=350.0, districts=None) -> dict:
    """取主责/协同片区与半径候选的并集。未定位楼可按片区命中，结果不含定位点。"""
    selected = {districts} if isinstance(districts, str) else set(districts or ())
    if not selected <= VALID_DISTRICTS:
        raise ValueError(f"未知片区 {sorted(selected - VALID_DISTRICTS)}")
    if not math.isfinite(radius_m) or radius_m < 0:
        raise ValueError("搜索半径必须为非负有限数")
    all_items = not selected and xy is None
    roads, buildings = [], []
    for road in catalog["roads"]:
        if (all_items or road["district_id"] in selected or selected.intersection(road["co_districts"])
                or (xy is not None and _near_line(xy, road["xy"], radius_m))):
            roads.append({
                "osm_id": road["osm_id"], "part": road["part"], "segment_key": road["segment_key"],
                "road_name": road["name"], "district_id": road["district_id"],
            })
    nearby = set()
    if xy is not None:
        for poly in catalog["buildings_geo"]:
            if poly["registered"] and (math.dist(xy, poly["center"]) <= radius_m
                                       or _near_line(xy, poly["xy"], radius_m)):
                nearby.update(poly["building_ids"])
    for bid, building in catalog["buildings_index"].items():
        if all_items or building["district_id"] in selected or bid in nearby:
            buildings.append({
                "building_id": bid, "name": building["name"], "district_id": building["district_id"],
            })
    # 片区候选按各自的包围盒外扩，单点定位独立加取附近 500 m 道路。
    boxes = []
    for district in sorted(selected):
        points = [p for road in catalog["roads"] if road["district_id"] == district
                  for p in road["xy"]]
        if points:
            xs, ys = zip(*points)
            boxes.append((min(xs), min(ys), max(xs), max(ys)))
    context = [
        {k: v for k, v in road.items() if k != "xy"}
        for road in catalog.get("context_roads_nearby", [])
        if all_items or (xy is not None and _near_line(xy, road["xy"], NEARBY_ROAD_PAD_M))
        or any(line_in_buffer(road["xy"], box, NEARBY_ROAD_PAD_M) for box in boxes)
    ]
    return {"roads": roads, "buildings": buildings, "context_roads": context}
