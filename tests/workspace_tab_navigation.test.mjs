import test from 'node:test';
import assert from 'node:assert/strict';
import { createWorkspaceTabNavigation } from '../static/js/workspace-tab-navigation.js';

// Unit tests use a small DOM/event fixture. Native keyboard activation and visual
// behavior still need browser QA; the fixture does not pretend to render pages.
class EventTargetFixture {
  listeners = new Map();
  addEventListener(type, handler, options) {
    const rows = this.listeners.get(type) || [];
    rows.push({ handler, capture: options === true || options?.capture === true });
    this.listeners.set(type, rows);
  }
  removeEventListener(type, handler, options) {
    const capture = options === true || options?.capture === true;
    this.listeners.set(type, (this.listeners.get(type) || [])
      .filter(row => row.handler !== handler || row.capture !== capture));
  }
  fire(type, event, capture) {
    for (const row of [...(this.listeners.get(type) || [])]) {
      if (capture === undefined || row.capture === capture) row.handler(event);
    }
  }
  listenerCount() { return [...this.listeners.values()].reduce((sum, rows) => sum + rows.length, 0); }
}
class NodeFixture extends EventTargetFixture {
  constructor(doc, tag, attrs = {}) {
    super(); this.ownerDocument = doc; this.tag = tag; this.attrs = { ...attrs };
    this.children = []; this.parentElement = null; this.dataset = {};
    this.focusCalls = []; this.disabled = false; this.hidden = false;
  }
  get id() { return this.getAttribute('id') || ''; }
  getAttribute(name) { return Object.hasOwn(this.attrs, name) ? this.attrs[name] : null; }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  removeAttribute(name) { delete this.attrs[name]; }
  append(...nodes) { for (const node of nodes) { node.parentElement = this; this.children.push(node); } }
  replaceChildren(...nodes) {
    const focusedWasInside = this.contains(this.ownerDocument.activeElement);
    for (const child of this.children) child.parentElement = null;
    this.children = []; this.append(...nodes);
    if (focusedWasInside) this.ownerDocument.activeElement = this.ownerDocument.body;
  }
  contains(node) {
    for (let current = node; current; current = current.parentElement) if (current === this) return true;
    return false;
  }
  matches(selector) {
    if (selector.startsWith('.')) return (this.attrs.class || '').split(/\s+/).includes(selector.slice(1));
    if (/^[a-z][a-z0-9]*$/.test(selector)) return this.tag === selector;
    const match = selector.match(/^([a-z]+)\[([\w-]+)\]$/);
    return Boolean(match && this.tag === match[1] && this.getAttribute(match[2]) !== null);
  }
  closest(selector) {
    for (let current = this; current; current = current.parentElement) if (current.matches(selector)) return current;
    return null;
  }
  querySelectorAll(selector) {
    return this.children.flatMap(child => [...(child.matches(selector) ? [child] : []), ...child.querySelectorAll(selector)]);
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  focus(options) {
    this.focusCalls.push(options); this.ownerDocument.activeElement = this;
    this.ownerDocument.fire('focusin', { target: this }, true);
    for (let current = this; current; current = current.parentElement) current.fire('focusin', { target: this }, false);
  }
}
const definitions = {
  scenarios: { list: 'scenario-tabs', key: 'data-scenario-tab', panel: 'scenario-tab-panel', keys: ['library', 'timeseries', 'topology', 'devices', 'import'] },
  results: { list: 'tabs result-tabs', key: 'data-result-tab', panel: 'tab-panel', keys: ['summary', 'renewables', 'electrolyzers', 'hydrogen', 'grid'] },
};
function fixture(route = 'scenarios', selected = definitions[route].keys[0]) {
  const doc = new EventTargetFixture(); doc.hidden = false;
  doc.documentElement = new NodeFixture(doc, 'html'); doc.body = new NodeFixture(doc, 'body');
  doc.documentElement.append(doc.body); doc.activeElement = doc.body;
  const root = new NodeFixture(doc, 'div', { id: 'pageRoot' }); root.dataset.routePage = route; doc.body.append(root);
  const outside = new NodeFixture(doc, 'input'); doc.body.append(outside);
  let clock = 0, timerId = 0, observer = null;
  const timers = new Map(), win = new EventTargetFixture();
  win.location = { hash: `#/${route}` }; win.performance = { now: () => clock };
  win.setTimeout = (callback, delay) => { const id = ++timerId; timers.set(id, { callback, at: clock + delay }); return id; };
  win.clearTimeout = id => timers.delete(id);
  win.MutationObserver = class {
    constructor(callback) { this.callback = callback; this.disconnected = false; observer = this; }
    observe(target, options) { this.target = target; this.options = options; }
    disconnect() { this.disconnected = true; }
  };
  const f = {
    doc, root, win, outside, timers,
    render(active, renderRoute = route) {
      const config = definitions[renderRoute];
      root.dataset.routePage = renderRoute;
      f.list = new NodeFixture(doc, 'div', { class: config.list, role: 'tablist' });
      f.tabs = config.keys.map(key => new NodeFixture(doc, 'button', {
        type: 'button', [config.key]: key, 'aria-selected': String(key === active),
        ...(renderRoute === 'results' ? { role: 'tab' } : {}),
      }));
      f.panel = new NodeFixture(doc, 'div', { class: config.panel });
      f.header = new NodeFixture(doc, 'header', { class: renderRoute === 'scenarios' ? 'scenario-page-head' : 'page-header' });
      f.heading = new NodeFixture(doc, 'h2'); f.header.append(f.heading);
      f.list.append(...f.tabs); root.replaceChildren(f.header, f.list, f.panel);
    },
    flush() { if (!observer.disconnected) observer.callback([{ type: 'childList', target: root }]); },
    tick(ms) {
      clock += ms;
      for (const [id, timer] of [...timers]) if (timer.at <= clock) { timers.delete(id); timer.callback(); }
    },
    key(tab, key, modifiers = {}) {
      const event = { target: tab, key, ...modifiers, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; } };
      doc.fire('keydown', event, true);
      for (let node = tab; node; node = node.parentElement) node.fire('keydown', event, false);
      return event;
    },
    click(tab) {
      const event = { target: tab }, path = [];
      for (let node = tab; node; node = node.parentElement) path.push(node);
      for (const node of [...path].reverse()) node.fire('click', event, true);
      for (const node of path) node.fire('click', event, false);
    },
    observer: () => observer,
  };
  f.render(selected);
  f.controller = createWorkspaceTabNavigation({ root, win });
  return f;
}

