/*
 * Decorative wind streamlines for the home stage.
 *
 * Dependency-free WebGL1. Particles are advected through an analytic,
 * divergence-free flow (uniform wind + potential flow around the dial +
 * a few sinusoidal stream-function eddies) and leave fading trails in a
 * ping-pong framebuffer (graphite ink on paper in the light scheme, light on
 * night sky in the dark theme). Nothing here is weather data, telemetry or a
 * computed result: it is optical atmosphere only, like hero-atmosphere.js.
 */
import { createFrameLoop } from './motion-runtime.js';

const FADE = 0.952;
const QUAD = new Float32Array([-1, -1, 1, -1, -1, 1, -1, 1, 1, -1, 1, 1]);

const VERT_QUAD = `attribute vec2 aPos;varying vec2 vUv;void main(){vUv=aPos*.5+.5;gl_Position=vec4(aPos,0.,1.);}`;

const FRAG_FADE = `precision mediump float;uniform sampler2D uPrev;uniform float uFade;varying vec2 vUv;
void main(){vec4 c=texture2D(uPrev,vUv);gl_FragColor=vec4(max(c.rgb*uFade-vec3(.0025),0.),1.);}`;

const VERT_LINE = `attribute vec3 aSeg;uniform vec2 uRes;uniform float uGain;varying float vA;
void main(){vA=aSeg.z*uGain;vec2 p=aSeg.xy/uRes*2.-1.;gl_Position=vec4(p.x,-p.y,0.,1.);}`;

const FRAG_LINE = `precision mediump float;varying float vA;void main(){gl_FragColor=vec4(vec3(vA),1.);}`;

// Sky, sunrise/sunset tint and the dial halo are composited here so the stage
// background follows the replay hour without touching the DOM.
// uDark = 0: daylight paper with graphite streamlines (default, light scheme).
// uDark = 1: night sky with luminous streamlines (platform dark theme).
const FRAG_COMPOSITE = `precision mediump float;
uniform sampler2D uTrail;uniform vec2 uRes;uniform float uTime,uSun,uDawn,uRadius,uDark;uniform vec2 uCenter;
varying vec2 vUv;
float hash(vec2 p){return fract(sin(dot(p,vec2(12.9898,78.233)))*43758.5453);}
void main(){
  vec2 px=vUv*uRes;float y=vUv.y;
  float d=length(px-uCenter)/max(uRadius,1.);
  float t=texture2D(uTrail,vUv).r;
  vec2 q=vUv-.5;
  float grain=(hash(px+fract(uTime*.37)*91.)-.5);
  // daylight paper
  vec3 paperTop=vec3(.972,.976,.969),paperLow=vec3(.925,.937,.933);
  vec3 day=mix(paperLow,paperTop,smoothstep(0.,.75,y));
  day=mix(day,vec3(.985,.955,.925),uDawn*.55*exp(-y*3.2));
  day=mix(day,vec3(.93,.955,.975),uSun*.35*exp(-y*1.6));
  day-=vec3(.020,.012,.004)*exp(-pow(d-1.02,2.)*10.);
  day=mix(day,vec3(1.),.35*(1.-smoothstep(0.,1.02,d)));
  vec3 ink=mix(vec3(.38,.47,.56),vec3(.10,.16,.24),smoothstep(.15,.9,t));
  day=mix(day,ink,clamp(t*.5,0.,.55));
  day*=1.-dot(q,q)*.10;
  day+=grain*.010;
  // night sky
  vec3 top=vec3(.016,.035,.082),mid=vec3(.031,.071,.149);
  vec3 hor=mix(vec3(.060,.105,.205),vec3(.170,.255,.380),uSun);
  vec3 night=mix(hor,mid,smoothstep(0.,.48,y));
  night=mix(night,top,smoothstep(.48,1.,y));
  night+=vec3(.92,.40,.30)*uDawn*.20*exp(-y*4.5);
  night+=vec3(.36,.56,.78)*uSun*.09*exp(-y*2.2);
  night+=vec3(.22,.62,.78)*.075*exp(-pow(d-1.02,2.)*9.);
  night+=vec3(.10,.20,.34)*.10*(1.-smoothstep(0.,1.05,d));
  night+=mix(vec3(.16,.50,.70),vec3(.86,.95,1.),smoothstep(.12,.85,t))*t*.85;
  night*=1.-dot(q,q)*.62;
  night+=grain*.016;
  gl_FragColor=vec4(mix(day,night,uDark),1.);
}`;

