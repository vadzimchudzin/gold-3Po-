import test from 'node:test';
import assert from 'node:assert/strict';
import { agentsView, formToUpdate } from './agents-view.js';

test('panel state', () => {
  const v = agentsView({ running: true, fresh: true, problem: '', settings: { memoryDir: 'D:/m', telegramTokenSet: true, telegramAllowed: '' , modelName: 'x/y', repair: true },
    status: { faults: [{ kind: 'stale', text: 'нет статуса' }], proposal: 'p', log: ['a', 'b'], memory_stats: { trades: 2, pnl: -5, by_strategy: { asia: { trades: 2, pnl: -5 } } } } });
  assert.equal(v.stats[0][1], 'работают');
  assert.equal(v.stats[2][1], 'нет вашего ID');
  assert.equal(v.stats[3][1], 'y');
  assert.deepEqual(v.memory.map(r => r.text), ['−$5', '−$5']);
  assert.equal(v.problems.length, 2);
  assert.deepEqual(v.log, ['b', 'a']);
});

test('empty secrets are not sent, so a stored key stays', () => {
  assert.deepEqual(formToUpdate({ telegramToken: '', modelKey: 'k', modelName: 'm' }), { modelKey: 'k', modelName: 'm' });
});

test('lab candidates and mood', () => {
  const v = agentsView({ status: { lab: { busy: false, demo_sessions: 10, candidates: {
    ny_orb15: { stage: 'shadow', pick: 'target.r 2.0→2.5', forward: { return_pct: -0.4, sessions: 3 } },
    asia: { stage: 'rejected', pick: 'база', why: 'не прошёл walk-forward' } } },
    mood: { stalker_impact_24h: 0.5, stalker_stories_24h: 12, retail_long_share: 71.4, crowded: ['retail_crowded_long'] } } });
  assert.deepEqual(v.lab.map(r => [r.name, r.stage]), [['asia', 'отклонён'], ['ny_orb15', 'проверка вживую']]);
  assert.equal(v.lab[1].detail, 'target.r 2.0→2.5 · −0.40% за 3/10');
  assert.match(v.mood, /\+0\.50 \(12 новостей\).*71%.*retail_crowded_long/);
  assert.equal(agentsView({}).mood, '');
});
