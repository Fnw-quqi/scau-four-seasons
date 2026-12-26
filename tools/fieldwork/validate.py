# SPDX-License-Identifier: MIT
"""五山实拍 L1 路书的确定性 Schema、语义、夜景防致幻与隐私门禁。"""

from __future__ import annotations

import argparse
import math
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import common


ROOT_REQUIRED = {
    "schema_version", "video_id", "title", "captured_month", "duration_sec",
    "districts", "capture_mode", "overall_quality", "review_status",
    "segments", "sources_and_license",
}
ROOT_ALLOWED = ROOT_REQUIRED | {"gps_anchor_note", "time_of_day"}
SEGMENT_REQUIRED = {
    "seg_idx", "t_start", "t_end", "road", "quality", "night_degraded",
    "visible_buildings", "permanent_summary", "observations", "anchors",
    "review_status",
}
SEGMENT_ALLOWED = SEGMENT_REQUIRED | {"time_of_day", "rating"}
ROAD_REQUIRED = {"osm_id", "part", "segment_key", "road_name", "direction"}
ROAD_ALLOWED = set(ROAD_REQUIRED)
BUILDING_REQUIRED = {"building_id", "name", "side", "certainty"}
BUILDING_ALLOWED = set(BUILDING_REQUIRED)
OBSERVATION_REQUIRED = {"category", "detail", "certainty", "basis", "permanence"}
OBSERVATION_ALLOWED = OBSERVATION_REQUIRED | {"t_sec"}
ANCHOR_REQUIRED = {"t_sec", "xy", "label", "certainty"}
ANCHOR_ALLOWED = ANCHOR_REQUIRED | {"rating", "scenery_note"}
SOURCES_REQUIRED = {"road_basis", "license"}
SOURCES_ALLOWED = set(SOURCES_REQUIRED)

PATH_RULES = (
    (re.compile(r"(?<![A-Za-z])[A-Za-z]:[\\/]"), "本机盘符路径"),
    (re.compile(r"/(?:Users|home)/", re.IGNORECASE), "本机用户目录"),
    (re.compile(r"OneDrive", re.IGNORECASE), "OneDrive 本机路径"),
    (re.compile(r"review[/\\]fieldwork_local", re.IGNORECASE), "本机私密素材目录"),
    (re.compile(r"VID_[0-9]{8}_[0-9]{6}"), "原始视频文件名"),
)
GPS_RULES = (
    (re.compile(r"(?<!\d)113\.\d{3,}"), "原始经度"),
    (re.compile(r"(?<!\d)23\.\d{3,}"), "原始纬度"),
    (re.compile(r"[+-]23\.\d+[+-]113\.\d+"), "ISO 6709 原始定位"),
)
DEVICE_RULES = (
    (re.compile(r"iPhone\s*\d", re.IGNORECASE), "手机设备指纹"),
    (re.compile(r"Xiaomi\s*\d", re.IGNORECASE), "手机设备指纹"),
    (re.compile(r"(?<![A-Za-z0-9])HUAWEI(?![A-Za-z0-9])", re.IGNORECASE), "手机设备指纹"),
    (re.compile(r"(?<![A-Za-z0-9])OPPO(?![A-Za-z0-9])", re.IGNORECASE), "手机设备指纹"),
    (re.compile(r"(?<![A-Za-z0-9])vivo(?![A-Za-z0-9])", re.IGNORECASE), "手机设备指纹"),
    (re.compile(r"com\.apple\.quicktime\.make", re.IGNORECASE), "QuickTime 设备标签"),
    (re.compile(r"(?<![A-Za-z0-9])IMEI(?![A-Za-z0-9])", re.IGNORECASE), "设备序列号"),
)
PLATE_RE = re.compile(
    r"[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼]"
    r"[A-Z][·•.\-\s]?[A-Z0-9]{5,6}",
    re.IGNORECASE,
)
PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
STUDENT_RE = re.compile(r"(?<!\d)20[12]\d{9}(?!\d)")
GPS_FIELD_NAMES = {"lat", "lon", "lng", "gps_raw"}
NIGHT_QUALITIES = {"night", "backlight_shaky"}


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def _is_text(value) -> bool:
    return isinstance(value, str) and bool(re.search(r"\S", value))


