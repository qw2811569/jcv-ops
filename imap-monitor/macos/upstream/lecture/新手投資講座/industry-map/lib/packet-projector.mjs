import { createHash } from 'node:crypto';

const ASSEMBLED_SCHEMA = 'imap.assembled/v1';
const PACKET_SCHEMA = 'imap.packet/v1';
const RELEASE_ID = /^[0-9]{8}-[0-9]{4}-[0-9a-f]{8}$/;
const CIVIL_DAY = /^([0-9]{4})-([0-9]{2})-([0-9]{2})$/;
const SECRET_PARAM = /(^|[_.-])(access_?token|token|api_?key|key|secret|sig|signature|auth|session|session_?id|password|pwd)($|[_.-])/i;
const WEEKDAYS = Object.freeze(['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat']);
const MONTH_OFFSETS = Object.freeze([0, 3, 2, 5, 0, 3, 5, 1, 4, 6, 2, 4]);
const SEATS = Object.freeze(['priority', 'watch', 'none']);
const DIRECTION_FIELDS = Object.freeze([
  'directionId', 'direction', 'status', 'representative', 'close', 'scores',
  'seat', 'seatExclusions', 'valuation', 'majorGaps', 'factorGaps', 'expiry',
  'headline', 'scenarios', 'rankingSensitivity', 'diff',
]);

function isRecord(value) {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function requireRecord(value, label) {
  if (!isRecord(value)) throw new TypeError(`${label} must be an object`);
}

// Serialize keys directly: rebuilding a sorted object and then stringifying it
// would reorder integer-looking keys numerically instead of lexicographically.
function encodeJson(value, depth, ancestors) {
  if (value === null) return 'null';
  if (typeof value === 'string' || typeof value === 'boolean') {
    return JSON.stringify(value);
  }
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) throw new RangeError('JSON numbers must be finite');
    return JSON.stringify(value);
  }
  if (typeof value !== 'object') throw new TypeError('expected a JSON value');

  const array = Array.isArray(value);
  const prototype = Object.getPrototypeOf(value);
  if (!array && prototype !== Object.prototype && prototype !== null) {
    throw new TypeError('JSON objects must be plain objects');
  }
  if (ancestors.has(value)) throw new TypeError('cyclic JSON value');
  ancestors.add(value);
  try {
    const indent = '  '.repeat(depth + 1);
    const closingIndent = '  '.repeat(depth);
    const parts = [];
    if (array) {
      // Index iteration rejects holes/undefined rather than silently losing data.
      for (let index = 0; index < value.length; index += 1) {
        parts.push(indent + encodeJson(value[index], depth + 1, ancestors));
      }
      return parts.length === 0 ? '[]' : `[\n${parts.join(',\n')}\n${closingIndent}]`;
    }
    for (const key of Object.keys(value).sort()) {
      parts.push(`${indent}${JSON.stringify(key)}: ${encodeJson(value[key], depth + 1, ancestors)}`);
    }
    return parts.length === 0 ? '{}' : `{\n${parts.join(',\n')}\n${closingIndent}}`;
  } finally {
    ancestors.delete(value);
  }
}

/** Canonical JSON: recursively sorted keys, two spaces, one terminal newline. */
export function canonicalJson(value) {
  return encodeJson(value, 0, new Set()) + '\n';
}

// Validate JSON first, then clone without normalizing primitive values (such as
// negative zero). No returned public object aliases the input.
function copyJson(value) {
  canonicalJson(value);
  return structuredClone(value);
}

function readCivilDay(date) {
  if (typeof date !== 'string') throw new TypeError('date must be a string');
  const match = CIVIL_DAY.exec(date);
  // The $ anchor alone also permits a final newline in JavaScript.
  if (match === null || match[0] !== date) throw new RangeError('invalid date format');
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  if (year < 1 || month < 1 || month > 12) throw new RangeError('invalid calendar date');
  const leap = year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0);
  const monthLengths = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
  if (day < 1 || day > monthLengths[month - 1]) throw new RangeError('invalid calendar date');
  return { year, month, day };
}

/** Gregorian weekday via Sakamoto's integer algorithm, independent of timezone. */
export function weekdayLabel(date) {
  const { year, month, day } = readCivilDay(date);
  const adjustedYear = month < 3 ? year - 1 : year;
  const weekday = (
    adjustedYear + Math.floor(adjustedYear / 4) - Math.floor(adjustedYear / 100)
    + Math.floor(adjustedYear / 400) + MONTH_OFFSETS[month - 1] + day
  ) % 7;
  return `${date}(${WEEKDAYS[weekday]})`;
}

