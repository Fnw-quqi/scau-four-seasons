/* SPDX-License-Identifier: MIT */
import {
  CampusMap, clock, positionAt, RATING_LABEL, RATING_RANK, RATING_COLORS, ROAD_TIER_LABEL,
  inferRoadTier, segRating, routeTimeOfDay, routeMatchesTime, getCoverageForTime,
  corridorKindText, formatCorridorLen,
} from './map.js';
import { Inspector } from './sidebar.js';
import { LocalMount } from './local_mount.js';
import { CompareWorkbench } from './compare.js';
import { StreetviewWorkbench } from './streetview.js';

const $ = id => document.getElementById(id);
const modePrefix = { day: '白天', night: '夜晚', all: '全部' };

let toastTimer;
function notify(text) {
  clearTimeout(toastTimer);
  $('toast').textContent = text;
  $('toast').hidden = false;
  toastTimer = setTimeout(() => { $('toast').hidden = true; }, 4500);
}

function createApp(data, bundle) {
  const state = {
    district: '',
    timeMode: 'day',
    viewMode: 'passes',
    primaryOnly: false,
    priority: false,
    inspectorOpen: false,
    guideDismissed: false,
    route: null,
    segment: null,
    feature: null,
    hitInfo: null,
    t: 0,
    filtered: null,
  };

  const mainEl = document.querySelector('main');
  const moreToggle = $('more-toggle');
  const morePanel = $('more-panel');
  const moreDot = $('more-dot');
  const inspectorToggle = $('inspector-toggle');
  const mapGuide = $('map-guide');

  const polygons = new Map(data.buildings_geo.map(p => [p.poly_id, p]));
  const districts = new Map(data.districts.map(d => [d.id, d]));
  const routesById = new Map(bundle.routes.map(r => [r.video_id, r]));
  const map = new CampusMap(data, bundle, (item, focus, search, hitInfo, worldPoint) => {
    select(item, focus, search, hitInfo, worldPoint);
  });

  function hideGuide() {
    if (state.guideDismissed) return;
    state.guideDismissed = true;
    mapGuide.hidden = true;
  }

  function setMoreOpen(open) {
    morePanel.hidden = !open;
    moreToggle.setAttribute('aria-expanded', String(open));
  }

  function updateMoreDot() {
    const active = Boolean(state.district || state.primaryOnly || state.priority || local.isReady());
    moreDot.hidden = !active;
  }

  function setInspectorOpen(open) {
    state.inspectorOpen = Boolean(open);
    mainEl.classList.toggle('inspector-open', state.inspectorOpen);
    inspectorToggle.setAttribute('aria-expanded', String(state.inspectorOpen));
    inspectorToggle.textContent = state.inspectorOpen ? '📋 收起详细档案栏' : '📋 展开详细档案栏';
    if (!state.inspectorOpen) inspector.expand(false);
  }

  const local = new LocalMount({
    notify,
    onPlay: pauseAnimation,
    onSeek: t => seek(t, false),
    onChange: () => {
      updateMoreDot();
      inspector.refresh();
      streetview.refreshMedia();
    },
    onJumpVideo: (videoId, t) => {
      const route = routesById.get(videoId);
      if (!route) return;
      if (!routeMatchesTime(route, state.timeMode)) {
        setTimeMode('all', false);
      }
      openRoute(route, t, true);
    },
  });

  const compare = new CompareWorkbench({
    map,
    notify,
    onBeforeOpen: () => {
      hideGuide();
      setMoreOpen(false);
      setInspectorOpen(false);
      streetview.close();
      pause();
    },
  });

  const streetview = new StreetviewWorkbench({
    map, routesById, local, compare, notify,
    onBeforeOpen: () => {
      hideGuide();
      setMoreOpen(false);
      if (compare.open) compare.setOpen(false);
      if (state.route) closeRoute(false);
      setInspectorOpen(false);
    },
    onClose: () => {
      state.feature = null;
      state.hitInfo = null;
      if (inspector.tab === 'routes') inspector.refresh();
    },
  });

  function showStreetview(item, hitInfo, worldPoint) {
    hideGuide();
    setMoreOpen(false);
    setInspectorOpen(false);
    streetview.openAt(item, hitInfo, worldPoint);
  }

  const inspector = new Inspector(data, bundle, state, {
    select, route: openRoute, notify, streetview: showStreetview,
    activeRoute: () => streetview.open ? streetview.target?.route : state.route,
  }, local);

  moreToggle.onclick = () => setMoreOpen(morePanel.hidden);
  inspectorToggle.onclick = () => {
    const next = !state.inspectorOpen;
    setInspectorOpen(next);
    if (next) {
      inspector.show(inspector.tab || 'detail', true);
      setMoreOpen(false);
    }
  };
  $('inspector-close').onclick = () => setInspectorOpen(false);

  $('streetview-toggle').onclick = () => {
    setMoreOpen(false);
    if (streetview.open) streetview.close();
    else if (state.feature?.segment_key) showStreetview(state.feature, state.hitInfo);
    else if (state.route) {
      hideGuide();
      setInspectorOpen(false);
      streetview.openRoute(state.route, state.t);
    } else showStreetview();
  };

  const input = $('search'), results = $('results'), scrub = $('scrub');
  const timeButtons = document.querySelectorAll('#time-mode [data-time]');
  const viewButtons = document.querySelectorAll('#view-mode [data-view]');
  const rail = new Map();
  let animation = 0, lastFrame = 0, lastMediaSeek = 0;

  function computeScope(id) {
    const matches = item => !id || item.district_id === id;
    const allLogicalRoads = data.roads.filter(r => r.primary_in_csv && matches(r));
    const roads = state.primaryOnly
      ? allLogicalRoads.filter(r => inferRoadTier(r) === 'primary')
      : allLogicalRoads;
    const buildings = Object.values(data.buildings_index).filter(matches);
    const byRating = { excellent: 0, good: 0, fair: 0, poor: 0, uncovered: 0 };
    let coveredM = 0, totalM = 0;

    for (const r of roads) {
      totalM += r.length_m;
      const rating = getCoverageForTime(bundle.road_coverage[r.osm_id], state.timeMode).best_rating;
      byRating[rating] = (byRating[rating] || 0) + 1;
      if (rating !== 'uncovered') coveredM += r.length_m;
    }

    const gapBuildings = buildings.filter(b => {
      if (b.exterior_status === '独立外模') return false;
      const br = getCoverageForTime(bundle.building_coverage[b.id], state.timeMode).best_rating;
      return br !== 'excellent' && br !== 'good';
    });

    const districtRoutes = bundle.routes.filter(r => !id || r.districts.includes(id));
    const routes = districtRoutes.filter(r => routeMatchesTime(r, state.timeMode));
    const routeCounts = {
      day: districtRoutes.filter(r => routeMatchesTime(r, 'day')).length,
      night: districtRoutes.filter(r => routeMatchesTime(r, 'night')).length,
      all: districtRoutes.length,
    };

    return {
      label: districts.get(id)?.name || '五山全校',
      allLogicalRoads,
      roads,
      buildings,
      byRating,
      coveredCount: roads.length - byRating.uncovered,
      coveredM,
      totalM,
      gapBuildings,
      routes,
      routeCounts,
    };
  }

  for (const { id, name } of [{ id: '', name: '全校十区' }, ...data.districts]) {
    if (id) $('district').add(new Option(name, id));
    const btn = document.createElement('button');
    btn.type = 'button';
    const count = document.createElement('small');
    btn.append(name, count);
    btn.onclick = () => setDistrict(id);
    $('districts').append(btn);
    rail.set(id, { button: btn, count });
  }

  function updateTimelineBand(route) {
    if (!route || !route.duration_sec) return;
    const palette = RATING_COLORS[state.timeMode === 'night' ? 'night' : 'day'];
    const colors = [];
    const percent = time => `${100 * time / route.duration_sec}%`;
    for (const seg of route.segments) {
      const color = palette[segRating(seg)] || palette.uncovered;
      colors.push(`${color} ${percent(seg.t_start)}`, `${color} ${percent(seg.t_end)}`);
    }
    if (colors.length) {
      scrub.style.setProperty('--band', `linear-gradient(to right, ${colors.join(', ')})`);
    }
  }

  function applyState({ fitDistrict = false, preserveScroll = false } = {}) {
    document.documentElement.dataset.theme = state.timeMode === 'night' ? 'night' : 'day';
    const current = computeScope(state.district);
    state.filtered = current;

    $('count-day').textContent = String(current.routeCounts.day);
    $('count-night').textContent = String(current.routeCounts.night);
    $('count-all').textContent = String(current.routeCounts.all);
    for (const btn of timeButtons) {
      btn.setAttribute('aria-pressed', String(btn.dataset.time === state.timeMode));
    }
    for (const btn of viewButtons) {
      btn.setAttribute('aria-pressed', String(btn.dataset.view === state.viewMode));
    }
    $('pass-legend').hidden = state.viewMode !== 'passes';
    $('primary-roads').setAttribute('aria-pressed', String(state.primaryOnly));
    $('priority').setAttribute('aria-pressed', String(state.priority));
    updateMoreDot();

    const prefix = modePrefix[state.timeMode];
    const kind = state.primaryOnly ? '主路' : '道路';
    const { coveredCount, roads, byRating, coveredM, totalM } = current;
    $('stats').textContent = `${prefix}${kind} ${coveredCount}/${roads.length} · 很好 ${byRating.excellent} · 好 ${byRating.good} · 中 ${byRating.fair} · 差 ${byRating.poor}`;
    $('stats').title = `已覆盖 ${(coveredM / 1000).toFixed(1)} / ${(totalM / 1000).toFixed(1)} km`;

    const denom = roads.length || 1;
    $('bar-excellent').style.width = `${100 * byRating.excellent / denom}%`;
    $('bar-good').style.width = `${100 * byRating.good / denom}%`;
    $('bar-fair').style.width = `${100 * byRating.fair / denom}%`;
    $('bar-poor').style.width = `${100 * byRating.poor / denom}%`;

    $('districts-sub').textContent = `${state.timeMode === 'all' ? '综合' : prefix}已拍 / ${state.primaryOnly ? '主要道路' : '登记道路'}`;
    for (const [key, { button, count }] of rail) {
      const s = key === state.district ? current : computeScope(key);
      count.textContent = `${s.coveredCount}/${s.roads.length}`;
      button.setAttribute('aria-pressed', String(key === state.district));
    }

    if (state.route) {
      if (!routeMatchesTime(state.route, state.timeMode)) {
        closeRoute(false);
      } else {
        updateTimelineBand(state.route);
      }
    }

    if ((state.hitInfo?.pass || state.hitInfo?.overflow) &&
        (state.viewMode !== 'passes' || state.hitInfo.timeMode !== state.timeMode ||
         (state.primaryOnly && inferRoadTier(state.feature) !== 'primary'))) {
      const u = state.hitInfo.u;
      state.hitInfo = Number.isFinite(u) ? { u, timeMode: state.timeMode } : null;
      if (!streetview.open) map.select(state.feature);
    } else if (state.hitInfo) {
      state.hitInfo = { ...state.hitInfo, timeMode: state.timeMode };
    }

    map.filter(
      state.district,
      state.priority,
      new Set(current.gapBuildings.map(b => b.id)),
      state.timeMode,
      state.primaryOnly,
      state.viewMode
    );
    if (fitDistrict && !streetview.open) map.fitBBox(districts.get(state.district)?.bbox);

    if (preserveScroll) inspector.refresh();
    else inspector.show(inspector.tab, false);
  }

  function setTimeMode(mode, refresh = true) {
    if (!['day', 'night', 'all'].includes(mode) || state.timeMode === mode) return;
    state.timeMode = mode;
    if (refresh) {
      applyState({ fitDistrict: false, preserveScroll: true });
      streetview.changeTime();
    }
  }

  function setDistrict(id) {
    if (state.route) closeRoute(false);
    if (streetview.open) streetview.close();
    state.feature = null;
    state.hitInfo = null;
    map.select(null);
    state.district = $('district').value = id;
    input.value = '';
    results.hidden = true;
    applyState({ fitDistrict: true, preserveScroll: false });
  }

  function select(item, focus = false, search = false, hitInfo = null, worldPoint = null) {
    if (item?.kind === 'route_track') {
      state.feature = null;
      state.hitInfo = null;
      showStreetview(item, hitInfo, worldPoint);
      return;
    }
    const building = item?.exterior_status;
    const unmapped = building && item.poly_id == null;
    const feature = building && !unmapped ? polygons.get(item.poly_id) : item;
    if (!feature) {
      state.feature = null;
      state.hitInfo = null;
      map.select(null);
      if (state.inspectorOpen) inspector.show('detail', false);
      return;
    }
    if (feature.segment_key) {
      // Clicking any road always enters focused spotlight road streetview.
      state.feature = feature;
      state.hitInfo = hitInfo;
      showStreetview(feature, hitInfo, worldPoint);
      if (state.inspectorOpen) inspector.show('detail', false);
      return;
    }
    state.feature = feature;
    state.hitInfo = null;
    map.select(feature, focus, null, null);
    setInspectorOpen(true);
    inspector.show(unmapped && search ? 'unmapped' : 'detail', true);
  }

  function suggest() {
    const query = input.value.trim().toLowerCase();
    results.replaceChildren();
    results.hidden = !query;
    if (!query) return;
    const todText = { day: '白天', night: '夜晚', mixed: '日夜混合' };
    let totalShown = 0;

    // 1. Prioritize merged main corridors and auto-named branch corridors.
    const corridors = (data.corridors || []).filter(
      c => !state.district || (c.districts || []).includes(state.district)
    );
    const matchCorridor = c => {
      if (c.name?.toLowerCase().includes(query) || c.corridor_id?.toLowerCase().includes(query)) return true;
      return (c.members || []).some(m =>
        (m.name && m.name.toLowerCase().includes(query)) ||
        (m.osm_id != null && String(m.osm_id).includes(query)) ||
        (m.segment_key && m.segment_key.toLowerCase().includes(query))
      );
    };
    const scoreCorridor = c => {
      const name = (c.name || '').toLowerCase();
      if (name === query) return 0;
      if (name.startsWith(query)) return 1;
      if (name.includes(query)) return 2;
      return 3;
    };
    const mainMatches = corridors
      .filter(c => c.kind === 'main' && matchCorridor(c))
      .sort((a, b) => scoreCorridor(a) - scoreCorridor(b) || (b.total_m || 0) - (a.total_m || 0));
    const branchMatches = corridors
      .filter(c => c.kind === 'branch' && matchCorridor(c))
      .sort((a, b) => scoreCorridor(a) - scoreCorridor(b) || (b.total_m || 0) - (a.total_m || 0));

    const corridorRating = c => {
      let best = 'uncovered';
      for (const m of c.members || []) {
        const r = map.byKey.get(m.segment_key);
        if (!r) continue;
        const rr = map.getRoadModeData(r, state.timeMode).bestRating;
        if ((RATING_RANK[rr] ?? 4) < (RATING_RANK[best] ?? 4)) best = rr;
      }
      return best;
    };
    const matchedCorridorIds = new Set();
    const renderCorridorRows = (list, limit) => {
      for (const c of list.slice(0, limit)) {
        matchedCorridorIds.add(c.corridor_id);
        const row = document.createElement('button');
        row.type = 'button';
        row.className = 'corridor-row';
        const titleLine = document.createElement('strong');
        titleLine.textContent = c.name;
        const badge = document.createElement('span');
        badge.className = c.kind === 'main' ? 'corridor-badge' : 'corridor-badge is-branch';
        badge.textContent = corridorKindText(c);
        titleLine.append(badge);
        const description = document.createElement('small');
        const area = (c.districts || []).map(id => districts.get(id)?.name || id).join('、');
        const bestRating = corridorRating(c);
        description.textContent = `${formatCorridorLen(c.total_m)} · ${RATING_LABEL[bestRating]}${area ? ` · ${area}` : ''}`;
        row.append(titleLine, description);
        row.onclick = () => {
          results.hidden = true;
          input.value = c.name;
          hideGuide();
          setInspectorOpen(false);
          streetview.openCorridor(c);
        };
        results.append(row);
        totalShown += 1;
      }
    };
    renderCorridorRows(mainMatches, 15);
    renderCorridorRows(branchMatches, 15);

    // 2. Real footage routes
    const routeMatches = bundle.routes.filter(route => {
      if (route.title?.toLowerCase().includes(query) || route.video_id?.toLowerCase().includes(query)) {
        return true;
      }
      return (route.segments || []).some(seg =>
        seg.permanent_summary?.toLowerCase().includes(query) ||
        (seg.anchors || []).some(a => a.label?.toLowerCase().includes(query))
      );
    });
    for (const route of routeMatches.slice(0, 10)) {
      const row = document.createElement('button');
      row.type = 'button';
      const description = document.createElement('small');
      const area = (route.districts || []).map(id => districts.get(id)?.name || id).join('、');
      description.textContent = `实拍路线 · ${clock(route.duration_sec)} · ${todText[routeTimeOfDay(route)] || '白天'}${area ? ` · ${area}` : ''}`;
      row.append(route.title, description);
      row.onclick = () => {
        results.hidden = true;
        input.value = route.title;
        hideGuide();
        setInspectorOpen(false);
        if (!routeMatchesTime(route, state.timeMode)) setTimeMode('all', true);
        streetview.openRoute(route, 0, false);
      };
      results.append(row);
      totalShown += 1;
    }

    // 3. Buildings & unmatched raw road segments (e.g. direct OSM / segment_key lookup)
    const explicitKeyQuery = /^(?:roads:|context_roads:|\d{6,})/.test(query);
    const items = [
      ...state.filtered.buildings,
      ...data.roads.filter(r => {
        if (state.district && r.district_id !== state.district) return false;
        if (!explicitKeyQuery && r.corridor_id && matchedCorridorIds.has(r.corridor_id)) return false;
        return true;
      }),
    ];
    const matches = items.filter(item => [item.name, item.id, item.osm_id, item.segment_key, item.poly_id]
      .some(value => value != null && String(value).toLowerCase().includes(query)));
    for (const item of matches.slice(0, Math.max(0, 50 - totalShown))) {
      const row = document.createElement('button');
      row.type = 'button';
      const description = document.createElement('small');
      let info;
      if (item.segment_key) {
        const rRating = getCoverageForTime(bundle.road_coverage[item.osm_id], state.timeMode).best_rating;
        info = `${ROAD_TIER_LABEL[inferRoadTier(item)]} · ${RATING_LABEL[rRating]}`;
      } else {
        const bRating = getCoverageForTime(bundle.building_coverage[item.id], state.timeMode).best_rating;
        info = `${item.id} · ${item.poly_id == null ? '未定位' : item.exterior_status} · ${RATING_LABEL[bRating]}`;
      }
      description.textContent = `${districts.get(item.district_id).name} · ${info}`;
      row.append(item.name, description);
      row.onclick = () => {
        results.hidden = true;
        input.value = item.name;
        select(item, true, true);
      };
      results.append(row);
      totalShown += 1;
    }
    if (!totalShown) results.textContent = '当前范围内没有匹配结果';
  }

  for (const btn of timeButtons) {
    btn.onclick = () => setTimeMode(btn.dataset.time, true);
  }
  for (const btn of viewButtons) {
    btn.onclick = () => {
      if (state.viewMode === btn.dataset.view) return;
      state.viewMode = btn.dataset.view;
      applyState({ preserveScroll: true });
      if (streetview.open) map.invalidate();
    };
  }

  $('primary-roads').onclick = () => {
    state.primaryOnly = !state.primaryOnly;
    applyState({ fitDistrict: false, preserveScroll: true });
  };

  $('priority').onclick = () => {
    state.priority = !state.priority;
    $('priority').setAttribute('aria-pressed', String(state.priority));
    updateMoreDot();
    map.filter(
      state.district,
      state.priority,
      new Set(state.filtered.gapBuildings.map(b => b.id)),
      state.timeMode,
      state.primaryOnly
    );
    if (state.priority && !streetview.open) {
      setInspectorOpen(true);
      inspector.show('gaps', true);
    }
  };

  input.onfocus = input.oninput = suggest;
  $('search-box').onkeydown = e => {
    if (e.isComposing || results.hidden) return;
    if (e.key === 'Escape') { input.focus(); results.hidden = true; }
    if (e.key === 'Enter' && e.target === input) results.querySelector('button')?.click();
    if (e.key === 'Enter' && e.target !== input) {
      e.target.click();
      return;
    }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      const item = e.key === 'ArrowDown'
        ? (e.target === input ? results.querySelector('button') : e.target.nextElementSibling)
        : e.target.previousElementSibling;
      (item?.tagName === 'BUTTON' ? item : input).focus();
    }
  };

  const dismiss = e => {
    if (!$('search-box').contains(e.target)) results.hidden = true;
    if (!$('more-menu').contains(e.target)) setMoreOpen(false);
  };
  document.addEventListener('pointerdown', dismiss);
  document.addEventListener('focusin', dismiss);
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && !morePanel.hidden) {
      e.preventDefault();
      setMoreOpen(false);
      moreToggle.focus();
    }
  });

  $('district').onchange = e => setDistrict(e.target.value);
  $('plus').onclick = () => map.zoom(1.45);
  $('minus').onclick = () => map.zoom(1 / 1.45);
  $('reset').onclick = () => setDistrict('');
  // Start with legend collapsed so the full-screen map feels crisp and uncluttered.
  $('legend').open = false;

  function openRoute(route, t, play) {
    if (!routeMatchesTime(route, state.timeMode)) {
      state.timeMode = 'all';
    }
    if (state.district && !route.districts.includes(state.district)) {
      state.district = $('district').value = '';
    }
    if (streetview.open) {
      state.feature = state.hitInfo = null;
      if (map.timeMode !== state.timeMode || map.district !== state.district) applyState();
      streetview.openRoute(route, t, play);
      return;
    }
    const changed = state.route !== route;
    pause();
    if (changed) {
      state.route = route;
      state.feature = null;
      state.hitInfo = null;
      map.select(null);
      $('timeline').hidden = false;
      $('now').textContent = route.title;
      scrub.max = route.duration_sec;
      applyState({ fitDistrict: false, preserveScroll: false });
      updateTimelineBand(route);
      map.showRoute(route);
      local.select(route.video_id, t);
    }
    seek(t);
    setInspectorOpen(true);
    if (changed || inspector.tab !== 'routes') inspector.show('routes');
    else inspector.expand(true);
    if (play) start();
  }

  function closeRoute(refreshInspector = true) {
    pause();
    state.route = state.segment = null;
    local.select(null);
    map.showRoute(null);
    $('timeline').hidden = true;
    if (refreshInspector && inspector.tab === 'routes') inspector.show('routes', false);
  }

  function seek(t, syncVideo = true) {
    const route = state.route;
    if (!route) return;
    state.t = Math.min(route.duration_sec, Math.max(0, t));
    const seg = route.segments.find(
      s => state.t >= s.t_start && (state.t < s.t_end || (state.t === route.duration_sec && s.t_end === state.t))
    );
    state.segment = seg;
    scrub.value = state.t;
    $('clock').textContent = `${clock(state.t)} / ${clock(route.duration_sec)}`;
    map.setCursor(positionAt(seg, state.t));
    inspector.sync(seg);
    local.sync(state.t, syncVideo);
  }

  function pauseAnimation() {
    cancelAnimationFrame(animation);
    animation = 0;
    $('play').textContent = local.player && !local.player.paused ? '暂停' : '播放';
  }

  function pause() {
    local.cancelPendingPlay();
    local.player?.pause();
    pauseAnimation();
  }

  function tick(now) {
    const next = state.t + Math.max(0, now - lastFrame) * Number($('speed').value) / 1000;
    lastFrame = now;
    const syncVideo = now - lastMediaSeek >= 250 || next >= state.route.duration_sec;
    if (syncVideo) lastMediaSeek = now;
    seek(next, syncVideo);
    if (state.t === state.route.duration_sec) pause();
    else animation = requestAnimationFrame(tick);
  }

  function start() {
    if (state.t >= state.route.duration_sec) seek(0);
    if (local.play(state.t, Number($('speed').value), startAnimation)) return;
    startAnimation();
  }

  function startAnimation() {
    lastFrame = performance.now();
    $('play').textContent = '暂停';
    animation = requestAnimationFrame(tick);
  }

  $('play').onclick = () => animation || (local.player && !local.player.paused) ? pause() : start();
  $('speed').onchange = e => local.setRate(Number(e.target.value));
  $('previous').onclick = () => {
    if (!state.route) return;
    const starts = state.route.segments.map(s => s.t_start);
    seek(starts.filter(t => t < (state.segment?.t_start ?? state.t)).at(-1) ?? 0);
  };
  $('next').onclick = () => {
    if (!state.route) return;
    seek(state.route.segments.find(s => s.t_start > state.t)?.t_start ?? state.route.duration_sec);
  };
  $('close-route').onclick = () => closeRoute(true);
  $('now').onclick = () => inspector.show('routes');
  scrub.oninput = () => {
    if (inspector.tab !== 'routes') inspector.show('routes');
    seek(Number(scrub.value));
  };
  window.addEventListener('pagehide', pause);

  setDistrict('');
  setInspectorOpen(false);
  $('map-message').hidden = true;
  local.init();
  compare.init();
}

async function readJSON(response) {
  if (!response.ok) throw new Error();
  return response.json();
}

Promise.all([
  fetch('./data/campus_map.min.json').then(readJSON),
  fetch('./data/routes.bundle.json').then(readJSON),
]).then(([map, routes]) => createApp(map, routes)).catch(() => {
  $('stats').textContent = '数据暂不可用';
  $('map-message').textContent = '无法载入底图或路线。请使用 build.py 构建并启动本地预览，再刷新页面。';
  $('map-message').hidden = false;
});
