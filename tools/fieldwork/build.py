# SPDX-License-Identifier: MIT
"""编译五山实拍覆盖地图静态数据包，并可仅在 127.0.0.1 本地预览。"""

from __future__ import annotations

import argparse
import errno
import functools
import http.server
import json
import math
import os
import re
import shutil
import socket
import sys
import urllib.parse
from collections.abc import Iterator, Sequence
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import common
import corridors
import render_daemon
import validate


COPYRIGHT = (
    "地图数据 © OpenStreetMap 贡献者（ODbL 1.0）｜"
    "补充轮廓参考 East Asian Buildings（CC BY 4.0，doi:10.5281/zenodo.8174931）"
)
GENERATED_FROM = "base.json + extension.json + districts/*.csv"
QUALITY_RANK = {"day_clear": 0, "backlight_shaky": 1, "night": 2}
DIRECTION_RANK = {"forward": 0, "reverse": 1, "stationary": 2}
RATING_KEYS = ("excellent", "good", "fair", "poor", "uncovered")
RANGE_RE = re.compile(r"^(\d*)-(\d*)$")
ROUTE_TITLE_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}(?=\s|$)")
BASELINE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
BASELINE_ALLOWED_EXTS = frozenset({".json", ".jpg", ".jpeg", ".png", ".webp", ".mp4"})
BASELINE_IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp"})
BASELINE_SCAN_SKIP = frozenset({".git", "__pycache__", "pose_venv", ".venv", "venv"})
STREETVIEW_CACHE_NAME_RE = re.compile(r"^[a-f0-9]{16,64}\.jpg$")
STREETVIEW_MAX_BODY_BYTES = 16384
GZIP_ENCODING_RE = re.compile(r"\bgzip\b(?!\s*;\s*q=0(?:\.0+)?\b)", re.IGNORECASE)
ENGINE_FORBIDDEN_EXTS = frozenset({".part", ".tmp"})
ENGINE_MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".txt": "text/plain; charset=utf-8",
    ".gz": "application/octet-stream",
    ".wasm": "application/wasm",
    ".glb": "model/gltf-binary",
    ".webm": "video/webm",
    ".mp4": "video/mp4",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".zip": "application/zip",
    ".csv": "text/csv; charset=utf-8",
    ".md": "text/plain; charset=utf-8",
}
BaselineDirs = str | Path | Sequence[str | Path] | None


def _quantize_holes(holes) -> list[list[list[float]]]:
    return [common.quantize_xy_list(ring, 1) for ring in holes or []]


def _quantize_point(point) -> list[float]:
    return [round(point[0], 1), round(point[1], 1)]


def _district_bboxes(catalog: dict) -> dict[str, list[float]]:
    polygons = {poly["poly_id"]: poly for poly in catalog["buildings_geo"]}
    result = {}
    for district in catalog["districts"]:
        district_id = district["id"]
        xs, ys = [], []
        for road in catalog["roads"]:
            if road["district_id"] != district_id:
                continue
            for x, y in road["xy"]:
                xs.append(x)
                ys.append(y)
        for building in catalog["buildings_index"].values():
            if (building["district_id"] != district_id
                    or building["poly_id"] is None):
                continue
            polygon = polygons.get(building["poly_id"])
            if polygon is None:
                continue
            for x, y in polygon["xy"]:
                xs.append(x)
                ys.append(y)
        if xs:
            result[district_id] = [
                round(min(xs), 1), round(min(ys), 1),
                round(max(xs), 1), round(max(ys), 1),
            ]
        else:
            result[district_id] = [0.0, 0.0, 0.0, 0.0]
    return result


def build_campus_map(catalog: dict) -> dict:
    corridors_list, seg_to_corridor_id = corridors.build_corridors(catalog)
    bboxes = _district_bboxes(catalog)
    districts = []
    for district in catalog["districts"]:
        item = dict(district)
        item["bbox"] = bboxes[district["id"]]
        districts.append(item)
    roads = []
    for road in catalog["roads"]:
        roads.append({
            "segment_key": road["segment_key"],
            "osm_id": road["osm_id"],
            "part": road["part"],
            "layer": road["layer"],
            "primary_in_csv": road["primary_in_csv"],
            "name": road["name"],
            "highway": road["highway"],
            "district_id": road["district_id"],
            "co_districts": road["co_districts"],
            "scope": road["scope"],
            "length_m": road["length_m"],
            "width_m": road["width_m"],
            "road_tier": road["road_tier"],
            "corridor_id": seg_to_corridor_id[road["segment_key"]],
            "todo": road["todo"],
            "xy": common.quantize_xy_list(road["xy"], 1),
        })
    counts = dict(catalog["counts"])
    corridors_main = sum(1 for c in corridors_list if c["kind"] == "main")
    counts.update({
        "corridors_total": len(corridors_list),
        "corridors_main": corridors_main,
        "corridors_branch": len(corridors_list) - corridors_main,
    })
    buildings_geo = []
    for polygon in catalog["buildings_geo"]:
        buildings_geo.append({
            "poly_id": polygon["poly_id"],
            "registered": polygon["registered"],
            "building_ids": polygon["building_ids"],
            "worst_status": polygon["worst_status"],
            "district_id": polygon["district_id"],
            "center": _quantize_point(polygon["center"]),
            "xy": common.quantize_xy_list(polygon["xy"], 1),
            "holes": _quantize_holes(polygon["holes"]),
        })
    backdrop = {}
    for layer in ("boundary", "water", "sport", "plazas", "extension"):
        shapes = []
        for shape in catalog["backdrop"][layer]:
            shapes.append({
                "name": shape.get("name", ""),
                "kind": shape.get("kind", ""),
                "xy": common.quantize_xy_list(shape["xy"], 1),
                "holes": _quantize_holes(shape.get("holes", [])),
            })
        backdrop[layer] = shapes
    backdrop["context_roads"] = [
        {
            "osm_id": road["osm_id"],
            "part": road["part"],
            "name": road["name"],
            "highway": road["highway"],
            "xy": common.quantize_xy_list(road["xy"], 1),
        }
        for road in catalog["backdrop"].get("context_roads", [])
    ]
    return {
        "meta": {
            "bbox": catalog["meta"]["bbox"],
            "origin": catalog["meta"]["origin"],
            "copyright": COPYRIGHT,
            "generated_from": GENERATED_FROM,
            "counts": counts,
        },
        "districts": districts,
        "roads": roads,
        "corridors": corridors_list,
        "buildings_geo": buildings_geo,
        "buildings_index": {
            building_id: dict(building)
            for building_id, building in catalog["buildings_index"].items()
        },
        "unmapped_buildings": {
            "all": catalog["unmapped_buildings"],
            "by_district": catalog["unmapped_by_district"],
        },
        "backdrop": backdrop,
    }


def _route_files(routes_path) -> list[Path]:
    path = Path(routes_path)
    if path.is_file():
        return [path]
    if path.is_dir():
        return sorted(path.glob("*.json"))
    return []


def _normalize_routes(routes: list[dict]) -> list[dict]:
    normalized = []
    for route in routes:
        route_copy = dict(route)
        route_copy["time_of_day"] = common.infer_route_time_of_day(route)
        segments = []
        for segment in route.get("segments", []):
            seg_copy = dict(segment)
            seg_copy["time_of_day"] = common.infer_segment_time_of_day(segment)
            seg_copy["rating"] = common.infer_segment_rating(segment)
            anchors = []
            for anchor in segment.get("anchors", []):
                anchor_copy = dict(anchor)
                anchor_copy["rating"] = common.infer_anchor_rating(anchor, segment)
                anchors.append(anchor_copy)
            seg_copy["anchors"] = anchors
            segments.append(seg_copy)
        route_copy["segments"] = segments
        normalized.append(route_copy)
    return normalized