function validateAssembled(assembled, releaseId) {
  requireRecord(assembled, 'assembled');
  if (assembled.schema !== ASSEMBLED_SCHEMA) throw new RangeError('invalid assembled schema');
  const releaseMatch = typeof releaseId === 'string' ? RELEASE_ID.exec(releaseId) : null;
  if (releaseMatch === null || releaseMatch[0] !== releaseId) {
    throw new RangeError('invalid releaseId');
  }
  readCivilDay(assembled.marketTradeDate);
  readCivilDay(assembled.evaluationDate);

  if (!Array.isArray(assembled.directions) || assembled.directions.length === 0) {
    throw new TypeError('directions must be a nonempty array');
  }
  requireRecord(assembled.coverage, 'coverage');
  if (assembled.coverage.directions !== assembled.directions.length) {
    throw new RangeError('coverage.directions must equal directions.length');
  }

  const ids = new Set();
  const codes = new Set();
  for (const direction of assembled.directions) {
    requireRecord(direction, 'direction');
    if (!Number.isSafeInteger(direction.directionId)) {
      throw new TypeError('directionId must be a safe integer');
    }
    requireRecord(direction.representative, 'representative');
    const code = direction.representative.code;
    if (typeof code !== 'string') throw new TypeError('representative.code must be a string');
    if (ids.has(direction.directionId)) throw new RangeError('duplicate directionId');
    if (codes.has(code)) throw new RangeError('duplicate representative.code');
    ids.add(direction.directionId);
    codes.add(code);

    if (!SEATS.includes(direction.seat)) throw new RangeError('invalid seat');
    requireRecord(direction.valuation, 'valuation');
    const valuation = direction.valuation;
    if (typeof valuation.method !== 'string') throw new TypeError('valuation.method must be a string');
    if (valuation.method === 'none') {
      if (valuation.upsidePct !== null) throw new RangeError('method none requires null upsidePct');
    } else if (!isRecord(valuation.upsidePct)
        || !Object.hasOwn(valuation.upsidePct, 'exact')
        || !Object.hasOwn(valuation.upsidePct, 'display')) {
      throw new TypeError('upsidePct requires exact and display');
    }
    if (typeof direction.headline !== 'string' || /[{}]/.test(direction.headline)) {
      throw new RangeError('headline must be a string without unfilled slots');
    }
    if (!Array.isArray(direction.sources)) throw new TypeError('sources must be an array');
    for (const field of DIRECTION_FIELDS) {
      if (!Object.hasOwn(direction, field)) throw new TypeError(`missing direction field: ${field}`);
    }
  }
}

function isPublicUrl(url) {
  if (typeof url !== 'string') return false;
  try {
    const parsed = new URL(url);
    if (parsed.protocol !== 'https:' || parsed.username !== '' || parsed.password !== '') {
      return false;
    }
    for (const name of parsed.searchParams.keys()) {
      if (SECRET_PARAM.test(name)) return false;
    }
    return true;
  } catch {
    return false;
  }
}

function publicSources(sources) {
  const kept = [];
  const seen = new Set();
  let internalSourceCount = 0;
  for (const source of sources) {
    // Presence, not truthiness: even null/empty internal references are private.
    if (!isRecord(source) || 'internalRef' in source || !isPublicUrl(source.url)) {
      internalSourceCount += 1;
      continue;
    }
    // Valid public duplicates do not increase the internal count (fixture rule).
    if (seen.has(source.url)) continue;
    if (typeof source.scope !== 'string' || typeof source.label !== 'string') {
      throw new TypeError('public sources require string scope and label');
    }
    seen.add(source.url);
    // Keep the original URL, not its normalized spelling or additional metadata.
    kept.push({ scope: source.scope, label: source.label, url: source.url });
  }
  return { sources: kept, internalSourceCount };
}

/** Explicit public projection; no I/O, clock, randomness, or input mutation. */
export function projectPacket(assembled, { releaseId }) {
  validateAssembled(assembled, releaseId);
  const directions = [...assembled.directions]
    .sort((left, right) => left.directionId - right.directionId)
    .map((direction) => {
      const projected = Object.fromEntries(
        DIRECTION_FIELDS.map((field) => [field, copyJson(direction[field])]),
      );
      return { ...projected, ...(direction.filingStatus ? { filingStatus: copyJson(direction.filingStatus) } : {}), ...publicSources(direction.sources) };
    });
  const packet = {
    schema: PACKET_SCHEMA,
    releaseId,
    marketTradeDate: assembled.marketTradeDate,
    marketTradeDateLabel: weekdayLabel(assembled.marketTradeDate),
    evaluationDate: assembled.evaluationDate,
    judgment: copyJson(assembled.judgment),
    rubric: copyJson(assembled.rubric),
    baselineRef: copyJson(assembled.baseline),
    coverage: copyJson(assembled.coverage),
    directions,
  };
  const bytes = canonicalJson(packet);
  const sha256 = createHash('sha256').update(bytes, 'utf8').digest('hex');
  return { packet, bytes, sha256 };
}
