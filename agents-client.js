// Aegis agents panel: settings and state of the agents process through the desktop bridge.
import { agentsView, formToUpdate } from './agents-view.js';
import { feedCheckText, gauge, ratedRows, sourceChips, sparkline, swarmScene, swarmStatus } from './swarm-view.js';
import { mountSwarm } from './swarm-canvas.js';

const bridge = window.goldAgents;
const $ = id => document.getElementById(id);
const forms = () => [$('agentsTg'), $('agentsModel'), $('agentsLab'), $('agentsStalk')];
let filled = false;

function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text !== undefined) e.textContent = text; return e; }

function fill(s) {
  for (const f of forms()) for (const x of f.elements) {
    if (!x.name) continue;
    if (x.type === 'checkbox') x.checked = x.name === 'stalkers' ? s[x.name] === true : s[x.name] !== false;
    else if (x.type === 'password') x.placeholder = s[`${x.name}Set`] ? '•••••• сохранён' : x.placeholder;
    else x.value = s[x.name] ?? '';
  }
  $('agentsFolderName').textContent = s.memoryDir || 'не выбрана';
  $('agentsHistoryName').textContent = s.researchBars ? s.researchBars.split(/[\\/]/).pop() : 'не выбран';
}

let canvas = null;
let lastSwarm = { enabled: false, running: false, busy: false };
// A press on the picture does what the cloud needs next: wake the swarm, or send it out now.
function pressCloud() {
  const { enabled, running, busy } = lastSwarm;
  if (!enabled) return $('swarmToggle').click();
  if (running && !busy) return $('swarmNow').click();
  return null;
}
const toneClass = t => (t === 'up' ? 'buy-text' : t === 'down' ? 'sell-text' : '');

function renderSwarm(st) {
  const sw = st?.status?.swarm || null;
  const enabled = st?.settings?.stalkers === true;
  const running = Boolean(st?.running) && Boolean(st?.fresh);
  if (!canvas && $('swarmCanvas') && typeof ResizeObserver === 'function')
    canvas = mountSwarm($('swarmCanvas'), { onPress: () => (bridge ? pressCloud() : null) });
  lastSwarm = { enabled, running, busy: Boolean(sw?.busy) };
  canvas?.set(swarmScene(sw, { enabled, running }));
  const status = swarmStatus(sw, { enabled, running });
  const pill = $('swarmPill'); pill.textContent = status.text; pill.dataset.tone = status.tone || 'flat';
  $('swarmDetail').textContent = status.detail;
  const tg = $('swarmToggle'); tg.textContent = enabled ? 'Выключить рой' : 'Включить рой'; tg.setAttribute('aria-pressed', String(enabled));
  $('swarmNow').disabled = !enabled || !running || Boolean(sw?.busy);
  $('swarmNow').textContent = sw?.busy ? 'Собирают…' : 'Собрать сейчас';
  const last = (sw?.history || []).filter(p => p?.impact != null || p?.tone != null).slice(-1)[0];
  const g = gauge(last ? (last.impact ?? last.tone) : st?.status?.mood?.stalker_impact_24h);
  $('swarmScore').textContent = g.text; $('swarmScore').className = toneClass(g.tone);
  $('swarmNeedle').style.left = `${(g.pct * 100).toFixed(1)}%`; $('swarmNeedle').dataset.tone = g.tone;
  $('swarmWord').textContent = last && last.impact == null && last.tone != null ? `${g.word} (тон новостей, без модели)` : g.word;
  const sp = sparkline(sw?.history);
  $('swarmSpark').querySelector('path').setAttribute('d', sp.path);
  $('swarmSpark').classList.toggle('empty', !sp.path);
  const rated = $('swarmRated'); rated.replaceChildren();
  const rows = ratedRows(sw?.rated, 6);
  if (!rows.length) rated.append(el('div', 'research-meta', !enabled ? 'Рой выключен.' : st?.settings?.modelName ? 'Оценок пока нет: ждём новые новости.' : 'Оценки появятся, когда подключена модель (блок 04).'));
  for (const r of rows) {
    const row = el('div', 'swarm-story'); row.title = r.why ? `${r.why}${r.by ? ` · ${r.by}` : ''}` : r.by;
    row.append(el('b', `swarm-chip ${r.tone}`, r.chip), el('span', '', r.title));
    rated.append(row);
  }
  const box = $('swarmSources'); box.replaceChildren();
  for (const c of sourceChips(sw)) {
    const chip = el('span', `swarm-source ${c.tone}`); chip.title = c.title;
    chip.append(el('i', `dot ${c.tone}`), el('span', '', c.label), el('b', '', c.text));
    box.append(chip);
  }
}

