// Stalker swarm picture: a dust cloud of ~2600 dim amber points.
// Asleep it is only a few points. When the swarm wakes the cloud unfurls out of them and drifts
// like a flock: slow rotation, breathing and its own jitter for every point. During a run part of
// the dust streams out to the sources on the ring and back. When the swarm is switched off the
// cloud folds back into the few points. Only paints the scene from swarm-view.js; pauses when
// hidden and honours reduced motion.

export const CLOUD = 2600;
const SEEDS = 3;
const TONES = { ok: '#99ffe4', idle: '#7e7e7e', bad: '#ff8080', up: '#99ffe4', down: '#ff8080', flat: '#e0b070' };
// four brightness steps of one muted amber, so the canvas changes colour only four times a frame
const DUST = ['rgba(205,150,78,.16)', 'rgba(214,158,82,.26)', 'rgba(222,168,92,.38)', 'rgba(236,184,112,.55)'];

function rgba(hex, a) {
  const n = parseInt(hex.slice(1), 16);
  return `rgba(${n >> 16},${(n >> 8) & 255},${n & 255},${a})`;
}
const ease = x => (x <= 0 ? 0 : x >= 1 ? 1 : x * x * (3 - 2 * x));

export function mountSwarm(canvas, { onPress } = {}) {
  const ctx = canvas.getContext('2d');
  const still = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
  let scene = { nodes: [], active: false, busy: false, stalkers: 0, core: { tone: 'flat', value: null } };
  let w = 0, h = 0, raf = 0, visible = true, last = performance.now(), t = 0;
  let grow = 0, busy = 0, stir = 0, spin = 0;

  // every point has a fixed home in a soft elliptic cloud, its own speed, phase and brightness
  const R0 = new Float32Array(CLOUD), A0 = new Float32Array(CLOUD), PH = new Float32Array(CLOUD), SP = new Float32Array(CLOUD);
  const DL = new Float32Array(CLOUD), X = new Float32Array(CLOUD), Y = new Float32Array(CLOUD), SEED = new Uint8Array(CLOUD);
  const OUT = new Uint8Array(CLOUD), BR = new Uint8Array(CLOUD);
  const buckets = [[], [], [], []];
  for (let i = 0; i < CLOUD; i++) {
    const u = Math.random(), v = Math.random();
    R0[i] = Math.min(1.05, Math.sqrt(-2 * Math.log(1 - u * 0.985)) * 0.3);
    A0[i] = v * Math.PI * 2; PH[i] = Math.random() * Math.PI * 2; SP[i] = 0.6 + Math.random() * 0.9;
    SEED[i] = i % SEEDS; DL[i] = Math.random() * 0.45 + (R0[i] * 0.25);
    OUT[i] = Math.random() < 0.4 ? 1 : 0;
    const b = Math.min(3, Math.floor(Math.pow(Math.random(), 1.6) * 4 + (R0[i] < 0.25 ? 0.6 : 0)));
    BR[i] = b; buckets[b].push(i);
  }
  const seeds = Array.from({ length: SEEDS }, (_, i) => ({ p: i * 2.1, x: 0, y: 0 }));

  function size() {
    const r = canvas.getBoundingClientRect();
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    w = Math.max(1, r.width); h = Math.max(1, r.height);
    canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }

  const toward = (v, target, rate, dt) => v + (target - v) * Math.min(1, rate * dt);

  function step(dt, first) {
    t += dt;
    grow = scene.active ? Math.min(1, grow + dt / 2.6) : Math.max(0, grow - dt / 1.8);
    busy = toward(busy, scene.active && scene.busy ? 1 : 0, 1.2, dt);
    stir = Math.max(0, stir - dt * 0.6);
    spin += dt * (0.05 + busy * 0.16 + stir * 0.25);
    for (const s of seeds) { s.x = Math.sin(t * 0.21 + s.p) * 0.06; s.y = Math.cos(t * 0.17 + s.p * 1.3) * 0.05; }
    const cx0 = Math.sin(t * 0.07) * 0.05, cy0 = Math.cos(t * 0.09) * 0.04;
    const nodes = scene.nodes, nn = nodes.length;
    const follow = first ? 1 : Math.min(1, dt * 3.2);
    for (let i = 0; i < CLOUD; i++) {
      const g = ease((grow * 1.45 - DL[i]) / 0.8);
      const s = seeds[SEED[i]];
      if (g <= 0) { X[i] = s.x; Y[i] = s.y; continue; }
      const r = R0[i] * (1 + 0.07 * Math.sin(t * 0.6 + PH[i]) + busy * 0.12);
      const a = A0[i] + spin * (0.45 + 0.55 / (0.35 + R0[i]));
      let tx = cx0 + Math.cos(a) * r * 1.15 + Math.sin(t * SP[i] + PH[i]) * 0.035;
      let ty = cy0 + Math.sin(a) * r * 0.85 + Math.cos(t * SP[i] * 0.8 + PH[i] * 1.7) * 0.03;
      if (busy > 0.01 && nn && OUT[i]) {
        const n = nodes[i % nn];
        const k = busy * ease(0.5 + 0.5 * Math.sin(t * 0.55 * SP[i] + PH[i]));
        tx += (n.x * 0.9 - tx) * k; ty += (n.y * 0.9 - ty) * k;
      }
      tx = s.x + (tx - s.x) * g; ty = s.y + (ty - s.y) * g;
      X[i] += (tx - X[i]) * follow; Y[i] += (ty - Y[i]) * follow;
    }
  }

  function draw() {
    const cx = w / 2, cy = h / 2, R = Math.min(w * 0.34, h * 0.4), sx = R * 1.2, sy = R;
    ctx.clearRect(0, 0, w, h);

    // sources on the ring, quiet so the cloud stays the picture
    for (const n of scene.nodes) {
      const x = cx + n.x * sx, y = cy + n.y * sy;
      const col = scene.active ? TONES[n.tone] : TONES.idle;
      ctx.strokeStyle = rgba(col, 0.75); ctx.lineWidth = 1.2; ctx.fillStyle = '#161616';
      ctx.beginPath(); ctx.arc(x, y, 4, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
      if (n.tone === 'bad') { ctx.beginPath(); ctx.moveTo(x - 2, y - 2); ctx.lineTo(x + 2, y + 2); ctx.moveTo(x + 2, y - 2); ctx.lineTo(x - 2, y + 2); ctx.stroke(); }
      const lx = cx + n.x * sx * 1.1, ly = cy + n.y * sy * 1.12;
      ctx.textAlign = Math.abs(n.x) < 0.2 ? 'center' : n.x > 0 ? 'left' : 'right';
      ctx.textBaseline = Math.abs(n.y) < 0.2 ? 'middle' : n.y > 0 ? 'top' : 'bottom';
      ctx.font = "9px 'DM Mono', monospace"; ctx.fillStyle = n.tone === 'bad' ? rgba(TONES.bad, 0.8) : 'rgba(255,255,255,.5)';
      ctx.fillText(n.label.length > 18 ? `${n.label.slice(0, 17)}…` : n.label, lx, ly);
    }

    // the dust
    if (grow > 0) {
      for (let b = 0; b < 4; b++) {
        ctx.fillStyle = DUST[b];
        const sz = b === 3 ? 1.5 : 1.15;
        for (const i of buckets[b]) ctx.fillRect(cx + X[i] * sx, cy + Y[i] * sy, sz, sz);
      }
    }
    // the few points the cloud grows from
    const seedA = 0.85 - grow * 0.6;
    if (seedA > 0.05) {
      ctx.fillStyle = `rgba(236,184,112,${seedA})`;
      for (const s of seeds) { ctx.beginPath(); ctx.arc(cx + s.x * sx, cy + s.y * sy, 1.8, 0, Math.PI * 2); ctx.fill(); }
    }

    const v = scene.core.value;
    if (grow > 0.6 && v != null) {
      ctx.textAlign = 'center'; ctx.textBaseline = 'middle'; ctx.font = "600 10px 'DM Mono', monospace";
      ctx.fillStyle = rgba(TONES[scene.core.tone], 0.85 * ease((grow - 0.6) / 0.4));
      ctx.fillText(`XAU ${v > 0 ? '+' : ''}${Number(v).toFixed(2)}`, cx, cy + R * 0.62);
    }
    if (!scene.active && grow < 0.2) {
      ctx.textAlign = 'center'; ctx.textBaseline = 'alphabetic'; ctx.font = "10px 'DM Mono', monospace";
      ctx.fillStyle = 'rgba(255,255,255,.38)';
      ctx.fillText(onPress ? 'Рой спит. Нажмите, чтобы поднять облако' : 'Рой спит', cx, cy + R * 0.55);
    }
  }

  let first = true;
  function frame(now) {
    const dt = Math.max(0, Math.min(0.05, (now - last) / 1000)); last = now;
    if (still) { grow = scene.active ? 1 : 0; busy = scene.active && scene.busy ? 1 : 0; step(0, true); }
    else step(dt, first);
    first = false;
    draw();
    const settling = grow > 0 && grow < 1;
    const moving = !still && visible && !document.hidden && (scene.active || settling || grow > 0);
    raf = moving ? requestAnimationFrame(frame) : 0;
  }

  function kick() { if (!raf) { last = performance.now(); raf = requestAnimationFrame(frame); } }
  size();
  new ResizeObserver(() => { size(); kick(); }).observe(canvas);
  if ('IntersectionObserver' in window) new IntersectionObserver(e => { visible = e[0]?.isIntersecting ?? true; kick(); }).observe(canvas);
  document.addEventListener('visibilitychange', kick);
  if (onPress) canvas.addEventListener('click', () => { stir = 1; kick(); onPress(); });
  return {
    set(next) { if (next.busy && !scene.busy) stir = 1; scene = next; kick(); },
    stats: () => ({ points: CLOUD, grow, busy })
  };
}
