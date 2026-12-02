// The Aegis autotrader panel: start / stop / pause / flatten, and what the trader is doing right now.
// It reads the trader's status through the desktop bridge every few seconds; in a plain browser
// (no bridge) the panel says the autotrader needs the desktop app.
import { sleeveView, statusView, money, pct } from './aegis-view.js';

const bridge = window.goldAegis;
const $ = id => document.getElementById(id);
const FIELDS = { scale: 'aegisScale', maxDd: 'aegisMaxDd', dailyLoss: 'aegisDailyLoss', maxSpread: 'aegisMaxSpread' };
let last = null, busy = false, filled = false;

function toast(text) {
  const t = $('toast'); if (!t) return;
  t.textContent = text; t.classList.add('visible');
  clearTimeout(toast.timer); toast.timer = setTimeout(() => t.classList.remove('visible'), 3200);
}

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}

function render(state) {
  last = state;
  const v = statusView(state);
  $('aegisState').textContent = v.label;
  $('aegisPill').dataset.tone = v.tone;
  const row = $('aegisStatusRow');
  if (row) { row.textContent = v.label; row.className = v.tone === 'ok' ? 'ok' : 'warning'; }
  $('aegisAccount').textContent = v.account;
  const problem = $('aegisProblem');
  problem.hidden = !v.problem; problem.textContent = v.problem || '';

  $('aegisStart').disabled = busy || state.wanted;
  $('aegisStop').disabled = busy || !state.wanted && !state.running;
  $('aegisPause').disabled = busy || !state.running;
  $('aegisPause').setAttribute('aria-pressed', String(state.paused));
  $('aegisPause').textContent = state.paused ? 'Возобновить входы' : 'Пауза входов';
  $('aegisFlatten').disabled = busy || !state.running;
  $('aegisResetHalt').hidden = state.status?.halted !== 'dd';
  if (!filled && state.prefs) {
    for (const [key, id] of Object.entries(FIELDS)) $(id).value = state.prefs[key];
    $('aegisAllowReal').checked = state.prefs.allowReal === true;
    filled = true;
  }

  const s = state.status || {};
  $('aegisEquity').textContent = s.equity != null ? money(s.equity, s.currency) : '—';
  const day = $('aegisDay'); day.textContent = s.day_pct != null ? pct(s.day_pct) : '—';
  day.className = (s.day_pct || 0) >= 0 ? 'buy-text' : 'sell-text';
  $('aegisDd').textContent = s.dd_pct != null ? pct(-s.dd_pct) : '—';
  $('aegisMult').textContent = s.size_mult != null ? `×${String(s.size_mult).replace('.', ',')}` : '—';
  $('aegisSpread').textContent = s.spread != null ? `$${s.spread.toFixed(2)}` : '—';
  $('aegisBar').textContent = s.last_bar ? s.last_bar.slice(5, 16).replace('T', ' ') : '—';
  const limit = s.limits?.max_dd_pct || 25;
  $('aegisDdBar').style.width = `${Math.min(100, (s.dd_pct || 0) / limit * 100)}%`;
  document.querySelector('.aegis-meter .m10')?.style.setProperty('left', `${10 / limit * 100}%`);
  document.querySelector('.aegis-meter .m15')?.style.setProperty('left', `${15 / limit * 100}%`);
  if (s.limits) {
    $('aegisRiskNote').textContent = `Дневной убыток ${s.limits.daily_loss_pct}% — закрыть всё до следующей сессии. `
      + `Просадка ${(s.limits.dd_ladder || []).map(x => x[0]).join(' / ')}% — размер ${(s.limits.dd_ladder || []).map(x => '×' + x[1]).join(' / ')}. `
      + `Просадка ${s.limits.max_dd_pct}% — стоп до вашего решения. Спред шире $${s.limits.max_spread} — без новых входов.`;
  }

  const list = $('aegisSleeves'); list.replaceChildren();
  for (const sv of sleeveView(s)) {
    const r = el('div', `aegis-sleeve ${sv.tone}`);
    const info = el('div', 'aegis-sleeve-info');
    info.append(el('strong', '', sv.title), el('small', '', sv.schedule));
    r.append(el('i', 'aegis-dot'), info, el('b', '', sv.state));
    list.append(r);
  }

  const pos = $('aegisPositions'); pos.replaceChildren();
  for (const p of s.positions || []) {
    const r = el('div', `aegis-position ${p.side > 0 ? 'long' : 'short'}`);
    r.append(el('b', '', `${p.side > 0 ? 'ЛОНГ' : 'ШОРТ'} ${p.lots.toFixed(2)}`), el('span', '', sleeveView({ sleeves: [{ name: p.sleeve }] })[0].title),
      el('small', '', `вход ${p.entry.toFixed(2)} · стоп ${p.sl ? p.sl.toFixed(2) : '—'} · цель ${p.tp ? p.tp.toFixed(2) : '—'}`));
    pos.append(r);
  }
  for (const o of s.orders || []) {
    const r = el('div', 'aegis-position order');
    r.append(el('b', '', `${o.side > 0 ? 'BUY STOP' : 'SELL STOP'} ${o.lots.toFixed(2)}`), el('span', '', sleeveView({ sleeves: [{ name: o.sleeve }] })[0].title),
      el('small', '', `уровень ${o.level.toFixed(2)} · стоп ${o.sl ? o.sl.toFixed(2) : '—'}`));
    pos.append(r);
  }
  if (!pos.children.length) pos.append(el('div', 'research-meta', 'Открытых позиций и ордеров нет.'));
  const log = $('aegisLog'); log.replaceChildren();
  for (const line of (s.events || []).slice(-40).reverse()) log.append(el('div', 'aegis-log-row', line));
  if (!log.children.length) log.append(el('div', 'research-meta', 'Журнал пуст. Здесь появятся входы, выходы и решения риск-менеджера.'));
}

