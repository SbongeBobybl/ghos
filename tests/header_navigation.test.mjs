import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { MENU_CONTENT, MENU_CATEGORY, createHeaderNavigation } from '../static/js/header-navigation.js';

// These are data and source-preservation checks. Browser interaction, focus,
// hover timing and animation behavior require separate browser verification.
const read = path => readFileSync(new URL(`../static/${path}`, import.meta.url), 'utf8');
const html = read('index.html');
const attributes = source => Object.fromEntries(
  [...source.matchAll(/([\w:-]+)="([^"]*)"/g)].map(([, key, value]) => [key, value]),
);
const textContent = source => source.replace(/<[^>]*>/g, '').replace(/\s+/g, ' ').trim();
const anchorRows = source => [...source.matchAll(/<a\b([^>]*)>([\s\S]*?)<\/a>/g)]
  .map(([, attrs, body]) => ({ attrs: attributes(attrs), body, label: textContent(body) }));
const openingTag = id => {
  const match = html.match(new RegExp(`<([a-z][a-z0-9]*)\\b([^>]*\\bid="${id}"[^>]*)>`));
  assert.ok(match, `${id} remains in the static shell`);
  return { tag: match[1], source: match[0], attrs: attributes(match[2]) };
};
const button = id => {
  const match = html.match(new RegExp(`<button\\b([^>]*\\bid="${id}"[^>]*)>([\\s\\S]*?)<\\/button>`));
  assert.ok(match, `${id} remains a native button`);
  return { attrs: attributes(match[1]), body: match[2] };
};

const topRoutes = [
  ['overview', '总览'], ['scenarios', '场景'], ['devices', '设备数据'],
  ['optimizer', '日前调度'], ['multiscale', '预测滚动'],
  ['results', '分析'], ['comparison', '实验室'],
];
const utilityRoutes = [
  ['overview', '系统总览'], ['scenarios', '数据与场景'], ['devices', '设备与数据'],
  ['optimizer', '日前调度'], ['multiscale', '预测滚动'],
  ['results', '结果分析'], ['comparison', '方案实验'],
];

test('exported flyout data groups the existing workspaces under the seven original routes', () => {
  assert.equal(typeof createHeaderNavigation, 'function');
  assert.ok(Object.isFrozen(MENU_CONTENT));
  assert.deepEqual(MENU_CONTENT, {
    overview: [{ route: 'overview', label: '系统总览' }],
    scenarios: [{ route: 'scenarios', label: '数据与场景' }, { route: 'topology', label: '配电网拓扑' }],
    devices: [{ route: 'devices', label: '设备与数据' }],
    optimizer: [{ route: 'optimizer', label: '优化调度' }],
    multiscale: [{ route: 'multiscale', label: '预测与滚动' }],
    results: [{ route: 'results', label: '结果分析' }, { route: 'history', label: '运行档案' }],
    comparison: [{ route: 'comparison', label: '方案实验' }, { route: 'stress', label: '极限工况' }],
  });
  assert.deepEqual(Object.keys(MENU_CONTENT), topRoutes.map(([route]) => route));
});

