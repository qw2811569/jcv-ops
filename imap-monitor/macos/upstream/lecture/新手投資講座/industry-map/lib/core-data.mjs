import { createHash } from 'node:crypto';
export { canonicalJson, weekdayLabel } from './packet-projector.mjs';

export const sha256 = bytes => createHash('sha256').update(bytes).digest('hex');
export function dateValue(date) {
  if (typeof date !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(date)) throw new TypeError('YYYY-MM-DD required');
  const value = new Date(date + 'T00:00:00Z');
  if (!Number.isFinite(value.getTime()) || value.toISOString().slice(0, 10) !== date) throw new RangeError('invalid date');
  return value;
}
export function offsetDate(date, days) {
  const value = dateValue(date); value.setUTCDate(value.getUTCDate() + days);
  return value.toISOString().slice(0, 10);
}
export class GateError extends Error {
  constructor(code, detail, { affectedStockCodes, cause } = {}) {
    super(`${code}: ${detail}`, cause === undefined ? undefined : { cause });
    this.name = 'GateError'; this.code = code;
    // Internal diagnostics only. Receipt writers select and sanitize fields.
    this.affectedStockCodes = affectedStockCodes;
  }
}
export function requireGate(condition, code, detail, diagnostics) {
  if (!condition) {
    // Diagnostic collection must never replace the original gate failure.
    if (typeof diagnostics === 'function') { try { diagnostics = diagnostics(); } catch { diagnostics = undefined; } }
    throw new GateError(code, detail, diagnostics);
  }
}