test('both existing tablists gain linked roles and one tab stop without changing selection', () => {
  for (const route of Object.keys(definitions)) {
    const f = fixture(route, definitions[route].keys[2]);
    assert.deepEqual(f.tabs.map(tab => tab.getAttribute('aria-selected')), ['false', 'false', 'true', 'false', 'false']);
    assert.deepEqual(f.tabs.map(tab => tab.getAttribute('tabindex')), ['-1', '-1', '0', '-1', '-1']);
    assert.ok(f.tabs.every(tab => tab.getAttribute('role') === 'tab'));
    assert.equal(f.panel.getAttribute('role'), 'tabpanel');
    assert.equal(f.panel.getAttribute('aria-labelledby'), f.tabs[2].id);
    assert.ok(f.tabs.every(tab => tab.getAttribute('aria-controls') === f.panel.id));
    f.controller.dispose();
  }
});

test('scenario tablist uses its existing visible heading as its accessible name', () => {
  const f = fixture();
  assert.equal(f.heading.id, 'workspace-scenarios-title');
  assert.equal(f.list.getAttribute('aria-labelledby'), f.heading.id);
  f.render('timeseries'); f.flush();
  assert.equal(f.list.getAttribute('aria-labelledby'), f.heading.id, 'a rebuilt tablist is also named');
  f.controller.dispose();
  assert.equal(f.heading.id, '', 'generated heading ID is restored on disposal');
  assert.equal(f.list.getAttribute('aria-labelledby'), null);
});