function render(st) {
  renderSwarm(st);
  const v = agentsView(st);
  if (!filled && st?.settings) { fill(st.settings); filled = true; }
  const stats = $('agentsStats'); stats.replaceChildren();
  for (const [k, val, tone] of v.stats) { const d = el('div'); d.append(el('span', '', k), el('b', tone === 'up' ? 'buy-text' : tone === 'down' ? 'sell-text' : '', val)); stats.append(d); }
  const mem = $('agentsMemory'); mem.replaceChildren();
  if (!v.memory.length) mem.append(el('div', 'research-meta', 'Сделок в памяти пока нет. Они появятся после первых закрытых сделок автотрейдера.'));
  for (const r of v.memory) { const row = el('div', 'studio-row'); row.append(el('span', '', r.name), el('small', '', `${r.trades} сд`), el('b', r.tone === 'up' ? 'buy-text' : 'sell-text', r.text)); mem.append(row); }
  const lab = $('agentsLabList'); lab.replaceChildren();
  if (v.labBusy) lab.append(el('div', 'research-meta', `Идёт исследование: ${v.labBusy}`));
  if (!v.lab.length && !v.labBusy) lab.append(el('div', 'research-meta', 'Кандидатов пока нет.'));
  for (const r of v.lab) {
    const row = el('div', 'studio-row'); row.title = r.why;
    row.append(el('span', '', r.name), el('small', '', r.detail), el('b', r.tone === 'up' ? 'buy-text' : r.tone === 'down' ? 'sell-text' : '', r.stage));
    lab.append(row);
  }
  $('agentsResearch').disabled = Boolean(v.labBusy) || !v.running;
  $('agentsMood').textContent = v.mood;
  $('agentsLog').textContent = v.log.join('\n') || '—';
  const p = $('agentsProblem'); p.hidden = !v.problems.length; p.textContent = v.problems.join(' · ');
  $('agentsStart').hidden = v.running; $('agentsStop').hidden = !v.running;
}

function values() {
  const out = {};
  for (const f of forms()) for (const x of f.elements) if (x.name) out[x.name] = x.type === 'checkbox' ? x.checked : x.value;
  return out;
}

async function act(fn) {
  try { render(await fn()); } catch (error) {
    const p = $('agentsProblem'); p.hidden = false;
    p.textContent = String(error?.message || error).replace(/^Error invoking remote method '[^']+': (Error: )?/, '');
  }
}

if ($('agentsSuite')) {
  if (!bridge) {
    render({ settings: {}, running: false });
    const p = $('agentsProblem'); p.hidden = false; p.textContent = 'Агенты работают в настольном приложении GOLD-3Po.';
    for (const id of ['agentsStart', 'agentsSave', 'agentsFolder', 'agentsHistory', 'agentsResearch', 'swarmNow', 'swarmToggle', 'swarmCheck']) $(id).disabled = true;
  } else {
    $('agentsSave').addEventListener('click', () => act(async () => {
      const st = await bridge.update(formToUpdate(values()));
      for (const f of forms()) for (const x of f.elements) if (x.type === 'password') x.value = '';
      filled = false; $('agentsSaved').textContent = 'сохранено';
      setTimeout(() => { $('agentsSaved').textContent = ''; }, 3000);
      return st;
    }));
    $('agentsStart').addEventListener('click', () => act(() => bridge.start()));
    $('agentsStop').addEventListener('click', () => act(() => bridge.stop()));
    $('agentsFolder').addEventListener('click', () => act(async () => {
      const dir = await bridge.pickFolder();
      if (!dir) return bridge.state();
      filled = false;
      return bridge.update({ memoryDir: dir });
    }));
    $('agentsHistory').addEventListener('click', () => act(async () => {
      const file = await bridge.pickHistory();
      if (!file) return bridge.state();
      filled = false;
      return bridge.update({ researchBars: file });
    }));
    $('agentsResearch').addEventListener('click', () => act(() => bridge.research([])));
    $('swarmNow').addEventListener('click', () => act(() => bridge.swarmNow()));
    $('swarmToggle').addEventListener('click', () => act(async () => {
      const on = $('swarmToggle').getAttribute('aria-pressed') !== 'true';
      const st = await bridge.swarmToggle(on);
      $('agentsStalk').elements.stalkers.checked = on;
      return st;
    }));
    $('swarmCheck').addEventListener('click', async () => {
      const out = $('swarmCheckResult'), btn = $('swarmCheck');
      $('swarmSettings').open = true; out.hidden = false; out.textContent = 'Проверяю ленты…'; btn.disabled = true;
      try { out.textContent = feedCheckText(await bridge.checkFeeds($('agentsStalk').elements.feeds.value)); }
      catch (error) { out.textContent = String(error?.message || error).replace(/^Error invoking remote method '[^']+': (Error: )?/, ''); }
      finally { btn.disabled = false; }
    });
    const tick = () => act(() => bridge.state());
    tick(); setInterval(tick, 3000);
  }
}
