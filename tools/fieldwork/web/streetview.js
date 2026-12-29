/* SPDX-License-Identifier: MIT */
import {
  RATING_LABEL, RATING_RANK, corridorKindText, formatCorridorLen,
  polylineArcs, projectToPolyline, samplePolyline, segTimeOfDay,
} from './map.js';

const $ = id => document.getElementById(id);
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const yaw = (dx, dy) => Math.atan2(dy, dx) * 180 / Math.PI;
const compass = deg => Math.round(((90 - deg) % 360 + 360) % 360) % 360;
const PITCH = -4;
const WALK_SPEED_MPS = 12;
const JUNC_CLUSTER_DP = 0.04;
const NO_ENGINE = '本机未挂载实时 3D 校园，左侧实拍与道路进度仍可正常使用。';

function humanizeLabel(text) {
  return String(text || '')
    .replace(/\bOPTIX\b\s*/gi, '智能')
    .replace(/\bCycles\b/gi, '照片级')
    .replace(/\bCUDA\b/gi, '显卡')
    .replace(/整校底本/g, '校园场景')
    .replace(/\s{2,}/g, ' ')
    .trim();
}

function humanizeDevice(device) {
  if (!device) return '';
  const text = String(device);
  if (/3080|optix|cuda|gpu/i.test(text)) return '3080';
  if (/cpu/i.test(text)) return 'CPU';
  return humanizeLabel(text);
}

function parseEndpoints(label, fallbackStart = '道路起点', fallbackEnd = '道路终点') {
  if (!label) return [fallbackStart, fallbackEnd];
  const parts = String(label).split('→').map(s => s.trim()).filter(Boolean);
  if (parts.length >= 2) return [parts[0], parts[parts.length - 1]];
  if (parts.length === 1) return [parts[0], parts[0]];
  return [fallbackStart, fallbackEnd];
}

function roadCamera(road, u, direction, arcs) {
  const point = samplePolyline(road.xy, u, arcs);
  if (!point) return null;
  const { x, y, tx, ty } = point;
  const sign = direction === 'reverse' ? -1 : 1;
  return { x, y, tx, ty, yaw_deg: yaw(sign * tx, sign * ty) };
}

function corridorSpineCamera(spine, spineArcs, totalM, sM, corridorDir) {
  if (!spine || spine.length < 2) return null;
  const effTotal = totalM > 1e-6 ? totalM : spineArcs.totalLen;
  const u = effTotal > 1e-6 ? clamp(sM / effTotal, 0, 1) : 0;
  const pt = samplePolyline(spine, u, spineArcs);
  if (!pt) return null;
  const sign = corridorDir === 'reverse' ? -1 : 1;
  return { x: pt.x, y: pt.y, tx: pt.tx, ty: pt.ty, yaw_deg: yaw(sign * pt.tx, sign * pt.ty) };
}

// Build strictly ordered (t, u, p) knots for a pass so scrubber <-> video stay locked inside [t_start, t_end].
function buildPassKnots(road, pass, route, arcs) {
  if (!pass) return null;
  const tStart = Number.isFinite(pass.t_start) ? pass.t_start : 0;
  const tEnd = Number.isFinite(pass.t_end) ? Math.max(tStart, pass.t_end) : tStart;
  const totalT = tEnd - tStart;
  const u0 = Number.isFinite(pass.u0) ? clamp(pass.u0, 0, 1) : 0;
  const u1 = Number.isFinite(pass.u1) ? clamp(pass.u1, u0, 1) : 1;
  const spanU = u1 - u0;
  const isStationary = pass.direction === 'stationary';
  const segment = route?.segments?.[pass.seg_idx];
  const rawAnchors = (segment?.anchors || []).filter(
    a => Array.isArray(a.xy) && a.xy.length === 2 && Number.isFinite(a.t_sec)
  );

  const knots = [];
  for (const a of rawAnchors) {
    const t = clamp(a.t_sec, tStart, tEnd);
    const u = clamp(projectToPolyline(a.xy, road.xy, arcs.cum, arcs.totalLen), u0, u1);
    const prev = knots.at(-1);
    if (prev && t < prev.t) continue;
    if (prev && Math.abs(t - prev.t) < 1e-4) {
      prev.u = u;
    } else {
      knots.push({ t, u });
    }
  }

  // Stationary passes follow the actual anchor trend so decreasing u never locks p at 1.
  let reverse = pass.direction === 'reverse';
  if (isStationary && knots.length >= 2) {
    const du = knots.at(-1).u - knots[0].u;
    if (Math.abs(du) > 1e-5) reverse = du < 0;
  }
  const startU = reverse ? u1 : u0;
  const endU = reverse ? u0 : u1;

  if (!knots.length) {
    return [
      { t: tStart, u: startU, p: 0 },
      { t: tEnd, u: endU, p: 1 },
    ];
  }

  let minU = Infinity, maxU = -Infinity;
  for (const k of knots) {
    if (k.u < minU) minU = k.u;
    if (k.u > maxU) maxU = k.u;
  }
  const rawCount = knots.length;
  const ancSpanU = maxU - minU;
  const useTimeLinear = isStationary || rawCount <= 1 || spanU <= 1e-5 || totalT <= 1e-6 || ancSpanU < 1e-3;

  const hasStartAnchor = knots[0].t <= tStart + 1e-4;
  const hasEndAnchor = knots.at(-1).t >= tEnd - 1e-4;
  const effU0 = (!useTimeLinear && (hasStartAnchor || hasEndAnchor))
    ? (reverse ? (hasEndAnchor ? minU : u0) : (hasStartAnchor ? minU : u0))
    : u0;
  const effU1 = (!useTimeLinear && (hasStartAnchor || hasEndAnchor))
    ? (reverse ? (hasStartAnchor ? maxU : u1) : (hasEndAnchor ? maxU : u1))
    : u1;
  const effSpanU = effU1 - effU0;

  if (knots[0].t > tStart + 1e-4) {
    knots.unshift({ t: tStart, u: useTimeLinear ? startU : (reverse ? effU1 : effU0) });
  } else {
    knots[0].t = tStart;
    if (useTimeLinear && rawCount === 1) knots[0].u = startU;
  }
  if (knots.at(-1).t < tEnd - 1e-4) {
    knots.push({ t: tEnd, u: useTimeLinear ? endU : (reverse ? effU0 : effU1) });
  } else {
    knots.at(-1).t = tEnd;
    if (useTimeLinear && rawCount === 1) knots.at(-1).u = endU;
  }

  if (useTimeLinear || effSpanU <= 1e-5) {
    const denom = Math.max(1e-6, totalT);
    let bestP = 0;
    for (let i = 0; i < knots.length; i++) {
      const knot = knots[i];
      const p = i === 0 ? 0 : (i === knots.length - 1 ? 1 : clamp((knot.t - tStart) / denom, 0, 1));
      knot.p = p;
      if (isStationary && rawCount >= 2 && ancSpanU > 1e-5) {
        const rawP = clamp(reverse ? (maxU - knot.u) / ancSpanU : (knot.u - minU) / ancSpanU, 0, 1);
        bestP = Math.max(bestP, rawP);
        knot.u = reverse ? (maxU - bestP * ancSpanU) : (minU + bestP * ancSpanU);
      } else {
        knot.u = spanU > 1e-5 ? (reverse ? (u1 - p * spanU) : (u0 + p * spanU)) : knot.u;
      }
    }
    return knots;
  }

  let bestProgress = 0;
  for (const knot of knots) {
    const p = clamp(reverse ? (effU1 - knot.u) / effSpanU : (knot.u - effU0) / effSpanU, 0, 1);
    bestProgress = Math.max(bestProgress, p);
    knot.u = reverse ? (effU1 - bestProgress * effSpanU) : (effU0 + bestProgress * effSpanU);
    knot.p = bestProgress;
  }
  const pMin = knots[0].p;
  const pMax = knots.at(-1).p;
  if (pMax - pMin < 1e-4) {
    const denom = Math.max(1e-6, totalT);
    for (let i = 0; i < knots.length; i++) {
      const p = i === 0 ? 0 : (i === knots.length - 1 ? 1 : clamp((knots[i].t - tStart) / denom, 0, 1));
      knots[i].p = p;
      knots[i].u = reverse ? (u1 - p * spanU) : (u0 + p * spanU);
    }
  } else {
    for (const knot of knots) {
      knot.p = clamp((knot.p - pMin) / (pMax - pMin), 0, 1);
    }
    knots[0].p = 0;
    knots.at(-1).p = 1;
  }
  return knots;
}

function progressToTime(knots, progress, tStart, tEnd) {
  const p = clamp(progress, 0, 1);
  if (!knots?.length || knots.length === 1) return tStart;
  if (p <= 0) return tStart;
  if (p >= 1) return tEnd;
  for (let i = 0; i < knots.length - 1; i++) {
    const a = knots[i], b = knots[i + 1];
    if (p <= b.p || i === knots.length - 2) {
      const dp = b.p - a.p;
      const f = dp > 1e-6 ? clamp((p - a.p) / dp, 0, 1) : 0;
      return clamp(a.t + f * (b.t - a.t), tStart, tEnd);
    }
  }
  return tEnd;
}

function timeToProgressAndU(knots, t, u0, u1, reverse) {
  if (!knots?.length) return { p: 0, u: reverse ? u1 : u0 };
  const first = knots[0], last = knots.at(-1);
  if (t <= first.t) return { p: first.p ?? 0, u: first.u };
  if (t >= last.t) return { p: last.p ?? 1, u: last.u };
  for (let i = 0; i < knots.length - 1; i++) {
    const a = knots[i], b = knots[i + 1];
    if (t <= b.t) {
      const dt = b.t - a.t;
      const f = dt > 1e-6 ? clamp((t - a.t) / dt, 0, 1) : 0;
      const u = clamp(a.u + f * (b.u - a.u), u0, u1);
      const p = clamp((a.p ?? 0) + f * ((b.p ?? 1) - (a.p ?? 0)), 0, 1);
      return { p, u };
    }
  }
  return { p: 1, u: reverse ? u0 : u1 };
}

export function memberSToP(s, totalM, corridorDir) {
  if (!(totalM > 1e-6)) return 0;
  const cs = clamp(s, 0, totalM);
  return corridorDir === 'reverse' ? (totalM - cs) / totalM : cs / totalM;
}

export function passDirOnCorridor(pass, member, corridorDir) {
  if (!pass) return corridorDir;
  if (pass.direction === 'stationary') return corridorDir;
  return ((pass.direction === 'forward') !== Boolean(member?.reversed)) ? 'forward' : 'reverse';
}

function corridorKnotsToTimeAndU(clip, cp) {
  const { knots, p0, p1, pass } = clip;
  const tStart = Number.isFinite(pass.t_start) ? pass.t_start : 0;
  const tEnd = Number.isFinite(pass.t_end) ? Math.max(tStart, pass.t_end) : tStart;
  const c = clamp(cp, p0, p1);
  if (!knots?.length) return { t_sec: tStart, u: clamp(pass.u0 ?? 0, 0, 1), cp: c };
  if (c <= knots[0].cp + 1e-7) return { t_sec: knots[0].t, u: knots[0].u, cp: c };
  const last = knots.at(-1);
  if (c >= last.cp - 1e-7) return { t_sec: last.t, u: last.u, cp: c };
  for (let i = 0; i < knots.length - 1; i++) {
    const a = knots[i], b = knots[i + 1];
    if (c <= b.cp + 1e-7 || i === knots.length - 2) {
      const dcp = b.cp - a.cp;
      const f = dcp > 1e-7 ? clamp((c - a.cp) / dcp, 0, 1) : 0;
      const t_sec = clamp(a.t + f * (b.t - a.t), tStart, tEnd);
      const u = clamp(a.u + f * (b.u - a.u), pass.u0 ?? 0, pass.u1 ?? 1);
      return { t_sec, u, cp: c };
    }
  }
  return { t_sec: last.t, u: last.u, cp: c };
}

