import test from 'node:test';
import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, utimesSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { createAegisAgents, parseFeeds } from './aegis-agents.js';

function setup(fetch) {
  const dir = mkdtempSync(path.join(tmpdir(), 'agents-'));
  const spawned = [], restarts = [], timers = [];
  const trader = { files: { status: path.join(dir, 's.json'), control: path.join(dir, 'c.json'), log: path.join(dir, 't.log') }, restart: r => restarts.push(r) };
  const spawn = (cmd, argv) => {
    const c = new EventEmitter(); c.pid = 7; c.kill = () => c.emit('exit', null);
    spawned.push({ argv, config: JSON.parse(readFileSync(argv[argv.length - 1], 'utf8')) });
    return c;
  };
  const a = createAegisAgents({ command: 'trader', cwd: dir, dataDir: dir, trader, spawn, fetch,
    strategiesDir: path.join(dir, 'strategies'), shadowDir: path.join(dir, 'shadow'),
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

test('research and stalker settings reach the agents process', () => {
  const { a, dir, spawned } = setup();
  assert.throws(() => a.research(), /запустите/);
  a.update({ researchEvery: '14', demoSessions: '10', stalkers: true, stalkersCount: '6',
    feeds: 'kitco https://www.kitco.com/rss/news.xml', myfxbookEmail: 'me@x.io', myfxbookPassword: 'pw' });
  assert.throws(() => a.update({ demoSessions: '2' }), /от 5 до 60/);
  assert.throws(() => a.update({ feeds: 'file:///etc/passwd' }), /http/);
  a.start();
  const cfg = spawned[0].config;
  assert.deepEqual(cfg.research, { strategies_dir: path.join(dir, 'strategies'), shadow_dir: path.join(dir, 'shadow'),
    bars: null, every_days: 14, demo_sessions: 10, cost: 0.12 });
  assert.deepEqual(cfg.stalkers.feeds, { user_kitco: 'https://www.kitco.com/rss/news.xml' });
  assert.deepEqual(cfg.stalkers.myfxbook, { email: 'me@x.io', password: 'pw' });
  assert.equal(cfg.stalkers.count, 6);
  assert.throws(() => a.research(), /файл истории/);
  a.update({ researchBars: path.join(dir, 'm1.csv') });
  a.research(['asia']);
  assert.deepEqual(JSON.parse(readFileSync(path.join(dir, 'aegis-lab-request.json'), 'utf8')).names, ['asia']);
  assert.ok(!JSON.stringify(a.state()).includes('"pw"'));
});

test('feeds parse', () => {
  assert.deepEqual(parseFeeds('https://a.io/rss\n\n my feed https://b.io/x'), { user_a_io: 'https://a.io/rss', user_my_feed: 'https://b.io/x' });
});

test('swarm: run now needs running agents and the swarm on; toggle switches it and restarts the agents', () => {
  const { a, dir, spawned } = setup();
  assert.throws(() => a.swarmNow(), /запустите/);
  a.start();
  assert.throws(() => a.swarmNow(), /выключен/);
  a.swarmToggle(true);
  assert.equal(a.state().settings.stalkers, true);
  assert.equal(spawned.length, 2, 'the agents restart with the swarm on');
  assert.ok(spawned[1].config.stalkers);
  assert.equal(spawned[1].config.swarm_request, path.join(dir, 'aegis-swarm-request.json'));
  a.swarmNow();
  assert.ok(existsSync(path.join(dir, 'aegis-swarm-request.json')));
  a.swarmToggle(false);
  assert.equal(spawned[2].config.stalkers, null);
});

test('swarm: feed check reports HTTP errors, non-RSS pages, timeouts and item counts', async () => {
  const pages = {
    'https://ok.example/rss': { ok: true, status: 200, text: async () => '<rss><item>a</item><item>b</item></rss>' },
    'https://gone.example/rss': { ok: false, status: 404, text: async () => '' },
    'https://html.example/': { ok: true, status: 200, text: async () => '<html>hi</html>' }
  };
  const fetch = async url => { if (url.includes('down')) throw new Error('ECONNREFUSED'); return pages[url]; };
  const { a } = setup(fetch);
  const r = await a.checkFeeds('good https://ok.example/rss\nkitco https://gone.example/rss\nhtml https://html.example/\nhttps://down.example/x');
  assert.deepEqual(r.map(x => [x.name, x.ok, x.text]), [
    ['good', true, '2 новостей'], ['kitco', false, 'ошибка 404'], ['html', false, 'не RSS: новостей не найдено'],
    ['down_example', false, 'нет связи: ECONNREFUSED']]);
  await assert.rejects(() => a.checkFeeds('bad ftp://x'), /http/);
});

test('voice and repair-source settings reach the agents process; a wrong source folder is refused', () => {
  const { a, dir, spawned } = setup();
  assert.equal(a.runConfig().speech, null, 'no voice address: voice is off');
  assert.throws(() => a.update({ sourceRoot: path.join(dir, 'nope') }), /Папка исходников/);
  const src = path.join(dir, 'aegis'); mkdirSync(path.join(src, 'python', 'aegis_lab'), { recursive: true });
  const st = a.update({ speechUrl: 'https://api.openai.com/v1', speechModel: 'whisper-1', speechKey: 'SK', sourceRoot: src });
  assert.equal(st.settings.speechKeySet, true);
  assert.ok(!JSON.stringify(st).includes('"SK"'));
  a.start();
  const cfg = spawned[0].config;
  assert.deepEqual(cfg.speech, { base_url: 'https://api.openai.com/v1', model: 'whisper-1', api_key: 'SK' });
  assert.deepEqual(cfg.repair, { enabled: true, source_root: src });
});
