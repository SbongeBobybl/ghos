"use strict";

// Existing workspaces only. Their names are the existing page headings, not new sections.
export const MENU_CONTENT = Object.freeze(Object.fromEntries(Object.entries({
  overview: [{ route: "overview", label: "系统总览" }],
  scenarios: [{ route: "scenarios", label: "数据与场景" }, { route: "topology", label: "配电网拓扑" }],
  devices: [{ route: "devices", label: "设备与数据" }],
  optimizer: [{ route: "optimizer", label: "优化调度" }],
  multiscale: [{ route: "multiscale", label: "预测与滚动" }],
  results: [{ route: "results", label: "结果分析" }, { route: "history", label: "运行档案" }],
  comparison: [{ route: "comparison", label: "方案实验" }, { route: "stress", label: "极限工况" }],
}).map(([key, links]) => [key, Object.freeze(links.map(link => Object.freeze(link)))])));

export const MENU_CATEGORY = Object.freeze(Object.fromEntries(
  Object.entries(MENU_CONTENT).flatMap(([category, links]) => links.map(link => [link.route, category])),
));

export function createHeaderNavigation({ root, win = globalThis.window } = {}) {
  if (!root) throw new Error("Header navigation root is required");
  if (root._headerNavigation) return root._headerNavigation;
  const doc = root.ownerDocument;
  const primary = root.querySelector(".primary-nav");
  const flyout = root.querySelector("#headerMenuFlyout");
  const content = flyout.querySelector(".header-menu-content");
  const utilities = root.querySelector(".header-utilities");
  const utility = root.querySelector("#utilityMenu");
  const toggle = root.querySelector("#utilityMenuToggle");
  const backdrop = doc.querySelector("#headerMenuBackdrop");
  const reduced = win.matchMedia("(prefers-reduced-motion: reduce)");
  const finePointer = win.matchMedia("(hover: hover) and (pointer: fine)");
  const listeners = [], wrappers = [], controls = new Map(), effects = new Map();
  let activeRoute = null, flyoutOpen = false, utilityOpen = false, disposed = false;
  let hoverTimer = 0, leaveTimer = 0, focusFrame = 0, focusRevision = 0, focusCheck = 0;
  let suppressedHover = null;
  let flyoutFocusUsed = false;
  const listen = (node, type, handler, options) => {
    node.addEventListener(type, handler, options);
    listeners.push(() => node.removeEventListener(type, handler, options));
  };
  const motionAllowed = () => !reduced.matches && !doc.hidden &&
    doc.documentElement.dataset.motionMode !== "static" && doc.documentElement.dataset.motionEffective !== "static";
  const visibleItems = (node, selector) => [...node.querySelectorAll(selector)]
    .filter(item => !item.disabled && !item.hidden && item.getClientRects().length);
  function cancelIntent() {
    win.clearTimeout(hoverTimer); win.clearTimeout(leaveTimer);
    hoverTimer = leaveTimer = 0;
  }
  function cancelFocus() {
    focusRevision += 1;
    if (focusFrame) win.cancelAnimationFrame(focusFrame);
    focusFrame = 0;
  }
  function focusItem(item, node) {
    if (!item) return;
    item.focus({ preventScroll: true });
    // Short desktop windows scroll only the menu, never the underlying research page.
    if (node.scrollHeight > node.clientHeight) {
      const itemRect = item.getBoundingClientRect(), panelRect = node.getBoundingClientRect();
      if (itemRect.bottom > panelRect.bottom - 4) node.scrollTop += itemRect.bottom - panelRect.bottom + 4;
      else if (itemRect.top < panelRect.top + 4) node.scrollTop -= panelRect.top - itemRect.top + 4;
    }
  }
  function scheduleFocus(node, last = false) {
    cancelFocus();
    const revision = focusRevision;
    focusFrame = win.requestAnimationFrame(() => {
      focusFrame = 0;
      if (disposed || revision !== focusRevision || node.inert || node.hidden) return;
      const items = visibleItems(node, node === utility ? '[role="menuitem"]' : "a[href]");
      focusItem(last ? items.at(-1) : items[0], node);
    });
  }
  function transition(node, show, kind) {
    const prior = effects.get(node);
    const style = prior ? win.getComputedStyle(node) : null;
    const closed = kind === "flyout" ? { opacity: 1, clipPath: "inset(0 0 100% 0)" }
      : kind === "backdrop" ? { opacity: 0 }
        : { opacity: 0, transform: "translateY(-5px) scale(.98)" };
    const opened = kind === "flyout" ? { opacity: 1, clipPath: "inset(0 0 0% 0)" }
      : kind === "backdrop" ? { opacity: 1 } : { opacity: 1, transform: "none" };
    const first = style ? Object.fromEntries(Object.keys(opened).map(key => [key, style[key]])) : show ? closed : opened;
    if (prior) { prior.cancel(); effects.delete(node); }
    node.hidden = false;
    node.dataset.menuPhase = show ? "opening" : "closing";
    const complete = () => {
      node.hidden = !show;
      node.dataset.menuPhase = show ? "open" : "closed";
      if (effects.get(node) === record) effects.delete(node);
      record?.cancel();
    };
    let record = null;
    if (!motionAllowed() || typeof node.animate !== "function") { complete(); return; }
    const duration = kind === "flyout" ? show ? 320 : 220 : show ? 180 : 140;
    const animation = node.animate([first, show ? opened : closed], {
      duration, easing: "cubic-bezier(.22,.68,.2,1)", fill: "both",
    });
    const timer = win.setTimeout(complete, duration + 100);
    record = { finish: complete, cancel: () => { win.clearTimeout(timer); animation.cancel(); } };
    effects.set(node, record);
    animation.finished.then(() => { if (effects.get(node) === record) complete(); }).catch(() => {});
  }
  function syncPosition() {
    const bottom = Math.ceil(root.getBoundingClientRect().bottom);
    backdrop.style.top = `${bottom}px`;
    flyout.style.maxHeight = `${Math.max(0, win.innerHeight - bottom - 12)}px`;
  }
  function renderFlyout(route) {
    const fragment = doc.createDocumentFragment();
    const heading = doc.createElement("p");
    heading.className = "header-menu-heading";
    heading.textContent = controls.get(route).link.textContent;
    const links = doc.createElement("div");
    links.className = "header-menu-links";
    for (const [index, entry] of MENU_CONTENT[route].entries()) {
      const link = doc.createElement("a");
      link.className = `header-menu-link${index ? "" : " header-menu-main-link"}`;
      link.href = `#/${entry.route}`;
      link.dataset.route = entry.route;
      link.textContent = entry.label;
      if (doc.body.dataset.routePage === entry.route) link.setAttribute("aria-current", "page");
      links.append(link);
    }
    fragment.append(heading, links);
    content.replaceChildren(fragment);
    flyout.scrollTop = 0;
  }
  function closeUtility({ restoreFocus = false } = {}) {
    if (!utilityOpen) return;
    cancelFocus();
    if (!doc.hidden && (restoreFocus || utility.contains(doc.activeElement))) toggle.focus({ preventScroll: true });
    utilityOpen = false;
    utility.inert = true;
    utility.setAttribute("aria-hidden", "true");
    utility.classList.remove("open"); toggle.classList.remove("open");
    toggle.setAttribute("aria-expanded", "false"); toggle.setAttribute("aria-label", "打开平台菜单");
    transition(utility, false, "utility");
  }
  function closeFlyout({ restoreFocus = false } = {}) {
    cancelIntent();
    if (!flyoutOpen) return;
    cancelFocus();
    const button = controls.get(activeRoute)?.button;
    const returnTarget = button?.getClientRects().length ? button : toggle;
    if (!doc.hidden && (restoreFocus || flyout.contains(doc.activeElement))) returnTarget.focus({ preventScroll: true });
    // Esc while still over a trigger must not reopen it immediately. Once the
    // pointer has already entered the panel, there is no trigger hover to suppress.
    suppressedHover = controls.get(activeRoute)?.wrapper.matches(":hover") ? activeRoute : null;
    flyoutOpen = false;
    flyoutFocusUsed = false;
    for (const { button, wrapper } of controls.values()) {
      button.setAttribute("aria-expanded", "false"); wrapper.classList.remove("is-expanded");
    }
    flyout.inert = true;
    flyout.setAttribute("aria-hidden", "true");
    doc.body.classList.remove("header-flyout-open");
    transition(flyout, false, "flyout"); transition(backdrop, false, "backdrop");
  }
  function closeAll(options = {}) { cancelIntent(); closeFlyout(options); closeUtility(options); }
  function openFlyout(route, { focus = false, last = false } = {}) {
    if (disposed || !controls.has(route) || !primary.getClientRects().length) return;
    cancelIntent(); closeUtility();
    const change = flyoutOpen && activeRoute !== route;
    const preservePanelFocus = change && flyout.contains(doc.activeElement);
    if (!flyoutOpen || activeRoute !== route) {
      renderFlyout(route); activeRoute = route;
      for (const [key, { button, wrapper }] of controls) {
        button.setAttribute("aria-expanded", String(key === route)); wrapper.classList.toggle("is-expanded", key === route);
      }
    }
    syncPosition();
    flyout.inert = false; flyout.setAttribute("aria-hidden", "false");
    doc.body.classList.add("header-flyout-open");
    if (!flyoutOpen) { flyout.scrollTop = 0; flyoutFocusUsed = false; transition(flyout, true, "flyout"); transition(backdrop, true, "backdrop"); }
    else if (change && motionAllowed()) {
      content.getAnimations().forEach(animation => animation.cancel());
      content.animate([{ opacity: .45, transform: "translateY(-3px)" }, { opacity: 1, transform: "none" }], { duration: 140, easing: "ease-out" });
    }
    flyoutOpen = true;
    // Replacing focused links can move focus to body. Transfer it synchronously
    // before the focusout check runs, without stealing ordinary pointer focus.
    if (preservePanelFocus && !focus) {
      cancelFocus();
      focusItem(visibleItems(flyout, "a[href]")[0], flyout);
    }
    if (focus) scheduleFocus(flyout, last);
  }
  function openUtility(last = false) {
    if (disposed) return;
    closeFlyout(); cancelFocus();
    utility.inert = false; utility.setAttribute("aria-hidden", "false");
    utility.classList.add("open"); toggle.classList.add("open");
    toggle.setAttribute("aria-expanded", "true"); toggle.setAttribute("aria-label", "关闭平台菜单");
    if (!utilityOpen) transition(utility, true, "utility");
    utilityOpen = true;
    scheduleFocus(utility, last);
  }
  for (const link of primary.querySelectorAll("a[data-route]")) {
    const route = link.dataset.route;
    if (!MENU_CONTENT[route]) continue;
    const wrapper = doc.createElement("div"); wrapper.className = "header-nav-item";
    const button = doc.createElement("button");
    button.type = "button"; button.className = "header-nav-disclosure";
    button.dataset.headerMenu = route;
    button.setAttribute("aria-label", `展开${link.textContent}菜单`);
    button.setAttribute("aria-expanded", "false"); button.setAttribute("aria-controls", "headerMenuFlyout");
    link.before(wrapper); wrapper.append(link, button);
    wrappers.push(wrapper); controls.set(route, { link, button, wrapper });
    listen(wrapper, "pointerenter", event => {
      if (event.pointerType !== "mouse" || !finePointer.matches || suppressedHover === route) return;
      cancelIntent();
      hoverTimer = win.setTimeout(() => { hoverTimer = 0; openFlyout(route); }, 120);
    });
    listen(wrapper, "pointerleave", () => {
      win.clearTimeout(hoverTimer); hoverTimer = 0;
      if (suppressedHover === route) suppressedHover = null;
    });
    listen(button, "click", () => {
      if (flyoutOpen && activeRoute === route) closeFlyout({ restoreFocus: true });
      else { suppressedHover = null; openFlyout(route, { focus: true }); }
    });
    for (const trigger of [link, button]) listen(trigger, "keydown", event => {
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault(); suppressedHover = null;
        openFlyout(route, { focus: true, last: event.key === "ArrowUp" });
      }
    });
    // Native links are not hijacked: modified clicks, new tabs and direct routes remain intact.
    listen(link, "click", () => closeAll());
  }
  listen(root, "pointerenter", () => win.clearTimeout(leaveTimer));
  listen(root, "pointerleave", () => {
    win.clearTimeout(hoverTimer); hoverTimer = 0;
    suppressedHover = null;
    leaveTimer = win.setTimeout(() => closeFlyout(), 100);
  });
  function navigateKeys(node, selector, event) {
    if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
    const items = visibleItems(node, selector);
    if (!items.length) return;
    event.preventDefault();
    const current = items.indexOf(doc.activeElement);
    const index = event.key === "Home" ? 0 : event.key === "End" ? items.length - 1
      : current < 0 ? event.key === "ArrowUp" ? items.length - 1 : 0
        : event.key === "ArrowDown" ? (current + 1) % items.length : (current - 1 + items.length) % items.length;
    focusItem(items[index], node);
  }
  listen(flyout, "keydown", event => navigateKeys(flyout, "a[href]", event));
  listen(flyout, "focusin", () => { flyoutFocusUsed = true; });
  listen(utility, "keydown", event => navigateKeys(utility, '[role="menuitem"]', event));
  listen(toggle, "click", () => utilityOpen ? closeUtility({ restoreFocus: true }) : openUtility());
  listen(toggle, "keydown", event => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") { event.preventDefault(); openUtility(event.key === "ArrowUp"); }
  });
  listen(utility, "click", event => { if (event.target.closest('[role="menuitem"]')) closeUtility(); });
  listen(flyout, "click", event => { if (event.target.closest("a[href]")) closeFlyout(); });
  listen(doc, "pointerdown", event => { if (!root.contains(event.target)) closeAll(); });
  listen(doc, "keydown", event => {
    if (event.key === "Escape" && (flyoutOpen || utilityOpen)) { event.preventDefault(); closeAll({ restoreFocus: true }); }
  });
  listen(root, "focusout", () => {
    win.clearTimeout(focusCheck);
    focusCheck = win.setTimeout(() => {
      if (!utilities.contains(doc.activeElement)) closeUtility();
      if (flyoutFocusUsed && !primary.contains(doc.activeElement) && !flyout.contains(doc.activeElement)) closeFlyout();
      if (!root.contains(doc.activeElement)) closeAll();
    }, 0);
  });
  listen(win, "scroll", () => { if (flyoutOpen) closeFlyout(); }, { passive: true });
  listen(win, "resize", () => {
    syncPosition();
    if (!primary.getClientRects().length) closeFlyout();
  });
  listen(win, "pagehide", () => closeAll());
  const syncMotion = () => { if (!motionAllowed()) for (const record of [...effects.values()]) record.finish(); };
  listen(reduced, "change", syncMotion);
  listen(doc, "visibilitychange", syncMotion);
  const policyObserver = new win.MutationObserver(syncMotion);
  policyObserver.observe(doc.documentElement, { attributes: true, attributeFilter: ["data-motion-mode", "data-motion-effective"] });
  utility.inert = true; utility.setAttribute("aria-hidden", "true");
  const controller = {
    closeAll, closeUtility,
    getState: () => ({ flyout: { phase: flyout.dataset.menuPhase || "closed", route: activeRoute }, utility: { phase: utility.dataset.menuPhase || "closed" }, disposed }),
    dispose() {
      closeAll(); disposed = true; cancelIntent(); cancelFocus(); win.clearTimeout(focusCheck);
      for (const record of [...effects.values()]) record.finish();
      content.getAnimations().forEach(animation => animation.cancel());
      policyObserver.disconnect(); listeners.forEach(remove => remove());
      for (const wrapper of wrappers) { wrapper.before(wrapper.querySelector("a")); wrapper.remove(); }
      delete root._headerNavigation;
    },
  };
  root._headerNavigation = controller;
  return controller;
}