def _add(errors: list[str], path: str, message: str) -> None:
    errors.append(f"{path}: {message}" if path else message)


def _check_object(value, path: str, required, allowed, errors: list[str]) -> bool:
    if not isinstance(value, dict):
        _add(errors, path, "必须是对象")
        return False
    for key in value:
        if key not in allowed:
            _add(errors, f"{path}.{key}" if path else str(key), "不允许的字段")
    for key in required:
        if key not in value:
            _add(errors, f"{path}.{key}" if path else str(key), "缺少必填字段")
    return True


def _validate_month(value, path: str, errors: list[str]) -> None:
    if not isinstance(value, str) or not common.CAPTURED_MONTH_RE.match(value):
        _add(errors, path, "必须为 YYYY-MM 或 YYYY-MM-DD")


def _validate_road(road, path: str, catalog: dict, errors: list[str]) -> None:
    if not _check_object(road, path, ROAD_REQUIRED, ROAD_ALLOWED, errors):
        return
    osm_id = road.get("osm_id")
    part = road.get("part")
    segment_key = road.get("segment_key")
    direction = road.get("direction")
    if not _is_int(osm_id) or osm_id < 1:
        _add(errors, f"{path}.osm_id", "必须为不小于 1 的整数")
    if not _is_int(part) or part < 0:
        _add(errors, f"{path}.part", "必须为不小于 0 的整数")
    if (not isinstance(segment_key, str)
            or not re.fullmatch(r"(?:roads|context_roads):[1-9][0-9]*:(?:0|[1-9][0-9]*)",
                                segment_key)):
        _add(errors, f"{path}.segment_key", "格式必须为 layer:osm_id:part")
    if not _is_text(road.get("road_name")):
        _add(errors, f"{path}.road_name", "必须为非空文本")
    if direction not in {"forward", "reverse", "stationary"}:
        _add(errors, f"{path}.direction", "必须为 forward/reverse/stationary")
    if _is_int(osm_id) and osm_id not in catalog["roads_by_id"]:
        _add(errors, f"{path}.osm_id", f"底图中不存在该主责道路 {osm_id}")
    if isinstance(segment_key, str):
        record = catalog["roads_by_key"].get(segment_key)
        if record is None:
            _add(errors, f"{path}.segment_key", f"底图中不存在折线段 {segment_key}")
        else:
            if _is_int(osm_id) and record["osm_id"] != osm_id:
                _add(errors, f"{path}.osm_id", "与 segment_key 中的 osm_id 不一致")
            if _is_int(part) and record["part"] != part:
                _add(errors, f"{path}.part", "与 segment_key 中的 part 不一致")


def _validate_visible_building(item, path: str, catalog: dict,
                               errors: list[str]) -> None:
    if not _check_object(item, path, BUILDING_REQUIRED, BUILDING_ALLOWED, errors):
        return
    building_id = item.get("building_id")
    if (not isinstance(building_id, str)
            or not re.fullmatch(r"[A-Z]{2}-[0-9]{3}", building_id)):
        _add(errors, f"{path}.building_id", "格式必须为 XX-000")
    elif building_id not in catalog["buildings_index"]:
        _add(errors, f"{path}.building_id", f"登记楼栋中不存在 {building_id}")
    if not _is_text(item.get("name")):
        _add(errors, f"{path}.name", "必须为非空文本")
    if item.get("side") not in common.VALID_SIDES:
        _add(errors, f"{path}.side", "必须为 left/right/front/back/inside")
    if item.get("certainty") not in common.VALID_CERTAINTIES:
        _add(errors, f"{path}.certainty", "必须为 observed/estimated/unreadable")


