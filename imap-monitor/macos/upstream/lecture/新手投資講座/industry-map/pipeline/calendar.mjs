import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { canonicalJson, dateValue, offsetDate, sha256, weekdayLabel, requireGate } from '../lib/core-data.mjs';
import { validateSnapshot } from '../lib/snapshot-validation.mjs';

export const CALENDAR_URL = 'https://www.twse.com.tw/rwd/zh/holidaySchedule/holidaySchedule?response=json&queryYear=115';
export const calendarSourceUrl = year => `https://www.twse.com.tw/rwd/zh/holidaySchedule/holidaySchedule?response=json&queryYear=${year - 1911}`;
const members = calendar => calendar.schema === 'imap.calendar-set/v1' ? calendar.calendars : [calendar];
const group = calendars => calendars.length === 1 ? calendars[0] : { schema: 'imap.calendar-set/v1', calendars };
// Exact reviewed announcement and closure identity; empty price responses never add holidays.
const reviewedClosures = new Map([
  ['2026-10-23', '7c49f7dfce05f799d5a91ca390d987ef44b2b02b304bf136a0609ac0ba5cf3b4'],
]);
export function validateCalendar(calendar) {
  if (calendar?.schema === 'imap.calendar-set/v1') {
    validateSnapshot('calendar-set', calendar, 'G-CAL-01');
    for (const [index, item] of calendar.calendars.entries()) {
      requireGate(item?.schema === 'imap.calendar/v1' && (!index || calendar.calendars[index - 1].year < item.year), 'G-CAL-01', 'calendar years duplicate/out of order');
      validateCalendar(item);
    }
    return calendar;
  }
  validateSnapshot('calendar', calendar, 'G-CAL-01');
  requireGate(calendar?.schema === 'imap.calendar/v1' && calendar.status === 'source-verified', 'G-CAL-01', 'calendar unavailable');
  requireGate(calendar.source?.url === calendarSourceUrl(calendar.year)
    && sha256(calendar.source.bytes) === calendar.source.sha256, 'G-CAL-01', 'calendar source binding');
  let source;
  try { source = JSON.parse(calendar.source.bytes); }
  catch { requireGate(false, 'G-CAL-01', 'calendar source empty/wrong year'); }
  requireGate(source?.stat === 'ok' && source.queryYear === calendar.year && Array.isArray(source.data) && source.data.length > 0
    && source.data.every(row => Array.isArray(row) && typeof row[0] === 'string' && typeof row[1] === 'string'), 'G-CAL-01', 'calendar source empty/wrong year');
  const closed = source.data.filter(row => !/開始交易日|最後交易日/.test(row[1])).map(row => row[0]).sort();
  requireGate(canonicalJson(closed) === canonicalJson(calendar.holidays.map(row => row.date).sort()), 'G-CAL-01', 'holiday list drift');
  for (const row of calendar.holidays) requireGate(weekdayLabel(row.date) === row.label && row.date.startsWith(calendar.year + '-'), 'G-CAL-01', 'holiday year/weekday');
  dateValue(calendar.source.acquiredOn);
  const extraClosures = calendar.extraClosures ?? [];
  requireGate(new Set(extraClosures.map(row => row.date)).size === extraClosures.length, 'G-CAL-01', 'duplicate additional closure');
  for (const row of extraClosures) {
    requireGate(row.label === weekdayLabel(row.date) && row.date.startsWith(calendar.year + '-')
      && row.source.url === 'https://eshop.twse.com.tw/zh/' && sha256(row.source.bytes) === row.source.sha256
      && reviewedClosures.get(row.date) === sha256(canonicalJson(row)), 'G-CAL-01', 'additional closure needs reviewed official source binding');
  }
  return calendar;
}
export function defaultCalendar({ directory = new URL('../research/calendar/', import.meta.url) } = {}) {
  const dir = directory instanceof URL ? fileURLToPath(directory) : directory;
  const calendars = readdirSync(dir).filter(name => /^\d{4}\.json$/.test(name)).sort().map(name => {
    const calendar = JSON.parse(readFileSync(join(dir, name), 'utf8'));
    requireGate(calendar.year === Number(name.slice(0, 4)) && calendar.schema === 'imap.calendar/v1', 'G-CAL-01', 'calendar filename/year mismatch');
    return calendar;
  });
  requireGate(calendars.length > 0, 'G-CAL-01', 'calendar unavailable');
  return validateCalendar(group(calendars));
}
/** Reopen only an exact existing hash: adding future years/closures never rewrites old inputs. */
export function snapshotCalendar(snapshot, calendar) {
  validateCalendar(calendar); dateValue(snapshot.tradeDate);
  const years = members(calendar);
  const candidates = [calendar, ...years, ...years.slice(1).map((_, index) => group(years.slice(0, index + 1)))];
  for (const candidate of candidates) {
    if (snapshot.calendarSha256 === sha256(canonicalJson(candidate))) return candidate;
    const historical = group(members(candidate).map(item => {
      const result = structuredClone(item);
      result.extraClosures = (result.extraClosures ?? []).filter(row => row.date <= snapshot.tradeDate);
      if (!result.extraClosures.length) delete result.extraClosures;
      return result;
    }));
    if (snapshot.calendarSha256 === sha256(canonicalJson(historical))) return historical;
  }
  requireGate(false, 'G-CAL-01', 'historical calendar hash mismatch');
}
export function isTradeDate(date, calendar) {
  validateCalendar(calendar);
  const day = dateValue(date).getUTCDay();
  const selected = members(calendar).find(item => item.year === Number(date.slice(0, 4)));
  requireGate(selected, 'G-CAL-01', 'year outside calendar');
  return day !== 0 && day !== 6 && !selected.holidays.some(row => row.date === date)
    && !(selected.extraClosures ?? []).some(row => row.date === date);
}
/** Advisory only; the existing publication gate remains fail closed. */
export function calendarReadiness(asOfDate, calendar) {
  dateValue(asOfDate); validateCalendar(calendar);
  const year = Number(asOfDate.slice(0, 4)) + 1;
  if (asOfDate.slice(5, 7) !== '12' || members(calendar).some(item => item.year === year)) return [];
  return [{ code: 'calendar_unavailable', reason: 'next_year_calendar_missing', year, message: `下一年日曆缺：${year}；跨年期限與交易日窗口無法確認，需在下一年第一個交易日前簽核並採用官方日曆。` }];
}
/** Taipei civil time or an explicit offset instant; never a provider last row. */
export function expectedTradeDate(nowTaipei, calendar = defaultCalendar(), { marketStatus = 'complete' } = {}) {
  try {
    validateCalendar(calendar);
    requireGate(marketStatus === 'complete', 'G-CAL-01', 'official market status unknown');
    requireGate(typeof nowTaipei === 'string' && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\+08:00|Z)$/.test(nowTaipei), 'G-CAL-01', 'explicit instant required');
    dateValue(nowTaipei.slice(0, 10));
    requireGate(Number(nowTaipei.slice(11, 13)) < 24 && Number(nowTaipei.slice(14, 16)) < 60 && Number(nowTaipei.slice(17, 19)) < 60, 'G-CAL-01', 'invalid time');
    const instant = new Date(nowTaipei);
    requireGate(Number.isFinite(instant.getTime()), 'G-CAL-01', 'invalid instant');
    const parts = Object.fromEntries(new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Taipei', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', hourCycle: 'h23' }).formatToParts(instant).map(p => [p.type, p.value]));
    let date = `${parts.year}-${parts.month}-${parts.day}`;
    // Before the close, the most recent completed session is yesterday.
    if (Number(parts.hour) < 14) date = offsetDate(date, -1);
    for (let i = 0; i < 32; i++, date = offsetDate(date, -1)) if (isTradeDate(date, calendar)) return date;
  } catch { return 'unknown'; }
  return 'unknown';
}
