// Stalker swarm ("dust storm") panel, pure part: the agents' swarm status -> what is drawn.
// Tested in Node; the canvas in swarm-canvas.js only paints what this returns.

const NAMES = { cot: 'Фонды COT', fed_odds: 'Ставки ФРС', retail: 'Розница' };

export function sourceName(key) {
  if (NAMES[key]) return NAMES[key];
  return String(key).replace(/^news:/, '').replace(/^user_/, '').replace(/_/g, ' ');
}

// ok: answered with data; idle: answered, nothing new; bad: failed.
export function sourceTone(s) {
  if (!s || s.ok === false) return 'bad';
  return Number(s.n) > 0 ? 'ok' : 'idle';
}

const sign = (v, d = 2) => `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v).toFixed(d)}`;

export function impactTone(v) {
  if (v == null || !Number.isFinite(Number(v))) return 'flat';
  return v >= 0.15 ? 'up' : v <= -0.15 ? 'down' : 'flat';
}

function minutesText(ms) {
  const m = Math.round(ms / 60000);
  if (m < 1) return 'меньше минуты';
  if (m < 60) return `${m} мин`;
  const h = Math.floor(m / 60);
  return `${h} ч ${m % 60} мин`;
}

// The scene in unit coordinates: core at (0,0), sources on a ring of radius 1, sorted by kind
// (positioning data first, then news) so the picture does not reshuffle between runs.
export function swarmScene(sw, { enabled = true, running = true } = {}) {
  const entries = Object.entries(sw?.sources || {});
  entries.sort(([a], [b]) => (a.startsWith('news:') - b.startsWith('news:')) || a.localeCompare(b));
  const n = entries.length;
  const nodes = entries.map(([key, s], i) => {
    const angle = -Math.PI / 2 + (2 * Math.PI * i) / Math.max(1, n);
    const tone = sourceTone(s);
    return {
      key, label: sourceName(key), tone, count: Number(s?.n) || 0, error: s?.error || '',
      x: Math.cos(angle), y: Math.sin(angle), angle,
      flow: tone === 'ok' ? Math.min(1, 0.25 + (Number(s.n) || 0) / 12) : 0
    };
  });
  const last = (sw?.history || []).filter(p => p && (p.impact != null || p.tone != null)).slice(-1)[0];
  const value = last ? (last.impact ?? last.tone) : null;
  const active = Boolean(enabled && running);
  return {
    nodes, active, busy: Boolean(active && sw?.busy),
    stalkers: active ? Math.max(1, Math.min(16, Number(sw?.count) || 4)) : 0,
    core: { tone: impactTone(value), value }
  };
}

export function swarmStatus(sw, { enabled, running, now = Date.now() } = {}) {
  if (!enabled) return { text: 'Рой выключен', tone: 'down', detail: 'Включите рой, чтобы сталкеры начали собирать настроение.' };
  if (!running) return { text: 'Агенты остановлены', tone: 'down', detail: 'Рой работает внутри агентов. Запустите агентов.' };
  if (!sw) return { text: 'Ждёт первого сбора', tone: '', detail: 'Данные появятся после первого прохода роя.' };
  const srcs = Object.values(sw.sources || {});
  const ok = srcs.filter(s => s.ok !== false).length;
  const bad = srcs.length - ok;
  const parts = [];
  if (srcs.length) parts.push(`источников ${ok}/${srcs.length}`);
  if (sw.seconds != null) parts.push(`последний сбор ${sw.seconds} с`);
  if (!sw.busy && sw.next_at) {
    const left = Date.parse(sw.next_at) - now;
    parts.push(left > 0 ? `следующий через ${minutesText(left)}` : 'следующий скоро');
  }
  if (sw.busy) return { text: 'Сталкеры собирают…', tone: 'up', detail: parts.join(' · ') };
  if (srcs.length && !ok) return { text: 'Все источники недоступны', tone: 'down', detail: parts.join(' · ') };
  return { text: bad ? `Работает, ${bad} с ошибкой` : 'Работает', tone: bad ? '' : 'up', detail: parts.join(' · ') };
}

// Needle position 0..1 on the -2..+2 scale and the words for it.
export function gauge(value) {
  if (value == null || !Number.isFinite(Number(value))) return { pct: 0.5, text: '—', word: 'нет оценки', tone: 'flat' };
  const v = Math.max(-2, Math.min(2, Number(value)));
  const word = v >= 1 ? 'сильно вверх' : v >= 0.15 ? 'вверх' : v <= -1 ? 'сильно вниз' : v <= -0.15 ? 'вниз' : 'нейтрально';
  return { pct: (v + 2) / 4, text: sign(v), word, tone: impactTone(v) };
}

// SVG path of the recent index; uses the stalkers' score, or the news tone when there is no model.
export function sparkline(history, w = 220, h = 44) {
  const pts = (history || []).map(p => p?.impact ?? p?.tone).map(v => (v == null ? null : Number(v)));
  const vals = pts.filter(v => Number.isFinite(v));
  if (vals.length < 2) return { path: '', zero: h / 2, last: vals[0] ?? null };
  const lim = Math.max(0.25, ...vals.map(Math.abs));
  const y = v => h / 2 - (v / lim) * (h / 2 - 3);
  const step = w / Math.max(1, pts.length - 1);
  let path = '', pen = false;
  pts.forEach((v, i) => {
    if (!Number.isFinite(v)) { pen = false; return; }
    path += `${pen ? 'L' : 'M'}${(i * step).toFixed(1)},${y(v).toFixed(1)}`;
    pen = true;
  });
  return { path, zero: h / 2, last: vals[vals.length - 1] };
}

export function ratedRows(rated, limit = 8) {
  return (rated || []).slice(0, limit).map(r => {
    const v = Number(r.impact);
    return {
      title: String(r.title || ''), why: String(r.why || ''), by: r.by ? `сталкер ${r.by}` : '',
      chip: Number.isFinite(v) ? sign(v, 0) : '?', tone: impactTone(v)
    };
  });
}

export function sourceChips(sw) {
  return swarmScene(sw).nodes.map(n => ({
    key: n.key, label: n.label, tone: n.tone,
    text: n.tone === 'bad' ? 'ошибка' : n.count ? String(n.count) : '0',
    title: n.tone === 'bad' ? n.error : n.tone === 'idle' ? 'Ответил, новых данных нет' : `${n.count} записей за последний сбор`
  }));
}

export function feedCheckText(results) {
  if (!results?.length) return 'Своих лент нет. Встроенные ленты проверяются при каждом сборе.';
  return results.map(r => `${r.ok ? '✓' : '✗'} ${r.name}: ${r.text}`).join('\n');
}