def _validate_observation(item, path: str, t_start, t_end,
                          errors: list[str], warnings: list[str]) -> None:
    if not _check_object(item, path, OBSERVATION_REQUIRED, OBSERVATION_ALLOWED, errors):
        return
    category = item.get("category")
    certainty = item.get("certainty")
    basis = item.get("basis")
    if category not in common.VALID_OBSERVATION_CATEGORIES:
        _add(errors, f"{path}.category", f"未知观察类别 {category!r}")
    if not _is_text(item.get("detail")):
        _add(errors, f"{path}.detail", "必须为非空文本")
    if certainty not in common.VALID_CERTAINTIES:
        _add(errors, f"{path}.certainty", "必须为 observed/estimated/unreadable")
    if basis not in common.VALID_BASES:
        _add(errors, f"{path}.basis", "必须为 video_frame/map/visual_estimate/occluded_or_dark")
    if item.get("permanence") not in common.VALID_PERMANENCES:
        _add(errors, f"{path}.permanence", "必须为 permanent/temp")
    t_sec = item.get("t_sec")
    if "t_sec" in item and (not _is_number(t_sec) or t_sec < 0):
        _add(errors, f"{path}.t_sec", "必须为非负有限数字")
    if certainty == "observed":
        if not _is_number(t_sec):
            _add(errors, f"{path}.t_sec", "observed 观察必须填写关键帧 t_sec")
        if basis != "video_frame":
            _add(errors, f"{path}.basis", "observed 观察的 basis 必须为 video_frame")
    if certainty == "estimated" and basis not in {"map", "visual_estimate"}:
        _add(errors, f"{path}.basis", "estimated 观察的 basis 必须为 map/visual_estimate")
    if (_is_number(t_sec) and _is_number(t_start) and _is_number(t_end)
            and not (t_start <= t_sec <= t_end)):
        warnings.append(f"{path}.t_sec: 关键帧秒数不在本段 [{t_start}, {t_end}] 内")


def _validate_anchor(item, path: str, duration, duration_ok: bool,
                     errors: list[str]) -> None:
    if not _check_object(item, path, ANCHOR_REQUIRED, ANCHOR_ALLOWED, errors):
        return
    t_sec = item.get("t_sec")
    if not _is_number(t_sec) or t_sec < 0:
        _add(errors, f"{path}.t_sec", "必须为非负有限数字")
    elif duration_ok and t_sec > duration + 1e-9:
        _add(errors, f"{path}.t_sec", f"超出视频时长 {duration}")
    xy = item.get("xy")
    if not isinstance(xy, list) or len(xy) != 2:
        _add(errors, f"{path}.xy", "必须为两个数字组成的数组")
    elif not all(_is_number(value) for value in xy):
        _add(errors, f"{path}.xy", "必须为两个有限数字")
    elif not common.is_campus_xy(xy):
        _add(errors, f"{path}.xy", "必须为校园平面米制坐标，禁止原始经纬度")
    if not _is_text(item.get("label")):
        _add(errors, f"{path}.label", "必须为非空文本")
    if item.get("certainty") not in common.VALID_CERTAINTIES:
        _add(errors, f"{path}.certainty", "必须为 observed/estimated/unreadable")
    if "rating" in item and item.get("rating") not in common.VALID_RATINGS:
        _add(errors, f"{path}.rating", "必须为 excellent/good/fair/poor")
    if "scenery_note" in item:
        scenery_note = item.get("scenery_note")
        if not _is_text(scenery_note):
            _add(errors, f"{path}.scenery_note", "必须为非空文本")
        elif len(scenery_note) > 120:
            _add(errors, f"{path}.scenery_note", "不得超过 120 字")


