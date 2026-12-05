/*
 * Home stage: a 24 h dispatch dial drawn from a real, AC-validated platform run.
 *
 * Every mark inside the dial is data from `home-evidence.json` (or the current
 * result when it carries complete, AC-validated traces). The wind streamlines
 * behind it (wind-field.js) are decoration only and never encode values.
 */
import { escapeHtml, finiteNumber, formatNumber } from './state.js';
import { proofFromCurrent, validHomeProof } from './home-experience.js';
import { isResearchMotionEnabled } from './ambient.js';
import { mountWindField } from './wind-field.js';

const TAU = Math.PI * 2;
const VIEW = 500;
export const RING = {
  center: 138,
  grid: { r0: 150, r1: 204, vLow: 0.93, vHigh: 1.07 },
  dispatch: { r0: 214, ext: 76 },
  forecast: { r0: 296, ext: 126 },
  labels: 437, rolling: 447, tickIn: 455, tickHour: 452, tickOut: 474, bezel: 488,
};

// Chapter boundaries along the pinned stage (fractions of its scroll range).
export const SEGMENTS = [0, 0.14, 0.355, 0.57, 0.785, 1];

export const CHAPTERS = [
  {
    key: 'forecast', step: '01', name: '风光荷预测', route: '#/multiscale',
    title: ['先看清明天的', '风、光与负荷'],
    copy: 'PyTorch LSTM 默认学习最近 60 个完整历史日，给出下一日逐时的风光出力与负荷边界，并附回测误差。',
    legend: [['load', '负荷'], ['renew', '可用风光']],
  },
  {
    key: 'dispatch', step: '02', name: '日前调度', route: '#/optimizer',
    title: ['把能消纳的电', '排进每一台电解槽'],
    copy: 'NSGA-II 在配电网约束、设备功率档位和储氢库存边界内，逐时分配 ALK 与 PEM 的制氢功率。',
    legend: [['alk', 'ALK 电解槽'], ['pem', 'PEM 电解槽']],
  },
  {
    key: 'rolling', step: '03', name: '日内滚动', route: '#/multiscale',
    title: ['每 15 分钟', '按最新观测改写计划'],
    copy: '日内以 15 min 为步长、2 h 为预测窗向前滚动；没有安全动作时停止执行并报告原因。',
    legend: [['window', '2 h 预测窗'], ['tick', '15 min 步长']],
  },
  {
    key: 'grid', step: '04', name: '独立 AC 校核', route: '#/results',
    title: ['每个小时的电压', '都落在边界之内'],
    copy: '日前方案经独立 AC 潮流逐时校核节点电压与线路负载。内圈是非平衡节点的电压范围，红色虚线是限值。',
    legend: [['band', '节点电压范围'], ['limit', '0.95 / 1.05 p.u. 限值']],
  },
];

const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
const angle = (hour) => (hour / 24) * TAU - Math.PI / 2;
const xy = (r, a) => `${(r * Math.cos(a)).toFixed(2)} ${(r * Math.sin(a)).toFixed(2)}`;
const fmtHour = (h) => `${String(Math.floor(h) % 24).padStart(2, '0')}:00`;

function wedge(r0, r1, a0, a1) {
  if (r1 - r0 < 0.4) return '';
  const large = a1 - a0 > Math.PI ? 1 : 0;
  return `M${xy(r0, a0)}L${xy(r1, a0)}A${r1.toFixed(2)} ${r1.toFixed(2)} 0 ${large} 1 ${xy(r1, a1)}L${xy(r0, a1)}A${r0.toFixed(2)} ${r0.toFixed(2)} 0 ${large} 0 ${xy(r0, a0)}Z`;
}

function closedCurve(points) {
  const n = points.length;
  if (n < 3) return '';
  const f = (p) => `${p[0].toFixed(2)} ${p[1].toFixed(2)}`;
  let d = `M${f(points[0])}`;
  for (let i = 0; i < n; i++) {
    const p0 = points[(i - 1 + n) % n], p1 = points[i], p2 = points[(i + 1) % n], p3 = points[(i + 2) % n];
    const c1 = [p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6];
    const c2 = [p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6];
    d += `C${f(c1)} ${f(c2)} ${f(p2)}`;
  }
  return `${d}Z`;
}

const radial = (values, mapRadius) => values.map((value, i) => {
  const a = angle(i + 0.5), r = mapRadius(value);
  return [r * Math.cos(a), r * Math.sin(a)];
});