def _polyline_arcs(xy: list) -> tuple[list[float], float]:
    cum = [0.0]
    for (ax, ay), (bx, by) in zip(xy, xy[1:]):
        cum.append(cum[-1] + math.hypot(bx - ax, by - ay))
    return cum, cum[-1]


def _project_to_polyline(point, xy: list, cum: list[float],
                         total_len: float) -> float:
    if len(xy) < 2 or total_len <= 1e-9:
        return 0.0
    px, py = point
    best_dist_sq = math.inf
    best_arc = 0.0
    for idx, ((ax, ay), (bx, by)) in enumerate(zip(xy, xy[1:])):
        dx, dy = bx - ax, by - ay
        len_sq = dx * dx + dy * dy
        if len_sq <= 1e-18:
            t = 0.0
            qx, qy = ax, ay
        else:
            t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / len_sq))
            qx, qy = ax + t * dx, ay + t * dy
        dist_sq = (px - qx) ** 2 + (py - qy) ** 2
        arc = cum[idx] + t * (cum[idx + 1] - cum[idx])
        if dist_sq < best_dist_sq:
            best_dist_sq = dist_sq
            best_arc = arc
    return max(0.0, min(1.0, best_arc / total_len))


def _span_label(start: str, end: str) -> str:
    return start if start == end else f"{start} → {end}"


def _merge_tod_spans(raw_intervals: list[dict]) -> list[dict]:
    if not raw_intervals:
        return []
    endpoints = sorted(
        {item["u0"] for item in raw_intervals}
        | {item["u1"] for item in raw_intervals}
    )
    atomic = []
    for a, b in zip(endpoints, endpoints[1:]):
        if b - a < 1e-4:
            continue
        mid = 0.5 * (a + b)
        covering = [
            item for item in raw_intervals
            if item["u0"] - 1e-9 <= mid <= item["u1"] + 1e-9
        ]
        if not covering:
            continue
        best = min(
            covering,
            key=lambda item: (
                common.RATING_RANK[item["rating"]],
                item["video_id"],
                item["seg_idx"],
                item["t_start"],
            ),
        )
        if (atomic
                and abs(a - atomic[-1]["u1"]) < 1e-4
                and atomic[-1]["rating"] == best["rating"]
                and atomic[-1]["video_id"] == best["video_id"]
                and atomic[-1]["seg_idx"] == best["seg_idx"]):
            prev = atomic[-1]
            prev["u1"] = b
            if best["t_start"] < prev["t_start"]:
                prev["t_start"] = best["t_start"]
                prev["start_label"] = best["start_label"]
            if best["t_end"] > prev["t_end"]:
                prev["t_end"] = best["t_end"]
                prev["end_label"] = best["end_label"]
        else:
            atomic.append({
                "u0": a,
                "u1": b,
                "rating": best["rating"],
                "video_id": best["video_id"],
                "seg_idx": best["seg_idx"],
                "t_start": best["t_start"],
                "t_end": best["t_end"],
                "start_label": best["start_label"],
                "end_label": best["end_label"],
            })
    result = []
    for item in atomic:
        u0 = round(item["u0"], 4)
        u1 = round(item["u1"], 4)
        if u1 <= u0:
            continue
        result.append({
            "u0": u0,
            "u1": u1,
            "rating": item["rating"],
            "video_id": item["video_id"],
            "seg_idx": item["seg_idx"],
            "t_start": item["t_start"],
            "t_end": item["t_end"],
            "label": _span_label(item["start_label"], item["end_label"]),
        })
    return result


def _road_pass(route: dict, segment: dict, intervals: list[dict]) -> dict:
    # 保留锚点的时间顺序，逆向趟次的每个区间仍按底图里程从小到大记。
    spans = [{
        "u0": round(item["u0"], 4),
        "u1": round(item["u1"], 4),
        "rating": item["rating"],
        "t_start": item["t_start"],
        "t_end": item["t_end"],
        "label": _span_label(item["start_label"], item["end_label"]),
    } for item in intervals]
    return {
        "pass_id": f"{route['video_id']}#{segment['seg_idx']}",
        "video_id": route["video_id"],
        "route_title": route["title"],
        "seg_idx": segment["seg_idx"],
        "segment_key": segment["road"]["segment_key"],
        "direction": segment["road"]["direction"],
        "time_of_day": segment["time_of_day"],
        "rating": segment["rating"],
        "u0": min(span["u0"] for span in spans),
        "u1": max(span["u1"] for span in spans),
        "t_start": segment["t_start"],
        "t_end": segment["t_end"],
        "label": _span_label(intervals[0]["start_label"], intervals[-1]["end_label"]),
        "spans": spans,
    }


def _build_road_indexes(routes: list[dict], catalog: dict) -> tuple[dict, dict]:
    """共用一次锚点投影。总览按位置择优，多线索引逐趟保留全部绑路片段。"""
    buckets: dict[str, dict[str, list[dict]]] = {}
    passes: dict[str, dict[str, list[dict]]] = {}
    arc_cache: dict[str, tuple[list[float], float]] = {}
    for route in routes:
        video_id = route["video_id"]
        for segment in route["segments"]:
            road = segment.get("road")
            if not road:
                continue
            segment_key = road["segment_key"]
            poly_road = catalog["roads_by_key"].get(segment_key)
            if poly_road is None:
                continue
            anchors = segment.get("anchors") or []
            if not anchors:
                continue
            if segment_key not in arc_cache:
                arc_cache[segment_key] = _polyline_arcs(poly_road["xy"])
            cum, total_len = arc_cache[segment_key]
            tod = common.infer_segment_time_of_day(segment)
            us = [
                _project_to_polyline(anchor["xy"], poly_road["xy"], cum, total_len)
                for anchor in anchors
            ]
            rs = [common.infer_anchor_rating(anchor, segment) for anchor in anchors]
            pad = min(0.15, max(0.04, 15.0 / max(total_len, 1.0)))
            seg_intervals = []
            if len(anchors) == 1:
                seg_intervals.append({
                    "u0": max(0.0, us[0] - pad),
                    "u1": min(1.0, us[0] + pad),
                    "rating": rs[0],
                    "video_id": video_id,
                    "seg_idx": segment["seg_idx"],
                    "t_start": segment["t_start"],
                    "t_end": segment["t_end"],
                    "start_label": anchors[0]["label"],
                    "end_label": anchors[0]["label"],
                })
            else:
                for idx in range(len(anchors) - 1):
                    ui, uj = us[idx], us[idx + 1]
                    ai, aj = anchors[idx], anchors[idx + 1]
                    ts = ai["t_sec"]
                    te = aj["t_sec"] if aj["t_sec"] > ts else segment["t_end"]
                    if abs(uj - ui) < 1e-4:
                        mid = 0.5 * (ui + uj)
                        lo, hi = max(0.0, mid - pad), min(1.0, mid + pad)
                    else:
                        lo, hi = min(ui, uj), max(ui, uj)
                    seg_intervals.append({
                        "u0": lo,
                        "u1": hi,
                        "rating": rs[idx],
                        "video_id": video_id,
                        "seg_idx": segment["seg_idx"],
                        "t_start": ts,
                        "t_end": te,
                        "start_label": ai["label"],
                        "end_label": aj["label"],
                    })
                u_min, u_max = min(us), max(us)
                min_lo = min(item["u0"] for item in seg_intervals)
                max_hi = max(item["u1"] for item in seg_intervals)
                if u_min * total_len <= 15.0:
                    for item in seg_intervals:
                        if abs(item["u0"] - min_lo) < 1e-9:
                            item["u0"] = 0.0
                if (1.0 - u_max) * total_len <= 15.0:
                    for item in seg_intervals:
                        if abs(item["u1"] - max_hi) < 1e-9:
                            item["u1"] = 1.0
            target = buckets.setdefault(segment_key, {"day": [], "night": []})
            target[tod].extend(seg_intervals)
            by_time = passes.setdefault(segment_key, {"day": [], "night": []})
            by_time[tod].append(_road_pass(route, segment, seg_intervals))
    road_spans = {}
    road_passes = {}
    for segment_key in sorted(buckets):
        day_spans = _merge_tod_spans(buckets[segment_key]["day"])
        night_spans = _merge_tod_spans(buckets[segment_key]["night"])
        if day_spans or night_spans:
            road_spans[segment_key] = {"day": day_spans, "night": night_spans}
        for group in passes[segment_key].values():
            group.sort(key=lambda item: (
                common.RATING_RANK[item["rating"]], item["video_id"], item["seg_idx"],
            ))
        road_passes[segment_key] = passes[segment_key]
    return road_spans, road_passes


