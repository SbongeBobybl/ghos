"use strict";

import { motionAllowed, readingProgress, mountAtmosphere } from './motion-runtime.js';
const reduced = window.matchMedia?.('(prefers-reduced-motion: reduce)');
const coarse = window.matchMedia?.('(pointer: coarse)');
const rootElement = document.documentElement;
let manager = null;

export function isResearchMotionEnabled() {
  return motionAllowed({ mode: rootElement.dataset.motionMode, reduced: reduced?.matches, hidden: document.hidden, saveData: navigator.connection?.saveData });
}

function enhanceCanvas(canvas) {
  if (canvas.dataset.decorative === 'true' || canvas.dataset.researchEnhanced === 'true') return;
  canvas.dataset.researchEnhanced = 'true';canvas.tabIndex = 0;
  canvas.setAttribute('aria-label', `${canvas.getAttribute('aria-label') || '科研图表'}；双击或按 Enter 导出 PNG`);
  canvas.title = '双击或按 Enter 导出当前分辨率 PNG';
  const download = () => {
    try { const link = document.createElement('a');link.download = `${(canvas.id || 'scientific-figure').replace(/[^\w-]/g, '-')}.png`;link.href = canvas.toDataURL('image/png');link.click(); } catch { /* optional export */ }
  };
  canvas.addEventListener('dblclick', download);canvas.addEventListener('keydown', (event) => { if (event.key === 'Enter') download(); });
}

