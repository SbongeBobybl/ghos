/* Dependency-free decoration. No simulation or result data lives here. */
export function motionAllowed({ mode = 'motion', reduced = false, hidden = false, visible = true, saveData = false } = {}) {
  return mode !== 'static' && !reduced && !hidden && visible && !saveData;
}

export function readingProgress(scrollTop, scrollHeight, clientHeight) {
  const range = scrollHeight - clientHeight;
  return range > 0 ? Math.max(0, Math.min(1, scrollTop / range)) : 0;
}

/** One cancellable RAF. Elapsed time is capped after suspension. */
export function createFrameLoop(draw, { request, cancel, fps = 30 } = {}) {
  let frame = 0, running = false, last = null, elapsed = 0;
  const tick = (now) => {
    frame = 0;
    if (!running) return;
    if (last === null || now - last >= 1000 / fps) {
      elapsed += last === null ? 0 : Math.min(now - last, 64);
      last = now;draw(elapsed);
    }
    if (running) frame = request(tick);
  };
  return {
    start() { if (running) return;running = true;last = null;frame = request(tick); },
    stop() { running = false;last = null;if (frame) cancel(frame);frame = 0; },
    get running() { return running; },
  };
}

export function mountAtmosphere(canvas, { enabled = true } = {}) {
  const context = canvas.getContext?.('2d', { alpha: true });
  if (!context) return { setEnabled() {}, destroy() {} };
  let width = 1, height = 1, disposed = false;
  const draw = (time = 0) => {
    if (disposed) return;
    context.clearRect(0, 0, width, height);
    for (let lane = 0; lane < 5; lane++) {
      context.beginPath();
      for (let x = 0; x <= width + 16; x += 16) {
        const y = height * (.37 + lane * .08) + Math.sin(x / width * 5 + time * .00012 + lane * .38) * (18 + lane * 7);
        if (x === 0) context.moveTo(x, y);else context.lineTo(x, y);
      }
      context.strokeStyle = `rgba(132,213,224,${.065 + lane * .012})`;context.lineWidth = .7;context.stroke();
    }
    // Deterministic atmosphere: these particles are NOT measured telemetry.
    for (let i = 0; i < 24; i++) {
      const x = ((i * .6180339 + time * .000009) % 1) * width;
      const y = (.15 + ((i * .38196) % .72)) * height + Math.sin(time * .00035 + i) * 9;
      context.beginPath();context.arc(x, y, i % 5 === 0 ? 1.7 : .8, 0, Math.PI * 2);
      context.fillStyle = i % 3 === 0 ? 'rgba(185,225,203,.4)' : 'rgba(169,207,230,.28)';context.fill();
    }
  };
  const resize = () => {
    const rect = canvas.getBoundingClientRect();width = Math.max(1, rect.width);height = Math.max(1, rect.height);
    const ratio = Math.min(window.devicePixelRatio || 1, 1.5);
    canvas.width = Math.round(width * ratio);canvas.height = Math.round(height * ratio);
    context.setTransform(ratio, 0, 0, ratio, 0, 0);draw();
  };
  const loop = createFrameLoop(draw, { request: window.requestAnimationFrame.bind(window), cancel: window.cancelAnimationFrame.bind(window), fps: 30 });
  const observer = typeof ResizeObserver === 'function' ? new ResizeObserver(resize) : null;
  observer?.observe(canvas);
  if (!observer) window.addEventListener('resize', resize, { passive: true });
  resize();if (enabled) loop.start();
  return {
    setEnabled(value) { if (disposed) return;if (value) loop.start();else { loop.stop();draw(); } },
    destroy() { disposed = true;loop.stop();observer?.disconnect();if (!observer) window.removeEventListener('resize', resize); },
  };
}
