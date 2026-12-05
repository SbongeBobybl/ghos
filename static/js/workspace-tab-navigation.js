"use strict";

const GROUPS = Object.freeze([
  { route: "scenarios", list: ".scenario-tabs", tabs: "button[data-scenario-tab]", key: "data-scenario-tab", panel: ".scenario-tab-panel", headingContainer: ".scenario-page-head" },
  { route: "results", list: ".result-tabs", tabs: "button[data-result-tab]", key: "data-result-tab", panel: ".tab-panel" },
]);
const RESTORE_TIMEOUT_MS = 1500;

// Enhance existing menus without activating tabs or changing their business handlers.
export function createWorkspaceTabNavigation({ root, win = globalThis.window } = {}) {
  if (!root) throw new Error("Workspace tab navigation root is required");
  if (root._workspaceTabNavigation) return root._workspaceTabNavigation;
  const doc = root.ownerDocument;
  const listeners = [], managed = new Map();
  let disposed = false, pending = null, expiryTimer = 0;
  const now = () => win.performance?.now?.() ?? Date.now();
  const listen = (node, type, handler, options) => {
    node.addEventListener(type, handler, options);
    listeners.push(() => node.removeEventListener(type, handler, options));
  };
  const routeMatches = route => {
    const pageRoute = root.dataset.routePage;
    const hashRoute = (win.location?.hash || "").replace(/^#\/?/, "").split(/[/?]/)[0];
    return (!pageRoute || pageRoute === route) && (!hashRoute || hashRoute === route);
  };
  function setAttribute(node, name, value) {
    const text = String(value);
    let record = managed.get(node);
    if (!record) { record = new Map(); managed.set(node, record); }
    if (!record.has(name)) record.set(name, { original: node.getAttribute(name), applied: text });
    else record.get(name).applied = text;
    if (node.getAttribute(name) !== text) node.setAttribute(name, text);
  }
  function cancelPending() {
    if (expiryTimer) win.clearTimeout(expiryTimer);
    expiryTimer = 0;
    pending = null;
  }
  function groupForTab(target) {
    for (const group of GROUPS) {
      if (!routeMatches(group.route)) continue;
      const tab = target?.closest?.(group.tabs);
      const list = root.querySelector(group.list);
      if (tab && list?.contains(tab) && root.contains(tab)) return { group, list, tab };
    }
    return null;
  }
  const tabsFor = (group, list) => [...list.querySelectorAll(group.tabs)]
    .filter(tab => !tab.disabled && !tab.hidden);
  function setRoving(tabs, focused) {
    for (const tab of tabs) setAttribute(tab, "tabindex", tab === focused ? "0" : "-1");
  }
  function enhanceGroup(group) {
    if (!routeMatches(group.route)) return;
    const list = root.querySelector(group.list);
    if (!list) return;
    const tabs = tabsFor(group, list);
    if (!tabs.length) return;
    setAttribute(list, "role", "tablist");
    // Name the existing scenario tabs from their visible page heading. Keep
    // author-provided accessible names and visible copy untouched.
    if (!list.getAttribute("aria-label")?.trim() && !list.getAttribute("aria-labelledby")?.trim()) {
      const heading = group.headingContainer && root.querySelector(group.headingContainer)?.querySelector("h2");
      if (heading) {
        if (!heading.id) setAttribute(heading, "id", `workspace-${group.route}-title`);
        setAttribute(list, "aria-labelledby", heading.id);
      }
    }
    const selected = tabs.find(tab => tab.getAttribute("aria-selected") === "true") || tabs[0];
    const focused = tabs.includes(doc.activeElement) ? doc.activeElement : selected;
    setRoving(tabs, focused);
    const panel = root.querySelector(group.panel);
    if (panel && !panel.id) setAttribute(panel, "id", `workspace-${group.route}-panel`);
    for (const tab of tabs) {
      setAttribute(tab, "role", "tab");
      const key = tab.getAttribute(group.key);
      if (!tab.id) setAttribute(tab, "id", `workspace-${group.route}-tab-${key.replace(/[^a-z0-9_-]/gi, "-")}`);
      if (panel) setAttribute(tab, "aria-controls", panel.id);
    }
    if (panel) {
      setAttribute(panel, "role", "tabpanel");
      setAttribute(panel, "aria-labelledby", selected.id);
    }
  }
  function restoreAfterRebuild() {
    if (!pending) return;
    if (doc.hidden || (typeof doc.hasFocus === "function" && !doc.hasFocus()) ||
      now() >= pending.deadline || !routeMatches(pending.route)) { cancelPending(); return; }
    // Wait for the original focused button to be replaced by the existing renderer.
    if (root.contains(pending.source)) return;
    const active = doc.activeElement;
    if (active && active !== pending.source && active !== doc.body && active !== doc.documentElement) {
      cancelPending(); return;
    }
    const group = GROUPS.find(item => item.route === pending.route);
    const list = root.querySelector(group.list);
    const target = list && tabsFor(group, list).find(tab => tab.getAttribute(group.key) === pending.key);
    // An unrelated render can arrive before results.js finishes its existing import.
    if (!target || target.getAttribute("aria-selected") !== "true") return;
    cancelPending();
    setRoving(tabsFor(group, list), target);
    target.focus({ preventScroll: true });
  }
  function refresh() {
    if (disposed) return;
    for (const node of managed.keys()) if (!root.contains(node)) managed.delete(node);
    for (const group of GROUPS) enhanceGroup(group);
    restoreAfterRebuild();
  }
  listen(root, "click", event => {
    const match = groupForTab(event.target);
    if (!match) return;
    cancelPending();
    // Programmatic clicks while another control has focus must not steal it.
    if (doc.hidden || doc.activeElement !== match.tab) return;
    const request = {
      route: match.group.route, key: match.tab.getAttribute(match.group.key),
      source: match.tab, deadline: now() + RESTORE_TIMEOUT_MS,
    };
    pending = request;
    expiryTimer = win.setTimeout(() => { if (pending === request) cancelPending(); }, RESTORE_TIMEOUT_MS);
  }, true);
  listen(root, "keydown", event => {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
    const match = groupForTab(event.target);
    if (!match) return;
    const tabs = tabsFor(match.group, match.list);
    if (!tabs.length) return;
    event.preventDefault();
    cancelPending();
    const current = tabs.indexOf(match.tab);
    const next = event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1
      : event.key === "ArrowRight" ? (current + 1) % tabs.length : (current - 1 + tabs.length) % tabs.length;
    setRoving(tabs, tabs[next]);
    tabs[next].focus({ preventScroll: true });
  });
  listen(root, "focusin", event => {
    const match = groupForTab(event.target);
    if (match) setRoving(tabsFor(match.group, match.list), match.tab);
  });
  listen(doc, "focusin", event => { if (pending && event.target !== pending.source) cancelPending(); }, true);
  listen(doc, "pointerdown", cancelPending, true);
  listen(doc, "keydown", event => { if (event.key === "Tab" || event.key === "Escape") cancelPending(); }, true);
  listen(doc, "visibilitychange", () => { if (doc.hidden) cancelPending(); });
  listen(win, "hashchange", cancelPending);
  listen(win, "pagehide", cancelPending);
  listen(win, "blur", cancelPending);
  const observer = new win.MutationObserver(refresh);
  observer.observe(root, {
    childList: true, subtree: true, attributes: true,
    attributeFilter: ["aria-selected", "data-route-page"],
  });
  const controller = {
    refresh,
    getState: () => ({ disposed, pending: pending ? { route: pending.route, key: pending.key } : null }),
    dispose() {
      if (disposed) return;
      disposed = true;
      cancelPending();
      observer.disconnect();
      listeners.forEach(remove => remove());
      for (const [node, attrs] of managed) {
        if (!root.contains(node)) continue;
        for (const [name, record] of attrs) {
          if (node.getAttribute(name) !== record.applied) continue;
          if (record.original === null) node.removeAttribute(name);
          else node.setAttribute(name, record.original);
        }
      }
      managed.clear();
      if (root._workspaceTabNavigation === controller) delete root._workspaceTabNavigation;
    },
  };
  root._workspaceTabNavigation = controller;
  refresh();
  return controller;
}