function compile(gl, type, source) {
  const shader = gl.createShader(type);
  gl.shaderSource(shader, source);
  gl.compileShader(shader);
  if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) {
    const log = gl.getShaderInfoLog(shader);
    gl.deleteShader(shader);
    throw new Error(`wind-field shader: ${log}`);
  }
  return shader;
}

function program(gl, vert, frag) {
  const p = gl.createProgram();
  const vs = compile(gl, gl.VERTEX_SHADER, vert), fs = compile(gl, gl.FRAGMENT_SHADER, frag);
  gl.attachShader(p, vs); gl.attachShader(p, fs); gl.linkProgram(p);
  gl.deleteShader(vs); gl.deleteShader(fs);
  if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error('wind-field link failed');
  const uniforms = {}, count = gl.getProgramParameter(p, gl.ACTIVE_UNIFORMS);
  for (let i = 0; i < count; i++) { const info = gl.getActiveUniform(p, i); uniforms[info.name] = gl.getUniformLocation(p, info.name); }
  return { p, u: uniforms };
}

/** Daylight and twilight weights for a replay hour (0–24). Pure, testable. */
export function skyForHour(hour) {
  const h = ((Number(hour) % 24) + 24) % 24;
  const sun = Math.max(0, Math.sin(((h - 6) / 12) * Math.PI));
  const dawn = Math.exp(-((h - 6.4) ** 2) / 1.6) + Math.exp(-((h - 18.2) ** 2) / 1.6);
  return { sun, dawn: Math.min(1, dawn) };
}

/**
 * Flow velocity (px per 60 Hz frame). Uniform wind U along +x, deflected by
 * an ideal-flow cylinder (the dial) and stirred by stream-function eddies.
 * Divergence-free by construction, so streamlines never pile up.
 */
export function flowAt(x, y, t, field, out = new Float64Array(2)) {
  const { U, cx, cy, R, eddies, vortex } = field;
  let u = U, v = 0;
  const dx = x - cx, dy = y - cy, r2 = dx * dx + dy * dy, R2 = R * R;
  if (r2 > 1) {
    const r4 = r2 * r2;
    u = U * (1 - R2 * (dx * dx - dy * dy) / r4);
    v = -U * (2 * R2 * dx * dy / r4);
  }
  for (let i = 0; i < eddies.length; i++) {
    const e = eddies[i];
    const c = Math.cos(e.kx * x + e.ky * y + e.w * t + e.phase) * e.a;
    u += e.ky * c; v -= e.kx * c;
  }
  if (vortex && vortex.strength > 0.001) {
    // Lamb–Oseen-like swirl: peak tangential speed ≈ 2.4 px/frame at r = √core.
    const px = x - vortex.x, py = y - vortex.y, d2 = px * px + py * py + vortex.core;
    const s = vortex.strength * 2.4 * 2 * Math.sqrt(vortex.core) / d2;
    u += -py * s; v += px * s;
  }
  out[0] = u; out[1] = v;
  return out;
}