function createManager(root) {
  const scroller = document.querySelector('#page-content');
  // The current editorial shell scrolls the document; older shells used this main.
  const usesInnerScroll = /auto|scroll/.test(getComputedStyle(scroller).overflowY);
  const scrollContainer = usesInnerScroll ? scroller : document.scrollingElement;
  const scrollEvents = usesInnerScroll ? scroller : window;
  const seen = new WeakSet(), scenes = new Map(), pending = new Set();
  let atmosphere = null, hero = null, observerFrame = 0, pointerFrame = 0, scrollFrame = 0, pointerTarget = null, pointerPosition = null, route = null;
  const revealObserver = typeof IntersectionObserver === 'function' ? new IntersectionObserver((entries) => {
    for (const entry of entries) { if (!entry.isIntersecting) continue;entry.target.classList.add('is-visible');entry.target.classList.remove('motion-pending');pending.delete(entry.target);revealObserver.unobserve(entry.target); }
  }, { root: usesInnerScroll ? scroller : null, threshold: .06 }) : null;
  const sceneObserver = typeof IntersectionObserver === 'function' ? new IntersectionObserver((entries) => {
    for (const entry of entries) { scenes.set(entry.target, entry.isIntersecting);syncScene(entry.target); }
  }, { root: usesInnerScroll ? scroller : null, threshold: 0 }) : null;
  const pauseSvg = (scene, paused) => scene.querySelectorAll('svg').forEach((svg) => {
    try { if (paused) svg.pauseAnimations?.();else svg.unpauseAnimations?.(); } catch { /* SVG fallback */ }
  });
  function syncScene(scene) {
    const active = isResearchMotionEnabled() && scenes.get(scene) !== false;
    scene.dataset.motionActive = String(active);pauseSvg(scene, !active);
    if (scene === hero) atmosphere?.setEnabled(active);
  }
  function syncPolicy() {
    const enabled = isResearchMotionEnabled();rootElement.dataset.motionEffective = enabled ? 'motion' : 'static';rootElement.dataset.motionSuspended = String(document.hidden);
    if (!enabled) {
      for (const el of pending) { el.classList.remove('motion-pending');el.classList.add('is-visible'); }
      pending.clear();revealObserver?.disconnect();
      root.getAnimations?.({ subtree: true }).forEach((a) => { if (a.effect?.getTiming().iterations !== Infinity) { try { a.finish(); } catch { a.cancel(); } } });
      root.querySelectorAll('[data-mission-tilt]').forEach((el) => { el.style.removeProperty('--scene-x');el.style.removeProperty('--scene-y'); });
    }
    for (const scene of scenes.keys()) syncScene(scene);
    const button = document.querySelector('#motionModeToggle'), isStatic = rootElement.dataset.motionMode === 'static';
    const label = button?.querySelector('[data-motion-label]');
    if (label) label.textContent = isStatic ? '关闭' : reduced?.matches ? '跟随系统' : navigator.connection?.saveData ? '节能暂停' : '开启';
    button?.setAttribute('aria-pressed', String(isStatic));button?.setAttribute('aria-label', isStatic ? '开启动态界面' : '暂停界面动效');
  }
  function updateScroll() {
    scrollFrame = 0;
    rootElement.style.setProperty('--reading-progress', readingProgress(scrollContainer.scrollTop, scrollContainer.scrollHeight, scrollContainer.clientHeight));
    document.body.classList.toggle('has-page-scroll', scrollContainer.scrollTop > 20);
  }
  function enhance(nextRoute) {
    for (const scene of scenes.keys()) if (!root.contains(scene)) { sceneObserver?.unobserve(scene);scenes.delete(scene); }
    for (const el of pending) if (!root.contains(el)) { revealObserver?.unobserve(el);pending.delete(el); }
    const nextHero = root.querySelector('.mission-hero, .editorial-hero');
    if (nextHero !== hero) {
      atmosphere?.destroy();atmosphere = null;hero = nextHero;
      const canvas = hero?.querySelector('[data-decorative="true"]');
      if (canvas) atmosphere = mountAtmosphere(canvas, { enabled: false });
    }
    root.querySelectorAll('[data-motion-scene], .topology-frame, .mission-card').forEach((scene) => {
      if (scenes.has(scene)) return;scenes.set(scene, !sceneObserver);sceneObserver?.observe(scene);syncScene(scene);
    });
    root.querySelectorAll('[data-reveal], .visual-panel, .page-header, .dc-connect-panel, .dc-live-panel, .v249-card, .mts-datahub').forEach((el, index) => {
      if (seen.has(el)) return;seen.add(el);el.style.setProperty('--reveal-delay', `${Math.min(index % 4, 3) * 55}ms`);
      if (isResearchMotionEnabled() && revealObserver) { el.classList.add('motion-pending');pending.add(el);revealObserver.observe(el); } else el.classList.add('is-visible');
    });
    root.querySelectorAll('canvas').forEach(enhanceCanvas);
    if (route !== nextRoute && isResearchMotionEnabled()) {
      root.getAnimations?.().forEach((a) => a.cancel());
      root.animate?.([{ opacity: .55, transform: 'translateY(7px)' }, { opacity: 1, transform: 'none' }], { duration: 280, easing: 'cubic-bezier(.2,.7,.2,1)' });
    }
    route = nextRoute;syncPolicy();updateScroll();
  }
  const mutation = new MutationObserver((records) => {
    if (observerFrame || !records.some((r) => r.addedNodes.length || r.removedNodes.length)) return;
    observerFrame = requestAnimationFrame(() => { observerFrame = 0;enhance(root.dataset.routePage || 'overview'); });
  });
  mutation.observe(root, { childList: true, subtree: true });
  scrollEvents.addEventListener('scroll', () => { if (!scrollFrame) scrollFrame = requestAnimationFrame(updateScroll); }, { passive: true });
  root.addEventListener('pointermove', (event) => {
    if (!isResearchMotionEnabled() || coarse?.matches) return;
    const target = event.target.closest('[data-mission-tilt]');if (!target) return;
    pointerTarget = target;pointerPosition = [event.clientX, event.clientY];if (pointerFrame) return;
    pointerFrame = requestAnimationFrame(() => {
      pointerFrame = 0;if (!pointerTarget?.isConnected || !isResearchMotionEnabled()) return;
      const rect = pointerTarget.getBoundingClientRect();
      pointerTarget.style.setProperty('--scene-x', `${((pointerPosition[0] - rect.left) / rect.width - .5) * 10}px`);
      pointerTarget.style.setProperty('--scene-y', `${((pointerPosition[1] - rect.top) / rect.height - .5) * 7}px`);
    });
  }, { passive: true });
  root.addEventListener('pointerout', (event) => {
    const target = event.target.closest('[data-mission-tilt]');
    if (target && !target.contains(event.relatedTarget)) { target.style.setProperty('--scene-x', '0px');target.style.setProperty('--scene-y', '0px');if (pointerTarget === target) { pointerTarget = null;cancelAnimationFrame(pointerFrame);pointerFrame = 0; } }
  });
  const policyObserver = new MutationObserver(syncPolicy);
  policyObserver.observe(rootElement, { attributes: true, attributeFilter: ['data-motion-mode'] });
  reduced?.addEventListener?.('change', syncPolicy);navigator.connection?.addEventListener?.('change', syncPolicy);document.addEventListener('visibilitychange', syncPolicy);
  window.addEventListener('resize', updateScroll, { passive: true });window.addEventListener('pagehide', () => atmosphere?.setEnabled(false));window.addEventListener('pageshow', syncPolicy);
  return { enhance, syncPolicy };
}

export function enhanceResearchPage(root = document.querySelector('#pageRoot'), route = 'overview') {
  if (!root) return;root.dataset.scienceRoute = route;manager?.enhance(route);
}

export function initializeResearchMotion() {
  if (manager) return;
  let savedMode = 'motion';try { savedMode = localStorage.getItem('platform-motion-mode') === 'static' ? 'static' : 'motion'; } catch { /* privacy mode */ }
  rootElement.dataset.motionMode = savedMode;manager = createManager(document.querySelector('#pageRoot'));
  document.querySelector('#motionModeToggle')?.addEventListener('click', () => {
    const next = rootElement.dataset.motionMode === 'static' ? 'motion' : 'static';rootElement.dataset.motionMode = next;
    try { localStorage.setItem('platform-motion-mode', next); } catch { /* session-only preference */ }
    manager.syncPolicy();
  });
  manager.syncPolicy();
}
