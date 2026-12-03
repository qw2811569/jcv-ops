import { GateError, sha256 } from '../lib/core-data.mjs';
import { dataCheckGroups, calendarChecks, earlyChecks, calendarCheckCodes, changeCheckCodes, officialReadFailureCodes } from './stop-checks.mjs';

export const STOP_STOCK_LIMIT = 50;
export const STOP_MESSAGE_LIMIT = 512;

/** Defense in depth; unknown free-form messages are omitted even after masking. */
export function redactStopMessage(value, canaries = []) {
  let text = String(value);
  for (const secret of canaries) if (typeof secret === 'string' && secret) text = text.replaceAll(secret, '[REDACTED]');
  return text
    .replace(/https?:\/\/[^\s<>"']+/gi, '[URL]')
    .replace(/\bBearer\s+[^\s,;"']+/gi, 'Bearer [REDACTED]')
    .replace(/\b(?:[A-Z][A-Z0-9_]*|token|api[_-]?key|password|secret|authorization)["']?\s*[=:]\s*(?:"[^"]*"|'[^']*'|[^\s,;]+)/gi, '[REDACTED]')
    .replace(/(^|[\s"'=])(?:file:\/\/)?(?:\/[^\s"'<>]+|[A-Z]:\\[^\s"'<>]+)/gi, '$1[PATH]')
    .replace(/\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b/g, '[REDACTED]');
}

function knownCheck(error) {
  if (!(error instanceof GateError)) return null;
  const detail = error.message.slice((error.code + ': ').length);
  if (error.code === 'G-DATA-03' && dataCheckGroups.has(detail)) return { detail, group: dataCheckGroups.get(detail) };
  if (error.code === 'G-CAL-01' && calendarChecks.has(detail)) return { detail, group: calendarCheckCodes.get(detail) ?? null };
  if (error.code === 'G-DATA-05' && changeCheckCodes.has(detail)) return { detail, group: changeCheckCodes.get(detail) };
  if (['IMAP_EARLY_NOT_AVAILABLE_EMPTY', 'IMAP_EARLY_NOT_AVAILABLE_DATE', 'IMAP_EARLY_NOT_AVAILABLE_CRITICAL'].includes(error.code)
    && earlyChecks.has(detail)) return { detail, group: null };
  return null;
}

// Quote fields can contain reflected text. Only this tiny literal vocabulary
// may be shown; everything else has a digest/length for private raw readback.
function quoteSummary(raw, canaries) {
  if (!raw || !['TWSE', 'TPEx'].includes(raw.market) || !/^\d{4}-\d{2}-\d{2}$/.test(raw.tradeDate)) return null;
  const field = value => {
    if (value === undefined || value === null) return { value: null, sha256: null, length: 0 };
    const text = String(value);
    const safe = /^(?:<p(?: style= color:(?:red|green))?>)?(?:[ +\-X0-9.,＋－−　]*|除權息|除權|除息|暫停交易|停止交易)(?:<\/p>)?$/.test(text.trim());
    return { value: text.length <= 96 && safe && !canaries.some(secret => typeof secret === 'string' && secret && text.includes(secret)) ? text : null,
      sha256: sha256(text), length: text.length };
  };
  return { market: raw.market, tradeDate: raw.tradeDate,
    rawSha256: /^[a-f0-9]{64}$/.test(raw.rawSha256 ?? '') ? raw.rawSha256 : null,
    fields: Object.fromEntries(['close', 'sign', 'change'].map(key => [key, field(raw[key])])) };
}

/** Additive private receipt projection; no stack, URL, env or arbitrary properties. */
export function stopDetail(error, { step = null, canaries = [] } = {}) {
  const missingReason = {};
  const gate = error instanceof GateError && /^[A-Z0-9_-]+$/.test(error.code) ? error.code : null;
  if (gate === null) missingReason.gate = 'NOT_A_RECOGNIZED_GATE_ERROR';
  let current = error; let selected = error; let check = knownCheck(selected);
  let sourceRead = error?.officialSourceRead;
  // Preserve the known underlying check through early and publication wrappers.
  for (let depth = 0; depth < 4 && current?.cause instanceof GateError; depth++) {
    current = current.cause;
    sourceRead ??= current.officialSourceRead;
    if (knownCheck(current)) { selected = current; check = knownCheck(current); }
  }
  const code = check?.group ?? null;
  if (code === null) missingReason.code = gate === 'G-DATA-03' ? 'CHECK_NOT_IN_JC51_CATALOGUE' : 'NO_JC51_DATA_GROUP';
  const subcase = check?.detail ?? null;
  if (subcase === null) missingReason.subcase = 'CHECK_NOT_IN_SAFE_CATALOGUE';
  const masked = check ? selected.code + ': ' + redactStopMessage(check.detail, canaries) : null;
  // Only reconstruct reviewed literal text; a masker cannot recognize arbitrary env values.
  const message = masked?.slice(0, STOP_MESSAGE_LIMIT) ?? null;
  if (message === null) missingReason.message = 'UNRECOGNIZED_FREE_FORM_TEXT_OMITTED';
  const rawCodes = selected?.affectedStockCodes ?? error?.affectedStockCodes
    ?? (selected?.code === 'G-CAL-01' && check ? [] : undefined);
  const codes = Array.isArray(rawCodes) && rawCodes.every(value => typeof value === 'string' && /^\d{4}$/.test(value))
    ? [...new Set(rawCodes)].sort() : null;
  if (codes === null) missingReason.affectedStockCodes = rawCodes === undefined ? 'CHECK_DID_NOT_IDENTIFY_STOCKS' : 'INVALID_STOCK_IDENTIFIERS_OMITTED';
  const validStep = /^S[1-6]$/.test(step ?? '') ? step : null;
  if (validStep === null) missingReason.step = 'RUN_STEP_UNAVAILABLE';
  const rawSummary = gate === 'G-DATA-05' && check ? quoteSummary(error.officialChange, canaries) : null;
  const readFailure = officialReadFailureCodes.has(code);
  const readAttempts = readFailure && Number.isInteger(sourceRead?.attempts) && sourceRead.attempts >= 1
    && sourceRead.attempts <= 3 && sourceRead.maxAttempts === 3 && ['network', 'body'].includes(sourceRead.lastFailure)
    ? { attempts: sourceRead.attempts, maxAttempts: 3, lastFailure: sourceRead.lastFailure } : null;
  return { gate, code, subcase, affectedStockCodes: codes?.slice(0, STOP_STOCK_LIMIT) ?? null,
    affectedStockCount: codes?.length ?? null, affectedStockCodesTruncated: codes ? codes.length > STOP_STOCK_LIMIT : null,
    message, messageTruncated: message !== null && masked.length > STOP_MESSAGE_LIMIT,
    step: validStep, missingReason, ...(rawSummary ? { rawSummary } : {}),
    ...(readFailure ? { category: 'official-source-read-failure' } : {}), ...(readAttempts ? { sourceRead: readAttempts } : {}) };
}