async function act(name, fn, done) {
  if (!bridge || busy) return;
  busy = true; if (last) render(last);
  try { render(await fn()); if (done) toast(done); }
  catch (error) { toast(String(error?.message || error)); }
  finally { busy = false; if (last) render(last); }
}

function options() {
  const o = { allowReal: $('aegisAllowReal').checked };
  for (const [key, id] of Object.entries(FIELDS)) o[key] = Number($(id).value);
  return o;
}

function bind() {
  $('aegisStart').addEventListener('click', () => {
    const o = options();
    if (o.allowReal && !window.confirm('Автотрейдер будет торговать реальными деньгами, если в MT5 открыт реальный счёт. Продолжить?')) return;
    act('start', () => bridge.start(o), 'Автотрейдер запущен');
  });
  $('aegisStop').addEventListener('click', () => {
    if (!window.confirm('Остановить автотрейдер? Открытые сделки останутся на счёте со своими стопами.')) return;
    act('stop', () => bridge.stop(), 'Автотрейдер останавливается');
  });
  $('aegisPause').addEventListener('click', () => act('pause', () => bridge.pause(!last?.paused), last?.paused ? 'Входы возобновлены' : 'Новые входы на паузе'));
  $('aegisFlatten').addEventListener('click', () => {
    if (!window.confirm('Закрыть все позиции и снять все ордера автотрейдера сейчас?')) return;
    act('flatten', () => bridge.flatten(), 'Команда отправлена: всё закроется в течение минуты');
  });
  $('aegisResetHalt').addEventListener('click', () => {
    if (!window.confirm('Снять остановку по просадке? Пик средств начнётся с текущего значения.')) return;
    act('reset', () => bridge.resetHalt(), 'Остановка снята');
  });
}

async function poll() {
  if (!bridge) return;
  try { if (!busy) render(await bridge.state()); } catch { /* the next poll retries */ }
}

if (document.getElementById('aegisSuite')) {
  if (!bridge) {
    render({ wanted: false, running: false, paused: false, problem: 'Автотрейдер работает только в настольном приложении GOLD-3Po для Windows.', status: null });
    for (const id of ['aegisStart', 'aegisStop', 'aegisPause', 'aegisFlatten']) $(id).disabled = true;
  } else {
    bind();
    poll();
    setInterval(poll, 3000);
  }
}
