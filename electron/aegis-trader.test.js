import test from 'node:test';
import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { createAegisTrader, traderPath } from './aegis-trader.js';

function harness(extra = {}) {
  const dataDir = mkdtempSync(path.join(tmpdir(), 'aegis-'));
  const spawned = [], timers = [];
  let clock = Date.parse('2026-12-02T10:00:00Z');
  const spawn = (command, args, options) => {
    const child = new EventEmitter();
    child.pid = 1000 + spawned.length;
    child.unref = () => {};
    spawned.push({ command, args, options, child });
    return child;
  };
  const trader = createAegisTrader({
    command: 'aegis-trader.exe', dataDir, spawn, now: () => clock, isAlive: () => false,
    setTimer: (fn, ms) => { timers.push({ fn, ms }); return timers.length; }, clearTimer: () => {}, ...extra
  });
  return { trader, dataDir, spawned, timers, tick: ms => { clock += ms; }, now: () => clock };
}

test('the packaged trader is found in the onedir layout first', () => {
  assert.equal(traderPath('R', p => p.endsWith(path.join('aegis-trader', 'aegis-trader.exe'))), path.join('R', 'aegis-runtime', 'aegis-trader', 'aegis-trader.exe'));
  assert.equal(traderPath('R', p => p === path.join('R', 'aegis-runtime', 'aegis-trader.exe')), path.join('R', 'aegis-runtime', 'aegis-trader.exe'));
});

test('start launches the trader on MT5 with status, control and risk settings', () => {
  const { trader, spawned } = harness();
  trader.start({ scale: 0.5, maxDd: 20, dailyLoss: 2, maxSpread: 1 });
  assert.equal(spawned.length, 1);
  const args = spawned[0].args.join(' ');
  for (const part of ['--broker mt5', '--status', '--control', '--scale 0.5', '--max-dd 20', '--daily-loss 2', '--max-spread 1'])
    assert.ok(args.includes(part), `missing ${part} in ${args}`);
  assert.ok(!args.includes('--allow-real'), 'real accounts must be opt-in');
  assert.equal(spawned[0].options.detached, true, 'the trader must outlive the window');
  trader.start({});
  assert.equal(spawned.length, 1, 'a running trader is not started twice');
});

test('scale is clamped and real trading needs an explicit yes', () => {
  const { trader, spawned } = harness();
  trader.start({ scale: 50, allowReal: true });
  assert.ok(spawned[0].args.join(' ').includes('--scale 3'));
  assert.ok(spawned[0].args.includes('--allow-real'));
});

test('a crashed trader is restarted with backoff while it is wanted', () => {
  const { trader, spawned, timers } = harness();
  trader.start();
  spawned[0].child.emit('exit', 1);
  assert.equal(timers.at(-1).ms, 5000);
  timers.at(-1).fn();
  assert.equal(spawned.length, 2);
  spawned[1].child.emit('exit', 1);
  assert.equal(timers.at(-1).ms, 15000);
  assert.match(trader.state().problem, /Перезапуск/);
});

test('a real account without permission stops the restarts and says why', () => {
  const { trader, spawned, timers, dataDir } = harness();
  trader.start();
  writeFileSync(path.join(dataDir, 'logs', 'aegis-trader.log'), 'account #1 on X is not a demo account; pass --allow-real\n');
  const before = timers.length;
  spawned[0].child.emit('exit', 1);
  assert.equal(timers.length, before, 'no restart');
  const s = trader.state();
  assert.equal(s.wanted, false);
  assert.match(s.problem, /реальный/);
});

test('commands reach the trader through the control file with a new sequence each time', () => {
  const { trader, dataDir } = harness();
  trader.start();
  const read = () => JSON.parse(readFileSync(path.join(dataDir, 'aegis-control.json'), 'utf8'));
  const first = read();
  assert.equal(first.stop, undefined);
  trader.pause(true);
  assert.equal(read().paused, true);
  trader.flatten();
  const f = read();
  assert.equal(f.flatten, true); assert.equal(f.paused, true); assert.ok(f.seq > first.seq);
  trader.resetHalt();
  assert.equal(read().reset_halt, true); assert.equal(read().flatten, undefined, 'one-shot commands are not repeated');
});

test('a pause sent from Telegram is kept by the app and never undone by its next command', () => {
  const { trader, dataDir, spawned } = harness();
  const file = path.join(dataDir, 'aegis-control.json');
  const read = () => JSON.parse(readFileSync(file, 'utf8'));
  trader.start();
  const tg = { ...read(), paused: true, seq: Date.now() * 2, by: 'telegram' };
  writeFileSync(file, JSON.stringify(tg));
  assert.equal(trader.state().paused, true, 'the app shows the pause');
  trader.flatten();
  assert.equal(read().paused, true); assert.equal(read().flatten, true); assert.ok(read().seq > tg.seq);
  trader.restart('test');
  assert.equal(read().paused, true);
  spawned[0].child.emit('exit', 0);
  // Simulate the next app process launch. `start` resets one-shot commands but preserves pause.
  spawned[0].child.removeAllListeners();
  trader.pause(false);
  assert.equal(read().paused, false);
});

test('stop asks the trader to finish its minute and does not restart it', () => {
  const { trader, spawned, timers, dataDir } = harness();
  trader.start();
  trader.stop();
  assert.equal(JSON.parse(readFileSync(path.join(dataDir, 'aegis-control.json'), 'utf8')).stop, true);
  const before = timers.length;
  spawned[0].child.emit('exit', 0);
  assert.equal(timers.length, before);
  assert.equal(trader.state().wanted, false);
});

test('status freshness comes from the file the trader writes', () => {
  const { trader, dataDir, tick, now } = harness();
  trader.start();
  writeFileSync(path.join(dataDir, 'aegis-status.json'), JSON.stringify({ written: new Date(now()).toISOString(), equity: 50000, problems: [] }));
  let s = trader.state();
  assert.equal(s.running, true); assert.equal(s.fresh, true); assert.equal(s.status.equity, 50000);
  tick(200_000);
  s = trader.state();
  assert.equal(s.fresh, false);
});

test('the choice to run survives an app restart', () => {
  const first = harness();
  first.trader.start({ scale: 0.7 });
  const again = createAegisTrader({ command: 'x', dataDir: first.dataDir, spawn: (...a) => { const c = new EventEmitter(); c.pid = 7; c.unref = () => {}; again.calls = (again.calls || 0) + 1; return c; }, isAlive: () => false, setTimer: () => 1, clearTimer: () => {} });
  const s = again.resume();
  assert.equal(s.prefs.scale, 0.7);
  assert.equal(s.wanted, true);
});
