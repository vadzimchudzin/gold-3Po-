// Aegis agents, main-process side: settings, and the agents process (trade memory, Telegram
// operator, repair agent). The process only reads the trader's status and writes the same control
// file as the app's buttons; it can ask for a trader restart through aegis-restart.json.
//
// Secrets (Telegram token, model key) are kept encrypted with the OS key store when available and
// are never sent to the window: the renderer sees only whether each one is set.
import { spawn as nodeSpawn } from 'node:child_process';
import { closeSync, existsSync, mkdirSync, openSync, readFileSync, renameSync, statSync, unlinkSync, writeFileSync } from 'node:fs';
import path from 'node:path';

const SECRETS = ['telegramToken', 'modelKey', 'speechKey', 'myfxbookPassword'];
export const AGENT_DEFAULTS = {
  wanted: false, memoryDir: '', telegramAllowed: '', modelUrl: 'https://openrouter.ai/api/v1', modelName: '',
  speechUrl: '', speechModel: 'whisper-1', repair: true, sourceRoot: '', reportAt: '17:05',
  researchBars: '', researchEvery: '7', demoSessions: '10',
  stalkers: false, stalkersEvery: '30', stalkersCount: '4', feeds: '', myfxbookEmail: ''
};
// setting -> [label, min, max]
const NUMBERS = {
  researchEvery: ['Исследование раз в N дней', 1, 90], demoSessions: ['Проверка на живых данных, сессий', 5, 60],
  stalkersEvery: ['Сталкеры раз в N минут', 5, 1440], stalkersCount: ['Число сталкеров', 1, 16]
};

// "name https://..." or just "https://..." per line -> {name: url}
export function parseFeeds(text) {
  const out = {};
  for (const line of String(text || '').split(/\r?\n/).map(x => x.trim()).filter(Boolean)) {
    const parts = line.split(/\s+/);
    const url = parts[parts.length - 1];
    let u;
    try { u = new URL(url); } catch { throw new Error(`Лента: не адрес — ${url}`); }
    if (!/^https?:$/.test(u.protocol)) throw new Error(`Лента: нужен http(s) — ${url}`);
    const name = (parts.length > 1 ? parts.slice(0, -1).join('_') : u.hostname).replace(/[^\w]+/g, '_').slice(0, 40);
    out[`user_${name}`] = url;
  }
  return out;
}

function readJson(file) { try { return JSON.parse(readFileSync(file, 'utf8')); } catch { return null; } }
function writeJson(file, value) { const tmp = `${file}.tmp`; writeFileSync(tmp, JSON.stringify(value, null, 2)); renameSync(tmp, file); }
const ids = text => String(text || '').split(/[\s,;]+/).filter(Boolean).map(Number).filter(n => Number.isInteger(n) && n > 0);