export function mountWindField(canvas, { getObstacle = () => null, maxRatio = 1.25, theme = 'light' } = {}) {
  const dark = theme === 'dark' ? 1 : 0;
  let gl = null;
  try {
    gl = canvas.getContext('webgl', { alpha: false, antialias: false, depth: false, stencil: false, premultipliedAlpha: false, preserveDrawingBuffer: false, powerPreference: 'high-performance' });
  } catch { gl = null; }
  if (!gl) return null;

  let fade, line, composite;
  try {
    fade = program(gl, VERT_QUAD, FRAG_FADE);
    line = program(gl, VERT_LINE, FRAG_LINE);
    composite = program(gl, VERT_QUAD, FRAG_COMPOSITE);
  } catch (error) {
    console.warn(error);
    return null;
  }

  const quadBuffer = gl.createBuffer();
  gl.bindBuffer(gl.ARRAY_BUFFER, quadBuffer);
  gl.bufferData(gl.ARRAY_BUFFER, QUAD, gl.STATIC_DRAW);
  const lineBuffer = gl.createBuffer();

  let width = 1, height = 1, ratio = 1, targets = [], current = 0, disposed = false, lost = false;
  let count = 0, pos, prev, age, life, segments;
  let hour = 0, sky = skyForHour(0), time = 0;
  const pointer = { x: 0, y: 0, targetStrength: 0, strength: 0 };
  const scratch = new Float64Array(2);
  const eddies = [
    { a: 26, kx: 0.0042, ky: 0.0061, w: 0.0021, phase: 0.4 },
    { a: 18, kx: -0.0071, ky: 0.0049, w: -0.0016, phase: 2.1 },
    { a: 9, kx: 0.0123, ky: -0.0089, w: 0.0034, phase: 4.2 },
    { a: 5, kx: -0.0164, ky: -0.0131, w: 0.0047, phase: 1.3 },
  ];

  function makeTarget() {
    const tex = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, tex);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, canvas.width, canvas.height, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
    const fb = gl.createFramebuffer();
    gl.bindFramebuffer(gl.FRAMEBUFFER, fb);
    gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, tex, 0);
    gl.clearColor(0, 0, 0, 1); gl.clear(gl.COLOR_BUFFER_BIT);
    return { tex, fb };
  }

  function releaseTargets() {
    for (const t of targets) { gl.deleteTexture(t.tex); gl.deleteFramebuffer(t.fb); }
    targets = [];
  }

  function spawn(i, anywhere = true, o = null) {
    let x = 0, y = 0;
    for (let tries = 0; tries < 6; tries++) {
      x = anywhere ? Math.random() * width : -8 - Math.random() * 40;
      y = Math.random() * height;
      // Never start inside the dial: the ideal-flow field is singular there.
      if (!o || (x - o.cx) ** 2 + (y - o.cy) ** 2 > (o.R * 1.12) ** 2) break;
    }
    pos[i * 2] = x;
    pos[i * 2 + 1] = y;
    prev[i * 2] = pos[i * 2]; prev[i * 2 + 1] = pos[i * 2 + 1];
    age[i] = anywhere ? Math.floor(Math.random() * 120) : 0;
    life[i] = 90 + Math.random() * 170;
  }

  function resize() {
    if (disposed || lost) return;
    const rect = canvas.getBoundingClientRect();
    width = Math.max(1, rect.width); height = Math.max(1, rect.height);
    ratio = Math.min(window.devicePixelRatio || 1, maxRatio);
    canvas.width = Math.max(1, Math.round(width * ratio));
    canvas.height = Math.max(1, Math.round(height * ratio));
    releaseTargets();
    targets = [makeTarget(), makeTarget()];
    count = Math.round(Math.min(7000, Math.max(1400, (width * height) / 230)));
    pos = new Float32Array(count * 2); prev = new Float32Array(count * 2);
    age = new Float32Array(count); life = new Float32Array(count);
    segments = new Float32Array(count * 6);
    const o = obstacle();
    for (let i = 0; i < count; i++) spawn(i, true, o);
    gl.bindBuffer(gl.ARRAY_BUFFER, lineBuffer);
    gl.bufferData(gl.ARRAY_BUFFER, segments.byteLength, gl.DYNAMIC_DRAW);
  }

  function obstacle() {
    const o = getObstacle?.();
    if (!o || !Number.isFinite(o.x)) return { cx: width * 0.66, cy: height * 0.5, R: Math.min(width, height) * 0.33 };
    return { cx: o.x, cy: o.y, R: o.r };
  }

  function step(dtFrames) {
    const o = obstacle();
    pointer.strength += (pointer.targetStrength - pointer.strength) * 0.06;
    const field = { U: 1.15, cx: o.cx, cy: o.cy, R: o.R * 1.06, eddies, vortex: { x: pointer.x, y: pointer.y, strength: pointer.strength, core: 5200 } };
    const inner = (o.R * 0.98) ** 2;
    for (let i = 0; i < count; i++) {
      const j = i * 2;
      let x = pos[j], y = pos[j + 1];
      prev[j] = x; prev[j + 1] = y;
      flowAt(x, y, time, field, scratch);
      let u = scratch[0], v = scratch[1];
      const raw = Math.hypot(u, v);
      if (raw > 4) { u *= 4 / raw; v *= 4 / raw; }
      x += u * dtFrames; y += v * dtFrames;
      pos[j] = x; pos[j + 1] = y;
      age[i] += dtFrames;
      const ddx = x - o.cx, ddy = y - o.cy;
      const k = i * 6;
      const speed = Math.hypot(u, v);
      const fadeIn = Math.min(1, age[i] / 18), fadeOut = Math.min(1, (life[i] - age[i]) / 24);
      const alpha = Math.max(0, Math.min(0.62, 0.07 + speed * 0.19)) * fadeIn * Math.max(0, fadeOut);
      segments[k] = prev[j]; segments[k + 1] = prev[j + 1]; segments[k + 2] = alpha;
      segments[k + 3] = x; segments[k + 4] = y; segments[k + 5] = alpha;
      if (age[i] > life[i] || x > width + 10 || x < -60 || y < -10 || y > height + 10 || ddx * ddx + ddy * ddy < inner) {
        spawn(i, Math.random() < 0.55, o);
        segments[k + 2] = 0; segments[k + 5] = 0;
      }
    }
    return o;
  }

  function bindQuad(prog) {
    gl.bindBuffer(gl.ARRAY_BUFFER, quadBuffer);
    const loc = gl.getAttribLocation(prog.p, 'aPos');
    gl.enableVertexAttribArray(loc);
    gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
    return loc;
  }

  function fadePass(src, dst) {
    gl.bindFramebuffer(gl.FRAMEBUFFER, dst.fb);
    gl.useProgram(fade.p);
    const qa = bindQuad(fade);
    gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, src.tex);
    gl.uniform1i(fade.u.uPrev, 0); gl.uniform1f(fade.u.uFade, FADE);
    gl.drawArrays(gl.TRIANGLES, 0, 6);
    gl.disableVertexAttribArray(qa);
  }

  function linePass(dst, gain) {
    gl.bindFramebuffer(gl.FRAMEBUFFER, dst.fb);
    gl.enable(gl.BLEND); gl.blendFunc(gl.ONE, gl.ONE);
    gl.useProgram(line.p);
    gl.bindBuffer(gl.ARRAY_BUFFER, lineBuffer);
    gl.bufferSubData(gl.ARRAY_BUFFER, 0, segments);
    const la = gl.getAttribLocation(line.p, 'aSeg');
    gl.enableVertexAttribArray(la);
    gl.vertexAttribPointer(la, 3, gl.FLOAT, false, 0, 0);
    gl.uniform2f(line.u.uRes, width, height);
    gl.uniform1f(line.u.uGain, gain);
    gl.drawArrays(gl.LINES, 0, count * 2);
    gl.disableVertexAttribArray(la);
    gl.disable(gl.BLEND);
  }

  function compositePass(src, o) {
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    gl.useProgram(composite.p);
    const ca = bindQuad(composite);
    gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, src.tex);
    gl.uniform1i(composite.u.uTrail, 0);
    gl.uniform2f(composite.u.uRes, canvas.width, canvas.height);
    gl.uniform1f(composite.u.uTime, time / 60);
    gl.uniform1f(composite.u.uSun, sky.sun);
    gl.uniform1f(composite.u.uDawn, sky.dawn);
    gl.uniform2f(composite.u.uCenter, o.cx * ratio, (height - o.cy) * ratio);
    gl.uniform1f(composite.u.uRadius, o.R * ratio);
    gl.uniform1f(composite.u.uDark, dark);
    gl.drawArrays(gl.TRIANGLES, 0, 6);
    gl.disableVertexAttribArray(ca);
  }

  function render(o) {
    const src = targets[current], dst = targets[1 - current];
    gl.viewport(0, 0, canvas.width, canvas.height);
    gl.disable(gl.BLEND);
    fadePass(src, dst);
    linePass(dst, 1);
    compositePass(dst, o);
    current = 1 - current;
  }

  let lastElapsed = 0;
  const draw = (elapsed) => {
    if (disposed || lost) return;
    const dt = Math.min(3, Math.max(0.25, (elapsed - lastElapsed) / (1000 / 60)));
    lastElapsed = elapsed; time += dt;
    render(step(dt));
  };

  // Static mode still shows streamlines: integrate ~70 steps into one target with
  // the trail decay folded into each step's gain, then composite once.
  let frozen = false;
  function freeze() {
    if (disposed || lost || frozen) return;
    frozen = true;
    const dst = targets[current];
    gl.viewport(0, 0, canvas.width, canvas.height);
    gl.bindFramebuffer(gl.FRAMEBUFFER, dst.fb);
    gl.clearColor(0, 0, 0, 1); gl.clear(gl.COLOR_BUFFER_BIT);
    const steps = 70;
    let o = obstacle();
    for (let k = 0; k < steps; k++) {
      time += 1; o = step(1);
      linePass(dst, Math.pow(FADE, steps - 1 - k));
    }
    compositePass(dst, o);
  }

  const loop = createFrameLoop(draw, { request: window.requestAnimationFrame.bind(window), cancel: window.cancelAnimationFrame.bind(window), fps: 60 });
  let wantFrozen = false;
  const observer = typeof ResizeObserver === 'function' ? new ResizeObserver(() => { resize(); frozen = false; if (!loop.running && wantFrozen) freeze(); }) : null;
  observer?.observe(canvas);
  const onLost = (event) => { event.preventDefault(); lost = true; loop.stop(); canvas.dataset.windField = 'lost'; };
  canvas.addEventListener('webglcontextlost', onLost);
  resize();
  canvas.dataset.windField = 'ready';

  return {
    /** Run the animation, or pause on the current frame (off-screen, hidden tab). */
    setEnabled(value) {
      if (disposed || lost) return;
      if (value) { wantFrozen = false; frozen = false; lastElapsed = 0; loop.start(); } else loop.stop();
    },
    /** Static/reduced motion: stop and show one settled frame (drawn once). */
    freeze() {
      if (disposed || lost) return;
      loop.stop(); wantFrozen = true; freeze();
    },
    setHour(value) { hour = Number(value) || 0; sky = skyForHour(hour); },
    setPointer(x, y, active) { pointer.x = x; pointer.y = y; pointer.targetStrength = active ? 1 : 0; },
    destroy() {
      if (disposed) return;
      disposed = true; loop.stop(); observer?.disconnect();
      canvas.removeEventListener('webglcontextlost', onLost);
      if (!lost) {
        releaseTargets();
        gl.deleteBuffer(quadBuffer); gl.deleteBuffer(lineBuffer);
        gl.deleteProgram(fade.p); gl.deleteProgram(line.p); gl.deleteProgram(composite.p);
        // Re-renders create a new canvas; free this context now instead of waiting for GC.
        gl.getExtension('WEBGL_lose_context')?.loseContext();
      }
    },
    get running() { return loop.running; },
  };
}
