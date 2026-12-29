/* SPDX-License-Identifier: MIT */
import {
  polylineArcs, positionAt, projectToPolyline, samplePolyline, segTimeOfDay,
} from './map.js';

const $ = id => document.getElementById(id);
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const contains = (span, u) => u >= span.u0 - 1e-6 && u <= span.u1 + 1e-6;
const yaw = (dx, dy) => Math.atan2(dy, dx) * 180 / Math.PI;
const compass = deg => Math.round(((90 - deg) % 360 + 360) % 360) % 360;
const PITCH = -4;
const WALK_SPEED_MPS = 10;
const DIR_CAPSULE = { forward: '正向', reverse: '反向', stationary: '原地' };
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
  // When padding expanded [u0, u1] beyond anchors whose time already sits at tStart/tEnd,
  // map progress over the effective anchor range to prevent leading/trailing freezes.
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

  // Ensure progress along travel direction never jumps backwards between anchors.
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
    this.lastWalkSeek = 0;
    this.lastSent = null;
    this.scrubbing = false;
    this.statusTimer = 0;
    this.target = null;
    this.pose = null;
    this.modeButtons = this.dock.querySelectorAll('[data-sv-mode]');
    this.packs = new Map();

    $('sv-close').onclick = () => this.close();
    $('sv-fullscreen').onclick = () => this.layout(this.fullscreen ? 'split' : 'fullscreen');
    $('sv-mount').onclick = () => local.choose();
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

    this.scrub.addEventListener('pointerdown', () => { this.scrubbing = true; });
    this.scrub.addEventListener('pointerup', () => { this.scrubbing = false; });
    this.scrub.addEventListener('pointercancel', () => { this.scrubbing = false; });
    this.scrub.addEventListener('input', () => {
      if (!this.target) return;
      this.stopWalking(false);
      this.returnToLive3D(true, false);
      this.seekDistance(Number(this.scrub.value), true);
    });
    this.scrub.addEventListener('change', () => {
      this.scrubbing = false;
      if (!this.target) return;
      this.seekDistance(Number(this.scrub.value), true);
    });

    window.addEventListener('message', e => this.onMessage(e));
    window.addEventListener('pagehide', () => this.close());
    document.addEventListener('keydown', e => {
      if (!this.open || e.defaultPrevented || e.key !== 'Escape' || !$('lightbox').hidden) return;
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
      coveredM: totalLen,
      distM: progress * totalLen,
      progress,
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

  buildRoadTarget(road, hit = null) {
    const arcs = this.map.paths.get(road) || polylineArcs(road.xy);
    const totalLen = arcs.totalLen || Number(road.length_m) || 0;
    const { spans, passes } = this.map.getRoadModeData(road);
    const folded = hit?.overflow && passes.find(p => p.direction === hit.direction);
    // Default to best-quality pass (passes are pre-sorted by rating rank in build.py).
    let pass = hit?.pass || folded || null;
    if (!pass && passes.length) {
      if (hit?.u != null) {
        const covering = passes.filter(p => hit.u >= p.u0 - 1e-4 && hit.u <= p.u1 + 1e-4);
        pass = covering[0] || passes[0];
      } else {
        pass = passes[0];
      }
    }
    const u0 = pass ? clamp(pass.u0, 0, 1) : 0;
    const u1 = pass ? clamp(pass.u1, u0, 1) : 1;
    const coveredM = Math.max(0, (u1 - u0) * totalLen);
    const direction = pass?.direction || 'forward';
    const reverse = direction === 'reverse';
    let u = hit?.u != null ? clamp(hit.u, u0, u1) : (reverse ? u1 : u0);
    if (hit?.u == null && pass) {
      // Starting at the road start feels most natural when first clicking a road.
      u = reverse ? u1 : u0;
    } else if (hit?.u == null && !pass) {
      u = 0;
    }
    const spanU = u1 - u0;
    const progress = spanU > 1e-6 ? clamp(reverse ? (u1 - u) / spanU : (u - u0) / spanU, 0, 1) : 0;
    const route = pass ? this.routesById.get(pass.video_id) || null : null;
    const knots = pass ? buildPassKnots(road, pass, route, arcs) : null;
    const t_sec = pass ? progressToTime(knots, progress, pass.t_start, pass.t_end) : null;
    const cam = roadCamera(road, u, direction, arcs);
    if (!cam) return null;

    const segment = route?.segments?.[pass?.seg_idx];
    const anchors = segment?.anchors || [];
    const fallbackStart = anchors[0]?.label || '道路起点';
    const fallbackEnd = anchors.at(-1)?.label || '道路终点';
    const [startLabel, endLabel] = pass
      ? parseEndpoints(pass.label, fallbackStart, fallbackEnd)
      : ['道路起点', '道路终点'];

    return {
      isTrack: false,
      road,
      arcs,
      passes,
      pass,
      route,
      knots,
      u0,
      u1,
      totalLen,
      coveredM,
      distM: progress * coveredM,
      progress,
      u,
      t_sec,
      time_of_day: pass?.time_of_day || (spans[0]?.time_of_day) || (this.map.timeMode === 'night' ? 'night' : 'day'),
      direction,
      startLabel,
      endLabel,
      label: road.name || '未命名道路',
      x: cam.x,
      y: cam.y,
      yaw_deg: cam.yaw_deg,
    };
  }

  initialTarget() {
    const center = [this.map.x, this.map.y];
    let best = Infinity, nearest = null;
    for (const road of this.map.lines) {
      if (!this.map.active(road)) continue;
      const arcs = this.map.paths.get(road);
      const projected = projectToPolyline(center, road.xy, arcs.cum, arcs.totalLen);
      const { spans } = this.map.getRoadModeData(road);
      const recorded = spans.length > 0;
      const u = recorded ? clamp(projected, spans[0].u0, spans[0].u1) : projected;
      const pt = samplePolyline(road.xy, u, arcs);
      if (!pt) continue;
      const distance = Math.hypot(pt.x - center[0], pt.y - center[1]);
      if (!nearest || (recorded && !nearest.recorded) || (recorded === nearest.recorded && distance < best)) {
        best = distance;
        nearest = { road, u, recorded };
      }
    }
    if (nearest) return this.buildRoadTarget(nearest.road, { u: nearest.u });
    return null;
  }

  openAt(item, hit, worldPoint) {
    if (item?.kind === 'route_track') {
      const track = this.map.offroadTracks.find(t => t.segment === item.segment);
      if (track) this.goTo(this.buildTrackTarget(track, worldPoint, hit?.u));
      return;
    }
    const target = item?.segment_key ? this.buildRoadTarget(item, hit) : this.initialTarget();
    if (target) this.goTo(target);
  }

  openRoute(route, t, play = false) {
    if (!route?.segments?.length) return;
    const seg = route.segments.find(s => t >= s.t_start &&
      (t < s.t_end || (t === route.duration_sec && t === s.t_end))) || route.segments[0];
    const road = seg.road?.segment_key ? this.map.byKey.get(seg.road.segment_key) : null;
    if (road) {
      const { passes } = this.map.getRoadModeData(road);
      const pass = passes.find(p => p.video_id === route.video_id && p.seg_idx === seg.seg_idx);
      const arcs = this.map.paths.get(road);
      if (pass) {
        const knots = buildPassKnots(road, pass, route, arcs);
        const { u } = timeToProgressAndU(knots, clamp(t, pass.t_start, pass.t_end), pass.u0, pass.u1, pass.direction === 'reverse');
        const target = this.buildRoadTarget(road, { pass, u });
        if (target) this.goTo(target, play);
        return;
      }
      const target = this.buildRoadTarget(road, { u: 0 });
      if (target) this.goTo(target, play);
      return;
    }
    const track = this.map.offroadTracks.find(tr => tr.segment === seg);
    if (track) {
      const frac = seg.t_end > seg.t_start ? clamp((t - seg.t_start) / (seg.t_end - seg.t_start), 0, 1) : 0;
      this.goTo(this.buildTrackTarget(track, null, frac), play);
    }
  }

  goTo(target, play = false) {
    if (!target) return;
    const sameRoad = this.open && this.target && !target.isTrack && !this.target.isTrack &&
      this.target.road?.segment_key === target.road?.segment_key;
    const sameTrack = this.open && this.target && target.isTrack && this.target.isTrack &&
      this.target.track === target.track;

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

    this.stopWalking(false);
    this.returnToLive3D(true, false);
    this.target = target;
    if (target.isTrack) {
      this.map.setSpotlightTrack(target.track);
    } else if (!sameRoad) {
      this.map.setSpotlightRoad(target.road);
    }
    this.map.selectedPass = target.pass || null;
    this.map.selectedU = target.u;

    this.renderRoadHeader();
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
    const { road, u } = this.target;
    const next = this.buildRoadTarget(road, { u });
    if (next) {
      this.target = next;
      this.map.selectedPass = next.pass || null;
      this.map.selectedU = next.u;
      this.renderRoadHeader();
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
    this.map.setSpotlightRoad(null);
    this.onClose?.();
  }

  renderRoadHeader() {
    const t = this.target;
    if (!t) return;
    $('sv-location').textContent = t.label;
    const dirsEl = $('sv-dirs');
    const passesEl = $('sv-passes');
    dirsEl.replaceChildren();
    passesEl.replaceChildren();

    if (t.isTrack || !t.passes.length) {
      dirsEl.hidden = true;
      passesEl.hidden = true;
      return;
    }

    const groups = new Map();
    for (const dir of ['forward', 'reverse', 'stationary']) {
      const list = t.passes.filter(p => p.direction === dir);
      if (list.length) groups.set(dir, list);
    }

    if (groups.size > 0) {
      for (const [dir, list] of groups.entries()) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.textContent = DIR_CAPSULE[dir] || dir;
        btn.setAttribute('aria-pressed', String(t.pass?.direction === dir));
        btn.onclick = () => {
          if (t.pass?.direction === dir) return;
          const next = this.buildRoadTarget(t.road, { pass: list[0] });
          if (next) this.goTo(next);
        };
        dirsEl.append(btn);
      }
      dirsEl.hidden = false;
    } else {
      dirsEl.hidden = true;
    }

    const activeGroup = groups.get(t.pass?.direction) || [];
    if (activeGroup.length >= 2) {
      activeGroup.forEach((p, idx) => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'sv-pass-pill';
        btn.textContent = `第 ${idx + 1} 趟`;
        btn.setAttribute('aria-pressed', String(p.pass_id === t.pass?.pass_id));
        btn.onclick = () => {
          if (p.pass_id === t.pass?.pass_id) return;
          const next = this.buildRoadTarget(t.road, { pass: p });
          if (next) this.goTo(next);
        };
        passesEl.append(btn);
      });
      passesEl.hidden = false;
    } else {
      passesEl.hidden = true;
    }
  }

  syncScrubberUI() {
    const t = this.target;
    if (!t) return;
    const total = Math.max(0, t.coveredM);
    this.scrub.min = '0';
    this.scrub.max = String(total > 0 ? total : 1);
    this.scrub.disabled = total <= 0.1;
    this.scrub.value = String(clamp(t.distM, 0, total));
    $('sv-start-label').textContent = t.startLabel;
    $('sv-start-label').title = t.startLabel;
    $('sv-end-label').textContent = t.endLabel;
    $('sv-end-label').title = t.endLabel;
    $('sv-hud').textContent = total > 0
      ? `第 ${Math.round(clamp(t.distM, 0, total))} m / ${Math.round(total)} m`
      : '当前路段';
  }

  seekDistance(distM, syncMedia = true) {
    const t = this.target;
    if (!t) return;
    const total = Math.max(0, t.coveredM);
    const d = total > 0 ? clamp(distM, 0, total) : 0;
    const progress = total > 0 ? d / total : 0;
    const reverse = t.direction === 'reverse';
    const spanU = t.u1 - t.u0;
    const u = spanU > 1e-6 ? clamp(reverse ? t.u1 - progress * spanU : t.u0 + progress * spanU, t.u0, t.u1) : t.u0;
    const cam = roadCamera(t.road, u, t.direction, t.arcs);
    if (!cam) return;

    t.distM = d;
    t.progress = progress;
    t.u = u;
    t.x = cam.x;
    t.y = cam.y;
    t.yaw_deg = cam.yaw_deg;
    if (t.pass) {
      t.t_sec = progressToTime(t.knots, progress, t.pass.t_start, t.pass.t_end);
    }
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
      this.programSeekAt = performance.now();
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
    const atEnd = t.pass
      ? (Number.isFinite(t.t_sec) && t.t_sec >= t.pass.t_end - 0.12) || (t.coveredM > 0 && t.distM >= t.coveredM - 0.5)
      : (t.coveredM > 0 && t.distM >= t.coveredM - 0.5);
    if (atEnd) this.seekDistance(0, true);

    this.setWalkButton(true);
    this.lastWalkTime = performance.now();
    this.lastWalkSeek = 0;

    // If a video is ready for this pass, drive playback smoothly locked to [t_start, t_end].
    if (t.pass && this.video && !this.video.hidden && this.video.readyState >= 2) {
      const targetTime = clamp(t.t_sec ?? t.pass.t_start, t.pass.t_start, t.pass.t_end);
      if (Math.abs(this.video.currentTime - targetTime) > 0.08) {
        this.programSeekAt = performance.now();
        this.video.currentTime = targetTime;
      }
      this.video.play().then(() => {
        if (!this.walking || this.target !== t) {
          this.video?.pause();
          return;
        }
        this.runWalkLoop();
      }).catch(() => {
        // Autoplay rejected or media blocked: fall back seamlessly to virtual road walk.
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
        this.programSeekAt = performance.now();
        this.video.currentTime = this.target.pass.t_end;
      }
      this.seekDistance(this.target.coveredM, false);
    }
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
        if (cur >= t.pass.t_end - 0.08) {
          this.stopWalking(true);
          return;
        }
        if (cur < t.pass.t_start - 0.05) {
          this.programSeekAt = performance.now();
          this.video.currentTime = t.pass.t_start;
        } else if (!this.video.seeking && !this.scrubbing) {
          this.syncFromVideoTime(cur);
        }
      } else if (t.pass && Number.isFinite(t.t_sec)) {
        // Virtual timed walk for unmounted/keyframe-only recorded passes.
        const nextT = t.t_sec + dt;
        if (nextT >= t.pass.t_end - 0.08) {
          this.stopWalking(true);
          return;
        }
        this.syncFromVideoTime(nextT, true);
      } else {
        // Virtual walk along gray unrecorded roads.
        const nextD = t.distM + dt * WALK_SPEED_MPS;
        if (nextD >= t.coveredM) {
          this.stopWalking(true);
          return;
        }
        this.seekDistance(nextD, false);
      }
      this.walkFrame = requestAnimationFrame(step);
    };
    this.walkFrame = requestAnimationFrame(step);
  }

  syncFromVideoTime(tSec, updateThumb = false) {
    const t = this.target;
    if (!t?.pass) return;
    const clamped = clamp(tSec, t.pass.t_start, t.pass.t_end);
    const { p, u } = timeToProgressAndU(t.knots, clamped, t.u0, t.u1, t.direction === 'reverse');
    const cam = roadCamera(t.road, u, t.direction, t.arcs);
    if (!cam) return;
    t.t_sec = clamped;
    t.progress = p;
    t.distM = p * t.coveredM;
    t.u = u;
    t.x = cam.x;
    t.y = cam.y;
    t.yaw_deg = cam.yaw_deg;
    this.map.selectedU = u;
    this.syncScrubberUI();
    this.updatePose(t, true);
    if (updateThumb) this.updateKeyframeFallback(clamped);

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
      label.textContent = '暂无实拍';
      status.textContent = '该道路暂无实拍，可拖动下方道路进度条直接逛 3D 校园';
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
      if (!frame) missing();
      return;
    }
    const src = await this.local.resolveUrl(entry.media_relpath);
    if (!current()) return;
    if (!src) {
      videoPending = false;
      if (!this.hasReal) missing();
      if (play && !this.cycles && !this.walking) this.startWalking();
      return;
    }

    const video = this.video ||= document.createElement('video');
    this.videoEntry = entry;
    // Never show native video controls or raw video duration.
    video.controls = false;
    video.playsInline = true;
    video.hidden = true;
    video.preload = 'auto';
    video.setAttribute('aria-label', '当前道路实拍画面');

    let seekingInitial = true;
    const seekToInitial = () => {
      if (!current()) return;
      const desired = clamp(target.t_sec ?? pass.t_start, pass.t_start, pass.t_end);
      const bounded = video.duration ? Math.min(desired, video.duration) : desired;
      if (Math.abs(video.currentTime - bounded) > 0.02) {
        this.programSeekAt = performance.now();
        video.currentTime = bounded;
      }
      showVideo();
    };
    const showVideo = () => {
      if (!current() || !seekingInitial || video.seeking || video.readyState < 2) return;
      seekingInitial = false;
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
      if (video.currentTime >= pass.t_end - 0.08) {
        this.stopWalking(true);
      } else if (!video.seeking && !this.scrubbing) {
        this.syncFromVideoTime(video.currentTime);
      }
    };
    video.onended = () => {
      if (current() && this.walking) this.stopWalking(true);
    };
    video.onerror = () => {
      if (!current()) return;
      videoPending = false;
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
      this.modelStatus('');
      this.frame.hidden = false;
      if (this.enginePaused) {
        this.postEngine({ type: 'wushan.streetview.resume' });
        this.enginePaused = false;
      }
      this.teleport();
      return;
    }
    this.modelStatus('正在打开实时 3D 校园…');
    const request = this.engineRequest;
    const status = await this.status;
    if (request.signal.aborted || this.cycles) return;
    if (status) this.applyDaemonStatus(status);
    if (!status?.engine_available) return this.modelStatus(NO_ENGINE);
    this.frame.hidden = false;
    if (this.frame.hasAttribute('src')) return;
    this.frame.src = engineUrl(this.pose, this.hour);
    this.engineTimer = setTimeout(() => {
      if (!this.ready && !this.cycles) this.modelStatus('实时 3D 加载较慢，请确认本机引擎资源已就绪。');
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
    if (msg?.type === 'wushan.streetview.ready') {
      this.ready = true;
      clearTimeout(this.engineTimer);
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
    this.stopWalking(false);
    // Truly pause the background live 3D iframe before hiding it so iGPU drops to 0%.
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
