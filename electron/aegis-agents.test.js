import test from 'node:test';
import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { existsSync, mkdtempSync, readFileSync, utimesSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { createAegisAgents } from './aegis-agents.js';

function setup() {
  const dir = mkdtempSync(path.join(tmpdir(), 'agents-'));
  const spawned = [], restarts = [], timers = [];
  const trader = { files: { status: path.join(dir, 's.json'), control: path.join(dir, 'c.json'), log: path.join(dir, 't.log') }, restart: r => restarts.push(r) };
  const spawn = (cmd, argv) => {
    const c = new EventEmitter(); c.pid = 7; c.kill = () => c.emit('exit', null);
    spawned.push({ argv, config: JSON.parse(readFileSync(argv[argv.length - 1], 'utf8')) });
    return c;
  };
  const a = createAegisAgents({ command: 'trader', cwd: dir, dataDir: dir, trader, spawn,
    encrypt: s => `E(${s})`, decrypt: s => s.slice(2, -1), setTimer: (f, ms) => timers.push([f, ms]), clearTimer: () => {} });
  return { a, dir, spawned, restarts, timers };
}

test('secrets are stored encrypted and never shown to the window', () => {
  const { a, dir } = setup();
  const st = a.update({ telegramToken: 'T0K', telegramAllowed: '42, 43', modelName: 'm', modelKey: 'K' });
  assert.equal(st.settings.telegramTokenSet, true);
  assert.ok(!JSON.stringify(st).includes('T0K'));
  const file = readFileSync(path.join(dir, 'aegis-agents-settings.json'), 'utf8');
  assert.ok(file.includes('E(T0K)') && !file.includes('"T0K"'));
  a.update({ modelName: 'm2' }); // no key typed: the stored one stays
  assert.equal(a.runConfig().model.api_key, 'K');
  assert.deepEqual(a.runConfig().telegram, { token: 'T0K', allowed: [42, 43] });
  assert.throws(() => a.update({ telegramAllowed: 'abc' }), /Telegram ID/);
});

test('start passes a one-time config and removes it', () => {
  const { a, dir, spawned, timers } = setup();
  a.update({ memoryDir: path.join(dir, 'mem') });
  const st = a.start();
  assert.equal(st.running, true);
  assert.deepEqual(spawned[0].argv.slice(0, 2), ['agents', '--config']);
  assert.equal(spawned[0].config.memory_dir, path.join(dir, 'mem'));
  assert.equal(spawned[0].config.telegram, null);
  timers.find(([, ms]) => ms === 15000)[0]();
  assert.equal(existsSync(path.join(dir, 'aegis-agents-run.json')), false);
  assert.equal(a.stop().running, false);
});

test('a token without a whitelist does not start the bot', () => {
  const { a, spawned } = setup();
  a.update({ telegramToken: 'x' });
  assert.match(a.start().problem, /Telegram ID/);
  assert.equal(spawned.length, 0);
});

test('the repair agent restarts the trader through the restart file', () => {
  const { a, dir, restarts } = setup();
  a.state();
  const f = path.join(dir, 'aegis-restart.json');
  writeFileSync(f, JSON.stringify({ reason: 'repair: stale' }));
  const t = new Date(Date.now() + 5000); utimesSync(f, t, t);
  a.state(); a.state();
  assert.deepEqual(restarts, ['repair: stale']);
});