test('explicit tablist names and an existing heading ID are preserved', () => {
  for (const attribute of ['aria-label', 'aria-labelledby']) {
    const f = fixture(); f.controller.dispose();
    f.list.setAttribute(attribute, 'author-name'); f.heading.setAttribute('id', 'author-heading');
    f.controller = createWorkspaceTabNavigation({ root: f.root, win: f.win });
    assert.equal(f.list.getAttribute(attribute), 'author-name');
    assert.equal(f.heading.id, 'author-heading');
    f.controller.dispose();
    assert.equal(f.list.getAttribute(attribute), 'author-name');
    assert.equal(f.heading.id, 'author-heading');
  }
  const f = fixture(); f.controller.dispose();
  f.heading.setAttribute('id', 'author-heading');
  f.controller = createWorkspaceTabNavigation({ root: f.root, win: f.win });
  assert.equal(f.list.getAttribute('aria-labelledby'), 'author-heading');
  f.controller.dispose();
  assert.equal(f.heading.id, 'author-heading');
});

test('arrows and Home/End move focus manually while native activation keys remain untouched', () => {
  const f = fixture(), originalSelection = f.tabs.map(tab => tab.getAttribute('aria-selected'));
  let activated = 0; f.tabs.forEach(tab => tab.addEventListener('click', () => activated++));
  f.tabs[0].focus({ preventScroll: true });
  assert.equal(f.key(f.tabs[0], 'ArrowLeft').defaultPrevented, true);
  assert.equal(f.doc.activeElement, f.tabs[4]);
  f.key(f.tabs[4], 'ArrowRight'); assert.equal(f.doc.activeElement, f.tabs[0]);
  f.key(f.tabs[0], 'End'); assert.equal(f.doc.activeElement, f.tabs[4]);
  f.key(f.tabs[4], 'Home'); assert.equal(f.doc.activeElement, f.tabs[0]);
  assert.equal(f.key(f.tabs[0], 'Enter').defaultPrevented, false);
  assert.equal(f.key(f.tabs[0], ' ').defaultPrevented, false);
  assert.equal(f.key(f.tabs[0], 'ArrowRight', { ctrlKey: true }).defaultPrevented, false);
  assert.equal(activated, 0, 'focus navigation does not call existing business clicks');
  assert.deepEqual(f.tabs.map(tab => tab.getAttribute('aria-selected')), originalSelection);
  assert.deepEqual(f.doc.activeElement.focusCalls.at(-1), { preventScroll: true });
  f.controller.dispose();
});

test('capture records identity before the original click handler rebuilds the workspace', () => {
  for (const route of Object.keys(definitions)) {
    const f = fixture(route), key = definitions[route].keys[1], oldTab = f.tabs[1];
    let businessClicks = 0;
    oldTab.addEventListener('click', () => {
      businessClicks++;
      assert.deepEqual(f.controller.getState().pending, { route, key });
      f.render(key);
    });
    oldTab.focus({ preventScroll: true }); f.click(oldTab); f.flush();
    assert.equal(businessClicks, 1);
    assert.equal(f.doc.activeElement, f.tabs[1]);
    assert.notEqual(f.doc.activeElement, oldTab);
    assert.deepEqual(f.tabs[1].focusCalls.at(-1), { preventScroll: true });
    assert.equal(f.controller.getState().pending, null);
    f.controller.dispose();
  }
});

test('deferred activation waits for a replacement with the actual selected key', () => {
  const f = fixture('results'), oldTab = f.tabs[3];
  oldTab.focus({ preventScroll: true }); f.click(oldTab); f.flush();
  assert.equal(f.doc.activeElement, oldTab, 'unrelated mutations do not restore focus early');
  f.render('summary'); f.flush();
  assert.equal(f.doc.activeElement, f.doc.body);
  assert.deepEqual(f.controller.getState().pending, { route: 'results', key: 'hydrogen' });
  f.render('hydrogen'); f.flush();
  assert.equal(f.doc.activeElement, f.tabs[3]);
  f.controller.dispose();
});

