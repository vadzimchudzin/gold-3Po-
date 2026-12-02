import test from 'node:test';
import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { mkdtempSync, readdirSync, writeFileSync, mkdirSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { createAegisStudio } from './aegis-studio.js';

function fakeSpawn(reply) {
  const calls = [];
  const spawn = (cmd, argv) => {
    calls.push(argv);
    const c = new EventEmitter(); c.stdout = new EventEmitter(); c.stderr = new EventEmitter(); c.kill = () => c.emit('exit', null);
    setImmediate(() => { const r = reply(argv); if (r.err) c.stderr.emit('data', r.err); c.stdout.emit('data', r.out || ''); c.emit('exit', r.code ?? 0); });
    return c;
  };
  return { spawn, calls };
}

function setup(reply) {
  const root = mkdtempSync(path.join(tmpdir(), 'studio-'));
  const defaults = path.join(root, 'defaults'); mkdirSync(defaults);
  writeFileSync(path.join(defaults, 'a.json'), JSON.stringify({ name: 'a', exit_at: '16:00' }));
  const f = fakeSpawn(reply);
  const s = createAegisStudio({ command: 'trader', cwd: root, dataDir: path.join(root, 'data'), defaultsDir: defaults, spawn: f.spawn });
  return { s, f, root };
}

test('first run copies the shipped strategies', () => {
  const { s } = setup(() => ({}));
  assert.deepEqual(s.list().map(x => x.strategy.name), ['a']);
});

test('save is checked by the engine first and refused with its message', async () => {
  const { s, f } = setup(argv => argv.includes('--check')
    ? (JSON.parse(readFileSync(argv[argv.indexOf('--file') + 1], 'utf8')).exit_at ? { out: '{"ok": true}' } : { code: 2, out: '{"error": "exit_at: every strategy needs a time to close"}' })
    : {});
  await assert.rejects(s.save({ strategy: { name: 'b' } }), /exit_at/);
  assert.equal(s.list().length, 1);
  const list = await s.save({ strategy: { name: 'b', exit_at: '16:00' } });
  assert.deepEqual(list.map(x => x.strategy.name), ['a', 'b']);
  assert.equal(f.calls[0][0], 'backtest');
  await assert.rejects(s.save({ strategy: { name: 'a', exit_at: '16:00' }, previous: 'b' }), /уже есть/);
  await s.save({ strategy: { name: 'c', exit_at: '16:00' }, previous: 'b' });
  assert.deepEqual(s.list().map(x => x.strategy.name), ['a', 'c']);
  assert.throws(() => s.remove({ name: '../x' }), /Имя/);
});

test('backtest passes the options and reads the result file', async () => {
  let args;
  const { s, root } = setup(argv => {
    args = argv;
    writeFileSync(argv[argv.indexOf('--json') + 1], JSON.stringify({ return_pct: 5 }));
    return { err: 'progress 0.500\n', out: '{}' };
  });
  const hist = path.join(root, 'm1.csv'); writeFileSync(hist, 'x');
  const r = await s.backtest({ history: hist, cost: '0', from: '2025-01-01', names: ['a'] });
  assert.equal(r.return_pct, 5);
  assert.equal(args[args.indexOf('--cost') + 1], '0');
  assert.equal(args[args.indexOf('--equity') + 1], '10000');
  assert.ok(args.includes('--file') && !args.includes('--strategies'));
  await assert.rejects(s.backtest({ history: path.join(root, 'nope.csv') }), /файл истории/);
});
