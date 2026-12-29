# SPDX-License-Identifier: MIT
"""五山实拍工具的完整标准库 unittest 回归。"""

from __future__ import annotations

import copy
import functools
import http.client
import http.server
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import build
import common
import corridors
import extract_l1
import extract_l2
import render_daemon
import sync_catalog
import validate


FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")
SPDX_LINE = b"# SPDX-License-Identifier: MIT\n"
SOURCE_FILES = (
    "common.py", "corridors.py", "extract_l1.py", "extract_l2.py", "validate.py",
    "build.py", "render_daemon.py", "blender_streetview_worker.py",
    "sync_catalog.py", "test_fieldwork.py",
)
TEXT_HYGIENE_FILES = (
    "docs/progress/fieldwork/schema/route.v1.schema.json",
    "tools/fieldwork/README.md",
    "docs/progress/fieldwork/README.md",
    ".agents/skills/wushan-fieldwork/SKILL.md",
)


def make_route(catalog: dict, video_id: str = "vid-202612-ts-eastfield-01") -> dict:
    road = next(iter(catalog["roads_by_id"].values()))
    building_id = next(iter(catalog["buildings_index"]))
    building = catalog["buildings_index"][building_id]
    x, y = road["xy"][0]
    return {
        "schema_version": 1,
        "video_id": video_id,
        "title": "泰山 · 东区运动场北侧环拍",
        "captured_month": "2026-12",
        "duration_sec": 100.0,
        "districts": [road["district_id"]],
        "capture_mode": "walk",
        "overall_quality": "day_clear",
        "review_status": "unverified",
        "gps_anchor_note": "起点单点定位仅作候选片区提示，路线按沿途地标校准。",
        "segments": [{
            "seg_idx": 0,
            "t_start": 0.0,
            "t_end": 90.0,
            "road": {
                "osm_id": road["osm_id"],
                "part": road["part"],
                "segment_key": road["segment_key"],
                "road_name": road["name"],
                "direction": "forward",
            },
            "quality": "day_clear",
            "night_degraded": False,
            "visible_buildings": [{
                "building_id": building_id,
                "name": building["name"],
                "side": "left",
                "certainty": "observed",
            }],
            "permanent_summary": "测试段：双车道校道与人行道，路面平整。",
            "observations": [{
                "category": "road_surface",
                "detail": "路面平整，两侧有连续人行道与路缘石。",
                "certainty": "observed",
                "basis": "video_frame",
                "permanence": "permanent",
                "t_sec": 10.0,
            }],
            "anchors": [{
                "t_sec": 0.0,
                "xy": [round(x, 1), round(y, 1)],
                "label": "道路起点",
                "certainty": "observed",
            }],
            "review_status": "unverified",
        }],
        "sources_and_license": {
            "road_basis": (
                "src/campus/terrain74/inputs/geo/base.json + "
                "docs/progress/districts/roads.csv"
            ),
            "license": "CC-BY-4.0",
        },
    }


def observation(route: dict) -> dict:
    return route["segments"][0]["observations"][0]


class CatalogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = common.load_campus_catalog()

    def test_real_catalog_counts(self):
        catalog = self.catalog
        counts = catalog["counts"]
        self.assertEqual(counts["roads_logical"], 606)
        self.assertEqual(counts["roads_segments"], 628)
        self.assertEqual(counts["roads_extensions"], 22)
        self.assertEqual(counts["buildings_registered"], 372)
        self.assertEqual(counts["buildings_mapped"], 244)
        self.assertEqual(counts["buildings_polygons"], 235)
        self.assertEqual(counts["buildings_shared"], 6)
        self.assertEqual(counts["buildings_unmapped"], 128)
        self.assertEqual(counts["buildings_background"], 56)
        self.assertEqual(len(catalog["roads"]), 628)
        self.assertEqual(len(catalog["roads_by_id"]), 606)
        self.assertEqual(len(catalog["buildings_geo"]), 291)
        self.assertEqual(len(catalog["buildings_index"]), 372)
        self.assertEqual(len(catalog["districts"]), 10)
        self.assertEqual(len(catalog["unmapped_buildings"]), 128)
        self.assertEqual(
            sum(len(ids) for ids in catalog["unmapped_by_district"].values()), 128)

    def test_cross_boundary_shared_osm_ids(self):
        catalog = self.catalog
        counts = {}
        for road in catalog["roads"]:
            counts[road["osm_id"]] = counts.get(road["osm_id"], 0) + 1
        shared = [osm_id for osm_id, count in counts.items() if count > 1]
        self.assertEqual(len(shared), 21)
        self.assertEqual(sum(1 for road in catalog["roads"]
                             if not road["primary_in_csv"]), 22)
        for osm_id in shared:
            self.assertIn(osm_id, catalog["roads_by_id"])

    def test_bom_csv_files(self):
        progress = common.REPO_ROOT / "docs/progress/districts"
        for name in ("roads.csv", "exteriors.csv", "buildings.csv"):
            raw = (progress / name).read_bytes()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), name)
            rows = common.read_csv_utf8_sig(progress / name)
            self.assertEqual(len(rows), 606 if name == "roads.csv" else 372, name)

    def test_road_tier_classification_and_primary_counts(self):
        self.assertEqual(
            common.classify_road_tier("residential", "未命名", 4.0), "primary")
        self.assertEqual(
            common.classify_road_tier("service", "紫荆路", 4.0), "primary")
        self.assertEqual(
            common.classify_road_tier("footway", "红满堂步道", 3.0), "foot")
        self.assertEqual(
            common.classify_road_tier("footway", "未命名", 6.0), "primary")
        self.assertEqual(
            common.classify_road_tier("living_street", "未命名", 4.5), "secondary")
        self.assertEqual(
            common.classify_road_tier("service", "未命名", 5.9), "secondary")
        self.assertEqual(
            common.classify_road_tier("steps", "未命名", 2.0), "foot")

        catalog = self.catalog
        counts = catalog["counts"]
        self.assertEqual(counts["primary_roads"], 208)
        self.assertEqual(counts["primary_road_m"], 27204.4)
        for road in catalog["roads"]:
            self.assertIsInstance(road["width_m"], float)
            self.assertEqual(road["width_m"], round(road["width_m"], 1))
            self.assertIn(road["road_tier"], {"primary", "secondary", "foot"})
        self.assertEqual(
            sum(d["primary_roads"] for d in catalog["districts"]),
            counts["primary_roads"],
        )
        self.assertEqual(
            round(sum(d["primary_road_m"] for d in catalog["districts"]), 1),
            counts["primary_road_m"],
        )

    def test_time_of_day_and_rating_inference_helpers(self):
        day_seg = {"quality": "day_clear"}
        shaky_seg = {"quality": "backlight_shaky"}
        night_seg = {"quality": "night", "rating": "poor"}
        self.assertEqual(common.infer_segment_time_of_day(day_seg), "day")
        self.assertEqual(common.infer_segment_time_of_day(shaky_seg), "day")
        self.assertEqual(common.infer_segment_time_of_day(night_seg), "night")
        self.assertEqual(common.infer_segment_rating(day_seg), "good")
        self.assertEqual(common.infer_segment_rating(shaky_seg), "fair")
        self.assertEqual(common.infer_segment_rating(night_seg), "poor")
        self.assertEqual(common.infer_anchor_rating({}, day_seg), "good")
        self.assertEqual(
            common.infer_anchor_rating({"rating": "excellent"}, day_seg),
            "excellent",
        )
        self.assertEqual(
            common.infer_route_time_of_day({"segments": [day_seg, shaky_seg]}),
            "day",
        )
        self.assertEqual(
            common.infer_route_time_of_day({"segments": [day_seg, night_seg]}),
            "mixed",
        )
        self.assertEqual(
            common.infer_route_time_of_day({"segments": [night_seg]}),
            "night",
        )


class ValidateRouteTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = common.load_campus_catalog()
        cls.base = make_route(cls.catalog)

    def route(self) -> dict:
        return copy.deepcopy(self.base)

    def errors(self, route: dict) -> list[str]:
        errors, _ = validate.validate_route(route, self.catalog)
        return errors

    def test_valid_example_passes(self):
        errors, warnings = validate.validate_route(self.route(), self.catalog)
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])

    def test_local_path_is_blocked(self):
        route = self.route()
        route["gps_anchor_note"] = "素材见 D:\\example\\OneDrive\\campus\\clip"
        errors = self.errors(route)
        self.assertTrue(errors)
        self.assertTrue(any("隐私门禁" in message for message in errors))
        self.assertTrue(any("gps_anchor_note" in message for message in errors))

    def test_raw_gps_text_is_blocked(self):
        route = self.route()
        observation(route)["detail"] = "原始定位 113.3001, 23.1002，仅作参考。"
        errors = self.errors(route)
        self.assertTrue(any("原始经度" in message for message in errors))
        self.assertTrue(any("原始纬度" in message for message in errors))

    def test_raw_gps_xy_is_blocked(self):
        route = self.route()
        route["segments"][0]["anchors"][0]["xy"] = [113.3001, 23.1002]
        errors = self.errors(route)
        self.assertTrue(any("anchors[0].xy" in message for message in errors))
        self.assertTrue(any("原始经纬度" in message for message in errors))

    def test_reverse_gps_xy_is_blocked(self):
        self.assertFalse(common.is_campus_xy([23.16, 113.35]))
        self.assertFalse(common.is_campus_xy([113.35, 23.16]))
        self.assertTrue(common.is_campus_xy([-685.9, -473.0]))
        route = self.route()
        route["segments"][0]["anchors"][0]["xy"] = [23.16, 113.35]
        errors = self.errors(route)
        self.assertTrue(any("anchors[0].xy" in message for message in errors))
        self.assertTrue(any("原始经纬度" in message for message in errors))

    def test_chinese_adjacent_gps_and_device_are_blocked(self):
        samples = {
            "起点北纬23.1601偏差较大": "原始纬度",
            "起点东经113.3529偏差较大": "原始经度",
            "全程用HUAWEI拍摄": "手机设备指纹",
            "手机vivo录制": "手机设备指纹",
            "手持OPPO横屏": "手机设备指纹",
            "抹除IMEI信息": "设备序列号",
            "见本机 " + "\\".join(("review", "fieldwork_local", "sheet_01.jpg")): "本机私密素材目录",
            "见本机 " + "/".join(("review", "fieldwork_local", "sheet_01.jpg")): "本机私密素材目录",
        }
        for text, label in samples.items():
            with self.subTest(text=text):
                route = self.route()
                observation(route)["detail"] = text
                errors = self.errors(route)
                self.assertTrue(
                    any(label in message for message in errors),
                    f"{text!r} 未被 {label} 规则拦截：{errors}",
                )

    def test_gps_anchor_note_allows_normal_decimals(self):
        route = self.route()
        route["gps_anchor_note"] = "路线按地标人工校准，全长约123.456米，高差2113.456毫米。"
        observation(route)["detail"] = "两侧 opposite 树池宽约123.456厘米。"
        errors, warnings = validate.validate_route(route, self.catalog)
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])

        bad = self.route()
        bad["gps_anchor_note"] = "起点北纬23.1601已丢弃"
        bad_errors = self.errors(bad)
        self.assertTrue(any("gps_anchor_note" in m and "不得包含原始经纬度" in m
                            for m in bad_errors), bad_errors)
        self.assertTrue(any("原始纬度" in m for m in bad_errors), bad_errors)

    def test_route_schema_patterns_match_runtime_rules(self):
        schema_path = (common.REPO_ROOT
                       / "docs/progress/fieldwork/schema/route.v1.schema.json")
        schema = common.load_json_strict(schema_path)
        note_pat = re.compile(
            schema["properties"]["gps_anchor_note"]["not"]["pattern"])
        self.assertIsNotNone(note_pat.search("北纬23.1601"))
        self.assertIsNotNone(note_pat.search("113.3529"))
        self.assertIsNone(note_pat.search("全长约123.456米"))
        self.assertIsNone(note_pat.search("累计2113.456毫米"))
        xy_not = schema["$defs"]["anchor"]["properties"]["xy"]["not"]
        self.assertEqual(len(xy_not["anyOf"]), 2)

    def test_plate_phone_student_are_blocked(self):
        samples = {
            "粤A12345": "中国车牌",
            "粤A·12345": "中国车牌",
            "13800138000": "手机号",
            "202312345678": "12 位学号",
        }
        for text, label in samples.items():
            with self.subTest(text=text):
                route = self.route()
                observation(route)["detail"] = f"路边记录：{text}"
                errors = self.errors(route)
                self.assertTrue(
                    any(label in message for message in errors),
                    f"{text} 未被 {label} 规则拦截：{errors}")

    def test_fake_road_and_building_refs_are_blocked(self):
        route = self.route()
        segment = route["segments"][0]
        segment["road"]["osm_id"] = 999999999
        segment["road"]["segment_key"] = "roads:999999999:0"
        segment["visible_buildings"][0]["building_id"] = "ZZ-999"
        errors = self.errors(route)
        self.assertTrue(any(".road.osm_id" in message for message in errors))
        self.assertTrue(any(".road.segment_key" in message for message in errors))
        self.assertTrue(any(".building_id" in message for message in errors))

    def test_night_signage_observed_is_blocked(self):
        route = self.route()
        segment = route["segments"][0]
        segment["quality"] = "night"
        segment["night_degraded"] = False
        segment["observations"] = [{
            "category": "signage",
            "detail": "暗处店招文字",
            "certainty": "observed",
            "basis": "video_frame",
            "permanence": "temp",
            "t_sec": 10.0,
        }]
        errors = self.errors(route)
        self.assertTrue(any("night_degraded" in message for message in errors))
        self.assertTrue(any("night 段禁止 observed" in message for message in errors))

    def test_night_restricted_detail_requires_unreadable(self):
        for quality in ("night", "backlight_shaky"):
            for certainty, basis in (
                    ("observed", "video_frame"), ("estimated", "visual_estimate")):
                with self.subTest(quality=quality, certainty=certainty):
                    route = self.route()
                    segment = route["segments"][0]
                    segment["quality"] = quality
                    segment["night_degraded"] = True
                    item = {
                        "category": "signage",
                        "detail": "暗处店招文字",
                        "certainty": certainty,
                        "basis": basis,
                        "permanence": "temp",
                    }
                    if certainty == "observed":
                        item["t_sec"] = 10.0
                    segment["observations"] = [item]
                    errors = self.errors(route)
                    self.assertTrue(any(
                        f"{quality} 段禁止 {certainty}" in message
                        for message in errors), errors)
            with self.subTest(quality=quality, certainty="unreadable"):
                route = self.route()
                segment = route["segments"][0]
                segment["quality"] = quality
                segment["night_degraded"] = True
                segment["observations"] = [{
                    "category": "signage",
                    "detail": "夜间暗处，无法辨认。",
                    "certainty": "unreadable",
                    "basis": "occluded_or_dark",
                    "permanence": "temp",
                }]
                errors, _ = validate.validate_route(route, self.catalog)
                self.assertEqual(errors, [])

    def test_anchor_outside_segment_is_blocked(self):
        route = self.route()
        route["segments"][0]["anchors"][0]["t_sec"] = 95.0
        errors = self.errors(route)
        self.assertTrue(any(
            "anchors[0].t_sec" in message and "本段" in message
            for message in errors), errors)

    def test_anchor_order_is_blocked(self):
        route = self.route()
        segment = route["segments"][0]
        segment["anchors"].append({
            "t_sec": 20.0,
            "xy": list(segment["anchors"][0]["xy"]),
            "label": "道路中段",
            "certainty": "observed",
        })
        segment["anchors"].append({
            "t_sec": 15.0,
            "xy": list(segment["anchors"][0]["xy"]),
            "label": "道路回退点",
            "certainty": "observed",
        })
        errors = self.errors(route)
        self.assertTrue(any("不得小于上一锚点" in message for message in errors),
                        errors)

    def test_time_relationship_is_blocked(self):
        route = self.route()
        segment = route["segments"][0]
        segment["t_start"] = 90.0
        segment["t_end"] = 90.0
        errors = self.errors(route)
        self.assertTrue(any("必须小于 t_end" in message for message in errors))

    def test_time_beyond_duration_is_blocked(self):
        route = self.route()
        route["segments"][0]["t_end"] = 200.0
        errors = self.errors(route)
        self.assertTrue(any("超出视频时长" in message for message in errors))

    def test_validate_routes_dir_reports_file(self):
        route = self.route()
        route["gps_anchor_note"] = "\\".join(("C:", "Users", "alice", "Pictures", "x.jpg"))
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / f"{route['video_id']}.json"
            common.write_json_lf(path, route)
            errors, _ = validate.validate_routes_dir(Path(temp), self.catalog)
            self.assertTrue(errors)
            self.assertTrue(any(str(path) in message for message in errors))

    def test_v2_time_of_day_rating_scenery_and_categories_pass(self):
        route = self.route()
        route["time_of_day"] = "mixed"
        route["overall_quality"] = "mixed"
        seg0 = route["segments"][0]
        seg0["t_end"] = 45.0
        seg0["time_of_day"] = "day"
        seg0["rating"] = "excellent"
        seg0["observations"] = [
            {
                "category": "greenery",
                "detail": "道路两侧连续高大乔木行道树冠与灌木绿化带。",
                "certainty": "observed",
                "basis": "video_frame",
                "permanence": "permanent",
                "t_sec": 12.0,
            },
            {
                "category": "roadside_facility",
                "detail": "右侧连续青砖矮围墙与金属护栏、路缘花池。",
                "certainty": "observed",
                "basis": "video_frame",
                "permanence": "permanent",
                "t_sec": 20.0,
            },
        ]
        seg0["anchors"][0]["rating"] = "excellent"
        seg0["anchors"][0]["scenery_note"] = "视野通透，两侧行道树与路缘护栏清晰。"

        seg1 = copy.deepcopy(seg0)
        seg1["seg_idx"] = 1
        seg1["t_start"] = 45.0
        seg1["t_end"] = 90.0
        seg1["time_of_day"] = "night"
        seg1["quality"] = "night"
        seg1["night_degraded"] = True
        seg1["rating"] = "good"
        seg1["observations"] = [
            {
                "category": "greenery",
                "detail": "路灯下可见两侧乔木主干与树冠大体轮廓，不猜具体树种。",
                "certainty": "observed",
                "basis": "video_frame",
                "permanence": "permanent",
                "t_sec": 55.0,
            },
            {
                "category": "roadside_facility",
                "detail": "路口岗亭与人行护栏大体位置。",
                "certainty": "estimated",
                "basis": "visual_estimate",
                "permanence": "permanent",
            },
        ]
        seg1["anchors"][0]["t_sec"] = 45.0
        seg1["anchors"][0]["rating"] = "fair"
        seg1["anchors"][0]["scenery_note"] = "夜间仅路灯近处护栏与树干轮廓清楚。"
        route["segments"].append(seg1)
        errors, warnings = validate.validate_route(route, self.catalog)
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])

    def test_time_of_day_contradictions_are_blocked(self):
        bad_day = self.route()
        bad_day["segments"][0]["time_of_day"] = "night"
        errors = self.errors(bad_day)
        self.assertTrue(any("segments[0].time_of_day" in m for m in errors), errors)

        bad_shaky = self.route()
        bad_shaky["segments"][0]["quality"] = "backlight_shaky"
        bad_shaky["segments"][0]["night_degraded"] = True
        bad_shaky["segments"][0]["time_of_day"] = "night"
        errors = self.errors(bad_shaky)
        self.assertTrue(any("segments[0].time_of_day" in m for m in errors), errors)

        bad_night = self.route()
        bad_night["segments"][0]["quality"] = "night"
        bad_night["segments"][0]["night_degraded"] = True
        bad_night["segments"][0]["time_of_day"] = "day"
        errors = self.errors(bad_night)
        self.assertTrue(any("segments[0].time_of_day" in m for m in errors), errors)

        bad_root = self.route()
        bad_root["time_of_day"] = "night"
        errors = self.errors(bad_root)
        self.assertTrue(any(m.startswith("time_of_day:") for m in errors), errors)

        bad_mixed = self.route()
        bad_mixed["time_of_day"] = "mixed"
        errors = self.errors(bad_mixed)
        self.assertTrue(any(m.startswith("time_of_day:") for m in errors), errors)

    def test_night_excellent_emits_warning_without_blocking(self):
        route = self.route()
        route["time_of_day"] = "night"
        route["overall_quality"] = "night"
        seg = route["segments"][0]
        seg["time_of_day"] = "night"
        seg["quality"] = "night"
        seg["night_degraded"] = True
        seg["rating"] = "excellent"
        seg["observations"] = []
        errors, warnings = validate.validate_route(route, self.catalog)
        self.assertEqual(errors, [])
        self.assertEqual(len(warnings), 1)
        self.assertIn("segments[0].rating", warnings[0])
        self.assertIn("excellent", warnings[0])

    def test_anchor_scenery_note_privacy_and_length_blocked(self):
        route = self.route()
        route["segments"][0]["anchors"][0]["scenery_note"] = (
            "路边停粤A88888，原片见 D:\\Videos\\VID_20261201_120000.mp4"
        )
        errors = self.errors(route)
        self.assertTrue(any("中国车牌" in m for m in errors), errors)
        self.assertTrue(any("本机盘符路径" in m for m in errors), errors)
        self.assertTrue(any("原始视频文件名" in m for m in errors), errors)

        too_long = self.route()
        too_long["segments"][0]["anchors"][0]["scenery_note"] = "绿" * 121
        errors = self.errors(too_long)
        self.assertTrue(any(
            "anchors[0].scenery_note" in m and "120" in m for m in errors
        ), errors)

        blank = self.route()
        blank["segments"][0]["anchors"][0]["scenery_note"] = "   "
        errors = self.errors(blank)
        self.assertTrue(any(
            "anchors[0].scenery_note" in m and "非空文本" in m for m in errors
        ), errors)

    def _make_seg(self, seg_idx: int, road: dict | None, direction: str = "forward",
                  xy: list[float] | None = None, name_override: str | None = None) -> dict:
        t0 = seg_idx * 10.0
        t1 = t0 + 10.0
        if road is None:
            road_obj = None
            pt = xy or [0.0, 0.0]
        else:
            road_obj = {
                "osm_id": road["osm_id"],
                "part": road["part"],
                "segment_key": road["segment_key"],
                "road_name": name_override if name_override is not None else road["name"],
                "direction": direction,
            }
            pt = xy or [round(road["xy"][0][0], 1), round(road["xy"][0][1], 1)]
        return {
            "seg_idx": seg_idx,
            "t_start": t0,
            "t_end": t1,
            "road": road_obj,
            "quality": "day_clear",
            "night_degraded": False,
            "visible_buildings": [],
            "permanent_summary": "对称性测试路段。",
            "observations": [],
            "anchors": [{
                "t_sec": t0,
                "xy": pt,
                "label": f"锚点{seg_idx}",
                "certainty": "observed",
            }],
            "review_status": "unverified",
        }

    def _pick_roads(self, count: int) -> list[dict]:
        return list(self.catalog["roads_by_id"].values())[:count]

    def _write_and_validate(self, routes: list[dict], strict: bool = False):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for route in routes:
                common.write_json_lf(root / f"{route['video_id']}.json", route)
            errors, warnings = validate.validate_routes_dir(root, self.catalog)
            if strict:
                buf = io.StringIO()
                with redirect_stdout(buf):
                    code = validate.main(["--routes", str(root), "--strict-warnings"])
                return errors, warnings, code, buf.getvalue()
            return errors, warnings

    def test_paired_routes_symmetry_passes_with_dual_carriageway_tolerance(self):
        roads = self._pick_roads(7)
        common_roads = roads[:5]
        extra_a, extra_b = roads[5], roads[6]
        districts = sorted({r["district_id"] for r in roads})

        route_a = make_route(self.catalog, "vid-202612-demo-n2s-01")
        route_a["districts"] = list(districts)
        route_a["duration_sec"] = 80.0
        route_a["segments"] = [
            self._make_seg(i, r, "forward") for i, r in enumerate(common_roads)
        ] + [
            self._make_seg(5, extra_a, "forward"),
            self._make_seg(6, None, xy=[100.0, 100.0]),
        ]

        route_b = make_route(self.catalog, "vid-202612-demo-s2n-01")
        route_b["districts"] = list(reversed(districts))
        route_b["duration_sec"] = 80.0
        route_b["segments"] = [
            self._make_seg(0, extra_b, "reverse"),
        ] + [
            self._make_seg(i + 1, r, "reverse")
            for i, r in enumerate(reversed(common_roads))
        ] + [
            self._make_seg(6, None, xy=[100.0, 100.0]),
        ]

        errors, warnings, code, _ = self._write_and_validate(
            [route_a, route_b], strict=True)
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])
        self.assertEqual(code, 0)

    def test_paired_routes_detects_district_segment_and_null_mismatch(self):
        roads = self._pick_roads(8)
        base_roads = roads[:4]
        wrong_roads = roads[4:7]
        districts = sorted({r["district_id"] for r in base_roads})
        other_district = next(
            d for d in sorted(common.VALID_DISTRICTS) if d not in districts
        )

        # Case 1: Extra wrong roads + extra unrelated district on one side
        route_a = make_route(self.catalog, "vid-202612-bad-n2s-01")
        route_a["districts"] = list(districts)
        route_a["duration_sec"] = 80.0
        route_a["segments"] = [
            self._make_seg(i, r, "forward") for i, r in enumerate(base_roads)
        ]
        route_b = make_route(self.catalog, "vid-202612-bad-s2n-01")
        route_b["districts"] = list(districts) + [other_district]
        route_b["duration_sec"] = 80.0
        route_b["segments"] = [
            self._make_seg(i, r, "reverse")
            for i, r in enumerate(base_roads + wrong_roads)
        ]
        errors, warnings, code, out = self._write_and_validate(
            [route_a, route_b], strict=True)
        self.assertEqual(errors, [])
        self.assertTrue(any("片区不一致" in w and other_district in w for w in warnings), warnings)
        self.assertTrue(
            any("绑路集合不对称" in w and wrong_roads[0]["segment_key"] in w for w in warnings),
            warnings,
        )
        self.assertEqual(code, 1)
        self.assertIn("警告升级", out)

        # Case 2: Excessive road: null imbalance on one side
        null_a = make_route(self.catalog, "vid-202612-null-n2s-01")
        null_a["districts"] = list(districts)
        null_a["duration_sec"] = 80.0
        null_a["segments"] = [
            self._make_seg(i, r, "forward") for i, r in enumerate(base_roads)
        ]
        null_b = make_route(self.catalog, "vid-202612-null-s2n-01")
        null_b["districts"] = list(districts)
        null_b["duration_sec"] = 80.0
        null_b["segments"] = [
            self._make_seg(0, base_roads[0], "reverse"),
            self._make_seg(1, base_roads[1], "reverse"),
            self._make_seg(2, None, xy=[10.0, 10.0]),
            self._make_seg(3, None, xy=[20.0, 20.0]),
        ]
        errors, warnings, code, _ = self._write_and_validate(
            [null_a, null_b], strict=True)
        self.assertEqual(errors, [])
        self.assertTrue(any("未绑路(road: null)比例失衡" in w for w in warnings), warnings)
        self.assertEqual(code, 1)

    def test_single_file_rt_valid_out_and_back_and_closed_loop_pass(self):
        roads = self._pick_roads(4)
        # Standard out-and-back
        rt = make_route(self.catalog, "vid-202612-demo-rt-01")
        rt["districts"] = sorted({r["district_id"] for r in roads[:2]})
        rt["duration_sec"] = 60.0
        rt["segments"] = [
            self._make_seg(0, roads[0], "forward"),
            self._make_seg(1, roads[1], "forward"),
            self._make_seg(2, roads[1], "reverse"),
            self._make_seg(3, roads[0], "reverse"),
        ]
        errors, warnings, code, _ = self._write_and_validate([rt], strict=True)
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])
        self.assertEqual(code, 0)

        # Closed-loop parallel carriageway (same named road + same stem at start/end)
        loop = make_route(self.catalog, "vid-202612-loop-rt-01")
        loop["districts"] = sorted({r["district_id"] for r in roads[:3]})
        loop["duration_sec"] = 60.0
        loop["segments"] = [
            self._make_seg(0, roads[0], "reverse", xy=[0.0, 0.0]),
            self._make_seg(1, roads[1], "forward", xy=[10.0, -50.0], name_override="环湖路"),
            self._make_seg(2, roads[2], "forward", xy=[20.0, -50.0], name_override="环湖路"),
            self._make_seg(3, roads[0], "reverse", xy=[5.0, 2.0]),
        ]
        errors, warnings, code, _ = self._write_and_validate([loop], strict=True)
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])
        self.assertEqual(code, 0)

    def test_single_file_rt_missing_direction_or_disjoint_warns(self):
        roads = self._pick_roads(4)
        # Missing reverse direction (stationary is ignored)
        one_way = make_route(self.catalog, "vid-202612-oneway-rt-01")
        one_way["districts"] = sorted({r["district_id"] for r in roads[:2]})
        one_way["duration_sec"] = 60.0
        one_way["segments"] = [
            self._make_seg(0, roads[0], "forward"),
            self._make_seg(1, roads[1], "forward"),
            self._make_seg(2, roads[1], "stationary"),
        ]
        errors, warnings, code, _ = self._write_and_validate([one_way], strict=True)
        self.assertEqual(errors, [])
        self.assertTrue(any("缺少折返方向" in w and "reverse" in w for w in warnings), warnings)
        self.assertEqual(code, 1)

        # Disjoint forward/reverse bindings (different road names and far endpoints)
        disjoint = make_route(self.catalog, "vid-202612-disjoint-rt-01")
        disjoint["districts"] = sorted({r["district_id"] for r in roads[:2]})
        disjoint["duration_sec"] = 60.0
        disjoint["segments"] = [
            self._make_seg(0, roads[0], "forward", xy=[0.0, 0.0], name_override="甲路"),
            self._make_seg(1, roads[1], "reverse", xy=[400.0, 400.0], name_override="乙路"),
        ]
        errors, warnings, code, _ = self._write_and_validate([disjoint], strict=True)
        self.assertEqual(errors, [])
        self.assertTrue(any("去回程绑路覆盖脱节" in w for w in warnings), warnings)
        self.assertEqual(code, 1)

    def test_paired_routes_cross_version_and_multi_same_direction(self):
        roads = self._pick_roads(8)
        base_roads = roads[:4]
        wrong_roads = roads[4:7]
        districts = sorted({r["district_id"] for r in base_roads})

        # ① 跨版本对向配对（-n2s-01 vs -s2n-02）错绑必触发 WARN 且 strict 退出码为 1
        cross_a = make_route(self.catalog, "vid-202612-cross-n2s-01")
        cross_a["districts"] = list(districts)
        cross_a["duration_sec"] = 80.0
        cross_a["segments"] = [
            self._make_seg(i, r, "forward") for i, r in enumerate(base_roads)
        ]
        cross_b = make_route(self.catalog, "vid-202612-cross-s2n-02")
        cross_b["districts"] = list(districts)
        cross_b["duration_sec"] = 80.0
        cross_b["segments"] = [
            self._make_seg(i, r, "reverse")
            for i, r in enumerate(base_roads[:1] + wrong_roads)
        ]
        errors, warnings, code, _ = self._write_and_validate(
            [cross_a, cross_b], strict=True)
        self.assertEqual(errors, [])
        self.assertTrue(
            any(
                "vid-202612-cross-n2s-01" in w
                and "vid-202612-cross-s2n-02" in w
                and "绑路集合不对称" in w
                for w in warnings
            ),
            warnings,
        )
        self.assertEqual(code, 1)

        # ② 同前缀 3 文件（两个 n2s + 一个 s2n）：同 suffix 先配对，多出项也不静默丢弃
        tri_n1 = make_route(self.catalog, "vid-202612-tri-n2s-01")
        tri_n1["districts"] = list(districts)
        tri_n1["duration_sec"] = 80.0
        tri_n1["segments"] = [
            self._make_seg(i, r, "forward") for i, r in enumerate(base_roads)
        ]
        tri_s1 = make_route(self.catalog, "vid-202612-tri-s2n-01")
        tri_s1["districts"] = list(districts)
        tri_s1["duration_sec"] = 80.0
        tri_s1["segments"] = [
            self._make_seg(i, r, "reverse") for i, r in enumerate(reversed(base_roads))
        ]
        tri_n2 = make_route(self.catalog, "vid-202612-tri-n2s-02")
        tri_n2["districts"] = list(districts)
        tri_n2["duration_sec"] = 80.0
        tri_n2["segments"] = [
            self._make_seg(i, r, "forward") for i, r in enumerate(wrong_roads)
        ]
        errors, warnings, code, _ = self._write_and_validate(
            [tri_n1, tri_s1, tri_n2], strict=True)
        self.assertEqual(errors, [])
        self.assertFalse(any("vid-202612-tri-n2s-01" in w for w in warnings), warnings)
        self.assertTrue(
            any(
                "vid-202612-tri-n2s-02" in w
                and "vid-202612-tri-s2n-01" in w
                and "绑路集合不对称" in w
                for w in warnings
            ),
            warnings,
        )
        self.assertEqual(code, 1)

    def test_single_file_rt_length_imbalance_and_tiny_loop_warn(self):
        roads = self._pick_roads(10)
        # ③ forward 1 段 vs reverse 10 段（仅共 1 段，Jaccard=0.10）必须报警
        imbalanced = make_route(self.catalog, "vid-202612-imbal-rt-01")
        imbalanced["districts"] = sorted({r["district_id"] for r in roads})
        imbalanced["duration_sec"] = 120.0
        imbalanced["segments"] = [
            self._make_seg(0, roads[0], "forward", xy=[0.0, 0.0], name_override="去程路")
        ] + [
            self._make_seg(
                i + 1,
                road,
                "reverse",
                xy=[(i + 1) * 80.0, 0.0],
                name_override="回程路",
            )
            for i, road in enumerate(roads)
        ]
        errors, warnings, code, _ = self._write_and_validate([imbalanced], strict=True)
        self.assertEqual(errors, [])
        self.assertTrue(
            any("去回程绑路覆盖脱节" in w and "1/10=0.10" in w for w in warnings),
            warnings,
        )
        self.assertEqual(code, 1)

        # ④ 仅 2 段的误绑伪闭环（同名近点但每半程不足 2 个有向绑路段）不得豁免
        tiny_loop = make_route(self.catalog, "vid-202612-tiny-rt-01")
        tiny_loop["districts"] = sorted({r["district_id"] for r in roads[:2]})
        tiny_loop["duration_sec"] = 30.0
        tiny_loop["segments"] = [
            self._make_seg(0, roads[0], "forward", xy=[0.0, 0.0], name_override="同名路"),
            self._make_seg(1, roads[1], "reverse", xy=[5.0, 0.0], name_override="同名路"),
        ]
        errors, warnings, code, _ = self._write_and_validate([tiny_loop], strict=True)
        self.assertEqual(errors, [])
        self.assertTrue(
            any("去回程绑路覆盖脱节" in w and "0/2=0.00" in w for w in warnings),
            warnings,
        )
        self.assertEqual(code, 1)


class BuildTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = common.load_campus_catalog()
        cls.route = make_route(cls.catalog)

    def test_build_end_to_end(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            routes = root / "routes"
            routes.mkdir()
            common.write_json_lf(
                routes / f"{self.route['video_id']}.json", self.route)
            web = root / "web"
            web.mkdir()
            (web / "index.html").write_text("<!doctype html>", encoding="utf-8")
            (web / "assets").mkdir()
            (web / "assets/app.css").write_text("body{}", encoding="utf-8")
            out = root / "out"
            code = build.main([
                "--routes", str(routes), "--web-dir", str(web), "--out", str(out),
            ])
            self.assertEqual(code, 0)
            map_path = out / "data/campus_map.min.json"
            bundle_path = out / "data/routes.bundle.json"
            self.assertTrue(map_path.is_file())
            self.assertTrue(bundle_path.is_file())
            self.assertLess(map_path.stat().st_size, 1500 * 1024)
            self.assertEqual((out / "index.html").read_text(encoding="utf-8"),
                             "<!doctype html>")
            self.assertEqual((out / "assets/app.css").read_text(encoding="utf-8"),
                             "body{}")
            campus = common.load_json_strict(map_path)
            bundle = common.load_json_strict(bundle_path)
            self.assertEqual(set(campus), {
                "meta", "districts", "roads", "corridors", "buildings_geo",
                "buildings_index", "unmapped_buildings", "backdrop",
            })
            meta = campus["meta"]
            self.assertEqual(meta["generated_from"],
                             "base.json + extension.json + districts/*.csv")
            self.assertIn("OpenStreetMap", meta["copyright"])
            self.assertIn("East Asian Buildings", meta["copyright"])
            self.assertEqual(meta["counts"]["roads_logical"], 606)
            self.assertEqual(meta["counts"]["roads_segments"], 628)
            self.assertEqual(meta["counts"]["buildings_registered"], 372)
            self.assertEqual(len(campus["districts"]), 10)
            for district in campus["districts"]:
                self.assertEqual(len(district["bbox"]), 4)
                self.assertLessEqual(district["bbox"][0], district["bbox"][2])
                self.assertLessEqual(district["bbox"][1], district["bbox"][3])
            self.assertEqual(len(campus["roads"]), 628)
            self.assertTrue(campus["roads"])
            self.assertTrue(all(
                "todo" in road and "scope" in road
                and "width_m" in road and "road_tier" in road
                for road in campus["roads"]))
            self.assertEqual(
                {road["road_tier"] for road in campus["roads"]},
                {"primary", "secondary", "foot"})
            self.assertEqual(
                {road["scope"] for road in campus["roads"]},
                {"primary", "context_extension"})
            self.assertEqual(len(campus["buildings_geo"]), 291)
            self.assertEqual(len(campus["buildings_index"]), 372)
            first_building_id = next(iter(self.catalog["buildings_index"]))
            self.assertEqual(
                campus["buildings_index"][first_building_id]["next_step"],
                self.catalog["buildings_index"][first_building_id]["next_step"])
            self.assertEqual(len(campus["unmapped_buildings"]["all"]), 128)
            self.assertEqual(
                sum(len(ids) for ids in campus["unmapped_buildings"]["by_district"].values()),
                128)
            self.assertEqual(len(campus["backdrop"]["boundary"]), 3)
            self.assertEqual(len(campus["backdrop"]["water"]), 10)
            self.assertEqual(len(campus["backdrop"]["sport"]), 85)
            self.assertEqual(len(campus["backdrop"]["plazas"]), 5)
            self.assertEqual(len(campus["backdrop"]["extension"]), 13)
            self.assertTrue(any(poly["holes"] for poly in campus["buildings_geo"]))
            self.assertTrue(all(
                coord == round(coord, 1)
                for road in campus["roads"] for point in road["xy"] for coord in point))
            self.assertEqual(bundle["schema_version"], 1)
            self.assertEqual(bundle["route_count"], 1)
            stats = bundle["stats"]
            self.assertEqual(stats["roads_total"], 606)
            self.assertEqual(stats["roads_total_m"], 56890.6)
            self.assertEqual(stats["roads_day_clear"], 1)
            self.assertEqual(stats["roads_needs_reshoot"], 0)
            self.assertEqual(stats["roads_uncovered"], 605)
            self.assertEqual(stats["buildings_total"], 372)
            self.assertEqual(stats["buildings_day_clear"], 1)
            self.assertEqual(stats["buildings_needs_reshoot"], 0)
            self.assertEqual(stats["priority_gap_roads"], 605)
            self.assertEqual(len(bundle["road_coverage"]), 606)
            self.assertEqual(len(bundle["building_coverage"]), 372)
            road = self.route["segments"][0]["road"]
            coverage = bundle["road_coverage"][str(road["osm_id"])]
            self.assertEqual(coverage["status"], "day_clear")
            self.assertEqual(coverage["best_rating"], "good")
            self.assertEqual(coverage["by_time"]["day"]["best_rating"], "good")
            self.assertEqual(coverage["by_time"]["night"]["best_rating"], "uncovered")
            self.assertEqual(coverage["segment_keys"], [road["segment_key"]])
            self.assertEqual(coverage["directions"], ["forward"])
            self.assertEqual(coverage["route_refs"][0]["quality"], "day_clear")
            self.assertEqual(coverage["route_refs"][0]["time_of_day"], "day")
            self.assertEqual(coverage["route_refs"][0]["rating"], "good")
            self.assertEqual(
                coverage["route_refs"][0]["segment_key"], road["segment_key"])
            self.assertIn(road["segment_key"], bundle["road_spans"])
            self.assertEqual(stats["by_time"]["day"]["roads_covered"], 1)
            self.assertEqual(stats["by_time"]["day"]["primary_roads_total"], 208)
            self.assertEqual(stats["by_time"]["night"]["roads_covered"], 0)
            building_id = self.route["segments"][0]["visible_buildings"][0]["building_id"]
            building = bundle["building_coverage"][building_id]
            self.assertEqual(building["best_quality"], "day_clear")
            self.assertEqual(building["best_rating"], "good")
            self.assertEqual(building["by_time"]["day"]["best_rating"], "good")
            self.assertEqual(building["by_time"]["night"]["best_rating"], "uncovered")
            self.assertEqual(building["route_refs"][0]["t_start"], 0.0)

    def test_empty_routes_and_missing_web_do_not_crash(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            routes = root / "empty-routes"
            routes.mkdir()
            out = root / "out"
            code = build.main([
                "--routes", str(routes),
                "--web-dir", str(root / "missing-web"),
                "--out", str(out),
            ])
            self.assertEqual(code, 0)
            bundle = common.load_json_strict(out / "data/routes.bundle.json")
            self.assertEqual(bundle["route_count"], 0)
            self.assertEqual(bundle["routes"], [])
            self.assertEqual(bundle["stats"]["roads_uncovered"], 606)
            self.assertEqual(bundle["stats"]["buildings_day_clear"], 0)

    def test_build_aborts_on_bad_route(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            routes = root / "routes"
            routes.mkdir()
            route = copy.deepcopy(self.route)
            route["gps_anchor_note"] = "D:\\example\\OneDrive\\media\\x.mp4"
            common.write_json_lf(
                routes / f"{route['video_id']}.json", route)
            out = root / "out"
            code = build.main([
                "--routes", str(routes), "--web-dir", str(root / "web"),
                "--out", str(out),
            ])
            self.assertEqual(code, 1)
            self.assertFalse((out / "data/routes.bundle.json").exists())

    def test_local_handler_mime_directory_and_path_safety(self):
        class QuietHandler(build._LocalHandler):
            def log_message(self, fmt, *args):
                pass

        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            root = base / "site"
            outside = base / "outside"
            (root / "data").mkdir(parents=True)
            outside.mkdir()
            common.write_text_lf(root / "index.html", "<!doctype html>ok")
            common.write_text_lf(root / "app.js", "export const ok = 1;\n")
            common.write_text_lf(root / "app.mjs", "export const m = 1;\n")
            common.write_text_lf(root / "data/routes.json", "{}\n")
            common.write_text_lf(root / "sym.js", "export const s = 1;\n")
            common.write_text_lf(root / "junc.txt", "safe")
            secret = outside / "secret.txt"
            common.write_text_lf(secret, "TOP_SECRET")

            real_symlink_created = False
            real_link = root / "real_link.txt"
            try:
                os.symlink(secret, real_link)
                real_symlink_created = True
            except (OSError, NotImplementedError):
                pass

            handler = functools.partial(QuietHandler, directory=str(root.resolve()))
            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                def request(url_path: str):
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    try:
                        conn.request("GET", url_path)
                        resp = conn.getresponse()
                        body = resp.read().decode("utf-8", errors="replace")
                        return resp.status, resp.getheader("Content-Type", ""), body
                    finally:
                        conn.close()

                status, ctype, body = request("/")
                self.assertEqual(status, 200)
                self.assertIn("text/html", ctype)
                self.assertEqual(body, "<!doctype html>ok")

                status, ctype, body = request("/app.js")
                self.assertEqual(status, 200)
                self.assertIn("text/javascript", ctype)
                self.assertEqual(body, "export const ok = 1;\n")

                status, ctype, _ = request("/app.mjs")
                self.assertEqual(status, 200)
                self.assertIn("text/javascript", ctype)

                status, ctype, _ = request("/data/routes.json")
                self.assertEqual(status, 200)
                self.assertIn("application/json", ctype)

                for dir_url in ("/data/", "/data"):
                    status, _, body = request(dir_url)
                    self.assertEqual(status, 404, dir_url)
                    self.assertNotIn("routes.json", body)

                for escape_url in ("/../outside/secret.txt",
                                   "/..%2foutside%2fsecret.txt",
                                   "/..%5coutside%5csecret.txt"):
                    status, _, body = request(escape_url)
                    self.assertEqual(status, 404, escape_url)
                    self.assertNotIn("TOP_SECRET", body)

                with mock.patch.object(
                        QuietHandler, "translate_path", return_value=str(secret)):
                    status, _, body = request("/escaped.txt")
                    self.assertEqual(status, 404)
                    self.assertNotIn("TOP_SECRET", body)

                orig_is_symlink = Path.is_symlink
                with mock.patch.object(
                        Path, "is_symlink", autospec=True,
                        side_effect=lambda p: p.name == "sym.js" or orig_is_symlink(p)):
                    status, _, _ = request("/sym.js")
                    self.assertEqual(status, 404)

                orig_resolve = Path.resolve
                secret_resolved = orig_resolve(secret)
                with mock.patch.object(
                        Path, "resolve", autospec=True,
                        side_effect=lambda p, *a, **kw: (
                            secret_resolved if p.name == "junc.txt"
                            else orig_resolve(p, *a, **kw))):
                    status, _, body = request("/junc.txt")
                    self.assertEqual(status, 404)
                    self.assertNotIn("TOP_SECRET", body)

                if real_symlink_created:
                    status, _, body = request("/real_link.txt")
                    self.assertEqual(status, 404)
                    self.assertNotIn("TOP_SECRET", body)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_road_spans_projection_splitting_and_best_rating(self):
        road = next(
            r for r in self.catalog["roads_by_id"].values()
            if r["length_m"] >= 250.0
        )
        cum, total_len = build._polyline_arcs(road["xy"])

        def point_at(u: float) -> list[float]:
            target_s = u * total_len
            for idx, ((ax, ay), (bx, by)) in enumerate(zip(road["xy"], road["xy"][1:])):
                s0, s1 = cum[idx], cum[idx + 1]
                if target_s <= s1 or idx == len(cum) - 2:
                    f = 0.0 if s1 <= s0 else (target_s - s0) / (s1 - s0)
                    f = max(0.0, min(1.0, f))
                    return [round(ax + f * (bx - ax), 2), round(ay + f * (by - ay), 2)]
            return [round(road["xy"][-1][0], 2), round(road["xy"][-1][1], 2)]

        # 1. Single anchor expands by ±pad
        single_route = make_route(self.catalog, "vid-202612-span-single")
        seg_single = single_route["segments"][0]
        seg_single["road"] = {
            "osm_id": road["osm_id"],
            "part": road["part"],
            "segment_key": road["segment_key"],
            "road_name": road["name"],
            "direction": "stationary",
        }
        seg_single["anchors"] = [{
            "t_sec": 10.0,
            "xy": point_at(0.5),
            "label": "道路中点环拍",
            "certainty": "observed",
            "rating": "good",
        }]
        pad = min(0.15, max(0.04, 15.0 / max(total_len, 1.0)))
        single_bundle = build.build_routes_bundle([single_route], self.catalog)
        single_spans = single_bundle["road_spans"][road["segment_key"]]["day"]
        self.assertEqual(len(single_spans), 1)
        self.assertAlmostEqual(single_spans[0]["u0"], round(0.5 - pad, 4), places=3)
        self.assertAlmostEqual(single_spans[0]["u1"], round(0.5 + pad, 4), places=3)
        self.assertEqual(single_spans[0]["rating"], "good")
        self.assertEqual(
            single_bundle["road_spans"][road["segment_key"]]["night"], [])

        # 2. Multi-anchor distinct ratings + end-snapping + overlap best rating + merge
        route_a = copy.deepcopy(single_route)
        route_a["video_id"] = "vid-202612-span-a"
        route_a["segments"][0]["road"]["direction"] = "forward"
        route_a["segments"][0]["anchors"] = [
            {
                "t_sec": 0.0,
                "xy": point_at(0.01),
                "label": "起点近端",
                "certainty": "observed",
                "rating": "good",
            },
            {
                "t_sec": 30.0,
                "xy": point_at(0.50),
                "label": "中段树荫",
                "certainty": "observed",
                "rating": "poor",
            },
            {
                "t_sec": 60.0,
                "xy": point_at(0.99),
                "label": "终点近端",
                "certainty": "observed",
                "rating": "poor",
            },
        ]

        route_b = copy.deepcopy(single_route)
        route_b["video_id"] = "vid-202612-span-b"
        route_b["segments"][0]["road"]["direction"] = "forward"
        route_b["segments"][0]["rating"] = "excellent"
        route_b["segments"][0]["anchors"] = [
            {
                "t_sec": 12.0,
                "xy": point_at(0.25),
                "label": "精拍段起",
                "certainty": "observed",
                "rating": "excellent",
            },
            {
                "t_sec": 42.0,
                "xy": point_at(0.75),
                "label": "精拍段止",
                "certainty": "observed",
                "rating": "excellent",
            },
        ]

        merged_bundle = build.build_routes_bundle([route_a, route_b], self.catalog)
        day_spans = merged_bundle["road_spans"][road["segment_key"]]["day"]
        self.assertEqual(len(day_spans), 3, day_spans)
        self.assertEqual(day_spans[0]["u0"], 0.0)
        self.assertAlmostEqual(day_spans[0]["u1"], 0.25, places=2)
        self.assertEqual(day_spans[0]["rating"], "good")
        self.assertEqual(day_spans[0]["video_id"], "vid-202612-span-a")

        self.assertAlmostEqual(day_spans[1]["u0"], 0.25, places=2)
        self.assertAlmostEqual(day_spans[1]["u1"], 0.75, places=2)
        self.assertEqual(day_spans[1]["rating"], "excellent")
        self.assertEqual(day_spans[1]["video_id"], "vid-202612-span-b")
        self.assertEqual(day_spans[1]["t_start"], 12.0)
        self.assertEqual(day_spans[1]["t_end"], 42.0)

        self.assertAlmostEqual(day_spans[2]["u0"], 0.75, places=2)
        self.assertEqual(day_spans[2]["u1"], 1.0)
        self.assertEqual(day_spans[2]["rating"], "poor")
        self.assertEqual(day_spans[2]["video_id"], "vid-202612-span-a")

    def test_local_handler_media_whitelist_and_http_range(self):
        class QuietHandler(build._LocalHandler):
            def log_message(self, fmt, *args):
                pass

        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            site = base / "site"
            local = base / "local"
            site.mkdir()
            (local / "videos").mkdir(parents=True)
            (local / "thumbs").mkdir(parents=True)
            (local / "contact_sheets").mkdir(parents=True)
            common.write_text_lf(site / "index.html", "<!doctype html>ok")

            sample_bytes = b"0123456789ABCDEFGHIJKLMNOPQRSTUV"
            (local / "videos/clip.mp4").write_bytes(sample_bytes)
            (local / "thumbs/t_0000.jpg").write_bytes(b"\xff\xd8\xff\xe0THUMB")
            (local / "contact_sheets/sheet_01.jpg").write_bytes(b"SHEET_NOT_ALLOWED")
            (local / "unregistered.mp4").write_bytes(b"UNREGISTERED_SECRET")
            common.write_json_lf(local / "manifest.local.json", {
                "schema_version": 1,
                "local_root_hint": "D:/private/OneDrive/secret_hint",
                "videos": {
                    "vid-202612-ts-eastfield-01": {
                        "media_relpath": "videos/clip.mp4",
                        "thumbs_dir": "thumbs",
                        "thumb_interval_sec": 2.0,
                        "thumb_files": [
                            {"t_sec": 0.0, "relpath": "thumbs/t_0000.jpg"},
                        ],
                        "contact_sheets": ["contact_sheets/sheet_01.jpg"],
                        "duration_sec": 12.0,
                    },
                },
            })

            def fetch(port: int, path: str, headers: dict | None = None,
                      method: str = "GET"):
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    conn.request(method, path, headers=headers or {})
                    resp = conn.getresponse()
                    raw = resp.read()
                    hdrs = {k.lower(): v for k, v in resp.getheaders()}
                    return resp.status, hdrs, raw
                finally:
                    conn.close()

            # Case 1: Without --local-dir -> /__local__/manifest.json returns 404
            no_local_handler = functools.partial(
                QuietHandler, directory=str(site.resolve()))
            server_no_local = http.server.ThreadingHTTPServer(
                ("127.0.0.1", 0), no_local_handler)
            thread_no_local = threading.Thread(
                target=server_no_local.serve_forever, daemon=True)
            thread_no_local.start()
            try:
                status, _, _ = fetch(
                    server_no_local.server_address[1], "/__local__/manifest.json")
                self.assertEqual(status, 404)
            finally:
                server_no_local.shutdown()
                server_no_local.server_close()
                thread_no_local.join(timeout=5)

            # Case 2: With --local-dir -> whitelist + HTTP 200 / 206 / 416
            with_local_handler = functools.partial(
                QuietHandler, directory=str(site.resolve()), local_dir=local)
            server = http.server.ThreadingHTTPServer(
                ("127.0.0.1", 0), with_local_handler)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                status, hdrs, raw = fetch(port, "/__local__/manifest.json")
                self.assertEqual(status, 200)
                self.assertIn("application/json", hdrs.get("content-type", ""))
                self.assertEqual(hdrs.get("cache-control"), "no-store")
                text = raw.decode("utf-8")
                self.assertNotIn("local_root_hint", text)
                self.assertNotIn("OneDrive", text)
                self.assertNotIn("contact_sheets", text)
                parsed = json.loads(text)
                self.assertEqual(parsed["schema_version"], 1)
                self.assertEqual(
                    parsed["videos"]["vid-202612-ts-eastfield-01"]["media_relpath"],
                    "videos/clip.mp4",
                )

                # Unregistered & non-whitelisted files return 404
                for blocked in (
                    "/__local__/media/unregistered.mp4",
                    "/__local__/media/contact_sheets/sheet_01.jpg",
                    "/__local__/manifest.local.json",
                    "/__local__/media/../manifest.local.json",
                    "/__local__/media/videos%5cclip.mp4",
                ):
                    status, _, body = fetch(port, blocked)
                    self.assertEqual(status, 404, blocked)
                    self.assertNotIn(b"UNREGISTERED_SECRET", body)
                    self.assertNotIn(b"SHEET_NOT_ALLOWED", body)

                # Full GET without Range -> 200 + Accept-Ranges: bytes
                status, hdrs, raw = fetch(port, "/__local__/media/videos/clip.mp4")
                self.assertEqual(status, 200)
                self.assertEqual(hdrs.get("content-type"), "video/mp4")
                self.assertEqual(hdrs.get("accept-ranges"), "bytes")
                self.assertEqual(hdrs.get("content-length"), "32")
                self.assertEqual(raw, sample_bytes)

                # Valid Range: bytes=0-9 -> 206 + exact 10 bytes
                status, hdrs, raw = fetch(
                    port, "/__local__/media/videos/clip.mp4",
                    headers={"Range": "bytes=0-9"},
                )
                self.assertEqual(status, 206)
                self.assertEqual(hdrs.get("accept-ranges"), "bytes")
                self.assertEqual(hdrs.get("content-range"), "bytes 0-9/32")
                self.assertEqual(hdrs.get("content-length"), "10")
                self.assertEqual(raw, b"0123456789")

                # Open-ended and suffix Range -> 206
                status, hdrs, raw = fetch(
                    port, "/__local__/media/videos/clip.mp4",
                    headers={"Range": "bytes=26-"},
                )
                self.assertEqual(status, 206)
                self.assertEqual(hdrs.get("content-range"), "bytes 26-31/32")
                self.assertEqual(raw, b"QRSTUV")

                status, hdrs, raw = fetch(
                    port, "/__local__/media/videos/clip.mp4",
                    headers={"Range": "bytes=-6"},
                )
                self.assertEqual(status, 206)
                self.assertEqual(hdrs.get("content-range"), "bytes 26-31/32")
                self.assertEqual(raw, b"QRSTUV")

                # Out-of-bounds / invalid Range -> 416 Range Not Satisfiable
                for bad_range in ("bytes=32-40", "bytes=100-", "bytes=20-10", "bytes=-0"):
                    status, hdrs, _ = fetch(
                        port, "/__local__/media/videos/clip.mp4",
                        headers={"Range": bad_range},
                    )
                    self.assertEqual(status, 416, bad_range)
                    self.assertEqual(hdrs.get("content-range"), "bytes */32", bad_range)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_baseline_routes_whitelist_traversal_and_range(self):
        class QuietHandler(build._LocalHandler):
            def log_message(self, fmt, *args):
                pass

        def make_pack(pack_dir: Path, baseline_id: str, with_gaps: bool = True):
            (pack_dir / "frames_real").mkdir(parents=True)
            (pack_dir / "frames_render").mkdir(parents=True)
            (pack_dir / "frames_real/t_000.jpg").write_bytes(b"\xff\xd8\xff\xe0REAL")
            (pack_dir / "frames_render/t_000.webp").write_bytes(b"RIFF\x00\x00\x00\x00WEBP")
            (pack_dir / "frames_real/unlisted.jpg").write_bytes(b"UNLISTED_IMAGE")
            (pack_dir / "note.txt").write_bytes(b"DISALLOWED_EXT")
            (pack_dir / "script.py").write_bytes(b"print('nope')")
            mp4_bytes = b"0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
            (pack_dir / "compare.mp4").write_bytes(mp4_bytes)
            manifest = {
                "schema_version": 1,
                "baseline_id": baseline_id,
                "video_id": "vid-202612-zj-heishan-01",
                "title": f"对照包 {baseline_id}",
                "t_start": 0,
                "t_end": 1,
                "fps": 1,
                "local_root_hint": "D:/private/never_leak",
                "camera_model": {"focal_mm": 26.0, "sensor_width_mm": 36.0, "height_m": 1.3},
                "video_compare_relpath": "compare.mp4",
                "gaps_relpath": "gaps.json" if with_gaps else None,
                "frames": [{
                    "t_sec": 0,
                    "real_relpath": "frames_real/t_000.jpg",
                    "render_relpath": "frames_render/t_000.webp",
                    "xy": [755.0, -477.4],
                    "z": 12.34,
                    "yaw_deg": 180.0,
                    "pitch_deg": -2.0,
                    "pose_source": "hybrid",
                    "pose_confidence": "high",
                    "label": "东区起点",
                }],
            }
            common.write_json_lf(pack_dir / "baseline_manifest.json", manifest)
            if with_gaps:
                common.write_json_lf(pack_dir / "gaps.json", {
                    "schema_version": 1,
                    "baseline_id": baseline_id,
                    "summary": "测试差异清单",
                    "modules": [],
                    "by_second": {},
                })
            return mp4_bytes

        def fetch(port: int, path: str, headers: dict | None = None,
                  method: str = "GET"):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                conn.request(method, path, headers=headers or {})
                resp = conn.getresponse()
                raw = resp.read()
                hdrs = {k.lower(): v for k, v in resp.getheaders()}
                return resp.status, hdrs, raw
            finally:
                conn.close()

        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            site = base / "site"
            site.mkdir()
            common.write_text_lf(site / "index.html", "<!doctype html>ok")
            outside = base / "outside"
            outside.mkdir()
            secret = outside / "secret.json"
            common.write_text_lf(secret, '{"secret":"TOP_SECRET"}')

            # Case 1: without --baseline-dir -> status.json returns 200 enabled=false (no 404)
            s_none = http.server.ThreadingHTTPServer(
                ("127.0.0.1", 0),
                functools.partial(QuietHandler, directory=str(site.resolve())),
            )
            t_none = threading.Thread(target=s_none.serve_forever, daemon=True)
            t_none.start()
            try:
                port = s_none.server_address[1]
                st, hdrs, raw = fetch(port, "/_local/baseline/status.json")
                self.assertEqual(st, 200)
                self.assertIn("application/json", hdrs.get("content-type", ""))
                self.assertEqual(
                    json.loads(raw.decode("utf-8")),
                    {"schema_version": 1, "enabled": False, "packs": []},
                )
                st, _, _ = fetch(port, "/_local/baseline/east/baseline_manifest.json")
                self.assertEqual(st, 404)
            finally:
                s_none.shutdown()
                s_none.server_close()
                t_none.join(timeout=5)

            # Case 2: single pack dir -> status, sanitized manifest, whitelist, Range 206, traversal
            single = base / "single_pack"
            mp4_bytes = make_pack(single, "east-approach-0-45s", with_gaps=True)
            total = len(mp4_bytes)
            symlink_created = False
            try:
                os.symlink(secret, single / "link.json")
                symlink_created = True
            except (OSError, NotImplementedError):
                pass

            s_one = http.server.ThreadingHTTPServer(
                ("127.0.0.1", 0),
                functools.partial(
                    QuietHandler, directory=str(site.resolve()), baseline_dir=single),
            )
            t_one = threading.Thread(target=s_one.serve_forever, daemon=True)
            t_one.start()
            try:
                port = s_one.server_address[1]
                st, hdrs, raw = fetch(port, "/_local/baseline/status.json")
                self.assertEqual(st, 200)
                text = raw.decode("utf-8")
                self.assertNotIn("single_pack", text)
                self.assertNotIn("never_leak", text)
                status_obj = json.loads(text)
                self.assertTrue(status_obj["enabled"])
                self.assertEqual(len(status_obj["packs"]), 1)
                self.assertTrue(status_obj["packs"][0]["has_video"])
                self.assertTrue(status_obj["packs"][0]["has_gaps"])

                st, hdrs, raw = fetch(
                    port, "/_local/baseline/east-approach-0-45s/baseline_manifest.json")
                self.assertEqual(st, 200)
                self.assertEqual(hdrs.get("cache-control"), "no-store")
                m_text = raw.decode("utf-8")
                self.assertNotIn("local_root_hint", m_text)
                self.assertNotIn("never_leak", m_text)

                st, hdrs, raw = fetch(
                    port, "/_local/baseline/east-approach-0-45s/frames_real/t_000.jpg")
                self.assertEqual(st, 200)
                self.assertEqual(hdrs.get("content-type"), "image/jpeg")
                self.assertTrue(raw.startswith(b"\xff\xd8"))

                st, hdrs, raw = fetch(
                    port, "/_local/baseline/east-approach-0-45s/frames_render/t_000.webp")
                self.assertEqual(st, 200)
                self.assertEqual(hdrs.get("content-type"), "image/webp")

                st, hdrs, raw = fetch(
                    port, "/_local/baseline/east-approach-0-45s/gaps.json")
                self.assertEqual(st, 200)
                self.assertIn("application/json", hdrs.get("content-type", ""))

                st, hdrs, raw = fetch(
                    port, "/_local/baseline/east-approach-0-45s/compare.mp4",
                    headers={"Range": "bytes=0-9"},
                )
                self.assertEqual(st, 206)
                self.assertEqual(hdrs.get("content-type"), "video/mp4")
                self.assertEqual(hdrs.get("accept-ranges"), "bytes")
                self.assertEqual(hdrs.get("content-range"), f"bytes 0-9/{total}")
                self.assertEqual(hdrs.get("content-length"), "10")
                self.assertEqual(raw, mp4_bytes[:10])

                st, hdrs, raw = fetch(
                    port, "/_local/baseline/east-approach-0-45s/compare.mp4",
                    headers={"Range": "bytes=-6"},
                )
                self.assertEqual(st, 206)
                self.assertEqual(raw, mp4_bytes[-6:])

                st, hdrs, raw = fetch(
                    port, "/_local/baseline/east-approach-0-45s/compare.mp4",
                    headers={"Range": "bytes=0-3"},
                    method="HEAD",
                )
                self.assertEqual(st, 206)
                self.assertEqual(hdrs.get("content-length"), "4")
                self.assertEqual(raw, b"")

                st, hdrs, _ = fetch(
                    port, "/_local/baseline/east-approach-0-45s/compare.mp4",
                    headers={"Range": f"bytes={total}-"},
                )
                self.assertEqual(st, 416)

                blocked_urls = [
                    "/_local/baseline/east-approach-0-45s/note.txt",
                    "/_local/baseline/east-approach-0-45s/script.py",
                    "/_local/baseline/east-approach-0-45s/frames_real/unlisted.jpg",
                    "/_local/baseline/east-approach-0-45s/../outside/secret.json",
                    "/_local/baseline/east-approach-0-45s/..%2foutside%2fsecret.json",
                    "/_local/baseline/east-approach-0-45s/frames_real%5ct_000.jpg",
                    "/_local/baseline/../status.json",
                    "/_local/baseline/unknown-pack/baseline_manifest.json",
                ]
                if symlink_created:
                    blocked_urls.append("/_local/baseline/east-approach-0-45s/link.json")
                for bad in blocked_urls:
                    st, _, body = fetch(port, bad)
                    self.assertEqual(st, 404, bad)
                    self.assertNotIn(b"TOP_SECRET", body)
                    self.assertNotIn(b"DISALLOWED_EXT", body)
                    self.assertNotIn(b"UNLISTED_IMAGE", body)
            finally:
                s_one.shutdown()
                s_one.server_close()
                t_one.join(timeout=5)

            # Case 3: parent dir with multiple packs
            multi = base / "multi_packs"
            make_pack(multi / "alpha", "pack-alpha", with_gaps=True)
            make_pack(multi / "beta", "pack-beta", with_gaps=False)
            s_multi = http.server.ThreadingHTTPServer(
                ("127.0.0.1", 0),
                functools.partial(
                    QuietHandler, directory=str(site.resolve()), baseline_dir=multi),
            )
            t_multi = threading.Thread(target=s_multi.serve_forever, daemon=True)
            t_multi.start()
            try:
                port = s_multi.server_address[1]
                st, _, raw = fetch(port, "/_local/baseline/status.json")
                self.assertEqual(st, 200)
                packs = json.loads(raw.decode("utf-8"))["packs"]
                self.assertEqual([p["baseline_id"] for p in packs], ["pack-alpha", "pack-beta"])
                self.assertTrue(packs[0]["has_gaps"])
                self.assertFalse(packs[1]["has_gaps"])
                st, _, _ = fetch(port, "/_local/baseline/pack-beta/frames_real/t_000.jpg")
                self.assertEqual(st, 200)
            finally:
                s_multi.shutdown()
                s_multi.server_close()
                t_multi.join(timeout=5)

    def test_multiple_baseline_dirs_keep_first_id_and_build_without_media(self):
        def make_pack(directory: Path, pack_id: str, title: str) -> Path:
            directory.mkdir(parents=True)
            common.write_json_lf(directory / "baseline_manifest.json", {
                "schema_version": 1,
                "baseline_id": pack_id,
                "title": title,
                "frames": [{"t_sec": 0, "real_relpath": "frame.jpg"}],
            })
            (directory / "frame.jpg").write_bytes(b"fixture only")
            return directory

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            first = make_pack(root / "z-final", "final", "先展示成品")
            parent = root / "a-packs"
            make_pack(parent / "a-duplicate", "final", "重复 ID")
            make_pack(parent / "b-before", "before", "改造前")
            make_pack(parent / "group" / "nested", "other", "两层子目录")
            make_pack(parent / "group" / "container" / "deep", "too-deep", "超过两层")
            for skipped in (".git", "__pycache__", "pose_venv"):
                make_pack(parent / skipped / "pack", "ignored", "跳过目录")
            make_pack(parent / "invalid", "bad/id", "无效 ID")

            dirs = [first, str(parent)]
            packs = build.discover_baseline_packs(dirs)
            self.assertEqual(list(packs), ["final", "before", "other"])
            self.assertEqual(packs["final"]["summary"]["title"], "先展示成品")
            self.assertEqual(list(build.discover_baseline_packs(str(first))), ["final"])

            out = root / "out"
            stdout = io.StringIO()
            with mock.patch.object(build, "_LocalHTTPServer") as server, redirect_stdout(stdout):
                self.assertEqual(build.main([
                    "--out", str(out), "--serve", "4387",
                    "--baseline-dir", str(first), "--baseline-dir", str(parent),
                ]), 0)
            handler = server.call_args.args[1]
            self.assertEqual(handler.keywords["baseline_dir"], [str(first), str(parent)])
            self.assertIn("  1. 先展示成品\n  2. 改造前\n  3. 两层子目录\n", stdout.getvalue())
            self.assertTrue((out / "index.html").is_file())
            self.assertFalse(list(out.rglob("*.jpg")))
            self.assertFalse(list(out.rglob("baseline_manifest.json")))

    def test_local_http_server_refuses_an_occupied_port(self):
        if os.name == "nt":
            self.assertFalse(build._LocalHTTPServer.allow_reuse_address)
        with build._LocalHTTPServer(("127.0.0.1", 0), build._LocalHandler) as first:
            if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                self.assertTrue(first.socket.getsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE))
            port = first.server_address[1]
            stderr = io.StringIO()
            with redirect_stderr(stderr):
                self.assertEqual(build._serve(common.REPO_ROOT, port), 1)
            self.assertIn(f"端口 {port} 已被占用", stderr.getvalue())
            self.assertIn("关闭旧预览窗口，或改用其他端口", stderr.getvalue())

    def test_build_site_never_copies_media_or_local_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "out"
            code = build.main([
                "--routes", str(common.REPO_ROOT / "docs/progress/fieldwork/routes"),
                "--web-dir", str(common.REPO_ROOT / "tools/fieldwork/web"),
                "--out", str(out),
            ])
            self.assertEqual(code, 0)
            media_exts = {".jpg", ".jpeg", ".png", ".webp", ".mp4", ".mov", ".webm"}
            for path in out.rglob("*"):
                if not path.is_file():
                    continue
                self.assertNotIn(path.suffix.lower(), media_exts, str(path))
                if path.suffix.lower() in {".html", ".js", ".css", ".json"}:
                    text = path.read_text(encoding="utf-8")
                    self.assertIsNone(
                        re.search(r"[A-Za-z]:[/\\]{1,2}", text),
                        f"发现盘符路径：{path}",
                    )

    def test_backdrop_context_roads_include_piaoxiang_connectors(self):
        campus = build.build_campus_map(self.catalog)
        self.assertEqual(campus["meta"]["counts"]["roads_logical"], 606)
        self.assertEqual(campus["meta"]["counts"]["roads_segments"], 628)
        self.assertEqual(campus["meta"]["counts"]["buildings_registered"], 372)
        self.assertEqual(len(campus["roads"]), 628)
        official_ids = {road["osm_id"] for road in campus["roads"]}
        context_roads = campus["backdrop"]["context_roads"]
        self.assertTrue(context_roads)
        context_ids = {road["osm_id"] for road in context_roads}
        self.assertIn(852603753, context_ids)
        self.assertIn(865860600, context_ids)
        self.assertEqual(context_ids & official_ids, set())
        excluded = {"motorway", "motorway_link", "trunk", "trunk_link"}
        for road in context_roads:
            self.assertEqual(
                set(road), {"osm_id", "part", "name", "highway", "xy"})
            self.assertNotIn(road["highway"], excluded)
            self.assertTrue(all(
                coord == round(coord, 1) for pt in road["xy"] for coord in pt))


class RoadPassTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = common.load_campus_catalog()
        road = next(iter(cls.catalog["roads_by_id"].values()))
        cls.key = road["segment_key"]
        cls.osm_id = str(road["osm_id"])
        # 使用直线固定里程，明确区分投影位置与视频时间。
        cls.catalog["roads_by_key"][cls.key] = {**road, "xy": [[0, 0], [100, 0]]}

    def route(self, name="a", directions=("forward",)):
        route = make_route(self.catalog, f"vid-202612-test-{name}")
        template = route["segments"].pop()
        for idx, direction in enumerate(directions):
            seg = copy.deepcopy(template)
            start = 40 * idx
            seg.update(seg_idx=idx, t_start=start, t_end=start + 40, observations=[])
            seg["road"]["direction"] = direction
            xs = [100, 0] if direction == "reverse" else [0, 100]
            seg["anchors"] = [
                {"t_sec": start + i * 40, "xy": [x, 0], "label": f"{x} 米",
                 "certainty": "observed"}
                for i, x in enumerate(xs)
            ]
            route["segments"].append(seg)
        return route

    def passes(self, *routes):
        return build.build_routes_bundle(list(routes), self.catalog)["road_passes"][self.key]

    def test_round_trip_keeps_two_opposite_passes(self):
        route = self.route("rt-01", ("forward", "reverse"))
        forward, reverse = self.passes(route)["day"]
        self.assertEqual([p["pass_id"] for p in (forward, reverse)],
                         [f"{route['video_id']}#0", f"{route['video_id']}#1"])
        self.assertEqual((forward["direction"], reverse["direction"]), ("forward", "reverse"))
        self.assertEqual((reverse["u0"], reverse["u1"]), (0, 1))
        self.assertEqual((reverse["t_start"], reverse["t_end"]), (40, 80))
        self.assertEqual(reverse["label"], "100 米 → 0 米")
        self.assertEqual(reverse["route_title"], route["title"])
        self.assertEqual(reverse["segment_key"], self.key)
        self.assertEqual(reverse["rating"], "good")

    def test_multiple_videos_accumulate_without_offroad_passes(self):
        a, b = self.route(), self.route("b", ("forward", "reverse"))
        b["segments"][1]["road"] = None
        group = self.passes(b, a)
        self.assertEqual([p["video_id"] for p in group["day"]], [a["video_id"], b["video_id"]])
        self.assertEqual(group["night"], [])
        self.assertEqual(build.build_routes_bundle([], self.catalog)["road_passes"], {})

    def test_reverse_anchor_spans_preserve_time_labels_and_ratings(self):
        route = self.route(directions=("reverse",))
        seg = route["segments"][0]
        seg["anchors"][0].update(xy=[80, 0], label="80 米", rating="excellent")
        seg["anchors"].insert(1, {
            "t_sec": 17, "xy": [30, 2], "label": "树荫", "rating": "poor",
            "certainty": "observed",
        })
        trip, = self.passes(route)["day"]
        self.assertEqual((trip["u0"], trip["u1"], trip["rating"]), (0, 0.8, "good"))
        self.assertEqual(trip["spans"], [
            {"u0": 0.3, "u1": 0.8, "rating": "excellent", "t_start": 0, "t_end": 17,
             "label": "80 米 → 树荫"},
            {"u0": 0, "u1": 0.3, "rating": "poor", "t_start": 17, "t_end": 40,
             "label": "树荫 → 0 米"},
        ])

    def test_same_side_overflow_order_is_stable_and_complete(self):
        routes = [self.route(name) for name in "edcba"]
        routes[0]["segments"][0]["rating"] = "excellent"
        routes[-1]["segments"][0]["rating"] = "poor"
        routes.append(self.route("f", ("forward", "forward")))
        passes = self.passes(*routes)["day"]
        self.assertEqual(self.passes(*reversed(routes))["day"], passes)
        self.assertEqual([p["pass_id"] for p in passes], [
            f"vid-202612-test-{suffix}" for suffix in
            ("e#0", "b#0", "c#0", "d#0", "f#0", "f#1", "a#0")
        ])
        self.assertEqual(len(passes[4:]), 3)

    def test_mixed_video_uses_segment_time_buckets(self):
        route = self.route(directions=("forward", "reverse"))
        route["overall_quality"] = "mixed"
        route["segments"][1].update(quality="night", night_degraded=True)
        group = self.passes(route)
        self.assertEqual(set(group), {"day", "night"})
        for idx, tod in enumerate(("day", "night")):
            trip, = group[tod]
            self.assertEqual((trip["seg_idx"], trip["time_of_day"]), (idx, tod))
        self.assertEqual(group["night"][0]["rating"], "fair")

    def test_stationary_pass_uses_single_anchor_padding(self):
        route = self.route(directions=("stationary",))
        seg = route["segments"][0]
        seg["anchors"] = [{**seg["anchors"][0], "xy": [50, 0], "label": "中点环拍"}]
        trip, = self.passes(route)["day"]
        self.assertEqual((trip["direction"], trip["label"]), ("stationary", "中点环拍"))
        self.assertEqual((trip["u0"], trip["u1"]), (0.35, 0.65))
        self.assertEqual(trip["spans"][0]["t_end"], seg["t_end"])

    def test_summary_and_coverage_still_choose_best_video(self):
        a, b = self.route(), self.route("b")
        a["segments"][0]["rating"] = "poor"
        b["segments"][0]["anchors"].insert(1, {
            "t_sec": 20, "xy": [50, 0], "label": "中点", "certainty": "observed",
        })
        bundle = build.build_routes_bundle([a, b], self.catalog)
        best, other = bundle["road_passes"][self.key]["day"]
        self.assertEqual(len(best["spans"]), 2)
        self.assertEqual(other["rating"], "poor")
        self.assertEqual(bundle["road_spans"][self.key], {"day": [{
            "u0": 0, "u1": 1, "rating": "good", "video_id": b["video_id"],
            "seg_idx": 0, "t_start": 0, "t_end": 40, "label": "0 米 → 100 米",
        }], "night": []})
        coverage = bundle["road_coverage"][self.osm_id]
        self.assertEqual(coverage["best_rating"], "good")
        self.assertEqual([r["rating"] for r in coverage["route_refs"]], ["good", "poor"])


class SourceHygieneTest(unittest.TestCase):
    def test_sources_are_lf_and_spdx(self):
        root = Path(__file__).resolve().parent
        for name in SOURCE_FILES:
            raw = (root / name).read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), name)
            self.assertTrue(raw.startswith(SPDX_LINE), name)
            self.assertNotIn(b"\r\n", raw, name)
        for rel in TEXT_HYGIENE_FILES:
            raw = (common.REPO_ROOT / rel).read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), rel)
            self.assertNotIn(b"\r\n", raw, rel)
        web_dir = root / "web"
        for name in (
            "index.html", "app.css", "app.js", "map.js", "sidebar.js",
            "local_mount.js", "compare.js", "streetview.js",
        ):
            raw = (web_dir / name).read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), f"web/{name}")
            self.assertNotIn(b"\r\n", raw, f"web/{name}")
            self.assertIn(b"SPDX-License-Identifier: MIT", raw[:100], f"web/{name}")