def _coverage(routes: list[dict], catalog: dict):
    roads = {
        str(osm_id): {
            "status": "uncovered",
            "best_rating": "uncovered",
            "segment_keys": [],
            "directions": [],
            "route_refs": [],
            "by_time": {
                "day": {"best_rating": "uncovered", "route_refs": []},
                "night": {"best_rating": "uncovered", "route_refs": []},
            },
        }
        for osm_id in catalog["roads_by_id"]
    }
    buildings = {
        building_id: {
            "best_quality": "none",
            "best_rating": "uncovered",
            "route_refs": [],
            "by_time": {
                "day": {"best_rating": "uncovered", "route_refs": []},
                "night": {"best_rating": "uncovered", "route_refs": []},
            },
        }
        for building_id in catalog["buildings_index"]
    }
    for route in routes:
        video_id = route["video_id"]
        for segment in route["segments"]:
            tod = common.infer_segment_time_of_day(segment)
            seg_rating = common.infer_segment_rating(segment)
            road = segment.get("road")
            if road:
                coverage = roads[str(road["osm_id"])]
                if road["segment_key"] not in coverage["segment_keys"]:
                    coverage["segment_keys"].append(road["segment_key"])
                if road["direction"] not in coverage["directions"]:
                    coverage["directions"].append(road["direction"])
                road_ref = {
                    "video_id": video_id,
                    "seg_idx": segment["seg_idx"],
                    "t_start": segment["t_start"],
                    "t_end": segment["t_end"],
                    "quality": segment["quality"],
                    "time_of_day": tod,
                    "rating": seg_rating,
                    "direction": road["direction"],
                    "segment_key": road["segment_key"],
                }
                coverage["route_refs"].append(road_ref)
                coverage["by_time"][tod]["route_refs"].append(dict(road_ref))
            for building in segment["visible_buildings"]:
                b_cov = buildings[building["building_id"]]
                b_ref = {
                    "video_id": video_id,
                    "seg_idx": segment["seg_idx"],
                    "t_start": segment["t_start"],
                    "t_end": segment["t_end"],
                    "quality": segment["quality"],
                    "time_of_day": tod,
                    "rating": seg_rating,
                }
                if road:
                    b_ref["segment_key"] = road["segment_key"]
                b_cov["route_refs"].append(b_ref)
                b_cov["by_time"][tod]["route_refs"].append(dict(b_ref))
    for coverage in roads.values():
        refs = coverage["route_refs"]
        refs.sort(key=lambda item: (
            common.RATING_RANK[item["rating"]],
            QUALITY_RANK[item["quality"]],
            item["video_id"],
            item["seg_idx"],
        ))
        coverage["segment_keys"].sort()
        coverage["directions"].sort(key=lambda value: DIRECTION_RANK.get(value, 3))
        if any(item["quality"] == "day_clear" for item in refs):
            coverage["status"] = "day_clear"
        elif refs:
            coverage["status"] = "needs_reshoot"
        coverage["best_rating"] = min(
            (item["rating"] for item in refs),
            key=common.RATING_RANK.__getitem__,
            default="uncovered",
        )
        for tod in common.VALID_TIMES_OF_DAY:
            t_refs = coverage["by_time"][tod]["route_refs"]
            t_refs.sort(key=lambda item: (
                common.RATING_RANK[item["rating"]],
                item["video_id"],
                item["seg_idx"],
            ))
            coverage["by_time"][tod]["best_rating"] = (
                t_refs[0]["rating"] if t_refs else "uncovered"
            )
    for coverage in buildings.values():
        refs = coverage["route_refs"]
        refs.sort(key=lambda item: (
            common.RATING_RANK[item["rating"]],
            QUALITY_RANK[item["quality"]],
            item["video_id"],
            item["seg_idx"],
        ))
        if any(item["quality"] == "day_clear" for item in refs):
            coverage["best_quality"] = "day_clear"
        elif refs:
            coverage["best_quality"] = "needs_reshoot"
        coverage["best_rating"] = min(
            (item["rating"] for item in refs),
            key=common.RATING_RANK.__getitem__,
            default="uncovered",
        )
        for tod in common.VALID_TIMES_OF_DAY:
            t_refs = coverage["by_time"][tod]["route_refs"]
            t_refs.sort(key=lambda item: (
                common.RATING_RANK[item["rating"]],
                item["video_id"],
                item["seg_idx"],
            ))
            coverage["by_time"][tod]["best_rating"] = (
                t_refs[0]["rating"] if t_refs else "uncovered"
            )
    return roads, buildings


def _build_time_stats(tod: str, road_coverage: dict, building_coverage: dict,
                      catalog: dict) -> dict:
    roads_by_rating = {key: 0 for key in RATING_KEYS}
    primary_by_rating = {key: 0 for key in RATING_KEYS}
    buildings_by_rating = {key: 0 for key in RATING_KEYS}
    roads_covered_m = 0.0
    primary_total = 0
    for osm_id, road in catalog["roads_by_id"].items():
        rating = road_coverage[str(osm_id)]["by_time"][tod]["best_rating"]
        roads_by_rating[rating] += 1
        if rating != "uncovered":
            roads_covered_m += road["length_m"]
        if road["primary_in_csv"] and road["road_tier"] == "primary":
            primary_total += 1
            primary_by_rating[rating] += 1
    for building_id in catalog["buildings_index"]:
        b_rating = building_coverage[building_id]["by_time"][tod]["best_rating"]
        buildings_by_rating[b_rating] += 1
    roads_total = len(catalog["roads_by_id"])
    buildings_total = len(catalog["buildings_index"])
    return {
        "roads_covered": roads_total - roads_by_rating["uncovered"],
        "roads_covered_m": round(roads_covered_m, 1),
        "roads_by_rating": roads_by_rating,
        "primary_roads_total": primary_total,
        "primary_roads_covered": primary_total - primary_by_rating["uncovered"],
        "primary_roads_by_rating": primary_by_rating,
        "buildings_covered": buildings_total - buildings_by_rating["uncovered"],
        "buildings_by_rating": buildings_by_rating,
    }


