// Strategy Studio panel: list, edit and backtest strategy files through the desktop bridge.
import { DAYS, DAY_RU, describe, formToSpec, resultView, specToForm } from './studio-view.js';

const bridge = window.goldStudio;
const $ = id => document.getElementById(id);
const form = $('studioForm');
let items = [], current = null, history = localStorage.getItem('studioHistory') || '', poller = null;

function toast(text) {
  const t = $('toast'); if (!t) return;
  t.textContent = text; t.classList.add('visible');
  clearTimeout(toast.timer); toast.timer = setTimeout(() => t.classList.remove('visible'), 3600);
}
function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; }
function problem(text) { const p = $('studioProblem'); p.hidden = !text; p.textContent = text || ''; }

function readForm() {
  const f = {};
  for (const x of form.elements) {
    if (!x.name) continue;
    f[x.name] = x.type === 'checkbox' ? x.checked : x.value;
  }
  return f;
}
function writeForm(f) {
  for (const x of form.elements) {
    if (!x.name || !(x.name in f)) continue;
    if (x.type === 'checkbox') x.checked = Boolean(f[x.name]); else x.value = f[x.name] ?? '';
  }
  sync();
}

// Show only the fields that the chosen entry and stop use, and keep JSON + summary current.
function sync() {
  const f = readForm();
  for (const box of form.querySelectorAll('[data-for]')) box.hidden = !box.dataset.for.split(' ').includes(f.entry);
  const stopOpts = { range_breakout: ['range_opposite', 'usd', 'pct', 'atr'], volatility_breakout: ['entry_open', 'usd', 'pct', 'atr'], market: ['none', 'usd', 'pct', 'atr'] }[f.entry];
  for (const o of form.elements.stop.options) o.hidden = !stopOpts.includes(o.value);
  if (!stopOpts.includes(f.stop)) { form.elements.stop.value = stopOpts[0]; f.stop = stopOpts[0]; }
  const valued = ['usd', 'pct', 'atr'].includes(f.stop);
  form.elements.stopValue.closest('label').hidden = !valued;
  form.elements.atrBars.closest('label').hidden = f.stop !== 'atr';
  form.elements.notional.closest('label').hidden = f.stop !== 'none';
  form.elements.risk.closest('label').hidden = f.stop === 'none';
  form.elements.target.closest('label').hidden = f.stop === 'none';
  form.elements.breakeven.closest('label').hidden = f.stop === 'none';
  const spec = formToSpec(f);
  $('studioSummary').textContent = describe(spec);
  if (document.activeElement !== $('studioJson')) $('studioJson').value = JSON.stringify(spec, null, 2);
}

function renderList() {
  const list = $('studioList'); list.replaceChildren();
  for (const it of items) {
    const s = it.strategy || {};
    const row = el('button', `studio-item${current === s.name ? ' on' : ''}${s.enabled === false ? ' off' : ''}`);
    row.type = 'button';
    row.append(el('strong', '', s.name || it.file), el('small', '', it.error || describe(s)));
    row.addEventListener('click', () => open(s.name));
    list.append(row);
  }
  if (!items.length) list.append(el('div', 'research-meta', 'Стратегий пока нет. Нажмите «+ Новая».'));
}

function open(name) {
  const it = items.find(x => x.strategy?.name === name);
  if (!it) return;
  current = name;
  $('studioEditorTitle').textContent = `Редактор · ${name}`;
  writeForm(specToForm(it.strategy));
  renderList();
}

async function refresh(select) {
  items = await bridge.list();
  if (select) current = select;
  if (!items.some(x => x.strategy?.name === current)) current = items[0]?.strategy?.name || null;
  renderList();
  if (current) open(current);
}

function blank(name) {
  return { name, sizing: { risk_pct: 0.25 }, days: DAYS.slice(0, 5), entry: { type: 'range_breakout', range: { from: '09:30', to: '09:45' } },
    stop: { type: 'range_opposite' }, target: { r: 2 }, cancel_entries_at: '12:00', exit_at: '16:00' };
}
function freeName(base) { let n = base, i = 2; while (items.some(x => x.strategy?.name === n)) n = `${base}_${i++}`; return n; }

async function save(spec) {
  $('studioSaved').textContent = 'проверка…';
  try {
    items = await bridge.save(spec, current && items.some(x => x.strategy?.name === current) ? current : null);
    current = spec.name;
    $('studioSaved').textContent = 'сохранено';
    problem('');
    renderList(); open(current);
  } catch (error) {
    $('studioSaved').textContent = '';
    problem(`Не сохранено: ${String(error?.message || error).replace(/^Error invoking remote method '[^']+': (Error: )?/, '')}`);
  }
}

function drawCurve(values) {
  const c = $('studioCurve'), ctx = c.getContext('2d');
  const w = c.width = c.clientWidth * devicePixelRatio, h = c.height = 160 * devicePixelRatio;
  ctx.clearRect(0, 0, w, h);
  if (values.length < 2) return;
  const lo = Math.min(...values), hi = Math.max(...values), pad = 8 * devicePixelRatio;
  const x = i => pad + i / (values.length - 1) * (w - 2 * pad);
  const y = v => h - pad - (v - lo) / (hi - lo || 1) * (h - 2 * pad);
  const gold = getComputedStyle(document.documentElement).getPropertyValue('--gold').trim() || '#ffc799';
  ctx.strokeStyle = 'rgba(255,255,255,.12)'; ctx.setLineDash([3, 4]); ctx.beginPath(); ctx.moveTo(pad, y(values[0])); ctx.lineTo(w - pad, y(values[0])); ctx.stroke();
  ctx.setLineDash([]); ctx.strokeStyle = gold; ctx.lineWidth = 1.5 * devicePixelRatio; ctx.beginPath();
  values.forEach((v, i) => (i ? ctx.lineTo(x(i), y(v)) : ctx.moveTo(x(i), y(v)))); ctx.stroke();
}