class StreetviewServeTest(unittest.TestCase):
    @staticmethod
    def _request(port: int, method: str, path: str, body: bytes | None = None,
                 headers: dict[str, str] | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            raw = resp.read()
            hdrs = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, hdrs, raw
        finally:
            conn.close()

    def test_validate_render_params_and_cache_key_determinism(self):
        base = {"x": 120.2, "y": -85.1, "yaw_deg": 45.0}
        validated = render_daemon.validate_render_params(base)
        self.assertEqual(validated["pitch_deg"], -4.0)
        self.assertEqual(validated["fov_deg"], 68.0)
        self.assertEqual(validated["eye_height"], 1.6)
        self.assertEqual(validated["width"], 960)
        self.assertEqual(validated["height"], 540)
        self.assertEqual(validated["samples"], 24)
        self.assertEqual(validated["time_of_day"], "day")
        self.assertFalse(validated["force"])

        key1 = render_daemon.render_cache_key(base)
        key2 = render_daemon.render_cache_key({**base, "force": True})
        key_quant = render_daemon.render_cache_key({"x": 120.24, "y": -85.12, "yaw_deg": 45.4})
        key_night = render_daemon.render_cache_key({**base, "time_of_day": "night"})
        key_west_pos = render_daemon.render_cache_key({"x": 0.0, "y": 0.0, "yaw_deg": 180.0})
        key_west_neg = render_daemon.render_cache_key({"x": 0.0, "y": 0.0, "yaw_deg": -180.0})
        self.assertRegex(key1, r"^[0-9a-f]{24}$")
        self.assertEqual(key1, key2)
        self.assertEqual(key1, key_quant)
        self.assertNotEqual(key1, key_night)
        self.assertEqual(key_west_pos, key_west_neg)

        invalid_cases = [
            "not-a-dict",
            {"x": 113.35, "y": 23.16, "yaw_deg": 0},
            {"x": float("nan"), "y": 0.0, "yaw_deg": 0},
            {"x": True, "y": 0.0, "yaw_deg": 0},
            {"x": 0.0, "y": 0.0, "yaw_deg": 0, "pitch_deg": 95},
            {"x": 0.0, "y": 0.0, "yaw_deg": 0, "fov_deg": 15},
            {"x": 0.0, "y": 0.0, "yaw_deg": 0, "eye_height": 0.05},
            {"x": 0.0, "y": 0.0, "yaw_deg": 0, "width": 100},
            {"x": 0.0, "y": 0.0, "yaw_deg": 0, "width": True},
            {"x": 0.0, "y": 0.0, "yaw_deg": 0, "samples": 256},
            {"x": 0.0, "y": 0.0, "yaw_deg": 0, "time_of_day": "noon"},
            {"x": 0.0, "y": 0.0, "yaw_deg": 0, "force": "yes"},
        ]
        for bad in invalid_cases:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    render_daemon.validate_render_params(bad)

    def test_engine_static_serving_gzip_rules_and_traversal_blocking(self):
        class QuietHandler(build._LocalHandler):
            def log_message(self, fmt, *args):
                pass

        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            site = base / "site"
            engine = base / "engine_dist"
            outside = base / "outside"
            site.mkdir()
            (engine / "worlds/campus").mkdir(parents=True)
            outside.mkdir()
            common.write_text_lf(site / "index.html", "<!doctype html>map")
            html_bytes = b"<!doctype html><title>3D</title>"
            gz_html_bytes = b"\x1f\x8b\x08\x00FAKE_PRECOMPRESSED_HTML"
            raw_chunk_gz = b"\x1f\x8b\x08\x00ENGINE_SELF_DECOMPRESS"
            (engine / "index.html").write_bytes(html_bytes)
            (engine / "index.html.gz").write_bytes(gz_html_bytes)
            (engine / "app.js").write_bytes(b"console.log(1);\n")
            (engine / "core.wasm").write_bytes(b"\x00asm\x01\x00\x00\x00")
            (engine / "meta.json").write_bytes(b'{"v":1}')
            (engine / "worlds/campus/chunk.gz").write_bytes(raw_chunk_gz)
            (engine / "worlds/campus/mesh.bin").write_bytes(b"\x01\x02\x03")
            (engine / "wip.part").write_bytes(b"TEMP")
            (engine / "wip.tmp").write_bytes(b"TEMP")
            secret = outside / "secret.txt"
            secret.write_bytes(b"ENGINE_SECRET")

            symlink_created = False
            try:
                os.symlink(secret, engine / "link.txt")
                symlink_created = True
            except (OSError, NotImplementedError):
                pass

            server = build._LocalHTTPServer(
                ("127.0.0.1", 0),
                functools.partial(
                    QuietHandler, directory=str(site.resolve()), engine_dir=engine),
            )
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                # Default index without gzip -> raw HTML, no Content-Encoding, no X-Frame-Options: DENY
                st, hdrs, raw = self._request(port, "GET", "/_local/engine/")
                self.assertEqual(st, 200)
                self.assertEqual(hdrs.get("content-type"), "text/html; charset=utf-8")
                self.assertEqual(hdrs.get("cache-control"), "no-store")
                self.assertNotIn("content-encoding", hdrs)
                self.assertNotEqual(hdrs.get("x-frame-options", "").upper(), "DENY")
                self.assertEqual(raw, html_bytes)

                # Precompressed sibling .gz served when Accept-Encoding includes gzip
                st, hdrs, raw = self._request(
                    port, "GET", "/_local/engine/index.html",
                    headers={"Accept-Encoding": "gzip, deflate"},
                )
                self.assertEqual(st, 200)
                self.assertEqual(hdrs.get("content-type"), "text/html; charset=utf-8")
                self.assertEqual(hdrs.get("content-encoding"), "gzip")
                self.assertEqual(hdrs.get("vary"), "Accept-Encoding")
                self.assertEqual(raw, gz_html_bytes)

                # Range request bypasses precompressed .gz
                st, hdrs, raw = self._request(
                    port, "GET", "/_local/engine/index.html",
                    headers={"Accept-Encoding": "gzip", "Range": "bytes=0-8"},
                )
                self.assertEqual(st, 206)
                self.assertNotIn("content-encoding", hdrs)
                self.assertEqual(raw, html_bytes[:9])

                # Engine's own .gz asset MUST NOT get Content-Encoding: gzip
                st, hdrs, raw = self._request(
                    port, "GET", "/_local/engine/worlds/campus/chunk.gz",
                    headers={"Accept-Encoding": "gzip, br"},
                )
                self.assertEqual(st, 200)
                self.assertEqual(hdrs.get("content-type"), "application/octet-stream")
                self.assertNotIn("content-encoding", hdrs)
                self.assertEqual(raw, raw_chunk_gz)

                # Other engine asset MIME types
                for path, expected_mime in (
                    ("/_local/engine/app.js", "text/javascript; charset=utf-8"),
                    ("/_local/engine/core.wasm", "application/wasm"),
                    ("/_local/engine/meta.json", "application/json"),
                    ("/_local/engine/worlds/campus/mesh.bin", "application/octet-stream"),
                ):
                    st, hdrs, _ = self._request(port, "HEAD", path)
                    self.assertEqual(st, 200, path)
                    self.assertEqual(hdrs.get("content-type"), expected_mime, path)

                # POST to engine static route returns 405
                st, hdrs, _ = self._request(port, "POST", "/_local/engine/index.html", b"")
                self.assertEqual(st, 405)
                self.assertIn("GET", hdrs.get("allow", ""))

                # Traversal, forbidden extensions, symlink blocked
                blocked = [
                    "/_local/engine/wip.part",
                    "/_local/engine/wip.tmp",
                    "/_local/engine/../outside/secret.txt",
                    "/_local/engine/..%2foutside%2fsecret.txt",
                    "/_local/engine/worlds%5ccampus%5cchunk.gz",
                    "/_local/engine/index.html%00.txt",
                ]
                if symlink_created:
                    blocked.append("/_local/engine/link.txt")
                for bad in blocked:
                    st, _, body = self._request(port, "GET", bad)
                    self.assertEqual(st, 404, bad)
                    self.assertNotIn(b"ENGINE_SECRET", body)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)

    def test_streetview_api_disabled_enabled_cache_and_nonblocking(self):
        class QuietHandler(build._LocalHandler):
            def log_message(self, fmt, *args):
                pass

        render_entered = threading.Event()
        release_render = threading.Event()

        class MockDaemon:
            def __init__(self, cache_dir: Path):
                self.cache_dir = cache_dir
                self.state = "idle"
                self.device = None
                self.closed = False
                self.warmup_calls = 0

            def status(self):
                count = build._count_streetview_cache(self.cache_dir)
                return {
                    "available": True,
                    "state": self.state,
                    "device": self.device,
                    "error": None,
                    "cache_count": count,
                }

            def warmup(self):
                self.warmup_calls += 1
                self.state = "loading"
                return self.status()

            def render(self, params, force=False):
                key = render_daemon.render_cache_key(params)
                if params["x"] == 77.0:
                    return {"ok": False, "superseded": True}
                if params["x"] == 88.0:
                    render_entered.set()
                    release_render.wait(timeout=5)
                target = self.cache_dir / f"{key}.jpg"
                if not force and target.is_file():
                    return {
                        "ok": True,
                        "key": key,
                        "path": str(target),
                        "cached": True,
                        "elapsed_ms": 0,
                        "device": "OPTIX",
                    }
                target.write_bytes(b"\xff\xd8\xff\xe0MOCK_RENDER")
                self.state = "ready"
                self.device = "OPTIX"
                return {
                    "ok": True,
                    "key": key,
                    "path": str(target),
                    "cached": False,
                    "elapsed_ms": 1234,
                    "device": "OPTIX",
                    "z": 14.6,
                    "ground_z": 13.0,
                    "ground_object": "车行道_01",
                }

            def close(self):
                self.closed = True

        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            site = base / "site"
            engine = base / "engine_dist"
            cache = base / "sv_cache"
            outside = base / "outside"
            for d in (site, engine, cache, outside):
                d.mkdir()
            common.write_text_lf(site / "index.html", "<!doctype html>ok")
            common.write_text_lf(engine / "index.html", "<!doctype html>3d")
            existing_key = "a1b2c3d4e5f60718293a4b5c"
            (cache / f"{existing_key}.jpg").write_bytes(b"\xff\xd8\xff\xe0EXISTING")
            secret_jpg = outside / "0123456789abcdef01234567.jpg"
            secret_jpg.write_bytes(b"SECRET_JPG")
            symlink_created = False
            try:
                os.symlink(secret_jpg, cache / "0123456789abcdef01234567.jpg")
                symlink_created = True
            except (OSError, NotImplementedError):
                pass

            # 1. Disabled mode (no engine, no daemon)
            s_off = build._LocalHTTPServer(
                ("127.0.0.1", 0),
                functools.partial(QuietHandler, directory=str(site.resolve())),
            )
            t_off = threading.Thread(target=s_off.serve_forever, daemon=True)
            t_off.start()
            try:
                port = s_off.server_address[1]
                st, _, raw = self._request(port, "GET", "/_local/streetview/status")
                self.assertEqual(st, 200)
                data = json.loads(raw.decode("utf-8"))
                self.assertFalse(data["engine_available"])
                self.assertIsNone(data["engine_url"])
                self.assertFalse(data["blender_available"])
                self.assertEqual(data["blender_state"], "disabled")
                self.assertFalse(data["available"])
                self.assertEqual(data["state"], "disabled")
                self.assertEqual(data["cache_count"], 0)
                self.assertEqual(data["stage"], "disabled")
                self.assertIn("stage_label", data)
                self.assertEqual(data["progress"], 0.0)
                self.assertEqual(data["elapsed_sec"], 0.0)
                self.assertIsNone(data["eta_sec"])
                self.assertIsNone(data["sample"])
                self.assertIsNone(data["total_samples"])
                self.assertFalse(data["first_frame_done"])

                st, _, raw = self._request(
                    port, "POST", "/_local/streetview/stop", b"{}",
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(st, 200)
                stopped_off = json.loads(raw.decode("utf-8"))
                self.assertTrue(stopped_off["ok"])
                self.assertEqual(stopped_off["blender_state"], "disabled")
                self.assertEqual(stopped_off["stage"], "disabled")

                st, _, raw = self._request(
                    port, "POST", "/_local/streetview/warmup", b"{}",
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(st, 200)
                warm = json.loads(raw.decode("utf-8"))
                self.assertFalse(warm["ok"])
                self.assertFalse(warm["available"])
                self.assertEqual(warm["state"], "disabled")

                st, _, raw = self._request(
                    port, "POST", "/_local/streetview/render",
                    json.dumps({"x": 10, "y": 20, "yaw_deg": 90}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(st, 200)
                res = json.loads(raw.decode("utf-8"))
                self.assertFalse(res["ok"])
                self.assertIsNone(res["image_url"])
                self.assertTrue(res["error"])
            finally:
                s_off.shutdown()
                s_off.server_close()
                t_off.join(timeout=5)

            # 2. Enabled mode with MockDaemon + concurrency + cleanup
            mock_daemon = MockDaemon(cache)
            s_on = build._LocalHTTPServer(
                ("127.0.0.1", 0),
                functools.partial(
                    QuietHandler,
                    directory=str(site.resolve()),
                    engine_dir=engine,
                    streetview_daemon=mock_daemon,
                    streetview_cache=cache,
                ),
                streetview_daemon=mock_daemon,
            )
            t_on = threading.Thread(target=s_on.serve_forever, daemon=True)
            t_on.start()
            try:
                port = s_on.server_address[1]
                st, _, raw = self._request(port, "GET", "/_local/streetview/status")
                self.assertEqual(st, 200)
                data = json.loads(raw.decode("utf-8"))
                self.assertTrue(data["engine_available"])
                self.assertEqual(data["engine_url"], "/_local/engine/index.html")
                self.assertTrue(data["blender_available"])
                self.assertEqual(data["blender_state"], "idle")
                self.assertEqual(data["cache_count"], 1)

                # Warmup
                st, _, raw = self._request(
                    port, "POST", "/_local/streetview/warmup", b"{}",
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(st, 200)
                warm = json.loads(raw.decode("utf-8"))
                self.assertTrue(warm["ok"])
                self.assertTrue(warm["available"])
                self.assertEqual(warm["state"], "loading")
                self.assertEqual(warm["blender_state"], "loading")
                self.assertEqual(mock_daemon.warmup_calls, 1)

                # Normal render -> fresh + no local path leaked
                pose_req = {"x": 50.0, "y": -20.0, "yaw_deg": 120.0, "time_of_day": "day"}
                st, _, raw = self._request(
                    port, "POST", "/_local/streetview/render",
                    json.dumps(pose_req).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(st, 200)
                res = json.loads(raw.decode("utf-8"))
                self.assertTrue(res["ok"])
                self.assertFalse(res["cached"])
                self.assertFalse(res["superseded"])
                self.assertEqual(res["elapsed_ms"], 1234)
                self.assertEqual(res["device"], "OPTIX")
                self.assertRegex(res["key"], r"^[0-9a-f]{24}$")
                self.assertEqual(res["image_url"], f"/_local/streetview/cache/{res['key']}.jpg")
                self.assertEqual(res["pose"]["z"], 14.6)
                self.assertEqual(res["pose"]["ground_object"], "车行道_01")
                self.assertNotIn("path", res)
                self.assertNotIn(str(cache), raw.decode("utf-8"))

                # Cache hit on same pose
                st, _, raw = self._request(
                    port, "POST", "/_local/streetview/render",
                    json.dumps(pose_req).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(st, 200)
                hit = json.loads(raw.decode("utf-8"))
                self.assertTrue(hit["ok"])
                self.assertTrue(hit["cached"])
                self.assertEqual(hit["elapsed_ms"], 0)
                self.assertEqual(hit["key"], res["key"])

                # Fetch rendered JPEG from cache
                st, hdrs, raw = self._request(port, "GET", hit["image_url"])
                self.assertEqual(st, 200)
                self.assertEqual(hdrs.get("content-type"), "image/jpeg")
                self.assertTrue(raw.startswith(b"\xff\xd8"))

                # Superseded request
                st, _, raw = self._request(
                    port, "POST", "/_local/streetview/render",
                    json.dumps({"x": 77.0, "y": 0.0, "yaw_deg": 0.0}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(st, 200)
                sup = json.loads(raw.decode("utf-8"))
                self.assertFalse(sup["ok"])
                self.assertTrue(sup["superseded"])
                self.assertIsNone(sup["image_url"])

                # Bad params -> 400; invalid JSON -> 400; oversized body -> 413
                st, _, raw = self._request(
                    port, "POST", "/_local/streetview/render",
                    json.dumps({"x": 99999.0, "y": 0.0, "yaw_deg": 0.0}).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(st, 400)
                self.assertFalse(json.loads(raw.decode("utf-8"))["ok"])

                st, _, _ = self._request(
                    port, "POST", "/_local/streetview/render", b"{bad json",
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(st, 400)

                st, _, _ = self._request(
                    port, "POST", "/_local/streetview/warmup",
                    b" " * (build.STREETVIEW_MAX_BODY_BYTES + 1),
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(st, 413)

                # Invalid cache filenames & symlink blocked
                bad_cache_urls = [
                    "/_local/streetview/cache/short.jpg",
                    "/_local/streetview/cache/A1B2C3D4E5F60718293A4B5C.jpg",
                    f"/_local/streetview/cache/{existing_key}.png",
                    "/_local/streetview/cache/../outside/0123456789abcdef01234567.jpg",
                    "/_local/streetview/cache/..%2foutside%2f0123456789abcdef01234567.jpg",
                ]
                if symlink_created:
                    bad_cache_urls.append(
                        "/_local/streetview/cache/0123456789abcdef01234567.jpg"
                    )
                for bad in bad_cache_urls:
                    st, _, body = self._request(port, "GET", bad)
                    self.assertEqual(st, 404, bad)
                    self.assertNotIn(b"SECRET_JPG", body)

                # Method guards
                st, _, _ = self._request(port, "GET", "/_local/streetview/warmup")
                self.assertEqual(st, 405)
                st, _, _ = self._request(port, "GET", "/_local/streetview/stop")
                self.assertEqual(st, 405)
                st, _, _ = self._request(port, "POST", "/_local/streetview/status", b"")
                self.assertEqual(st, 405)

                # Stop route invokes daemon.stop() and returns ok: true + status fields
                mock_daemon.stop_calls = 0

                def fake_stop():
                    mock_daemon.stop_calls += 1
                    mock_daemon.state = "idle"
                    mock_daemon.device = None
                    return {
                        **mock_daemon.status(),
                        "stage": "idle",
                        "stage_label": "待命",
                        "progress": 0.0,
                        "elapsed_sec": 0.0,
                        "eta_sec": None,
                        "sample": None,
                        "total_samples": None,
                        "first_frame_done": False,
                    }

                mock_daemon.stop = fake_stop
                st, _, raw = self._request(
                    port, "POST", "/_local/streetview/stop", b"{}",
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(st, 200)
                stop_res = json.loads(raw.decode("utf-8"))
                self.assertTrue(stop_res["ok"])
                self.assertEqual(stop_res["state"], "idle")
                self.assertEqual(stop_res["stage"], "idle")
                self.assertIsNone(stop_res["device"])
                self.assertFalse(stop_res["first_frame_done"])
                self.assertEqual(mock_daemon.stop_calls, 1)

                # Non-blocking threading check: static & status respond while render waits
                slow_result = {}

                def do_slow_render():
                    slow_result["resp"] = self._request(
                        port, "POST", "/_local/streetview/render",
                        json.dumps({"x": 88.0, "y": 0.0, "yaw_deg": 0.0}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                    )

                worker_t = threading.Thread(target=do_slow_render)
                worker_t.start()
                self.assertTrue(render_entered.wait(timeout=3))
                try:
                    st_root, _, _ = self._request(port, "GET", "/")
                    st_eng, _, _ = self._request(port, "GET", "/_local/engine/index.html")
                    st_stat, _, _ = self._request(port, "GET", "/_local/streetview/status")
                    self.assertEqual((st_root, st_eng, st_stat), (200, 200, 200))
                finally:
                    release_render.set()
                    worker_t.join(timeout=5)
                self.assertEqual(slow_result["resp"][0], 200)
            finally:
                s_on.shutdown()
                s_on.server_close()
                t_on.join(timeout=5)
            self.assertTrue(mock_daemon.closed)

    def test_cli_streetview_flags_and_clean_static_output(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            out = root / "out"
            engine = root / "engine_dist"
            engine.mkdir()
            common.write_text_lf(engine / "index.html", "<!doctype html>3d")
            blend = root / "campus.blend"
            blend.write_bytes(b"BLENDER")
            cache = root / "cache"

            stdout = io.StringIO()
            with mock.patch.object(build, "_LocalHTTPServer") as server, redirect_stdout(stdout):
                code = build.main([
                    "--out", str(out), "--serve", "4387",
                    "--engine-dir", "",
                ])
            self.assertEqual(code, 0)
            self.assertIsNone(server.call_args.args[1].keywords["engine_dir"])

            stdout = io.StringIO()
            with mock.patch.object(build, "_LocalHTTPServer") as server, redirect_stdout(stdout):
                code = build.main([
                    "--out", str(out), "--serve", "4387",
                    "--engine-dir", str(engine),
                    "--blend-file", str(blend),
                    "--streetview-cache", str(cache),
                ])
            self.assertEqual(code, 0)
            handler = server.call_args.args[1]
            self.assertEqual(handler.keywords["engine_dir"], engine)
            self.assertEqual(handler.keywords["streetview_cache"], cache)
            self.assertIsNotNone(handler.keywords["streetview_daemon"])
            # Static output stays 100% clean (no engine or cache copied)
            self.assertFalse((out / "engine_dist").exists())
            self.assertFalse((out / "streetview_renders").exists())

    def test_cycles_progress_parsing_and_eta_non_negative(self):
        self.assertEqual(
            render_daemon.parse_cycles_progress("Fra:1 Mem:2048M | Sample 12/24"),
            {"stage": "rendering", "sample": 12, "total_samples": 24},
        )
        self.assertEqual(
            render_daemon.parse_cycles_progress("Rendering 5 / 24 samples"),
            {"stage": "rendering", "sample": 5, "total_samples": 24},
        )
        self.assertEqual(
            render_daemon.parse_cycles_progress("Fra:1 | Denoising"),
            {"stage": "denoising"},
        )
        for keyword in ("Updating Mesh", "Synchronizing object", "Loading render kernels", "Building BVH"):
            self.assertEqual(
                render_daemon.parse_cycles_progress(keyword),
                {"stage": "preparing"},
                keyword,
            )
        self.assertIsNone(render_daemon.parse_cycles_progress("Sample 0/0"))
        self.assertIsNone(render_daemon.parse_cycles_progress("Saved: out.jpg"))

        # _read_messages parses both SVJSON and \r-delimited Cycles progress
        stream = io.BytesIO(
            b"Updating Scene\rFra:1 | Sample 12/24\rFra:1 | Denoising\n"
            b'SVJSON:{"event":"ready","device":"OPTIX"}\n'
        )
        msgs = __import__("queue").Queue()
        seen = []
        render_daemon._read_messages(stream, msgs, on_progress=seen.append)
        self.assertEqual(
            seen,
            [
                {"stage": "preparing"},
                {"stage": "rendering", "sample": 12, "total_samples": 24},
                {"stage": "denoising"},
            ],
        )
        self.assertEqual(msgs.get_nowait(), {"event": "ready", "device": "OPTIX"})
        self.assertIsNone(msgs.get_nowait())

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            blend = root / "campus.blend"
            blend.write_bytes(b"BLENDER")
            daemon = render_daemon.StreetviewRenderDaemon(
                blend, root / "cache", blender_exe=sys.executable
            )
            with daemon._condition:
                # Simulate loading exceeding estimate -> eta_sec becomes None (never negative), progress capped at 0.95
                daemon.state = "loading"
                daemon._stage = "loading"
                daemon._stage_started_at = 100.0
                snap_over = daemon._progress_snapshot_locked(now=200.0)
                self.assertEqual(snap_over["progress"], 0.95)
                self.assertIsNone(snap_over["eta_sec"])
                self.assertEqual(snap_over["elapsed_sec"], 100.0)
                self.assertIn("第 1 步", snap_over["stage_label"])

                # Simulate rendering at 12/24 -> progress == 0.15 + 0.80 * 0.5 == 0.55
                daemon.state = "rendering"
                daemon._stage = "rendering"
                daemon._render_started_at = 10.0
                daemon._stage_started_at = 12.0
                daemon._sample = 12
                daemon._total_samples = 24
                snap_mid = daemon._progress_snapshot_locked(now=18.0)
                self.assertAlmostEqual(snap_mid["progress"], 0.55, places=3)
                self.assertIn("12 / 24", snap_mid["stage_label"])
                self.assertTrue(snap_mid["eta_sec"] is None or snap_mid["eta_sec"] >= 0.0)

                # Simulate denoising -> 0.96
                daemon._stage = "denoising"
                daemon._stage_started_at = 25.0
                snap_denoise = daemon._progress_snapshot_locked(now=26.0)
                self.assertEqual(snap_denoise["progress"], 0.96)
                self.assertEqual(snap_denoise["stage_label"], "第 2 步：3080 智能降噪收尾中")

                # Simulate ready -> 1.0
                daemon.state = "ready"
                daemon._stage = "ready"
                snap_ready = daemon._progress_snapshot_locked(now=27.0)
                self.assertEqual(snap_ready["progress"], 1.0)

    def test_daemon_stop_resets_and_allows_relaunch(self):
        launches = []

        class FakeProc:
            def __init__(self, idx: int):
                self.idx = idx
                self.killed = False
                self._exited = threading.Event()
                self._r_fd, self._w_fd = os.pipe()
                self.stdout = os.fdopen(self._r_fd, "rb", buffering=0)
                self._writer = os.fdopen(self._w_fd, "wb", buffering=0)
                self.stdin = self._FakeStdin(self)
                self._writer.write(b'SVJSON:{"event":"ready","device":"OPTIX"}\n')
                self._writer.flush()

            class _FakeStdin:
                def __init__(self, proc):
                    self.proc = proc
                    self.closed = False

                def write(self, data: bytes):
                    if self.closed:
                        raise OSError("closed")
                    msg = json.loads(data.decode("ascii"))
                    if msg.get("cmd") == "quit":
                        self.proc._finish()
                    elif msg.get("out_path"):
                        Path(msg["out_path"]).parent.mkdir(parents=True, exist_ok=True)
                        Path(msg["out_path"]).write_bytes(b"\xff\xd8FAKE")
                        self.proc._writer.write(
                            b"Fra:1 | Sample 12/24\n"
                            + b"SVJSON:"
                            + json.dumps({
                                "event": "done",
                                "id": msg["id"],
                                "ok": True,
                                "device": "OPTIX",
                                "elapsed_ms": 100,
                            }).encode("ascii")
                            + b"\n"
                        )
                        self.proc._writer.flush()

                def flush(self):
                    pass

                def close(self):
                    self.closed = True

            def _finish(self):
                if not self._exited.is_set():
                    self._exited.set()
                    try:
                        self._writer.close()
                    except OSError:
                        pass

            def poll(self):
                return 0 if self._exited.is_set() else None

            def wait(self, timeout=None):
                self._exited.wait(timeout=timeout or 2)
                return 0

            def kill(self):
                self.killed = True
                self._finish()

        def fake_popen(*args, **kwargs):
            proc = FakeProc(len(launches))
            launches.append(proc)
            return proc

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            blend = root / "campus.blend"
            blend.write_bytes(b"BLENDER")
            cache = root / "cache"
            daemon = render_daemon.StreetviewRenderDaemon(
                blend, cache, blender_exe=sys.executable
            )
            with mock.patch.object(render_daemon.subprocess, "Popen", side_effect=fake_popen):
                try:
                    res1 = daemon.render({"x": 10.0, "y": 20.0, "yaw_deg": 0.0})
                    self.assertTrue(res1["ok"])
                    self.assertEqual(len(launches), 1)
                    st1 = daemon.status()
                    self.assertEqual(st1["state"], "ready")
                    self.assertEqual(st1["stage"], "ready")
                    self.assertTrue(st1["first_frame_done"])

                    stopped = daemon.stop()
                    self.assertEqual(stopped["state"], "idle")
                    self.assertEqual(stopped["stage"], "idle")
                    self.assertIsNone(stopped["device"])
                    self.assertFalse(stopped["first_frame_done"])
                    self.assertTrue(stopped["available"])
                    self.assertFalse(daemon._closed)
                    self.assertTrue(launches[0].killed)

                    # Re-launch seamlessly on next render
                    res2 = daemon.render({"x": 10.0, "y": 20.0, "yaw_deg": 0.0}, force=True)
                    self.assertTrue(res2["ok"])
                    self.assertEqual(len(launches), 2)
                    self.assertEqual(daemon.status()["state"], "ready")
                finally:
                    daemon.close()

    def test_daemon_stop_timeout_kills_process_and_resets_stopping(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            blend = root / "campus.blend"
            blend.write_bytes(b"BLENDER")
            cache = root / "cache"
            daemon = render_daemon.StreetviewRenderDaemon(
                blend, cache, blender_exe=sys.executable
            )

            class StuckThread:
                def __init__(self, release_on_kill: bool):
                    self.join_calls = []
                    self.alive = True
                    self.release_on_kill = release_on_kill

                def is_alive(self):
                    return self.alive

                def join(self, timeout=None):
                    self.join_calls.append(timeout)

            class StuckProc:
                def __init__(self, thread: StuckThread):
                    self.thread = thread
                    self.killed = False
                    self.waited = False

                def kill(self):
                    self.killed = True
                    if self.thread.release_on_kill:
                        self.thread.alive = False

                def wait(self, timeout=None):
                    self.waited = True
                    return 0

            # Case 1: thread still alive after first join -> kills proc and recovers cleanly
            t1 = StuckThread(release_on_kill=True)
            p1 = StuckProc(t1)
            with daemon._condition:
                daemon._thread = t1
                daemon._process = p1
                daemon.state = "rendering"
                daemon._stage = "rendering"
            st1 = daemon.stop()
            self.assertTrue(p1.killed)
            self.assertTrue(p1.waited)
            self.assertFalse(daemon._stopping)
            self.assertIsNone(daemon._thread)
            self.assertIsNone(daemon._process)
            self.assertEqual(st1["state"], "idle")
            self.assertEqual(t1.join_calls, [15, 5])

            # Case 2: extreme hang even after kill -> decouples thread, resets _stopping, no deadlock
            t2 = StuckThread(release_on_kill=False)
            p2 = StuckProc(t2)
            with daemon._condition:
                daemon._thread = t2
                daemon._process = p2
                daemon.state = "rendering"
                daemon._stage = "rendering"
            st2 = daemon.stop()
            self.assertTrue(p2.killed)
            self.assertFalse(daemon._stopping)
            self.assertIsNone(daemon._thread)
            self.assertIsNone(daemon._process)
            self.assertEqual(st2["state"], "idle")
            self.assertIn("脱钩", st2["error"])

            # Subsequent render must NOT hang because _stopping was cleared and _thread decoupled
            launches = []

            class QuickProc:
                def __init__(self):
                    self._exited = threading.Event()
                    r_fd, w_fd = os.pipe()
                    self.stdout = os.fdopen(r_fd, "rb", buffering=0)
                    self._writer = os.fdopen(w_fd, "wb", buffering=0)
                    self.stdin = self._Stdin(self)
                    self._writer.write(b'SVJSON:{"event":"ready","device":"OPTIX"}\n')
                    self._writer.flush()

                class _Stdin:
                    def __init__(self, proc):
                        self.proc = proc

                    def write(self, data: bytes):
                        msg = json.loads(data.decode("ascii"))
                        if msg.get("cmd") == "quit":
                            self.proc.kill()
                        elif msg.get("out_path"):
                            Path(msg["out_path"]).parent.mkdir(parents=True, exist_ok=True)
                            Path(msg["out_path"]).write_bytes(b"\xff\xd8OK")
                            self.proc._writer.write(
                                b"SVJSON:" + json.dumps({
                                    "event": "done", "id": msg["id"], "ok": True, "device": "OPTIX"
                                }).encode("ascii") + b"\n"
                            )
                            self.proc._writer.flush()

                    def flush(self):
                        pass

                    def close(self):
                        pass

                def poll(self):
                    return 0 if self._exited.is_set() else None

                def wait(self, timeout=None):
                    self._exited.wait(timeout=timeout or 2)
                    return 0

                def kill(self):
                    if not self._exited.is_set():
                        self._exited.set()
                        try:
                            self._writer.close()
                        except OSError:
                            pass

            def fake_popen(*args, **kwargs):
                p = QuickProc()
                launches.append(p)
                return p

            with mock.patch.object(render_daemon.subprocess, "Popen", side_effect=fake_popen):
                try:
                    res = daemon.render({"x": 12.0, "y": 24.0, "yaw_deg": 0.0})
                    self.assertTrue(res["ok"])
                    self.assertEqual(len(launches), 1)
                finally:
                    daemon.close()


class HelperTest(unittest.TestCase):
    def test_district_parsing(self):
        self.assertEqual(extract_l1.parse_districts("taishan"), ["taishan"])
        self.assertEqual(extract_l1.parse_districts("泰山, south"), ["taishan", "south"])
        self.assertEqual(extract_l1.parse_districts("泰山 南区"), ["taishan", "south"])
        with self.assertRaises(ValueError):
            extract_l1.parse_districts("不存在")

    def test_location_parsing(self):
        self.assertEqual(
            extract_l1._parse_location("+23.1601+113.3529/"), (23.1601, 113.3529))
        self.assertEqual(
            extract_l1._parse_location("23.1601, 113.3529"), (23.1601, 113.3529))
        self.assertEqual(
            extract_l1._parse_location("113.3529, 23.1601"), (23.1601, 113.3529))

    def test_default_fps(self):
        self.assertEqual(extract_l1.default_fps(None, 30), 0.5)
        self.assertEqual(extract_l1.default_fps(None, 60), 0.2)
        self.assertEqual(extract_l1.default_fps(1.5, 30), 1.5)
        with self.assertRaises(ValueError):
            extract_l1.default_fps(0, 30)

    def test_l2_frame_cap(self):
        effective, count = extract_l2.clamp_fps(0, 100, 1.0)
        self.assertEqual(count, 40)
        self.assertAlmostEqual(effective, 0.4)
        effective, count = extract_l2.clamp_fps(0.5, 3.5, 2.0)
        self.assertEqual(count, 6)
        self.assertEqual(effective, 2.0)


@unittest.skipUnless(FFMPEG and FFPROBE, "需要 ffmpeg 与 ffprobe")
class ExtractIntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = common.load_campus_catalog()
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name)
        cls.media = cls.root / "media"
        cls.media.mkdir()
        cls.local = cls.root / "local"
        cls.source = cls.media / "sample.mp4"
        result = subprocess.run([
            FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=6",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=6",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", str(cls.source),
        ], capture_output=True, text=True, encoding="utf-8", errors="replace")
        if result.returncode != 0:
            raise unittest.SkipTest(f"合成测试视频失败：{result.stderr}")

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_l1_then_l2(self):
        video_id = "vid-202612-ts-eastfield-01"
        code = extract_l1.main([
            "--input", str(self.source),
            "--video-id", video_id,
            "--title", "泰山 · 合成测试环拍",
            "--districts", "taishan",
            "--local-dir", str(self.local),
            "--preview-video",
            "--ffmpeg", FFMPEG,
            "--ffprobe", FFPROBE,
        ])
        self.assertEqual(code, 0)
        manifest_path = self.local / "manifest.local.json"
        manifest = common.load_json_strict(manifest_path)
        entry = manifest["videos"][video_id]
        self.assertEqual(entry["media_relpath"], f"videos/{video_id}.mp4")
        self.assertEqual(entry["thumb_interval_sec"], 2.0)
        self.assertEqual(entry["duration_sec"], 6.0)
        self.assertEqual([item["t_sec"] for item in entry["thumb_files"]],
                         [0.0, 2.0, 4.0])
        self.assertEqual(entry["contact_sheets"],
                         [f"contact_sheets/{video_id}/sheet_01.jpg"])
        self.assertTrue((self.local / entry["media_relpath"]).is_file())
        for item in entry["thumb_files"]:
            path = self.local / item["relpath"]
            self.assertTrue(path.is_file())
            self.assertEqual(path.read_bytes()[:2], b"\xff\xd8")
        sheet = self.local / entry["contact_sheets"][0]
        self.assertTrue(sheet.is_file())
        self.assertEqual(sheet.read_bytes()[:2], b"\xff\xd8")
        candidate_path = self.local / "candidates" / f"{video_id}.candidates.json"
        candidate_text = candidate_path.read_text(encoding="utf-8")
        self.assertNotIn("xy", candidate_text)
        self.assertNotIn(str(self.root), candidate_text)
        candidate = json.loads(candidate_text)
        self.assertFalse(candidate["gps_hint_used"])
        self.assertIn("taishan", candidate["districts"])
        manifest_text = manifest_path.read_text(encoding="utf-8")
        self.assertNotIn(str(self.root), manifest_text)
        self.assertNotIn("OneDrive", manifest_text)
        draft = common.load_json_strict(
            self.local / "drafts" / f"{video_id}.draft.json")
        errors, warnings = validate.validate_route(draft, self.catalog)
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])
        code = extract_l2.main([
            "--local-dir", str(self.local),
            "--video-id", video_id,
            "--site-id", "TS-013",
            "--start", "0.5",
            "--end", "3.5",
            "--fps", "2",
            "--dossier",
            "--ffmpeg", FFMPEG,
        ])
        self.assertEqual(code, 0)
        frames_dir = self.local / "l2_frames/TS-013"
        payload = common.load_json_strict(frames_dir / "frames.json")
        self.assertEqual(payload["frame_count"], 6)
        self.assertEqual(payload["effective_fps"], 2.0)
        self.assertEqual(payload["frames"][0]["t_sec"], 0.5)
        self.assertEqual(payload["frames"][-1]["t_sec"], 3.0)
        for frame in payload["frames"]:
            path = frames_dir / frame["relpath"]
            self.assertTrue(path.is_file())
            self.assertEqual(path.read_bytes()[:2], b"\xff\xd8")
        dossier = (self.local / "l2_dossiers/TS-013.md").read_text(encoding="utf-8")
        self.assertIn("永久/临时", dossier)
        self.assertIn("observed", dossier)
        self.assertNotIn(str(self.root), dossier)


class SyncCatalogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = common.load_campus_catalog()

    def _build_fixture(self, root: Path):
        media = root / "media_lib"
        routes = root / "routes"
        local = root / "local_work"
        (media / "walk_group").mkdir(parents=True)
        (media / "night_group").mkdir(parents=True)
        routes.mkdir(parents=True)
        (local / "videos").mkdir(parents=True)
        (local / "l2_frames" / "TS-901").mkdir(parents=True)
        (local / "l2_dossiers").mkdir(parents=True)

        # Synthetic media & photos (never touch real user directories)
        f_verified = media / "walk_group" / "campus tour (1).mp4"
        f_night = media / "night_group" / "evening_loop.mov"
        f_new = media / "walk_group" / "fresh_clip.mkv"
        p1 = media / "walk_group" / "snap_01.jpg"
        p2 = media / "walk_group" / "snap_02.png"
        f_verified.write_bytes(b"FAKE_MP4_A" * 20)
        f_night.write_bytes(b"FAKE_MOV_B" * 30)
        f_new.write_bytes(b"FAKE_MKV_C" * 10)
        p1.write_bytes(b"JPG1")
        p2.write_bytes(b"PNG2")

        route_v = make_route(self.catalog, "vid-202612-demo-walk-01")
        route_v["title"] = "泰山 · 合成核验步行测试"
        route_v["review_status"] = "human_verified"
        route_v["segments"][0]["rating"] = "excellent"
        route_v["segments"][0]["review_status"] = "human_verified"
        common.write_json_lf(routes / f"{route_v['video_id']}.json", route_v)

        route_n = make_route(self.catalog, "vid-202612-demo-night-01")
        route_n["title"] = "南区 · 合成夜景待核测试"
        route_n["capture_mode"] = "bike"
        route_n["time_of_day"] = "night"
        route_n["overall_quality"] = "night"
        seg_n = route_n["segments"][0]
        seg_n["time_of_day"] = "night"
        seg_n["quality"] = "night"
        seg_n["rating"] = "poor"
        seg_n["night_degraded"] = True
        seg_n["observations"] = [
            {
                "category": "lighting",
                "detail": "路段双侧路灯连续照明。",
                "certainty": "observed",
                "basis": "video_frame",
                "permanence": "permanent",
                "t_sec": 12.0,
            },
            {
                "category": "signage",
                "detail": "夜间逆光下牌匾小字无法辨认。",
                "certainty": "unreadable",
                "basis": "occluded_or_dark",
                "permanence": "permanent",
            },
        ]
        common.write_json_lf(routes / f"{route_n['video_id']}.json", route_n)

        common.write_json_lf(local / "source_map.local.json", {
            "schema_version": 1,
            "mappings": {
                "walk_group/campus tour (1).mp4": route_v["video_id"],
                "night_group/evening_loop.mov": route_n["video_id"],
                "night_group/gone_clip.mp4": "vid-202612-demo-missing-01",
            },
        })

        proxy = local / "videos" / f"{route_n['video_id']}.mp4"
        proxy.write_bytes(b"PROXY")
        common.write_json_lf(local / "manifest.local.json", {
            "schema_version": 1,
            "videos": {
                route_n["video_id"]: {
                    "media_relpath": f"videos/{route_n['video_id']}.mp4",
                    "thumb_files": [{"t_sec": 0.0, "relpath": "thumbs/t0.jpg"}],
                    "contact_sheets": ["contact_sheets/s1.jpg", "contact_sheets/s2.jpg"],
                    "duration_sec": 100.0,
                },
            },
        })
        common.write_json_lf(local / "l2_frames" / "TS-901" / "frames.json", {
            "schema_version": 1,
            "video_id": route_n["video_id"],
            "site_id": "TS-901",
            "start_sec": 10.0,
            "end_sec": 25.0,
            "frame_count": 15,
        })
        common.write_text_lf(
            local / "l2_dossiers" / "TS-901.md",
            f"# L2 建档模板 · TS-901\n\n- 视频：`{route_n['video_id']}`\n",
        )
        return media, routes, local, (f_verified, f_night, f_new, p1, p2)

    def test_sync_catalog_statuses_links_l2_and_idempotency(self):
        with tempfile.TemporaryDirectory() as temp:
            media, routes, local, raw_files = self._build_fixture(Path(temp))
            before_bytes = {p.name: p.read_bytes() for p in raw_files}

            res = sync_catalog.sync_catalog(
                media_root=media,
                routes_dir=routes,
                local_dir=local,
                generated_date="2026-12-29",
            )
            self.assertEqual(res["video_total"], 3)
            self.assertEqual(res["indexed_total"], 2)
            self.assertEqual(res["verified_total"], 1)
            self.assertEqual(res["unindexed_total"], 1)
            self.assertEqual(res["missing_total"], 1)
            self.assertEqual(res["photo_total"], 2)
            self.assertEqual(res["sidecar_total"], 3)
            self.assertEqual(res["road_total"], 1)
            # 1 catalog + 3 sidecars + 1 roads overview + 1 per-road archive
            self.assertEqual(res["actions"], {"create": 6})

            # Original videos and photos are strictly untouched
            for path in raw_files:
                self.assertEqual(path.read_bytes(), before_bytes[path.name])

            catalog_path = media / "视频索引与状态总览.md"
            self.assertTrue(catalog_path.is_file())
            self.assertNotIn(b"\r\n", catalog_path.read_bytes())
            catalog_text = catalog_path.read_text(encoding="utf-8")
            self.assertIn("✅ 已人工核验", catalog_text)
            self.assertIn("✅ 已标 L1（待人工核验）", catalog_text)
            self.assertIn("🆕 待入库", catalog_text)
            self.assertIn("⚠️ 原片缺失", catalog_text)
            self.assertIn("实拍照片 2 张", catalog_text)
            self.assertIn("`TS-901`", catalog_text)
            # URL encoding handles space and parentheses cleanly
            self.assertIn("walk_group/campus%20tour%20%281%29.md", catalog_text)
            self.assertNotIn("gone_clip.md", catalog_text)
            self.assertFalse((media / "night_group" / "gone_clip.md").exists())

            # Verified sidecar
            sc_v = media / "walk_group" / "campus tour (1).md"
            self.assertTrue(sc_v.is_file())
            sc_v_text = sc_v.read_text(encoding="utf-8")
            self.assertIn("../%E8%A7%86%E9%A2%91%E7%B4%A2%E5%BC%95%E4%B8%8E%E7%8A%B6%E6%80%81%E6%80%BB%E8%A7%88.md", sc_v_text)
            self.assertIn("泰山 · 合成核验步行测试", sc_v_text)
            self.assertIn("已人工核验", sc_v_text)
            self.assertIn("很好", sc_v_text)

            # Night sidecar with manifest assets, L2 dossier, unreadable & poor warnings
            sc_n = media / "night_group" / "evening_loop.md"
            sc_n_text = sc_n.read_text(encoding="utf-8")
            self.assertIn("缩略图 1 张", sc_n_text)
            self.assertIn("九宫格 2 张", sc_n_text)
            self.assertIn("代理视频已生成", sc_n_text)
            self.assertIn("`TS-901`（15 帧，含建档笔记）", sc_n_text)
            self.assertIn("无法辨认 / 建议补拍项", sc_n_text)
            self.assertIn("画质较差路段", sc_n_text)
            self.assertIn("夜景受限提醒", sc_n_text)

            # Unindexed sidecar includes intake reminder
            sc_new = media / "walk_group" / "fresh_clip.md"
            sc_new_text = sc_new.read_text(encoding="utf-8")
            self.assertIn("🆕 待入库", sc_new_text)
            self.assertIn("待入库提醒", sc_new_text)
            self.assertIn("extract_l1.py", sc_new_text)

            # Roads archive folder and overview + per-road markdown
            roads_dir = media / sync_catalog.ROADS_ARCHIVE_DIR
            overview_path = roads_dir / sync_catalog.ROADS_OVERVIEW_NAME
            self.assertTrue(overview_path.is_file())
            overview_text = overview_path.read_text(encoding="utf-8")
            self.assertIn("校园道路走廊实拍索引总览（AI 维护）", overview_text)
            self.assertIn("已覆盖走廊数 | 1 条", overview_text)
            self.assertIn("一、主要道路（主干走廊", overview_text)
            self.assertIn("二、岔路口与支路", overview_text)
            self.assertIn(f"../{sync_catalog._md_link('视频索引与状态总览.md')}", overview_text)

            road_files = [p for p in roads_dir.glob("*.md") if p.name != sync_catalog.ROADS_OVERVIEW_NAME]
            self.assertEqual(len(road_files), 1)
            road_text = road_files[0].read_text(encoding="utf-8")
            self.assertIn("00:00–01:30", road_text)
            self.assertIn("../walk_group/campus%20tour%20%281%29.md", road_text)
            self.assertIn("../night_group/evening_loop.md", road_text)
            self.assertIn("campus tour (1).mp4", road_text)
            self.assertIn("evening_loop.mov", road_text)
            self.assertIn("待补拍缺口路段", road_text)
            self.assertIn("沿途主要岔路口", road_text)
            self.assertIn("关键实拍观察", road_text)
            self.assertIn("无法辨认 / 待核项", road_text)
            self.assertIn("画质较差趟次", road_text)

            # Catalog links to roads overview
            self.assertIn(sync_catalog.ROADS_ARCHIVE_DIR, catalog_text)

            # Second run is completely idempotent
            res2 = sync_catalog.sync_catalog(
                media_root=media,
                routes_dir=routes,
                local_dir=local,
                generated_date="2026-12-29",
            )
            self.assertEqual(res2["actions"], {"unchanged": 6})

    def test_sync_catalog_same_stem_collision_uses_ext_suffix(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            media = root / "media"
            routes = root / "routes"
            (media / "dup").mkdir(parents=True)
            routes.mkdir()
            (media / "dup" / "same_name.mp4").write_bytes(b"MP4")
            (media / "dup" / "same_name.mov").write_bytes(b"MOV")

            res = sync_catalog.sync_catalog(
                media_root=media,
                routes_dir=routes,
                generated_date="2026-12-29",
            )
            self.assertEqual(res["video_total"], 2)
            self.assertEqual(res["sidecar_total"], 2)
            self.assertTrue((media / "dup" / "same_name.mp4.md").is_file())
            self.assertTrue((media / "dup" / "same_name.mov.md").is_file())
            self.assertFalse((media / "dup" / "same_name.md").exists())
            cat_text = (media / "视频索引与状态总览.md").read_text(encoding="utf-8")
            self.assertIn("dup/same_name.mp4.md", cat_text)
            self.assertIn("dup/same_name.mov.md", cat_text)

    def test_sync_catalog_dry_run_and_explicit_source_map(self):
        with tempfile.TemporaryDirectory() as temp:
            media, routes, local, _ = self._build_fixture(Path(temp))
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = sync_catalog.main([
                    "--media-root", str(media),
                    "--routes", str(routes),
                    "--local-dir", str(local),
                    "--dry-run",
                ])
            self.assertEqual(code, 0)
            self.assertIn("[DRY-RUN]", buf.getvalue())
            self.assertEqual(list(media.rglob("*.md")), [])

            # Explicit --source-map overrides default local map
            override_map = Path(temp) / "override.json"
            common.write_json_lf(override_map, {
                "walk_group/fresh_clip.mkv": "vid-202612-demo-walk-01",
            })
            res = sync_catalog.sync_catalog(
                media_root=media,
                routes_dir=routes,
                local_dir=local,
                source_map_path=override_map,
                generated_date="2026-12-29",
            )
            self.assertEqual(res["indexed_total"], 1)
            self.assertEqual(res["missing_total"], 0)
            self.assertIn(
                "vid-202612-demo-walk-01",
                (media / "walk_group" / "fresh_clip.md").read_text(encoding="utf-8"),
            )

            # Missing explicit --source-map fails with exit code 1
            err_buf = io.StringIO()
            with redirect_stderr(err_buf):
                bad_code = sync_catalog.main([
                    "--media-root", str(media),
                    "--routes", str(routes),
                    "--source-map", str(Path(temp) / "nope.json"),
                ])
            self.assertEqual(bad_code, 1)
            self.assertIn("找不到映射文件", err_buf.getvalue())

    def test_sync_catalog_road_archive_collision_safety(self):
        self.assertEqual(sync_catalog._sanitize_filename_part('a/b:c*?"<>|'), "a_b_c")
        self.assertEqual(sync_catalog._sanitize_filename_part("CON"), "未命名")
        self.assertEqual(sync_catalog._sanitize_filename_part("   ...  "), "未命名")

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            media = root / "media"
            routes = root / "routes"
            (media / "clips").mkdir(parents=True)
            routes.mkdir()
            (media / "clips" / "r1.mp4").write_bytes(b"MP4")
            (media / "clips" / "r2.mp4").write_bytes(b"MP4")

            # Pick two distinct roads (including potential unnamed roads)
            roads_iter = iter(self.catalog["roads_by_id"].values())
            road_a = next(roads_iter)
            road_b = next(roads_iter)

            def make_named(vid: str, road: dict, title: str, direction: str):
                r = make_route(self.catalog, vid)
                r["title"] = title
                seg = r["segments"][0]
                seg["road"] = {
                    "osm_id": road["osm_id"],
                    "part": road["part"],
                    "segment_key": road["segment_key"],
                    "road_name": "未命名",
                    "direction": direction,
                }
                seg["anchors"][0]["xy"] = [round(road["xy"][0][0], 1), round(road["xy"][0][1], 1)]
                return r

            r1 = make_named("vid-202612-col-01", road_a, "路一", "forward")
            r2 = make_named("vid-202612-col-02", road_b, "路二", "reverse")
            common.write_json_lf(routes / f"{r1['video_id']}.json", r1)
            common.write_json_lf(routes / f"{r2['video_id']}.json", r2)
            smap = root / "map.json"
            common.write_json_lf(smap, {
                "clips/r1.mp4": r1["video_id"],
                "clips/r2.mp4": r2["video_id"],
            })

            res = sync_catalog.sync_catalog(
                media_root=media,
                routes_dir=routes,
                source_map_path=smap,
                generated_date="2026-12-29",
            )
            self.assertEqual(res["road_total"], 2)
            road_dir = media / sync_catalog.ROADS_ARCHIVE_DIR
            files = sorted(p.name for p in road_dir.glob("*.md") if p.name != sync_catalog.ROADS_OVERVIEW_NAME)
            self.assertEqual(len(files), 2)
            self.assertTrue(all("未命名" not in name for name in files))
            overview_text = (road_dir / sync_catalog.ROADS_OVERVIEW_NAME).read_text(encoding="utf-8")
            for name in files:
                self.assertIn(sync_catalog._md_link(name), overview_text)

            # Stale fragment .md cleanup: dry-run previews DELETE, real run deletes only stale top-level .md
            stale_md = road_dir / "中心区_未命名道路_999999.md"
            keep_jpg = road_dir / "keep_photo.jpg"
            keep_mp4 = road_dir / "keep_clip.mp4"
            nested_dir = road_dir / "nested"
            nested_dir.mkdir()
            nested_md = nested_dir / "keep_nested.md"
            stale_md.write_text("old fragment\n", encoding="utf-8")
            keep_jpg.write_bytes(b"JPG")
            keep_mp4.write_bytes(b"MP4")
            nested_md.write_text("keep\n", encoding="utf-8")

            dry_buf = io.StringIO()
            with redirect_stdout(dry_buf):
                dry_code = sync_catalog.main([
                    "--media-root", str(media),
                    "--routes", str(routes),
                    "--source-map", str(smap),
                    "--dry-run",
                ])
            self.assertEqual(dry_code, 0)
            self.assertIn("DELETE:", dry_buf.getvalue())
            self.assertIn(stale_md.name, dry_buf.getvalue())
            self.assertTrue(stale_md.is_file())

            clean_res = sync_catalog.sync_catalog(
                media_root=media,
                routes_dir=routes,
                source_map_path=smap,
                generated_date="2026-12-29",
            )
            self.assertEqual(clean_res["deleted_total"], 1)
            self.assertFalse(stale_md.exists())
            self.assertTrue(keep_jpg.is_file())
            self.assertTrue(keep_mp4.is_file())
            self.assertTrue(nested_md.is_file())

            # Third run is fully idempotent with 0 creates/updates/deletes
            res_idem = sync_catalog.sync_catalog(
                media_root=media,
                routes_dir=routes,
                source_map_path=smap,
                generated_date="2026-12-29",
            )
            self.assertEqual(res_idem["deleted_total"], 0)
            self.assertEqual(res_idem["actions"].get("create", 0), 0)
            self.assertEqual(res_idem["actions"].get("update", 0), 0)

    def test_sync_catalog_source_contains_no_private_paths(self):
        base = Path(__file__).resolve().parent
        for fname in ("corridors.py", "sync_catalog.py", "render_daemon.py", "build.py"):
            src = (base / fname).read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"(?<![A-Za-z])[A-Za-z]:[/\\]", src), fname)
            self.assertNotIn("".join(("One", "Drive")), src, fname)


class CorridorTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = common.load_campus_catalog()
        cls.corridors, cls.seg_to_cid = corridors.build_corridors(cls.catalog)
        cls.by_id = {c["corridor_id"]: c for c in cls.corridors}

    def test_full_coverage_and_uniqueness(self):
        all_keys = {r["segment_key"] for r in self.catalog["roads"]}
        self.assertEqual(set(self.seg_to_cid.keys()), all_keys)
        all_osm = {r["osm_id"] for r in self.catalog["roads_by_id"].values()}
        covered_osm = {
            m["osm_id"] for c in self.corridors for m in c["members"]
        }
        self.assertEqual(len(all_osm), 606)
        self.assertEqual(covered_osm, all_osm)
        self.assertEqual(len(self.by_id), len(self.corridors))
        names = [c["name"] for c in self.corridors]
        self.assertEqual(len(set(names)), len(names))
        self.assertFalse(any("未命名" in name for name in names))

        # Every member lies within [0, total_m] and [0, 1]
        for c in self.corridors:
            total_m = c["total_m"]
            for m in c["members"]:
                self.assertGreaterEqual(m["s0_m"], 0.0)
                self.assertLessEqual(m["s0_m"], m["s1_m"])
                self.assertLessEqual(m["s1_m"], total_m)
                self.assertGreaterEqual(m["u0"], 0.0)
                self.assertLessEqual(m["u0"], m["u1"])
                self.assertLessEqual(m["u1"], 1.0)
            self.assertTrue(len(c["junctions"]) >= 0)
            for j in c["junctions"]:
                self.assertIn(j["target_kind"], {"main", "branch"})
                self.assertNotEqual(j["target_corridor_id"], c["corridor_id"])

    def test_zijing_merged_without_dual_lane_double_counting(self):
        matches = [c for c in self.corridors if c["name"] == "紫荆路（含紫荆桥）"]
        self.assertEqual(len(matches), 1)
        zj = matches[0]
        self.assertEqual(zj["kind"], "main")
        logical_ids = {m["osm_id"] for m in zj["members"]}
        self.assertEqual(len(logical_ids), 11)
        self.assertEqual(len(zj["members"]), 12)
        # Physical single-line length West->East (~1.62 km), never double-counted (~2.56 km)
        self.assertGreater(zj["total_m"], 1550.0)
        self.assertLess(zj["total_m"], 1750.0)
        # Verify spine goes West -> East
        self.assertLess(zj["spine_xy"][0][0], zj["spine_xy"][-1][0])
        # Verify reversed flags on opposite one-way carriageway segments
        by_key = {m["segment_key"]: m for m in zj["members"]}
        self.assertFalse(by_key["roads:188244779:0"]["reversed"])
        self.assertTrue(by_key["roads:853584765:0"]["reversed"])
        self.assertTrue(any(m["dual_lane"] for m in zj["members"]))
        self.assertTrue(by_key["context_roads:188244784:0"]["s1_m"] > 1620.0)
        # Main junctions deduplicated within 25m per target corridor
        by_target: dict[str, list[float]] = {}
        for j in zj["junctions"]:
            by_target.setdefault(j["target_corridor_id"], []).append(j["s_m"])
        for ss in by_target.values():
            for a, b in zip(ss, ss[1:]):
                self.assertGreater(b - a, corridors.JUNCTION_DEDUP_M)
        # Expect real major cross-roads along Zijing
        main_target_names = {
            j["target_name"] for j in zj["junctions"] if j["target_kind"] == "main"
        }
        self.assertIn("丁颖南路", main_target_names)
        self.assertIn("华农泰山一路", main_target_names)
        self.assertIn("华农泰山二路", main_target_names)

    def test_dingying_and_isolated_same_name_splits(self):
        dy = [c for c in self.corridors if c["name"] == "丁颖南路"]
        self.assertEqual(len(dy), 1)
        self.assertEqual(len({m["osm_id"] for m in dy[0]["members"]}), 3)

        yuehan = [
            c for c in self.corridors
            if c["kind"] == "main" and c["name"].startswith("粤汉路")
        ]
        self.assertEqual(len(yuehan), 2)

        yuezhou = [
            c for c in self.corridors
            if c["kind"] == "main" and c["name"].startswith("岳洲路")
        ]
        self.assertEqual(len(yuezhou), 4)

    def test_campus_map_includes_corridors_and_counts(self):
        campus = build.build_campus_map(self.catalog)
        self.assertIn("corridors", campus)
        counts = campus["meta"]["counts"]
        self.assertEqual(counts["corridors_total"], len(campus["corridors"]))
        self.assertEqual(
            counts["corridors_main"] + counts["corridors_branch"],
            counts["corridors_total"],
        )
        for road in campus["roads"]:
            self.assertIn("corridor_id", road)
            self.assertEqual(road["corridor_id"], self.seg_to_cid[road["segment_key"]])

    def test_closed_loops_poyang_tail_and_orthogonal_branch_spans(self):
        # 1) All 6 single-member closed loops preserve full [0, total_m] span.
        loop_ids = (
            "branch-857432463",
            "branch-855268102",
            "branch-614119151",
            "branch-188244770",
            "branch-693487416",
            "branch-205482909",
        )
        for cid in loop_ids:
            with self.subTest(corridor_id=cid):
                corr = self.by_id[cid]
                self.assertGreater(corr["total_m"], 2.0)
                self.assertEqual(len(corr["members"]), 1)
                m = corr["members"][0]
                self.assertEqual(m["s0_m"], 0.0)
                self.assertEqual(m["s1_m"], corr["total_m"])
                self.assertEqual(m["u0"], 0.0)
                self.assertEqual(m["u1"], 1.0)
                self.assertFalse(m["reversed"])
        self.assertGreater(self.by_id["branch-855268102"]["total_m"], 45.0)
        self.assertGreater(self.by_id["branch-614119151"]["total_m"], 380.0)

        # 2) Poyang Road tail roads:865860598:0 stays on spine with real ~9.5m span.
        poyang = self.by_id["main-614119182"]
        py_members = {m["segment_key"]: m for m in poyang["members"]}
        tail = py_members["roads:865860598:0"]
        tail_span = round(tail["s1_m"] - tail["s0_m"], 1)
        self.assertGreaterEqual(tail_span, 9.0)
        self.assertLessEqual(tail_span, 10.0)
        self.assertFalse(tail["dual_lane"])
        self.assertFalse(any(m["dual_lane"] for m in poyang["members"]))

        # 3) Orthogonal branch roads:969710190:0 is not compressed (< 50m).
        cid_969 = self.seg_to_cid["roads:969710190:0"]
        corr_969 = self.by_id[cid_969]
        m_969 = next(m for m in corr_969["members"] if m["segment_key"] == "roads:969710190:0")
        span_969 = round(m_969["s1_m"] - m_969["s0_m"], 1)
        self.assertGreaterEqual(span_969, 50.0)
        self.assertAlmostEqual(span_969, 173.8, delta=0.5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
