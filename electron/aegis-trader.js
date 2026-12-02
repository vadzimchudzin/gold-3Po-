import { spawn as nodeSpawn } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, writeFileSync, renameSync, openSync, closeSync } from 'node:fs';
import path from 'node:path';

// The Aegis autotrader runs as its own process: it keeps trading when the window is closed or the
// app is updated, and the app only watches it through two files in the user-data folder.
//   aegis-status.json  — written by the trader every minute (equity, sleeves, orders, events)
//   aegis-control.json — written by the app (pause, flatten, reset a halt, stop)
//   aegis-app.json     — what the operator wants (running or not, scale, real account allowed)
export const TRADER_LAYOUTS = [
  ['aegis-runtime', 'aegis-trader', 'aegis-trader.exe'],
  ['aegis-runtime', 'aegis-trader.exe']
];

export function traderPath(resources, exists = existsSync) {
  const found = TRADER_LAYOUTS.map(parts => path.join(resources, ...parts)).find(candidate => exists(candidate));
  return found ?? path.join(resources, ...TRADER_LAYOUTS[0]);
}

const DEFAULTS = { wanted: false, scale: 1, allowReal: false, maxDd: 25, dailyLoss: 3, maxSpread: 1.5 };
const NOT_DEMO = /not a demo account/i;

function readJson(file) {
  try { return JSON.parse(readFileSync(file, 'utf8')); } catch { return null; }
}

function writeJson(file, value) {
  const tmp = `${file}.tmp`;
  writeFileSync(tmp, JSON.stringify(value));
  renameSync(tmp, file);
}

function alive(pid) {
  if (!pid) return false;
  try { process.kill(pid, 0); return true; } catch (error) { return error?.code === 'EPERM'; }
}