/** Normalise a validated proof into the series the dial draws. Never fills gaps. */
export function dialData(proof) {
  if (!validHomeProof(proof)) return null;
  const s = proof.series, g = proof.electrolyzer_groups;
  const n = proof.labels.length;
  if (n !== 24) return null;
  const num = (list) => list.map((v) => finiteNumber(v));
  const data = {
    labels: proof.labels.slice(),
    load: num(s.load_kw), renew: num(s.renewable_available_kw),
    alk: num(g.ALK), pem: num(g.PEM),
    vmin: num(s.ac_voltage_min_non_slack_pu), vmax: num(s.ac_voltage_max_non_slack_pu),
    limits: {
      low: finiteNumber(proof.model_limits?.v_min_pu) ?? null,
      high: finiteNumber(proof.model_limits?.v_max_pu) ?? null,
    },
    metrics: proof.metrics || {},
    provenance: proof.provenance || {},
  };
  if ([data.load, data.renew, data.alk, data.pem, data.vmin, data.vmax].some((list) => list.some((v) => v === null))) return null;
  data.current = data.provenance.kind === 'current_result';
  return data;
}

export function chapterFigures(data) {
  if (!data) return {};
  const m = data.metrics;
  return {
    forecast: [['负荷峰值', Math.max(...data.load), 'kW', 0], ['风光峰值', Math.max(...data.renew), 'kW', 0]],
    dispatch: [['当日产氢', m.hydrogen_production_kg, 'kg', 1], ['运行成本', m.dispatch_cost_yuan ?? m.objective_yuan, '元', 0]],
    rolling: [['滚动步长', 15, 'min', 0], ['预测窗', 2, 'h', 0]],
    grid: [['最低节点电压', m.ac_voltage_min_pu, 'p.u.', 4], ['最大线路负载', m.ac_max_line_loading_pct, '%', 1]],
  };
}

/** Text for one replay hour — shared by the visible readout and the slider's aria-valuetext. */
export function hourReading(data, hour, focus = 'all') {
  if (!data) return { time: '—', rows: [] };
  const h = clamp(Math.floor(hour), 0, 23);
  const kw = (v) => [formatNumber(v, 0), 'kW'];
  const rows = {
    load: ['负荷', ...kw(data.load[h])],
    renew: ['可用风光', ...kw(data.renew[h])],
    alk: ['ALK', ...kw(data.alk[h])],
    pem: ['PEM', ...kw(data.pem[h])],
    h2: ['制氢功率', ...kw(data.alk[h] + data.pem[h])],
    volt: ['节点电压', `${formatNumber(data.vmin[h], 3)}–${formatNumber(data.vmax[h], 3)}`, 'p.u.'],
    window: ['预测窗', `${fmtHour(h)}–${fmtHour(h + 2)}`, ''],
  };
  const pick = {
    all: ['load', 'renew', 'h2', 'volt'], forecast: ['load', 'renew'], dispatch: ['alk', 'pem'],
    rolling: ['window', 'h2'], grid: ['volt', 'load'],
  }[focus] || ['load', 'renew', 'h2', 'volt'];
  return { time: fmtHour(h), rows: pick.map((key) => rows[key]) };
}

function bezel(compact) {
  const ticks = Array.from({ length: 96 }, (_, i) => {
    const a = angle(i / 4), hourTick = i % 4 === 0;
    const r0 = hourTick ? RING.tickHour : RING.tickIn + (compact ? 6 : 8);
    return `<path class="gx-tick${hourTick ? ' is-hour' : ''}" style="--i:${i}" d="M${xy(r0, a)}L${xy(RING.tickOut, a)}"/>`;
  }).join('');
  const step = compact ? 6 : 3;
  const labels = compact ? '' : Array.from({ length: 24 / step }, (_, k) => {
    const h = k * step, a = angle(h);
    return `<text x="${(RING.labels * Math.cos(a)).toFixed(1)}" y="${(RING.labels * Math.sin(a)).toFixed(1)}">${String(h).padStart(2, '0')}</text>`;
  }).join('');
  return `<g class="gx-bezel"><circle class="gx-hairline gx-gold" r="${RING.bezel}"/><circle class="gx-hairline" r="${RING.center}"/>${ticks}<g class="gx-hour-labels">${labels}</g></g>`;
}