export function createAegisAgents({ command, args = [], cwd, dataDir, trader, strategiesDir = null, shadowDir = null,
  encrypt = s => s, decrypt = s => s,
  spawn = nodeSpawn, fetch: fetchUrl = globalThis.fetch, log = () => {}, now = () => Date.now(), setTimer = setTimeout, clearTimer = clearTimeout, staleMs = 120_000 }) {
  mkdirSync(path.join(dataDir, 'logs'), { recursive: true });
  const files = {
    settings: path.join(dataDir, 'aegis-agents-settings.json'),
    config: path.join(dataDir, 'aegis-agents-run.json'),
    status: path.join(dataDir, 'aegis-agents.json'),
    restart: path.join(dataDir, 'aegis-restart.json'),
    labRequest: path.join(dataDir, 'aegis-lab-request.json'),
    swarmRequest: path.join(dataDir, 'aegis-swarm-request.json'),
    log: path.join(dataDir, 'logs', 'aegis-agents.log')
  };
  const stored = readJson(files.settings) || {};
  let settings = { ...AGENT_DEFAULTS, ...stored, secrets: stored.secrets || {} };
  if (!settings.memoryDir) settings.memoryDir = path.join(dataDir, 'memory');
  let child = null, problem = '', timer = null, restartSeen = existsSync(files.restart) ? statSync(files.restart).mtimeMs : 0;

  const save = () => writeJson(files.settings, settings);
  const secret = k => { const v = settings.secrets[k]; if (!v) return ''; try { return decrypt(v); } catch { return ''; } };

  function view() {
    const { secrets, ...rest } = settings;
    return { ...rest, ...Object.fromEntries(SECRETS.map(k => [`${k}Set`, Boolean(secrets[k])])) };
  }

  function update(change = {}) {
    // Validate a copy first, so a bad value never sticks in the saved settings.
    const next = { ...settings, secrets: { ...settings.secrets } };
    for (const k of Object.keys(AGENT_DEFAULTS)) {
      if (!(k in change) || k === 'wanted') continue;
      next[k] = typeof AGENT_DEFAULTS[k] === 'boolean' ? change[k] === true : String(change[k] ?? '').trim();
    }
    if (next.reportAt && !/^\d\d:\d\d$/.test(next.reportAt)) throw new Error('Время отчёта: ЧЧ:ММ.');
    if (next.telegramAllowed && !ids(next.telegramAllowed).length) throw new Error('Telegram ID — числа через запятую.');
    for (const [k, [label, lo, hi]] of Object.entries(NUMBERS)) {
      const n = Number(next[k]);
      if (!Number.isFinite(n) || n < lo || n > hi) throw new Error(`${label}: от ${lo} до ${hi}.`);
    }
    parseFeeds(next.feeds);
    if (next.sourceRoot && !existsSync(path.join(next.sourceRoot, 'python', 'aegis_lab')))
      throw new Error('Папка исходников: нужен корень репозитория aegis (в нём есть python/aegis_lab).');
    for (const k of SECRETS) {
      if (typeof change[k] !== 'string') continue;
      if (change[k] === '') delete next.secrets[k];
      else next.secrets[k] = encrypt(change[k].trim());
    }
    settings = next;
    save();
    if (child) { restartAgents(); }
    return state();
  }

  function runConfig() {
    const token = secret('telegramToken');
    return {
      status: trader.files.status, control: trader.files.control, log: trader.files.log, restart: files.restart,
      agents_status: files.status, memory_dir: settings.memoryDir || null, report_at: settings.reportAt,
      telegram: token ? { token, allowed: ids(settings.telegramAllowed) } : null,
      model: settings.modelUrl && settings.modelName ? { base_url: settings.modelUrl, model: settings.modelName, api_key: secret('modelKey') } : null,
      speech: settings.speechUrl ? { base_url: settings.speechUrl, model: settings.speechModel, api_key: secret('speechKey') } : null,
      repair: { enabled: settings.repair, source_root: settings.sourceRoot || null },
      research: strategiesDir ? {
        strategies_dir: strategiesDir, shadow_dir: shadowDir, bars: settings.researchBars || null,
        every_days: Number(settings.researchEvery), demo_sessions: Number(settings.demoSessions), cost: 0.12
      } : null,
      lab_request: files.labRequest,
      swarm_request: files.swarmRequest,
      stalkers: settings.stalkers ? {
        dir: path.join(settings.memoryDir || dataDir, 'sentiment'), every_min: Number(settings.stalkersEvery),
        count: Number(settings.stalkersCount), feeds: parseFeeds(settings.feeds),
        myfxbook: settings.myfxbookEmail && secret('myfxbookPassword') ? { email: settings.myfxbookEmail, password: secret('myfxbookPassword') } : null
      } : null
    };
  }

  function launch() {
    if (child) return;
    const cfg = runConfig();
    if (cfg.telegram && !cfg.telegram.allowed.length) { problem = 'Укажите свой Telegram ID: бот отвечает только людям из списка.'; return; }
    // The config holds secrets in the clear for the child to read once; it is removed right after.
    writeFileSync(files.config, JSON.stringify(cfg), { mode: 0o600 });
    const out = openSync(files.log, 'a');
    try {
      child = spawn(command, [...args, 'agents', '--config', files.config], { cwd, windowsHide: true, stdio: ['ignore', out, out] });
    } catch (error) {
      problem = `Агенты не запустились: ${error?.message || command}`; log(problem); return;
    } finally { try { closeSync(out); } catch { /* closed */ } }
    problem = '';
    log(`agents started pid ${child.pid}`);
    setTimer(() => { try { unlinkSync(files.config); } catch { /* gone */ } }, 15_000);
    const mine = child;
    mine.once('error', error => { problem = `Агенты не запустились: ${error?.message || command}`; });
    mine.once('exit', code => {
      if (child === mine) child = null;
      try { unlinkSync(files.config); } catch { /* gone */ }
      log(`agents exited with ${code}`);
      if (settings.wanted) { problem = `Агенты остановились (код ${code}). Перезапуск через 30 с…`; clearTimer(timer); timer = setTimer(launch, 30_000); }
    });
  }

  // The restart file is watched from the main process too, so it works with the window closed.
  let watch = null;
  function startWatch() { if (watch) return; const loop = () => { watchRestart(); watch = setTimer(loop, 5_000); }; watch = setTimer(loop, 5_000); }

  function kill() { clearTimer(timer); timer = null; if (child) { const c = child; child = null; try { c.kill(); } catch { /* gone */ } } }
  function restartAgents() { kill(); launch(); }

  // The repair agent asks for a trader restart by touching aegis-restart.json.
  function watchRestart() {
    if (!existsSync(files.restart)) return;
    const m = statSync(files.restart).mtimeMs;
    if (m <= restartSeen) return;
    restartSeen = m;
    const reason = readJson(files.restart)?.reason || 'repair agent';
    trader.restart(reason);
  }

  function state() {
    watchRestart();
    const status = readJson(files.status);
    const fresh = Boolean(status?.written) && now() - Date.parse(status.written) < staleMs;
    return { settings: view(), running: Boolean(child), fresh, problem, status: status || null };
  }

  return {
    files, state, update, runConfig,
    resume() { startWatch(); if (settings.wanted) launch(); return state(); },
    start() { settings.wanted = true; save(); startWatch(); launch(); return state(); },
    research(names = []) {
      if (!child) throw new Error('Сначала запустите агентов.');
      if (!settings.researchBars) throw new Error('Выберите файл истории минуток для исследователя.');
      writeJson(files.labRequest, { at: new Date(now()).toISOString(), names: Array.isArray(names) ? names.map(String) : [] });
      return state();
    },
    swarmNow() {
      if (!child) throw new Error('Сначала запустите агентов.');
      if (!settings.stalkers) throw new Error('Рой выключен: включите его.');
      writeJson(files.swarmRequest, { at: new Date(now()).toISOString() });
      return state();
    },
    // Turn the swarm on or off at once; the agents restart with the new setting if they run.
    swarmToggle(on) { return update({ stalkers: on === true }); },
    // Check every feed the person typed (or the saved ones): HTTP status and how many items it gives.
    async checkFeeds(text = settings.feeds) {
      const feeds = parseFeeds(text);
      const one = async ([key, url]) => {
        const name = key.replace(/^user_/, '');
        try {
          const ctl = typeof AbortController === 'function' ? new AbortController() : null;
          const t = ctl ? setTimer(() => ctl.abort(), 15_000) : null;
          const r = await fetchUrl(url, { redirect: 'follow', signal: ctl?.signal, headers: { 'User-Agent': 'Mozilla/5.0 Aegis-stalker' } });
          if (t) clearTimer(t);
          if (!r.ok) return { name, url, ok: false, text: `ошибка ${r.status}` };
          const body = await r.text();
          const items = (body.match(/<item[\s>]/gi) || body.match(/<entry[\s>]/gi) || []).length;
          return items ? { name, url, ok: true, items, text: `${items} новостей` } : { name, url, ok: false, text: 'не RSS: новостей не найдено' };
        } catch (error) {
          return { name, url, ok: false, text: error?.name === 'AbortError' ? 'нет ответа 15 с' : `нет связи: ${error?.message || error}` };
        }
      };
      return Promise.all(Object.entries(feeds).map(one));
    },
    stop() { settings.wanted = false; save(); kill(); return state(); },
    shutdown() { clearTimer(watch); watch = null; kill(); }
  };
}