function corridorTimeToCpAndU(clip, tSec) {
  const { knots, p0, p1, pass } = clip;
  const tStart = Number.isFinite(pass.t_start) ? pass.t_start : 0;
  const tEnd = Number.isFinite(pass.t_end) ? Math.max(tStart, pass.t_end) : tStart;
  const t = clamp(tSec, tStart, tEnd);
  if (!knots?.length) return { cp: p0, u: clamp(pass.u0 ?? 0, 0, 1), t_sec: t };
  if (t <= knots[0].t + 1e-7) return { cp: knots[0].cp, u: knots[0].u, t_sec: t };
  const last = knots.at(-1);
  if (t >= last.t - 1e-7) return { cp: last.cp, u: last.u, t_sec: t };
  for (let i = 0; i < knots.length - 1; i++) {
    const a = knots[i], b = knots[i + 1];
    if (t <= b.t + 1e-7 || i === knots.length - 2) {
      const dt = b.t - a.t;
      const f = dt > 1e-7 ? clamp((t - a.t) / dt, 0, 1) : 0;
      const cp = clamp(a.cp + f * (b.cp - a.cp), p0, p1);
      const u = clamp(a.u + f * (b.u - a.u), pass.u0 ?? 0, pass.u1 ?? 1);
      return { cp, u, t_sec: t };
    }
  }
  return { cp: last.cp, u: last.u, t_sec: t };
}

export function buildCorridorTimeline(corridor, corridorDir, {
  roadsByKey, passesForRoad, routesById, timeMode = 'day', arcsByKey = null,
}) {
  const dir = corridorDir === 'reverse' ? 'reverse' : 'forward';
  const spine = Array.isArray(corridor?.spine_xy) ? corridor.spine_xy : [];
  const spineArcs = polylineArcs(spine);
  const totalM = Math.max(0, Number(corridor?.total_m) || spineArcs.totalLen || 0);
  const clips = [];

  for (const member of corridor?.members || []) {
    const road = roadsByKey?.get ? roadsByKey.get(member.segment_key) : roadsByKey?.[member.segment_key];
    if (!road) continue;
    const memberSpanM = Number(member.s1_m) - Number(member.s0_m);
    if (!(memberSpanM > 0.25) || !(totalM > 0.25)) continue;
    const arcs = (arcsByKey?.get ? arcsByKey.get(member.segment_key) : null) || polylineArcs(road.xy);
    const passes = passesForRoad(road, timeMode) || [];
    const sOfU = u => member.reversed
      ? member.s1_m - clamp(u, 0, 1) * memberSpanM
      : member.s0_m + clamp(u, 0, 1) * memberSpanM;

    for (const pass of passes) {
      if (passDirOnCorridor(pass, member, dir) !== dir) continue;
      const u0 = Number.isFinite(pass.u0) ? clamp(pass.u0, 0, 1) : 0;
      const u1 = Number.isFinite(pass.u1) ? clamp(pass.u1, u0, 1) : 1;
      if (u1 - u0 <= 1e-5) continue;

      const sU0 = sOfU(u0);
      const sU1 = sOfU(u1);
      const sLo = clamp(Math.min(sU0, sU1), 0, totalM);
      const sHi = clamp(Math.max(sU0, sU1), sLo, totalM);
      if (sHi - sLo <= 0.25) continue;

      const pA = memberSToP(sLo, totalM, dir);
      const pB = memberSToP(sHi, totalM, dir);
      const p0 = Math.min(pA, pB);
      const p1 = Math.max(pA, pB);
      if (p1 - p0 <= 1e-5) continue;

      const route = routesById?.get ? (routesById.get(pass.video_id) || null) : null;
      const baseKnots = buildPassKnots(road, pass, route, arcs);
      if (!baseKnots?.length) continue;

      const tStart = Number.isFinite(pass.t_start) ? pass.t_start : 0;
      const tEnd = Number.isFinite(pass.t_end) ? Math.max(tStart, pass.t_end) : tStart;
      const firstRawCp = memberSToP(sOfU(baseKnots[0].u), totalM, dir);
      const lastRawCp = memberSToP(sOfU(baseKnots.at(-1).u), totalM, dir);
      const flipStationary = pass.direction === 'stationary' && lastRawCp < firstRawCp - 1e-5;
      const dtTotal = Math.max(1e-6, tEnd - tStart);

      let bestCp = p0;
      let bestT = tStart;
      const cKnots = baseKnots.map((k, idx) => {
        const t = Math.max(bestT, clamp(k.t, tStart, tEnd));
        bestT = t;
        let rawCp;
        let u = clamp(k.u, u0, u1);
        if (flipStationary) {
          const frac = idx === 0 ? 0 : (idx === baseKnots.length - 1 ? 1 : clamp((t - tStart) / dtTotal, 0, 1));
          rawCp = p0 + frac * (p1 - p0);
          const s = dir === 'reverse' ? totalM - rawCp * totalM : rawCp * totalM;
          u = clamp(member.reversed ? (member.s1_m - s) / memberSpanM : (s - member.s0_m) / memberSpanM, u0, u1);
        } else {
          rawCp = clamp(memberSToP(sOfU(u), totalM, dir), p0, p1);
        }
        bestCp = Math.max(bestCp, rawCp);
        const s = dir === 'reverse' ? totalM - bestCp * totalM : bestCp * totalM;
        return { t, u, s, cp: bestCp };
      });
      cKnots[0].cp = p0;
      cKnots[0].s = dir === 'reverse' ? totalM - p0 * totalM : p0 * totalM;
      cKnots.at(-1).cp = p1;
      cKnots.at(-1).s = dir === 'reverse' ? totalM - p1 * totalM : p1 * totalM;

      const effectiveDir = pass.direction === 'stationary'
        ? ((Boolean(member.reversed) !== (dir === 'reverse')) ? 'reverse' : 'forward')
        : pass.direction;

      clips.push({
        clip_id: `${member.segment_key}|${pass.pass_id}`,
        member,
        road,
        arcs,
        pass,
        route,
        knots: cKnots,
        p0,
        p1,
        sLo,
        sHi,
        rating: pass.rating || 'fair',
        ratingRank: RATING_RANK[pass.rating] ?? 4,
        time_of_day: pass.time_of_day || 'day',
        dual_lane: Boolean(member.dual_lane),
        effectiveDir,
      });
    }
  }

  clips.sort((a, b) =>
    a.p0 - b.p0 ||
    a.ratingRank - b.ratingRank ||
    (a.pass.video_id < b.pass.video_id ? -1 : a.pass.video_id > b.pass.video_id ? 1 : a.pass.seg_idx - b.pass.seg_idx)
  );

  // Build exact non-overlapping [0, 1] timeline segments.
  const rawPts = [0, 1];
  for (const clip of clips) rawPts.push(clip.p0, clip.p1);
  rawPts.sort((a, b) => a - b);
  const pts = [];
  for (const p of rawPts) {
    if (!pts.length || p - pts.at(-1) > 1e-5) pts.push(clamp(p, 0, 1));
  }
  if (pts.length === 1) pts.push(1);

  const segments = [];
  let prevClipId = null;
  for (let i = 0; i < pts.length - 1; i++) {
    const a = pts[i], b = pts[i + 1];
    if (b - a <= 1e-5) continue;
    const mid = 0.5 * (a + b);
    const covering = clips.filter(c => c.p0 - 1e-6 <= mid && mid <= c.p1 + 1e-6);
    if (!covering.length) {
      prevClipId = null;
      const prev = segments.at(-1);
      if (prev && !prev.covered) {
        prev.p1 = b;
      } else {
        segments.push({ p0: a, p1: b, covered: false, clip: null, alternatives: [] });
      }
      continue;
    }
    covering.sort((x, y) => {
      if (x.ratingRank !== y.ratingRank) return x.ratingRank - y.ratingRank;
      const xSamePrev = x.clip_id === prevClipId ? 0 : 1;
      const ySamePrev = y.clip_id === prevClipId ? 0 : 1;
      if (xSamePrev !== ySamePrev) return xSamePrev - ySamePrev;
      const xNight = x.time_of_day === 'night' ? 1 : 0;
      const yNight = y.time_of_day === 'night' ? 1 : 0;
      if (xNight !== yNight) return xNight - yNight;
      if (x.pass.video_id !== y.pass.video_id) return x.pass.video_id < y.pass.video_id ? -1 : 1;
      return x.pass.seg_idx - y.pass.seg_idx;
    });
    const best = covering[0];
    prevClipId = best.clip_id;
    const prev = segments.at(-1);
    if (prev && prev.covered && prev.clip.clip_id === best.clip_id &&
        prev.alternatives.length === covering.length &&
        prev.alternatives.every((it, idx) => it.clip_id === covering[idx].clip_id)) {
      prev.p1 = b;
    } else {
      segments.push({ p0: a, p1: b, covered: true, clip: best, alternatives: covering });
    }
  }

  let coveredRatio = 0;
  for (const s of segments) {
    if (s.covered) coveredRatio += (s.p1 - s.p0);
  }
  const coveredM = totalM * clamp(coveredRatio, 0, 1);

  return {
    corridor,
    dir,
    spine,
    spineArcs,
    totalM,
    clips,
    segments,
    coveredRatio: clamp(coveredRatio, 0, 1),
    coveredM,
  };
}

export function corridorEndpoints(corridor, corridorDir, timeline) {
  const spine = timeline?.spine || corridor?.spine_xy || [];
  const totalM = timeline?.totalM || Number(corridor?.total_m) || 0;
  let fallStart = '起点', fallEnd = '终点';
  if (spine.length >= 2) {
    const a = spine[0], b = spine.at(-1);
    const dx = b[0] - a[0], dy = b[1] - a[1];
    if (Math.abs(dx) >= Math.abs(dy)) {
      [fallStart, fallEnd] = dx >= 0 ? ['西端起点', '东端终点'] : ['东端起点', '西端终点'];
    } else {
      [fallStart, fallEnd] = dy >= 0 ? ['南端起点', '北端终点'] : ['北端起点', '南端终点'];
    }
    if (corridorDir === 'reverse') [fallStart, fallEnd] = [fallEnd.replace('终点', '起点'), fallStart.replace('起点', '终点')];
  }
  const nearJunctionLabel = targetS => {
    const threshold = Math.max(45, totalM * 0.08);
    let best = null, bestD = threshold + 1;
    for (const j of corridor?.junctions || []) {
      const d = Math.abs(Number(j.s_m) - targetS);
      if (d > threshold) continue;
      const bonus = j.target_kind === 'main' ? 0 : 120;
      if (d + bonus < bestD) {
        bestD = d + bonus;
        best = j;
      }
    }
    if (!best?.target_name) return '';
    return best.target_name.replace(/（.*?）/g, '').slice(0, 14) + '口';
  };
  const sStart = corridorDir === 'reverse' ? totalM : 0;
  const sEnd = corridorDir === 'reverse' ? 0 : totalM;
  const firstClip = timeline?.clips?.find(c => c.p0 <= 0.05);
  const lastClip = timeline?.clips ? [...timeline.clips].reverse().find(c => c.p1 >= 0.95) : null;
  const startLabel = firstClip?.pass?.label
    ? parseEndpoints(firstClip.pass.label, fallStart, fallEnd)[0]
    : (nearJunctionLabel(sStart) || fallStart);
  const endLabel = lastClip?.pass?.label
    ? parseEndpoints(lastClip.pass.label, fallStart, fallEnd)[1]
    : (nearJunctionLabel(sEnd) || fallEnd);
  return [startLabel, endLabel];
}