function showResult(r) {
  const v = resultView(r);
  if (!v) return;
  $('studioPeriod').textContent = v.period;
  const stats = $('studioStats'); stats.replaceChildren();
  for (const [k, val, tone] of v.stats) { const d = el('div'); d.append(el('span', '', k), el('b', tone === 'up' ? 'buy-text' : tone === 'down' ? 'sell-text' : '', val)); stats.append(d); }
  const t1 = $('studioByStrategy'); t1.replaceChildren();
  for (const s of v.strategies) { const r1 = el('div', 'studio-row'); r1.append(el('span', '', s.name), el('small', '', `${s.trades} сд · ${s.win}`), el('b', s.tone === 'up' ? 'buy-text' : 'sell-text', s.pnl)); t1.append(r1); }
  const t2 = $('studioByYear'); t2.replaceChildren();
  for (const y of v.years) { const r2 = el('div', 'studio-row'); r2.append(el('span', '', y.year), el('b', y.tone === 'up' ? 'buy-text' : 'sell-text', y.pct)); t2.append(r2); }
  drawCurve(v.curve);
}

async function runBacktest() {
  if (!history) return toast('Сначала выберите файл истории.');
  const o = { history, from: $('btFrom').value, to: $('btTo').value, equity: $('btEquity').value, cost: $('btCost').value,
    slip: $('btSlip').value, scale: $('btScale').value, serverOffset: $('btOffset').value,
    names: $('btWhich').value === 'one' && current ? [current] : [] };
  $('studioRun').disabled = true; $('studioCancel').hidden = false; $('studioProgress').hidden = false; problem('');
  const bar = $('studioProgress').firstElementChild; bar.style.width = '2%';
  poller = setInterval(async () => { try { const p = await bridge.progress(); bar.style.width = `${Math.max(2, p.progress * 100)}%`; } catch { /* next tick */ } }, 700);
  try { showResult(await bridge.backtest(o)); toast('Бэктест готов'); }
  catch (error) { problem(`Бэктест: ${String(error?.message || error).replace(/^Error invoking remote method '[^']+': (Error: )?/, '')}`); }
  finally { clearInterval(poller); $('studioRun').disabled = false; $('studioCancel').hidden = true; $('studioProgress').hidden = true; }
}

function bind() {
  const days = $('studioDays');
  for (const d of DAYS) { const l = el('label', 'studio-day'); const i = el('input'); i.type = 'checkbox'; i.name = `day_${d}`; l.append(i, el('span', '', DAY_RU[d])); days.append(l); }
  form.addEventListener('input', sync);
  form.addEventListener('change', sync);
  form.addEventListener('submit', e => { e.preventDefault(); save(formToSpec(readForm())); });
  $('studioJsonApply').addEventListener('click', () => {
    try { writeForm(specToForm(JSON.parse($('studioJson').value))); problem(''); }
    catch (error) { problem(`JSON не читается: ${error.message}`); }
  });
  $('studioNew').addEventListener('click', () => { current = null; $('studioEditorTitle').textContent = 'Новая стратегия'; writeForm(specToForm(blank(freeName('my_strategy')))); renderList(); });
  $('studioCopy').addEventListener('click', () => { if (!current) return; const f = readForm(); f.name = freeName(`${current}_copy`); current = null; $('studioEditorTitle').textContent = 'Копия'; writeForm(f); renderList(); });
  $('studioDelete').addEventListener('click', async () => {
    if (!current || !window.confirm(`Удалить стратегию ${current}? Автотрейдер перестанет её торговать после перезапуска.`)) return;
    try { items = await bridge.remove(current); current = null; await refresh(); } catch (error) { problem(String(error?.message || error)); }
  });
  $('studioPick').addEventListener('click', async () => {
    const p = await bridge.pickHistory(); if (!p) return;
    history = p; localStorage.setItem('studioHistory', p); $('studioHistory').textContent = p.split(/[\\/]/).pop();
  });
  $('studioRun').addEventListener('click', runBacktest);
  $('studioCancel').addEventListener('click', () => bridge.cancel());
  if (history) $('studioHistory').textContent = history.split(/[\\/]/).pop();
}

if ($('studioSuite')) {
  if (!bridge) {
    problem('Конструктор и бэктест работают в настольном приложении GOLD-3Po.');
    for (const id of ['studioNew', 'studioCopy', 'studioDelete', 'studioSave', 'studioPick', 'studioRun']) $(id).disabled = true;
    const days = $('studioDays');
    for (const d of DAYS) { const l = el('label', 'studio-day'); const i = el('input'); i.type = 'checkbox'; i.name = `day_${d}`; l.append(i, el('span', '', DAY_RU[d])); days.append(l); }
    writeForm(specToForm(blank('ny_orb15')));
  } else {
    bind();
    refresh().then(() => bridge.last()).then(r => r && showResult(r)).catch(error => problem(String(error?.message || error)));
  }
}