/** Pure SVG for the dial. `data` may be null (bezel only while the run loads). */
export function dialSvg(data, { compact = false, focus = 'all', hour = 0, idPrefix = 'gx' } = {}) {
  const face = `<defs><radialGradient id="${idPrefix}-face"><stop class="gx-face-a" offset="0"/><stop class="gx-face-b" offset=".72"/><stop class="gx-face-c" offset="1"/></radialGradient></defs><circle class="gx-face" r="${RING.bezel}" fill="url(#${idPrefix}-face)"/>`;
  let rings = '';
  if (data) {
    const fc = RING.forecast, dp = RING.dispatch, gr = RING.grid;
    const fScale = Math.max(...data.load, ...data.renew) * 1.04 || 1;
    const fr = (v) => fc.r0 + fc.ext * clamp(v / fScale, 0, 1);
    const renew = data.renew.map((v, i) => `<path d="${wedge(fc.r0, fr(v), angle(i + 0.16), angle(i + 0.84))}"/>`).join('');
    const loadCurve = closedCurve(radial(data.load, fr));
    const baseCircle = `M${fc.r0} 0A${fc.r0} ${fc.r0} 0 1 0 -${fc.r0} 0A${fc.r0} ${fc.r0} 0 1 0 ${fc.r0} 0Z`;
    const forecast = `<g class="gx-ring gx-ring-forecast"><path class="gx-load-area" fill-rule="evenodd" d="${loadCurve}${baseCircle}"/><circle class="gx-hairline" r="${fc.r0}"/><g class="gx-renew">${renew}</g><path class="gx-load" d="${loadCurve}"/></g>`;

    const dScale = Math.max(...data.alk.map((v, i) => v + data.pem[i])) * 1.06 || 1;
    const dr = (v) => dp.ext * clamp(v / dScale, 0, 1);
    const alk = [], pem = [];
    data.alk.forEach((v, i) => {
      const a0 = angle(i + 0.24), a1 = angle(i + 0.76), mid = dp.r0 + dr(v);
      alk.push(`<path d="${wedge(dp.r0, mid, a0, a1)}"/>`);
      pem.push(`<path d="${wedge(mid, mid + dr(data.pem[i]), a0, a1)}"/>`);
    });
    const dispatch = `<g class="gx-ring gx-ring-dispatch"><circle class="gx-hairline" r="${dp.r0}"/><g class="gx-alk">${alk.join('')}</g><g class="gx-pem">${pem.join('')}</g></g>`;

    const vr = (v) => gr.r0 + (gr.r1 - gr.r0) * clamp((v - gr.vLow) / (gr.vHigh - gr.vLow), 0, 1);
    const band = `${closedCurve(radial(data.vmax, vr))}${closedCurve(radial(data.vmin, vr))}`;
    const limits = [data.limits.low, data.limits.high].filter((v) => v !== null)
      .map((v) => `<circle class="gx-limit" r="${vr(v).toFixed(2)}"/>`).join('');
    const grid = `<g class="gx-ring gx-ring-grid"><circle class="gx-hairline gx-nominal" r="${vr(1).toFixed(2)}"/><path class="gx-band" fill-rule="evenodd" d="${band}"/>${limits}</g>`;

    rings = `${forecast}${dispatch}${grid}`;
  }
  const rotation = (hour / 24) * 360;
  const a0 = angle(hour), a1 = angle(hour + 2);
  const live = `<g class="gx-ring gx-ring-rolling"><path class="gx-window" d="M${xy(RING.rolling, a0)}A${RING.rolling} ${RING.rolling} 0 0 1 ${xy(RING.rolling, a1)}"/></g>
    <path class="gx-hover-sector" d=""/>
    <g class="gx-hand" transform="rotate(${rotation.toFixed(2)})"><path class="gx-hand-glow" d="M0 -${RING.center + 6}L0 -${RING.bezel - 8}"/><path class="gx-hand-line" d="M0 -${RING.center + 6}L0 -${RING.bezel - 8}"/><circle class="gx-hand-cap" cy="-${RING.center + 6}" r="4"/><circle class="gx-hand-tip" cy="-${RING.bezel}" r="5.5"/></g>`;
  return `<svg class="gx-dial-svg" viewBox="-${VIEW} -${VIEW} ${VIEW * 2} ${VIEW * 2}" data-focus="${focus}" aria-hidden="true" focusable="false">${face}${bezel(compact)}${rings}${live}</svg>`;
}

function figureList(figures = []) {
  return `<dl class="gx-figures">${figures.map(([label, value, unit, digits]) => `<div><dt>${escapeHtml(label)}</dt><dd>${formatNumber(value, digits)}<small>${escapeHtml(unit)}</small></dd></div>`).join('')}</dl>`;
}

function legendList(items) {
  return `<ul class="gx-legend">${items.map(([key, label]) => `<li data-key="${key}"><i aria-hidden="true"></i>${escapeHtml(label)}</li>`).join('')}</ul>`;
}

/**
 * Markup for the pinned stage. `hero` carries the existing home copy and the
 * route-aware call to action computed by overview.js.
 */