export function buildJunctionClusters(corridor, corridorDir, corridorsById, hasCoverageFn) {
  const totalM = Math.max(0, Number(corridor?.total_m) || 0);
  if (!(totalM > 0.25)) return [];
  const candidates = [];
  for (const j of corridor?.junctions || []) {
    if (!j?.target_corridor_id || j.target_corridor_id === corridor.corridor_id) continue;
    const targetCorr = corridorsById?.get ? corridorsById.get(j.target_corridor_id) : null;
    if (!targetCorr) continue;
    const hasFootage = Boolean(hasCoverageFn ? hasCoverageFn(targetCorr) : false);
    const isMain = j.target_kind === 'main' || targetCorr.kind === 'main';
    if (!isMain && !hasFootage) continue;
    const p = memberSToP(Number(j.s_m) || 0, totalM, corridorDir);
    candidates.push({
      s_m: Number(j.s_m) || 0,
      p,
      xy: j.xy,
      target_corridor_id: targetCorr.corridor_id,
      target_name: targetCorr.name || j.target_name,
      target_kind: isMain ? 'main' : 'branch',
      hasFootage,
    });
  }
  candidates.sort((a, b) =>
    a.p - b.p ||
    (a.target_kind === 'main' ? 0 : 1) - (b.target_kind === 'main' ? 0 : 1) ||
    Number(b.hasFootage) - Number(a.hasFootage) ||
    a.target_name.localeCompare(b.target_name, 'zh-CN')
  );

  const clusters = [];
  for (const item of candidates) {
    const prev = clusters.at(-1);
    if (prev && Math.abs(item.p - prev.anchorP) < JUNC_CLUSTER_DP) {
      if (!prev.items.some(x => x.target_corridor_id === item.target_corridor_id)) {
        prev.items.push(item);
      }
      if (item.target_kind === 'main' && !prev.hasMain) {
        prev.p = item.p;
      }
      prev.hasMain = prev.hasMain || item.target_kind === 'main';
      prev.hasFootage = prev.hasFootage || item.hasFootage;
    } else {
      clusters.push({
        anchorP: item.p,
        p: item.p,
        items: [item],
        hasMain: item.target_kind === 'main',
        hasFootage: item.hasFootage,
      });
    }
  }
  for (const cl of clusters) {
    cl.items.sort((a, b) =>
      (a.target_kind === 'main' ? 0 : 1) - (b.target_kind === 'main' ? 0 : 1) ||
      Number(b.hasFootage) - Number(a.hasFootage) ||
      a.target_name.localeCompare(b.target_name, 'zh-CN')
    );
  }
  return clusters;
}

function segmentGradientCss(segments, isNight) {
  const green = isNight ? '#10b981' : '#16a34a';
  const gray = isNight ? '#334155' : '#cbd5e1';
  if (!segments?.length) return gray;
  const stops = [];
  for (const s of segments) {
    const color = s.covered ? green : gray;
    stops.push(`${color} ${(s.p0 * 100).toFixed(3)}%`, `${color} ${(s.p1 * 100).toFixed(3)}%`);
  }
  return `linear-gradient(to right, ${stops.join(', ')})`;
}

// Keep exported for backwards compatibility with any external callers.
export function roadPoseAt(road, u, pass = null, route = null, span = null) {
  const segment = route?.segments[pass?.seg_idx];
  const arcs = polylineArcs(road.xy);
  const camera = roadCamera(road, u, pass?.direction || segment?.road?.direction, arcs);
  if (!camera) return null;
  const anchors = segment?.anchors;
  if (!anchors?.length) return { ...camera, t_sec: null };
  if (anchors.length === 1) return { ...camera, t_sec: anchors[0].t_sec };
  const projected = anchors.map(a => projectToPolyline(a.xy, road.xy, arcs.cum, arcs.totalLen));
  const picked = pass?.spans?.indexOf(span) ?? -1;
  let best = Infinity, t_sec = anchors[0].t_sec;
  for (let i = 0; i < anchors.length - 1; i++) {
    if (picked >= 0 && i !== picked) continue;
    const a = projected[i], b = projected[i + 1];
    const f = Math.abs(b - a) > 1e-9 ? clamp((u - a) / (b - a), 0, 1) : 0;
    const distance = Math.abs(u - (a + (b - a) * f));
    if (distance >= best) continue;
    best = distance;
    t_sec = anchors[i].t_sec + f * (anchors[i + 1].t_sec - anchors[i].t_sec);
  }
  return { ...camera, t_sec };
}

export function engineUrl({ x, y, yaw_deg }, hour) {
  return `/_local/engine/index.html?embed=streetview#here_${Math.round(x * 10)}_${Math.round(y * 10)}_${compass(yaw_deg)}_1_${hour * 60}`;
}

export class StreetviewWorkbench {
  constructor({ map, routesById, local, compare, notify, onBeforeOpen, onClose }) {
    Object.assign(this, { map, routesById, local, compare, notify, onBeforeOpen, onClose });
    this.workspace = $('workspace');
    this.dock = $('streetview-dock');
    this.frame = $('sv-engine');
    this.scrub = $('sv-scrub');
    this.open = false;
    this.follow = true;
    this.cycles = false;
    this.enginePaused = false;
    this.daemonActive = false;
    this.vramReleased = false;
    this.walking = false;
    this.walkFrame = 0;
    this.lastWalkTime = 0;
    this.lastSent = null;
    this.scrubbing = false;
    this.mediaLoading = false;
    this.statusTimer = 0;
    this.bootPct = 0;
    this.bootDismissed = false;
    this.bootStarting = false;
    this.target = null;
    this.pose = null;
    this.modeButtons = this.dock.querySelectorAll('[data-sv-mode]');
    this.packs = new Map();
    this.activeJuncMenu = null;

    $('sv-close').onclick = () => this.close();
    $('sv-fullscreen').onclick = () => this.layout(this.fullscreen ? 'split' : 'fullscreen');
    $('sv-mount').onclick = () => local.choose();
    $('sv-boot-dismiss').onclick = () => {
      this.bootDismissed = true;
      this.hideBootOverlay();
    };
    $('sv-follow').onclick = () => {
      this.follow = !this.follow;
      $('sv-follow').setAttribute('aria-pressed', String(this.follow));
      if (this.follow && this.ready && !this.cycles) this.teleport();
    };
    $('sv-render').onclick = () => this.render(false);
    $('sv-render-cancel').onclick = () => this.returnToLive3D();
    $('sv-free').onclick = () => this.releaseVram();
    $('sv-pack').onclick = () => this.openPack();
    $('sv-walk').onclick = () => this.walking ? this.stopWalking() : this.startWalking();
    for (const button of this.modeButtons) button.onclick = () => this.setMode(button.dataset.svMode);
    $('sv-wipe').oninput = e => $('sv-layers').style.setProperty('--wipe', e.target.value + '%');

    this.scrub.addEventListener('pointerdown', () => {
      this.scrubbing = true;
      this.hideJuncMenu();
    });
    this.scrub.addEventListener('pointerup', () => { this.scrubbing = false; });
    this.scrub.addEventListener('pointercancel', () => { this.scrubbing = false; });
    this.scrub.addEventListener('input', () => {
      if (!this.target) return;
      this.stopWalking(false);
      this.returnToLive3D(true, false);
      this.hideJuncMenu();
      this.seekDistance(Number(this.scrub.value), true, false);
    });
    this.scrub.addEventListener('change', () => {
      this.scrubbing = false;
      if (!this.target) return;
      this.seekDistance(Number(this.scrub.value), true, false);
    });

    document.addEventListener('pointerdown', e => {
      if (!$('sv-junc-menu').hidden && !$('sv-junc-menu').contains(e.target) &&
          !e.target.closest?.('.sv-junc-dot')) {
        this.hideJuncMenu();
      }
    });
    window.addEventListener('message', e => this.onMessage(e));
    window.addEventListener('pagehide', () => this.close());
    document.addEventListener('keydown', e => {
      if (!this.open || e.defaultPrevented || e.key !== 'Escape' || !$('lightbox').hidden) return;
      if (!$('sv-junc-menu').hidden) {
        e.preventDefault();
        this.hideJuncMenu();
        return;
      }
      if (!$('results').hidden || !$('more-panel').hidden) return;
      if (e.target.matches?.('input:not([type="range"]), select, textarea')) return;
      if (this.fullscreen) this.layout('split');
      else this.close();
    });
  }

  get timeOfDay() {
    if (!this.target) return this.map.timeMode === 'night' ? 'night' : 'day';
    return this.map.timeMode === 'all' ? (this.target.time_of_day || 'day') : this.map.timeMode;
  }

  get hour() { return this.timeOfDay === 'night' ? 20 : 14; }

  showBootOverlay(pct = 5, text = '正在启动 3D 校园引擎…') {
    if (this.ready || this.bootDismissed) return;
    $('sv-boot-overlay').hidden = false;
    this.updateBootOverlay(pct, text);
  }

  updateBootOverlay(pct, text) {
    if (Number.isFinite(Number(pct))) {
      const nextPct = clamp(Math.round(Number(pct)), 0, 100);
      this.bootPct = Math.max(this.bootPct, nextPct);
    }
    $('sv-boot-fill').style.width = `${this.bootPct}%`;
    $('sv-boot-pct').textContent = `${this.bootPct}%`;
    if (typeof text === 'string' && text.trim()) {
      const clean = text.trim();
      $('sv-boot-text').textContent = clean;
      if (this.bootDismissed && !this.ready && !this.cycles) this.modelStatus(clean);
    }
  }

  hideBootOverlay() {
    $('sv-boot-overlay').hidden = true;
  }

  corridorHasCoverage(corridor, timeMode = this.map.timeMode) {
    for (const m of corridor?.members || []) {
      const road = this.map.byKey.get(m.segment_key);
      if (!road) continue;
      if (this.map.getRoadModeData(road, timeMode).passes.length > 0) return true;
    }
    return false;
  }

  buildCorridorTimelines(corridor, timeMode = this.map.timeMode) {
    const arcsByKey = new Map();
    for (const m of corridor.members || []) {
      const meta = this.map.paths.get(this.map.byKey.get(m.segment_key));
      if (meta) arcsByKey.set(m.segment_key, { cum: meta.cum, totalLen: meta.totalLen });
    }
    const ctx = {
      roadsByKey: this.map.byKey,
      passesForRoad: (road, mode) => this.map.getRoadModeData(road, mode).passes,
      routesById: this.routesById,
      timeMode,
      arcsByKey,
    };
    return {
      forward: buildCorridorTimeline(corridor, 'forward', ctx),
      reverse: buildCorridorTimeline(corridor, 'reverse', ctx),
    };
  }

  clipAtProgress(timeline, p, preferredClipId = null) {
    const segs = timeline?.segments || [];
    if (!segs.length) return { seg: null, clip: null, alternatives: [] };
    const cp = clamp(p, 0, 1);
    const seg = segs.find(s => cp >= s.p0 - 1e-6 && (cp < s.p1 - 1e-6 || (cp >= 1 - 1e-6 && s.p1 >= 1 - 1e-6)))
      || segs.at(-1);
    if (!seg?.covered) return { seg, clip: null, alternatives: [] };
    const preferred = preferredClipId ? seg.alternatives.find(c => c.clip_id === preferredClipId) : null;
    return { seg, clip: preferred || seg.clip, alternatives: seg.alternatives };
  }

