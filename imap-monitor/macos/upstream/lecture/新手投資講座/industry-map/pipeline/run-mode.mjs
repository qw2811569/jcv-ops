import { requireGate, sha256 } from '../lib/core-data.mjs';
import { isTradeDate } from './calendar.mjs';
export function taipeiClock(now) {
  requireGate(now instanceof Date && Number.isFinite(now.getTime()), 'G-CAL-01', 'invalid run instant');
  const p = Object.fromEntries(new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Taipei', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).formatToParts(now).map(p => [p.type, p.value]));
  return { date: `${p.year}-${p.month}-${p.day}`, hhmm: p.hour + p.minute };
}
export function runScope({ now, tradeDate, calendar, scheduled = false }) {
  const clock = taipeiClock(now);
  if (scheduled && clock.hhmm < '1830' && !isTradeDate(clock.date, calendar) && new Date(clock.date + 'T00:00:00Z').getUTCDay() !== 6) return 'skip';
  if (tradeDate === clock.date && isTradeDate(clock.date, calendar) && clock.hhmm < '1830') {
    requireGate(clock.hhmm >= '1510', 'IMAP_EARLY_BEFORE_WINDOW', 'early window has not started');
    return 'critical-early';
  }
  return 'full';
}
export function timedReleaseId(tradeDate, now, assembledBytes) {
  return `${taipeiClock(now).date.replaceAll('-', '')}-${taipeiClock(now).hhmm}-${sha256(assembledBytes).slice(0, 8)}`;
}
