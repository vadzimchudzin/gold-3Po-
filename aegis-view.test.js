import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { pct, sleeveView, statusView, SLEEVES } from './aegis-view.js';

test('every sleeve of the trader has a title and a schedule', async () => {
  const sleeves = await readFile(new URL('./adapters/aegis/aegis_live/sleeves.py', import.meta.url), 'utf8');
  for (const name of [...sleeves.matchAll(/(?:Timed|RangeBreakout|Williams)\("([a-z_0-9]+)"/g)].map(m => m[1])) {
    assert.ok(SLEEVES[name]?.title && SLEEVES[name]?.schedule, `no label for sleeve ${name}`);
  }
});

test('status labels follow the trader state', () => {
  assert.equal(statusView({}).label, 'ВЫКЛЮЧЕН');
  assert.equal(statusView({ wanted: true, running: true, fresh: true }).label, 'ТОРГУЕТ');
  assert.equal(statusView({ wanted: true, running: true, fresh: false }).label, 'НЕТ СВЯЗИ');
  assert.equal(statusView({ wanted: true, running: true, fresh: true, paused: true }).label, 'ПАУЗА ВХОДОВ');
  assert.equal(statusView({ wanted: true, running: true, fresh: true, status: { halted: 'dd' } }).tone, 'bad');
  assert.equal(statusView({ status: { account: 5, demo: true, server: 'RoboForex-Demo' } }).account, 'ДЕМО · #5 · RoboForex-Demo');
});

test('sleeve rows show positions, armed orders and finished days', () => {
  const rows = sleeveView({
    sleeves: [{ name: 'asia' }, { name: 'ny_orb15' }, { name: 'williams', done: true, placed: true, closed: true }, { name: 'london_30m', done: true, placed: true }],
    positions: [{ sleeve: 'asia', side: 1, lots: 0.4, entry: 4150.2 }],
    orders: [{ sleeve: 'ny_orb15', side: 1 }, { sleeve: 'ny_orb15', side: -1 }]
  });
  assert.deepEqual(rows.map(r => r.tone), ['long', 'armed', 'idle', 'idle']);
  assert.equal(rows[3].state, 'сделка завершена');
  assert.match(rows[0].state, /лонг 0\.40 от 4150\.20/);
  assert.equal(rows[2].state, 'закрыта до завтра');
});

test('percent keeps the sign', () => {
  assert.equal(pct(1.5), '+1,50%'); assert.equal(pct(-2), '−2,00%'); assert.equal(pct(0), '0,00%');
});
