// Pure formatting for the Aegis panel, kept apart from the DOM so it can be tested in Node.

export const SLEEVES = {
  asia: { title: 'Азия · лонг на ночь', schedule: 'вход 18:05 · выход 02:00 · вт–пт' },
  london_range: { title: 'Лондон · ночной диапазон', schedule: 'диапазон 20:00–01:00 · пробой до 14:00' },
  london_30m: { title: 'Лондон · первые 30 минут', schedule: 'диапазон 03:00–03:30 · выход 16:00' },
  ny_orb15: { title: 'Нью-Йорк · первые 15 минут', schedule: 'диапазон 09:30–09:45 · выход 16:00' },
  williams: { title: 'Williams · пробой от открытия', schedule: 'от цены 18:05 ± ½ вчерашнего диапазона · выход 16:30' }
};

export function money(value, currency = 'USD') {
  const n = Number(value) || 0;
  const sign = currency === 'USD' || !currency ? '$' : '';
  return `${sign}${n.toLocaleString('ru-RU', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}${sign ? '' : ' ' + currency}`;
}

export function pct(value) {
  const n = Number(value) || 0;
  return `${n > 0 ? '+' : n < 0 ? '−' : ''}${Math.abs(n).toFixed(2).replace('.', ',')}%`;
}

export function statusView(state = {}) {
  const s = state.status || {};
  let label = 'ВЫКЛЮЧЕН', tone = 'off';
  if (state.wanted && !state.running) { label = 'ЗАПУСК…'; tone = 'warn'; }
  if (state.running) { label = 'ТОРГУЕТ'; tone = 'ok'; }
  if (state.running && !state.fresh) { label = 'НЕТ СВЯЗИ'; tone = 'warn'; }
  if (state.running && state.paused) { label = 'ПАУЗА ВХОДОВ'; tone = 'warn'; }
  if (state.running && s.halted === 'day') { label = 'СТОП ДО ЗАВТРА'; tone = 'bad'; }
  if (state.running && s.halted === 'dd') { label = 'СТОП ПО ПРОСАДКЕ'; tone = 'bad'; }
  if (!state.wanted && state.running) { label = 'ОСТАНАВЛИВАЕТСЯ'; tone = 'warn'; }
  const account = s.account
    ? `${s.demo ? 'ДЕМО' : 'РЕАЛЬНЫЙ'} · #${s.account} · ${s.server || ''}`.trim()
    : 'СЧЁТ MT5 —';
  return { label, tone, account, problem: state.problem || '' };
}

export function sleeveView(status = {}) {
  const positions = status.positions || [], orders = status.orders || [];
  return (status.sleeves || []).map(sl => {
    const meta = SLEEVES[sl.name] || { title: sl.name, schedule: '' };
    const pos = positions.find(p => p.sleeve === sl.name);
    const ord = orders.filter(o => o.sleeve === sl.name);
    let state = 'ждёт времени', tone = 'idle';
    if (sl.done && !sl.placed) { state = 'сегодня без входа'; tone = 'idle'; }
    if (sl.placed && !ord.length && !pos) { state = 'сделка завершена'; tone = 'idle'; }
    if (ord.length) { state = ord.length > 1 ? 'ордера на пробой' : 'ордер на пробой'; tone = 'armed'; }
    if (pos) {
      const side = pos.side > 0 ? 'лонг' : 'шорт';
      state = `${side} ${Number(pos.lots).toFixed(2)} от ${Number(pos.entry).toFixed(2)}`;
      tone = pos.side > 0 ? 'long' : 'short';
    }
    if (sl.closed && !pos) { state = 'закрыта до завтра'; tone = 'idle'; }
    return { name: sl.name, title: meta.title, schedule: meta.schedule, state, tone };
  });
}