def build_routes_bundle(routes: list[dict], catalog: dict) -> dict:
    normalized_routes = _normalize_routes(routes)
    road_coverage, building_coverage = _coverage(normalized_routes, catalog)
    road_spans, road_passes = _build_road_indexes(normalized_routes, catalog)
    roads_total = len(catalog["roads_by_id"])
    roads_total_m = round(
        sum(road["length_m"] for road in catalog["roads_by_id"].values()), 1)
    day_clear_ids = [
        osm_id for osm_id, coverage in road_coverage.items()
        if coverage["status"] == "day_clear"
    ]
    needs_reshoot_ids = [
        osm_id for osm_id, coverage in road_coverage.items()
        if coverage["status"] == "needs_reshoot"
    ]
    uncovered_ids = [
        osm_id for osm_id, coverage in road_coverage.items()
        if coverage["status"] == "uncovered"
    ]
    roads_day_clear_m = round(sum(
        catalog["roads_by_id"][int(osm_id)]["length_m"] for osm_id in day_clear_ids), 1)
    roads_needs_reshoot_m = round(sum(
        catalog["roads_by_id"][int(osm_id)]["length_m"]
        for osm_id in needs_reshoot_ids), 1)
    stats = {
        "roads_total": roads_total,
        "roads_total_m": roads_total_m,
        "roads_day_clear": len(day_clear_ids),
        "roads_day_clear_m": roads_day_clear_m,
        "roads_needs_reshoot": len(needs_reshoot_ids),
        "roads_needs_reshoot_m": roads_needs_reshoot_m,
        "roads_uncovered": len(uncovered_ids),
        "buildings_total": len(catalog["buildings_index"]),
        "buildings_day_clear": sum(
            1 for coverage in building_coverage.values()
            if coverage["best_quality"] == "day_clear"),
        "buildings_needs_reshoot": sum(
            1 for coverage in building_coverage.values()
            if coverage["best_quality"] == "needs_reshoot"),
        "priority_gap_buildings": sum(
            1 for building_id, building in catalog["buildings_index"].items()
            if building["exterior_status"] != "独立外模"
            and building_coverage[building_id]["best_quality"] != "day_clear"),
        "priority_gap_roads": len(uncovered_ids),
        "by_time": {
            tod: _build_time_stats(tod, road_coverage, building_coverage, catalog)
            for tod in common.VALID_TIMES_OF_DAY
        },
    }
    return {
        "schema_version": 1,
        "route_count": len(normalized_routes),
        "stats": stats,
        "routes": normalized_routes,
        "road_coverage": road_coverage,
        "road_spans": road_spans,
        "road_passes": road_passes,
        "building_coverage": building_coverage,
    }


def _copy_web(web_dir, out_dir) -> int:
    web_dir = Path(web_dir)
    out_dir = Path(out_dir)
    if not web_dir.is_dir():
        return 0
    copied = 0
    for source in sorted(web_dir.rglob("*")):
        if not source.is_file():
            continue
        target = out_dir / source.relative_to(web_dir)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        copied += 1
    return copied


def build_site(routes_path, web_dir, out_dir) -> int:
    catalog = common.load_campus_catalog()
    errors, warnings = validate.validate_routes_dir(routes_path, catalog)
    for message in warnings:
        print(f"WARN {message}")
    if errors:
        for message in errors:
            print(f"ERROR {message}", file=sys.stderr)
        print(f"构建中止：{len(errors)} 个路书错误", file=sys.stderr)
        return 1
    route_files = _route_files(routes_path)
    routes = [common.load_json_strict(path) for path in route_files]
    routes.sort(key=lambda route: route["video_id"])
    routes.sort(
        key=lambda route: route["title"][:10] if ROUTE_TITLE_DATE_RE.match(route["title"]) else "",
        reverse=True,
    )
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    copied = _copy_web(web_dir, out_dir)
    data_dir = out_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    campus_map = build_campus_map(catalog)
    map_path = data_dir / "campus_map.min.json"
    common.write_json_lf(map_path, campus_map, indent=None)
    bundle = build_routes_bundle(routes, catalog)
    bundle_path = data_dir / "routes.bundle.json"
    common.write_json_lf(bundle_path, bundle, indent=None)
    print(f"路书：{len(routes)} 条")
    print(f"静态资源：{copied} 个")
    print(f"地图：{map_path}（{map_path.stat().st_size} 字节）")
    print(f"路书包：{bundle_path}（{bundle_path.stat().st_size} 字节）")
    return 0


def _normalize_relpath(raw_relpath) -> str | None:
    if not isinstance(raw_relpath, str) or not raw_relpath:
        return None
    if ":" in raw_relpath or "\\" in raw_relpath or "\x00" in raw_relpath:
        return None
    if raw_relpath.startswith("/") or raw_relpath.endswith("/"):
        return None
    parts = raw_relpath.split("/")
    if any(not part or part in {".", ".."} for part in parts):
        return None
    return "/".join(parts)


def _is_finite_nonneg(value) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value >= 0)


def _parse_byte_range(range_header: str, total: int) -> tuple[int, int] | None:
    if total <= 0:
        return None
    spec = range_header.strip()
    if not spec.startswith("bytes="):
        return None
    byte_spec = spec[6:].strip()
    if "," in byte_spec:
        return None
    matched = RANGE_RE.match(byte_spec)
    if not matched:
        return None
    first, last = matched.group(1), matched.group(2)
    if not first and not last:
        return None
    if not first:
        suffix = int(last)
        if suffix <= 0:
            return None
        length = min(suffix, total)
        return total - length, total - 1
    start = int(first)
    if start >= total:
        return None
    if not last:
        return start, total - 1
    end = int(last)
    if start > end:
        return None
    return start, min(end, total - 1)


def _is_safe_path(target: Path, root: Path) -> bool:
    try:
        base = Path(root)
        base_resolved = base.resolve()
        rel = target.relative_to(base)
        current = base
        if current.is_symlink() or getattr(current, "is_junction", lambda: False)():
            return False
        for part in rel.parts:
            current = current / part
            if current.is_symlink() or getattr(current, "is_junction", lambda: False)():
                return False
        return target.resolve().is_relative_to(base_resolved)
    except (OSError, RuntimeError, ValueError):
        return False


def _load_local_manifest(local_dir: Path | None) -> tuple[dict, set[str]] | None:
    if local_dir is None or not local_dir.is_dir():
        return None
    manifest_path = local_dir / "manifest.local.json"
    if not _is_safe_path(manifest_path, root=local_dir):
        return None
    if not manifest_path.is_file():
        return None
    try:
        raw = common.load_json_strict(manifest_path)
    except Exception:
        return None
    if (not isinstance(raw, dict)
            or raw.get("schema_version") != 1
            or not isinstance(raw.get("videos"), dict)):
        return None
    safe_videos = {}
    whitelist: set[str] = set()
    for vid, entry in raw["videos"].items():
        if not isinstance(vid, str) or not vid or not isinstance(entry, dict):
            return None
        media_raw = entry.get("media_relpath")
        if media_raw is None:
            media_relpath = None
        else:
            media_relpath = _normalize_relpath(media_raw)
            if media_relpath is None:
                return None
            whitelist.add(media_relpath)
        raw_thumbs = entry.get("thumb_files", [])
        if not isinstance(raw_thumbs, list):
            return None
        safe_thumbs = []
        for frame in raw_thumbs:
            if not isinstance(frame, dict):
                return None
            t_sec = frame.get("t_sec")
            rel = _normalize_relpath(frame.get("relpath"))
            if not _is_finite_nonneg(t_sec) or rel is None:
                return None
            whitelist.add(rel)
            safe_thumbs.append({"t_sec": t_sec, "relpath": rel})
        safe_thumbs.sort(key=lambda item: item["t_sec"])
        interval = entry.get("thumb_interval_sec")
        if interval is not None and (not _is_finite_nonneg(interval) or interval <= 0):
            return None
        duration = entry.get("duration_sec")
        if duration is not None and (not _is_finite_nonneg(duration) or duration <= 0):
            return None
        safe_videos[vid] = {
            "media_relpath": media_relpath,
            "thumb_interval_sec": interval,
            "thumb_files": safe_thumbs,
            "duration_sec": duration,
        }
    return {"schema_version": 1, "videos": safe_videos}, whitelist