def _validate_segment(segment, path: str, duration, duration_ok: bool,
                      catalog: dict, errors: list[str], warnings: list[str]) -> None:
    if not _check_object(segment, path, SEGMENT_REQUIRED, SEGMENT_ALLOWED, errors):
        return
    seg_idx = segment.get("seg_idx")
    t_start = segment.get("t_start")
    t_end = segment.get("t_end")
    if not _is_int(seg_idx) or seg_idx < 0:
        _add(errors, f"{path}.seg_idx", "必须为不小于 0 的整数")
    if not _is_number(t_start) or t_start < 0:
        _add(errors, f"{path}.t_start", "必须为非负有限数字")
    if not _is_number(t_end) or t_end <= 0:
        _add(errors, f"{path}.t_end", "必须为正数")
    if _is_number(t_start) and _is_number(t_end):
        if not t_start < t_end:
            _add(errors, f"{path}.t_start", "必须小于 t_end")
        if duration_ok and t_end > duration + 1e-9:
            _add(errors, f"{path}.t_end", f"超出视频时长 {duration}")
    road = segment.get("road")
    if road is not None:
        _validate_road(road, f"{path}.road", catalog, errors)
    quality = segment.get("quality")
    if quality not in common.VALID_SEGMENT_QUALITIES:
        _add(errors, f"{path}.quality", "必须为 day_clear/backlight_shaky/night")
    if "time_of_day" in segment:
        seg_tod = segment.get("time_of_day")
        if seg_tod not in common.VALID_TIMES_OF_DAY:
            _add(errors, f"{path}.time_of_day", "必须为 day/night")
        elif quality in common.VALID_SEGMENT_QUALITIES:
            expected_tod = "night" if quality == "night" else "day"
            if seg_tod != expected_tod:
                _add(
                    errors, f"{path}.time_of_day",
                    f"与 quality={quality} 不一致，应为 {expected_tod}",
                )
    if "rating" in segment:
        seg_rating = segment.get("rating")
        if seg_rating not in common.VALID_RATINGS:
            _add(errors, f"{path}.rating", "必须为 excellent/good/fair/poor")
        elif seg_rating == "excellent" and (
            quality == "night" or segment.get("time_of_day") == "night"
        ):
            warnings.append(
                f"{path}.rating: 夜景段评为 excellent，"
                "请确认夜景暗部与周边细节是否确实近距离照明清晰"
            )
    night_degraded = segment.get("night_degraded")
    if not isinstance(night_degraded, bool):
        _add(errors, f"{path}.night_degraded", "必须为布尔值")
    elif quality in NIGHT_QUALITIES and night_degraded is not True:
        _add(errors, f"{path}.night_degraded", f"quality={quality} 时必须为 true")
    if not isinstance(segment.get("permanent_summary"), str):
        _add(errors, f"{path}.permanent_summary", "必须为字符串")
    elif len(segment["permanent_summary"]) > 200:
        _add(errors, f"{path}.permanent_summary", "不得超过 200 字")
    if segment.get("review_status") not in common.VALID_REVIEW_STATUSES:
        _add(errors, f"{path}.review_status", "必须为 unverified/human_verified")
    buildings = segment.get("visible_buildings")
    if not isinstance(buildings, list):
        _add(errors, f"{path}.visible_buildings", "必须为数组")
    else:
        for index, item in enumerate(buildings):
            _validate_visible_building(
                item, f"{path}.visible_buildings[{index}]", catalog, errors)
    observations = segment.get("observations")
    if not isinstance(observations, list):
        _add(errors, f"{path}.observations", "必须为数组")
        observations = []
    else:
        for index, item in enumerate(observations):
            _validate_observation(
                item, f"{path}.observations[{index}]", t_start, t_end, errors, warnings)
    anchors = segment.get("anchors")
    if not isinstance(anchors, list) or not anchors:
        _add(errors, f"{path}.anchors", "必须为非空数组")
    else:
        previous_t = None
        for index, item in enumerate(anchors):
            _validate_anchor(
                item, f"{path}.anchors[{index}]", duration, duration_ok, errors)
            if not isinstance(item, dict):
                continue
            anchor_t = item.get("t_sec")
            if not _is_number(anchor_t):
                continue
            if (_is_number(t_start) and _is_number(t_end)
                    and not (t_start <= anchor_t <= t_end)):
                _add(
                    errors, f"{path}.anchors[{index}].t_sec",
                    f"必须落在本段 [{t_start}, {t_end}] 内")
            if previous_t is not None and anchor_t < previous_t:
                _add(errors, f"{path}.anchors[{index}].t_sec", "不得小于上一锚点")
            previous_t = anchor_t
    if quality in NIGHT_QUALITIES:
        for index, item in enumerate(observations):
            if not isinstance(item, dict):
                continue
            restricted = item.get("category") in common.NIGHT_RESTRICTED_CATEGORIES
            certainty = item.get("certainty")
            if restricted and certainty != "unreadable":
                _add(
                    errors, f"{path}.observations[{index}].certainty",
                    f"{quality} 段禁止 {certainty} 细部；受限细部须标 unreadable")


def _scan_text(text: str, path: str, errors: list[str]) -> None:
    for pattern, label in PATH_RULES:
        if pattern.search(text):
            _add(errors, path, f"隐私门禁命中{label}")
    for pattern, label in GPS_RULES:
        if pattern.search(text):
            _add(errors, path, f"隐私门禁命中{label}")
    for pattern, label in DEVICE_RULES:
        if pattern.search(text):
            _add(errors, path, f"隐私门禁命中{label}")
    if PLATE_RE.search(text):
        _add(errors, path, "隐私门禁命中中国车牌")
    if PHONE_RE.search(text):
        _add(errors, path, "隐私门禁命中手机号")
    if STUDENT_RE.search(text):
        _add(errors, path, "隐私门禁命中 12 位学号")


