import test from 'node:test';
import assert from 'node:assert/strict';

// A fake browser: no-op 2D context that counts dust points, manual animation frames.
let frame = null, now = performance.now();
globalThis.window = { matchMedia: () => ({ matches: false }), devicePixelRatio: 1 };
globalThis.requestAnimationFrame = f => { frame = f; return 1; };
globalThis.ResizeObserver = class { observe() {} };
globalThis.document = { hidden: false, addEventListener() {} };
let dots = 0;
const ctx = new Proxy({ fillRect: () => { dots++; } }, { get: (o, k) => (k in o ? o[k] : () => {}), set: (o, k, v) => { o[k] = v; return true; } });
const clicks = [];
const canvas = { getContext: () => ctx, getBoundingClientRect: () => ({ width: 700, height: 340 }), addEventListener: (e, f) => clicks.push(f) };
const { CLOUD, mountSwarm } = await import('./swarm-canvas.js');
const run = n => { for (let i = 0; i < n && frame; i++) { const f = frame; frame = null; dots = 0; now += 16; f(now); } };
const scene = (active, busy = false) => ({ nodes: [{ x: 1, y: 0, tone: 'ok', label: 'cot' }], active, busy, stalkers: 4, core: { tone: 'up', value: 0.5 } });

test('the cloud has 2000-3000 points, sleeps as a few points and unfolds on wake', () => {
  assert.ok(CLOUD >= 2000 && CLOUD <= 3000);
  let pressed = 0;
  const s = mountSwarm(canvas, { onPress: () => pressed++ });
  s.set(scene(false)); run(3);
  assert.equal(s.stats().grow, 0); assert.equal(dots, 0, 'asleep: no dust, only the seed points');
  assert.equal(frame, null, 'asleep: the animation stops');
  s.set(scene(true)); run(260);
  assert.equal(s.stats().grow, 1); assert.equal(dots, CLOUD);
  s.set(scene(true, true)); run(200);
  assert.ok(s.stats().busy > 0.9, 'a run stirs the cloud');
  s.set(scene(false)); run(200);
  assert.equal(s.stats().grow, 0, 'switched off: the cloud folds back');
  assert.equal(frame, null);
  clicks[0](); assert.equal(pressed, 1);
});
