/* SPDX-License-Identifier: MIT */
import {
  clock, DIRECTION_LABEL, polylineArcs, positionAt, projectToPolyline, samplePolyline, segTimeOfDay,
} from './map.js';

const $ = id => document.getElementById(id);
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const contains = (span, u) => u >= span.u0 - 1e-6 && u <= span.u1 + 1e-6;
const yaw = (dx, dy) => Math.atan2(dy, dx) * 180 / Math.PI;
const compass = deg => Math.round(((90 - deg) % 360 + 360) % 360) % 360;
const PITCH = -4;
const NO_ENGINE = '当前服务未提供实时 3D 校园。请在本机挂载引擎后重开实景对比，左侧实拍仍可查看。';
const LOADING = 'RTX 3080 正在载入整校底本，首次约 15–25 秒，之后每机位仅需几秒…';

function roadCamera(road, u, direction, arcs) {
  const point = samplePolyline(road.xy, u, arcs);
  if (!point) return null;
  const { x, y, tx, ty } = point;
  const sign = direction === 'reverse' ? -1 : 1;
  return { x, y, tx, ty, yaw_deg: yaw(sign * tx, sign * ty) };
}

// The compiler pads short/stationary intervals and rounds u to four places.
// Select the clicked interval but interpolate from the original, ordered anchors.
export function roadPoseAt(road, u, pass = null, route = null, span = null) {
  const segment = route?.segments[pass?.seg_idx];
  const arcs = polylineArcs(road.xy);
  const camera = roadCamera(road, u, pass?.direction || segment?.road?.direction, arcs);
  if (!camera) return null;
  const anchors = segment?.anchors;
  if (!anchors?.length) return { ...camera, t_sec: null };
  if (anchors.length === 1) return { ...camera, t_sec: anchors[0].t_sec };
  const projected = anchors.map(a => projectToPolyline(a.xy, road.xy, arcs.cum, arcs.totalLen));
  const picked = pass.spans?.indexOf(span) ?? -1;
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

// Inverse mapping for playback. Follow bends between anchors and leave gaps alone.
function routePoseAt(map, route, t) {
  const segment = route.segments.find(s => t >= s.t_start &&
    (t < s.t_end || (t === route.duration_sec && t === s.t_end)));
  if (!segment?.anchors.length) return null;
  const { anchors, road } = segment;
  const b = anchors.findIndex(a => a.t_sec > t);
  const i = b < 0 ? anchors.length - 1 : Math.max(1, b);
  const a0 = anchors[i - 1] || anchors[0], a1 = anchors[i] || a0;
  const line = map.byKey.get(road?.segment_key);
  const info = { route, t_sec: t, time_of_day: segTimeOfDay(segment), label: road?.road_name || route.title };
  if (line) {
    const arcs = map.paths.get(line);
    const project = a => projectToPolyline(a.xy, line.xy, arcs.cum, arcs.totalLen);
    const f = clamp((t - a0.t_sec) / (a1.t_sec - a0.t_sec || 1), 0, 1);
    const u = project(a0) * (1 - f) + project(a1) * f;
    const pose = roadCamera(line, u, road.direction, arcs);
    if (pose) return { ...info, ...pose, road: line, u };
  }
  const [x, y] = positionAt(segment, t);
  return { ...info, x, y, yaw_deg: yaw(a1.xy[0] - a0.xy[0], a1.xy[1] - a0.xy[1]) };
}

export function engineUrl({ x, y, yaw_deg }, hour) {
  return `/_local/engine/index.html?embed=streetview#here_${Math.round(x * 10)}_${Math.round(y * 10)}_${compass(yaw_deg)}_1_${hour * 60}`;
}

export class StreetviewWorkbench {
  constructor({ map, routesById, local, compare, onBeforeOpen, onClose }) {
    Object.assign(this, { map, routesById, local, compare, onBeforeOpen, onClose });
    this.workspace = $('workspace');
    this.dock = $('streetview-dock');
    this.frame = $('sv-engine');
    this.open = false;
    this.follow = true;
    this.modeButtons = this.dock.querySelectorAll('[data-sv-mode]');
    this.packs = new Map();
    $('sv-close').onclick = () => this.close();
    $('sv-fullscreen').onclick = () => this.layout(this.fullscreen ? 'split' : 'fullscreen');
    $('sv-minimize').onclick = () => this.layout(this.minimized ? 'split' : 'minimized');
    $('sv-mount').onclick = () => local.choose();
    $('sv-follow').onclick = () => {
      this.follow = !this.follow;
      $('sv-follow').setAttribute('aria-pressed', String(this.follow));
      if (this.follow && this.video?.readyState >= 2) this.followVideo(true);
    };
    $('sv-cycles').onclick = () => this.cycles ? this.showEngine() : this.render();
    $('sv-render').onclick = () => this.render(true);
    $('sv-pack').onclick = () => this.openPack();
    for (const button of this.modeButtons) button.onclick = () => this.setMode(button.dataset.svMode);
    $('sv-wipe').oninput = e => $('sv-layers').style.setProperty('--wipe', e.target.value + '%');
    window.addEventListener('message', e => this.onMessage(e));
    window.addEventListener('pagehide', () => this.close());
    document.addEventListener('keydown', e => {
      if (!this.open || e.defaultPrevented || e.key !== 'Escape' || !$('lightbox').hidden ||
          e.target.matches?.('input, select, textarea, video')) return;
      if (this.fullscreen) this.layout('split');
      else this.close();
    });
  }

  get timeOfDay() {
    return this.map.timeMode === 'all' ? this.target.time_of_day || 'day' : this.map.timeMode;
  }

  get hour() { return this.timeOfDay === 'night' ? 20 : 14; }

  roadTarget(road, hit) {
    const { spans, passes } = this.map.getRoadModeData(road);
    const folded = hit?.overflow && passes.find(p => p.direction === hit.direction);
    const seed = folded || spans[0];
    const u = hit?.u ?? (seed ? (seed.u0 + seed.u1) / 2 : 0.5);
    const span = spans.find(s => contains(s, u));
    const pass = hit?.pass || folded || (span && (passes.find(p =>
      p.video_id === span.video_id && p.seg_idx === span.seg_idx) || span));
    const route = this.routesById.get(pass?.video_id);
    const pose = roadPoseAt(road, u, pass, route, hit?.span);
    if (!pose) return null;
    const direction = DIRECTION_LABEL[pass?.direction];
    return {
      ...pose, road, u, route, time_of_day: pass?.time_of_day,
      label: direction ? `${road.name} · ${direction}` : road.name,
    };
  }

  // Without a selection, start on the closest recorded stretch in this district.
  initialTarget() {
    const center = [this.map.x, this.map.y];
    let best = Infinity, nearest;
    for (const road of this.map.lines) {
      if (!this.map.active(road)) continue;
      const arcs = this.map.paths.get(road);
      const projected = projectToPolyline(center, road.xy, arcs.cum, arcs.totalLen);
      const { spans } = this.map.getRoadModeData(road);
      for (const span of spans.length ? spans : [{ u0: 0, u1: 1 }]) {
        const u = clamp(projected, span.u0, span.u1);
        const point = samplePolyline(road.xy, u, arcs);
        if (!point) continue;
        const distance = Math.hypot(point.x - center[0], point.y - center[1]);
        const recorded = spans.length > 0;
        if (!nearest || (recorded && !nearest.recorded) || (recorded === nearest.recorded && distance < best)) {
          best = distance;
          nearest = { road, u, recorded };
        }
      }
    }
    if (nearest) return this.roadTarget(nearest.road, nearest);
    return { x: center[0], y: center[1], yaw_deg: 90, label: '点下方地图选路' };
  }

  openAt(item, hit, worldPoint) {
    if (item?.kind === 'route_track') {
      this.goTo({
        x: worldPoint[0], y: worldPoint[1], yaw_deg: hit.yaw_deg, t_sec: item.t,
        route: item.route, time_of_day: segTimeOfDay(item.segment), label: item.shortLabel,
      });
    } else {
      this.goTo(item?.segment_key ? this.roadTarget(item, hit) : this.initialTarget());
    }
  }

  openRoute(route, t, play = false) {
    const target = routePoseAt(this.map, route, t);
    if (target) this.goTo(target, play, true);
  }

  goTo(target, play = false, center = false) {
    if (!target) return;
    if (!this.open) {
      this.onBeforeOpen();
      this.open = this.map.pickNearest = true;
      this.dock.hidden = false;
      this.workspace.classList.add('streetview-active');
      this.workspace.parentElement.classList.add('streetview-active');
      this.legendOpen = $('legend').open;
      $('legend').open = false;
      $('streetview-toggle').setAttribute('aria-pressed', 'true');
      this.layout('split');
      this.loadPacks();
      center = true;
    } else if (this.minimized) this.layout('split');
    this.target = target;
    this.updatePose(target);
    if (center) this.map.followPoint([target.x, target.y]);
    this.refreshMedia(play);
    if (this.cycles) this.render();
    else this.showEngine();
  }

  changeTime() {
    if (!this.open) return;
    const { road, u, time_of_day } = this.target;
    const matches = this.map.timeMode === 'all' || this.map.timeMode === time_of_day;
    if (road && (!matches || !this.target.route)) return this.openAt(road, { u });
    if (!road) this.refreshMedia();
    this.updatePack();
    if (this.cycles) this.render();
    else this.teleport();
  }

  layout(mode) {
    this.fullscreen = mode === 'fullscreen';
    this.minimized = mode === 'minimized';
    if (this.minimized) this.video?.pause();
    this.workspace.classList.toggle('streetview-mini', this.minimized);
    this.workspace.classList.toggle('streetview-full', this.fullscreen);
    $('sv-fullscreen').setAttribute('aria-pressed', String(this.fullscreen));
    $('sv-fullscreen').textContent = this.fullscreen ? '↙ 恢复分屏' : '⛶ 全屏';
    $('sv-minimize').setAttribute('aria-expanded', String(!this.minimized));
    $('sv-minimize').textContent = this.minimized ? '＋ 展开' : '− 收起';
  }

  close() {
    if (!this.open) return;
    this.open = this.map.pickNearest = false;
    this.layout('split');
    this.clearMedia();
    this.cancelRender();
    this.engineRequest?.abort();
    this.engineRequest = null;
    clearTimeout(this.engineTimer);
    this.frame.removeAttribute('src');
    this.frame.hidden = true;
    this.ready = this.cycles = false;
    this.dock.hidden = true;
    this.workspace.classList.remove('streetview-active');
    this.workspace.parentElement.classList.remove('streetview-active');
    $('streetview-toggle').setAttribute('aria-pressed', 'false');
    $('legend').open = this.legendOpen;
    this.map.setCameraPose(null);
    this.onClose?.();
  }

  clearMedia(keepVideo = false) {
    cancelAnimationFrame(this.playFrame);
    this.mediaSession = null;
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
    if (!this.open) return;
    const { route, t_sec } = this.target;
    const id = this.target.time_of_day && this.target.time_of_day !== this.timeOfDay ? null : route?.video_id;
    const entry = this.local.entries?.[id];
    const reuse = this.video && this.videoEntry === entry && !this.video.error;
    this.clearMedia(reuse);
    const session = this.mediaSession = Symbol();
    const current = () => this.mediaSession === session;
    const label = $('sv-real-label'), status = $('sv-real-status');
    label.textContent = '实拍路况';
    label.title = '';
    if (!id || !Number.isFinite(t_sec)) {
      status.textContent = '此处暂无实拍视频，右侧仍可自由浏览最新 3D 校园';
      return;
    }
    label.textContent = `实拍路况 · ${clock(t_sec, true)}`;
    label.title = route.title;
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
      status.textContent = this.local.isReady() ? '本机未找到可播放的实拍或关键帧。' : '此处有实拍记录，请挂载本地素材。';
      $('sv-mount').hidden = false;
    };
    status.textContent = '正在定位实拍画面…';
    let videoPending = Boolean(entry?.media_relpath);
    if (frame) {
      const url = await this.local.resolveUrl(frame.relpath);
      if (!current()) return;
      if (url) {
        thumb.onload = () => {
          if (!current() || (this.video && !this.video.hidden)) return;
          label.textContent = `关键帧 · ${clock(frame.t_sec, true)}`;
          reveal(thumb);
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
      return missing();
    }
    const video = this.video ||= document.createElement('video');
    this.videoEntry = entry;
    video.controls = video.playsInline = true;
    video.hidden = true;
    video.preload = 'auto';
    video.setAttribute('aria-label', '实拍路况');
    let seekingToClick = true;
    const seek = () => {
      if (!current()) return;
      const target = Math.min(t_sec, video.duration || t_sec);
      if (Math.abs(video.currentTime - target) > 0.001) video.currentTime = target;
      showVideo();
    };
    const showVideo = () => {
      if (!current() || !seekingToClick || video.seeking || video.readyState < 2) return;
      seekingToClick = false;
      thumb.hidden = true;
      label.textContent = `实拍路况 · ${clock(t_sec, true)}`;
      reveal(video);
      if (play && !this.cycles && !this.minimized) video.play().catch(() => {});
    };
    const tick = () => {
      if (!current() || video.paused) return;
      if (!video.seeking) this.followVideo(false);
      this.playFrame = requestAnimationFrame(tick);
    };
    video.onplay = () => {
      cancelAnimationFrame(this.playFrame);
      tick();
    };
    video.onpause = () => {
      if (current() && !this.cycles && !seekingToClick && !video.seeking && !video.error) this.followVideo(true);
    };
    video.onloadedmetadata = seek;
    video.onloadeddata = video.oncanplay = showVideo;
    video.onseeked = () => {
      if (!current()) return;
      if (seekingToClick) showVideo();
      else if (Math.abs(video.currentTime - this.target.t_sec) > 0.01) this.followVideo(true);
    };
    video.onerror = () => {
      if (!current()) return;
      videoPending = false;
      video.hidden = true;
      this.hasReal = false;
      if (frame && thumb.naturalWidth) {
        label.textContent = `关键帧 · ${clock(frame.t_sec, true)}`;
        reveal(thumb);
      } else missing();
    };
    if (!reuse) {
      $('sv-real').prepend(video);
      video.src = src;
    } else if (video.readyState >= 1) seek();
  }

  followVideo(force) {
    const t = this.video.currentTime;
    const { route } = this.target;
    if (!route) return;
    this.target.t_sec = t;
    $('sv-real-label').textContent = `实拍路况 · ${clock(t, true)}`;
    if (!this.follow) {
      this.updatePack();
      return;
    }
    const pose = routePoseAt(this.map, route, t);
    if (!pose) return;
    this.target = pose;
    this.updatePose(pose, true);
    if (this.cycles || !this.ready) return;
    const prev = this.lastSent;
    const elapsed = performance.now() - (prev?.at || 0);
    if (force || !prev || elapsed >= 1000 || (elapsed >= 200 && (
      Math.hypot(pose.x - prev.x, pose.y - prev.y) >= 6 ||
      Math.abs((pose.yaw_deg - prev.yaw_deg + 540) % 360 - 180) >= 15
    ))) this.teleport();
  }

  updatePose({ x, y, yaw_deg, pitch_deg = PITCH, fov_deg = 68 }, moving = false) {
    this.pose = { x, y, yaw_deg, pitch_deg, fov_deg };
    this.map.setCameraPose({ xy: [x, y], yaw_deg, pitch_deg, fov_deg });
    if (moving) {
      const [px, py] = this.map.screen([x, y]);
      if (px < 0 || px > this.map.w || py < 0 || py > this.map.h) this.map.followPoint([x, y]);
    }
    $('sv-location').textContent = this.target.label;
    $('sv-hud').textContent = `XY (${x.toFixed(1)}, ${y.toFixed(1)}) m · 朝向 ${yaw_deg.toFixed(1)}° · 俯仰 ${pitch_deg.toFixed(1)}°`;
    this.updatePack();
  }

  modelStatus(text) {
    $('sv-model-status').textContent = text;
    $('sv-model-status').hidden = !text;
  }

  async showEngine() {
    this.cancelRender();
    this.cycles = false;
    $('sv-cycles').setAttribute('aria-pressed', 'false');
    $('sv-model-label').textContent = '最新 3D 校园 · 实时';
    if (!this.engineRequest) {
      this.engineRequest = new AbortController();
      this.status = fetch('/_local/streetview/status', {
        cache: 'no-store', signal: this.engineRequest.signal,
      }).then(r => r.ok ? r.json() : null).catch(() => null);
    }
    if (this.ready) {
      this.modelStatus('');
      this.frame.hidden = false;
      this.teleport();
      return;
    }
    this.modelStatus('正在载入实时 3D 校园…');
    const request = this.engineRequest;
    const status = await this.status;
    if (request.signal.aborted || this.cycles) return;
    if (!status?.engine_available) return this.modelStatus(NO_ENGINE);
    this.frame.hidden = false;
    if (this.frame.hasAttribute('src')) return;
    this.frame.src = engineUrl(this.pose, this.hour);
    this.engineTimer = setTimeout(() => {
      if (!this.ready && !this.cycles) this.modelStatus('3D 校园加载较慢，请检查本机引擎资源和 WebGL 支持。');
    }, 45000);
  }

  teleport() {
    if (!this.ready || this.cycles) return;
    const { x, y, yaw_deg, pitch_deg } = this.pose;
    this.frame.contentWindow.postMessage({
      type: 'wushan.streetview.teleport', x, y, yaw_deg, pitch_deg, hour: this.hour, first_person: true,
    }, window.location.origin);
    this.lastSent = { x, y, yaw_deg, at: performance.now() };
  }

  onMessage(event) {
    if (!this.open || !this.frame.hasAttribute('src') || event.origin !== window.location.origin ||
        event.source !== this.frame.contentWindow) return;
    const msg = event.data;
    if (msg?.type === 'wushan.streetview.ready') {
      this.ready = true;
      clearTimeout(this.engineTimer);
      if (!this.cycles) {
        this.modelStatus('');
        this.teleport(); // Includes any picks made while the initial scene was loading.
      }
    } else if (this.ready && !this.cycles && msg?.type === 'wushan.streetview.pose' &&
        [msg.x, msg.y, msg.yaw_deg, msg.pitch_deg, msg.fov_deg].every(Number.isFinite)) {
      this.updatePose(msg, true);
    }
  }

  cancelRender() {
    this.renderRequest?.abort();
    this.renderRequest = null;
    $('sv-image').hidden = $('sv-metrics').hidden = true;
    $('sv-image').removeAttribute('src');
    this.setMode('side');
  }

  async render(force = false) {
    const warmup = !this.cycles || !this.warmed;
    if (!this.cycles) this.warmed = false;
    this.cancelRender();
    this.cycles = true;
    this.frame.hidden = true;
    this.video?.pause();
    $('sv-cycles').setAttribute('aria-pressed', 'true');
    $('sv-model-label').textContent = '最新 3D 校园 · Cycles';
    this.modelStatus(warmup ? '正在连接本机渲染服务…' : '正在渲染当前机位…');
    const { signal } = this.renderRequest = new AbortController();
    const params = {
      ...this.pose, fov_deg: clamp(this.pose.fov_deg, 20, 120), time_of_day: this.timeOfDay, force,
    };
    const post = async (url, body) => {
      const response = await fetch(url, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal,
      });
      if (!response.ok) throw new Error();
      const result = await response.json();
      if (result.ok === false || result.available === false) throw new Error();
      return result;
    };
    try {
      if (warmup) {
        const state = await post('/_local/streetview/warmup', {});
        if (signal.aborted) return;
        this.warmed = true;
        this.modelStatus(state.state === 'loading' ? LOADING : '正在渲染当前机位…');
      }
      // The render endpoint queues during warmup and returns the completed cache key.
      const result = await post('/_local/streetview/render', params);
      if (signal.aborted) return;
      if (!/^[0-9a-f]{24}$/.test(result.key)) throw new Error();
      const image = $('sv-image');
      image.src = `/_local/streetview/cache/${result.key}.jpg`;
      await image.decode();
      if (signal.aborted) return;
      $('sv-layers').style.setProperty('--ratio', image.naturalWidth / image.naturalHeight);
      this.modelStatus('');
      image.hidden = false;
      const metrics = [result.device, result.cached ? '命中缓存' : '新渲染'];
      if (Number.isFinite(result.elapsed_ms)) metrics.push(`${(result.elapsed_ms / 1000).toFixed(2)} 秒`);
      $('sv-metrics').textContent = metrics.filter(Boolean).join(' · ');
      $('sv-metrics').hidden = false;
      this.updateModes();
    } catch {
      if (signal.aborted) return;
      this.warmed = false;
      this.modelStatus('本机渲染暂不可用。请检查 Blender 和整校底本后重渲，或关闭渲染模式返回实时 3D。');
    }
  }

  setMode(mode) {
    if (mode !== 'side') this.video?.pause();
    if (this.video) this.video.controls = mode === 'side';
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
    // The status index contains time ranges only. Read frame positions once,
    // without changing the selected pack or preloading any photos or video.
    await Promise.all(this.compare.serverPacks.map(async summary => {
      if (this.packs.has(summary.baseline_id)) return;
      try {
        const response = await fetch(summary.manifest_url, { cache: 'no-store' });
        if (!response.ok) return;
        const { frames } = await response.json();
        if (Array.isArray(frames)) this.packs.set(summary.baseline_id, { ...summary, frames });
      } catch { /* A missing optional pack never blocks the live comparison. */ }
    }));
    if (this.open) this.updatePack();
  }

  updatePack() {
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
    if (match) $('sv-pack').title = `${match.pack.title} · ${clock(match.t_sec, true)}`;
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