  buildCorridorTarget(corridor, opts = {}) {
    const timelines = this.buildCorridorTimelines(corridor, this.map.timeMode);
    const totalM = timelines.forward.totalM;
    let dir = opts.dir === 'reverse' ? 'reverse' : (opts.dir === 'forward' ? 'forward' : null);

    // Choose the direction with best coverage when caller didn't force one.
    if (!dir) {
      if (timelines.forward.coveredRatio > 0 && timelines.reverse.coveredRatio <= 0) dir = 'forward';
      else if (timelines.reverse.coveredRatio > 0 && timelines.forward.coveredRatio <= 0) dir = 'reverse';
      else if (timelines.reverse.coveredRatio > timelines.forward.coveredRatio + 0.05) dir = 'reverse';
      else dir = 'forward';
    }

    let sM = Number.isFinite(opts.s_m) ? clamp(opts.s_m, 0, totalM) : null;
    if (sM == null) {
      // Default to start of corridor (0 in forward, totalM in reverse).
      sM = dir === 'reverse' ? totalM : 0;
    }

    const timeline = timelines[dir];
    const p = memberSToP(sM, totalM, dir);
    const { seg, clip, alternatives } = this.clipAtProgress(timeline, p, opts.preferredClipId);
    const [startLabel, endLabel] = corridorEndpoints(corridor, dir, timeline);

    let t_sec = null, u = 0, cam = null;
    if (clip) {
      const mapped = corridorKnotsToTimeAndU(clip, p);
      t_sec = mapped.t_sec;
      u = mapped.u;
      cam = roadCamera(clip.road, u, clip.effectiveDir, clip.arcs);
    }
    cam ||= corridorSpineCamera(timeline.spine, timeline.spineArcs, totalM, sM, dir)
      || { x: 0, y: 0, yaw_deg: 90 };

    return {
      isCorridor: true,
      isTrack: false,
      corridor,
      corridorDir: dir,
      timelines,
      timeline,
      activeSeg: seg,
      activeClip: clip,
      alternatives,
      preferredClipId: clip?.clip_id || opts.preferredClipId || null,
      road: clip?.road || null,
      pass: clip?.pass || null,
      route: clip?.route || null,
      knots: clip?.knots || null,
      u,
      p,
      progress: p,
      s_m: sM,
      totalLen: totalM,
      coveredM: totalM,
      distM: p * totalM,
      t_sec,
      time_of_day: clip?.time_of_day || (this.map.timeMode === 'night' ? 'night' : 'day'),
      direction: dir,
      startLabel,
      endLabel,
      label: corridor.name,
      x: cam.x,
      y: cam.y,
      yaw_deg: cam.yaw_deg,
    };
  }

  buildTrackTarget(track, worldPoint = null, fallbackU = null) {
    const { points, cum, totalLen, route, segment, shortLabel, times } = track;
    const arcs = { cum, totalLen };
    const u = fallbackU != null
      ? clamp(fallbackU, 0, 1)
      : (worldPoint ? projectToPolyline(worldPoint, points, cum, totalLen) : 0.5);
    const virtualRoad = {
      segment_key: null,
      name: shortLabel || '实拍路段',
      xy: points,
      length_m: totalLen,
    };
    const tStart = Number.isFinite(segment?.t_start) ? segment.t_start : (times[0] ?? 0);
    const tEnd = Number.isFinite(segment?.t_end) ? Math.max(tStart, segment.t_end) : (times.at(-1) ?? tStart);
    const anchors = segment?.anchors || [];
    const startLabel = anchors[0]?.label || '路段起点';
    const endLabel = anchors.at(-1)?.label || '路段终点';
    const pass = {
      pass_id: `${route.video_id}#${segment.seg_idx}`,
      video_id: route.video_id,
      seg_idx: segment.seg_idx,
      direction: 'forward',
      time_of_day: segTimeOfDay(segment),
      u0: 0,
      u1: 1,
      t_start: tStart,
      t_end: tEnd,
      label: `${startLabel} → ${endLabel}`,
      spans: [],
    };
    const knots = buildPassKnots(virtualRoad, pass, route, arcs);
    const progress = clamp(u, 0, 1);
    const t_sec = progressToTime(knots, progress, tStart, tEnd);
    const cam = roadCamera(virtualRoad, u, 'forward', arcs);
    return {
      isCorridor: false,
      isTrack: true,
      track,
      road: virtualRoad,
      arcs,
      passes: [pass],
      pass,
      route,
      knots,
      u0: 0,
      u1: 1,
      totalLen,
      coveredM: totalLen,
      distM: progress * totalLen,
      progress,
      p: progress,
      u,
      t_sec,
      time_of_day: pass.time_of_day,
      direction: 'forward',
      startLabel,
      endLabel,
      label: virtualRoad.name,
      x: cam?.x ?? points[0][0],
      y: cam?.y ?? points[0][1],
      yaw_deg: cam?.yaw_deg ?? 90,
    };
  }

  initialTarget() {
    const center = [this.map.x, this.map.y];
    let best = Infinity, nearest = null;
    for (const corr of this.map.corridors || []) {
      if (this.map.district && !corr.districts?.includes(this.map.district)) continue;
      const proj = this.map.projectPointToCorridor(center, corr);
      const dist = Math.hypot(proj.x - center[0], proj.y - center[1]);
      const recorded = this.corridorHasCoverage(corr);
      const isMain = corr.kind === 'main';
      if (!nearest ||
          (recorded && !nearest.recorded) ||
          (recorded === nearest.recorded && isMain && !nearest.isMain) ||
          (recorded === nearest.recorded && isMain === nearest.isMain && dist < best)) {
        best = dist;
        nearest = { corr, s_m: proj.s_m, recorded, isMain };
      }
    }
    if (nearest) return this.buildCorridorTarget(nearest.corr, { s_m: nearest.s_m });
    return null;
  }

  openCorridor(corridor, opts = {}) {
    if (!corridor) return;
    const target = this.buildCorridorTarget(corridor, opts);
    if (target) this.goTo(target, Boolean(opts.play), { keepSpotlightFit: Boolean(opts.keepSpotlightFit) });
  }

  openAt(item, hit, worldPoint) {
    if (item?.kind === 'route_track') {
      const track = this.map.offroadTracks.find(t => t.segment === item.segment);
      if (track) this.goTo(this.buildTrackTarget(track, worldPoint, hit?.u));
      return;
    }
    if (item?.segment_key) {
      const corridor = this.map.corridorForRoad(item);
      if (corridor) {
        const meta = this.map.corridorMeta.get(corridor.corridor_id);
        const member = meta?.memberByKey.get(item.segment_key);
        let sM = null;
        let dir = null;
        let preferredClipId = null;

        if (hit?.pass && member && Number(member.s1_m) - Number(member.s0_m) > 0.25) {
          const memberLen = member.s1_m - member.s0_m;
          const u = hit.u != null ? clamp(hit.u, hit.pass.u0, hit.pass.u1) : (hit.pass.direction === 'reverse' ? hit.pass.u1 : hit.pass.u0);
          sM = member.reversed ? member.s1_m - u * memberLen : member.s0_m + u * memberLen;
          if (hit.pass.direction !== 'stationary') {
            dir = passDirOnCorridor(hit.pass, member, 'forward');
          }
          preferredClipId = `${member.segment_key}|${hit.pass.pass_id}`;
        } else {
          let pt = worldPoint;
          if (!pt && item.xy?.length) {
            const sp = samplePolyline(item.xy, hit?.u ?? 0);
            pt = sp ? [sp.x, sp.y] : item.xy[0];
          }
          if (pt) sM = this.map.projectPointToCorridor(pt, corridor).s_m;
          if (this.open && this.target?.isCorridor && this.target.corridor.corridor_id === corridor.corridor_id) {
            dir = this.target.corridorDir;
          }
        }
        const sameCorr = this.open && this.target?.isCorridor &&
          this.target.corridor.corridor_id === corridor.corridor_id;
        this.openCorridor(corridor, {
          dir,
          s_m: sM,
          preferredClipId,
          keepSpotlightFit: sameCorr,
        });
        return;
      }
    }
    const target = this.initialTarget();
    if (target) this.goTo(target);
  }

  openRoute(route, t, play = false) {
    if (!route?.segments?.length) return;
    const seg = route.segments.find(s => t >= s.t_start &&
      (t < s.t_end || (t === route.duration_sec && t === s.t_end))) || route.segments[0];
    const road = seg.road?.segment_key ? this.map.byKey.get(seg.road.segment_key) : null;
    if (road) {
      const corridor = this.map.corridorForRoad(road);
      if (corridor) {
        const meta = this.map.corridorMeta.get(corridor.corridor_id);
        const member = meta?.memberByKey.get(road.segment_key);
        const { passes } = this.map.getRoadModeData(road);
        const pass = passes.find(p => p.video_id === route.video_id && p.seg_idx === seg.seg_idx);
        let dir = null, sM = null, preferredClipId = null;
        if (pass && member && Number(member.s1_m) - Number(member.s0_m) > 0.25) {
          const arcs = this.map.paths.get(road);
          const knots = buildPassKnots(road, pass, route, arcs);
          const { u } = timeToProgressAndU(knots, clamp(t, pass.t_start, pass.t_end), pass.u0, pass.u1, pass.direction === 'reverse');
          const memberLen = member.s1_m - member.s0_m;
          sM = member.reversed ? member.s1_m - u * memberLen : member.s0_m + u * memberLen;
          if (pass.direction !== 'stationary') dir = passDirOnCorridor(pass, member, 'forward');
          preferredClipId = `${member.segment_key}|${pass.pass_id}`;
        }
        this.openCorridor(corridor, { dir, s_m: sM, play, preferredClipId });
        return;
      }
    }
    const track = this.map.offroadTracks.find(tr => tr.segment === seg);
    if (track) {
      const frac = seg.t_end > seg.t_start ? clamp((t - seg.t_start) / (seg.t_end - seg.t_start), 0, 1) : 0;
      this.goTo(this.buildTrackTarget(track, null, frac), play);
    }
  }

  turnToJunction(item) {
    const targetCorr = this.map.corridorsById.get(item.target_corridor_id);
    if (!targetCorr) return;
    this.hideJuncMenu();
    const proj = this.map.projectPointToCorridor(item.xy, targetCorr);
    const totalM = Number(targetCorr.total_m) || 0;
    let dir = null;
    if (totalM > 1) {
      if (proj.s_m <= totalM * 0.08) dir = 'forward';
      else if (proj.s_m >= totalM * 0.92) dir = 'reverse';
    }
    this.openCorridor(targetCorr, { dir, s_m: proj.s_m });
  }

