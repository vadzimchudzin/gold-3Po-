// Aegis agents panel: settings and state of the agents process through the desktop bridge.
import { agentsView, formToUpdate } from './agents-view.js';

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

function render(st) {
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
    for (const id of ['agentsStart', 'agentsSave', 'agentsFolder', 'agentsHistory', 'agentsResearch']) $(id).disabled = true;
  } else {
    $('agentsSave').addEventListener('click', () => act(async () => {
      const st = await bridge.update(formToUpdate(values()));
      for (const f of forms()) for (const x of f.elements) if (x.type === 'password') x.value = '';
      filled = false; $('agentsSaved').textContent = 'сохранено';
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
    const tick = () => act(() => bridge.state());
    tick(); setInterval(tick, 5000);
  }
}
