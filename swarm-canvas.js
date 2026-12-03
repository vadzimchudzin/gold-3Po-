// Stalker swarm picture: a dust storm around gold. Sources sit on the ring, news flows from them
// to the core, the stalkers circle the core (and fly out to the sources while a run is going).
// Only paints the scene from swarm-view.js; stops when hidden and honours reduced motion.

const TONES = { ok: '#99ffe4', idle: '#7e7e7e', bad: '#ff8080', up: '#99ffe4', down: '#ff8080', flat: '#ffc799' };

function rgba(hex, a) {
  const n = parseInt(hex.slice(1), 16);
  return `rgba(${n >> 16},${(n >> 8) & 255},${n & 255},${a})`;
}

export function mountSwarm(canvas) {
  const ctx = canvas.getContext('2d');
  const still = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
  let scene = { nodes: [], active: false, busy: false, stalkers: 0, core: { tone: 'flat', value: null } };
  let w = 0, h = 0, dpr = 1, raf = 0, visible = true, t0 = performance.now();
  const dust = Array.from({ length: 160 }, (_, i) => ({ a: Math.random() * Math.PI * 2, r: 0.15 + Math.random() * 1.05, s: 0.6 + Math.random(), z: Math.random(), i }));
  let flows = [];

  function size() {
    const r = canvas.getBoundingClientRect();
    dpr = Math.min(2, window.devicePixelRatio || 1);
    w = Math.max(1, r.width); h = Math.max(1, r.height);
    canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }

  function frame(now) {
    const t = (now - t0) / 1000;
    const cx = w / 2, cy = h / 2, R = Math.min(w * 0.36, h * 0.38);
    const P = (x, y, k = 1) => [cx + x * R * k, cy + y * R * k];
    const on = scene.active;
    ctx.clearRect(0, 0, w, h);

    // dust storm: motes on a slow spiral, faster and denser while the stalkers work
    const speed = on ? (scene.busy ? 0.55 : 0.12) : 0;
    for (const d of dust) {
      if (!on && d.i % 3) continue;
      const a = d.a + t * speed * d.s * (1.2 - d.r * 0.5);
      const r = d.r + Math.sin(t * 0.7 + d.i) * 0.03;
      const [x, y] = P(Math.cos(a) * r * 1.25, Math.sin(a) * r * 0.9);
      ctx.fillStyle = on ? rgba(TONES.flat, 0.06 + d.z * (scene.busy ? 0.32 : 0.16)) : 'rgba(160,160,160,.08)';
      ctx.fillRect(x, y, 1 + d.z * 1.4, 1 + d.z * 1.4);
    }

    // ring
    ctx.strokeStyle = 'rgba(165,180,210,.14)'; ctx.setLineDash([2, 5]); ctx.lineWidth = 1;
    ctx.beginPath(); ctx.arc(cx, cy, R, 0, Math.PI * 2); ctx.stroke(); ctx.setLineDash([]);

    // links and flowing news
    for (const n of scene.nodes) {
      const [x, y] = P(n.x, n.y);
      const col = on ? TONES[n.tone] : TONES.idle;
      const g = ctx.createLinearGradient(x, y, cx, cy);
      g.addColorStop(0, rgba(col, n.tone === 'bad' ? 0.25 : 0.35)); g.addColorStop(1, rgba(col, 0.02));
      ctx.strokeStyle = g; ctx.lineWidth = n.tone === 'ok' ? 1.2 : 0.8;
      if (n.tone === 'bad') ctx.setLineDash([3, 4]);
      ctx.beginPath(); ctx.moveTo(x, y); ctx.lineTo(cx, cy); ctx.stroke(); ctx.setLineDash([]);
      if (on && n.flow && !still && Math.random() < n.flow * (scene.busy ? 0.35 : 0.08)) flows.push({ n, p: 0, v: 0.25 + Math.random() * 0.35, wob: Math.random() * 6 });
    }
    flows = flows.filter(f => f.p < 1);
    for (const f of flows) {
      f.p += f.v / 60;
      const k = 1 - f.p;
      const side = Math.sin(f.p * Math.PI) * 0.08 * Math.sin(f.wob);
      const [x, y] = P(f.n.x * k - f.n.y * side, f.n.y * k + f.n.x * side);
      ctx.fillStyle = rgba(TONES.flat, 0.9 * Math.sin(f.p * Math.PI));
      ctx.beginPath(); ctx.arc(x, y, 1.8, 0, Math.PI * 2); ctx.fill();
    }

    // stalkers: bright points with tails; out to the ring and back while busy
    for (let i = 0; i < scene.stalkers; i++) {
      const base = (i / scene.stalkers) * Math.PI * 2;
      for (let tail = 0; tail < 6; tail++) {
        const tt = t - tail * 0.05;
        const a = base + tt * (scene.busy ? 1.1 : 0.45);
        const r = scene.busy ? 0.45 + 0.42 * Math.abs(Math.sin(tt * 0.9 + i)) : 0.42 + 0.04 * Math.sin(tt * 1.3 + i);
        const [x, y] = P(Math.cos(a) * r, Math.sin(a) * r);
        ctx.fillStyle = rgba(TONES.ok, (1 - tail / 6) * 0.85);
        ctx.beginPath(); ctx.arc(x, y, tail ? 1.6 - tail * 0.2 : 2.6, 0, Math.PI * 2); ctx.fill();
      }
    }

    // core: gold, tinted by the stalkers' score
    const core = on ? TONES[scene.core.tone] : TONES.idle;
    const pulse = on ? 1 + Math.sin(t * (scene.busy ? 4 : 1.5)) * 0.06 : 1;
    const cr = Math.max(16, R * 0.17) * pulse;
    const glow = ctx.createRadialGradient(cx, cy, cr * 0.2, cx, cy, cr * 2.6);
    glow.addColorStop(0, rgba(core, 0.45)); glow.addColorStop(1, rgba(core, 0));
    ctx.fillStyle = glow; ctx.beginPath(); ctx.arc(cx, cy, cr * 2.6, 0, Math.PI * 2); ctx.fill();
    ctx.fillStyle = '#161616'; ctx.strokeStyle = rgba(core, 0.9); ctx.lineWidth = 1.5;
    ctx.beginPath(); ctx.arc(cx, cy, cr, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
    ctx.fillStyle = core; ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
    ctx.font = "600 11px 'DM Mono', monospace"; ctx.fillText('XAU', cx, cy - 6);
    const v = scene.core.value;
    ctx.font = "9px 'DM Mono', monospace";
    ctx.fillText(v == null ? '—' : `${v > 0 ? '+' : ''}${Number(v).toFixed(2)}`, cx, cy + 7);

    // source nodes and their names
    for (const n of scene.nodes) {
      const [x, y] = P(n.x, n.y);
      const col = on ? TONES[n.tone] : TONES.idle;
      ctx.fillStyle = '#161616'; ctx.strokeStyle = col; ctx.lineWidth = 1.5;
      ctx.beginPath(); ctx.arc(x, y, 5.5, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
      if (n.tone === 'ok') { ctx.fillStyle = col; ctx.beginPath(); ctx.arc(x, y, 2.4, 0, Math.PI * 2); ctx.fill(); }
      if (n.tone === 'bad') { ctx.beginPath(); ctx.moveTo(x - 2.5, y - 2.5); ctx.lineTo(x + 2.5, y + 2.5); ctx.moveTo(x + 2.5, y - 2.5); ctx.lineTo(x - 2.5, y + 2.5); ctx.stroke(); }
      const [lx, ly] = P(n.x, n.y, 1.13);
      ctx.textAlign = Math.abs(n.x) < 0.2 ? 'center' : n.x > 0 ? 'left' : 'right';
      ctx.textBaseline = Math.abs(n.y) < 0.2 ? 'middle' : n.y > 0 ? 'top' : 'bottom';
      ctx.font = "9px 'DM Mono', monospace"; ctx.fillStyle = n.tone === 'bad' ? TONES.bad : 'rgba(255,255,255,.72)';
      ctx.fillText(n.label.length > 18 ? `${n.label.slice(0, 17)}…` : n.label, lx, ly);
    }
    if (!scene.nodes.length) {
      ctx.fillStyle = 'rgba(255,255,255,.45)'; ctx.font = "10px 'DM Mono', monospace"; ctx.textAlign = 'center';
      ctx.fillText(on ? 'Ждём первый сбор роя…' : 'Рой не работает', cx, cy + R + 4);
    }
    if (on && !still && visible && !document.hidden) raf = requestAnimationFrame(frame); else raf = 0;
  }

  function kick() { if (!raf) raf = requestAnimationFrame(frame); }
  size();
  new ResizeObserver(() => { size(); kick(); }).observe(canvas);
  if ('IntersectionObserver' in window) new IntersectionObserver(e => { visible = e[0]?.isIntersecting ?? true; kick(); }).observe(canvas);
  document.addEventListener('visibilitychange', kick);
  return { set(next) { scene = next; kick(); } };
}
