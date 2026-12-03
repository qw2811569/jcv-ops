// Offline projections only. Never forward arbitrary producer errors or strings.
import { expectedTradeDate, isTradeDate } from '../../lecture/新手投資講座/industry-map/pipeline/calendar.mjs';
import { offsetDate } from '../../lecture/新手投資講座/industry-map/lib/core-data.mjs';
import { dataCheckGroups, calendarChecks, earlyChecks, changeCheckCodes, stopDiagnosticCodes, officialReadFailureCodes, calendarCheckCodes } from '../../lecture/新手投資講座/industry-map/pipeline/stop-checks.mjs';
import { redactStopMessage, STOP_MESSAGE_LIMIT, STOP_STOCK_LIMIT } from '../../lecture/新手投資講座/industry-map/pipeline/stop-detail.mjs';

export const STOP_THRESHOLD = 3;
export const RELEASE_LAG_LIMIT = 2;
export const HEARTBEAT_MAX_MS = 30 * 60 * 1000;
// Exact literals from run-live and its gates, publisher status, and watchdog.
const reasons = new Set([
  'OK', 'G-CAL-01', 'G-DATA-01', 'G-DATA-02', 'G-DATA-03', 'G-DATA-04', 'G-DATA-05',
  'G-DET-01', 'G-DIFF-01', 'G-ENG-01', 'G-ENG-02', 'G-ENG-03', 'G-PROV-01', 'G-PUB-01',
  'G-REND-01', 'G-REND-02', 'G-REND-03', 'G-REND-04',
  'FINMIND_BUDGET_BUSY', 'FINMIND_CACHE_INVALID', 'FINMIND_CREDENTIAL_UNAVAILABLE', 'FINMIND_DAILY_LIMIT',
  'FINMIND_ENDPOINT_UNAVAILABLE', 'FINMIND_HTTP_ERROR', 'FINMIND_QUOTA_LOW', 'FINMIND_QUOTA_UNKNOWN',
  'FINMIND_REFRESH_LIMIT', 'FINMIND_REQUEST_INVALID', 'FINMIND_RESPONSE_INVALID', 'FINMIND_STATE_INVALID', 'FINMIND_TOKEN_REQUIRED',
  'IMAP_DEADLINE_MISSED', 'IMAP_EARLY_BEFORE_WINDOW', 'IMAP_EARLY_NETWORK_FORBIDDEN', 'IMAP_EARLY_NOT_AVAILABLE',
  'IMAP_EARLY_NOT_AVAILABLE_CRITICAL', 'IMAP_EARLY_NOT_AVAILABLE_DATE', 'IMAP_EARLY_NOT_AVAILABLE_EMPTY',
  'IMAP_HISTORICAL_REPLAY_FORBIDDEN', 'IMAP_LOCK_UNAVAILABLE', 'IMAP_PUBLISH_BUSY', 'IMAP_ROLLED_BACK',
  'IMAP_RUNTIME_ERROR', 'IMAP_RUN_BUSY', 'IMAP_STATUS_INVALID', 'SECRET_IN_RESPONSE',
]);
export const reasonLabel = value => reasons.has(value) ? value : '未記錄';
export const stopDetailCodeLabel = value => stopDiagnosticCodes.has(value) ? value : '未記錄';
export function stopDetailLabel(detail) {
  const gate = reasonLabel(detail?.gate);
  const code = stopDetailCodeLabel(detail?.code);
  const value = detail?.subcase;
  const prefixes = [];
  if (dataCheckGroups.has(value)) prefixes.push('G-DATA-03');
  if (calendarChecks.has(value)) prefixes.push('G-CAL-01');
  if (changeCheckCodes.has(value)) prefixes.push('G-DATA-05');
  if (earlyChecks.has(value)) prefixes.push('IMAP_EARLY_NOT_AVAILABLE_EMPTY', 'IMAP_EARLY_NOT_AVAILABLE_DATE', 'IMAP_EARLY_NOT_AVAILABLE_CRITICAL');
  const subcase = prefixes.length ? value : '未記錄';
  // Reconstruct only JC-52 catalogue messages. Redaction of arbitrary input
  // alone cannot establish that an unknown string contains no credential.
  const messages = prefixes.map(prefix => `${prefix}: ${redactStopMessage(value)}`.slice(0, STOP_MESSAGE_LIMIT));
  const message = messages.includes(detail?.message) ? detail.message : '未記錄';
  const stocks = detail?.affectedStockCodes;
  const codes = Array.isArray(stocks) && stocks.every(v => typeof v === 'string' && /^\d{4}$/.test(v))
    ? [...new Set(stocks)].slice(0, STOP_STOCK_LIMIT) : null;
  const step = typeof detail?.step === 'string' && /^S[1-6]$/.test(detail.step) ? detail.step : '未記錄';
  const readFailure = detail?.category === 'official-source-read-failure' && officialReadFailureCodes.has(code) && calendarCheckCodes.get(value) === code;
  return `gate：${gate}\ncode：${code}\nsubcase：${subcase}\naffectedStockCodes：${codes ? codes.join('、') || '[]' : '未記錄'}\nmessage：${message}\nstep：${step}${readFailure ? '\n分類：官方來源讀取失敗' : ''}`;
}
export function stopEpisodes(scheduled = []) {
  const ordered = [...scheduled].sort((a, b) => Date.parse(a.startedAt) - Date.parse(b.startedAt) || a.attemptId.localeCompare(b.attemptId));
  const episodes = []; let current = [];
  for (const attempt of ordered) {
    if (attempt.status === 'STOP') current.push(attempt);
    else { if (current.length >= STOP_THRESHOLD) episodes.push(current); current = []; }
  }
  if (current.length >= STOP_THRESHOLD) episodes.push(current);
  return { episodes, current: current.length >= STOP_THRESHOLD ? current : null };
}
export function releaseLag(date, now, calendar) {
  const latest = expectedTradeDate(now.toISOString().replace(/\.\d{3}Z$/, 'Z'), calendar);
  if (latest === 'unknown' || !isTradeDate(date, calendar) || date > latest) throw Error('MONITOR_CALENDAR_UNAVAILABLE');
  let lag = 0, firstMissingDate = null;
  for (let d = offsetDate(date, 1), count = 0; d <= latest; d = offsetDate(d, 1), count++) {
    if (count >= 370) throw Error('MONITOR_CALENDAR_UNAVAILABLE');
    if (isTradeDate(d, calendar)) { lag++; firstMissingDate ??= d; }
  }
  return { lag, latest, firstMissingDate };
}