test('flyout destinations and labels reuse the route registry without introducing pages', () => {
  const headings = new Map([...read('js/router.js').matchAll(/^\s+(\w+):\s*\{\s*title:\s*"([^"]+)"/gm)]
    .map(([, route, title]) => [route, title]));
  const entries = Object.values(MENU_CONTENT).flat();
  for (const { route, label } of entries) {
    assert.ok(headings.has(route), `${route} is an existing route`);
    assert.equal(label, headings.get(route), `${route} reuses its existing heading`);
  }
  assert.deepEqual(entries.map(({ route }) => route).sort(), [...headings.keys()].sort());
});

test('all existing routes keep a parent category without falsely marking its link as the current page', () => {
  assert.ok(Object.isFrozen(MENU_CATEGORY));
  assert.deepEqual(MENU_CATEGORY, {
    overview:'overview', scenarios:'scenarios', topology:'scenarios', devices:'devices',
    optimizer:'optimizer', multiscale:'multiscale', results:'results', history:'results',
    comparison:'comparison', stress:'comparison',
  });
  assert.match(read('js/router.js'), /classList\.toggle\("active", active \|\| parentActive\)/);
  assert.match(read('js/router.js'), /if \(active\) item\.setAttribute\("aria-current", "page"\)/);
});

test('static primary navigation preserves the seven labels and native direct links', () => {
  const nav = html.match(/<nav\b(?=[^>]*\bid="sidebar")[^>]*>([\s\S]*?)<\/nav>/);
  assert.ok(nav);
  const links = anchorRows(nav[1]);
  assert.deepEqual(links.map(({ attrs, label }) => [attrs['data-route'], label]), topRoutes);
  for (const { attrs } of links) {
    assert.equal(attrs.href, `#/${attrs['data-route']}`);
    assert.ok(attrs.class.split(/\s+/).includes('nav-item'));
  }
  const brand = anchorRows(html).find(({ attrs }) => attrs.class?.split(/\s+/).includes('brand-lockup'));
  assert.equal(brand?.attrs.href, '#/overview');
});

test('utility navigation, preference controls and health announcement keep their original contracts', () => {
  const links = anchorRows(html).filter(({ attrs }) => attrs.class?.split(/\s+/).includes('utility-menu-item'));
  assert.deepEqual(links.slice(0, 7).map(({ attrs, label }) => [attrs['data-route'], label]), utilityRoutes);
  assert.equal(links.length, 8);
  for (const { attrs } of links) {
    assert.equal(attrs.href, `#/${attrs['data-route']}`);
    assert.equal(attrs.role, 'menuitem');
  }
  const archive = links[7];
  assert.equal(archive.attrs['data-route'], 'history');
  assert.match(archive.body, /<span>运行档案<\/span><strong>历史记录<\/strong>/);

  const toggle = button('utilityMenuToggle');
  assert.equal(toggle.attrs.type, 'button');
  assert.equal(toggle.attrs['aria-controls'], 'utilityMenu');
  assert.equal(toggle.attrs['aria-haspopup'], 'menu');
  assert.equal(toggle.attrs['aria-expanded'], 'false');
  assert.equal(toggle.attrs['aria-label'], '打开平台菜单');
  assert.equal(openingTag('utilityMenu').attrs.role, 'menu');

  const theme = button('themeToggle');
  assert.equal(theme.attrs.type, 'button');
  assert.equal(theme.attrs.role, 'menuitem');
  assert.equal(theme.attrs['aria-label'], '切换为深色主题');
  assert.match(theme.body, /<span>色彩主题<\/span><strong data-theme-label>浅色<\/strong>/);
  const motion = button('motionModeToggle');
  assert.equal(motion.attrs.type, 'button');
  assert.equal(motion.attrs.role, 'menuitem');
  assert.equal(motion.attrs['aria-pressed'], 'false');
  assert.equal(motion.attrs.title, '冻结装饰动效，保留科研图静态呈现');
  assert.match(motion.body, /<span>界面动效<\/span><strong data-motion-label>开启<\/strong>/);
  const health = openingTag('healthBadge');
  assert.equal(health.attrs.role, 'status');
  assert.equal(health.attrs['aria-live'], 'polite');
});

test('menu integration adds isolated containers and preserves the existing stylesheet order', () => {
  const styles = [...html.matchAll(/<link\b([^>]*)>/g)].map(([, attrs]) => attributes(attrs))
    .filter(attrs => attrs.rel === 'stylesheet').map(attrs => attrs.href);
  assert.deepEqual(styles, [
    '/static/css/tokens.css', '/static/css/layout.css', '/static/css/components.css',
    '/static/css/pages.css', '/static/styles.css', '/static/css/science-motion.css',
    '/static/css/mission-control.css', '/static/css/workbench.css',
    '/static/css/interface-repair.css', '/static/css/interface-polish.css',
    '/static/css/energy-story.css', '/static/css/home-experience.css',
    '/static/css/rolling-controls.css', '/static/css/stress-layout.css',
    '/static/css/workspace-layout.css', '/static/css/workspace-detail-layout.css',
    '/static/css/workspace-lab-layout.css',
    // 2026-10-13: home day-dial stage layer, still ahead of the navigation layer.
    '/static/css/home-orbit.css',
    // 2026-10-13: workspace instrument layer; it reads the home tokens, so it follows home-orbit.
    '/static/css/workspace-instrument.css', '/static/css/header-navigation.css',
  ]);
  const ids = [...html.matchAll(/\bid="([^"]+)"/g)].map(([, id]) => id);
  for (const id of ['utilityMenuToggle', 'utilityMenu', 'themeToggle', 'motionModeToggle', 'healthBadge',
    'headerMenuFlyout', 'headerMenuBackdrop', 'page-content', 'pageRoot']) {
    assert.equal(ids.filter(value => value === id).length, 1, `${id} has one stable shell owner`);
  }
  for (const id of ['headerMenuFlyout', 'headerMenuBackdrop']) {
    const tag = openingTag(id);
    assert.match(tag.source, /\bhidden(?:\s|>)/);
    assert.equal(tag.attrs['aria-hidden'], 'true');
  }
  assert.match(openingTag('headerMenuFlyout').source, /\binert(?:\s|>)/);
});
