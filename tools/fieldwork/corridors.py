# SPDX-License-Identifier: MIT
"""全校「主要道路走廊 + 岔路口/支路」确定性拓扑合并模型（纯 Python 标准库）。"""

from __future__ import annotations

from collections import defaultdict
import math
from typing import Any

import common


# 规范化别名归并（仅合并确实属于同一贯通走廊的 OSM 路名变体）。
NAME_ALIASES = {
    "华农紫荆路": "紫荆路（含紫荆桥）",
    "紫荆路": "紫荆路（含紫荆桥）",
    "紫荆桥": "紫荆路（含紫荆桥）",
    "丁颖南路": "丁颖南路",
    "丁颖南路（非正式名称）": "丁颖南路",
}

MAIN_CONNECT_M = 45.0
SPINE_LINK_M = 22.0
BRANCH_LINK_M = 8.0
BRANCH_MAIN_SPLIT_M = 10.0
JUNCTION_DETECT_M = 18.0
JUNCTION_DEDUP_M = 25.0
BUILDING_SEARCH_M = 150.0
GRID_CELL_M = 40.0
DUAL_LANE_DIST_M = 35.0
DUAL_LANE_OVERLAP_RATIO = 0.35

_TIER_ORDER = {"primary": 0, "secondary": 1, "foot": 2}
_DISTRICT_ORDER = {did: idx for idx, (did, _) in enumerate(common.DISTRICTS)}


def normalize_road_name(name: str) -> str:
    """将路名规范化为走廊归并名；未命名路段返回 '未命名'。"""
    cleaned = str(name or "").strip()
    if not cleaned or cleaned == "未命名":
        return "未命名"
    return NAME_ALIASES.get(cleaned, cleaned)


def _short_building_name(name: str) -> str:
    """提取适合支路命名的建筑简称（去除括号注记，避免过长）。"""
    text = str(name or "").strip()
    if not text or "未命名" in text:
        return ""
    for open_ch, close_ch in (("（", "）"), ("(", ")")):
        while open_ch in text and close_ch in text:
            start = text.find(open_ch)
            end = text.find(close_ch, start + 1)
            if end <= start:
                break
            stripped = (text[:start] + text[end + 1:]).strip()
            if stripped:
                text = stripped
            else:
                break
    text = text.strip(" ·-_")
    if not text or "未命名" in text:
        return ""
    if len(text) > 14:
        text = text[:14].rstrip(" ·-_")
    return text


def _polyline_arcs(xy: list) -> tuple[list[float], float]:
    cum = [0.0]
    for (ax, ay), (bx, by) in zip(xy, xy[1:]):
        cum.append(cum[-1] + math.hypot(bx - ax, by - ay))
    return cum, cum[-1]


def _closest_on_polyline(
    point: tuple[float, float] | list[float],
    xy: list,
    cum: list[float] | None = None,
) -> tuple[float, float, float, float]:
    """返回 (最小距离, 投影里程 s_m, 投影点 x, 投影点 y)。"""
    if not xy:
        return math.inf, 0.0, 0.0, 0.0
    if len(xy) == 1:
        x0, y0 = float(xy[0][0]), float(xy[0][1])
        return math.hypot(point[0] - x0, point[1] - y0), 0.0, x0, y0
    px, py = float(point[0]), float(point[1])
    best_dist_sq = math.inf
    best_s = 0.0
    best_qx = float(xy[0][0])
    best_qy = float(xy[0][1])
    running = 0.0
    for idx, ((ax, ay), (bx, by)) in enumerate(zip(xy, xy[1:])):
        dx = bx - ax
        dy = by - ay
        len_sq = dx * dx + dy * dy
        seg_len = (cum[idx + 1] - cum[idx]) if cum is not None else math.sqrt(len_sq)
        if len_sq <= 1e-18:
            t = 0.0
            qx, qy = ax, ay
        else:
            t = ((px - ax) * dx + (py - ay) * dy) / len_sq
            if t < 0.0:
                t = 0.0
            elif t > 1.0:
                t = 1.0
            qx = ax + t * dx
            qy = ay + t * dy
        dist_sq = (px - qx) ** 2 + (py - qy) ** 2
        if dist_sq < best_dist_sq:
            best_dist_sq = dist_sq
            best_s = (cum[idx] if cum is not None else running) + t * seg_len
            best_qx = qx
            best_qy = qy
        running += seg_len
    return math.sqrt(best_dist_sq), best_s, best_qx, best_qy


def _point_to_segment_dist(
    px: float, py: float, ax: float, ay: float, bx: float, by: float,
) -> tuple[float, float, float]:
    dx = bx - ax
    dy = by - ay
    len_sq = dx * dx + dy * dy
    if len_sq <= 1e-18:
        return math.hypot(px - ax, py - ay), ax, ay
    t = ((px - ax) * dx + (py - ay) * dy) / len_sq
    if t < 0.0:
        t = 0.0
    elif t > 1.0:
        t = 1.0
    qx = ax + t * dx
    qy = ay + t * dy
    return math.hypot(px - qx, py - qy), qx, qy


def _polyline_distance(a: list, b: list, early_stop: float = math.inf) -> float:
    best = math.inf
    for pt in a:
        d, _, _, _ = _closest_on_polyline(pt, b)
        if d < best:
            best = d
            if best <= early_stop:
                return best
    for pt in b:
        d, _, _, _ = _closest_on_polyline(pt, a)
        if d < best:
            best = d
            if best <= early_stop:
                return best
    return best


def _poly_bbox(xy: list) -> tuple[float, float, float, float]:
    xs = [p[0] for p in xy]
    ys = [p[1] for p in xy]
    return min(xs), min(ys), max(xs), max(ys)


def _bboxes_within(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
    pad: float,
) -> bool:
    return not (
        a[2] + pad < b[0]
        or b[2] + pad < a[0]
        or a[3] + pad < b[1]
        or b[3] + pad < a[1]
    )


def _unit_vec(p0: list | tuple, p1: list | tuple) -> tuple[float, float]:
    dx = float(p1[0] - p0[0])
    dy = float(p1[1] - p0[1])
    length = math.hypot(dx, dy)
    if length <= 1e-9:
        return (1.0, 0.0)
    return (dx / length, dy / length)


