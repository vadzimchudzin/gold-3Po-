// Aegis agents panel, pure part: state -> what the panel shows. Tested in Node.

const yes = (on, text) => [text, on ? 'включено' : 'выключено', on ? 'up' : ''];

export function agentsView(st) {
  const s = st?.settings || {};
  const a = st?.status || {};
  const live = Boolean(st?.running) && Boolean(st?.fresh);
  const stats = [
    ['Агенты', live ? 'работают' : st?.running ? 'запускаются' : 'остановлены', live ? 'up' : st?.running ? '' : 'down'],
    yes(Boolean(s.memoryDir), 'Память сделок'),
    ['Telegram', s.telegramTokenSet ? (s.telegramAllowed ? 'настроен' : 'нет вашего ID') : 'нет токена', s.telegramTokenSet && s.telegramAllowed ? 'up' : ''],
    ['Модель', s.modelName ? s.modelName.split('/').pop() : 'не задана', s.modelName ? 'up' : ''],
    yes(s.repair !== false, 'Ремонт'),
    ['Сбои сейчас', a.faults?.length ? String(a.faults.length) : 'нет', a.faults?.length ? 'down' : 'up']
  ];
  const m = a.memory_stats;
  const memory = m && m.trades
    ? [{ name: 'всего', trades: m.trades, pnl: m.pnl },
      ...Object.entries(m.by_strategy || {}).map(([name, x]) => ({ name, trades: x.trades, pnl: x.pnl }))]
      .map(r => ({ ...r, text: `${r.pnl >= 0 ? '+' : '−'}$${Math.abs(Math.round(r.pnl)).toLocaleString('ru-RU')}`, tone: r.pnl >= 0 ? 'up' : 'down' }))
    : [];
  const problems = [st?.problem, ...(a.faults || []).map(f => `Сбой: ${f.text}`), a.proposal ? 'Есть исправление кода, ждёт /apply в Telegram.' : '']
    .filter(Boolean);
  return { stats, memory, problems, log: (a.log || []).slice(-30).reverse(), running: Boolean(st?.running) };
}

// Fields of the two forms; secrets are sent only when typed (empty = keep the stored one).
export function formToUpdate(values) {
  const out = {};
  for (const [k, v] of Object.entries(values)) {
    if (['telegramToken', 'modelKey', 'speechKey'].includes(k)) { if (v) out[k] = v; continue; }
    out[k] = v;
  }
  return out;
}