export function homeOrbit({ titleLines, lede, primary, secondary, specs = [] }) {
  const title = titleLines.map((line, i) => `<span class="gx-line" style="--l:${i}"><span>${escapeHtml(line)}</span></span>`).join('');
  const specList = specs.map(([label, value, unit, digits]) => `<div><dt>${escapeHtml(label)}</dt><dd>${formatNumber(value, digits)}<small>${escapeHtml(unit)}</small></dd></div>`).join('');
  const chapters = CHAPTERS.map((c, i) => `
      <article class="gx-chapter" data-chapter="${c.key}" data-index="${i + 1}" aria-labelledby="gx-chapter-${c.key}">
        <p class="gx-step"><span>${c.step}</span>${escapeHtml(c.name)}</p>
        <h3 id="gx-chapter-${c.key}" class="gx-chapter-title">${c.title.map((line) => `<span>${escapeHtml(line)}</span>`).join('')}</h3>
        <p class="gx-chapter-copy">${escapeHtml(c.copy)}</p>
        ${legendList(c.legend)}
        <div class="gx-chapter-figures" data-figures="${c.key}"></div>
        <div class="gx-chapter-dial" data-mini-dial="${c.key}" aria-hidden="true"></div>
        <a class="gx-chapter-link" href="${c.route}">打开${escapeHtml(c.name)}</a>
      </article>`).join('');
  const steps = CHAPTERS.map((c, i) => `<li><button type="button" data-goto="${i + 1}"><span>${c.step}</span>${escapeHtml(c.name)}</button></li>`).join('');
  return `
  <section class="gx-orbit" aria-label="平台总览与一日调度流程" data-chapter-index="0" data-ready>
    <div class="gx-stage">
      <canvas class="gx-wind" data-decorative="true" aria-hidden="true"></canvas>
      <div class="gx-photo" data-decorative="true" aria-hidden="true"></div>
      <div class="gx-stage-grid">
        <div class="gx-copy">
          <div class="gx-hero-copy is-active" data-panel="0">
            <h2 class="gx-title">${title}</h2>
            <p class="gx-lede">${escapeHtml(lede)}</p>
            <div class="gx-actions"><a class="gx-cta gx-cta-primary" href="${primary.href}">${escapeHtml(primary.label)}</a><a class="gx-cta gx-cta-quiet" href="${secondary.href}">${escapeHtml(secondary.label)}</a></div>
            <dl class="gx-specs">${specList}</dl>
          </div>
          <div class="gx-chapters">${chapters}</div>
        </div>
        <div class="gx-instrument">
          <div class="gx-dial" role="slider" tabindex="0" aria-label="24 小时调度回放，左右方向键逐时查看" aria-valuemin="0" aria-valuemax="23" aria-valuenow="0" aria-valuetext="正在读取运行样例">
            <div class="gx-dial-tilt">${dialSvg(null)}
              <div class="gx-readout" aria-hidden="true"><span class="gx-readout-time">24 h</span><dl class="gx-readout-rows"><div><dt>正在读取运行样例</dt><dd></dd></div></dl></div>
            </div>
          </div>
          <p class="gx-dial-caption"><span class="gx-source-label">平台归档仿真 · 非现场实测</span><span class="gx-hint" aria-hidden="true">悬停表盘逐时查看</span><button type="button" class="gx-source-jump">数据来源</button></p>
        </div>
      </div>
      <nav class="gx-steps" aria-label="一日调度流程"><ol>${steps}</ol></nav>
      <p class="gx-scroll-cue" aria-hidden="true"><i></i>向下滚动，逐时查看一天的调度</p>
    </div>
  </section>
  <section class="gx-provenance" aria-labelledby="gx-provenance-title">
    <div class="gx-provenance-copy">
      <h2 id="gx-provenance-title">表盘数据来源</h2>
      <p class="gx-provenance-text">正在读取运行样例…</p>
    </div>
    <details class="gx-provenance-table"><summary>查看逐时数据</summary><div class="gx-table-scroll"></div></details>
  </section>`;
}

function provenanceText(data) {
  if (!data) return '运行样例暂不可用，表盘只显示时间刻度。可在运行档案中查看完整结果。';
  const p = data.provenance;
  const source = data.current ? '表盘数据来自当前运行结果，已通过独立 AC 校核。' : '表盘数据来自平台一次归档仿真，已通过独立 AC 校核。';
  return `${source}它用于说明调度流程，不代表当前场景的实时运行，也不是现场实测。记录 ${escapeHtml(p.run_id || '未提供')} · ${escapeHtml(p.model_version || '未注明版本')}。`;
}

function dataTable(data) {
  const head = ['时刻', '负荷 kW', '可用风光 kW', 'ALK kW', 'PEM kW', '最低电压 p.u.', '最高电压 p.u.'];
  const rows = data.labels.map((label, i) => `<tr><th scope="row">${escapeHtml(label)}</th><td>${formatNumber(data.load[i], 0)}</td><td>${formatNumber(data.renew[i], 0)}</td><td>${formatNumber(data.alk[i], 0)}</td><td>${formatNumber(data.pem[i], 0)}</td><td>${formatNumber(data.vmin[i], 4)}</td><td>${formatNumber(data.vmax[i], 4)}</td></tr>`).join('');
  return `<table><caption>24 h 回放数据（不含平衡节点）</caption><thead><tr>${head.map((h) => `<th scope="col">${h}</th>`).join('')}</tr></thead><tbody>${rows}</tbody></table>`;
}