def _sample_polyline(xy: list, step_m: float = 20.0) -> list[tuple[float, float]]:
    if not xy:
        return []
    pts: list[tuple[float, float]] = [(float(xy[0][0]), float(xy[0][1]))]
    for (ax, ay), (bx, by) in zip(xy, xy[1:]):
        dist = math.hypot(bx - ax, by - ay)
        if dist > step_m:
            count = int(dist // step_m)
            for k in range(1, count):
                t = k / count
                pts.append((ax + (bx - ax) * t, ay + (by - ay) * t))
        pts.append((float(bx), float(by)))
    return pts


def _dominant_axis(roads: list[dict]) -> tuple[float, float]:
    """按点集跨度与主方向确定走廊延伸轴（优先西→东，其次南→北）。"""
    xs = [float(p[0]) for r in roads for p in r["xy"]]
    ys = [float(p[1]) for r in roads for p in r["xy"]]
    span_x = max(xs) - min(xs)
    span_y = max(ys) - min(ys)
    if not xs:
        return (1.0, 0.0)
    mx = sum(xs) / len(xs)
    my = sum(ys) / len(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    angle = 0.5 * math.atan2(2.0 * sxy, sxx - syy)
    ax, ay = math.cos(angle), math.sin(angle)
    # 确定性定向：主跨度偏东西时强制西→东（ax > 0），偏南北时强制南→北（ay > 0）。
    if span_x >= span_y:
        if ax < 0 or (abs(ax) < 1e-6 and ay < 0):
            ax, ay = -ax, -ay
    else:
        if ay < 0 or (abs(ay) < 1e-6 and ax < 0):
            ax, ay = -ax, -ay
    return (ax, ay)


def _orient_along_axis(xy: list, axis: tuple[float, float]) -> list[list[float]]:
    if len(xy) < 2:
        return [[float(p[0]), float(p[1])] for p in xy]
    ax, ay = axis
    proj0 = xy[0][0] * ax + xy[0][1] * ay
    proj1 = xy[-1][0] * ax + xy[-1][1] * ay
    pts = xy if proj1 >= proj0 else list(reversed(xy))
    return [[float(p[0]), float(p[1])] for p in pts]


def _seg_dir_out(xy: list) -> tuple[float, float]:
    if len(xy) < 2:
        return (1.0, 0.0)
    return _unit_vec(xy[-2], xy[-1])


def _seg_dir_in(xy: list) -> tuple[float, float]:
    if len(xy) < 2:
        return (1.0, 0.0)
    return _unit_vec(xy[0], xy[1])


def _endpoint_vec_dist(a: list, b: list) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _point_overlaps_poly(
    pt: tuple[float, float] | list[float],
    poly: list,
    cum: list[float],
    total: float,
    dist_m: float,
) -> bool:
    """判断采样点是否落在已选折线的平行重叠带内（排除首尾直线延长段）。"""
    d, s, _, _ = _closest_on_polyline(pt, poly, cum)
    if d > dist_m:
        return False
    if total > 1e-6:
        if s >= total - 1e-4:
            out_dx, out_dy = _seg_dir_out(poly)
            if (pt[0] - poly[-1][0]) * out_dx + (pt[1] - poly[-1][1]) * out_dy > 0.2:
                return False
        elif s <= 1e-4:
            in_dx, in_dy = _seg_dir_in(poly)
            if (poly[0][0] - pt[0]) * in_dx + (poly[0][1] - pt[1]) * in_dy > 0.2:
                return False
    return True


def _is_parallel_overlap(
    candidate_xy: list,
    chosen_polys: list[list],
    dist_m: float = DUAL_LANE_DIST_M,
    ratio: float = 0.55,
    skip_head_m: float = 0.0,
) -> bool:
    """判断候选折线是否与已选主中轴片段高度平行重叠（用于避免双幅来回跳）。"""
    samples = _sample_polyline(candidate_xy, step_m=18.0)
    poly_arcs = [_polyline_arcs(poly) for poly in chosen_polys]
    if skip_head_m > 0.0 and samples:
        sx, sy = samples[0]
        filtered = [pt for pt in samples if math.hypot(pt[0] - sx, pt[1] - sy) > skip_head_m]
        if len(filtered) >= 2:
            samples = filtered
        else:
            # 极短首尾顺接段只用远端判断是否真正折回已选主中轴。
            far_pt = samples[-1]
            if len(chosen_polys) == 1:
                cum0, total0 = poly_arcs[0]
                return _point_overlaps_poly(far_pt, chosen_polys[0], cum0, total0, 12.0)
            return any(
                _point_overlaps_poly(far_pt, poly, cum, total, 12.0)
                for poly, (cum, total) in zip(chosen_polys[:-1], poly_arcs[:-1])
            )
    if len(samples) < 2:
        return False
    near = 0
    for pt in samples:
        if any(
            _point_overlaps_poly(pt, poly, cum, total, dist_m)
            for poly, (cum, total) in zip(chosen_polys, poly_arcs)
        ):
            near += 1
    return (near / len(samples)) >= ratio


def _build_main_spine(roads: list[dict]) -> tuple[list[list[float]], set[str]]:
    """为同一主干连通分量构建无折返、防双幅翻倍的单线主中轴。"""
    axis = _dominant_axis(roads)
    ax, ay = axis
    if len(roads) == 1:
        oriented = _orient_along_axis(roads[0]["xy"], axis)
        return common.quantize_xy_list(oriented, 1), {roads[0]["segment_key"]}

    oriented_items: list[dict] = []
    for road in roads:
        oxy = _orient_along_axis(road["xy"], axis)
        _, length = _polyline_arcs(oxy)
        start_proj = oxy[0][0] * ax + oxy[0][1] * ay
        end_proj = oxy[-1][0] * ax + oxy[-1][1] * ay
        oriented_items.append({
            "road": road,
            "segment_key": road["segment_key"],
            "xy": oxy,
            "length": length,
            "start_proj": start_proj,
            "end_proj": end_proj,
            "dir_in": _seg_dir_in(oxy),
            "dir_out": _seg_dir_out(oxy),
        })

    # 预先按端点邻接建有向边（允许少量横向变道/隔离带错位，但不允许急掉头）。
    n = len(oriented_items)
    outgoing: list[list[tuple[float, float, int]]] = [[] for _ in range(n)]
    has_incoming = [False] * n
    for i in range(n):
        it_i = oriented_items[i]
        end_i = it_i["xy"][-1]
        out_i = it_i["dir_out"]
        for j in range(n):
            if i == j:
                continue
            it_j = oriented_items[j]
            start_j = it_j["xy"][0]
            gap = _endpoint_vec_dist(end_i, start_j)
            if gap > SPINE_LINK_M:
                continue
            # 阻止在平行双幅末端掉头跳回重叠车道。
            in_j = it_j["dir_in"]
            turn_dot = out_i[0] * in_j[0] + out_i[1] * in_j[1]
            if turn_dot < -0.25:
                continue
            # 若端点并非贴死，则要求向主轴方向推进或至少不明显倒退。
            if gap > 2.0 and it_j["end_proj"] < it_i["end_proj"] - 5.0:
                continue
            outgoing[i].append((gap, -turn_dot, j))
            if gap <= 12.0:
                has_incoming[j] = True

    for edges in outgoing:
        edges.sort(key=lambda item: (round(item[0], 2), round(item[1], 3), oriented_items[item[2]]["segment_key"]))

    # 优先从最上游（start_proj 最小）或无前驱的起点出发，再与最长链比较。
    candidate_starts = sorted(
        range(n),
        key=lambda idx: (
            0 if not has_incoming[idx] else 1,
            round(oriented_items[idx]["start_proj"], 1),
            -oriented_items[idx]["length"],
            oriented_items[idx]["segment_key"],
        ),
    )

    best_chain: list[int] | None = None
    best_score: tuple[float, float, int, str] = (-1.0, -1.0, -1, "")

    def trace_from(start_idx: int) -> list[int]:
        chain = [start_idx]
        used = {start_idx}
        chosen_polys = [oriented_items[start_idx]["xy"]]
        cur = start_idx
        while True:
            it_cur = oriented_items[cur]
            best_next = None
            best_key = None
            for gap, neg_dot, nxt in outgoing[cur]:
                if nxt in used:
                    continue
                it_nxt = oriented_items[nxt]
                # 如果候选折线本身大部分已经贴着已选主中轴走，则判定为平行副道跳过；
                # 短距离顺向续接段（如跨界 context_extension）豁免接头附近重叠。
                is_short_continuation = (
                    gap <= 2.0 and neg_dot < -0.3 and it_nxt["length"] <= 35.0
                )
                if not is_short_continuation and _is_parallel_overlap(
                    it_nxt["xy"], chosen_polys, dist_m=DUAL_LANE_DIST_M, ratio=0.65,
                    skip_head_m=12.0 if gap <= 2.0 else 0.0,
                ):
                    continue
                if is_short_continuation and len(chosen_polys) > 1:
                    far_pt = it_nxt["xy"][-1]
                    if any(
                        _point_overlaps_poly(far_pt, p, *_polyline_arcs(p), 15.0)
                        for p in chosen_polys[:-1]
                    ):
                        continue
                # 优先选择直接相连、方向顺滑、且继续向前推进更远的段。
                primary_pen = 0 if gap <= 1.5 else (1 if gap <= 10.0 else 2)
                key = (
                    primary_pen,
                    round(gap, 1),
                    round(neg_dot, 2),
                    -round(it_nxt["end_proj"] - it_cur["end_proj"], 1),
                    -round(it_nxt["length"], 1),
                    it_nxt["segment_key"],
                )
                if best_key is None or key < best_key:
                    best_key = key
                    best_next = nxt
            if best_next is None:
                break
            chain.append(best_next)
            used.add(best_next)
            chosen_polys.append(oriented_items[best_next]["xy"])
            cur = best_next
        return chain

    # 为兼顾速度与全局最优，尝试所有无前驱起点与最靠前的若干起点。
    start_pool = list(dict.fromkeys(
        [i for i in candidate_starts if not has_incoming[i]] + candidate_starts[:8]
    ))
    for s_idx in start_pool:
        chain = trace_from(s_idx)
        chain_polys = [oriented_items[i]["xy"] for i in chain]
        total_len = sum(oriented_items[i]["length"] for i in chain)
        first_pt = chain_polys[0][0]
        last_pt = chain_polys[-1][-1]
        proj_span = (last_pt[0] - first_pt[0]) * ax + (last_pt[1] - first_pt[1]) * ay
        score = (
            round(proj_span, 1),
            round(total_len, 1),
            len(chain),
            oriented_items[chain[0]]["segment_key"],
        )
        if score > best_score:
            best_score = score
            best_chain = chain

    assert best_chain is not None
    # 若起点前方还有未接上但端点距 <= 45 m 且不重叠的短首段（如另一幅端点），或尾部还有未接上同向延长段，
    # 沿原方向补接，确保双幅交接错位处不漏头尾。
    used_set = set(best_chain)
    chosen_polys = [oriented_items[i]["xy"] for i in best_chain]
    while True:
        head = oriented_items[best_chain[0]]
        cand = None
        cand_key = None
        for idx, it in enumerate(oriented_items):
            if idx in used_set:
                continue
            gap = _endpoint_vec_dist(it["xy"][-1], head["xy"][0])
            if gap > MAIN_CONNECT_M:
                continue
            if it["start_proj"] >= head["start_proj"] - 2.0:
                continue
            if _is_parallel_overlap(
                list(reversed(it["xy"])),
                chosen_polys,
                dist_m=DUAL_LANE_DIST_M,
                ratio=0.5,
                skip_head_m=12.0 if gap <= 2.0 else 0.0,
            ):
                continue
            key = (gap, -(head["start_proj"] - it["start_proj"]), it["segment_key"])
            if cand_key is None or key < cand_key:
                cand_key = key
                cand = idx
        if cand is None:
            break
        best_chain.insert(0, cand)
        used_set.add(cand)
        chosen_polys.insert(0, oriented_items[cand]["xy"])

    while True:
        tail = oriented_items[best_chain[-1]]
        cand = None
        cand_key = None
        for idx, it in enumerate(oriented_items):
            if idx in used_set:
                continue
            gap = _endpoint_vec_dist(tail["xy"][-1], it["xy"][0])
            if gap > MAIN_CONNECT_M:
                continue
            if it["end_proj"] <= tail["end_proj"] + 2.0:
                continue
            if _is_parallel_overlap(
                it["xy"],
                chosen_polys,
                dist_m=DUAL_LANE_DIST_M,
                ratio=0.5,
                skip_head_m=12.0 if gap <= 2.0 else 0.0,
            ):
                continue
            key = (gap, -(it["end_proj"] - tail["end_proj"]), it["segment_key"])
            if cand_key is None or key < cand_key:
                cand_key = key
                cand = idx
        if cand is None:
            break
        best_chain.append(cand)
        used_set.add(cand)
        chosen_polys.append(oriented_items[cand]["xy"])

    # 拼接中轴并按西→东（主东西）或南→北（主南北）确定性定向。
    spine: list[list[float]] = []
    for idx in best_chain:
        pts = oriented_items[idx]["xy"]
        for pt in pts:
            if not spine or math.hypot(pt[0] - spine[-1][0], pt[1] - spine[-1][1]) > 0.2:
                spine.append([pt[0], pt[1]])
    if len(spine) >= 2:
        dx = spine[-1][0] - spine[0][0]
        dy = spine[-1][1] - spine[0][1]
        if (abs(dx) >= abs(dy) and dx < 0) or (abs(dy) > abs(dx) and dy < 0):
            spine.reverse()
    spine_keys = {oriented_items[i]["segment_key"] for i in best_chain}
    return common.quantize_xy_list(spine, 1), spine_keys


def _is_closed_loop(xy: list) -> bool:
    if len(xy) < 3:
        return False
    if math.hypot(xy[0][0] - xy[-1][0], xy[0][1] - xy[-1][1]) >= 2.0:
        return False
    _, length = _polyline_arcs(xy)
    return length > 2.0


def _build_branch_spine(
    ordered_items: list[tuple[dict, bool]],
) -> tuple[list[list[float]], dict[str, tuple[float, float, bool]]]:
    """串联无分叉支链并按西→东或南→北确定性定向，同时记录各成员精确弧长区间。"""
    if len(ordered_items) == 1 and _is_closed_loop(ordered_items[0][0]["xy"]):
        road = ordered_items[0][0]
        quantized = common.quantize_xy_list(
            [[float(p[0]), float(p[1])] for p in road["xy"]], 1,
        )
        _, total_raw = _polyline_arcs(quantized)
        return quantized, {road["segment_key"]: (0.0, total_raw, False)}

    spine: list[list[float]] = []
    raw_ranges: list[tuple[str, int, int, bool]] = []
    for road, rev in ordered_items:
        pts = list(reversed(road["xy"])) if rev else road["xy"]
        start_idx = len(spine) - 1 if spine else 0
        for pt in pts:
            p = [float(pt[0]), float(pt[1])]
            if not spine or math.hypot(p[0] - spine[-1][0], p[1] - spine[-1][1]) > 0.2:
                spine.append(p)
        end_idx = max(start_idx, len(spine) - 1)
        raw_ranges.append((road["segment_key"], start_idx, end_idx, rev))

    quantized = common.quantize_xy_list(spine, 1)
    reversed_spine = False
    if len(quantized) >= 2:
        dx = quantized[-1][0] - quantized[0][0]
        dy = quantized[-1][1] - quantized[0][1]
        if math.hypot(dx, dy) > 0.2:
            if (abs(dx) >= abs(dy) and dx < 0) or (abs(dy) > abs(dx) and dy < 0):
                quantized.reverse()
                reversed_spine = True

    cum, total_raw = _polyline_arcs(quantized)
    last_idx = len(quantized) - 1
    member_ranges: dict[str, tuple[float, float, bool]] = {}
    for sk, i0, i1, rev in raw_ranges:
        if last_idx <= 0 or total_raw <= 0.0:
            member_ranges[sk] = (0.0, 0.0, False)
            continue
        if reversed_spine:
            j0 = max(0, min(last_idx, last_idx - i1))
            j1 = max(j0, min(last_idx, last_idx - i0))
            member_ranges[sk] = (cum[j0], cum[j1], not rev)
        else:
            j0 = max(0, min(last_idx, i0))
            j1 = max(j0, min(last_idx, i1))
            member_ranges[sk] = (cum[j0], cum[j1], rev)
    return quantized, member_ranges


def _compute_members(
    roads: list[dict],
    spine_xy: list[list[float]],
    spine_keys: set[str],
    check_dual_lane: bool,
    member_ranges: dict[str, tuple[float, float, bool]] | None = None,
) -> tuple[list[dict], float]:
    cum, total_m_raw = _polyline_arcs(spine_xy)
    total_m = round(total_m_raw, 1)
    members: list[dict] = []
    for road in roads:
        xy = road["xy"]
        if not xy:
            continue
        sk = road["segment_key"]
        if member_ranges is not None and sk in member_ranges:
            lo_raw, hi_raw, reversed_flag = member_ranges[sk]
            lo = max(0.0, min(total_m, lo_raw))
            hi = max(lo, min(total_m, hi_raw))
        elif len(roads) == 1 and _is_closed_loop(xy):
            lo, hi, reversed_flag = 0.0, total_m, False
        else:
            _, s_start, _, _ = _closest_on_polyline(xy[0], spine_xy, cum)
            _, s_end, _, _ = _closest_on_polyline(xy[-1], spine_xy, cum)
            reversed_flag = bool(s_end < s_start - 1e-6)
            lo = max(0.0, min(total_m, min(s_start, s_end)))
            hi = max(lo, min(total_m, max(s_start, s_end)))
        s0_m = round(lo, 1)
        s1_m = round(hi, 1)
        if s1_m > total_m:
            s1_m = total_m
        if s0_m > s1_m:
            s0_m = s1_m
        if total_m > 0.0:
            u0 = round(max(0.0, min(1.0, s0_m / total_m)), 4)
            u1 = round(max(u0, min(1.0, s1_m / total_m)), 4)
        else:
            u0, u1 = 0.0, 0.0
        dual_lane = False
        if check_dual_lane and sk not in spine_keys:
            samples = _sample_polyline(xy, step_m=15.0)
            dists = sorted(_closest_on_polyline(pt, spine_xy, cum)[0] for pt in samples)
            med_dist = dists[len(dists) // 2] if dists else math.inf
            _, member_len = _polyline_arcs(xy)
            span_ratio = (hi - lo) / max(member_len, 1e-6)
            if med_dist <= DUAL_LANE_DIST_M and span_ratio >= DUAL_LANE_OVERLAP_RATIO:
                dual_lane = True
        members.append({
            "segment_key": sk,
            "osm_id": road["osm_id"],
            "name": road["name"],
            "s0_m": s0_m,
            "s1_m": s1_m,
            "u0": u0,
            "u1": u1,
            "reversed": reversed_flag,
            "dual_lane": dual_lane,
        })
    members.sort(key=lambda m: (m["s0_m"], m["s1_m"], 1 if m["dual_lane"] else 0, m["segment_key"]))
    return members, total_m


def _corridor_bbox(roads: list[dict], spine_xy: list[list[float]]) -> list[float]:
    xs = [p[0] for p in spine_xy]
    ys = [p[1] for p in spine_xy]
    for r in roads:
        for p in r["xy"]:
            xs.append(p[0])
            ys.append(p[1])
    if not xs:
        return [0.0, 0.0, 0.0, 0.0]
    return [round(min(xs), 1), round(min(ys), 1), round(max(xs), 1), round(max(ys), 1)]


def _corridor_districts(roads: list[dict]) -> list[str]:
    dset = {r["district_id"] for r in roads if r.get("district_id")}
    return sorted(dset, key=lambda d: (_DISTRICT_ORDER.get(d, 99), d))


def _corridor_tier(roads: list[dict]) -> str:
    return min((r["road_tier"] for r in roads), key=lambda t: _TIER_ORDER.get(t, 9))


def _connected_components(roads: list[dict], threshold_m: float) -> list[list[dict]]:
    n = len(roads)
    if n <= 1:
        return [list(roads)] if roads else []
    bboxes = [_poly_bbox(r["xy"]) for r in roads]
    adj: list[list[int]] = [[] for _ in range(n)]
    for i in range(n):
        for j in range(i + 1, n):
            if not _bboxes_within(bboxes[i], bboxes[j], threshold_m):
                continue
            if _polyline_distance(roads[i]["xy"], roads[j]["xy"], early_stop=threshold_m) <= threshold_m:
                adj[i].append(j)
                adj[j].append(i)
    seen = [False] * n
    comps: list[list[dict]] = []
    for i in range(n):
        if seen[i]:
            continue
        stack = [i]
        seen[i] = True
        comp: list[dict] = []
        while stack:
            u = stack.pop()
            comp.append(roads[u])
            for v in adj[u]:
                if not seen[v]:
                    seen[v] = True
                    stack.append(v)
        comp.sort(key=lambda r: (r["osm_id"], r["segment_key"]))
        comps.append(comp)
    comps.sort(key=lambda c: (
        min(p[0] for r in c for p in r["xy"]),
        min(p[1] for r in c for p in r["xy"]),
        min(r["osm_id"] for r in c),
    ))
    return comps


class _UnionFind:
    def __init__(self, n: int) -> None:
        self.parent = list(range(n))

    def find(self, x: int) -> int:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            if ra < rb:
                self.parent[rb] = ra
            else:
                self.parent[ra] = rb


class _SegmentGrid:
    """简单 2D 网格索引，加速线-点近邻查询。"""

    def __init__(self, cell_size: float = GRID_CELL_M) -> None:
        self.cell_size = cell_size
        self.cells: dict[tuple[int, int], list[tuple[int, float, float, float, float]]] = defaultdict(list)

    def add_polyline(self, owner_idx: int, xy: list) -> None:
        cs = self.cell_size
        for (ax, ay), (bx, by) in zip(xy, xy[1:]):
            ix0 = int(math.floor(min(ax, bx) / cs))
            ix1 = int(math.floor(max(ax, bx) / cs))
            iy0 = int(math.floor(min(ay, by) / cs))
            iy1 = int(math.floor(max(ay, by) / cs))
            item = (owner_idx, float(ax), float(ay), float(bx), float(by))
            for ix in range(ix0, ix1 + 1):
                for iy in range(iy0, iy1 + 1):
                    self.cells[(ix, iy)].append(item)

    def query_near(
        self,
        px: float,
        py: float,
        radius: float,
        exclude_owner: int = -1,
    ) -> dict[int, tuple[float, float, float]]:
        """返回 {owner_idx: (min_dist, qx, qy)}（仅包含距离 <= radius 的命中）。"""
        cs = self.cell_size
        ix0 = int(math.floor((px - radius) / cs))
        ix1 = int(math.floor((px + radius) / cs))
        iy0 = int(math.floor((py - radius) / cs))
        iy1 = int(math.floor((py + radius) / cs))
        hits: dict[int, tuple[float, float, float]] = {}
        for ix in range(ix0, ix1 + 1):
            for iy in range(iy0, iy1 + 1):
                bucket = self.cells.get((ix, iy))
                if not bucket:
                    continue
                for owner, ax, ay, bx, by in bucket:
                    if owner == exclude_owner:
                        continue
                    dist, qx, qy = _point_to_segment_dist(px, py, ax, ay, bx, by)
                    if dist <= radius:
                        prev = hits.get(owner)
                        if prev is None or dist < prev[0]:
                            hits[owner] = (dist, qx, qy)
        return hits


def _build_main_corridors(catalog: dict) -> tuple[list[dict], _SegmentGrid]:
    by_norm: dict[str, list[dict]] = defaultdict(list)
    for road in catalog["roads"]:
        norm = normalize_road_name(road["name"])
        if norm != "未命名":
            by_norm[norm].append(road)

    raw_corridors: list[dict] = []
    for norm_name in sorted(by_norm):
        roads = by_norm[norm_name]
        comps = _connected_components(roads, MAIN_CONNECT_M)
        expanded: list[tuple[list[dict], list[list[float]], list[dict], float]] = []
        for comp in comps:
            pending = [comp]
            while pending:
                cur_comp = pending.pop(0)
                spine_xy, spine_keys = _build_main_spine(cur_comp)
                members, total_m = _compute_members(cur_comp, spine_xy, spine_keys, check_dual_lane=True)
                dual_keys = {m["segment_key"] for m in members if m["dual_lane"]}
                leftover_roads = [
                    r for r in cur_comp
                    if r["segment_key"] not in spine_keys and r["segment_key"] not in dual_keys
                ]
                if leftover_roads and len(leftover_roads) < len(cur_comp):
                    keep_roads = [
                        r for r in cur_comp
                        if r["segment_key"] in spine_keys or r["segment_key"] in dual_keys
                    ]
                    members, total_m = _compute_members(keep_roads, spine_xy, spine_keys, check_dual_lane=True)
                    expanded.append((keep_roads, spine_xy, members, total_m))
                    pending.extend(_connected_components(leftover_roads, MAIN_CONNECT_M))
                else:
                    expanded.append((cur_comp, spine_xy, members, total_m))
        for comp_idx, (comp, spine_xy, members, total_m) in enumerate(expanded):
            districts = _corridor_districts(comp)
            display_name = norm_name
            if len(expanded) > 1:
                dist_label = common.DISTRICT_ID_TO_NAME.get(districts[0], "") if districts else ""
                if dist_label:
                    display_name = f"{norm_name}（{dist_label}段）"
                else:
                    display_name = f"{norm_name} #{comp_idx + 1}"
            min_osm = min(r["osm_id"] for r in comp)
            raw_corridors.append({
                "corridor_id": f"main-{min_osm}",
                "base_name": norm_name,
                "name": display_name,
                "kind": "main",
                "road_tier": _corridor_tier(comp),
                "districts": districts,
                "total_m": total_m,
                "bbox": _corridor_bbox(comp, spine_xy),
                "spine_xy": spine_xy,
                "members": members,
                "roads": comp,
            })

    # 若同一规范名拆分后的多段落在同一片区导致重名，追加紧凑序号确保唯一。
    name_counts: dict[str, list[dict]] = defaultdict(list)
    for c in raw_corridors:
        name_counts[c["name"]].append(c)
    for group in name_counts.values():
        if len(group) > 1:
            group.sort(key=lambda c: (c["bbox"][0], c["bbox"][1], c["corridor_id"]))
            for idx, c in enumerate(group, start=1):
                c["name"] = f"{c['name']} #{idx}"

    # 确保 corridor_id 严格唯一。
    used_ids: set[str] = set()
    raw_corridors.sort(key=lambda c: (
        c["base_name"], c["bbox"][0], c["bbox"][1], c["members"][0]["segment_key"],
    ))
    for c in raw_corridors:
        cid = c["corridor_id"]
        if cid in used_ids:
            seq = 2
            while f"{cid}-{seq}" in used_ids:
                seq += 1
            cid = f"{cid}-{seq}"
            c["corridor_id"] = cid
        used_ids.add(cid)

    main_grid = _SegmentGrid()
    for idx, c in enumerate(raw_corridors):
        for r in c["roads"]:
            main_grid.add_polyline(idx, r["xy"])
    return raw_corridors, main_grid


def _split_unnamed_tier_into_chains(
    roads: list[dict],
    main_grid: _SegmentGrid,
) -> list[list[tuple[dict, bool]]]:
    """按 8m 端距聚类节点，在真岔口（>=3 路）或主干接口（<=10m）处断开成 2 度链。"""
    n = len(roads)
    if n == 0:
        return []
    roads_sorted = sorted(roads, key=lambda r: (r["osm_id"], r["segment_key"]))
    endpoints: list[tuple[float, float]] = []
    for r in roads_sorted:
        endpoints.append((float(r["xy"][0][0]), float(r["xy"][0][1])))
        endpoints.append((float(r["xy"][-1][0]), float(r["xy"][-1][1])))

    # 用网格把 8m 内的端点聚类成拓扑节点。
    uf = _UnionFind(2 * n)
    cs = BRANCH_LINK_M
    buckets: dict[tuple[int, int], list[int]] = defaultdict(list)
    for idx, (px, py) in enumerate(endpoints):
        buckets[(int(math.floor(px / cs)), int(math.floor(py / cs)))].append(idx)
    for idx, (px, py) in enumerate(endpoints):
        ix = int(math.floor(px / cs))
        iy = int(math.floor(py / cs))
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for other in buckets.get((ix + dx, iy + dy), ()):
                    if other <= idx:
                        continue
                    ox, oy = endpoints[other]
                    if math.hypot(px - ox, py - oy) <= BRANCH_LINK_M:
                        uf.union(idx, other)

    node_edges: dict[int, list[tuple[int, int]]] = defaultdict(list)
    edge_nodes: list[tuple[int, int]] = []
    node_pts: dict[int, list[tuple[float, float]]] = defaultdict(list)
    for ei in range(n):
        nu = uf.find(2 * ei)
        nv = uf.find(2 * ei + 1)
        edge_nodes.append((nu, nv))
        node_edges[nu].append((ei, 0))
        node_edges[nv].append((ei, 1))
        node_pts[nu].append(endpoints[2 * ei])
        node_pts[nv].append(endpoints[2 * ei + 1])

    # 计算哪些节点是断点：度数 != 2（含 >=3 真岔口或 1 度端点）或邻近主干走廊接口。
    split_nodes: set[int] = set()
    for node, inc in node_edges.items():
        if len(inc) != 2:
            split_nodes.add(node)
            continue
        if any(main_grid.query_near(px, py, BRANCH_MAIN_SPLIT_M) for px, py in node_pts[node]):
            split_nodes.add(node)

    visited = [False] * n
    chains: list[list[tuple[dict, bool]]] = []

    def walk(start_node: int, start_edge: int, start_end_idx: int) -> list[tuple[dict, bool]]:
        chain: list[tuple[dict, bool]] = []
        cur_node = start_node
        cur_edge = start_edge
        cur_end = start_end_idx
        while True:
            visited[cur_edge] = True
            rev = (cur_end == 1)
            chain.append((roads_sorted[cur_edge], rev))
            nu, nv = edge_nodes[cur_edge]
            nxt_node = nv if cur_end == 0 else nu
            if nxt_node in split_nodes or nxt_node == start_node:
                break
            candidates = [(e, end_i) for e, end_i in node_edges[nxt_node] if not visited[e]]
            if len(candidates) != 1:
                break
            cur_edge, cur_end = candidates[0]
            cur_node = nxt_node
        return chain

    # 先从所有断点出发提取开链。
    for node in sorted(split_nodes):
        for ei, end_idx in sorted(node_edges[node]):
            if not visited[ei]:
                chains.append(walk(node, ei, end_idx))

    # 再处理剩余纯环链（全部 2 度节点且不碰主干）。
    for ei in range(n):
        if visited[ei]:
            continue
        nu, _ = edge_nodes[ei]
        chains.append(walk(nu, ei, 0))
    return chains


def _cardinal_suffix(from_xy: tuple[float, float], to_xy: tuple[float, float]) -> str:
    dx = to_xy[0] - from_xy[0]
    dy = to_xy[1] - from_xy[1]
    if abs(dx) >= abs(dy):
        return "东侧支路" if dx >= 0 else "西侧支路"
    return "北侧支路" if dy >= 0 else "南侧支路"


def _build_building_lookup(catalog: dict) -> list[dict]:
    items: list[dict] = []
    b_index = catalog["buildings_index"]
    for poly in catalog["buildings_geo"]:
        if not poly.get("registered") or not poly.get("building_ids"):
            continue
        bid = poly["building_ids"][0]
        b = b_index.get(bid)
        if not b:
            continue
        short_name = _short_building_name(b.get("name", ""))
        if not short_name:
            continue
        items.append({
            "building_id": bid,
            "short_name": short_name,
            "center": (float(poly["center"][0]), float(poly["center"][1])),
            "xy": poly["xy"],
            "bbox": _poly_bbox(poly["xy"]),
        })
    items.sort(key=lambda it: it["building_id"])
    return items


def _nearest_building(
    spine_xy: list[list[float]],
    buildings: list[dict],
    radius_m: float = BUILDING_SEARCH_M,
) -> str:
    if not spine_xy or not buildings:
        return ""
    s_bbox = _poly_bbox(spine_xy)
    mid_idx = len(spine_xy) // 2
    mid_pt = (spine_xy[mid_idx][0], spine_xy[mid_idx][1])
    best_dist = radius_m + 1e-9
    best_name = ""
    best_bid = ""
    for b in buildings:
        if not _bboxes_within(s_bbox, b["bbox"], radius_m):
            continue
        d_center, _, _, _ = _closest_on_polyline(b["center"], spine_xy)
        d = d_center
        if d > radius_m:
            d = _polyline_distance(spine_xy, b["xy"], early_stop=best_dist)
        else:
            d_mid = math.hypot(mid_pt[0] - b["center"][0], mid_pt[1] - b["center"][1])
            d = min(d, d_mid)
        if d < best_dist or (abs(d - best_dist) < 1e-6 and b["building_id"] < best_bid):
            best_dist = d
            best_name = b["short_name"]
            best_bid = b["building_id"]
    return best_name if best_dist <= radius_m else ""


def _build_branch_corridors(
    catalog: dict,
    main_corridors: list[dict],
    main_grid: _SegmentGrid,
) -> list[dict]:
    by_tier: dict[str, list[dict]] = defaultdict(list)
    for road in catalog["roads"]:
        if normalize_road_name(road["name"]) == "未命名":
            by_tier[road["road_tier"]].append(road)

    buildings = _build_building_lookup(catalog)
    branches: list[dict] = []

    for tier in ("primary", "secondary", "foot"):
        chains = _split_unnamed_tier_into_chains(by_tier.get(tier, []), main_grid)
        for chain in chains:
            roads = [r for r, _ in chain]
            spine_xy, member_ranges = _build_branch_spine(chain)
            spine_keys = {r["segment_key"] for r in roads}
            members, total_m = _compute_members(
                roads, spine_xy, spine_keys, check_dual_lane=False, member_ranges=member_ranges,
            )
            districts = _corridor_districts(roads)
            dist_name = common.DISTRICT_ID_TO_NAME.get(districts[0], "校园") if districts else "校园"

            # 查找端点连接的主干走廊（优先端点，兜底全折线顶点）。
            end_hits: dict[int, tuple[float, float, float]] = {}
            for pt in (spine_xy[0], spine_xy[-1]):
                for m_idx, hit in main_grid.query_near(pt[0], pt[1], JUNCTION_DETECT_M).items():
                    prev = end_hits.get(m_idx)
                    if prev is None or hit[0] < prev[0]:
                        end_hits[m_idx] = hit
            if not end_hits:
                for pt in spine_xy:
                    for m_idx, hit in main_grid.query_near(pt[0], pt[1], JUNCTION_DETECT_M).items():
                        prev = end_hits.get(m_idx)
                        if prev is None or hit[0] < prev[0]:
                            end_hits[m_idx] = hit

            # 按主干名去重并确定性排序。
            attached_by_name: dict[str, tuple[float, float, float, int]] = {}
            for m_idx, (dist, qx, qy) in end_hits.items():
                m_name = main_corridors[m_idx]["name"]
                prev = attached_by_name.get(m_name)
                if prev is None or dist < prev[0]:
                    attached_by_name[m_name] = (dist, qx, qy, m_idx)
            attached = sorted(attached_by_name.items(), key=lambda kv: (kv[0], kv[1][3]))

            near_bld = _nearest_building(spine_xy, buildings, BUILDING_SEARCH_M)
            if len(attached) >= 2:
                name_a, name_b = attached[0][0], attached[1][0]
                base_name = f"{name_a}—{name_b}连接道"
            elif len(attached) == 1:
                m_name = attached[0][0]
                if near_bld:
                    base_name = f"{m_name}岔口 · {near_bld}旁"
                else:
                    _, qx, qy, _ = attached[0][1]
                    d0 = math.hypot(spine_xy[0][0] - qx, spine_xy[0][1] - qy)
                    d1 = math.hypot(spine_xy[-1][0] - qx, spine_xy[-1][1] - qy)
                    far_pt = spine_xy[-1] if d1 >= d0 else spine_xy[0]
                    base_name = f"{m_name}岔口 · {_cardinal_suffix((qx, qy), (far_pt[0], far_pt[1]))}"
            else:
                if near_bld:
                    base_name = f"{dist_name}支路 · {near_bld}旁"
                else:
                    base_name = f"{dist_name}支路"

            min_osm = min(r["osm_id"] for r in roads)
            branches.append({
                "corridor_id": f"branch-{min_osm}",
                "name": base_name,
                "near_bld": near_bld,
                "is_pair_link": len(attached) >= 2,
                "kind": "branch",
                "road_tier": tier,
                "districts": districts,
                "total_m": total_m,
                "bbox": _corridor_bbox(roads, spine_xy),
                "spine_xy": spine_xy,
                "members": members,
                "roads": roads,
            })

    # 对重名支路先用最近建筑简称区分，仍重名时追加紧凑序号 #1/#2。
    groups: dict[str, list[dict]] = defaultdict(list)
    for b in branches:
        groups[b["name"]].append(b)
    for name, items in groups.items():
        if len(items) <= 1:
            continue
        if all(it["is_pair_link"] for it in items):
            subgroups: dict[str, list[dict]] = defaultdict(list)
            for it in items:
                label = f"{name} · {it['near_bld']}旁" if it["near_bld"] else name
                it["name"] = label
                subgroups[label].append(it)
            for sub_items in subgroups.values():
                if len(sub_items) > 1:
                    sub_items.sort(key=lambda c: (c["bbox"][0], c["bbox"][1], c["members"][0]["segment_key"]))
                    for idx, it in enumerate(sub_items, start=1):
                        it["name"] = f"{it['name']} #{idx}"
        else:
            items.sort(key=lambda c: (c["bbox"][0], c["bbox"][1], c["members"][0]["segment_key"]))
            for idx, it in enumerate(items, start=1):
                it["name"] = f"{name} #{idx}"

    # 确保支路 corridor_id 唯一且排序确定。
    branches.sort(key=lambda c: (
        _TIER_ORDER.get(c["road_tier"], 9),
        c["name"],
        c["bbox"][0],
        c["bbox"][1],
        c["members"][0]["segment_key"],
    ))
    used_ids: set[str] = set()
    for b in branches:
        cid = b["corridor_id"]
        if cid in used_ids:
            seq = 2
            while f"{cid}-{seq}" in used_ids:
                seq += 1
            cid = f"{cid}-{seq}"
            b["corridor_id"] = cid
        used_ids.add(cid)
    return branches


def _attach_junctions(corridors: list[dict]) -> None:
    """检测每条走廊与其他走廊在 18m 内的交汇点，并在 25m 里程窗口内去重。"""
    grid = _SegmentGrid()
    spines_cum: list[list[float]] = []
    spines_total: list[float] = []
    for idx, c in enumerate(corridors):
        cum, total = _polyline_arcs(c["spine_xy"])
        spines_cum.append(cum)
        spines_total.append(total)
        for r in c["roads"]:
            grid.add_polyline(idx, r["xy"])

    raw_hits: list[dict[int, list[tuple[float, float, float, float]]]] = [
        defaultdict(list) for _ in corridors
    ]

    for a_idx, c_a in enumerate(corridors):
        # 检查所有成员折线的顶点（涵盖端点与中段交汇，以及双幅副道接口）。
        seen_pts: set[tuple[int, int]] = set()
        for r in c_a["roads"]:
            xy = r["xy"]
            if not xy:
                continue
            for pt in xy:
                px, py = float(pt[0]), float(pt[1])
                key = (round(px * 2), round(py * 2))
                if key in seen_pts:
                    continue
                seen_pts.add(key)
                hits = grid.query_near(px, py, JUNCTION_DETECT_M, exclude_owner=a_idx)
                for b_idx, (dist, qx, qy) in hits.items():
                    _, s_a, ax, ay = _closest_on_polyline((px, py), c_a["spine_xy"], spines_cum[a_idx])
                    _, s_b, bx, by = _closest_on_polyline((qx, qy), corridors[b_idx]["spine_xy"], spines_cum[b_idx])
                    raw_hits[a_idx][b_idx].append((s_a, dist, ax, ay))
                    raw_hits[b_idx][a_idx].append((s_b, dist, bx, by))

    for a_idx, c_a in enumerate(corridors):
        total_m = spines_total[a_idx]
        junctions: list[dict] = []
        for b_idx, pts in raw_hits[a_idx].items():
            pts.sort(key=lambda item: (item[0], item[1]))
            # 按 25m 窗口聚类，每个窗口保留距离最近的一处交汇刻度。
            clusters: list[list[tuple[float, float, float, float]]] = []
            for item in pts:
                if not clusters or item[0] - clusters[-1][0][0] > JUNCTION_DEDUP_M:
                    clusters.append([item])
                else:
                    clusters[-1].append(item)
            target = corridors[b_idx]
            kept: list[tuple[float, float, float, float]] = []
            for cl in clusters:
                best_item = min(cl, key=lambda item: (item[1], item[0]))
                if kept and best_item[0] - kept[-1][0] <= JUNCTION_DEDUP_M:
                    if best_item[1] < kept[-1][1]:
                        kept[-1] = best_item
                else:
                    kept.append(best_item)
            for best_s, _, best_x, best_y in kept:
                s_val = round(max(0.0, min(total_m, best_s)), 1)
                u_val = round(max(0.0, min(1.0, s_val / total_m)), 4) if total_m > 0.0 else 0.0
                junctions.append({
                    "s_m": s_val,
                    "u": u_val,
                    "xy": [round(best_x, 1), round(best_y, 1)],
                    "target_corridor_id": target["corridor_id"],
                    "target_name": target["name"],
                    "target_kind": target["kind"],
                })
        junctions.sort(key=lambda j: (
            j["s_m"],
            0 if j["target_kind"] == "main" else 1,
            j["target_name"],
            j["target_corridor_id"],
        ))
        c_a["junctions"] = junctions


def build_corridors(catalog: dict) -> tuple[list[dict], dict[str, str]]:
    """从全精度校园底图目录构建全校「主干走廊 + 岔路口/支路」拓扑模型。

    返回 ``(corridors, seg_to_corridor_id)``：
    - ``corridors``：主干走廊在前、支路在后，所有字段均为 JSON 友好纯值；
    - ``seg_to_corridor_id``：每条 ``segment_key``（覆盖全部逻辑路与跨界延展段）
      到唯一 ``corridor_id`` 的确定性映射。
    """
    main_corridors, main_grid = _build_main_corridors(catalog)
    branch_corridors = _build_branch_corridors(catalog, main_corridors, main_grid)
    combined = main_corridors + branch_corridors
    _attach_junctions(combined)

    corridors: list[dict[str, Any]] = []
    seg_to_corridor_id: dict[str, str] = {}
    for c in combined:
        cid = c["corridor_id"]
        for member in c["members"]:
            sk = member["segment_key"]
            if sk in seg_to_corridor_id:
                raise RuntimeError(f"重复分配道路折线 {sk} 到多个走廊")
            seg_to_corridor_id[sk] = cid
        corridors.append({
            "corridor_id": cid,
            "name": c["name"],
            "kind": c["kind"],
            "road_tier": c["road_tier"],
            "districts": c["districts"],
            "total_m": c["total_m"],
            "bbox": c["bbox"],
            "spine_xy": c["spine_xy"],
            "members": c["members"],
            "junctions": c["junctions"],
        })
    return corridors, seg_to_corridor_id
