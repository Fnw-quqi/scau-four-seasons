# SPDX-License-Identifier: MIT
"""五山 L1 轻量预处理：ffprobe 元信息、抽帧、九宫格联系表与本机候选清单。"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import common


ISO6709_RE = re.compile(
    r"^\s*([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)"
    r"([+-]\d+(?:\.\d+)?)?\s*\/?\s*$")
PAIR_RE = re.compile(
    r"^\s*([+-]?\d+(?:\.\d+)?)\s*[,; ]\s*([+-]?\d+(?:\.\d+)?)\s*$")
def _number_text(value: float) -> str:
    return f"{value:.6g}"


def _find_tool(name: str, explicit, candidates) -> Path:
    if explicit:
        path = Path(explicit)
        if not path.is_file():
            raise FileNotFoundError(f"{name} 不存在：{path}")
        return path
    found = shutil.which(name)
    if found:
        return Path(found)
    for candidate in candidates:
        path = Path(candidate)
        if path.is_file():
            return path
    raise FileNotFoundError(
        f"未找到 {name}，请安装 ffmpeg 或用 --{name} 指定可执行文件")


def _run(command) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(item) for item in command],
        capture_output=True, text=True, encoding="utf-8", errors="replace")


def _probe(ffprobe, input_path) -> dict:
    result = _run([
        ffprobe, "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", input_path,
    ])
    if result.returncode != 0:
        raise RuntimeError(f"ffprobe 读取失败：{result.stderr.strip()}")
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"ffprobe 输出无法解析：{exc}") from exc


def _video_stream(info: dict) -> dict:
    for stream in info.get("streams", []):
        if stream.get("codec_type") != "video":
            continue
        if stream.get("disposition", {}).get("attached_pic") == 1:
            continue
        return stream
    raise RuntimeError("视频中没有可用的画面流")


def _duration(info: dict, stream: dict) -> float:
    for raw in (info.get("format", {}).get("duration"), stream.get("duration")):
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        if math.isfinite(value) and value > 0:
            return value
    raise RuntimeError("无法读取视频时长")


def _tag_sources(info: dict, stream: dict) -> list[dict]:
    sources = [info.get("format", {}).get("tags", {})]
    for item in info.get("streams", []):
        sources.append(item.get("tags", {}))
    if stream.get("tags"):
        sources.append(stream["tags"])
    return [source for source in sources if isinstance(source, dict)]


def _captured_month(info: dict, stream: dict, input_path: Path) -> str:
    for tags in _tag_sources(info, stream):
        for key in ("creation_time", "com.apple.quicktime.creationdate", "date"):
            value = tags.get(key)
            if not isinstance(value, str):
                continue
            matched = re.match(r"([0-9]{4})-([0-9]{2})", value)
            if matched and 1 <= int(matched.group(2)) <= 12:
                return f"{matched.group(1)}-{matched.group(2)}"
    matched = re.search(r"VID_([0-9]{4})([0-9]{2})[0-9]{2}_", input_path.name)
    if matched and 1 <= int(matched.group(2)) <= 12:
        return f"{matched.group(1)}-{matched.group(2)}"
    return dt.datetime.fromtimestamp(input_path.stat().st_mtime).strftime("%Y-%m")


def _parse_location(text: str):
    text = text.strip()
    matched = ISO6709_RE.match(text)
    if matched:
        first = float(matched.group(1))
        second = float(matched.group(2))
    else:
        matched = PAIR_RE.match(text)
        if not matched:
            return None
        first = float(matched.group(1))
        second = float(matched.group(2))
    if abs(first) <= 90 and abs(second) <= 180:
        lat, lon = first, second
    elif abs(second) <= 90 and abs(first) <= 180:
        lat, lon = second, first
    else:
        return None
    if lat == 0 or lon == 0:
        return None
    return lat, lon


def _gps_from_probe(info: dict, stream: dict):
    for tags in _tag_sources(info, stream):
        for key, value in tags.items():
            lowered = str(key).lower()
            if "location" not in lowered and "gps" not in lowered:
                continue
            if isinstance(value, str):
                parsed = _parse_location(value)
                if parsed:
                    return parsed
    return None


def parse_districts(text: str) -> list[str]:
    tokens = [token for token in re.split(r"[,，、/\s]+", text.strip()) if token]
    selected = []
    for token in tokens:
        district = token if token in common.VALID_DISTRICTS else common.DISTRICT_NAME_TO_ID.get(token)
        if not district:
            raise ValueError(f"未知片区 {token!r}")
        if district not in selected:
            selected.append(district)
    if not selected:
        raise ValueError("至少需要一个片区")
    return selected


def default_fps(explicit, duration: float) -> float:
    if explicit is not None:
        value = float(explicit)
        if not math.isfinite(value) or value <= 0:
            raise ValueError("--fps 必须为正数")
        return value
    return 0.5 if duration < 60 else 0.2


def _ffmpeg_paths(ffmpeg, ffprobe):
    candidates = [
        "C:/ffmpeg/bin/ffmpeg.exe",
        "C:/Program Files/ffmpeg/bin/ffmpeg.exe",
        "C:/Program Files (x86)/ffmpeg/bin/ffmpeg.exe",
    ]
    probe_candidates = [
        "C:/ffmpeg/bin/ffprobe.exe",
        "C:/Program Files/ffmpeg/bin/ffprobe.exe",
        "C:/Program Files (x86)/ffmpeg/bin/ffprobe.exe",
    ]
    return (_find_tool("ffmpeg", ffmpeg, candidates),
            _find_tool("ffprobe", ffprobe, probe_candidates))


def _font_path():
    for candidate in (
        "C:/Windows/Fonts/arial.ttf",
        "C:/Windows/Fonts/consola.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
    ):
        path = Path(candidate)
        if path.is_file():
            return path
    return None


def _font_file(path: Path) -> str:
    return str(path).replace("\\", "/").replace(":", "\\:")


def _sheet_filter(fps: float, font) -> str:
    rate = _number_text(fps)
    chain = f"fps={rate},setpts=N/({rate}*TB),scale=480:-2"
    if font is not None:
        text = "text='%{pts\\:hms} (%{eif\\:t\\:d}s)'"
        style = (
            "fontcolor=black:fontsize=22:box=1:boxcolor=white@0.88"
            ":boxborderw=6:x=8:y=8"
        )
        return f"{chain},drawtext={text}:{style}:fontfile='{_font_file(font)}'"
    text = "text='%{pts\\:hms} (%{eif\\:t\\:d}s)'"
    style = (
        "fontcolor=black:fontsize=22:box=1:boxcolor=white@0.88"
        ":boxborderw=6:x=8:y=8"
    )
    return f"{chain},drawtext={text}:{style}"


def _clean_sequence(directory: Path, prefix: str) -> None:
    for path in directory.glob(f"{prefix}*.jpg"):
        path.unlink()


def _normalize_sequence(directory: Path, prefix: str) -> list[Path]:
    files = sorted(directory.glob(f"{prefix}*.jpg"), key=lambda path: path.name)
    staged = []
    for index, path in enumerate(files):
        temporary = directory / f"{prefix}__stage_{index:04d}.jpg"
        path.rename(temporary)
        staged.append(temporary)
    final = []
    for index, temporary in enumerate(staged):
        target = directory / f"{prefix}{index:04d}.jpg"
        temporary.rename(target)
        final.append(target)
    return final


def _extract_thumbs(ffmpeg, input_path, thumbs_dir: Path, fps: float) -> list[Path]:
    thumbs_dir.mkdir(parents=True, exist_ok=True)
    _clean_sequence(thumbs_dir, "t_")
    rate = _number_text(fps)
    result = _run([
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-i", input_path,
        "-vf", f"fps={rate},scale=320:-2",
        "-map_metadata", "-1",
        "-q:v", "3",
        str(thumbs_dir / "t_%04d.jpg"),
    ])
    if result.returncode != 0:
        raise RuntimeError(f"缩略图抽帧失败：{result.stderr.strip()}")
    frames = _normalize_sequence(thumbs_dir, "t_")
    if not frames:
        raise RuntimeError("缩略图抽帧未产生任何画面")
    return frames


def _extract_sheet_frames(ffmpeg, input_path, frames_dir: Path, fps: float) -> list[Path]:
    frames_dir.mkdir(parents=True, exist_ok=True)
    font = _font_path()
    variants = []
    if font is not None:
        variants.append(_sheet_filter(fps, font))
    variants.append(_sheet_filter(fps, None))
    variants.append(f"fps={_number_text(fps)},setpts=N/({_number_text(fps)}*TB),scale=480:-2")
    last_error = ""
    for chain in variants:
        _clean_sequence(frames_dir, "t_")
        result = _run([
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-i", input_path,
            "-vf", chain,
            "-map_metadata", "-1",
            "-q:v", "3",
            str(frames_dir / "t_%04d.jpg"),
        ])
        if result.returncode == 0:
            frames = _normalize_sequence(frames_dir, "t_")
            if frames:
                return frames
        last_error = result.stderr
    raise RuntimeError(f"九宫格取帧失败：{last_error.strip()}")


def _make_contact_sheets(ffmpeg, input_path, sheets_dir: Path, fps: float) -> list[Path]:
    sheets_dir.mkdir(parents=True, exist_ok=True)
    _clean_sequence(sheets_dir, "sheet_")
    with tempfile.TemporaryDirectory(prefix=".frames-", dir=str(sheets_dir)) as temp:
        temp_path = Path(temp)
        frames = _extract_sheet_frames(ffmpeg, input_path, temp_path / "frames", fps)
        stage = temp_path / "stage"
        stage.mkdir()
        padded = max(9, int(math.ceil(len(frames) / 9.0)) * 9)
        for index in range(padded):
            source = frames[min(index, len(frames) - 1)]
            shutil.copyfile(source, stage / f"t_{index:04d}.jpg")
        output = temp_path / "out"
        output.mkdir()
        result = _run([
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-framerate", "1", "-i", str(stage / "t_%04d.jpg"),
            "-vf", "tile=3x3",
            "-q:v", "4",
            str(output / "sheet_%02d.jpg"),
        ])
        if result.returncode != 0:
            raise RuntimeError(f"九宫格拼接失败：{result.stderr.strip()}")
        sheets = sorted(output.glob("sheet_*.jpg"))
        if not sheets:
            raise RuntimeError("九宫格拼接未产生任何联系表")
        final = []
        for index, sheet in enumerate(sheets, 1):
            target = sheets_dir / f"sheet_{index:02d}.jpg"
            sheet.replace(target)
            final.append(target)
        return final


def _make_preview(ffmpeg, input_path, output: Path, has_audio: bool) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    command = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-i", input_path, "-map", "0:v:0",
    ]
    if has_audio:
        command += ["-map", "0:a:0?"]
    command += [
        "-vf", "scale=-2:480",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "30",
        "-pix_fmt", "yuv420p",
    ]
    if has_audio:
        command += ["-c:a", "aac", "-b:a", "96k"]
    command += [
        "-map_metadata", "-1", "-map_chapters", "-1",
        "-movflags", "+faststart", output,
    ]
    result = _run(command)
    if result.returncode != 0:
        raise RuntimeError(f"本地预览片生成失败：{result.stderr.strip()}")


def _relative(path, root) -> str | None:
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except ValueError:
        return None


def _local_hint(local_dir: Path) -> str:
    try:
        return local_dir.resolve().relative_to(common.REPO_ROOT).as_posix()
    except ValueError:
        return local_dir.name


def _update_manifest(local_dir: Path, video_id: str, entry: dict) -> None:
    path = local_dir / "manifest.local.json"
    data = {}
    if path.exists():
        data = common.load_json_strict(path)
        if not isinstance(data, dict):
            raise RuntimeError("manifest.local.json 根必须是对象")
    data.setdefault("schema_version", 1)
    data.setdefault("local_root_hint", _local_hint(local_dir))
    videos = data.setdefault("videos", {})
    if not isinstance(videos, dict):
        raise RuntimeError("manifest.local.json 的 videos 必须是对象")
    videos[video_id] = entry
    common.write_json_lf(path, data)


def _write_candidates(local_dir: Path, video_id: str, selected, catalog: dict,
                      gps) -> dict:
    xy = None
    if gps is not None:
        lat, lon = gps
        xy = common.wgs84_to_campus_xy(lon, lat, catalog["meta"])
    candidates = common.find_nearby_candidates(
        catalog, xy=xy, radius_m=350.0, districts=selected)
    districts = sorted({
        item["district_id"] for item in candidates["roads"] + candidates["buildings"]
    })
    payload = {
        "schema_version": 1,
        "video_id": video_id,
        "districts": sorted(selected),
        "gps_hint_used": gps is not None,
        "search_radius_m": 350.0,
        "district_hints": districts,
        "roads": candidates["roads"],
        "buildings": candidates["buildings"],
        "note": "候选清单仅供 L1 编录缩小范围，不含任何原始定位或坐标。",
    }
    path = local_dir / "candidates" / f"{video_id}.candidates.json"
    common.write_json_lf(path, payload)
    return payload


def _write_draft(local_dir: Path, video_id: str, title: str, month: str,
                 duration: float, selected, capture_mode: str) -> dict:
    rounded = max(0.1, round(duration, 1))
    draft = {
        "schema_version": 1,
        "video_id": video_id,
        "title": title,
        "captured_month": month,
        "duration_sec": rounded,
        "districts": sorted(selected),
        "capture_mode": capture_mode,
        "time_of_day": "day",
        "overall_quality": "day_clear",
        "review_status": "unverified",
        "gps_anchor_note": (
            "起点单点定位仅用于本机候选片区提示，不含原始经纬度；"
            "路线须按沿途地标、道路段与时间锚点校准。"
        ),
        "segments": [{
            "seg_idx": 0,
            "t_start": 0.0,
            "t_end": rounded,
            "road": None,
            "time_of_day": "day",
            "quality": "day_clear",
            "rating": "good",
            "night_degraded": False,
            "visible_buildings": [],
            "permanent_summary": "待补：本段永久主构造（路面、坡度、立面轮廓、桥/阶梯等）。",
            "observations": [],
            "anchors": [{
                "t_sec": 0.0,
                "xy": [0.0, 0.0],
                "label": "待核：请对照联系表在校园底图选点",
                "certainty": "unreadable",
                "rating": "good",
                "scenery_note": "待补：该处路面、行道树或路侧设施等周边实景说明。",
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
    path = local_dir / "drafts" / f"{video_id}.draft.json"
    common.write_json_lf(path, draft)
    return draft


def _run_pipeline(args) -> int:
    video_id = args.video_id
    if not common.VIDEO_ID_RE.match(video_id):
        raise ValueError("--video-id 必须匹配 vid-YYMMDD-小写短横线标识")
    if not 4 <= len(args.title) <= 60:
        raise ValueError("--title 长度必须为 4–60 字")
    if args.capture_mode not in common.VALID_CAPTURE_MODES:
        raise ValueError("--capture-mode 必须为 walk/bike/fixed_pan/mixed")
    selected = parse_districts(args.districts)
    input_path = Path(args.input).resolve()
    if not input_path.is_file():
        raise FileNotFoundError(f"视频不存在：{args.input}")
    ffmpeg, ffprobe = _ffmpeg_paths(args.ffmpeg, args.ffprobe)
    local_dir = Path(args.local_dir)
    local_dir.mkdir(parents=True, exist_ok=True)
    info = _probe(ffprobe, input_path)
    stream = _video_stream(info)
    duration = _duration(info, stream)
    width, height = int(stream.get("width") or 0), int(stream.get("height") or 0)
    if width <= 0 or height <= 0:
        raise RuntimeError("无法读取视频画面宽高")
    fps = default_fps(args.fps, duration)
    interval = 1.0 / fps
    month = _captured_month(info, stream, input_path)
    gps = _gps_from_probe(info, stream)
    has_audio = any(
        item.get("codec_type") == "audio" for item in info.get("streams", []))
    media_relpath = None
    if args.preview_video:
        preview = local_dir / "videos" / f"{video_id}.mp4"
        _make_preview(ffmpeg, input_path, preview, has_audio)
        media_relpath = _relative(preview, local_dir)
    else:
        media_relpath = _relative(input_path, local_dir)
    thumbs_dir = local_dir / "thumbs" / video_id
    frames = _extract_thumbs(ffmpeg, input_path, thumbs_dir, fps)
    sheets_dir = local_dir / "contact_sheets" / video_id
    sheets = _make_contact_sheets(ffmpeg, input_path, sheets_dir, fps)
    _write_candidates(local_dir, video_id, selected,
                      common.load_campus_catalog(), gps)
    _write_draft(local_dir, video_id, args.title, month,
                 duration, selected, args.capture_mode)
    thumb_files = []
    for index, frame in enumerate(frames):
        thumb_files.append({
            "t_sec": round(index * interval, 3),
            "relpath": _relative(frame, local_dir),
        })
    entry = {
        "media_relpath": media_relpath,
        "thumbs_dir": _relative(thumbs_dir, local_dir),
        "thumb_interval_sec": round(interval, 3),
        "thumb_files": thumb_files,
        "contact_sheets": [_relative(sheet, local_dir) for sheet in sheets],
        "duration_sec": round(duration, 3),
    }
    _update_manifest(local_dir, video_id, entry)
    print(f"视频：{video_id}（{duration:.1f}s，{width}x{height}）")
    print(f"缩略图：{len(frames)} 张；联系表：{len(sheets)} 张")
    print(f"本机目录：{local_dir}")
    if media_relpath is None and not args.preview_video:
        print("提示：原片不在本机目录内，manifest 未写本机绝对路径；"
              "如需浏览器播放请加 --preview-video。")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="五山实拍 L1 轻量预处理")
    parser.add_argument("--input", required=True, help="原始视频路径")
    parser.add_argument("--video-id", required=True, help="匿名视频编号")
    parser.add_argument("--title", required=True, help="路线标题 4–60 字")
    parser.add_argument("--districts", required=True, help="逗号或空格分隔的片区")
    parser.add_argument("--local-dir", required=True, help="本机私密素材目录")
    parser.add_argument("--capture-mode", default="walk",
                        help="walk/bike/fixed_pan/mixed")
    parser.add_argument("--fps", type=float, default=None,
                        help="默认 <60s 用 0.5，否则 0.2")
    parser.add_argument("--preview-video", action="store_true",
                        help="生成 480p 本地预览片")
    parser.add_argument("--ffmpeg", default=None, help="ffmpeg 可执行文件")
    parser.add_argument("--ffprobe", default=None, help="ffprobe 可执行文件")
    args = parser.parse_args(argv)
    try:
        return _run_pipeline(args)
    except Exception as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