test('moving focus, pointer input or Tab/Escape cancels a delayed restoration', () => {
  for (const action of ['focus', 'pointer', 'Tab', 'Escape', 'window-blur', 'hidden']) {
    const f = fixture(), oldTab = f.tabs[1];
    oldTab.focus({ preventScroll: true }); f.click(oldTab);
    if (action === 'focus') f.outside.focus({ preventScroll: true });
    else if (action === 'pointer') f.doc.fire('pointerdown', { target: f.outside }, true);
    else if (action === 'window-blur') f.win.fire('blur', {});
    else if (action === 'hidden') { f.doc.hidden = true; f.doc.fire('visibilitychange', {}); }
    else f.key(oldTab, action);
    assert.equal(f.controller.getState().pending, null, action);
    f.render('timeseries'); f.flush();
    assert.equal(f.doc.activeElement, action === 'focus' ? f.outside : f.doc.body, action);
    f.controller.dispose();
  }
});

test('route changes and expired requests cannot reclaim focus on late renders', () => {
  for (const action of ['hash', 'root-route', 'timeout']) {
    const f = fixture(), oldTab = f.tabs[1];
    oldTab.focus({ preventScroll: true }); f.click(oldTab);
    if (action === 'hash') { f.win.location.hash = '#/results'; f.win.fire('hashchange', {}); }
    else if (action === 'root-route') f.root.dataset.routePage = 'results';
    else f.tick(1500);
    if (action === 'root-route') f.flush();
    assert.equal(f.controller.getState().pending, null, action);
    f.win.location.hash = '#/scenarios'; f.render('timeseries'); f.flush();
    assert.equal(f.doc.activeElement, f.doc.body, action);
    f.controller.dispose();
  }
});

test('programmatic activation with focus elsewhere does not request focus restoration', () => {
  const f = fixture(); f.outside.focus({ preventScroll: true });
  f.click(f.tabs[1]); assert.equal(f.controller.getState().pending, null);
  f.render('timeseries'); f.flush();
  assert.equal(f.doc.activeElement, f.outside);
  f.controller.dispose();
});

test('newer activations replace old requests and restore only the latest selected tab', () => {
  const f = fixture();
  f.tabs[1].focus({ preventScroll: true }); f.click(f.tabs[1]);
  f.tabs[2].focus({ preventScroll: true }); f.click(f.tabs[2]);
  f.render('timeseries'); f.flush();
  assert.equal(f.doc.activeElement, f.doc.body);
  assert.deepEqual(f.controller.getState().pending, { route: 'scenarios', key: 'topology' });
  f.render('topology'); f.flush();
  assert.equal(f.doc.activeElement, f.tabs[2]);
  f.controller.dispose();
});

test('duplicate initialization and disposal leave no duplicate listeners or stale work', () => {
  const f = fixture(), controller = f.controller;
  const listenerCount = f.root.listenerCount() + f.doc.listenerCount() + f.win.listenerCount();
  assert.equal(createWorkspaceTabNavigation({ root: f.root, win: f.win }), controller);
  assert.equal(f.root.listenerCount() + f.doc.listenerCount() + f.win.listenerCount(), listenerCount);
  f.tabs[1].focus({ preventScroll: true }); f.click(f.tabs[1]);
  controller.dispose(); controller.dispose();
  assert.equal(controller.getState().disposed, true);
  assert.equal(f.observer().disconnected, true);
  assert.equal(f.timers.size, 0);
  assert.equal(f.root.listenerCount() + f.doc.listenerCount() + f.win.listenerCount(), 0);
  assert.equal(f.tabs[0].getAttribute('role'), null);
  assert.equal(f.tabs[0].getAttribute('tabindex'), null);
  assert.equal(f.panel.id, '');
  assert.equal(f.key(f.tabs[0], 'ArrowRight').defaultPrevented, false);
  const next = createWorkspaceTabNavigation({ root: f.root, win: f.win });
  assert.notEqual(next, controller);
  assert.equal(f.tabs[0].getAttribute('role'), 'tab');
  next.dispose();
});