let evidencePromise = null;
function loadEvidence(signal) {
  if (!evidencePromise) {
    evidencePromise = fetch('/static/data/home-evidence.json').then((r) => {
      if (!r.ok) throw new Error('sample unavailable');
      return r.json();
    }).catch((error) => { evidencePromise = null; throw error; });
  }
  return new Promise((resolve, reject) => {
    signal?.addEventListener('abort', () => reject(new DOMException('aborted', 'AbortError')), { once: true });
    evidencePromise.then(resolve, reject);
  });
}

/** Map stage progress (0–1) to chapter index (0 = hero) and replay hour (null in the hero). */
export function stageState(progress) {
  const p = clamp(progress, 0, 1);
  let index = 0;
  for (let i = 1; i < SEGMENTS.length - 1; i++) if (p >= SEGMENTS[i]) index = i;
  const hour = p < SEGMENTS[1] ? null : clamp(((p - SEGMENTS[1]) / (1 - SEGMENTS[1])) * 24, 0, 23.999);
  return { index, hour };
}

const mounted = new WeakMap();
// Entrance state survives re-renders: the overview renders once before the default
// scenario arrives and again right after, so the entrance waits for that second pass.
let introPhase = 'idle', introArmedAt = 0;

export function disposeHomeOrbit(root) {
  mounted.get(root)?.destroy();
  mounted.delete(root);
}

