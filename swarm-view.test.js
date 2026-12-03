import test from 'node:test';
import assert from 'node:assert/strict';
import { feedCheckText, gauge, ratedRows, sourceChips, sourceName, sparkline, swarmScene, swarmStatus } from './swarm-view.js';

const sw = {
  busy: false, seconds: 1.7, count: 4, next_at: '2026-12-03T02:08:00Z',
  sources: { 'news:kitco': { ok: false, n: 0, error: 'HTTPError 404' }, cot: { ok: true, n: 4 }, retail: { ok: true, n: 0 }, 'news:gold_council': { ok: true, n: 9 } },
  rated: [{ title: 'Fed signals cut', impact: 2, why: 'ставки вниз', by: 3 }, { title: 'Dollar jumps', impact: -1, why: 'доллар', by: 1 }],
  history: [{ impact: 0.1 }, { impact: null, tone: null }, { impact: -0.4 }, { impact: 0.6 }]
};

test('the scene puts positioning sources first, keeps them on the unit ring and tints the core', () => {
  const s = swarmScene(sw, { enabled: true, running: true });
  assert.deepEqual(s.nodes.map(n => n.key), ['cot', 'retail', 'news:gold_council', 'news:kitco']);
  for (const n of s.nodes) assert.ok(Math.abs(Math.hypot(n.x, n.y) - 1) < 1e-9);
  assert.deepEqual(s.nodes.map(n => n.tone), ['ok', 'idle', 'ok', 'bad']);
  assert.equal(s.nodes[3].flow, 0);
  assert.equal(s.stalkers, 4);
  assert.deepEqual(s.core, { tone: 'up', value: 0.6 });
});

test('a switched-off swarm or stopped agents draw no stalkers and say why', () => {
  assert.equal(swarmScene(sw, { enabled: false, running: true }).stalkers, 0);
  assert.equal(swarmStatus(sw, { enabled: false, running: true }).text, 'Рой выключен');
  assert.equal(swarmStatus(sw, { enabled: true, running: false }).text, 'Агенты остановлены');
  assert.equal(swarmStatus(null, { enabled: true, running: true }).text, 'Ждёт первого сбора');
});

test('status counts failed sources and the time to the next run', () => {
  const st = swarmStatus(sw, { enabled: true, running: true, now: Date.parse('2026-12-03T01:45:00Z') });
  assert.equal(st.text, 'Работает, 1 с ошибкой');
  assert.match(st.detail, /источников 3\/4/);
  assert.match(st.detail, /следующий через 23 мин/);
  assert.equal(swarmStatus({ ...sw, busy: true }, { enabled: true, running: true }).text, 'Сталкеры собирают…');
  const dead = { sources: { cot: { ok: false }, retail: { ok: false } } };
  assert.equal(swarmStatus(dead, { enabled: true, running: true }).tone, 'down');
});

test('gauge clamps to -2..+2 and names the direction', () => {
  assert.deepEqual(gauge(null), { pct: 0.5, text: '—', word: 'нет оценки', tone: 'flat' });
  assert.equal(gauge(5).pct, 1);
  assert.equal(gauge(-1.2).word, 'сильно вниз');
  assert.equal(gauge(0.05).word, 'нейтрально');
  assert.equal(gauge(0.5).text, '+0.50');
});

test('sparkline breaks at missing points and needs two values', () => {
  const s = sparkline(sw.history, 300, 40);
  assert.equal((s.path.match(/M/g) || []).length, 2);
  assert.equal(s.last, 0.6);
  assert.equal(sparkline([{ impact: 1 }]).path, '');
  assert.ok(sparkline([{ tone: 0.2 }, { tone: -0.1 }]).path.startsWith('M0.0,'));
});

test('rated stories, source chips and feed checks read well', () => {
  const r = ratedRows(sw.rated);
  assert.deepEqual(r[0], { title: 'Fed signals cut', why: 'ставки вниз', by: 'сталкер 3', chip: '+2', tone: 'up' });
  assert.equal(r[1].chip, '−1');
  const chips = sourceChips(sw);
  assert.equal(chips.find(c => c.key === 'news:kitco').title, 'HTTPError 404');
  assert.equal(chips.find(c => c.key === 'retail').text, '0');
  assert.equal(sourceName('news:user_my_feed'), 'my feed');
  assert.equal(feedCheckText([{ ok: false, name: 'kitco', text: 'ошибка 404' }, { ok: true, name: 'inv', text: '9 новостей' }]), '✗ kitco: ошибка 404\n✓ inv: 9 новостей');
  assert.match(feedCheckText([]), /Своих лент нет/);
});