export function createAegisTrader({ command, args = [], cwd, dataDir, strategiesDir = null, shadowDir = null, log = () => {}, spawn = nodeSpawn,
  now = () => Date.now(), isAlive = alive, staleMs = 150_000, restartMs = [5_000, 15_000, 60_000, 300_000],
  stopWaitMs = 90_000, setTimer = setTimeout, clearTimer = clearTimeout }) {
  mkdirSync(dataDir, { recursive: true });
  const files = {
    status: path.join(dataDir, 'aegis-status.json'),
    control: path.join(dataDir, 'aegis-control.json'),
    prefs: path.join(dataDir, 'aegis-app.json'),
    state: path.join(dataDir, 'aegis-live-state.json'),
    log: path.join(dataDir, 'logs', 'aegis-trader.log')
  };
  let prefs = { ...DEFAULTS, ...(readJson(files.prefs) || {}) };
  let child = null, pid = readJson(files.status)?.pid || null, restarts = 0, timer = null;
  let lastExit = null, problem = '', seq = Date.now();
  const control = { paused: false, ...(readJson(files.control) || {}) };
  delete control.stop; delete control.flatten; delete control.reset_halt;

  const savePrefs = () => writeJson(files.prefs, prefs);

  function argv() {
    return [...args, '--broker', 'mt5', '--status', files.status, '--control', files.control,
      '--state', files.state, '--scale', String(prefs.scale), '--max-dd', String(prefs.maxDd),
      '--daily-loss', String(prefs.dailyLoss), '--max-spread', String(prefs.maxSpread),
      ...(strategiesDir ? ['--strategies', strategiesDir] : []),
      ...(shadowDir ? ['--shadow', shadowDir] : []),
      ...(prefs.allowReal ? ['--allow-real'] : [])];
  }

  // The Telegram operator writes the same file. Pick up its pause before writing, so a later
  // flatten or restart from the app never silently resumes entries a person paused from the phone.
  function syncControl() {
    const file = readJson(files.control);
    if (file && typeof file.paused === 'boolean') control.paused = file.paused;
    return file;
  }

  function sendControl(extra = {}) {
    const file = syncControl();
    if (typeof extra.paused === 'boolean') control.paused = extra.paused;
    seq = Math.max(seq, Number(file?.seq) || 0) + 1;
    writeJson(files.control, { paused: control.paused, ...extra, seq });
  }

  function launch() {
    clearTimer(timer); timer = null;
    if (running()) return;
    mkdirSync(path.dirname(files.log), { recursive: true });
    // Fresh control file: an old stop or flatten must not hit the new process.
    sendControl();
    const out = openSync(files.log, 'a');
    try {
      child = spawn(command, argv(), { cwd, windowsHide: true, detached: true, stdio: ['ignore', out, out] });
    } catch (error) {
      closeSync(out);
      problem = `Не удалось запустить автотрейдер: ${error?.message || command}`;
      log(problem);
      schedule();
      return;
    } finally {
      try { closeSync(out); } catch { /* already closed */ }
    }
    pid = child.pid;
    log(`started pid ${pid}: ${command} ${argv().join(' ')}`);
    const mine = child;
    mine.once('error', error => { problem = `Автотрейдер не запустился: ${error?.message || command}`; log(problem); });
    mine.once('exit', code => {
      if (child === mine) child = null;
      lastExit = { code, at: now() };
      let tail = '';
      try { tail = readFileSync(files.log, 'utf8').slice(-2000); } catch { tail = ''; }
      log(`exited with ${code}`);
      if (NOT_DEMO.test(tail.split('\n').slice(-6).join('\n'))) {
        problem = 'Счёт в MT5 реальный, а не демо. Автотрейдер его не трогает, пока вы не разрешите реальный счёт.';
        prefs.wanted = false; savePrefs();
        return;
      }
      if (/tzdata/.test(tail)) problem = 'Нет базы часовых поясов (tzdata) — переустановите приложение.';
      else if (code !== 0) problem = `Автотрейдер остановился (код ${code}). Перезапуск…`;
      if (prefs.wanted) schedule();
    });
    if (typeof mine.unref === 'function') mine.unref();
  }

  function schedule() {
    if (!prefs.wanted || timer) return;
    const wait = restartMs[Math.min(restarts, restartMs.length - 1)];
    restarts += 1;
    timer = setTimer(() => { timer = null; if (prefs.wanted && !running()) launch(); }, wait);
  }

  function running() {
    return Boolean(child) || isAlive(pid);
  }

  function state() {
    syncControl();
    const status = readJson(files.status);
    const fresh = Boolean(status?.written) && now() - Date.parse(status.written) < staleMs;
    const up = running();
    if (up && fresh) { restarts = 0; if (!/реальный/.test(problem)) problem = ''; }
    // A trader that stopped writing its status while its process lives is stuck: restart it.
    if (up && status?.written && !fresh && prefs.wanted && !child) {
      log('status is stale, restarting the trader');
      try { process.kill(pid); } catch { /* gone already */ }
      pid = null;
      schedule();
    }
    return {
      wanted: prefs.wanted, running: up, fresh, prefs: { ...prefs }, paused: control.paused,
      problem: problem || (status?.problems || []).join(' · '), lastExit, status: status || null
    };
  }

  return {
    files,
    state,
    // Called once when the app starts: pick up a trader that is already running, or start the one
    // the operator left on.
    resume() {
      if (prefs.wanted && !running()) launch();
      return state();
    },
    start(options = {}) {
      if (typeof options.allowReal === 'boolean') prefs.allowReal = options.allowReal;
      for (const key of ['scale', 'maxDd', 'dailyLoss', 'maxSpread']) {
        const value = Number(options[key]);
        if (Number.isFinite(value) && value > 0) prefs[key] = value;
      }
      prefs.scale = Math.min(Math.max(prefs.scale, 0.1), 3);
      prefs.wanted = true; problem = ''; restarts = 0;
      savePrefs();
      launch();
      return state();
    },
    stop() {
      prefs.wanted = false; savePrefs();
      clearTimer(timer); timer = null;
      if (!running()) return state();
      sendControl({ stop: true });
      const target = pid;
      // The trader stops at the end of its current minute; if it does not, end it.
      setTimer(() => { if (isAlive(target) && !prefs.wanted) { try { process.kill(target); } catch { /* gone */ } } }, stopWaitMs);
      return state();
    },
    // Asked by the repair agent: end the process and start it again. Open trades keep their
    // stops on the account and the new process picks them up.
    restart(reason = '') {
      if (!prefs.wanted) return state();
      log(`restart: ${reason}`);
      clearTimer(timer); timer = null;
      if (running()) { try { process.kill(pid); } catch { /* gone already */ } }
      if (child) child = null;
      pid = null; restarts = 0;
      schedule();
      return state();
    },
    pause(paused) { sendControl({ paused: paused === true }); return state(); },
    flatten() { sendControl({ flatten: true }); return state(); },
    resetHalt() { sendControl({ reset_halt: true }); return state(); }
  };
}