export function mountHomeOrbit(root, state = {}) {
  disposeHomeOrbit(root);
  const section = root.querySelector('.gx-orbit');
  if (!section) return;
  // Arm the entrance before anything forces a style/layout pass, so armed values
  // apply instantly instead of being transitioned to.
  const shouldPlay = introPhase !== 'done' && isResearchMotionEnabled();
  if (shouldPlay) {
    if (introPhase === 'idle') { introPhase = 'armed'; introArmedAt = performance.now(); }
    section.classList.add('gx-armed');
  } else section.classList.add('gx-settled');
  let introStarted = false, settleTimer = 0;
  const stage = section.querySelector('.gx-stage');
  const dial = section.querySelector('.gx-dial');
  const tilt = section.querySelector('.gx-dial-tilt');
  const readTime = section.querySelector('.gx-readout-time');
  const readRows = section.querySelector('.gx-readout-rows');
  const canvas = section.querySelector('.gx-wind');
  const provenance = root.querySelector('.gx-provenance');
  const doc = document.documentElement;
  const flowQuery = window.matchMedia?.('(max-width: 899px)');
  const finePointer = window.matchMedia?.('(hover: hover) and (pointer: fine)');
  const controller = new AbortController();
  const { signal } = controller;
  const on = (target, type, fn, options = {}) => target?.addEventListener(type, fn, { ...options, signal });

  let data = null, svg = dial.querySelector('svg');
  let hand, windowArc, hoverSector;
  let chapterIndex = -1, scrollHour = null, hoverHour = null, keyHour = null, shownHour = -1, shownFocus = '';
  let handAngle = 0, handTarget = 0, frame = 0, introFrame = 0, disposed = false, visible = true;
  let tiltX = 0, tiltY = 0, tiltTx = 0, tiltTy = 0, tiltFrame = 0;
  let wind = null;

  const flowMode = () => Boolean(flowQuery?.matches);
  const motion = () => isResearchMotionEnabled();

  function bindSvg() {
    svg = dial.querySelector('svg');
    hand = svg.querySelector('.gx-hand');
    windowArc = svg.querySelector('.gx-window');
    hoverSector = svg.querySelector('.gx-hover-sector');
  }
  bindSvg();

  const focusFor = (index) => (index === 0 ? 'all' : CHAPTERS[index - 1].key);
  const activeHour = () => hoverHour ?? keyHour ?? scrollHour;

  function setHand(hour) {
    const a0 = angle(hour), a1 = angle(hour + 2);
    hand?.setAttribute('transform', `rotate(${((hour / 24) * 360).toFixed(2)})`);
    windowArc?.setAttribute('d', `M${xy(RING.rolling, a0)}A${RING.rolling} ${RING.rolling} 0 0 1 ${xy(RING.rolling, a1)}`);
  }

  // Critically damped, time-based easing: same feel at 30 or 144 Hz.
  let handTime = 0;
  function animateHand(now) {
    frame = 0;
    if (disposed) return;
    const dt = handTime ? Math.min(64, now - handTime) : 16;
    handTime = now;
    const diff = handTarget - handAngle;
    handAngle = Math.abs(diff) < 0.002 || !motion() ? handTarget : handAngle + diff * (1 - Math.exp(-dt / 110));
    setHand(handAngle);
    if (handAngle !== handTarget) frame = requestAnimationFrame(animateHand);
    else handTime = 0;
  }

  // Shortest way round the dial (23:30 → 00:30 is one hour, not twenty-three).
  function pointHand(hour, shortest = true) {
    let target = hour;
    if (shortest) {
      while (target - handAngle > 12) target -= 24;
      while (target - handAngle < -12) target += 24;
    }
    handTarget = target;
    if (!frame) frame = requestAnimationFrame(animateHand);
  }

  function updateReadout() {
    const focus = focusFor(Math.max(0, chapterIndex));
    const hour = activeHour();
    const key = hour === null ? -1 : Math.floor(hour);
    svg?.setAttribute('data-focus', focus);
    if (hoverSector) {
      hoverSector.setAttribute('d', hour === null ? '' : wedge(RING.center + 2, RING.bezel - 14, angle(key), angle(key + 1)));
      hoverSector.classList.toggle('is-pointer', hoverHour !== null || keyHour !== null);
    }
    if (key === shownHour && focus === shownFocus) return;
    shownHour = key; shownFocus = focus;
    if (!data) return;
    if (hour === null) {
      const m = data.metrics;
      readTime.textContent = '24 h';
      readRows.innerHTML = `<div><dt>当日产氢</dt><dd>${formatNumber(m.hydrogen_production_kg, 1)} <small>kg</small></dd></div><div><dt>最低节点电压</dt><dd>${formatNumber(m.ac_voltage_min_pu, 4)} <small>p.u.</small></dd></div>`;
      dial.setAttribute('aria-valuenow', '0');
      dial.setAttribute('aria-valuetext', `24 小时回放，当日产氢 ${formatNumber(m.hydrogen_production_kg, 1)} kg，最低节点电压 ${formatNumber(m.ac_voltage_min_pu, 4)} p.u.`);
      return;
    }
    const reading = hourReading(data, hour, hoverHour !== null || keyHour !== null ? (focus === 'all' ? 'all' : focus) : focus);
    readTime.textContent = reading.time;
    readRows.innerHTML = reading.rows.map(([label, value, unit]) => `<div><dt>${escapeHtml(label)}</dt><dd>${escapeHtml(value)} <small>${escapeHtml(unit)}</small></dd></div>`).join('');
    dial.setAttribute('aria-valuenow', String(key));
    const full = hourReading(data, hour, 'all');
    dial.setAttribute('aria-valuetext', `${full.time}，${full.rows.map(([l, v, u]) => `${l} ${v} ${u}`.trim()).join('，')}`);
  }

  function setChapter(index) {
    if (index === chapterIndex) return;
    chapterIndex = index;
    section.dataset.chapterIndex = String(index);
    section.querySelectorAll('[data-goto]').forEach((button) => {
      const active = Number(button.dataset.goto) === index;
      button.toggleAttribute('aria-current', active);
      if (active) button.setAttribute('aria-current', 'step');
    });
    section.querySelectorAll('.gx-chapter').forEach((el) => el.classList.toggle('is-active', Number(el.dataset.index) === index));
    section.querySelector('.gx-hero-copy')?.classList.toggle('is-active', index === 0);
  }

  function stageMetrics() {
    const rect = section.getBoundingClientRect();
    const range = Math.max(1, rect.height - window.innerHeight);
    return { rect, range, top: rect.top + window.scrollY };
  }

  function onScroll() {
    if (disposed) return;
    const { rect, range } = stageMetrics();
    document.body.dataset.gxHeader = rect.top < 60 && rect.bottom > 68 ? 'stage' : 'page';
    if (flowMode()) { setChapter(0); return; }
    const { index, hour } = stageState(-rect.top / range);
    section.style.setProperty('--gx-progress', clamp(-rect.top / range, 0, 1).toFixed(4));
    keyHour = null;
    setChapter(index);
    scrollHour = hour;
    wind?.setHour(hour ?? 4.9);
    if (hoverHour === null) pointHand(hour ?? 0);
    updateReadout();
  }

  function hourFromPointer(event) {
    const rect = svg.getBoundingClientRect();
    const dx = event.clientX - (rect.left + rect.width / 2), dy = event.clientY - (rect.top + rect.height / 2);
    const r = Math.hypot(dx, dy) / (rect.width / 2) * VIEW;
    if (r < RING.center * 0.6 || r > RING.bezel + 10) return null;
    let a = Math.atan2(dy, dx) + Math.PI / 2;
    if (a < 0) a += TAU;
    return clamp(Math.floor((a / TAU) * 24), 0, 23) + 0.5;
  }

  function tiltLoop() {
    tiltFrame = 0;
    tiltX += (tiltTx - tiltX) * 0.12; tiltY += (tiltTy - tiltY) * 0.12;
    tilt.style.transform = `rotateX(${tiltX.toFixed(3)}deg) rotateY(${tiltY.toFixed(3)}deg)`;
    if (Math.abs(tiltTx - tiltX) > 0.01 || Math.abs(tiltTy - tiltY) > 0.01) tiltFrame = requestAnimationFrame(tiltLoop);
  }

  on(dial, 'pointermove', (event) => {
    if (!data || event.pointerType === 'touch') return;
    const hour = hourFromPointer(event);
    hoverHour = hour;
    if (hour !== null) pointHand(hour);
    else pointHand(keyHour ?? scrollHour ?? 0);
    updateReadout();
  });
  on(dial, 'pointerdown', (event) => {
    // Touch: a tap pins the hour (there is no hover); tapping the centre clears it.
    if (!data || event.pointerType !== 'touch') return;
    const hour = hourFromPointer(event);
    keyHour = hour;
    pointHand(hour === null ? scrollHour ?? 0 : hour);
    updateReadout();
  });
  on(dial, 'pointerleave', (event) => {
    if (event.pointerType === 'touch') return;
    hoverHour = null;
    pointHand(keyHour ?? scrollHour ?? 0);
    updateReadout();
  });
  on(stage, 'pointermove', (event) => {
    if (!finePointer?.matches) return;
    const rect = stage.getBoundingClientRect();
    wind?.setPointer(event.clientX - rect.left, event.clientY - rect.top, motion());
    if (!motion()) return;
    const d = tilt.getBoundingClientRect();
    const nx = clamp((event.clientX - (d.left + d.width / 2)) / (d.width / 2), -1.4, 1.4);
    const ny = clamp((event.clientY - (d.top + d.height / 2)) / (d.height / 2), -1.4, 1.4);
    tiltTx = -ny * 4.5; tiltTy = nx * 6;
    if (!tiltFrame) tiltFrame = requestAnimationFrame(tiltLoop);
  }, { passive: true });
  on(stage, 'pointerleave', () => {
    wind?.setPointer(0, 0, false);
    tiltTx = 0; tiltTy = 0;
    if (!tiltFrame) tiltFrame = requestAnimationFrame(tiltLoop);
  });
  on(dial, 'keydown', (event) => {
    if (!data) return;
    const current = Math.floor(activeHour() ?? 0);
    const next = { ArrowRight: current + 1, ArrowUp: current + 1, ArrowLeft: current - 1, ArrowDown: current - 1, Home: 0, End: 23, PageUp: current + 3, PageDown: current - 3 }[event.key];
    if (next === undefined) { if (event.key === 'Escape') { keyHour = null; pointHand(scrollHour ?? 0); updateReadout(); } return; }
    event.preventDefault();
    keyHour = ((next % 24) + 24) % 24 + 0.5;
    pointHand(keyHour);
    updateReadout();
  });
  on(dial, 'blur', () => { if (keyHour !== null) { keyHour = null; pointHand(scrollHour ?? 0); updateReadout(); } });

  section.querySelectorAll('[data-goto]').forEach((button) => on(button, 'click', () => {
    const index = Number(button.dataset.goto);
    const { top, range } = stageMetrics();
    const target = top + range * (SEGMENTS[index] + (SEGMENTS[index + 1] - SEGMENTS[index]) * 0.3);
    window.scrollTo({ top: target, behavior: motion() ? 'smooth' : 'instant' });
  }));
  on(section.querySelector('.gx-source-jump'), 'click', () => {
    provenance?.scrollIntoView({ behavior: motion() ? 'smooth' : 'instant', block: 'start' });
    provenance?.querySelector('summary')?.focus({ preventScroll: true });
  });

  let scrollQueued = 0;
  const queueScroll = () => { if (!scrollQueued) scrollQueued = requestAnimationFrame(() => { scrollQueued = 0; onScroll(); }); };
  on(window, 'scroll', queueScroll, { passive: true });
  on(window, 'resize', () => { syncLayout(); queueScroll(); }, { passive: true });
  flowQuery?.addEventListener?.('change', () => { syncLayout(); queueScroll(); }, { signal });

  // Full-bleed stage: span the visible width (no scrollbar overflow), start under
  // the fixed header, and let the closing band meet the bottom of the page.
  function syncLayout() {
    doc.style.setProperty('--gx-vw', `${doc.clientWidth}px`);
    const current = parseFloat(section.style.marginTop) || 0;
    const natural = section.getBoundingClientRect().top + window.scrollY - current;
    section.style.marginTop = `${-Math.max(0, natural)}px`;
    const closing = root.querySelector('.gx-closing');
    if (closing) closing.style.marginBottom = `-${parseFloat(getComputedStyle(root).paddingBottom) || 0}px`;
  }
  syncLayout();

  // Decorative wind field: motion-gated, paused off-screen, frozen in static mode.
  function syncMotion() {
    if (!wind) return;
    if (document.hidden) wind.setEnabled(false);
    else if (!motion()) wind.freeze();
    else wind.setEnabled(visible);
  }
  if (canvas) {
    wind = mountWindField(canvas, {
      theme: doc.dataset.theme === 'dark' ? 'dark' : 'light',
      getObstacle() {
        const s = canvas.getBoundingClientRect(), d = svg.getBoundingClientRect();
        return { x: d.left - s.left + d.width / 2, y: d.top - s.top + d.height / 2, r: (d.width / 2) * (RING.bezel / VIEW) };
      },
    });
    section.dataset.wind = wind ? 'webgl' : 'fallback';
  }
  const visibility = typeof IntersectionObserver === 'function' ? new IntersectionObserver((entries) => {
    for (const entry of entries) visible = entry.isIntersecting;
    syncMotion();
  }, { threshold: 0 }) : null;
  visibility?.observe(stage);
  const policy = new MutationObserver(syncMotion);
  policy.observe(doc, { attributes: true, attributeFilter: ['data-motion-mode', 'data-motion-effective'] });
  on(document, 'visibilitychange', syncMotion);

  // One orchestrated entrance per session: ticks wind on, rings settle, the hand
  // makes one turn. Later re-renders (scenario load, theme switch) land directly
  // on the finished state. Content stays visible if this script never runs.
  const bootstrapWait = 1200;
  const introReady = () => Boolean(state.scenario) || performance.now() - introArmedAt >= bootstrapWait;
  function settle() { section.classList.remove('gx-armed', 'gx-play'); section.classList.add('gx-settled'); }
  function play() {
    if (!shouldPlay || introStarted || disposed || !introReady()) return;
    introStarted = true; introPhase = 'done';
    void section.offsetWidth;
    introFrame = requestAnimationFrame(() => {
      section.classList.add('gx-play');
      handAngle = -24; pointHand(scrollHour ?? 0, false);
    });
    settleTimer = window.setTimeout(settle, 2800);
  }
  // Fallback: play even if the run sample or scenario never arrives.
  const playFallback = window.setTimeout(() => { play(); if (!introStarted && shouldPlay && !disposed) { introPhase = 'done'; settle(); } },
    Math.max(700, bootstrapWait - (performance.now() - introArmedAt)) + 30);

  function applyData(next) {
    data = next;
    dial.querySelector('svg').outerHTML = dialSvg(data, { focus: focusFor(Math.max(0, chapterIndex)), hour: handAngle });
    bindSvg();
    setHand(handAngle);
    shownHour = -2;
    updateReadout();
    const figures = chapterFigures(data);
    section.querySelectorAll('[data-figures]').forEach((el) => { el.innerHTML = data ? figureList(figures[el.dataset.figures]) : ''; });
    section.querySelectorAll('[data-mini-dial]').forEach((el, i) => {
      el.innerHTML = data ? dialSvg(data, { compact: true, focus: el.dataset.miniDial, hour: [9, 13, 15, 18][i], idPrefix: `gx-mini-${i}` }) : '';
    });
    const label = section.querySelector('.gx-source-label');
    if (label) label.textContent = data?.current ? '当前运行结果 · 已通过 AC 校核' : '平台归档仿真 · 非现场实测';
    if (provenance) {
      provenance.querySelector('.gx-provenance-text').innerHTML = provenanceText(data);
      const table = provenance.querySelector('.gx-table-scroll');
      if (table) table.innerHTML = data ? dataTable(data) : '';
      provenance.querySelector('.gx-provenance-table').hidden = !data;
    }
    section.classList.toggle('has-data', Boolean(data));
    play();
  }

  const resultProof = state.resultOrigin === 'history' && !state.resultScenario ? null : proofFromCurrent(state.result, state.resultScenario || state.scenario);
  if (validHomeProof(resultProof)) applyData(dialData(resultProof));
  else {
    loadEvidence(signal).then((proof) => { if (!disposed) applyData(dialData(proof)); })
      .catch((error) => { if (!disposed && error?.name !== 'AbortError') applyData(null); });
  }

  onScroll();
  syncMotion();
  // Let the header settle into its night state before enabling its colour transition.
  const headerFrame = requestAnimationFrame(() => { document.body.dataset.gxHeaderAnim = ''; });

  mounted.set(root, {
    destroy() {
      disposed = true;
      controller.abort();
      window.clearTimeout(playFallback); window.clearTimeout(settleTimer); cancelAnimationFrame(headerFrame);
      cancelAnimationFrame(frame); cancelAnimationFrame(introFrame); cancelAnimationFrame(tiltFrame); cancelAnimationFrame(scrollQueued);
      visibility?.disconnect(); policy.disconnect();
      wind?.destroy(); wind = null;
      delete document.body.dataset.gxHeader;
    },
  });
}
