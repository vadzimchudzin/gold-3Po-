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