def _parse_baseline_pack(pack_dir: Path) -> dict | None:
    if not pack_dir.is_dir():
        return None
    if pack_dir.is_symlink() or getattr(pack_dir, "is_junction", lambda: False)():
        return None
    manifest_path = pack_dir / "baseline_manifest.json"
    if not _is_safe_path(manifest_path, root=pack_dir):
        return None
    if not manifest_path.is_file():
        return None
    try:
        raw = common.load_json_strict(manifest_path)
    except Exception:
        return None
    if not isinstance(raw, dict) or raw.get("schema_version") != 1:
        return None
    baseline_id = raw.get("baseline_id")
    if not isinstance(baseline_id, str) or not BASELINE_ID_RE.fullmatch(baseline_id):
        return None
    raw_frames = raw.get("frames")
    if not isinstance(raw_frames, list):
        return None

    whitelist: set[str] = set()
    video_rel = None
    raw_video = raw.get("video_compare_relpath")
    if raw_video is not None and raw_video != "":
        norm = _normalize_relpath(raw_video)
        if norm is None or Path(norm).suffix.lower() != ".mp4":
            return None
        video_rel = norm
        whitelist.add(norm)

    gaps_rel = None
    raw_gaps = raw.get("gaps_relpath")
    if raw_gaps is not None and raw_gaps != "":
        norm = _normalize_relpath(raw_gaps)
        if norm is None or Path(norm).suffix.lower() != ".json":
            return None
        gaps_rel = norm
        whitelist.add(norm)
    else:
        default_gaps = pack_dir / "gaps.json"
        if _is_safe_path(default_gaps, root=pack_dir) and default_gaps.is_file():
            gaps_rel = "gaps.json"
            whitelist.add("gaps.json")

    safe_frames = []
    for frame in raw_frames:
        if not isinstance(frame, dict):
            return None
        t_sec = frame.get("t_sec")
        if not _is_finite_nonneg(t_sec):
            return None
        item: dict = {"t_sec": t_sec}
        for key in ("real_relpath", "render_relpath", "pair_relpath"):
            raw_path = frame.get(key)
            if raw_path is None or raw_path == "":
                item[key] = None
                continue
            norm = _normalize_relpath(raw_path)
            if norm is None or Path(norm).suffix.lower() not in BASELINE_IMAGE_EXTS:
                return None
            whitelist.add(norm)
            item[key] = norm
        xy = frame.get("xy")
        if (isinstance(xy, list) and len(xy) == 2
                and all(isinstance(v, (int, float)) and not isinstance(v, bool)
                        and math.isfinite(v) for v in xy)):
            item["xy"] = [xy[0], xy[1]]
        else:
            item["xy"] = None
        for num_key in ("z", "yaw_deg", "pitch_deg"):
            val = frame.get(num_key)
            if (isinstance(val, (int, float)) and not isinstance(val, bool)
                    and math.isfinite(val)):
                item[num_key] = val
            else:
                item[num_key] = None
        for str_key in ("pose_source", "pose_confidence", "label"):
            val = frame.get(str_key)
            item[str_key] = val if isinstance(val, str) else ""
        safe_frames.append(item)
    safe_frames.sort(key=lambda entry: entry["t_sec"])

    raw_cam = raw.get("camera_model")
    camera_model = {}
    if isinstance(raw_cam, dict):
        for cam_key in ("focal_mm", "sensor_width_mm", "height_m"):
            val = raw_cam.get(cam_key)
            if (isinstance(val, (int, float)) and not isinstance(val, bool)
                    and math.isfinite(val) and val > 0):
                camera_model[cam_key] = val

    t_start = raw.get("t_start")
    t_end = raw.get("t_end")
    fps = raw.get("fps")
    if not _is_finite_nonneg(t_start):
        t_start = safe_frames[0]["t_sec"] if safe_frames else 0
    if not _is_finite_nonneg(t_end):
        t_end = safe_frames[-1]["t_sec"] if safe_frames else t_start
    if not (_is_finite_nonneg(fps) and fps > 0):
        fps = 1

    manifest_clean = {
        "schema_version": 1,
        "baseline_id": baseline_id,
        "video_id": raw.get("video_id") if isinstance(raw.get("video_id"), str) else "",
        "title": raw.get("title") if isinstance(raw.get("title"), str) else baseline_id,
        "t_start": t_start,
        "t_end": t_end,
        "fps": fps,
        "camera_model": camera_model,
        "video_compare_relpath": video_rel,
        "gaps_relpath": gaps_rel,
        "frames": safe_frames,
    }
    has_video = False
    if video_rel:
        v_target = pack_dir.joinpath(*video_rel.split("/"))
        has_video = _is_safe_path(v_target, root=pack_dir) and v_target.is_file()
    has_gaps = False
    if gaps_rel:
        g_target = pack_dir.joinpath(*gaps_rel.split("/"))
        has_gaps = _is_safe_path(g_target, root=pack_dir) and g_target.is_file()
    return {
        "baseline_id": baseline_id,
        "dir": pack_dir,
        "manifest": manifest_clean,
        "whitelist": whitelist,
        "summary": {
            "baseline_id": baseline_id,
            "title": manifest_clean["title"],
            "video_id": manifest_clean["video_id"],
            "t_start": manifest_clean["t_start"],
            "t_end": manifest_clean["t_end"],
            "fps": manifest_clean["fps"],
            "frame_count": len(safe_frames),
            "has_video": has_video,
            "has_gaps": has_gaps,
            "manifest_url": f"/_local/baseline/{baseline_id}/baseline_manifest.json",
        },
    }


def _baseline_pack_dirs(root: Path, directory: Path, depth: int) -> Iterator[Path]:
    if not _is_safe_path(directory, root):
        return
    try:
        if not directory.is_dir():
            return
        if (directory / "baseline_manifest.json").is_file():
            yield directory
            return
        if depth == 0:
            return
        children = sorted(directory.iterdir(), key=lambda path: path.name)
    except OSError:
        return
    for child in children:
        if child.name.casefold() not in BASELINE_SCAN_SKIP:
            yield from _baseline_pack_dirs(root, child, depth - 1)


def discover_baseline_packs(baseline_dir: BaselineDirs) -> dict[str, dict]:
    """按目录的传入顺序挂载，同一个 ID 保留首次通过校验的包。"""
    if baseline_dir is None:
        return {}
    directories = (baseline_dir,) if isinstance(baseline_dir, (str, Path)) else baseline_dir
    packs: dict[str, dict] = {}
    for directory in directories:
        if directory == "":
            continue
        root = Path(directory)
        for pack_dir in _baseline_pack_dirs(root, root, depth=2):
            pack = _parse_baseline_pack(pack_dir)
            if pack is not None:
                packs.setdefault(pack["baseline_id"], pack)
    return packs


def _is_engine_dir_available(engine_dir: Path | None) -> bool:
    if engine_dir is None or not engine_dir.is_dir():
        return False
    index_path = engine_dir / "index.html"
    return _is_safe_path(index_path, root=engine_dir) and index_path.is_file()


def _count_streetview_cache(cache_dir: Path | None) -> int:
    if cache_dir is None or not cache_dir.is_dir():
        return 0
    if not _is_safe_path(cache_dir, root=cache_dir):
        return 0
    try:
        return sum(
            1 for item in cache_dir.iterdir()
            if STREETVIEW_CACHE_NAME_RE.fullmatch(item.name)
            and _is_safe_path(item, root=cache_dir)
            and item.is_file()
        )
    except OSError:
        return 0


def _reject_json_constant(token: str):
    raise ValueError(f"JSON 不允许非常规数值：{token}")


