// Strategy Studio, main-process side: the strategy files in userData and the backtest process.
// Strategies are plain JSON files; the trader reads the same folder, so what is tested is what
// trades. Checking a file is left to Python (one schema, one set of error messages): saving runs
// `backtest --check` through the same packaged executable before the file is written.
import { spawn as nodeSpawn } from 'node:child_process';
import { copyFileSync, existsSync, mkdirSync, readdirSync, readFileSync, renameSync, unlinkSync, writeFileSync } from 'node:fs';
import path from 'node:path';

const NAME = /^[A-Za-z0-9_]{1,40}$/;
const num = (v, d) => (v === '' || v == null || !Number.isFinite(Number(v)) ? d : Number(v));

export function createAegisStudio({ command, args = [], cwd, dataDir, defaultsDir, spawn = nodeSpawn, log = () => {} }) {
  const dir = path.join(dataDir, 'strategies');
  const results = path.join(dataDir, 'backtests');
  mkdirSync(dir, { recursive: true });
  mkdirSync(results, { recursive: true });
  // First run: start from the five validated sleeves.
  if (!readdirSync(dir).some(f => f.endsWith('.json')) && defaultsDir && existsSync(defaultsDir)) {
    for (const f of readdirSync(defaultsDir)) if (f.endsWith('.json')) copyFileSync(path.join(defaultsDir, f), path.join(dir, f));
  }
  let job = null;

  const fileOf = name => {
    if (!NAME.test(String(name || ''))) throw new Error('Имя стратегии: латиница, цифры и _, до 40 символов.');
    return path.join(dir, `${name}.json`);
  };

  function list() {
    return readdirSync(dir).filter(f => f.endsWith('.json')).sort().map(f => {
      try { return { file: f, strategy: JSON.parse(readFileSync(path.join(dir, f), 'utf8')) }; }
      catch (error) { return { file: f, error: `Файл не читается: ${error.message}` }; }
    });
  }

  async function save({ strategy, previous }) {
    if (!strategy || typeof strategy !== 'object') throw new Error('Пустая стратегия.');
    const target = fileOf(strategy.name);
    if (previous !== strategy.name && existsSync(target)) throw new Error(`Стратегия ${strategy.name} уже есть.`);
    const tmp = path.join(results, `check-${strategy.name}.json`);
    writeFileSync(tmp, `${JSON.stringify(strategy, null, 2)}\n`);
    const r = await run(['backtest', '--check', '--file', tmp]);
    if (r.code !== 0) {
      let msg = '';
      try { msg = JSON.parse(r.out.trim()).error; } catch { msg = r.err.split('\n').filter(Boolean).pop(); }
      try { unlinkSync(tmp); } catch { /* gone */ }
      throw new Error(String(msg || 'Стратегия не прошла проверку.').replace(/^check-[^:]*: /, ''));
    }
    renameSync(tmp, target);
    if (previous && previous !== strategy.name) { try { unlinkSync(fileOf(previous)); } catch { /* gone */ } }
    return list();
  }

  function remove({ name }) {
    unlinkSync(fileOf(name));
    return list();
  }

  function run(cmdArgs, onLine) {
    return new Promise((resolve, reject) => {
      let out = '', err = '';
      const child = spawn(command, [...args, ...cmdArgs], { cwd, windowsHide: true });
      job = child;
      child.stdout.on('data', d => { out += d; });
      child.stderr.on('data', d => {
        err += d;
        for (const line of String(d).split('\n')) { const m = /^progress ([\d.]+)/.exec(line); if (m && onLine) onLine(Number(m[1])); }
      });
      child.once('error', e => { job = null; reject(new Error(`Бэктест не запустился: ${e.message}`)); });
      child.once('exit', code => {
        job = null;
        if (code === null) return reject(new Error('Бэктест остановлен.'));
        resolve({ code, out, err: err.slice(-3000) });
      });
    });
  }

  let progress = 0;
  async function backtest(opts = {}) {
    if (job) throw new Error('Бэктест уже идёт.');
    const history = String(opts.history || '');
    if (!history || !existsSync(history)) throw new Error('Выберите файл истории (CSV-выгрузка M1 из MT5).');
    const names = Array.isArray(opts.names) ? opts.names.filter(n => NAME.test(n)) : [];
    const outFile = path.join(results, 'last.json');
    const a = ['--bars', history, '--json', outFile, '--progress',
      '--equity', String(num(opts.equity, 10000)), '--cost', String(num(opts.cost, 0.12)),
      '--slip', String(num(opts.slip, 0.03)), '--max-dd', String(num(opts.maxDd, 25)),
      '--daily-loss', String(num(opts.dailyLoss, 3)), '--scale', String(num(opts.scale, 1)),
      '--server-offset', String(num(opts.serverOffset, 7))];
    if (opts.from) a.push('--from', String(opts.from));
    if (opts.to) a.push('--to', String(opts.to));
    if (names.length) for (const n of names) a.push('--file', fileOf(n));
    else a.push('--strategies', dir);
    progress = 0;
    const started = Date.now();
    const r = await run(['backtest', ...a], p => { progress = p; });
    log(`backtest exit ${r.code} in ${Date.now() - started} ms`);
    let summary = null;
    try { summary = JSON.parse(r.out.trim().split('\n').filter(Boolean).join('\n')); } catch { summary = null; }
    if (r.code !== 0) throw new Error(summary?.error || r.err.split('\n').filter(Boolean).pop() || `код ${r.code}`);
    return JSON.parse(readFileSync(outFile, 'utf8'));
  }

  function last() {
    try { return JSON.parse(readFileSync(path.join(results, 'last.json'), 'utf8')); } catch { return null; }
  }

  function cancel() { if (job) job.kill(); return true; }

  return { dir, list, save, remove, backtest, last, cancel, progress: () => ({ running: Boolean(job), progress }) };
}
