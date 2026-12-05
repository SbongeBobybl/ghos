import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { motionAllowed, readingProgress, createFrameLoop, mountAtmosphere } from '../static/js/motion-runtime.js';
import { missionScene } from '../static/js/mission-scene.js';
import { heroAtmosphere } from '../static/js/hero-atmosphere.js';

test('motion policy: all five gates, including hidden/offscreen/save-data', () => {
  for (let mask = 0; mask < 32; mask++) {
    const options = {mode: mask & 1 ? 'static' : 'motion', reduced: Boolean(mask & 2), hidden: Boolean(mask & 4), visible: !(mask & 8), saveData: Boolean(mask & 16)};
    assert.equal(motionAllowed(options), mask === 0, JSON.stringify(options));
  }
  assert.equal(motionAllowed(), true);
});
test('reading progress is bounded and never implies computation progress', () => {
  assert.equal(readingProgress(0, 1000, 500), 0);
  assert.equal(readingProgress(250, 1000, 500), .5);
  assert.equal(readingProgress(700, 1000, 500), 1);
  assert.equal(readingProgress(-10, 1000, 500), 0);
  assert.equal(readingProgress(0, 500, 500), 0);
});
function scheduler() {
  let sequence = 0;
  const pending = new Map();
  return {pending, request(fn) {pending.set(++sequence, fn);return sequence;}, cancel(id) {pending.delete(id);}, tick(time) {const jobs = [...pending.values()];pending.clear();jobs.forEach(fn => fn(time));}};
}
test('repeated starts never create duplicate animation frames', () => {
  const s = scheduler(), draws = [], loop = createFrameLoop(t => draws.push(t), s);
  for (let i = 0; i < 100; i++) loop.start();
  assert.equal(s.pending.size, 1);s.tick(0);assert.deepEqual(draws, [0]);
  assert.equal(s.pending.size, 1);loop.stop();assert.equal(s.pending.size, 0);
  assert.equal(loop.running, false);
});
test('30fps draw throttle, no burst after suspension', () => {
  const s = scheduler(), draws = [], loop = createFrameLoop(t => draws.push(t), {...s, fps: 30});
  loop.start();s.tick(0);s.tick(16);s.tick(32);assert.equal(draws.length, 1);
  s.tick(34);assert.equal(draws.length, 2);s.tick(10000);assert.equal(draws.at(-1), 98);
  loop.stop();loop.start();s.tick(20000);assert.equal(draws.at(-1), 98);loop.stop();
});
test('stop during draw cannot enqueue another frame', () => {
  const s = scheduler();let loop;
  loop = createFrameLoop(() => loop.stop(), s);loop.start();s.tick(0);assert.equal(s.pending.size, 0);
});
test('Canvas unavailable gracefully leaves the original SVG hero', () => {
  const instance = mountAtmosphere({getContext: () => null});
  assert.doesNotThrow(() => {instance.setEnabled(true);instance.setEnabled(false);instance.destroy();});
});
test('Canvas DPR cap, offscreen pause, and resize lifecycle are bounded', () => {
  const savedWindow = globalThis.window, savedRO = globalThis.ResizeObserver;
  const s = scheduler();let disconnections = 0;const transforms = [];
  const ctx = new Proxy({}, {get: (_, k) => k === 'setTransform' ? (...args) => transforms.push(args) : () => {}, set: () => true});
  const canvas = {getContext: () => ctx,getBoundingClientRect: () => ({width: 800,height: 400})};
  globalThis.window = {requestAnimationFrame: s.request,cancelAnimationFrame: s.cancel,devicePixelRatio: 3};
  globalThis.ResizeObserver = class {observe() {} disconnect() {disconnections++;}};
  try {
    const instance = mountAtmosphere(canvas, {enabled: false});assert.equal(s.pending.size, 0);
    assert.equal(canvas.width, 1200);assert.equal(canvas.height, 600);assert.equal(transforms[0][0], 1.5);
    instance.setEnabled(true);instance.setEnabled(true);assert.equal(s.pending.size, 1);
    instance.setEnabled(false);assert.equal(s.pending.size, 0);
    instance.setEnabled(true);instance.destroy();assert.equal(s.pending.size, 0);assert.equal(disconnections, 1);
    instance.setEnabled(true);assert.equal(s.pending.size, 0);
  } finally {globalThis.window = savedWindow;globalThis.ResizeObserver = savedRO;}
});
test('vector hero has three symmetric rotors and unique resource IDs', () => {
  const svg = missionScene();
  assert.equal((svg.match(/class="mission-rotor"/g) || []).length, 3);
  assert.equal((svg.match(/rotate\(120\)/g) || []).length, 3);
  assert.equal((svg.match(/rotate\(240\)/g) || []).length, 3);
  const ids = [...svg.matchAll(/\bid="([^"]+)"/g)].map(m => m[1]);
  assert.equal(ids.length, new Set(ids).size);assert.match(svg, /系统示意/);assert.match(svg, /aria-hidden="true"/);
});
const source = name => readFileSync(new URL(`../static/${name}`, import.meta.url), 'utf8');
test('photo-led hero optics are decorative, bounded and motion-gated',()=> {
  const html = heroAtmosphere(), css = source('css/interface-repair.css');
  assert.match(html,/data-decorative="true"/); assert.match(html,/aria-hidden="true"/);
  assert.equal((html.match(/class="hero-current-lane"/g)||[]).length,4);
  const ids=[...html.matchAll(/\bid="([^"]+)"/g)].map(m=>m[1]); assert.equal(ids.length,new Set(ids).size);
  assert.match(source('js/ambient.js'),/\.mission-hero, \.editorial-hero/);
  assert.match(css,/data-motion-active="false".*hero-current-packet/);
  assert.match(css,/data-motion-effective="static".*hero-optics/);
  assert.match(css,/\.hero-atmosphere-canvas[^}]*background:transparent!important/);
  assert.doesNotMatch(source('js/overview.js'),/<p class="hero-kicker">/);
});
test('source contract: charts are preserved, idle render is route-safe', () => {
  const overview = source('js/overview.js');
  for (const id of ['overviewPowerChart','overviewDonut','overviewCapacity','overviewTopology']) assert.match(overview, new RegExp(id));
  assert.match(overview, /root\.contains\(renderedPage\)/);
  assert.doesNotMatch(overview, /wireOverviewMotion|energy-visual-journal/);
});
test('source contract: static mode covers CSS, SMIL and Web Animations', () => {
  const ambient = source('js/ambient.js'), css = source('css/mission-control.css'), charts = source('js/charts.js');
  assert.match(ambient, /pauseAnimations/);assert.match(ambient, /getAnimations/);
  assert.match(ambient, /document\.scrollingElement/);assert.match(ambient, /atmosphere\?\.destroy/);
  assert.match(css, /data-motion-active="false"/);assert.match(css, /prefers-reduced-motion: reduce/);
  assert.match(charts, /_chartEntrancePlayed/);assert.match(charts, /motionEffective !== "static"/);
  assert.match(ambient, /dataset\.decorative === 'true'/);
});
test('source contract: new styles use existing project tokens', () => {
  const css = source('css/mission-control.css');
  assert.doesNotMatch(css, /var\(--(?:bg|surface|text|text-muted|bg-soft)\)/);
  assert.match(source('index.html'), /css\/mission-control\.css/);
});