class _LocalHandler(http.server.SimpleHTTPRequestHandler):
    extensions_map = {
        **http.server.SimpleHTTPRequestHandler.extensions_map,
        ".css": "text/css; charset=utf-8",
        ".html": "text/html; charset=utf-8",
        ".jpeg": "image/jpeg",
        ".jpg": "image/jpeg",
        ".js": "text/javascript; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".mjs": "text/javascript; charset=utf-8",
        ".mov": "video/quicktime",
        ".mp4": "video/mp4",
        ".png": "image/png",
        ".svg": "image/svg+xml",
        ".webm": "video/webm",
        ".webp": "image/webp",
    }

    def __init__(self, *args, local_dir=None, baseline_dir: BaselineDirs = None,
                 engine_dir=None, streetview_daemon=None, streetview_cache=None, **kwargs):
        self.local_dir = Path(local_dir) if local_dir else None
        self.baseline_dir = baseline_dir
        self.engine_dir = Path(engine_dir) if engine_dir else None
        self.streetview_daemon = streetview_daemon
        if streetview_cache:
            self.streetview_cache = Path(streetview_cache)
        elif streetview_daemon is not None and getattr(streetview_daemon, "cache_dir", None):
            self.streetview_cache = Path(streetview_daemon.cache_dir)
        else:
            self.streetview_cache = None
        super().__init__(*args, **kwargs)

    def _raw_url_path(self) -> str:
        return urllib.parse.unquote(urllib.parse.urlsplit(self.path).path)

    def _is_local_route(self) -> bool:
        raw_path = self._raw_url_path()
        return raw_path == "/__local__" or raw_path.startswith("/__local__/")

    def _is_engine_route(self) -> bool:
        raw_path = self._raw_url_path()
        return raw_path == "/_local/engine" or raw_path.startswith("/_local/engine/")

    def _is_streetview_route(self) -> bool:
        raw_path = self._raw_url_path()
        return raw_path == "/_local/streetview" or raw_path.startswith("/_local/streetview/")

    def _is_baseline_route(self) -> bool:
        raw_path = self._raw_url_path()
        return raw_path == "/_local" or raw_path.startswith("/_local/")

    def _send_json_bytes(self, payload: dict, send_body: bool, status: int = 200) -> None:
        body = json.dumps(
            payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if send_body:
            self.wfile.write(body)

    def _send_method_not_allowed(self, allow: str, send_body: bool) -> None:
        body = b"Method Not Allowed"
        self.send_response(405, "Method Not Allowed")
        self.send_header("Allow", allow)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if send_body:
            self.wfile.write(body)

    def _read_json_body(self, max_bytes: int = STREETVIEW_MAX_BODY_BYTES) -> tuple[dict | None, int | None, str | None]:
        if self.headers.get("Transfer-Encoding"):
            return None, 411, "不支持分块请求体"
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            return {}, None, None
        try:
            length = int(raw_len.strip())
        except ValueError:
            return None, 400, "无效的 Content-Length"
        if length < 0:
            return None, 400, "无效的 Content-Length"
        if length > max_bytes:
            return None, 413, "请求体过大"
        if length == 0:
            return {}, None, None
        raw = self.rfile.read(length)
        if not raw:
            return {}, None, None
        try:
            parsed = json.loads(
                raw.decode("utf-8"), parse_constant=_reject_json_constant
            )
        except (UnicodeDecodeError, ValueError):
            return None, 400, "请求体须为合法 UTF-8 JSON"
        if not isinstance(parsed, dict):
            return None, 400, "请求体须为 JSON 对象"
        return parsed, None, None

    def _serve_file_with_range(
        self,
        target: Path,
        send_body: bool,
        content_type: str | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        ctype = content_type or self.guess_type(str(target))
        try:
            stream = target.open("rb")
        except OSError:
            self.send_error(404, "Not Found")
            return
        with stream:
            total = os.fstat(stream.fileno()).st_size
            range_header = self.headers.get("Range")
            if range_header is None:
                start, end = 0, total - 1
                length = total
                self.send_response(200)
            else:
                parsed = _parse_byte_range(range_header, total)
                if parsed is None:
                    self.send_response(416, "Range Not Satisfiable")
                    self.send_header("Content-Range", f"bytes */{total}")
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                start, end = parsed
                length = end - start + 1
                self.send_response(206, "Partial Content")
                self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for key, value in extra_headers.items():
                    self.send_header(key, value)
            self.end_headers()
            if not send_body or length <= 0:
                return
            if start > 0:
                stream.seek(start)
            remaining = length
            while remaining > 0:
                chunk = stream.read(min(65536, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def _serve_engine(self, send_body: bool) -> None:
        raw_path = self._raw_url_path()
        if (self.engine_dir is None or not self.engine_dir.is_dir()
                or "\\" in raw_path or "\x00" in raw_path):
            self.send_error(404, "Not Found")
            return
        prefix = "/_local/engine/"
        if not raw_path.startswith(prefix):
            self.send_error(404, "Not Found")
            return
        rel = raw_path[len(prefix):]
        if not rel or rel.endswith("/"):
            rel = rel + "index.html"
        relpath = _normalize_relpath(rel)
        if relpath is None:
            self.send_error(404, "Not Found")
            return
        target = self.engine_dir.joinpath(*relpath.split("/"))
        suffix = target.suffix.lower()
        if (suffix in ENGINE_FORBIDDEN_EXTS
                or not _is_safe_path(target, root=self.engine_dir)
                or not target.is_file()):
            self.send_error(404, "Not Found")
            return
        ctype = ENGINE_MIME.get(suffix, "application/octet-stream")
        accept_encoding = self.headers.get("Accept-Encoding", "")
        gz_target = target.with_name(target.name + ".gz")
        zipped = (
            self.headers.get("Range") is None
            and suffix != ".gz"
            and bool(GZIP_ENCODING_RE.search(accept_encoding))
            and _is_safe_path(gz_target, root=self.engine_dir)
            and gz_target.is_file()
        )
        if zipped:
            try:
                stream = gz_target.open("rb")
            except OSError:
                self.send_error(404, "Not Found")
                return
            with stream:
                total = os.fstat(stream.fileno()).st_size
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Encoding", "gzip")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Vary", "Accept-Encoding")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(total))
                self.end_headers()
                if send_body and total > 0:
                    while True:
                        chunk = stream.read(65536)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
            return
        self._serve_file_with_range(
            target,
            send_body,
            content_type=ctype,
            extra_headers={
                "X-Content-Type-Options": "nosniff",
                "Vary": "Accept-Encoding",
            },
        )

    def _streetview_status_payload(self, daemon_status: dict | None = None) -> dict:
        engine_ok = _is_engine_dir_available(self.engine_dir)
        if self.streetview_daemon is not None:
            st = daemon_status if daemon_status is not None else self.streetview_daemon.status()
            available = bool(st.get("available"))
            state = st.get("state", "disabled")
            device = st.get("device")
            error = st.get("error")
            cache_count = int(st.get("cache_count", 0))
            stage = st.get("stage", state)
            stage_label = st.get("stage_label")
            progress = st.get("progress", 1.0 if state == "ready" else 0.0)
            elapsed_sec = st.get("elapsed_sec", 0.0)
            eta_sec = st.get("eta_sec")
            sample = st.get("sample")
            total_samples = st.get("total_samples")
            first_frame_done = bool(st.get("first_frame_done", False))
        else:
            available = False
            state = "disabled"
            device = None
            error = "未配置校园 Blender 底本"
            cache_count = _count_streetview_cache(self.streetview_cache)
            stage = "disabled"
            stage_label = error
            progress = 0.0
            elapsed_sec = 0.0
            eta_sec = None
            sample = None
            total_samples = None
            first_frame_done = False
        return {
            "engine_available": engine_ok,
            "engine_url": "/_local/engine/index.html" if engine_ok else None,
            "blender_available": available,
            "blender_state": state,
            "blender_device": device,
            "blender_error": error,
            "available": available,
            "state": state,
            "device": device,
            "error": error,
            "cache_count": cache_count,
            "stage": stage,
            "stage_label": stage_label,
            "progress": progress,
            "elapsed_sec": elapsed_sec,
            "eta_sec": eta_sec,
            "sample": sample,
            "total_samples": total_samples,
            "first_frame_done": first_frame_done,
        }

    def _serve_streetview_get(self, send_body: bool) -> None:
        raw_path = self._raw_url_path()
        if "\\" in raw_path or "\x00" in raw_path:
            self.send_error(404, "Not Found")
            return
        if raw_path == "/_local/streetview/status":
            self._send_json_bytes(self._streetview_status_payload(), send_body)
            return
        if raw_path in {
            "/_local/streetview/warmup",
            "/_local/streetview/render",
            "/_local/streetview/stop",
        }:
            self._send_method_not_allowed("POST", send_body)
            return
        cache_prefix = "/_local/streetview/cache/"
        if raw_path.startswith(cache_prefix):
            filename = raw_path[len(cache_prefix):]
            if (self.streetview_cache is None
                    or "/" in filename
                    or not STREETVIEW_CACHE_NAME_RE.fullmatch(filename)):
                self.send_error(404, "Not Found")
                return
            target = self.streetview_cache / filename
            if (not _is_safe_path(target, root=self.streetview_cache)
                    or not target.is_file()):
                self.send_error(404, "Not Found")
                return
            self._serve_file_with_range(
                target,
                send_body,
                content_type="image/jpeg",
                extra_headers={"X-Content-Type-Options": "nosniff"},
            )
            return
        self.send_error(404, "Not Found")

    def _serve_streetview_post(self) -> None:
        raw_path = self._raw_url_path()
        if "\\" in raw_path or "\x00" in raw_path:
            self.send_error(404, "Not Found")
            return
        if (raw_path == "/_local/streetview/status"
                or raw_path.startswith("/_local/streetview/cache/")):
            self._send_method_not_allowed("GET, HEAD", send_body=True)
            return
        if raw_path not in {
            "/_local/streetview/warmup",
            "/_local/streetview/render",
            "/_local/streetview/stop",
        }:
            self.send_error(404, "Not Found")
            return
        body, err_status, err_msg = self._read_json_body(STREETVIEW_MAX_BODY_BYTES)
        if err_status is not None:
            self._send_json_bytes(
                {"ok": False, "error": err_msg}, send_body=True, status=err_status
            )
            return
        if raw_path == "/_local/streetview/stop":
            if self.streetview_daemon is None:
                payload = self._streetview_status_payload()
                payload["ok"] = True
                self._send_json_bytes(payload, send_body=True)
                return
            st = self.streetview_daemon.stop()
            payload = self._streetview_status_payload(st)
            payload["ok"] = True
            self._send_json_bytes(payload, send_body=True)
            return
        if raw_path == "/_local/streetview/warmup":
            if self.streetview_daemon is None:
                payload = self._streetview_status_payload()
                payload["ok"] = False
                self._send_json_bytes(payload, send_body=True)
                return
            st = self.streetview_daemon.warmup()
            payload = self._streetview_status_payload(st)
            payload["ok"] = bool(st.get("available"))
            self._send_json_bytes(payload, send_body=True)
            return
        try:
            validated = render_daemon.validate_render_params(body)
        except ValueError as exc:
            self._send_json_bytes(
                {"ok": False, "error": str(exc)}, send_body=True, status=400
            )
            return
        pose = {
            "x": validated["x"],
            "y": validated["y"],
            "yaw_deg": validated["yaw_deg"],
            "pitch_deg": validated["pitch_deg"],
            "fov_deg": validated["fov_deg"],
            "eye_height": validated["eye_height"],
            "time_of_day": validated["time_of_day"],
        }
        force = bool(validated["force"])
        if self.streetview_daemon is None:
            self._send_json_bytes({
                "ok": False,
                "key": None,
                "image_url": None,
                "cached": False,
                "superseded": False,
                "elapsed_ms": 0,
                "device": None,
                "pose": pose,
                "error": "未配置校园 Blender 底本",
            }, send_body=True)
            return
        result = self.streetview_daemon.render(validated, force=force)
        ok = bool(result.get("ok"))
        key = result.get("key")
        image_url = (
            f"/_local/streetview/cache/{key}.jpg"
            if ok and isinstance(key, str) and STREETVIEW_CACHE_NAME_RE.fullmatch(f"{key}.jpg")
            else None
        )
        out_pose = dict(pose)
        for extra_key in ("z", "ground_z", "ground_object"):
            if result.get(extra_key) is not None:
                out_pose[extra_key] = result[extra_key]
        self._send_json_bytes({
            "ok": ok,
            "key": key,
            "image_url": image_url,
            "cached": bool(result.get("cached", False)),
            "superseded": bool(result.get("superseded", False)),
            "elapsed_ms": result.get("elapsed_ms"),
            "device": result.get("device"),
            "pose": out_pose,
            "error": result.get("error"),
        }, send_body=True)

    def _serve_baseline(self, send_body: bool) -> None:
        raw_path = self._raw_url_path()
        if "\\" in raw_path or "\x00" in raw_path:
            self.send_error(404, "Not Found")
            return
        if raw_path == "/_local/baseline/status.json":
            packs = discover_baseline_packs(self.baseline_dir)
            payload = {
                "schema_version": 1,
                "enabled": bool(packs),
                "packs": [pack["summary"] for pack in packs.values()],
            }
            self._send_json_bytes(payload, send_body)
            return
        prefix = "/_local/baseline/"
        if not raw_path.startswith(prefix):
            self.send_error(404, "Not Found")
            return
        rest = raw_path[len(prefix):]
        if "/" not in rest:
            self.send_error(404, "Not Found")
            return
        pack_id, raw_rel = rest.split("/", 1)
        if not BASELINE_ID_RE.fullmatch(pack_id):
            self.send_error(404, "Not Found")
            return
        relpath = _normalize_relpath(raw_rel)
        if relpath is None:
            self.send_error(404, "Not Found")
            return
        if Path(relpath).suffix.lower() not in BASELINE_ALLOWED_EXTS:
            self.send_error(404, "Not Found")
            return
        pack = discover_baseline_packs(self.baseline_dir).get(pack_id)
        if pack is None:
            self.send_error(404, "Not Found")
            return
        if relpath == "baseline_manifest.json":
            self._send_json_bytes(pack["manifest"], send_body)
            return
        if relpath not in pack["whitelist"]:
            self.send_error(404, "Not Found")
            return
        target = pack["dir"].joinpath(*relpath.split("/"))
        if (not _is_safe_path(target, root=pack["dir"])
                or not target.is_file()):
            self.send_error(404, "Not Found")
            return
        self._serve_file_with_range(target, send_body)

    def _serve_local(self, send_body: bool) -> None:
        raw_path = self._raw_url_path()
        if "\\" in raw_path or "\x00" in raw_path:
            self.send_error(404, "Not Found")
            return
        if raw_path == "/__local__/manifest.json":
            loaded = _load_local_manifest(self.local_dir)
            if loaded is None:
                self.send_error(404, "Not Found")
                return
            payload, _ = loaded
            self._send_json_bytes(payload, send_body)
            return
        if raw_path.startswith("/__local__/media/"):
            relpath = _normalize_relpath(raw_path[len("/__local__/media/"):])
            if relpath is None:
                self.send_error(404, "Not Found")
                return
            loaded = _load_local_manifest(self.local_dir)
            if loaded is None:
                self.send_error(404, "Not Found")
                return
            _, whitelist = loaded
            if relpath not in whitelist or self.local_dir is None:
                self.send_error(404, "Not Found")
                return
            target = self.local_dir.joinpath(*relpath.split("/"))
            if (not _is_safe_path(target, root=self.local_dir)
                    or not target.is_file()):
                self.send_error(404, "Not Found")
                return
            self._serve_file_with_range(target, send_body)
            return
        self.send_error(404, "Not Found")

    def do_GET(self):
        try:
            if self._is_local_route():
                self._serve_local(send_body=True)
                return
            if self._is_engine_route():
                self._serve_engine(send_body=True)
                return
            if self._is_streetview_route():
                self._serve_streetview_get(send_body=True)
                return
            if self._is_baseline_route():
                self._serve_baseline(send_body=True)
                return
            super().do_GET()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return

    def do_HEAD(self):
        try:
            if self._is_local_route():
                self._serve_local(send_body=False)
                return
            if self._is_engine_route():
                self._serve_engine(send_body=False)
                return
            if self._is_streetview_route():
                self._serve_streetview_get(send_body=False)
                return
            if self._is_baseline_route():
                self._serve_baseline(send_body=False)
                return
            super().do_HEAD()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return

    def do_POST(self):
        try:
            if self._is_streetview_route():
                self._serve_streetview_post()
                return
            self._send_method_not_allowed("GET, HEAD", send_body=True)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return

    def list_directory(self, path):
        self.send_error(404, "Not Found")
        return None

    def send_head(self):
        raw_path = self._raw_url_path()
        if ("\\" in raw_path or "\x00" in raw_path
                or raw_path == "/__local__" or raw_path.startswith("/__local__/")
                or raw_path == "/_local" or raw_path.startswith("/_local/")
                or any(part in {".", ".."} for part in raw_path.split("/"))):
            self.send_error(404, "Not Found")
            return None
        target = Path(self.translate_path(self.path))
        if not _is_safe_path(target, Path(self.directory)):
            self.send_error(404, "Not Found")
            return None
        if target.is_dir():
            for name in getattr(self, "index_pages", ("index.html", "index.htm")):
                candidate = target / name
                if candidate.is_symlink() or not _is_safe_path(candidate, Path(self.directory)):
                    self.send_error(404, "Not Found")
                    return None
                if candidate.is_file():
                    return super().send_head()
            return self.list_directory(str(target))
        return super().send_head()

    def log_message(self, fmt, *args):
        print(f"[serve] {self.address_string()} {fmt % args}")


class _LocalHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"
    daemon_threads = True

    def __init__(self, server_address, RequestHandlerClass, bind_and_activate=True,
                 streetview_daemon=None):
        self.streetview_daemon = streetview_daemon
        super().__init__(server_address, RequestHandlerClass, bind_and_activate)

    def server_bind(self) -> None:
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def server_close(self) -> None:
        try:
            super().server_close()
        finally:
            if self.streetview_daemon is not None:
                self.streetview_daemon.close()


def _resolve_streetview_cache(out_dir, local_dir=None, streetview_cache=None) -> Path | None:
    if streetview_cache is not None:
        return Path(streetview_cache) if streetview_cache != "" else None
    if local_dir:
        return Path(local_dir) / "streetview_renders"
    return Path(out_dir).resolve().parent / "streetview_renders"


def _serve(out_dir, port: int, local_dir=None, baseline_dir: BaselineDirs = None,
           engine_dir=None, blend_file=None, blender_exe=None,
           streetview_cache=None) -> int:
    if not 0 < port < 65536:
        print("ERROR 端口必须在 1–65535", file=sys.stderr)
        return 1
    loaded = _load_local_manifest(Path(local_dir)) if local_dir else None
    packs = discover_baseline_packs(baseline_dir)
    engine_path = Path(engine_dir) if engine_dir else None
    cache_path = _resolve_streetview_cache(
        out_dir, local_dir=local_dir, streetview_cache=streetview_cache)
    blend_path = Path(blend_file) if blend_file else None
    blender_path = blender_exe if blender_exe else None
    daemon = None
    if blend_path is not None and cache_path is not None:
        daemon = render_daemon.StreetviewRenderDaemon(
            blend_path, cache_path, blender_exe=blender_path)
    handler = functools.partial(
        _LocalHandler, directory=str(Path(out_dir).resolve()), local_dir=local_dir,
        baseline_dir=baseline_dir, engine_dir=engine_path,
        streetview_daemon=daemon, streetview_cache=cache_path)
    try:
        server = _LocalHTTPServer(("127.0.0.1", port), handler, streetview_daemon=daemon)
    except OSError as exc:
        if daemon is not None:
            daemon.close()
        if exc.errno == errno.EADDRINUSE or getattr(exc, "winerror", None) in {10013, 10048}:
            print(f"端口 {port} 已被占用或保留。请先关闭旧预览窗口，或改用其他端口。",
                  file=sys.stderr)
        else:
            print(f"无法监听本地端口 {port}（{exc}）。请尝试改用其他端口。",
                  file=sys.stderr)
        return 1
    try:
        with server:
            print(f"本地预览  http://127.0.0.1:{port}/")
            if loaded is None:
                print("本地路线素材：未挂载")
            else:
                print(f"本地路线素材：已挂载 {len(loaded[0]['videos'])} 条路线的素材索引")
            print(f"3D 同机位对比：已挂载 {len(packs)} 个包", flush=True)
            for index, pack in enumerate(packs.values(), 1):
                print(f"  {index}. {pack['summary']['title']}", flush=True)
            if _is_engine_dir_available(engine_path):
                print("实时 3D 校园引擎：已挂载 /_local/engine/", flush=True)
            else:
                print("实时 3D 校园引擎：未挂载", flush=True)
            if daemon is not None:
                st = daemon.status()
                if st["available"]:
                    print(f"本机 Cycles 街景渲染：就绪（已有 {st['cache_count']} 张缓存）", flush=True)
                else:
                    print(f"本机 Cycles 街景渲染：不可用（{st['error']}）", flush=True)
            else:
                print("本机 Cycles 街景渲染：未配置底本", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
    finally:
        if daemon is not None:
            daemon.close()
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="编译五山实拍覆盖地图静态站点")
    parser.add_argument(
        "--routes",
        default=str(common.REPO_ROOT / "docs/progress/fieldwork/routes"),
        help="公开 L1 路书文件或目录",
    )
    parser.add_argument(
        "--web-dir", default=str(common.REPO_ROOT / "tools/fieldwork/web"),
        help="纯静态前端源码目录",
    )
    parser.add_argument(
        "--out", default=str(common.REPO_ROOT / ".wushan-parts/fieldwork"),
        help="构建输出目录",
    )
    parser.add_argument("--serve", type=int, default=None, metavar="PORT",
                        help="构建后仅在 127.0.0.1 启动本地预览")
    parser.add_argument(
        "--local-dir", default=None,
        help="本机私密素材目录（仅 --serve 时只读提供 /__local__/ 白名单媒体流，不写入构建目录）",
    )
    parser.add_argument(
        "--baseline-dir", action="append", default=[],
        help="本机 3D 同机位对比包目录或其父目录，可按默认展示顺序重复传入（仅 --serve 时只读挂载）",
    )
    parser.add_argument(
        "--engine-dir", default=None,
        help="已构建的 3D 校园引擎静态目录（仅 --serve 时只读挂载 /_local/engine/；传空字符串禁用自动探测）",
    )
    parser.add_argument(
        "--blend-file", default=None,
        help="整校校园 .blend 底本路径（仅 --serve 时按需启用本机 Cycles 街景渲染）",
    )
    parser.add_argument(
        "--blender", default=None,
        help="显式指定 Blender 可执行文件路径（默认自动探测 PATH 与标准安装目录）",
    )
    parser.add_argument(
        "--streetview-cache", default=None,
        help="Cycles 街景渲染缓存目录（默认 <local-dir>/streetview_renders 或构建目录同级缓存目录；传空字符串禁用）",
    )
    args = parser.parse_args(argv)
    code = build_site(args.routes, args.web_dir, args.out)
    if code or args.serve is None:
        return code
    engine_dir = args.engine_dir
    if engine_dir is None:
        default_engine = common.REPO_ROOT / "engine/dist"
        if _is_engine_dir_available(default_engine):
            engine_dir = default_engine
    elif engine_dir == "":
        engine_dir = None
    return _serve(
        args.out,
        args.serve,
        local_dir=args.local_dir,
        baseline_dir=args.baseline_dir,
        engine_dir=engine_dir,
        blend_file=args.blend_file or None,
        blender_exe=args.blender or None,
        streetview_cache=args.streetview_cache,
    )


if __name__ == "__main__":
    raise SystemExit(main())
