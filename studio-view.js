// Strategy Studio, pure part: strategy file <-> editor form, a one-line summary, and backtest
// result formatting. No DOM here, so it is tested in Node.

export const DAYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'];
export const DAY_RU = { mon: 'пн', tue: 'вт', wed: 'ср', thu: 'чт', fri: 'пт', sat: 'сб', sun: 'вс' };
export const ENTRY_RU = { range_breakout: 'Пробой диапазона', volatility_breakout: 'Пробой от открытия (Williams)', market: 'Вход по рынку в время' };
export const STOP_RU = { range_opposite: 'за другой стороной диапазона', entry_open: 'на цене открытия', usd: 'в $ от входа', pct: 'в % от цены', atr: 'в ATR', none: 'без стопа (только по времени)' };

const num = v => (v === '' || v == null || !Number.isFinite(Number(v)) ? undefined : Number(v));
const put = (o, k, v) => { if (v !== undefined && v !== '' && v !== null) o[k] = v; };

// The form is a flat object of strings/booleans; the file is the nested JSON the engine reads.
export function specToForm(s = {}) {
  const e = s.entry || {}, r = e.range || {}, st = s.stop || {}, sz = s.sizing || {};
  const days = s.days || DAYS.slice(0, 5);
  return {
    name: s.name || '', enabled: s.enabled !== false,
    ...Object.fromEntries(DAYS.map(d => [`day_${d}`, days.includes(d)])),
    entry: e.type || 'range_breakout',
    rangeFrom: r.from || '', rangeTo: r.to || '', skipBars: r.skip_bars ?? '', minBarsPct: r.min_bars_pct ?? '',
    minRange: e.min_range_usd ?? '', maxRange: e.max_range_usd ?? '', buffer: e.buffer_pct ?? '',
    direction: e.direction || 'both', at: e.at || '', windowMin: e.window_min ?? '', k: e.k ?? '',
    side: e.side || 'long',
    risk: sz.risk_pct ?? '', notional: sz.notional_x ?? '',
    stop: st.type || (e.type === 'market' ? 'none' : e.type === 'volatility_breakout' ? 'entry_open' : 'range_opposite'),
    stopValue: st.value ?? '', atrBars: st.atr_bars ?? '', cap: st.cap_pct ?? '',
    target: s.target?.r ?? '', breakeven: s.breakeven_r ?? '',
    cancelAt: s.cancel_entries_at || '', exitAt: s.exit_at || ''
  };
}

export function formToSpec(f) {
  const s = { name: String(f.name || '').trim() };
  if (f.enabled === false) s.enabled = false;
  const sizing = {};
  if (f.stop === 'none') put(sizing, 'notional_x', num(f.notional)); else put(sizing, 'risk_pct', num(f.risk));
  s.sizing = sizing;
  s.days = DAYS.filter(d => f[`day_${d}`]);
  const e = { type: f.entry };
  if (f.entry === 'range_breakout') {
    const r = { from: f.rangeFrom, to: f.rangeTo };
    put(r, 'skip_bars', num(f.skipBars)); put(r, 'min_bars_pct', num(f.minBarsPct));
    e.range = r;
    put(e, 'min_range_usd', num(f.minRange)); put(e, 'max_range_usd', num(f.maxRange));
    put(e, 'buffer_pct', num(f.buffer));
    if (f.direction && f.direction !== 'both') e.direction = f.direction;
  } else {
    e.at = f.at; put(e, 'window_min', num(f.windowMin));
    if (f.entry === 'volatility_breakout') {
      put(e, 'k', num(f.k));
      if (f.direction && f.direction !== 'both') e.direction = f.direction;
    } else e.side = f.side || 'long';
  }
  s.entry = e;
  const st = { type: f.stop };
  if (['usd', 'pct', 'atr'].includes(f.stop)) put(st, 'value', num(f.stopValue));
  if (f.stop === 'atr') put(st, 'atr_bars', num(f.atrBars));
  put(st, 'cap_pct', num(f.cap));
  s.stop = st;
  if (f.stop !== 'none') s.target = { r: num(f.target) ?? 2 };
  put(s, 'breakeven_r', num(f.breakeven));
  put(s, 'cancel_entries_at', f.cancelAt || undefined);
  put(s, 'exit_at', f.exitAt || undefined);
  return s;
}

export function describe(s = {}) {
  const e = s.entry || {};
  const days = (s.days || DAYS.slice(0, 5));
  const d = days.length === 7 ? 'все дни' : days.length === 5 && DAYS.slice(0, 5).every(x => days.includes(x)) ? 'пн–пт' : days.map(x => DAY_RU[x]).join(',');
  let what = '';
  if (e.type === 'range_breakout') what = `диапазон ${e.range?.from}–${e.range?.to}, пробой ${e.direction === 'long' ? 'вверх' : e.direction === 'short' ? 'вниз' : 'в обе стороны'}`;
  else if (e.type === 'volatility_breakout') what = `от цены ${e.at} ± ${e.k ?? 0.5}× вчерашнего диапазона`;
  else if (e.type === 'market') what = `${e.side === 'short' ? 'шорт' : 'лонг'} в ${e.at}`;
  const tgt = s.target?.r ? `цель ${s.target.r}R` : 'без цели';
  const size = s.sizing?.risk_pct != null ? `риск ${s.sizing.risk_pct}%` : `объём ×${s.sizing?.notional_x}`;
  return `${what} · ${tgt} · выход ${s.exit_at || '—'} · ${size} · ${d}`;
}

const fmt = (n, d = 2) => (Number(n) || 0).toFixed(d).replace('.', ',');
const signed = (n, d = 2) => `${n > 0 ? '+' : n < 0 ? '−' : ''}${fmt(Math.abs(n), d)}`;

export function resultView(r) {
  if (!r) return null;
  const stats = [
    ['Доходность', `${signed(r.return_pct)}%`, r.return_pct >= 0 ? 'up' : 'down'],
    ['В год', `${signed(r.cagr_pct)}%`, r.cagr_pct >= 0 ? 'up' : 'down'],
    ['Макс. просадка', `${fmt(r.max_dd_pct)}%`, r.max_dd_pct > 20 ? 'down' : ''],
    ['Шарп', fmt(r.sharpe), r.sharpe >= 1 ? 'up' : ''],
    ['Сделок', String(r.trades), ''],
    ['Прибыльных', `${fmt(r.win_rate_pct, 1)}%`, ''],
    ['Профит-фактор', r.profit_factor == null ? '—' : fmt(r.profit_factor), (r.profit_factor || 0) >= 1.2 ? 'up' : ''],
    ['Итог', `$${Math.round(r.end_equity).toLocaleString('ru-RU')}`, '']
  ];
  const strategies = Object.entries(r.by_strategy || {}).map(([name, s]) => ({
    name, trades: s.trades, win: s.trades ? `${fmt(s.wins / s.trades * 100, 0)}%` : '—',
    pnl: `${s.pnl >= 0 ? '+' : '−'}$${Math.abs(Math.round(s.pnl)).toLocaleString('ru-RU')}`, tone: s.pnl >= 0 ? 'up' : 'down'
  })).sort((a, b) => b.trades - a.trades);
  const years = Object.entries(r.by_year_pct || {}).map(([y, p]) => ({ year: y, pct: `${signed(p)}%`, tone: p >= 0 ? 'up' : 'down' }));
  const period = r.from ? `${r.from.slice(0, 10)} — ${r.to.slice(0, 10)}` : '';
  return { stats, strategies, years, period, curve: (r.curve || []).map(x => x[1]) };
}