  goTo(target, play = false, opts = {}) {
    if (!target) return;
    const sameCorridor = this.open && this.target?.isCorridor && target.isCorridor &&
      this.target.corridor.corridor_id === target.corridor.corridor_id;

    if (!this.open) {
      this.onBeforeOpen?.();
      this.open = this.map.pickNearest = true;
      this.dock.hidden = false;
      this.workspace.classList.add('streetview-active');
      this.workspace.parentElement.classList.add('streetview-active');
      this.legendOpen = $('legend').open;
      $('legend').open = false;
      $('streetview-toggle').setAttribute('aria-pressed', 'true');
      this.layout('split');
      this.loadPacks();
      this.syncDaemonBadge();
    }

    this.hideJuncMenu();
    this.stopWalking(false);
    this.returnToLive3D(true, false);
    this.target = target;
    if (target.isTrack) {
      this.map.setSpotlightTrack(target.track);
    } else if (target.isCorridor && (!sameCorridor || !opts.keepSpotlightFit)) {
      this.map.setSpotlightCorridor(target.corridor, true);
    }
    this.map.selectedPass = target.pass || null;
    this.map.selectedU = target.u;

    this.renderRoadHeader();
    this.renderJunctionMarkers();
    this.syncScrubberUI();
    this.updatePose(target, false);
    this.refreshMedia(play);
    this.showEngine();
    if (play && !target.pass) this.startWalking();
  }

  changeTime() {
    if (!this.open || !this.target) return;
    if (this.target.isTrack) {
      const tod = this.target.time_of_day;
      if (this.map.timeMode !== 'all' && this.map.timeMode !== tod) {
        const next = this.initialTarget();
        if (next) this.goTo(next);
        else this.close();
      } else {
        this.refreshMedia(false);
        this.teleport();
      }
      return;
    }
    if (this.target.isCorridor) {
      const { corridor, corridorDir, s_m } = this.target;
      const next = this.buildCorridorTarget(corridor, { dir: corridorDir, s_m });
      this.target = next;
      this.map.selectedPass = next.pass || null;
      this.map.selectedU = next.u;
      this.renderRoadHeader();
      this.renderJunctionMarkers();
      this.syncScrubberUI();
      this.updatePose(next, false);
      this.returnToLive3D(true, false);
      this.refreshMedia(false);
      this.showEngine();
    }
  }

  layout(mode) {
    this.fullscreen = mode === 'fullscreen';
    this.workspace.classList.toggle('streetview-full', this.fullscreen);
    $('sv-fullscreen').setAttribute('aria-pressed', String(this.fullscreen));
    $('sv-fullscreen').textContent = this.fullscreen ? '↙' : '⛶';
    $('sv-fullscreen').title = this.fullscreen ? '恢复分屏' : '全屏';
  }

  close() {
    if (!this.open) return;
    this.open = this.map.pickNearest = false;
    this.hideJuncMenu();
    this.hideBootOverlay();
    this.bootStarting = false;
    this.bootDismissed = false;
    this.bootPct = 0;
    this.stopWalking(false);
    this.stopStatusPolling();
    this.cancelRender();
    this.layout('split');
    this.clearMedia();
    this.engineRequest?.abort();
    this.engineRequest = null;
    clearTimeout(this.engineTimer);
    this.frame.removeAttribute('src');
    this.frame.hidden = true;
    this.ready = this.cycles = this.enginePaused = false;
    this.dock.hidden = true;
    this.workspace.classList.remove('streetview-active');
    this.workspace.parentElement.classList.remove('streetview-active');
    $('streetview-toggle').setAttribute('aria-pressed', 'false');
    $('legend').open = Boolean(this.legendOpen);
    this.map.setCameraPose(null);
    this.map.setSpotlightCorridor(null);
    this.onClose?.();
  }

  renderRoadHeader() {
    const t = this.target;
    if (!t) return;
    $('sv-location').textContent = t.label;
    const kindBadge = $('sv-kind-badge');
    const dirsEl = $('sv-dirs');
    dirsEl.replaceChildren();

    if (t.isCorridor) {
      kindBadge.textContent = corridorKindText(t.corridor);
      kindBadge.classList.toggle('is-branch', t.corridor.kind !== 'main');
      kindBadge.hidden = false;

      for (const [dir, label] of [['forward', '正向'], ['reverse', '反向']]) {
        const tl = t.timelines[dir];
        const pct = Math.round((tl?.coveredRatio || 0) * 100);
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.textContent = label;
        btn.title = `${label}（实拍覆盖 ${pct}%）`;
        btn.setAttribute('aria-pressed', String(t.corridorDir === dir));
        btn.onclick = () => {
          if (t.corridorDir === dir) return;
          const keepS = t.p >= 0.99 ? (dir === 'reverse' ? t.totalLen : 0) : t.s_m;
          this.openCorridor(t.corridor, { dir, s_m: keepS, keepSpotlightFit: true });
        };
        dirsEl.append(btn);
      }
      dirsEl.hidden = false;
      this.renderAlternativePills();
    } else {
      kindBadge.hidden = true;
      dirsEl.hidden = true;
      $('sv-passes').replaceChildren();
      $('sv-passes').hidden = true;
    }
  }

