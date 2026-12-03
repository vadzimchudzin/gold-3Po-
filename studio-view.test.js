import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { describe, formToSpec, resultView, specToForm } from './studio-view.js';

const dir = new URL('./adapters/aegis/strategies/', import.meta.url);
const files = readdirSync(dir).filter(f => f.endsWith('.json'));

test('every shipped strategy survives the editor unchanged in meaning', () => {
  assert.equal(files.length, 5);
  for (const f of files) {
    const s = JSON.parse(readFileSync(new URL(f, dir), 'utf8'));
    const back = formToSpec(specToForm(s));
    // the editor writes defaults explicitly; reading it again must give the same form
    assert.deepEqual(specToForm(back), specToForm(s), f);
    assert.equal(back.exit_at, s.exit_at);
    assert.deepEqual(back.days, s.days);
    assert.equal(back.entry.type, s.entry.type);
  }
});

test('williams keeps a time-only exit (target 0)', () => {
  const s = JSON.parse(readFileSync(new URL('williams.json', dir), 'utf8'));
  assert.equal(formToSpec(specToForm(s)).target.r, 0);
});

test('market entry without stop is sized by notional', () => {
  const s = JSON.parse(readFileSync(new URL('asia.json', dir), 'utf8'));
  const back = formToSpec(specToForm(s));
  assert.deepEqual(back.sizing, { notional_x: 0.83 });
  assert.equal(back.target, undefined);
});

test('summary line', () => {
  const s = JSON.parse(readFileSync(new URL('ny_orb15.json', dir), 'utf8'));
  assert.match(describe(s), /диапазон 09:30–09:45, пробой в обе стороны · цель 2R · выход 16:00 · риск 0.27%/);
});

test('result view', () => {
  const v = resultView({ return_pct: 33.68, cagr_pct: 18.4, max_dd_pct: 8.79, sharpe: 1.96, trades: 1371,
    win_rate_pct: 42.3, profit_factor: 1.21, end_equity: 13368, by_strategy: { williams: { trades: 120, wins: 57, pnl: 1215.93 } },
    by_year_pct: { 2025: 12.74, 2026: -1 }, curve: [['2025-03-01', 10000], ['2025-03-02', 10010]], from: '2025-03-01T00:00', to: '2026-11-11T18:59' });
  assert.equal(v.stats[0][1], '+33,68%');
  assert.equal(v.strategies[0].pnl, '+$1\u00a0216');
  assert.equal(v.years[1].tone, 'down');
  assert.deepEqual(v.curve, [10000, 10010]);
});
