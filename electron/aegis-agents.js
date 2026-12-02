// Aegis agents, main-process side: settings, and the agents process (trade memory, Telegram
// operator, repair agent). The process only reads the trader's status and writes the same control
// file as the app's buttons; it can ask for a trader restart through aegis-restart.json.
//
// Secrets (Telegram token, model key) are kept encrypted with the OS key store when available and
// are never sent to the window: the renderer sees only whether each one is set.
import { spawn as nodeSpawn } from 'node:child_process';
import { closeSync, existsSync, mkdirSync, openSync, readFileSync, renameSync, statSync, unlinkSync, writeFileSync } from 'node:fs';
import path from 'node:path';

const SECRETS = ['telegramToken', 'modelKey', 'speechKey'];
export const AGENT_DEFAULTS = {
  wanted: false, memoryDir: '', telegramAllowed: '', modelUrl: 'https://openrouter.ai/api/v1', modelName: '',
  speechUrl: '', speechModel: 'whisper-1', repair: true, sourceRoot: '', reportAt: '17:05'
};

function readJson(file) { try { return JSON.parse(readFileSync(file, 'utf8')); } catch { return null; } }
function writeJson(file, value) { const tmp = `${file}.tmp`; writeFileSync(tmp, JSON.stringify(value, null, 2)); renameSync(tmp, file); }
const ids = text => String(text || '').split(/[\s,;]+/).filter(Boolean).map(Number).filter(n => Number.isInteger(n) && n > 0);

export function createAegisAgents({ command, args = [], cwd, dataDir, trader, encrypt = s => s, decrypt = s => s,
  spawn = nodeSpawn, log = () => {}, now = () => Date.now(), setTimer = setTimeout, clearTimer = clearTimeout, staleMs = 120_000 }) {
  mkdirSync(path.join(dataDir, 'logs'), { recursive: true });
  const files = {
    settings: path.join(dataDir, 'aegis-agents-settings.json'),
    config: path.join(dataDir, 'aegis-agents-run.json'),
    status: path.join(dataDir, 'aegis-agents.json'),
    restart: path.join(dataDir, 'aegis-restart.json'),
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
    for (const k of Object.keys(AGENT_DEFAULTS)) {
      if (!(k in change) || k === 'wanted') continue;
      settings[k] = typeof AGENT_DEFAULTS[k] === 'boolean' ? change[k] === true : String(change[k] ?? '').trim();
    }
    if (settings.reportAt && !/^\d\d:\d\d$/.test(settings.reportAt)) throw new Error('Время отчёта: ЧЧ:ММ.');
    if (settings.telegramAllowed && !ids(settings.telegramAllowed).length) throw new Error('Telegram ID — числа через запятую.');
    for (const k of SECRETS) {
      if (typeof change[k] !== 'string') continue;
      if (change[k] === '') delete settings.secrets[k];
      else settings.secrets[k] = encrypt(change[k].trim());
    }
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
      repair: { enabled: settings.repair, source_root: settings.sourceRoot || null }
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
    resume() { if (settings.wanted) launch(); return state(); },
    start() { settings.wanted = true; save(); launch(); return state(); },
    stop() { settings.wanted = false; save(); kill(); return state(); },
    shutdown() { kill(); }
  };
}