  renderAlternativePills() {
    const t = this.target;
    const passesEl = $('sv-passes');
    passesEl.replaceChildren();
    const alts = t?.isCorridor ? (t.alternatives || []) : [];
    if (alts.length < 2) {
      passesEl.hidden = true;
      return;
    }
    alts.forEach((clip, idx) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'sv-pass-pill';
      const rText = RATING_LABEL[clip.rating] || '实拍';
      btn.textContent = `实拍 ${idx + 1} · ${rText}`;
      btn.title = `${clip.time_of_day === 'night' ? '夜间' : '白天'} · 画质${rText}`;
      btn.setAttribute('aria-pressed', String(clip.clip_id === t.activeClip?.clip_id));
      btn.onclick = () => {
        if (clip.clip_id === t.activeClip?.clip_id) return;
        const wasWalking = this.walking;
        t.preferredClipId = clip.clip_id;
        this.applyCorridorClip(clip, t.p, wasWalking, true);
      };
      passesEl.append(btn);
    });
    passesEl.hidden = false;
  }

  hideJuncMenu() {
    $('sv-junc-menu').hidden = true;
    $('sv-junc-menu').replaceChildren();
    this.activeJuncMenu = null;
  }

  showJuncTip(cluster) {
    const tip = $('sv-junc-tip');
    if (!cluster || !$('sv-junc-menu').hidden) {
      tip.hidden = true;
      return;
    }
    const lines = cluster.items.slice(0, 3).map(it =>
      `岔口：${it.target_name}（${it.target_kind === 'main' ? '主干' : '支路'} · ${it.hasFootage ? '有实拍' : '暂未实拍'}）`
    );
    if (cluster.items.length > 3) lines.push(`另有 ${cluster.items.length - 3} 条岔路，点击选择`);
    tip.textContent = lines.join('\n');
    if (cluster.p < 0.2) {
      tip.style.left = '0';
      tip.style.right = 'auto';
      tip.style.transform = 'none';
    } else if (cluster.p > 0.8) {
      tip.style.left = 'auto';
      tip.style.right = '0';
      tip.style.transform = 'none';
    } else {
      tip.style.left = `${(cluster.p * 100).toFixed(2)}%`;
      tip.style.right = 'auto';
      tip.style.transform = 'translateX(-50%)';
    }
    tip.hidden = false;
  }

  openJuncMenu(cluster) {
    const menu = $('sv-junc-menu');
    $('sv-junc-tip').hidden = true;
    if (this.activeJuncMenu === cluster && !menu.hidden) {
      this.hideJuncMenu();
      return;
    }
    menu.replaceChildren();
    const head = document.createElement('div');
    head.className = 'sv-junc-menu-head';
    head.textContent = `路口拐弯（共 ${cluster.items.length} 条）`;
    menu.append(head);
    for (const item of cluster.items) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'sv-junc-item';
      btn.setAttribute('role', 'menuitem');
      const nameSpan = document.createElement('span');
      nameSpan.textContent = item.target_name;
      const metaSpan = document.createElement('small');
      metaSpan.textContent = `${item.target_kind === 'main' ? '主干' : '支路'} · ${item.hasFootage ? '有实拍' : '未拍'}`;
      btn.append(nameSpan, metaSpan);
      btn.onclick = () => this.turnToJunction(item);
      menu.append(btn);
    }
    if (cluster.p < 0.2) {
      menu.style.left = '0';
      menu.style.right = 'auto';
      menu.style.transform = 'none';
    } else if (cluster.p > 0.8) {
      menu.style.left = 'auto';
      menu.style.right = '0';
      menu.style.transform = 'none';
    } else {
      menu.style.left = `${(cluster.p * 100).toFixed(2)}%`;
      menu.style.right = 'auto';
      menu.style.transform = 'translateX(-50%)';
    }
    menu.hidden = false;
    this.activeJuncMenu = cluster;
  }

  renderJunctionMarkers() {
    const container = $('sv-junctions');
    const tip = $('sv-junc-tip');
    container.replaceChildren();
    tip.hidden = true;
    this.hideJuncMenu();
    const t = this.target;
    if (!t?.isCorridor) {
      container.hidden = true;
      return;
    }
    const clusters = buildJunctionClusters(
      t.corridor,
      t.corridorDir,
      this.map.corridorsById,
      corr => this.corridorHasCoverage(corr)
    );
    if (!clusters.length) {
      container.hidden = true;
      return;
    }
    for (const cluster of clusters) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'sv-junc-dot';
      if (cluster.hasMain) btn.classList.add('is-main');
      else btn.classList.add('is-branch');
      if (cluster.hasFootage) btn.classList.add('has-footage');
      if (cluster.items.length > 1) btn.classList.add('is-multi');
      btn.style.left = `${(cluster.p * 100).toFixed(3)}%`;
      const summary = cluster.items.length === 1
        ? `岔口：${cluster.items[0].target_name}（${cluster.items[0].target_kind === 'main' ? '主干' : '支路'} · ${cluster.items[0].hasFootage ? '有实拍' : '暂未实拍'}）`
        : `路口（${cluster.items.length} 条可拐入）：${cluster.items.slice(0, 3).map(x => x.target_name).join('、')}`;
      btn.title = summary;
      btn.setAttribute('aria-label', summary);
      btn.onpointerenter = () => this.showJuncTip(cluster);
      btn.onpointerleave = () => { tip.hidden = true; };
      btn.onfocus = () => this.showJuncTip(cluster);
      btn.onblur = () => { tip.hidden = true; };
      btn.onclick = e => {
        e.stopPropagation();
        if (cluster.items.length === 1) this.turnToJunction(cluster.items[0]);
        else this.openJuncMenu(cluster);
      };
      container.append(btn);
    }
    container.hidden = false;
  }

  syncScrubberUI() {
    const t = this.target;
    if (!t) return;
    const total = Math.max(0, t.coveredM);
    this.scrub.min = '0';
    this.scrub.max = String(total > 0 ? total : 1);
    this.scrub.disabled = total <= 0.1;
    this.scrub.value = String(clamp(t.distM, 0, total));

    const isNight = this.map.timeMode === 'night';
    if (t.isCorridor) {
      const grad = segmentGradientCss(t.timeline.segments, isNight);
      this.scrub.style.setProperty('--sv-track', grad);
    } else {
      const green = isNight ? '#10b981' : '#16a34a';
      this.scrub.style.setProperty('--sv-track', green);
    }

    $('sv-start-label').textContent = t.startLabel;
    $('sv-start-label').title = t.startLabel;
    $('sv-end-label').textContent = t.endLabel;
    $('sv-end-label').title = t.endLabel;
    $('sv-hud').textContent = total > 0
      ? `第 ${Math.round(clamp(t.distM, 0, total))} m / ${Math.round(total)} m`
      : '当前路段';
  }

  applyCorridorClip(clip, p, keepWalking = false, forceReload = false) {
    const t = this.target;
    if (!t?.isCorridor || !clip) return;
    const prevClip = t.activeClip;
    const mapped = corridorKnotsToTimeAndU(clip, p);
    const cam = roadCamera(clip.road, mapped.u, clip.effectiveDir, clip.arcs)
      || corridorSpineCamera(t.timeline.spine, t.timeline.spineArcs, t.totalLen, t.s_m, t.corridorDir);
    if (!cam) return;

    t.activeClip = clip;
    t.road = clip.road;
    t.pass = clip.pass;
    t.route = clip.route;
    t.knots = clip.knots;
    t.time_of_day = clip.time_of_day;
    t.t_sec = mapped.t_sec;
    t.u = mapped.u;
    t.p = t.progress = p;
    t.distM = p * t.totalLen;
    t.s_m = t.corridorDir === 'reverse' ? t.totalLen - t.distM : t.distM;
    t.x = cam.x;
    t.y = cam.y;
    t.yaw_deg = cam.yaw_deg;

    this.map.selectedPass = clip.pass;
    this.map.selectedU = mapped.u;
    this.renderAlternativePills();
    this.syncScrubberUI();
    this.updatePose(t, true);

    const changedClip = forceReload || !prevClip || prevClip.clip_id !== clip.clip_id;
    const samePlayingVideo = !forceReload && prevClip && this.video && !this.video.hidden && !this.video.paused &&
      prevClip.route?.video_id && prevClip.route.video_id === clip.route?.video_id &&
      Math.abs(clip.pass.t_start - prevClip.pass.t_end) <= 0.35;

    if (samePlayingVideo) {
      // Seamless handoff within contiguous segments of the exact same video.
      return;
    }
    if (changedClip) {
      this.refreshMedia(keepWalking);
    } else if (Number.isFinite(t.t_sec)) {
      this.seekVideoTo(t.t_sec);
      this.updateKeyframeFallback(t.t_sec);
    }
  }

  seekDistance(distM, syncMedia = true, autoPlayOnEnter = false) {
    const t = this.target;
    if (!t) return;
    if (t.isCorridor) {
      const total = Math.max(0, t.totalLen);
      const d = total > 0 ? clamp(distM, 0, total) : 0;
      const p = total > 0 ? d / total : 0;
      const sM = t.corridorDir === 'reverse' ? total - d : d;
      const prevClip = t.activeClip;
      const { seg, clip, alternatives } = this.clipAtProgress(t.timeline, p, t.preferredClipId);

      t.distM = d;
      t.p = t.progress = p;
      t.s_m = sM;
      t.activeSeg = seg;
      t.alternatives = alternatives;
      if (!alternatives.some(c => c.clip_id === t.preferredClipId)) {
        t.preferredClipId = clip?.clip_id || null;
      }

      if (clip) {
        const enteredNew = !prevClip || prevClip.clip_id !== clip.clip_id;
        this.applyCorridorClip(clip, p, autoPlayOnEnter, false);
        if (!enteredNew && syncMedia && Number.isFinite(t.t_sec)) {
          this.seekVideoTo(t.t_sec);
          this.updateKeyframeFallback(t.t_sec);
        }
      } else {
        const cam = corridorSpineCamera(t.timeline.spine, t.timeline.spineArcs, total, sM, t.corridorDir);
        if (!cam) return;
        const wasOnVideo = Boolean(prevClip);
        t.activeClip = null;
        t.road = null;
        t.pass = null;
        t.route = null;
        t.knots = null;
        t.t_sec = null;
        t.u = 0;
        t.x = cam.x;
        t.y = cam.y;
        t.yaw_deg = cam.yaw_deg;
        this.map.selectedPass = null;
        this.map.selectedU = 0;
        this.renderAlternativePills();
        this.syncScrubberUI();
        this.updatePose(t, true);
        if (wasOnVideo || this.hasReal || $('sv-real-label').textContent !== '暂未实拍') {
          this.clearMedia(Boolean(this.video && this.videoEntry));
          $('sv-real-label').textContent = '暂未实拍';
          $('sv-real-status').textContent = '该段暂未实拍 · 右侧 3D 校园继续沿路漫游';
          $('sv-mount').hidden = true;
        }
      }

      if (this.follow && this.ready && !this.cycles) {
        const prev = this.lastSent;
        const elapsed = performance.now() - (prev?.at || 0);
        if (syncMedia || !prev || elapsed >= 180 || (
          Math.hypot(t.x - prev.x, t.y - prev.y) >= 4 ||
          Math.abs((t.yaw_deg - prev.yaw_deg + 540) % 360 - 180) >= 12
        )) this.teleport();
      }
      return;
    }

    // Track target fallback (offroad recorded segment)
    const total = Math.max(0, t.coveredM);
    const d = total > 0 ? clamp(distM, 0, total) : 0;
    const progress = total > 0 ? d / total : 0;
    const u = clamp(progress, 0, 1);
    const cam = roadCamera(t.road, u, 'forward', t.arcs);
    if (!cam) return;
    t.distM = d;
    t.progress = t.p = progress;
    t.u = u;
    t.x = cam.x;
    t.y = cam.y;
    t.yaw_deg = cam.yaw_deg;
    if (t.pass) t.t_sec = progressToTime(t.knots, progress, t.pass.t_start, t.pass.t_end);
    this.map.selectedU = u;
    this.syncScrubberUI();
    this.updatePose(t, true);
    if (syncMedia && t.pass && Number.isFinite(t.t_sec)) {
      this.seekVideoTo(t.t_sec);
      this.updateKeyframeFallback(t.t_sec);
    }
    if (this.follow && this.ready && !this.cycles) {
      const prev = this.lastSent;
      const elapsed = performance.now() - (prev?.at || 0);
      if (syncMedia || !prev || elapsed >= 180 || (
        Math.hypot(t.x - prev.x, t.y - prev.y) >= 4 ||
        Math.abs((t.yaw_deg - prev.yaw_deg + 540) % 360 - 180) >= 12
      )) this.teleport();
    }
  }

  seekVideoTo(tSec) {
    if (!this.video || !this.target?.pass || this.video.readyState < 1) return;
    const clamped = clamp(tSec, this.target.pass.t_start, this.target.pass.t_end);
    if (Math.abs(this.video.currentTime - clamped) > 0.04) {
      this.video.currentTime = clamped;
    }
  }

  updateKeyframeFallback(tSec) {
    const t = this.target;
    if (!t?.route || (this.video && !this.video.hidden)) return;
    const frame = this.local.getFrames(t.route.video_id, tSec, tSec, 1)[0];
    if (!frame || this.currentThumbPath === frame.relpath) return;
    this.currentThumbPath = frame.relpath;
    const thumb = $('sv-thumb');
    this.local.resolveUrl(frame.relpath).then(url => {
      if (!this.open || this.target !== t || !url) return;
      if (this.video && !this.video.hidden) return;
      thumb.src = url;
      thumb.hidden = false;
      $('sv-real-empty').hidden = true;
      $('sv-real-label').textContent = '实拍画面';
      this.hasReal = true;
      this.updateModes();
    });
  }

  setWalkButton(active) {
    this.walking = active;
    const btn = $('sv-walk');
    btn.setAttribute('aria-pressed', String(active));
    btn.textContent = active ? '⏸ 暂停' : '▶ 沿路走';
  }

  startWalking() {
    const t = this.target;
    if (!t) return;
    this.returnToLive3D(true, true);
    const atEnd = t.totalLen > 0 && t.distM >= t.totalLen - 0.5;
    if (atEnd) this.seekDistance(0, true, false);

    this.setWalkButton(true);
    this.lastWalkTime = performance.now();

    if (t.pass && this.video && !this.video.hidden && this.video.readyState >= 2) {
      const targetTime = clamp(t.t_sec ?? t.pass.t_start, t.pass.t_start, t.pass.t_end);
      if (Math.abs(this.video.currentTime - targetTime) > 0.08) {
        this.video.currentTime = targetTime;
      }
      this.video.play().then(() => {
        if (!this.walking || this.target !== t) {
          this.video?.pause();
          return;
        }
        this.runWalkLoop();
      }).catch(() => {
        if (this.walking && this.target === t) this.runWalkLoop();
      });
      return;
    }
    this.runWalkLoop();
  }

  stopWalking(snapToEnd = false) {
    cancelAnimationFrame(this.walkFrame);
    this.walkFrame = 0;
    if (this.video && !this.video.paused) this.video.pause();
    this.setWalkButton(false);
    if (snapToEnd && this.target) {
      if (this.target.pass && this.video && this.video.readyState >= 1) {
        this.video.currentTime = this.target.pass.t_end;
      }
      this.seekDistance(this.target.totalLen, false, false);
    }
  }

  advanceCorridorPast(boundaryP) {
    const t = this.target;
    if (!t?.isCorridor || !this.walking) return;
    if (boundaryP >= 1 - 1e-4) {
      this.stopWalking(true);
      return;
    }
    const nextP = clamp(boundaryP + 1e-4, 0, 1);
    const nextD = nextP * t.totalLen;
    const prevClip = t.activeClip;
    this.seekDistance(nextD, true, true);
    if (t.activeClip && t.activeClip !== prevClip) {
      const samePlayingVideo = prevClip && this.video && !this.video.hidden && !this.video.paused &&
        prevClip.route?.video_id === t.activeClip.route?.video_id &&
        Math.abs(t.activeClip.pass.t_start - prevClip.pass.t_end) <= 0.35;
      if (samePlayingVideo) return;
      // refreshMedia(true) will resume video playback or runWalkLoop automatically.
    }
    this.lastWalkTime = performance.now();
  }

  runWalkLoop() {
    cancelAnimationFrame(this.walkFrame);
    const step = now => {
      if (!this.walking || !this.open || !this.target) return;
      const t = this.target;
      const dt = Math.max(0, Math.min(0.25, (now - this.lastWalkTime) / 1000));
      this.lastWalkTime = now;

      if (t.pass && this.video && !this.video.hidden && !this.video.paused) {
        const cur = this.video.currentTime;
        if (cur >= t.pass.t_end - 0.1) {
          if (t.isCorridor) this.advanceCorridorPast(t.activeClip?.p1 ?? t.activeSeg?.p1 ?? t.p);
          else this.stopWalking(true);
          if (this.walking) this.walkFrame = requestAnimationFrame(step);
          return;
        }
        if (cur < t.pass.t_start - 0.05) {
          this.video.currentTime = t.pass.t_start;
        } else if (!this.video.seeking && !this.scrubbing) {
          this.syncFromVideoTime(cur);
        }
      } else if (this.mediaLoading) {
        // Wait for the newly entered video segment to buffer before advancing time.
      } else if (t.pass && Number.isFinite(t.t_sec)) {
        const nextT = t.t_sec + dt;
        if (nextT >= t.pass.t_end - 0.08) {
          if (t.isCorridor) this.advanceCorridorPast(t.activeClip?.p1 ?? t.activeSeg?.p1 ?? t.p);
          else this.stopWalking(true);
          if (this.walking) this.walkFrame = requestAnimationFrame(step);
          return;
        }
        this.syncFromVideoTime(nextT, true);
      } else {
        // Smoothly glide through gray unfilmed segments at 12 m/s, resuming video on the next green segment.
        const nextD = t.distM + dt * WALK_SPEED_MPS;
        const segEndM = t.isCorridor && t.activeSeg ? t.activeSeg.p1 * t.totalLen : t.totalLen;
        if (nextD >= segEndM - 0.05) {
          if (t.isCorridor && (t.activeSeg?.p1 ?? 1) < 1 - 1e-4) {
            this.advanceCorridorPast(t.activeSeg.p1);
          } else {
            this.stopWalking(true);
            return;
          }
        } else {
          this.seekDistance(nextD, false, false);
        }
      }
      this.walkFrame = requestAnimationFrame(step);
    };
    this.walkFrame = requestAnimationFrame(step);
  }

  syncFromVideoTime(tSec, updateThumb = false) {
    const t = this.target;
    if (!t?.pass) return;
    if (t.isCorridor && t.activeClip) {
      const { cp, u, t_sec } = corridorTimeToCpAndU(t.activeClip, tSec);
      const cam = roadCamera(t.activeClip.road, u, t.activeClip.effectiveDir, t.activeClip.arcs);
      if (!cam) return;
      t.t_sec = t_sec;
      t.p = t.progress = cp;
      t.distM = cp * t.totalLen;
      t.s_m = t.corridorDir === 'reverse' ? t.totalLen - t.distM : t.distM;
      t.u = u;
      t.x = cam.x;
      t.y = cam.y;
      t.yaw_deg = cam.yaw_deg;
      const segNow = this.clipAtProgress(t.timeline, cp, t.activeClip.clip_id).seg;
      if (segNow) t.activeSeg = segNow;
      this.map.selectedU = u;
      this.syncScrubberUI();
      this.updatePose(t, true);
      if (updateThumb) this.updateKeyframeFallback(t_sec);
    } else {
      const clamped = clamp(tSec, t.pass.t_start, t.pass.t_end);
      const { p, u } = timeToProgressAndU(t.knots, clamped, t.u0, t.u1, t.direction === 'reverse');
      const cam = roadCamera(t.road, u, t.direction, t.arcs);
      if (!cam) return;
      t.t_sec = clamped;
      t.p = t.progress = p;
      t.distM = p * t.coveredM;
      t.u = u;
      t.x = cam.x;
      t.y = cam.y;
      t.yaw_deg = cam.yaw_deg;
      this.map.selectedU = u;
      this.syncScrubberUI();
      this.updatePose(t, true);
      if (updateThumb) this.updateKeyframeFallback(clamped);
    }

    if (this.follow && this.ready && !this.cycles) {
      const prev = this.lastSent;
      const elapsed = performance.now() - (prev?.at || 0);
      if (!prev || elapsed >= 850 || (elapsed >= 200 && (
        Math.hypot(t.x - prev.x, t.y - prev.y) >= 5 ||
        Math.abs((t.yaw_deg - prev.yaw_deg + 540) % 360 - 180) >= 14
      ))) this.teleport();
    }
  }

  clearMedia(keepVideo = false) {
    this.mediaSession = null;
    this.mediaLoading = false;
    this.currentThumbPath = null;
    if (this.video) {
      this.video.pause();
      this.video.hidden = true;
      if (!keepVideo) {
        this.video.removeAttribute('src');
        this.video.load();
        this.video.remove();
        this.video = this.videoEntry = null;
      }
    }
    $('sv-thumb').hidden = true;
    $('sv-thumb').removeAttribute('src');
    $('sv-real-empty').hidden = false;
    $('sv-mount').hidden = true;
    this.hasReal = false;
    this.setMode('side');
  }

  async refreshMedia(play = false) {
    if (!this.open || !this.target) return;
    const target = this.target;
    const { route, t_sec, pass } = target;
    const id = route?.video_id || null;
    const entry = id ? this.local.entries?.[id] : null;
    const reuse = Boolean(this.video && entry && this.videoEntry === entry && !this.video.error);
    this.clearMedia(reuse);
    const session = this.mediaSession = Symbol();
    const current = () => this.mediaSession === session && this.target === target;
    const label = $('sv-real-label'), status = $('sv-real-status');
    label.textContent = '实拍路况';
    label.title = '';

    if (!id || !pass || !Number.isFinite(t_sec)) {
      label.textContent = '暂未实拍';
      status.textContent = '该段暂未实拍 · 右侧 3D 校园继续沿路漫游';
      $('sv-mount').hidden = true;
      return;
    }

    const thumb = $('sv-thumb');
    const frame = this.local.getFrames(id, t_sec, t_sec, 1)[0];
    const reveal = node => {
      node.hidden = false;
      $('sv-real-empty').hidden = true;
      this.hasReal = true;
      this.updateModes();
    };
    const missing = () => {
      if (!current() || this.hasReal) return;
      $('sv-real-empty').hidden = false;
      this.setMode('side');
      status.textContent = this.local.isReady()
        ? '本机暂未找到这段道路的实拍画面，仍可直接逛右侧 3D 校园。'
        : '这条路已有实拍记录，挂载本地素材后即可边看实拍边逛。';
      $('sv-mount').hidden = false;
      if (play && !this.cycles && !this.walking) this.startWalking();
    };

    status.textContent = '正在读取实拍画面…';
    let videoPending = Boolean(entry?.media_relpath);
    this.mediaLoading = videoPending;
    if (frame) {
      this.currentThumbPath = frame.relpath;
      const url = await this.local.resolveUrl(frame.relpath);
      if (!current()) return;
      if (url) {
        thumb.onload = () => {
          if (!current() || (this.video && !this.video.hidden)) return;
          label.textContent = '实拍画面';
          reveal(thumb);
          if (play && !videoPending && !this.cycles && !this.walking) this.startWalking();
        };
        thumb.onerror = () => { if (!videoPending) missing(); };
        thumb.src = url;
      } else if (!videoPending) missing();
    }
    if (!videoPending) {
      this.mediaLoading = false;
      if (!frame) missing();
      return;
    }
    const src = await this.local.resolveUrl(entry.media_relpath);
    if (!current()) return;
    if (!src) {
      videoPending = false;
      this.mediaLoading = false;
      if (!this.hasReal) missing();
      if (play && !this.cycles && !this.walking) this.startWalking();
      return;
    }

    const video = this.video ||= document.createElement('video');
    this.videoEntry = entry;
    // Never show native video controls or raw video IDs.
    video.controls = false;
    video.playsInline = true;
    video.hidden = true;
    video.preload = 'auto';
    video.setAttribute('aria-label', '当前道路实拍画面');

    let seekingInitial = true;
    const seekToInitial = () => {
      if (!current()) return;
      const cur = this.target;
      const activePass = cur?.activeClip?.pass ?? cur?.pass;
      if (!activePass) return;
      const desired = clamp(cur.t_sec ?? activePass.t_start, activePass.t_start, activePass.t_end);
      const bounded = video.duration ? Math.min(desired, video.duration) : desired;
      if (Math.abs(video.currentTime - bounded) > 0.02) {
        video.currentTime = bounded;
      }
      showVideo();
    };
    const showVideo = () => {
      if (!current() || !seekingInitial || video.seeking || video.readyState < 2) return;
      seekingInitial = false;
      this.mediaLoading = false;
      thumb.hidden = true;
      label.textContent = '实拍路况';
      reveal(video);
      if (play && !this.cycles) this.startWalking();
    };

    video.onloadedmetadata = seekToInitial;
    video.onloadeddata = video.oncanplay = showVideo;
    video.onseeked = () => {
      if (!current()) return;
      if (seekingInitial) showVideo();
    };
    video.ontimeupdate = () => {
      if (!current() || !this.walking || this.video !== video) return;
      const cur = this.target;
      const clip = cur?.activeClip;
      const endSec = clip?.pass?.t_end ?? cur?.pass?.t_end;
      if (Number.isFinite(endSec) && video.currentTime >= endSec - 0.1) {
        if (cur?.isCorridor) this.advanceCorridorPast(clip?.p1 ?? cur.activeSeg?.p1 ?? cur.p);
        else this.stopWalking(true);
      } else if (!video.seeking && !this.scrubbing) {
        this.syncFromVideoTime(video.currentTime);
      }
    };
    video.onended = () => {
      if (!current() || !this.walking) return;
      const cur = this.target;
      const clip = cur?.activeClip;
      if (cur?.isCorridor) this.advanceCorridorPast(clip?.p1 ?? cur.activeSeg?.p1 ?? cur.p);
      else this.stopWalking(true);
    };
    video.onerror = () => {
      if (!current()) return;
      videoPending = false;
      this.mediaLoading = false;
      video.hidden = true;
      this.hasReal = false;
      if (frame && thumb.naturalWidth) {
        label.textContent = '实拍画面';
        reveal(thumb);
        if (play && !this.cycles && !this.walking) this.startWalking();
      } else missing();
    };

    if (!reuse) {
      $('sv-real').prepend(video);
      video.src = src;
    } else if (video.readyState >= 1) {
      seekToInitial();
    }
  }

  updatePose({ x, y, yaw_deg, pitch_deg = PITCH, fov_deg = 68 }, moving = false) {
    this.pose = { x, y, yaw_deg, pitch_deg, fov_deg };
    this.map.setCameraPose({ xy: [x, y], yaw_deg, pitch_deg, fov_deg });
    if (moving) {
      const [px, py] = this.map.screen([x, y]);
      const marginX = Math.min(48, this.map.w * 0.12);
      const marginY = Math.min(36, this.map.h * 0.12);
      if (px < marginX || px > this.map.w - marginX || py < marginY || py > this.map.h - marginY) {
        this.map.followPoint([x, y]);
      }
    }
    this.updatePack();
  }

  modelStatus(text) {
    $('sv-model-status').textContent = text;
    $('sv-model-status').hidden = !text;
  }

  postEngine(payload) {
    if (!this.ready || !this.frame.hasAttribute('src') || !this.frame.contentWindow) return false;
    try {
      this.frame.contentWindow.postMessage(payload, window.location.origin);
      return true;
    } catch {
      return false;
    }
  }

  async showEngine() {
    this.cycles = false;
    $('sv-model-label').textContent = '实时 3D 校园';
    $('sv-progress-card').hidden = true;
    $('sv-image').hidden = $('sv-metrics').hidden = true;
    $('sv-modes').hidden = true;
    if (!this.engineRequest) {
      this.engineRequest = new AbortController();
      this.status = fetch('/_local/streetview/status', {
        cache: 'no-store', signal: this.engineRequest.signal,
      }).then(r => r.ok ? r.json() : null).catch(() => null);
    }
    if (this.ready) {
      this.hideBootOverlay();
      this.modelStatus('');
      this.frame.hidden = false;
      if (this.enginePaused) {
        this.postEngine({ type: 'wushan.streetview.resume' });
        this.enginePaused = false;
      }
      this.teleport();
      return;
    }
    if (this.bootStarting || this.frame.hasAttribute('src')) return;
    this.modelStatus('正在打开实时 3D 校园…');
    const request = this.engineRequest;
    const status = await this.status;
    if (request.signal.aborted || !this.open || this.cycles) return;
    if (status) this.applyDaemonStatus(status);
    if (!status?.engine_available) {
      this.hideBootOverlay();
      return this.modelStatus(NO_ENGINE);
    }
    this.frame.hidden = false;
    if (this.frame.hasAttribute('src') || this.bootStarting) return;

    // Paint the full-page translucent warning card BEFORE assigning iframe src so users see it across shader freeze.
    this.bootStarting = true;
    this.bootDismissed = false;
    this.bootPct = 0;
    this.showBootOverlay(5, '正在启动 3D 校园引擎…');
    await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    this.bootStarting = false;
    if (request.signal.aborted || !this.open || this.cycles || this.frame.hasAttribute('src')) {
      this.hideBootOverlay();
      return;
    }
    this.frame.src = engineUrl(this.pose, this.hour);
    this.engineTimer = setTimeout(() => {
      if (!this.ready && !this.cycles) {
        const msg = '实时 3D 加载较慢，请确认本机引擎资源已就绪。';
        this.modelStatus(msg);
        const overlay = $('sv-boot-overlay');
        if (overlay && !overlay.hidden) {
          const bootText = $('sv-boot-text');
          if (bootText) bootText.textContent = msg;
        }
      }
    }, 45000);
  }

  returnToLive3D(skipIfLive = false, shouldTeleport = true) {
    const wasActive = this.cycles || this.enginePaused || Boolean(this.renderRequest) || !$('sv-progress-card').hidden;
    this.stopStatusPolling();
    this.cancelRender();
    if (skipIfLive && !wasActive) return;
    this.cycles = false;
    $('sv-model-label').textContent = '实时 3D 校园';
    $('sv-progress-card').hidden = true;
    this.setMode('side');
    if (this.ready) {
      this.modelStatus('');
      this.frame.hidden = false;
      if (this.enginePaused) {
        this.postEngine({ type: 'wushan.streetview.resume' });
        this.enginePaused = false;
      }
      if (shouldTeleport) this.teleport();
    } else if (this.open && shouldTeleport) {
      this.showEngine();
    }
  }

  teleport() {
    if (!this.ready || this.cycles || !this.pose) return;
    const { x, y, yaw_deg, pitch_deg } = this.pose;
    this.postEngine({
      type: 'wushan.streetview.teleport',
      x, y, yaw_deg, pitch_deg,
      hour: this.hour,
      first_person: true,
    });
    this.lastSent = { x, y, yaw_deg, at: performance.now() };
  }

  onMessage(event) {
    if (!this.open || !this.frame.hasAttribute('src') || event.origin !== window.location.origin ||
        event.source !== this.frame.contentWindow) return;
    const msg = event.data;
    if (msg?.type === 'wushan.streetview.progress') {
      if (!this.ready && !this.cycles) {
        this.updateBootOverlay(msg.pct, msg.text);
      }
    } else if (msg?.type === 'wushan.streetview.ready') {
      this.ready = true;
      clearTimeout(this.engineTimer);
      this.hideBootOverlay();
      if (this.cycles) {
        this.postEngine({ type: 'wushan.streetview.pause' });
        this.enginePaused = true;
      } else {
        this.modelStatus('');
        this.teleport();
      }
    } else if (this.ready && !this.cycles && msg?.type === 'wushan.streetview.pose' &&
        [msg.x, msg.y, msg.yaw_deg, msg.pitch_deg, msg.fov_deg].every(Number.isFinite)) {
      this.updatePose(msg, true);
    }
  }

  applyDaemonStatus(st) {
    if (!st) return;
    const state = st.state || st.blender_state;
    this.daemonActive = ['loading', 'preparing', 'rendering', 'denoising', 'ready'].includes(state);
    if (this.daemonActive) this.vramReleased = false;
    this.updateFreeButton();
  }

  async syncDaemonBadge() {
    try {
      const res = await fetch('/_local/streetview/status', { cache: 'no-store' });
      if (res.ok) this.applyDaemonStatus(await res.json());
    } catch { /* ignore */ }
  }

  updateFreeButton() {
    const show = !this.vramReleased && (this.daemonActive || !$('sv-image').hidden);
    $('sv-free').hidden = !show;
  }

  stopStatusPolling() {
    if (this.statusTimer) {
      clearInterval(this.statusTimer);
      this.statusTimer = 0;
    }
  }

  updateProgressCard(st) {
    const rawPct = Number.isFinite(st?.progress) ? clamp(st.progress * 100, 0, 100) : 0;
    const pct = Math.round(rawPct);
    $('sv-progress-fill').style.width = `${rawPct.toFixed(1)}%`;
    $('sv-progress-pct').textContent = `${pct}%`;

    const stageLabel = st?.stage_label
      ? humanizeLabel(st.stage_label)
      : '正在连接本机 3080 服务…';
    $('sv-progress-stage').textContent = stageLabel;

    const elapsed = Number.isFinite(st?.elapsed_sec) ? Math.max(0, Math.round(st.elapsed_sec)) : 0;
    const eta = Number.isFinite(st?.eta_sec) ? Math.max(0, Math.ceil(st.eta_sec)) : null;
    if (eta != null) {
      $('sv-progress-time').textContent = `已用 ${elapsed} 秒 · 预计还剩 ${eta} 秒`;
    } else if (st?.stage === 'idle' || !st) {
      $('sv-progress-time').textContent = `已用 ${elapsed} 秒 · 正在准备…`;
    } else {
      $('sv-progress-time').textContent = `已用 ${elapsed} 秒 · 正在收尾出图…`;
    }
  }

  startStatusPolling(signal) {
    this.stopStatusPolling();
    const poll = async () => {
      if (signal.aborted || !this.cycles) {
        this.stopStatusPolling();
        return;
      }
      try {
        const res = await fetch('/_local/streetview/status', { cache: 'no-store', signal });
        if (!res.ok || signal.aborted) return;
        const st = await res.json();
        if (signal.aborted || !this.cycles) return;
        this.applyDaemonStatus(st);
        this.updateProgressCard(st);
      } catch {
        // Ignore transient aborted or offline polling errors while render request reports truth.
      }
    };
    poll();
    this.statusTimer = setInterval(poll, 400);
  }

  cancelRender() {
    this.renderRequest?.abort();
    this.renderRequest = null;
    this.stopStatusPolling();
    $('sv-progress-card').hidden = true;
    $('sv-image').hidden = $('sv-metrics').hidden = true;
    $('sv-image').removeAttribute('src');
    this.setMode('side');
    this.updateFreeButton();
  }

  async render(force = false) {
    if (!this.pose) return;
    this.hideBootOverlay();
    this.stopWalking(false);
    if (this.ready) {
      this.postEngine({ type: 'wushan.streetview.pause' });
      this.enginePaused = true;
    }
    this.cancelRender();
    this.cycles = true;
    this.frame.hidden = true;
    this.modelStatus('');
    $('sv-model-label').textContent = '照片级对比 · 渲染中';

    const card = $('sv-progress-card');
    card.hidden = false;
    $('sv-progress-fill').style.width = '0%';
    $('sv-progress-pct').textContent = '0%';
    $('sv-progress-stage').textContent = '正在连接本机 3080 服务…';
    $('sv-progress-time').textContent = '已用 0 秒 · 正在准备…';

    const controller = this.renderRequest = new AbortController();
    const { signal } = controller;
    this.startStatusPolling(signal);

    const params = {
      ...this.pose,
      fov_deg: clamp(this.pose.fov_deg, 20, 120),
      time_of_day: this.timeOfDay,
      force,
    };
    try {
      const response = await fetch('/_local/streetview/render', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(params),
        signal,
      });
      if (!response.ok) throw new Error();
      const result = await response.json();
      if (signal.aborted) return;
      if (result.ok === false || !/^[0-9a-f]{24}$/.test(result.key)) throw new Error();

      this.stopStatusPolling();
      const image = $('sv-image');
      image.src = `/_local/streetview/cache/${result.key}.jpg`;
      await image.decode();
      if (signal.aborted) return;

      $('sv-layers').style.setProperty('--ratio', image.naturalWidth / image.naturalHeight);
      card.hidden = true;
      this.modelStatus('');
      image.hidden = false;
      $('sv-model-label').textContent = '照片级对比';
      if (!result.cached) {
        this.daemonActive = true;
        this.vramReleased = false;
      }

      const metrics = [];
      const dev = humanizeDevice(result.device);
      if (dev) metrics.push(dev);
      metrics.push(result.cached ? '命中缓存' : '新拍');
      if (Number.isFinite(result.elapsed_ms) && !result.cached) {
        metrics.push(`${(result.elapsed_ms / 1000).toFixed(1)} 秒`);
      }
      $('sv-metrics').textContent = metrics.join(' · ');
      $('sv-metrics').hidden = false;
      this.updateFreeButton();
      this.updateModes();
    } catch {
      if (signal.aborted) return;
      this.stopStatusPolling();
      card.hidden = true;
      this.cycles = false;
      $('sv-model-label').textContent = '照片级对比';
      this.modelStatus('本机 3080 渲染暂不可用，请确认服务已启动或直接点下方道路进度条回到实时 3D。');
      this.updateFreeButton();
    } finally {
      if (this.renderRequest === controller) this.renderRequest = null;
    }
  }

  async releaseVram() {
    if (this.renderRequest) {
      this.returnToLive3D();
    }
    $('sv-free').disabled = true;
    try {
      const res = await fetch('/_local/streetview/stop', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: '{}',
      });
      if (!res.ok) throw new Error();
      this.daemonActive = false;
      this.vramReleased = true;
      this.updateFreeButton();
      this.notify?.('已释放 3080 显存与内存，下次点击「3080 拍此处」会自动重连。');
    } catch {
      this.notify?.('未能释放 3080 显存，请检查本机服务是否运行。');
    } finally {
      $('sv-free').disabled = false;
    }
  }

  setMode(mode) {
    if (mode !== 'side') this.stopWalking(false);
    if (this.video) this.video.controls = false;
    $('sv-layers').dataset.mode = mode;
    $('sv-wipe').hidden = mode !== 'wipe';
    this.updateModes();
  }

  updateModes() {
    $('sv-modes').hidden = $('sv-image').hidden;
    for (const button of this.modeButtons) {
      button.disabled = button.dataset.svMode !== 'side' && !this.hasReal;
      button.setAttribute('aria-pressed', String(button.dataset.svMode === $('sv-layers').dataset.mode));
    }
  }

  async loadPacks() {
    await this.compare.init();
    await Promise.all(this.compare.serverPacks.map(async summary => {
      if (this.packs.has(summary.baseline_id)) return;
      try {
        const response = await fetch(summary.manifest_url, { cache: 'no-store' });
        if (!response.ok) return;
        const { frames } = await response.json();
        if (Array.isArray(frames)) this.packs.set(summary.baseline_id, { ...summary, frames });
      } catch { /* optional pack */ }
    }));
    if (this.open) this.updatePack();
  }

  updatePack() {
    if (!this.target || !this.pose) {
      $('sv-pack').hidden = true;
      return;
    }
    const { route, t_sec } = this.target;
    let best = 40, match = null;
    for (const pack of [this.compare.manifest, ...this.packs.values()]) {
      if (!pack?.frames.length) continue;
      if (route && pack.video_id === route.video_id && t_sec >= pack.t_start && t_sec <= pack.t_end) {
        match = { pack, t_sec };
        break;
      }
      for (const frame of pack.frames) {
        if (!frame.xy) continue;
        const d = Math.hypot(frame.xy[0] - this.pose.x, frame.xy[1] - this.pose.y);
        if (d <= best) {
          best = d;
          match = { pack, t_sec: frame.t_sec };
        }
      }
    }
    this.match = match;
    $('sv-pack').hidden = !match;
    if (match) $('sv-pack').title = match.pack.title;
  }

  async openPack() {
    if (!this.match) return;
    const { pack, t_sec } = this.match;
    const compare = this.compare;
    await compare.setOpen(true);
    if (compare.open && compare.activePackId !== pack.baseline_id) {
      await compare.loadServerPack(pack.baseline_id);
    }
    if (!compare.open || compare.activePackId !== pack.baseline_id) return;
    const frames = compare.manifest.frames;
    const index = frames.reduce((best, frame, i) =>
      Math.abs(frame.t_sec - t_sec) < Math.abs(frames[best].t_sec - t_sec) ? i : best, 0);
    if (compare.mode === 'video') compare.setMode('wipe');
    compare.goToIndex(index);
  }
}