def _scan_privacy(value, path: str, errors: list[str]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            child = f"{path}.{key}" if path else str(key)
            if str(key).lower() in GPS_FIELD_NAMES:
                _add(errors, child, "隐私门禁命中原始 GPS 字段名")
            _scan_text(str(key), child, errors)
            _scan_privacy(item, child, errors)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _scan_privacy(item, f"{path}[{index}]", errors)
    elif isinstance(value, str):
        _scan_text(value, path, errors)


def validate_route(data, catalog=None) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    warnings: list[str] = []
    if catalog is None:
        catalog = common.load_campus_catalog()
    if not isinstance(data, dict):
        return ["根: 必须是对象"], warnings
    _check_object(data, "", ROOT_REQUIRED, ROOT_ALLOWED, errors)
    schema_version = data.get("schema_version")
    if not _is_int(schema_version) or schema_version != 1:
        _add(errors, "schema_version", "必须为整数 1")
    video_id = data.get("video_id")
    if not isinstance(video_id, str) or not common.VIDEO_ID_RE.match(video_id):
        _add(errors, "video_id", "必须匹配 vid-YYMMDD-小写短横线标识")
    title = data.get("title")
    if not isinstance(title, str):
        _add(errors, "title", "必须为字符串")
    elif not 4 <= len(title) <= 60:
        _add(errors, "title", "长度必须为 4–60 字")
    _validate_month(data.get("captured_month"), "captured_month", errors)
    duration = data.get("duration_sec")
    duration_ok = False
    if not _is_number(duration):
        _add(errors, "duration_sec", "必须为有限数字")
    elif duration <= 0:
        _add(errors, "duration_sec", "必须大于 0")
    else:
        duration_ok = True
        if abs(duration * 10 - round(duration * 10)) > 1e-6:
            _add(errors, "duration_sec", "必须为 0.1 的倍数")
    districts = data.get("districts")
    if not isinstance(districts, list):
        _add(errors, "districts", "必须为数组")
    elif not districts:
        _add(errors, "districts", "不得为空")
    else:
        seen = set()
        for index, district in enumerate(districts):
            path = f"districts[{index}]"
            if not isinstance(district, str) or district not in common.VALID_DISTRICTS:
                _add(errors, path, f"未知片区 {district!r}")
            elif district in seen:
                _add(errors, path, "片区重复")
            else:
                seen.add(district)
    if data.get("capture_mode") not in common.VALID_CAPTURE_MODES:
        _add(errors, "capture_mode", "必须为 walk/bike/fixed_pan/mixed")
    if "time_of_day" in data and data.get("time_of_day") not in common.VALID_ROUTE_TIMES_OF_DAY:
        _add(errors, "time_of_day", "必须为 day/night/mixed")
    if data.get("overall_quality") not in common.VALID_OVERALL_QUALITIES:
        _add(errors, "overall_quality", "必须为 day_clear/backlight_shaky/night/mixed")
    if data.get("review_status") not in common.VALID_REVIEW_STATUSES:
        _add(errors, "review_status", "必须为 unverified/human_verified")
    if "gps_anchor_note" in data:
        note = data["gps_anchor_note"]
        if not isinstance(note, str):
            _add(errors, "gps_anchor_note", "必须为字符串")
        elif re.search(r"(?<!\d)(?:113|23)\.[0-9]{3,}", note):
            _add(errors, "gps_anchor_note", "不得包含原始经纬度")
    segments = data.get("segments")
    if not isinstance(segments, list) or not segments:
        _add(errors, "segments", "必须为非空数组")
    else:
        previous_start = None
        for index, segment in enumerate(segments):
            path = f"segments[{index}]"
            _validate_segment(
                segment, path, duration, duration_ok, catalog, errors, warnings)
            if not isinstance(segment, dict):
                continue
            seg_idx = segment.get("seg_idx")
            if _is_int(seg_idx) and seg_idx != index:
                _add(errors, f"{path}.seg_idx", f"必须连续递增，应为 {index}")
            t_start = segment.get("t_start")
            if _is_number(t_start):
                if previous_start is not None and t_start < previous_start - 1e-9:
                    _add(errors, f"{path}.t_start", "不得小于上一段的 t_start")
                previous_start = t_start
        if ("time_of_day" in data
                and data.get("time_of_day") in common.VALID_ROUTE_TIMES_OF_DAY):
            actual_tods = {
                common.infer_segment_time_of_day(seg)
                for seg in segments
                if isinstance(seg, dict) and (
                    seg.get("time_of_day") in common.VALID_TIMES_OF_DAY
                    or seg.get("quality") in common.VALID_SEGMENT_QUALITIES
                )
            }
            if actual_tods:
                expected_route_tod = (
                    "mixed" if len(actual_tods) > 1 else next(iter(actual_tods))
                )
                if data["time_of_day"] != expected_route_tod:
                    _add(
                        errors, "time_of_day",
                        f"与各段实际时段集合不一致，应为 {expected_route_tod}",
                    )
    sources = data.get("sources_and_license")
    if _check_object(sources, "sources_and_license", SOURCES_REQUIRED,
                     SOURCES_ALLOWED, errors):
        if not _is_text(sources.get("road_basis")):
            _add(errors, "sources_and_license.road_basis", "必须为非空文本")
        if sources.get("license") != "CC-BY-4.0":
            _add(errors, "sources_and_license.license", "必须为 CC-BY-4.0")
    if data.get("review_status") == "human_verified" and isinstance(segments, list):
        for index, segment in enumerate(segments):
            if isinstance(segment, dict) and segment.get("review_status") == "unverified":
                warnings.append(
                    f"segments[{index}].review_status: 路线已人工复核但片段仍未复核")
    _scan_privacy(data, "", errors)
    return errors, warnings


def _route_files(routes_path) -> list[Path]:
    path = Path(routes_path)
    if path.is_file():
        return [path]
    if path.is_dir():
        return sorted(path.glob("*.json"))
    return []


def validate_routes_dir(routes_path, catalog=None) -> tuple[list[str], list[str]]:
    catalog = catalog or common.load_campus_catalog()
    path = Path(routes_path)
    errors: list[str] = []
    warnings: list[str] = []
    if not path.exists():
        warnings.append(f"{path}: 路书路径不存在，按空集合处理")
        return errors, warnings
    seen: dict[str, Path] = {}
    for file_path in _route_files(path):
        try:
            data = common.load_json_strict(file_path)
        except Exception as exc:
            errors.append(f"{file_path}: 无法解析 JSON：{exc}")
            continue
        if isinstance(data, dict):
            video_id = data.get("video_id")
            if isinstance(video_id, str):
                if file_path.stem != video_id:
                    errors.append(f"{file_path}: video_id 与文件名不一致 {video_id}")
                if video_id in seen:
                    errors.append(
                        f"{file_path}: video_id 重复，已出现在 {seen[video_id]}")
                else:
                    seen[video_id] = file_path
        route_errors, route_warnings = validate_route(data, catalog)
        errors.extend(f"{file_path}: {message}" for message in route_errors)
        warnings.extend(f"{file_path}: {message}" for message in route_warnings)
    return errors, warnings


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="校验五山实拍 L1 公开路书")
    parser.add_argument(
        "--routes",
        default=str(common.REPO_ROOT / "docs/progress/fieldwork/routes"),
        help="路书 JSON 文件或目录",
    )
    parser.add_argument(
        "--strict-warnings", action="store_true", help="将警告升级为错误")
    args = parser.parse_args(argv)
    try:
        catalog = common.load_campus_catalog()
    except Exception as exc:
        print(f"ERROR 底图目录读取失败: {exc}", file=sys.stderr)
        return 1
    files = _route_files(args.routes)
    errors, warnings = validate_routes_dir(args.routes, catalog)
    if args.strict_warnings:
        errors = errors + [f"警告升级: {message}" for message in warnings]
    for message in errors:
        print(f"ERROR {message}")
    for message in warnings:
        print(f"WARN {message}")
    print(f"校验完成：{len(files)} 个文件，{len(errors)} 错误，{len(warnings)} 警告")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
