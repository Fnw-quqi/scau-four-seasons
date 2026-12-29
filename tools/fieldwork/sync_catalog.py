# SPDX-License-Identifier: MIT
"""同步本机校园实拍素材库的人类可读总台账与逐片 Markdown 侧记卡。"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime
import os
from pathlib import Path, PurePosixPath
import re
import sys
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))

import common
import corridors


VIDEO_EXTS = frozenset({".mp4", ".mov", ".mkv", ".avi", ".m4v"})
PHOTO_EXTS = frozenset({".jpg", ".jpeg", ".png", ".webp", ".heic"})
ROADS_ARCHIVE_DIR = "按道路整理（AI维护）"
ROADS_OVERVIEW_NAME = "道路实拍索引总览.md"
SKIP_DIR_NAMES = frozenset({
    "__pycache__", "@eaDir", "$RECYCLE.BIN",
    ROADS_ARCHIVE_DIR, "网页预览素材包（AI维护）", "L2精抽档案（AI维护）",
})
_INVALID_WIN_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WIN_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)
_DIRECTION_ORDER = {"forward": 0, "reverse": 1, "stationary": 2}

CAPTURE_MODE_LABELS = {
    "walk": "步行手持",
    "bike": "骑行",
    "fixed_pan": "定点环拍",
    "mixed": "混合拍摄",
}
TIME_OF_DAY_LABELS = {
    "day": "白天",
    "night": "夜景",
    "mixed": "日夜混合",
}
QUALITY_LABELS = {
    "day_clear": "白天清晰",
    "backlight_shaky": "逆光/晃动",
    "night": "夜景",
    "mixed": "混合画质",
}
RATING_LABELS = {
    "excellent": "很好",
    "good": "好",
    "fair": "中",
    "poor": "差",
}
DIRECTION_LABELS = {
    "forward": "顺向",
    "reverse": "逆向",
    "stationary": "原地",
}
REVIEW_STATUS_LABELS = {
    "unverified": "待人工核验",
    "human_verified": "已人工核验",
}
SIDE_LABELS = {
    "left": "左",
    "right": "右",
    "front": "前",
    "back": "后",
    "inside": "内",
}
OBS_CATEGORY_LABELS = {
    "road_surface": "路面铺装",
    "building_mass": "建筑体量",
    "entrance": "出入口",
    "elevation": "高差坡道",
    "lighting": "照明路灯",
    "greenery": "行道树/绿化",
    "roadside_facility": "路侧设施",
    "signage": "标识标牌",
    "material": "材质细部",
    "railing_count": "栏杆计数",
    "tree_species": "树种",
}
DOSSIER_VIDEO_RE = re.compile(r"(vid-[0-9]{6}-[a-z0-9-]{2,40})")


def _normalize_relpath(raw: str) -> str:
    text = str(raw).strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    text = text.lstrip("/")
    pure = PurePosixPath(text)
    if not text or pure.is_absolute() or ".." in pure.parts:
        raise ValueError(f"非法相对路径：{raw!r}")
    return pure.as_posix()


def _md_cell(text: str) -> str:
    if text is None:
        return "—"
    cleaned = re.sub(r"\s+", " ", str(text).strip())
    return cleaned.replace("|", "\\|") if cleaned else "—"


def _md_link(rel_posix: str) -> str:
    return quote(rel_posix, safe="/-._~")


def _format_size(num_bytes: int | None) -> str:
    if num_bytes is None or num_bytes < 0:
        return "—"
    if num_bytes >= 1024 ** 3:
        return f"{num_bytes / (1024 ** 3):.2f} GB"
    if num_bytes >= 1024 ** 2:
        return f"{num_bytes / (1024 ** 2):.1f} MB"
    if num_bytes >= 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes} B"


def _format_duration(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return "—"
    total = int(round(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _format_mmss(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    minutes, secs = divmod(total, 60)
    return f"{minutes:02d}:{secs:02d}"


def _format_mtime(ts: float | None) -> str:
    if ts is None:
        return "—"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def _load_routes(routes_dir: Path) -> dict[str, dict]:
    routes: dict[str, dict] = {}
    if not routes_dir.is_dir():
        return routes
    for path in sorted(routes_dir.glob("*.json")):
        data = common.load_json_strict(path)
        if not isinstance(data, dict):
            continue
        video_id = data.get("video_id")
        if isinstance(video_id, str) and video_id.strip():
            routes[video_id.strip()] = data
    return routes


def _load_source_map(path: Path | None, explicit: bool) -> dict[str, str]:
    if path is None:
        return {}
    if not path.is_file():
        if explicit:
            raise FileNotFoundError(f"找不到映射文件：{path}")
        return {}
    data = common.load_json_strict(path)
    if not isinstance(data, dict):
        raise ValueError(f"映射文件根节点必须是对象：{path}")
    raw_map = data.get("mappings") if isinstance(data.get("mappings"), dict) else data
    mappings: dict[str, str] = {}
    for key, value in raw_map.items():
        if key == "schema_version":
            continue
        rel = _normalize_relpath(key)
        if isinstance(value, str) and value.strip():
            vid = value.strip()
        elif isinstance(value, dict) and isinstance(value.get("video_id"), str):
            vid = value["video_id"].strip()
        else:
            raise ValueError(f"映射项无效：{key!r} -> {value!r}")
        mappings[rel] = vid
    return mappings


def _safe_local_file(local_dir: Path, relpath: str | None) -> bool:
    if not relpath or not isinstance(relpath, str):
        return False
    try:
        candidate = (local_dir / _normalize_relpath(relpath)).resolve()
        candidate.relative_to(local_dir.resolve())
    except ValueError:
        return False
    return candidate.is_file()


def _load_local_assets(local_dir: Path | None) -> dict:
    assets = {
        "manifest_videos": {},
        "l2_records": [],
        "l2_by_video": defaultdict(list),
    }
    if local_dir is None or not local_dir.is_dir():
        return assets

    manifest_path = local_dir / "manifest.local.json"
    if manifest_path.is_file():
        manifest = common.load_json_strict(manifest_path)
        videos = manifest.get("videos") if isinstance(manifest, dict) else None
        if isinstance(videos, dict):
            for vid, entry in videos.items():
                if not isinstance(entry, dict):
                    continue
                thumbs = entry.get("thumb_files")
                sheets = entry.get("contact_sheets")
                media_rel = entry.get("media_relpath")
                assets["manifest_videos"][vid] = {
                    "thumb_count": len(thumbs) if isinstance(thumbs, list) else 0,
                    "contact_sheet_count": len(sheets) if isinstance(sheets, list) else 0,
                    "media_relpath": media_rel if isinstance(media_rel, str) else None,
                    "has_proxy_video": _safe_local_file(local_dir, media_rel),
                    "duration_sec": entry.get("duration_sec")
                    if isinstance(entry.get("duration_sec"), (int, float))
                    else None,
                }

    l2_by_site: dict[str, dict] = {}
    frames_root = local_dir / "l2_frames"
    if frames_root.is_dir():
        for site_dir in sorted(p for p in frames_root.iterdir() if p.is_dir() and not p.name.startswith(".")):
            site_id = site_dir.name
            rec = l2_by_site.setdefault(site_id, {
                "site_id": site_id,
                "video_id": None,
                "start_sec": None,
                "end_sec": None,
                "frame_count": 0,
                "frames_dir_rel": f"l2_frames/{site_id}/",
                "has_dossier": False,
                "dossier_rel": None,
            })
            frames_json = site_dir / "frames.json"
            if frames_json.is_file():
                payload = common.load_json_strict(frames_json)
                if isinstance(payload, dict):
                    if isinstance(payload.get("video_id"), str):
                        rec["video_id"] = payload["video_id"]
                    if isinstance(payload.get("start_sec"), (int, float)):
                        rec["start_sec"] = float(payload["start_sec"])
                    if isinstance(payload.get("end_sec"), (int, float)):
                        rec["end_sec"] = float(payload["end_sec"])
                    if isinstance(payload.get("frame_count"), int):
                        rec["frame_count"] = payload["frame_count"]
                    elif isinstance(payload.get("frames"), list):
                        rec["frame_count"] = len(payload["frames"])
            if rec["frame_count"] == 0:
                rec["frame_count"] = sum(
                    1 for f in site_dir.iterdir()
                    if f.is_file() and f.suffix.lower() in PHOTO_EXTS
                )

    dossiers_root = local_dir / "l2_dossiers"
    if dossiers_root.is_dir():
        for md_path in sorted(p for p in dossiers_root.iterdir() if p.is_file() and p.suffix.lower() == ".md"):
            site_id = md_path.stem
            rec = l2_by_site.setdefault(site_id, {
                "site_id": site_id,
                "video_id": None,
                "start_sec": None,
                "end_sec": None,
                "frame_count": 0,
                "frames_dir_rel": None,
                "has_dossier": False,
                "dossier_rel": None,
            })
            rec["has_dossier"] = True
            rec["dossier_rel"] = f"l2_dossiers/{md_path.name}"
            if not rec["video_id"]:
                text = md_path.read_text(encoding="utf-8", errors="replace")
                match = DOSSIER_VIDEO_RE.search(text)
                if match:
                    rec["video_id"] = match.group(1)

    records = [l2_by_site[site_id] for site_id in sorted(l2_by_site)]
    assets["l2_records"] = records
    for rec in records:
        if rec["video_id"]:
            assets["l2_by_video"][rec["video_id"]].append(rec)
    return assets


def _scan_media_root(media_root: Path) -> tuple[list[dict], dict[str, int]]:
    if not media_root.is_dir():
        raise FileNotFoundError(f"素材库目录不存在：{media_root}")
    videos: list[dict] = []
    photo_counts: dict[str, int] = defaultdict(int)
    for current, dirnames, filenames in os.walk(media_root, followlinks=False):
        dirnames[:] = sorted(
            d for d in dirnames
            if not d.startswith(".") and d not in SKIP_DIR_NAMES
        )
        cur_path = Path(current)
        rel_dir_path = cur_path.relative_to(media_root)
        rel_dir = "." if str(rel_dir_path) == "." else rel_dir_path.as_posix()
        for name in sorted(filenames):
            if name.startswith("."):
                continue
            file_path = cur_path / name
            if file_path.is_symlink() or not file_path.is_file():
                continue
            ext = file_path.suffix.lower()
            if ext in VIDEO_EXTS:
                stat = file_path.stat()
                rel_posix = file_path.relative_to(media_root).as_posix()
                videos.append({
                    "path": file_path,
                    "rel_posix": rel_posix,
                    "rel_dir": rel_dir,
                    "name": name,
                    "stem": file_path.stem,
                    "ext_lower": ext.lstrip("."),
                    "size_bytes": stat.st_size,
                    "mtime": stat.st_mtime,
                })
            elif ext in PHOTO_EXTS:
                photo_counts[rel_dir] += 1
    videos.sort(key=lambda item: (item["rel_dir"], item["name"].casefold(), item["name"]))
    return videos, dict(photo_counts)


def _assign_sidecar_paths(videos: list[dict], media_root: Path, catalog_name: str) -> None:
    by_dir_stem: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for item in videos:
        by_dir_stem[(item["rel_dir"], item["stem"].casefold())].append(item)

    catalog_cf = catalog_name.casefold()
    used_names: dict[str, set[str]] = defaultdict(set)
    for item in videos:
        group = by_dir_stem[(item["rel_dir"], item["stem"].casefold())]
        default_name = f"{item['stem']}.md"
        needs_ext = len(group) > 1 or (
            item["rel_dir"] == "." and default_name.casefold() == catalog_cf
        )
        if needs_ext:
            candidate = f"{item['stem']}.{item['ext_lower']}.md"
            if candidate.casefold() in used_names[item["rel_dir"]]:
                raw_ext = item["path"].suffix.lstrip(".")
                candidate = f"{item['stem']}.{raw_ext}.md"
        else:
            candidate = default_name
        used_names[item["rel_dir"]].add(candidate.casefold())
        sidecar_path = item["path"].parent / candidate
        sidecar_rel = sidecar_path.relative_to(media_root).as_posix()
        item["sidecar_path"] = sidecar_path
        item["sidecar_rel"] = sidecar_rel
        item["sidecar_name"] = candidate


def _summarize_ratings(route: dict | None) -> tuple[Counter, str]:
    counts: Counter = Counter()
    if not route:
        return counts, "—"
    for seg in route.get("segments") or []:
        if isinstance(seg, dict):
            counts[common.infer_segment_rating(seg)] += 1
    parts = [
        f"{RATING_LABELS[key]}{counts[key]}"
        for key in common.VALID_RATINGS
        if counts.get(key)
    ]
    return counts, " / ".join(parts) if parts else "—"


def _extract_route_coverage(route: dict | None) -> dict:
    roads_named: list[str] = []
    roads_seen: set[str] = set()
    road_osm_ids: set[int] = set()
    road_seg_keys: set[str] = set()
    buildings: list[tuple[str, str]] = []
    buildings_seen: set[str] = set()
    has_offroad = False

    if route:
        for seg in route.get("segments") or []:
            if not isinstance(seg, dict):
                continue
            road = seg.get("road")
            if isinstance(road, dict):
                osm_id = road.get("osm_id")
                seg_key = road.get("segment_key")
                if isinstance(osm_id, int):
                    road_osm_ids.add(osm_id)
                if isinstance(seg_key, str) and seg_key:
                    road_seg_keys.add(seg_key)
                rname = str(road.get("road_name") or "").strip()
                if rname and rname != "未命名" and rname not in roads_seen:
                    roads_seen.add(rname)
                    roads_named.append(rname)
            else:
                has_offroad = True
            for bld in seg.get("visible_buildings") or []:
                if not isinstance(bld, dict):
                    continue
                bid = str(bld.get("building_id") or "").strip()
                bname = str(bld.get("name") or bid).strip()
                key = bid or bname
                if key and key not in buildings_seen:
                    buildings_seen.add(key)
                    buildings.append((bid, bname))

    return {
        "roads_named": roads_named,
        "road_osm_ids": road_osm_ids,
        "road_seg_keys": road_seg_keys,
        "buildings": buildings,
        "has_offroad": has_offroad,
    }


def _short_coverage_summary(cov: dict, has_route: bool) -> str:
    if not has_route:
        return "待入库建档"
    pieces: list[str] = []
    roads = cov["roads_named"]
    if roads:
        shown = "、".join(roads[:4])
        if len(roads) > 4:
            shown += f" 等{len(roads)}路"
        pieces.append(f"道路：{shown}")
    elif cov["road_osm_ids"]:
        pieces.append(f"未命名校道 {len(cov['road_osm_ids'])} 段")
    elif cov["has_offroad"]:
        pieces.append("场内/非登记轨迹")

    blds = [name for _, name in cov["buildings"]]
    if blds:
        shown = "、".join(blds[:3])
        if len(blds) > 3:
            shown += f" 等{len(blds)}栋"
        pieces.append(f"建筑：{shown}")
    return "；".join(pieces) if pieces else "—"


def _classify_entry(exists: bool, route: dict | None) -> tuple[str, str]:
    if not exists:
        return "missing", "⚠️ 原片缺失"
    if route is None:
        return "unindexed", "🆕 待入库"
    if route.get("review_status") == "human_verified":
        return "verified", "✅ 已人工核验"
    return "l1_unverified", "✅ 已标 L1（待人工核验）"


def _build_entries(
    scanned_videos: list[dict],
    source_map: dict[str, str],
    routes: dict[str, dict],
    local_assets: dict,
) -> list[dict]:
    entries: list[dict] = []
    matched_map_keys: set[str] = set()
    casefold_map: dict[str, list[str]] = defaultdict(list)
    for map_key in source_map:
        casefold_map[map_key.casefold()].append(map_key)

    for vid_file in scanned_videos:
        rel = vid_file["rel_posix"]
        map_key = None
        if rel in source_map:
            map_key = rel
        elif len(casefold_map.get(rel.casefold(), ())) == 1:
            map_key = casefold_map[rel.casefold()][0]
        video_id = source_map[map_key] if map_key else None
        if map_key:
            matched_map_keys.add(map_key)

        route = routes.get(video_id) if video_id else None
        manifest_entry = local_assets["manifest_videos"].get(video_id) if video_id else None
        l2_list = list(local_assets["l2_by_video"].get(video_id, ())) if video_id else []
        status_code, status_label = _classify_entry(True, route)
        rating_counts, rating_summary = _summarize_ratings(route)
        coverage = _extract_route_coverage(route)
        duration = None
        if route and isinstance(route.get("duration_sec"), (int, float)):
            duration = float(route["duration_sec"])
        elif manifest_entry and manifest_entry.get("duration_sec") is not None:
            duration = float(manifest_entry["duration_sec"])

        entries.append({
            "exists": True,
            "rel_posix": rel,
            "rel_dir": vid_file["rel_dir"],
            "name": vid_file["name"],
            "stem": vid_file["stem"],
            "size_bytes": vid_file["size_bytes"],
            "mtime": vid_file["mtime"],
            "sidecar_path": vid_file["sidecar_path"],
            "sidecar_rel": vid_file["sidecar_rel"],
            "sidecar_name": vid_file["sidecar_name"],
            "video_id": video_id,
            "route": route,
            "manifest": manifest_entry,
            "l2_records": l2_list,
            "status_code": status_code,
            "status_label": status_label,
            "duration_sec": duration,
            "rating_counts": rating_counts,
            "rating_summary": rating_summary,
            "coverage": coverage,
        })

    for map_key in sorted(source_map):
        if map_key in matched_map_keys:
            continue
        pure = PurePosixPath(map_key)
        rel_dir = "." if str(pure.parent) == "." else pure.parent.as_posix()
        video_id = source_map[map_key]
        route = routes.get(video_id)
        manifest_entry = local_assets["manifest_videos"].get(video_id)
        l2_list = list(local_assets["l2_by_video"].get(video_id, ()))
        status_code, status_label = _classify_entry(False, route)
        rating_counts, rating_summary = _summarize_ratings(route)
        coverage = _extract_route_coverage(route)
        duration = None
        if route and isinstance(route.get("duration_sec"), (int, float)):
            duration = float(route["duration_sec"])
        elif manifest_entry and manifest_entry.get("duration_sec") is not None:
            duration = float(manifest_entry["duration_sec"])
        entries.append({
            "exists": False,
            "rel_posix": map_key,
            "rel_dir": rel_dir,
            "name": pure.name,
            "stem": pure.stem,
            "size_bytes": None,
            "mtime": None,
            "sidecar_path": None,
            "sidecar_rel": None,
            "sidecar_name": None,
            "video_id": video_id,
            "route": route,
            "manifest": manifest_entry,
            "l2_records": l2_list,
            "status_code": status_code,
            "status_label": status_label,
            "duration_sec": duration,
            "rating_counts": rating_counts,
            "rating_summary": rating_summary,
            "coverage": coverage,
        })

    entries.sort(key=lambda item: (item["rel_dir"], item["name"].casefold(), item["name"]))
    return entries


def _format_mode_and_tod(route: dict | None) -> str:
    if not route:
        return "—"
    mode = CAPTURE_MODE_LABELS.get(route.get("capture_mode", ""), route.get("capture_mode", "—"))
    tod = TIME_OF_DAY_LABELS.get(common.infer_route_time_of_day(route), "—")
    return f"{mode} · {tod}"


def _format_districts(route: dict | None) -> str:
    if not route:
        return "—"
    names = [
        common.DISTRICT_ID_TO_NAME.get(d, d)
        for d in (route.get("districts") or [])
    ]
    return "、".join(names) if names else "—"


def _format_local_assets_summary(entry: dict) -> str:
    manifest = entry["manifest"]
    l2_records = entry["l2_records"]
    parts: list[str] = []
    if manifest:
        parts.append(f"缩略图 {manifest['thumb_count']} 张")
        parts.append(f"九宫格 {manifest['contact_sheet_count']} 张")
        if manifest["has_proxy_video"]:
            parts.append(f"代理视频已生成（`{manifest['media_relpath']}`）")
        elif manifest["media_relpath"]:
            parts.append("代理视频未就绪")
        else:
            parts.append("无代理视频")
    else:
        parts.append("未检测到 L1 本地辅助资产")

    if l2_records:
        l2_items = []
        for rec in l2_records:
            detail = f"{rec['frame_count']} 帧"
            if rec["has_dossier"]:
                detail += "，含建档笔记"
            l2_items.append(f"`{rec['site_id']}`（{detail}）")
        parts.append("关联 L2：" + "、".join(l2_items))
    else:
        parts.append("关联 L2：无")
    return "；".join(parts)


def _render_sidecar(entry: dict, catalog_name: str, generated_date: str) -> str:
    rel_dir = entry["rel_dir"]
    depth = 0 if rel_dir == "." else len(PurePosixPath(rel_dir).parts)
    back_rel = ("../" * depth) + catalog_name
    back_link = _md_link(back_rel)

    route = entry["route"]
    video_id = entry["video_id"]
    dir_label = "素材库根目录" if rel_dir == "." else f"`{rel_dir}/`"

    lines = [
        f"[← 返回{catalog_name[:-3] if catalog_name.endswith('.md') else catalog_name}]({back_link})",
        "",
        f"# {entry['stem']}",
        "",
        f"> 本文档由 `tools/fieldwork/sync_catalog.py` 于 {generated_date} 自动同步生成（不改原片、不进 Git）。",
        "",
        "## 基本档案",
        "",
        "| 项目 | 内容 |",
        "| --- | --- |",
        f"| 原视频名 | `{_md_cell(entry['name'])}`（位于 {dir_label}） |",
        f"| 文件体积 | {_format_size(entry['size_bytes'])} |",
        f"| 最后修改时间 | {_format_mtime(entry['mtime'])} |",
        f"| 处理状态 | {entry['status_label']} |",
        f"| 路书 ID | {f'`{video_id}`' if video_id else '未分配'} |",
        f"| 路线标题 | {_md_cell(route.get('title')) if route else '—'} |",
        f"| 覆盖片区 | {_format_districts(route)} |",
        f"| 视频时长 | {_format_duration(entry['duration_sec'])} |",
    ]

    if route:
        mode = CAPTURE_MODE_LABELS.get(route.get("capture_mode", ""), str(route.get("capture_mode") or "—"))
        tod = TIME_OF_DAY_LABELS.get(common.infer_route_time_of_day(route), "—")
        qual = QUALITY_LABELS.get(route.get("overall_quality", ""), str(route.get("overall_quality") or "—"))
        qual_text = f"{tod} · {qual}"
        if entry["rating_summary"] != "—":
            qual_text += f"（分段评级：{entry['rating_summary']}）"
        review = REVIEW_STATUS_LABELS.get(route.get("review_status", ""), str(route.get("review_status") or "—"))
    else:
        mode = "—"
        qual_text = "—"
        review = "尚未入库"

    lines.extend([
        f"| 拍摄方式 | {_md_cell(mode)} |",
        f"| 日夜与综合画质 | {_md_cell(qual_text)} |",
        f"| 人工复核状态 | {_md_cell(review)} |",
        f"| 本机辅助资产 | {_md_cell(_format_local_assets_summary(entry))} |",
        "",
    ])

    if not route:
        lines.extend([
            "## 待入库提醒",
            "",
            "该视频尚未在公开 L1 路书目录与本机映射表中完成建档。可按以下流程入库：",
            "",
            "1. 运行 L1 预处理抽九宫格与候选清单：",
            "",
            "```sh",
            'python3 -I tools/fieldwork/extract_l1.py --input "<原视频路径>" --video-id vid-YYYYMM-片区-简名-01 --title "片区 · 路线标题" --districts <片区ID> --local-dir "<本地工作目录>"',
            "```",
            "",
            "2. 在 `<本地工作目录>/source_map.local.json` 中登记本视频的相对路径与 `video_id`，并在 `docs/progress/fieldwork/routes/` 完成脱敏 L1 路书。",
            "3. 重新运行 `tools/fieldwork/sync_catalog.py` 刷新总台账与本侧记卡。",
            "",
        ])
        return "\n".join(lines)

    segments = [seg for seg in (route.get("segments") or []) if isinstance(seg, dict)]
    route_tod = common.infer_route_time_of_day(route)

    lines.extend([
        "## 分段路线与时间轴",
        "",
        "| 段号 | 起止时间 | 经过道路与行进方向 | 画质评级 | 可见主要建筑 | 永久构造简述 |",
        "| ---: | --- | --- | --- | --- | --- |",
    ])

    observed_by_cat: dict[str, list[str]] = defaultdict(list)
    unreadable_notes: list[str] = []
    poor_segments: list[str] = []
    estimated_buildings: list[str] = []
    seen_est_bld: set[str] = set()

    for idx, seg in enumerate(segments):
        seg_idx = seg.get("seg_idx", idx)
        t_start = float(seg.get("t_start", 0.0))
        t_end = float(seg.get("t_end", t_start))
        time_span = f"{_format_mmss(t_start)}–{_format_mmss(t_end)}"

        road = seg.get("road")
        if isinstance(road, dict):
            rname = str(road.get("road_name") or "").strip()
            osm_id = road.get("osm_id")
            if not rname or rname == "未命名":
                rname = f"未命名道路 #{osm_id}" if osm_id is not None else "未命名道路"
            direction = DIRECTION_LABELS.get(road.get("direction", ""), str(road.get("direction") or ""))
            road_text = f"{rname}（{direction}）" if direction else rname
        else:
            road_text = "非登记轨迹 / 场内"

        rating_key = common.infer_segment_rating(seg)
        rating_text = RATING_LABELS.get(rating_key, rating_key)
        seg_tod = common.infer_segment_time_of_day(seg)
        if route_tod == "mixed":
            rating_text = f"{rating_text}（{TIME_OF_DAY_LABELS.get(seg_tod, seg_tod)}）"
        if rating_key == "poor":
            poor_segments.append(f"第 {seg_idx} 段（{time_span}，{road_text}）")

        bld_labels: list[str] = []
        for bld in seg.get("visible_buildings") or []:
            if not isinstance(bld, dict):
                continue
            bname = str(bld.get("name") or bld.get("building_id") or "").strip()
            if not bname:
                continue
            side = SIDE_LABELS.get(bld.get("side", ""), "")
            cert = bld.get("certainty")
            tags = [t for t in (side, "估" if cert == "estimated" else ("待辨" if cert == "unreadable" else "")) if t]
            bld_labels.append(f"{bname}（{'·'.join(tags)}）" if tags else bname)
            if cert == "estimated":
                bid = str(bld.get("building_id") or bname)
                if bid not in seen_est_bld:
                    seen_est_bld.add(bid)
                    estimated_buildings.append(f"{bname}（`{bid}`）")
        bld_text = "、".join(bld_labels) if bld_labels else "—"
        summary_text = str(seg.get("permanent_summary") or "—")

        lines.append(
            f"| {seg_idx} | {time_span} | {_md_cell(road_text)} | "
            f"{_md_cell(rating_text)} | {_md_cell(bld_text)} | {_md_cell(summary_text)} |"
        )

        for obs in seg.get("observations") or []:
            if not isinstance(obs, dict):
                continue
            cat = str(obs.get("category") or "other")
            cat_label = OBS_CATEGORY_LABELS.get(cat, cat)
            detail = str(obs.get("detail") or "").strip()
            if not detail:
                continue
            certainty = obs.get("certainty")
            perm_tag = " `[临时]`" if obs.get("permanence") == "temp" else ""
            if certainty == "observed":
                t_val = obs.get("t_sec")
                t_prefix = f"[{_format_mmss(float(t_val))}] " if isinstance(t_val, (int, float)) else f"[第{seg_idx}段] "
                observed_by_cat[cat_label].append(f"{t_prefix}{detail}{perm_tag}")
            elif certainty == "unreadable":
                unreadable_notes.append(f"第 {seg_idx} 段（{time_span} · {cat_label}）：{detail}")

    lines.extend(["", "## 实拍重点与待核提醒", ""])
    lines.append("### 关键实拍观察（`observed`）")
    lines.append("")
    if observed_by_cat:
        for cat_label, items in observed_by_cat.items():
            lines.append(f"- **{cat_label}**")
            for item in items:
                lines.append(f"  - {item}")
    else:
        lines.append("- 暂无已确认的 `observed` 细项记录。")

    lines.extend(["", "### 待核与待补拍提醒", ""])
    has_alert = False
    if unreadable_notes:
        has_alert = True
        lines.append("- **无法辨认 / 建议补拍项（`unreadable`）**")
        for note in unreadable_notes:
            lines.append(f"  - {note}")
    if poor_segments:
        has_alert = True
        lines.append(f"- **画质较差路段（评级 `差`）**：{'；'.join(poor_segments)}")
    if route_tod == "night":
        has_alert = True
        lines.append("- **夜景受限提醒**：本片为夜景拍摄，标牌文字、立面材质与树种细节须以白天补拍为准。")
    if estimated_buildings:
        has_alert = True
        lines.append(f"- **待进一步核实楼栋（`estimated`）**：{'、'.join(estimated_buildings)}")
    if not has_alert:
        lines.append("- 当前无明确待补拍项；人工抽查核验后可将路书状态更新为 `human_verified`。")

    lines.append("")
    return "\n".join(lines)


def _render_catalog(
    entries: list[dict],
    photo_counts: dict[str, int],
    local_assets: dict,
    catalog_name: str,
    generated_date: str,
) -> str:
    existing_entries = [e for e in entries if e["exists"]]
    missing_entries = [e for e in entries if not e["exists"]]
    verified_count = sum(1 for e in existing_entries if e["status_code"] == "verified")
    l1_unverified_count = sum(1 for e in existing_entries if e["status_code"] == "l1_unverified")
    indexed_count = verified_count + l1_unverified_count
    unindexed_count = sum(1 for e in existing_entries if e["status_code"] == "unindexed")

    tod_counts: Counter = Counter()
    all_districts: set[str] = set()
    all_road_ids: set[int] = set()
    all_seg_keys: set[str] = set()
    all_buildings: set[str] = set()
    total_duration = 0.0
    duration_known = 0
    total_bytes = sum(e["size_bytes"] or 0 for e in existing_entries)

    for entry in existing_entries:
        if entry["duration_sec"] is not None:
            total_duration += entry["duration_sec"]
            duration_known += 1
        route = entry["route"]
        if route:
            tod_counts[common.infer_route_time_of_day(route)] += 1
            all_districts.update(route.get("districts") or [])
            all_road_ids.update(entry["coverage"]["road_osm_ids"])
            all_seg_keys.update(entry["coverage"]["road_seg_keys"])
            all_buildings.update(bid for bid, _ in entry["coverage"]["buildings"] if bid)

    district_names = [
        common.DISTRICT_ID_TO_NAME[d]
        for d, _ in common.DISTRICTS
        if d in all_districts
    ]
    total_photos = sum(photo_counts.values())

    catalog_link_line = (
        f"- 逐路索引目录：[{ROADS_ARCHIVE_DIR}/{ROADS_OVERVIEW_NAME}]"
        f"({_md_link(f'{ROADS_ARCHIVE_DIR}/{ROADS_OVERVIEW_NAME}')})"
    )
    lines = [
        "# 校园实拍视频索引与状态总览",
        "",
        f"> 本文档由 `tools/fieldwork/sync_catalog.py` 于 **{generated_date}** 自动同步生成。",
        "> 同步工具只写本总台账、各视频旁的 `.md` 侧记卡与按道路整理的 `.md` 档案，**绝不修改、移动或重命名任何原视频与照片文件**；本机生成的台账与档案**不进 Git 仓库**。",
        "",
        catalog_link_line,
        "",
        "## 概览汇总",
        "",
        "| 指标 | 统计 |",
        "| --- | --- |",
        f"| 实盘原视频总数 | {len(existing_entries)} 条"
        + (f"（另有 {len(missing_entries)} 条已映射但原片缺失）" if missing_entries else "")
        + " |",
        f"| L1 建档进度 | 已标 L1：{indexed_count} 条（已人工核验 {verified_count} / 待人工核验 {l1_unverified_count}）；待入库新片：{unindexed_count} 条 |",
        f"| 白天 / 夜景分布 | 白天 {tod_counts['day']} 条 / 夜景 {tod_counts['night']} 条"
        + (f" / 日夜混合 {tod_counts['mixed']} 条" if tod_counts["mixed"] else "")
        + " |",
        f"| 总时长与体积 | {_format_duration(total_duration) if duration_known else '—'}（已统计 {duration_known} 条）/ {_format_size(total_bytes)} |",
        f"| 覆盖片区 | {len(district_names)} 个片区（{'、'.join(district_names) if district_names else '暂无'}） |",
        f"| 覆盖道路与建筑 | {len(all_road_ids)} 条登记道路（{len(all_seg_keys)} 个折线段）、{len(all_buildings)} 栋可见登记建筑 |",
        f"| 同库实拍照片 | {total_photos} 张"
        + (
            "（" + "、".join(
                f"{'根目录' if d == '.' else d} {c} 张"
                for d, c in sorted(photo_counts.items())
            ) + "）"
            if photo_counts else ""
        )
        + " |",
        "",
        "## 本地 L2 精抽档案清单",
        "",
    ]

    l2_records = local_assets["l2_records"]
    if l2_records:
        lines.extend([
            "| 站点编号 | 关联视频 ID | 时间窗 | 高清帧数 | 建档笔记 | 帧目录 |",
            "| --- | --- | --- | ---: | --- | --- |",
        ])
        for rec in l2_records:
            if rec["start_sec"] is not None and rec["end_sec"] is not None:
                window = f"{_format_mmss(rec['start_sec'])}–{_format_mmss(rec['end_sec'])}"
            else:
                window = "—"
            dossier_txt = f"`{rec['dossier_rel']}`" if rec["has_dossier"] else "未生成"
            frames_txt = f"`{rec['frames_dir_rel']}`" if rec["frames_dir_rel"] else "—"
            vid_txt = f"`{rec['video_id']}`" if rec["video_id"] else "—"
            lines.append(
                f"| `{_md_cell(rec['site_id'])}` | {vid_txt} | {window} | "
                f"{rec['frame_count']} | {dossier_txt} | {frames_txt} |"
            )
    else:
        lines.append("当前未检测到本地 L2 精抽档案（可用 `tools/fieldwork/extract_l2.py` 按需抽取高清帧与建档模板）。")

    lines.extend(["", "## 分目录视频台账", ""])

    grouped: dict[str, list[dict]] = defaultdict(list)
    for entry in entries:
        grouped[entry["rel_dir"]].append(entry)

    all_dirs = sorted(set(grouped) | set(photo_counts), key=lambda d: ("" if d == "." else d))
    for rel_dir in all_dirs:
        dir_entries = grouped.get(rel_dir, [])
        p_count = photo_counts.get(rel_dir, 0)
        heading = "根目录" if rel_dir == "." else f"{rel_dir}/"
        lines.append(f"### {heading}")
        lines.append("")
        meta_bits = []
        if dir_entries:
            present = sum(1 for e in dir_entries if e["exists"])
            miss = len(dir_entries) - present
            bit = f"视频 {present} 条"
            if miss:
                bit += f"（缺失 {miss} 条）"
            meta_bits.append(bit)
        if p_count:
            meta_bits.append(f"实拍照片 {p_count} 张")
        lines.append("本目录含：" + "、".join(meta_bits) + "。")
        lines.append("")
        if not dir_entries:
            continue
        lines.extend([
            "| 原视频名 | 处理状态 | 侧记卡 | 路书 ID | 时长 / 大小 | 方式与日夜 | 画质分布 | 覆盖核心道路与主要建筑 |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
        ])
        for entry in dir_entries:
            sidecar_cell = (
                f"[查看侧记]({_md_link(entry['sidecar_rel'])})"
                if entry["sidecar_rel"] else "—"
            )
            vid_cell = f"`{entry['video_id']}`" if entry["video_id"] else "—"
            dur_size = f"{_format_duration(entry['duration_sec'])} / {_format_size(entry['size_bytes'])}"
            mode_tod = _format_mode_and_tod(entry["route"])
            cov_text = _short_coverage_summary(entry["coverage"], entry["route"] is not None)
            lines.append(
                f"| `{_md_cell(entry['name'])}` | {entry['status_label']} | {sidecar_cell} | "
                f"{vid_cell} | {dur_size} | {_md_cell(mode_tod)} | "
                f"{_md_cell(entry['rating_summary'])} | {_md_cell(cov_text)} |"
            )
        lines.append("")

    lines.extend([
        "## 刷新命令",
        "",
        "在仓库根目录运行以下命令即可按最新路书与本机素材增量刷新总台账与侧记卡（不改动原片）：",
        "",
        "```sh",
        f'python3 -I tools/fieldwork/sync_catalog.py --media-root "<素材库目录>" --local-dir "<本地工作目录>" --catalog-name "{catalog_name}"',
        "```",
        "",
    ])
    return "\n".join(lines)


def _sanitize_filename_part(text: str, fallback: str = "未命名", max_len: int = 40) -> str:
    cleaned = _INVALID_WIN_CHARS_RE.sub("_", str(text or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    cleaned = re.sub(r"_+", "_", cleaned).strip(" ._")
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip(" ._")
    if not cleaned or cleaned.upper() in _WIN_RESERVED_NAMES:
        return fallback
    return cleaned


def _format_length(length_m: float | None) -> str:
    if length_m is None or length_m < 0:
        return "—"
    return f"{length_m:.1f} m"


def _corridor_axis_labels(spine_xy: list) -> tuple[str, str]:
    if len(spine_xy) < 2:
        return ("正向", "反向")
    dx = float(spine_xy[-1][0] - spine_xy[0][0])
    dy = float(spine_xy[-1][1] - spine_xy[0][1])
    if abs(dx) >= abs(dy):
        return ("西→东", "东→西") if dx >= 0 else ("东→西", "西→东")
    return ("南→北", "北→南") if dy >= 0 else ("北→南", "南→北")


def _flip_direction(direction: str, is_reversed: bool) -> str:
    if not is_reversed:
        return direction
    if direction == "forward":
        return "reverse"
    if direction == "reverse":
        return "forward"
    return direction


def _merge_intervals(intervals: list[tuple[float, float]], merge_gap_m: float = 2.0) -> list[tuple[float, float]]:
    if not intervals:
        return []
    ordered = sorted((max(0.0, a), max(a, b)) for a, b in intervals)
    merged: list[list[float]] = [[ordered[0][0], ordered[0][1]]]
    for a, b in ordered[1:]:
        if a <= merged[-1][1] + merge_gap_m:
            if b > merged[-1][1]:
                merged[-1][1] = b
        else:
            merged.append([a, b])
    return [(round(a, 1), round(b, 1)) for a, b in merged if b - a >= 0.05]


def _subtract_intervals(
    base: list[tuple[float, float]],
    sub: list[tuple[float, float]],
    min_len_m: float = 10.0,
) -> list[tuple[float, float]]:
    if not base:
        return []
    result: list[tuple[float, float]] = []
    sub_merged = _merge_intervals(sub, merge_gap_m=0.5)
    for a, b in _merge_intervals(base, merge_gap_m=0.5):
        cursor = a
        for sa, sb in sub_merged:
            if sb <= cursor:
                continue
            if sa >= b:
                break
            if sa > cursor:
                if sa - cursor >= min_len_m:
                    result.append((round(cursor, 1), round(sa, 1)))
            cursor = max(cursor, sb)
            if cursor >= b:
                break
        if b - cursor >= min_len_m:
            result.append((round(cursor, 1), round(b, 1)))
    return result


def _project_segment_intervals_to_corridor(
    seg: dict,
    member: dict,
    spine_xy: list,
    cum: list[float],
    total_m: float,
) -> list[tuple[float, float]]:
    anchors = seg.get("anchors") or []
    if total_m <= 0.1:
        return [(0.0, round(total_m, 1))]
    if not anchors:
        return [(float(member["s0_m"]), float(member["s1_m"]))]
    ss = [
        max(0.0, min(total_m, corridors._closest_on_polyline(a["xy"], spine_xy, cum)[1]))
        for a in anchors
        if isinstance(a, dict) and isinstance(a.get("xy"), (list, tuple)) and len(a["xy"]) == 2
    ]
    if not ss:
        return [(float(member["s0_m"]), float(member["s1_m"]))]
    pad = min(25.0, max(15.0, total_m * 0.04))
    if len(ss) == 1:
        s0 = max(0.0, ss[0] - pad)
        s1 = min(total_m, ss[0] + pad)
        return [(round(s0, 1), round(s1, 1))]
    intervals: list[tuple[float, float]] = []
    for sa, sb in zip(ss, ss[1:]):
        if abs(sb - sa) < 0.5:
            mid = 0.5 * (sa + sb)
            lo = max(0.0, mid - 15.0)
            hi = min(total_m, mid + 15.0)
        else:
            lo, hi = min(sa, sb), max(sa, sb)
        intervals.append((lo, hi))
    min_lo = min(a for a, _ in intervals)
    max_hi = max(b for _, b in intervals)
    if min_lo <= 15.0:
        intervals = [(0.0 if abs(a - min_lo) < 1e-6 else a, b) for a, b in intervals]
    if total_m - max_hi <= 15.0:
        intervals = [(a, total_m if abs(b - max_hi) < 1e-6 else b) for a, b in intervals]
    return _merge_intervals(intervals, merge_gap_m=1.0)


def _format_interval_list(intervals: list[tuple[float, float]], total_m: float) -> str:
    if not intervals:
        return "无"
    parts = []
    for a, b in intervals:
        if total_m > 0 and a <= 0.5 and b >= total_m - 0.5:
            parts.append(f"全段（0.0–{total_m:.1f} m，约 {b - a:.1f} m）")
        else:
            parts.append(f"{a:.1f}–{b:.1f} m（约 {b - a:.1f} m）")
    return "；".join(parts)


def _build_corridor_archives(entries: list[dict], catalog: dict) -> list[dict]:
    corridors_list, _ = corridors.build_corridors(catalog)
    corridor_by_id = {c["corridor_id"]: c for c in corridors_list}
    member_by_key: dict[str, tuple[str, dict]] = {}
    spine_arcs: dict[str, tuple[list[float], float]] = {}
    for c in corridors_list:
        cid = c["corridor_id"]
        spine_arcs[cid] = corridors._polyline_arcs(c["spine_xy"])
        for m in c["members"]:
            member_by_key[m["segment_key"]] = (cid, m)
    roads_by_id = catalog.get("roads_by_id", {})
    grouped: dict[str, dict] = {}

    for entry in entries:
        route = entry.get("route")
        if not route:
            continue
        video_id = entry.get("video_id") or route.get("video_id") or ""
        route_title = str(route.get("title") or "")
        for idx, seg in enumerate(route.get("segments") or []):
            if not isinstance(seg, dict):
                continue
            road = seg.get("road")
            if not isinstance(road, dict):
                continue
            seg_key = road.get("segment_key")
            if not (isinstance(seg_key, str) and seg_key in member_by_key):
                osm_id = road.get("osm_id")
                if isinstance(osm_id, int) and not isinstance(osm_id, bool):
                    primary_road = roads_by_id.get(osm_id)
                    if isinstance(primary_road, dict):
                        seg_key = primary_road.get("segment_key")
            if not (isinstance(seg_key, str) and seg_key in member_by_key):
                continue
            cid, member = member_by_key[seg_key]
            corridor = corridor_by_id[cid]
            cum, total_m = spine_arcs[cid]
            rec = grouped.setdefault(cid, {
                "corridor": corridor,
                "passes": [],
                "covered_seg_keys": set(),
                "directions": set(),
                "tod_counts": Counter(),
                "day_intervals": [],
                "night_intervals": [],
                "buildings": [],
                "buildings_seen": set(),
            })
            rec["covered_seg_keys"].add(seg_key)
            raw_dir = str(road.get("direction") or "forward")
            if raw_dir not in _DIRECTION_ORDER:
                raw_dir = "forward"
            corridor_dir = _flip_direction(raw_dir, bool(member.get("reversed")))
            rec["directions"].add(corridor_dir)
            seg_tod = common.infer_segment_time_of_day(seg)
            rec["tod_counts"][seg_tod] += 1
            rating = common.infer_segment_rating(seg)
            t_start = float(seg.get("t_start", 0.0))
            t_end = float(seg.get("t_end", t_start))
            seg_idx = seg.get("seg_idx", idx)
            intervals = _project_segment_intervals_to_corridor(
                seg, member, corridor["spine_xy"], cum, total_m,
            )
            if seg_tod == "night":
                rec["night_intervals"].extend(intervals)
            else:
                rec["day_intervals"].extend(intervals)
            pass_s0 = min(a for a, _ in intervals)
            pass_s1 = max(b for _, b in intervals)

            bld_labels: list[str] = []
            for bld in seg.get("visible_buildings") or []:
                if not isinstance(bld, dict):
                    continue
                bid = str(bld.get("building_id") or "").strip()
                bname = str(bld.get("name") or bid).strip()
                if not bname:
                    continue
                side = SIDE_LABELS.get(bld.get("side", ""), "")
                cert = bld.get("certainty")
                tags = [t for t in (side, "估" if cert == "estimated" else ("待辨" if cert == "unreadable" else "")) if t]
                bld_labels.append(f"{bname}（{'·'.join(tags)}）" if tags else bname)
                bkey = bid or bname
                if bkey not in rec["buildings_seen"]:
                    rec["buildings_seen"].add(bkey)
                    rec["buildings"].append((bid, bname))

            obs_list = [obs for obs in (seg.get("observations") or []) if isinstance(obs, dict)]
            rec["passes"].append({
                "entry_exists": bool(entry["exists"]),
                "rel_posix": entry["rel_posix"],
                "file_name": entry["name"],
                "sidecar_rel": entry["sidecar_rel"],
                "video_id": video_id,
                "route_title": route_title,
                "seg_idx": seg_idx,
                "segment_key": seg_key,
                "member_reversed": bool(member.get("reversed")),
                "direction": corridor_dir,
                "s0_m": pass_s0,
                "s1_m": pass_s1,
                "t_start": t_start,
                "t_end": t_end,
                "time_of_day": seg_tod,
                "rating": rating,
                "visible_buildings": bld_labels,
                "permanent_summary": str(seg.get("permanent_summary") or "—"),
                "observations": obs_list,
            })

    records: list[dict] = []
    used_names: set[str] = set()
    district_order = {d: i for i, (d, _) in enumerate(common.DISTRICTS)}

    for cid in sorted(grouped):
        rec = grouped[cid]
        c = rec["corridor"]
        total_m = float(c["total_m"])
        all_merged = _merge_intervals(rec["day_intervals"] + rec["night_intervals"])
        day_merged = _merge_intervals(rec["day_intervals"])
        night_merged = _merge_intervals(rec["night_intervals"])
        covered_m = round(min(total_m, sum(b - a for a, b in all_merged)), 1)
        day_covered_m = round(min(total_m, sum(b - a for a, b in day_merged)), 1)
        coverage_pct = 100.0 if total_m <= 0.1 else round(min(100.0, covered_m / total_m * 100.0), 1)
        min_gap = 10.0 if total_m >= 20.0 else max(1.0, total_m * 0.25)
        uncovered_gaps = _subtract_intervals([(0.0, total_m)], all_merged, min_len_m=min_gap)
        night_only_gaps = _subtract_intervals(night_merged, day_merged, min_len_m=min_gap)

        rec["passes"].sort(key=lambda p: (
            _DIRECTION_ORDER.get(p["direction"], 3),
            p["s0_m"],
            common.RATING_RANK.get(p["rating"], 4),
            p["video_id"],
            p["seg_idx"],
        ))
        best_rating = min(
            (p["rating"] for p in rec["passes"]),
            key=lambda r: common.RATING_RANK.get(r, 4),
            default="uncovered",
        )
        has_fwd = "forward" in rec["directions"]
        has_rev = "reverse" in rec["directions"]
        bidirectional = has_fwd and has_rev
        dir_counts = Counter(p["direction"] for p in rec["passes"])
        if bidirectional:
            bi_label = "是（正/反）"
        elif has_fwd:
            bi_label = "否（仅正向）"
        elif has_rev:
            bi_label = "否（仅反向）"
        else:
            bi_label = "仅原地"

        kind = c["kind"]
        prefix = "主干" if kind == "main" else "支路"
        safe_name = _sanitize_filename_part(c["name"], fallback=cid, max_len=48)
        filename = f"{prefix}_{safe_name}.md"
        if filename.casefold() in used_names:
            filename = f"{prefix}_{safe_name}_{cid}.md"
            seq = 2
            while filename.casefold() in used_names:
                filename = f"{prefix}_{safe_name}_{cid}_{seq}.md"
                seq += 1
        used_names.add(filename.casefold())

        d_ids = list(c.get("districts") or [])
        primary_dist = d_ids[0] if d_ids else "other"
        dist_names = [common.DISTRICT_ID_TO_NAME.get(d, d) for d in d_ids]
        fwd_label, rev_label = _corridor_axis_labels(c["spine_xy"])

        rec.update({
            "corridor_id": cid,
            "display_name": c["name"],
            "kind": kind,
            "road_tier": c["road_tier"],
            "districts": d_ids,
            "district_names": dist_names,
            "district_rank": district_order.get(primary_dist, len(district_order)),
            "total_m": total_m,
            "covered_m": covered_m,
            "day_covered_m": day_covered_m,
            "coverage_pct": coverage_pct,
            "uncovered_gaps": uncovered_gaps,
            "night_only_gaps": night_only_gaps,
            "member_count": len(c["members"]),
            "dual_lane_count": sum(1 for m in c["members"] if m["dual_lane"]),
            "junctions": list(c["junctions"]),
            "fwd_label": fwd_label,
            "rev_label": rev_label,
            "filename": filename,
            "best_rating": best_rating,
            "bidirectional": bidirectional,
            "bi_label": bi_label,
            "dir_counts": dir_counts,
            "pass_count": len(rec["passes"]),
        })
        records.append(rec)

    records.sort(key=lambda r: (
        0 if r["kind"] == "main" else 1,
        -r["total_m"],
        r["display_name"].casefold(),
        r["corridor_id"],
    ))
    return records


def _render_corridor_overview_table(items: list[dict]) -> list[str]:
    if not items:
        return ["当前暂无该类别已覆盖走廊。", ""]
    lines = [
        "| 走廊名称 | 全长 | 已拍覆盖（里程 / 比例） | 双向覆盖 | 画质评级 | 档案 | 备注 |",
        "| --- | ---: | --- | --- | --- | --- | --- |",
    ]
    for rec in items:
        link = f"[查看档案]({_md_link(rec['filename'])})"
        cov_text = f"{rec['covered_m']:.1f} m / {rec['coverage_pct']:.1f}%"
        rating_label = RATING_LABELS.get(rec["best_rating"], rec["best_rating"])
        dc = rec["dir_counts"]
        note_bits = [f"合并{rec['member_count']}段", f"{rec['pass_count']}趟（正{dc.get('forward', 0)}/反{dc.get('reverse', 0)}"]
        if dc.get("stationary", 0):
            note_bits[-1] += f"/原{dc['stationary']}"
        note_bits[-1] += "）"
        if rec["uncovered_gaps"]:
            note_bits.append(f"缺口{len(rec['uncovered_gaps'])}段")
        elif rec["night_only_gaps"]:
            note_bits.append(f"仅夜景{len(rec['night_only_gaps'])}段")
        lines.append(
            f"| {_md_cell(rec['display_name'])} | {_format_length(rec['total_m'])} | "
            f"{cov_text} | {rec['bi_label']} | {rating_label} | {link} | "
            f"{'，'.join(note_bits)} |"
        )
    lines.append("")
    return lines


def _render_roads_overview(
    corridor_records: list[dict],
    catalog_name: str,
    generated_date: str,
) -> str:
    back_link = _md_link(f"../{catalog_name}")
    catalog_title = catalog_name[:-3] if catalog_name.endswith(".md") else catalog_name
    main_items = [r for r in corridor_records if r["kind"] == "main"]
    branch_items = [r for r in corridor_records if r["kind"] == "branch"]
    total_corridors = len(corridor_records)
    total_passes = sum(r["pass_count"] for r in corridor_records)
    bi_count = sum(1 for r in corridor_records if r["bidirectional"])
    rating_counts = Counter(r["best_rating"] for r in corridor_records)
    rating_summary = " / ".join(
        f"{RATING_LABELS[k]}{rating_counts[k]}"
        for k in common.VALID_RATINGS
        if rating_counts.get(k)
    ) or "—"
    covered_districts = {d for r in corridor_records for d in r["districts"]}

    lines = [
        f"[← 返回{catalog_title}]({back_link})",
        "",
        "# 校园道路走廊实拍索引总览（AI 维护）",
        "",
        f"> 本文档由 `tools/fieldwork/sync_catalog.py` 于 **{generated_date}** 自动同步生成（按全校走廊合并收拢，零物理切片、不改原片、不进 Git）。",
        "> 同名道路及双幅并行路/桥面已合并为单条主干走廊并按实际物理贯通里程计长；未命名路段已按连续 2 度支链合并命名。",
        "",
        "## 覆盖汇总",
        "",
        "| 指标 | 统计 |",
        "| --- | --- |",
        f"| 已覆盖走廊数 | {total_corridors} 条（主干 {len(main_items)} 条 / 支路 {len(branch_items)} 条，分布于 {len(covered_districts)} 个片区） |",
        f"| 总拍摄分段趟次 | {total_passes} 趟 |",
        f"| 双向覆盖走廊 | {bi_count} / {total_corridors} 条 |",
        f"| 最佳画质分布 | {rating_summary} |",
        "",
        f"## 一、主要道路（主干走廊，{len(main_items)} 条）",
        "",
    ]
    lines.extend(_render_corridor_overview_table(main_items))
    lines.extend([
        f"## 二、岔路口与支路（{len(branch_items)} 条）",
        "",
    ])
    lines.extend(_render_corridor_overview_table(branch_items))
    return "\n".join(lines)


def _render_road_archive(
    rec: dict,
    catalog_name: str,
    generated_date: str,
) -> str:
    overview_link = _md_link(ROADS_OVERVIEW_NAME)
    catalog_link = _md_link(f"../{catalog_name}")
    catalog_title = catalog_name[:-3] if catalog_name.endswith(".md") else catalog_name
    dc = rec["dir_counts"]
    tod = rec["tod_counts"]
    best_label = RATING_LABELS.get(rec["best_rating"], rec["best_rating"])
    kind_label = "主要道路（主干走廊）" if rec["kind"] == "main" else "岔路口 / 支路"
    dist_text = "、".join(rec["district_names"]) if rec["district_names"] else "—"
    tod_bits = []
    if tod.get("day"):
        tod_bits.append(f"白天 {tod['day']} 趟")
    if tod.get("night"):
        tod_bits.append(f"夜景 {tod['night']} 趟")
    bi_full = "是（正反双向均已覆盖）" if rec["bidirectional"] else rec["bi_label"]
    rating_full = f"{best_label}" + (f"（{' / '.join(tod_bits)}）" if tod_bits else "")
    cov_detail = (
        f"{rec['covered_m']:.1f} m / {rec['total_m']:.1f} m（{rec['coverage_pct']:.1f}%"
        + (f"，其中白天 {rec['day_covered_m']:.1f} m" if tod.get("night") else "")
        + "）"
    )
    dir_note = f"正向={rec['fwd_label']} / 反向={rec['rev_label']}"

    lines = [
        f"[← 返回道路实拍索引总览]({overview_link}) ｜ [返回{catalog_title}]({catalog_link})",
        "",
        f"# {rec['display_name']}",
        "",
        f"> 本文档由 `tools/fieldwork/sync_catalog.py` 于 {generated_date} 自动同步生成（按走廊合并收拢，零物理切片、不改原片、不进 Git）。",
        "",
        "## 走廊基本档案",
        "",
        "| 项目 | 内容 |",
        "| --- | --- |",
        f"| 走廊名称 | {_md_cell(rec['display_name'])} |",
        f"| 走廊类别 | {kind_label}（ID：`{rec['corridor_id']}`） |",
        f"| 所属片区 | {_md_cell(dist_text)} |",
        f"| 走廊延伸定向 | {dir_note}（已按 OSM 成员折线朝向自动校正） |",
        f"| 走廊全长 | {_format_length(rec['total_m'])}（合并 {rec['member_count']} 条折线段"
        + (f"，含双幅并行 {rec['dual_lane_count']} 段且不重复计长" if rec["dual_lane_count"] else "")
        + "） |",
        f"| 已拍覆盖 | {cov_detail} |",
        f"| 总拍摄趟次 | {rec['pass_count']} 趟（正向 {dc.get('forward', 0)} / 反向 {dc.get('reverse', 0)} / 原地 {dc.get('stationary', 0)}） |",
        f"| 双向覆盖情况 | {bi_full} |",
        f"| 综合评级 | {rating_full} |",
        "",
        "## 正向 / 反向 / 原地拍摄分段清单",
        "",
        f"> 方向已统一换算到走廊主中轴（{dir_note}）。",
        "",
        "| 方向 | 走廊里程 | 原视频与侧记 | 起止时间 | 日夜 | 画质评级 | 可见建筑 | 永久构造摘要 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]

    observed_by_cat: dict[str, list[str]] = defaultdict(list)
    unreadable_notes: list[str] = []
    poor_passes: list[str] = []

    for p in rec["passes"]:
        if p["direction"] == "forward":
            dir_label = f"正向（{rec['fwd_label']}）"
        elif p["direction"] == "reverse":
            dir_label = f"反向（{rec['rev_label']}）"
        else:
            dir_label = "原地"
        mile_span = f"{p['s0_m']:.1f}–{p['s1_m']:.1f} m"
        time_span = f"{_format_mmss(p['t_start'])}–{_format_mmss(p['t_end'])}"
        tod_label = TIME_OF_DAY_LABELS.get(p["time_of_day"], p["time_of_day"])
        rating_label = RATING_LABELS.get(p["rating"], p["rating"])
        if p["entry_exists"] and p["sidecar_rel"]:
            src_cell = (
                f"[{_md_cell(p['sidecar_rel'])}]({_md_link('../' + p['sidecar_rel'])})"
                f"（`{_md_cell(p['file_name'])}`）"
            )
        else:
            src_cell = f"⚠️ 原片缺失（`{_md_cell(p['rel_posix'])}`）"
        bld_text = "、".join(p["visible_buildings"]) if p["visible_buildings"] else "—"
        lines.append(
            f"| {dir_label} | {mile_span} | {src_cell} | {time_span} | {tod_label} | "
            f"{rating_label} | {_md_cell(bld_text)} | {_md_cell(p['permanent_summary'])} |"
        )
        if p["rating"] == "poor":
            poor_passes.append(f"{dir_label} `{p['file_name']}`（{mile_span}，{time_span}）")
        for obs in p["observations"]:
            cat = str(obs.get("category") or "other")
            cat_label = OBS_CATEGORY_LABELS.get(cat, cat)
            detail = str(obs.get("detail") or "").strip()
            if not detail:
                continue
            certainty = obs.get("certainty")
            perm_tag = " `[临时]`" if obs.get("permanence") == "temp" else ""
            if certainty == "observed":
                t_val = obs.get("t_sec")
                t_tag = _format_mmss(float(t_val)) if isinstance(t_val, (int, float)) else time_span
                observed_by_cat[cat_label].append(
                    f"[{t_tag} · `{p['file_name']}`] {detail}{perm_tag}"
                )
            elif certainty == "unreadable":
                unreadable_notes.append(
                    f"`{p['file_name']}`（{time_span} · {cat_label}）：{detail}"
                )

    lines.extend(["", "## 待补拍缺口路段", ""])
    has_gap = False
    if rec["uncovered_gaps"]:
        has_gap = True
        lines.append(f"- **未拍摄里程缺口**：{_format_interval_list(rec['uncovered_gaps'], rec['total_m'])}")
    if rec["night_only_gaps"]:
        has_gap = True
        lines.append(
            f"- **仅夜景覆盖（待白天补拍）**：{_format_interval_list(rec['night_only_gaps'], rec['total_m'])}"
        )
    if not rec["bidirectional"]:
        has_gap = True
        if "forward" in rec["directions"]:
            lines.append(f"- **单向覆盖缺口**：当前仅覆盖正向（{rec['fwd_label']}），建议补拍反向（{rec['rev_label']}）。")
        elif "reverse" in rec["directions"]:
            lines.append(f"- **单向覆盖缺口**：当前仅覆盖反向（{rec['rev_label']}），建议补拍正向（{rec['fwd_label']}）。")
        else:
            lines.append("- **行进覆盖缺口**：当前仅含原地分段，建议补拍正/反向行进视频。")
    if not has_gap:
        lines.append("- 全走廊已实现白天正反双向连续覆盖，无明显里程缺口。")

    lines.extend(["", "## 沿途主要岔路口", ""])
    junctions = rec["junctions"]
    if junctions:
        lines.extend([
            "| 里程位置 | 交汇走廊 | 类型 |",
            "| ---: | --- | --- |",
        ])
        for j in junctions:
            j_kind = "主干" if j["target_kind"] == "main" else "支路"
            lines.append(f"| {j['s_m']:.1f} m | {_md_cell(j['target_name'])} | {j_kind} |")
    else:
        lines.append("- 暂无检测到与其他走廊在 18 m 内的交汇岔口。")

    lines.extend(["", "## 实拍确认与待核提醒", ""])
    lines.append("### 关键实拍观察（`observed`）")
    lines.append("")
    if observed_by_cat:
        for cat_label, items in observed_by_cat.items():
            lines.append(f"- **{cat_label}**")
            for item in items:
                lines.append(f"  - {item}")
    else:
        lines.append("- 暂无已确认的 `observed` 细项记录。")

    lines.extend(["", "### 其他待核提醒", ""])
    has_alert = False
    if unreadable_notes:
        has_alert = True
        lines.append("- **无法辨认 / 待核项（`unreadable`）**")
        for note in unreadable_notes:
            lines.append(f"  - {note}")
    if poor_passes:
        has_alert = True
        lines.append(f"- **画质较差趟次（评级 `差`）**：{'；'.join(poor_passes)}")
    if not has_alert:
        lines.append("- 当前无额外 `unreadable` 或画质较差待核项。")

    lines.append("")
    return "\n".join(lines)


def _plan_write(path: Path, content: str) -> str:
    normalized = content.replace("\r\n", "\n").replace("\r", "\n")
    if not path.exists():
        return "create"
    existing = path.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    return "unchanged" if existing == normalized else "update"


def sync_catalog(
    media_root: Path | str,
    routes_dir: Path | str = common.REPO_ROOT / "docs/progress/fieldwork/routes",
    local_dir: Path | str | None = None,
    source_map_path: Path | str | None = None,
    catalog_name: str = "视频索引与状态总览.md",
    dry_run: bool = False,
    generated_date: str | None = None,
) -> dict:
    root_path = Path(media_root).resolve()
    routes_path = Path(routes_dir)
    local_path = Path(local_dir) if local_dir else None
    if not catalog_name or "/" in catalog_name or "\\" in catalog_name or not catalog_name.lower().endswith(".md"):
        raise ValueError("--catalog-name 必须是位于素材库根目录的 .md 文件名")

    explicit_map = source_map_path is not None
    if explicit_map:
        map_path = Path(source_map_path)
    elif local_path is not None:
        map_path = local_path / "source_map.local.json"
    else:
        map_path = None

    date_str = generated_date or datetime.now().strftime("%Y-%m-%d")
    routes = _load_routes(routes_path)
    source_map = _load_source_map(map_path, explicit=explicit_map)
    local_assets = _load_local_assets(local_path)
    scanned_videos, photo_counts = _scan_media_root(root_path)
    _assign_sidecar_paths(scanned_videos, root_path, catalog_name)
    entries = _build_entries(scanned_videos, source_map, routes, local_assets)
    catalog = common.load_campus_catalog()
    corridor_records = _build_corridor_archives(entries, catalog)

    planned: list[tuple[Path, str, str]] = []
    catalog_path = root_path / catalog_name
    catalog_text = _render_catalog(entries, photo_counts, local_assets, catalog_name, date_str)
    planned.append((catalog_path, catalog_text, _plan_write(catalog_path, catalog_text)))

    for entry in entries:
        if not entry["exists"] or entry["sidecar_path"] is None:
            continue
        sidecar_path: Path = entry["sidecar_path"]
        sidecar_text = _render_sidecar(entry, catalog_name, date_str)
        planned.append((sidecar_path, sidecar_text, _plan_write(sidecar_path, sidecar_text)))

    road_archive_dir = root_path / ROADS_ARCHIVE_DIR
    road_overview_path = road_archive_dir / ROADS_OVERVIEW_NAME
    road_overview_text = _render_roads_overview(corridor_records, catalog_name, date_str)
    planned.append((road_overview_path, road_overview_text, _plan_write(road_overview_path, road_overview_text)))
    expected_road_names: set[str] = {road_overview_path.name.casefold()}
    for rec in corridor_records:
        road_md_path = road_archive_dir / rec["filename"]
        expected_road_names.add(road_md_path.name.casefold())
        road_md_text = _render_road_archive(rec, catalog_name, date_str)
        planned.append((road_md_path, road_md_text, _plan_write(road_md_path, road_md_text)))

    actions = Counter()
    written_files: list[str] = []
    for target, text, action in planned:
        resolved = target.resolve()
        resolved.relative_to(root_path)
        if resolved.suffix.lower() != ".md":
            raise RuntimeError(f"安全护栏拦截非 Markdown 写入：{resolved}")
        actions[action] += 1
        rel_str = resolved.relative_to(root_path).as_posix()
        written_files.append(f"{action.upper()}: {rel_str}")
        if not dry_run and action in {"create", "update"}:
            common.write_text_lf(resolved, text)

    # 仅安全清理按道路整理目录下已淘汰的旧碎段 .md 文件（严禁触碰非 .md、子目录或软链接）。
    deleted_files: list[str] = []
    if (road_archive_dir.is_dir()
            and not road_archive_dir.is_symlink()
            and not getattr(road_archive_dir, "is_junction", lambda: False)()):
        archive_resolved = road_archive_dir.resolve()
        if archive_resolved != (root_path / ROADS_ARCHIVE_DIR).resolve():
            raise RuntimeError(f"安全护栏拦截异常道路档案目录：{road_archive_dir}")
        for existing in sorted(road_archive_dir.iterdir()):
            if existing.name.casefold() in expected_road_names:
                continue
            if existing.is_symlink() or getattr(existing, "is_junction", lambda: False)():
                continue
            if not existing.is_file() or existing.suffix.lower() != ".md":
                continue
            if existing.parent.resolve() != archive_resolved:
                raise RuntimeError(f"安全护栏拦截跨目录删除：{existing}")
            actions["delete"] += 1
            rel_str = existing.resolve().relative_to(root_path).as_posix()
            deleted_files.append(rel_str)
            written_files.append(f"DELETE: {rel_str}")
            if not dry_run:
                existing.unlink()

    sidecar_total = sum(1 for e in entries if e["exists"] and e["sidecar_path"] is not None)
    return {
        "dry_run": dry_run,
        "catalog_path": catalog_path,
        "road_archive_dir": road_archive_dir,
        "road_overview_path": road_overview_path,
        "video_total": sum(1 for e in entries if e["exists"]),
        "missing_total": sum(1 for e in entries if not e["exists"]),
        "indexed_total": sum(1 for e in entries if e["exists"] and e["route"] is not None),
        "verified_total": sum(1 for e in entries if e["status_code"] == "verified"),
        "unindexed_total": sum(1 for e in entries if e["status_code"] == "unindexed"),
        "photo_total": sum(photo_counts.values()),
        "sidecar_total": sidecar_total,
        "road_total": len(corridor_records),
        "deleted_total": len(deleted_files),
        "deleted_files": deleted_files,
        "actions": dict(actions),
        "planned_files": written_files,
        "entries": entries,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="同步本机校园实拍素材库总台账与逐片 Markdown 侧记卡（不改动原片）"
    )
    parser.add_argument("--media-root", required=True, help="本机原片素材库目录")
    parser.add_argument(
        "--routes",
        default=str(common.REPO_ROOT / "docs/progress/fieldwork/routes"),
        help="公开 L1 路书目录（默认 docs/progress/fieldwork/routes）",
    )
    parser.add_argument(
        "--local-dir",
        default=None,
        help="本机工作目录（自动读取 source_map.local.json、manifest.local.json 及 l2_*）",
    )
    parser.add_argument(
        "--source-map",
        default=None,
        help="显式指定原片与 video_id 映射 JSON（覆盖 <local-dir>/source_map.local.json）",
    )
    parser.add_argument(
        "--catalog-name",
        default="视频索引与状态总览.md",
        help="根目录总台账文件名（默认 视频索引与状态总览.md）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅预览将生成或更新的文件与统计，不写盘",
    )
    args = parser.parse_args(argv)
    try:
        result = sync_catalog(
            media_root=args.media_root,
            routes_dir=args.routes,
            local_dir=args.local_dir,
            source_map_path=args.source_map,
            catalog_name=args.catalog_name,
            dry_run=args.dry_run,
        )
        prefix = "[DRY-RUN] " if result["dry_run"] else ""
        print(
            f"{prefix}扫描原片 {result['video_total']} 条"
            f"（已标 L1 {result['indexed_total']}，已核验 {result['verified_total']}，"
            f"待入库 {result['unindexed_total']}，原片缺失 {result['missing_total']}），"
            f"实拍照片 {result['photo_total']} 张。"
        )
        acts = result["actions"]
        print(
            f"{prefix}总台账 1 份 + 侧记卡 {result['sidecar_total']} 份 + "
            f"道路总览 1 份 + 逐走廊档案 {result['road_total']} 份："
            f"新建 {acts.get('create', 0)}，更新 {acts.get('update', 0)}，"
            f"无变化 {acts.get('unchanged', 0)}，删除 {acts.get('delete', 0)}。"
        )
        for line in result["planned_files"]:
            print(f"  {line}")
        return 0
    except Exception as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
