#!/usr/bin/env node
import { isMainModule } from '../../lecture/新手投資講座/industry-map/lib/is-main-module.mjs';
// Candidate local-only adapter. Import starts no reader, writer or transport.
import net from 'node:net';
import { constants } from 'node:fs';
import { open, lstat, readlink, readdir, opendir, mkdir, rename, rm } from 'node:fs/promises';
import { join, resolve, dirname, isAbsolute } from 'node:path';
import { randomUUID } from 'node:crypto';
import { sha256, dateValue, offsetDate, weekdayLabel } from '../../lecture/新手投資講座/industry-map/lib/core-data.mjs';
import { validatePacket } from '../../lecture/新手投資講座/industry-map/lib/packet-validation.mjs';
import { defaultCalendar, isTradeDate, expectedTradeDate } from '../../lecture/新手投資講座/industry-map/pipeline/calendar.mjs';
import { taipeiClock } from '../../lecture/新手投資講座/industry-map/pipeline/run-mode.mjs';
import { withFileLock } from '../../lecture/新手投資講座/industry-map/pipeline/run-lock.mjs';
import { stopEpisodes, releaseLag, reasonLabel, stopDetailCodeLabel, stopDetailLabel, STOP_THRESHOLD, RELEASE_LAG_LIMIT, HEARTBEAT_MAX_MS } from './monitor-health.mjs';

export const SOCKET_FILE = '/run/jcv-imap-alert/sender.sock';
import { DAILY_LIMIT } from '../../lecture/新手投資講座/industry-map/pipeline/finmind-policy.mjs';
export { DAILY_LIMIT };
export const CURRENT_FULL_ESTIMATE = 17; // Includes user_info; not measured billing.
export const ATTEMPT_MAX_MS = 30 * 60 * 1000; // Effective publisher TimeoutStartSec=30min.
export const MAX_ATTEMPT_FILES = 8192;
const MAX_OUTBOX_BYTES = 16 * 1024 * 1024;
const ID = /^\d{8}-\d{4}-[a-f0-9]{8}$/;
const HASH = /^[a-f0-9]{64}$/;
const UUID = /^[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$/;
const ATTEMPT_FILE = /^([a-f0-9-]{36})-(start|finish|busy)\.json$/;
const scopes = ['full', 'critical-early'];
const integer = v => Number.isSafeInteger(v) && v >= 0;
const object = v => v !== null && typeof v === 'object' && !Array.isArray(v);
function requireValue(v) { if (!v) throw Error('MONITOR_INPUT_INVALID'); }
function json(bytes) { const v = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes)); requireValue(object(v)); return v; }
function validDate(v) { requireValue(typeof v === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(v)); dateValue(v); return v; }
const instant = v => {
  if (typeof v !== 'string' || !/^\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d{3})?(?:Z|\+08:00)$/.test(v)) return false;
  try { validDate(v.slice(0, 10)); return Number.isFinite(Date.parse(v)); } catch { return false; }
};
function validId(v) {
  if (typeof v !== 'string' || v.length !== 22 || !ID.test(v) || !/^(?:[01]\d|2[0-3])[0-5]\d$/.test(v.slice(9, 13))) return false;
  try { validDate(`${v.slice(0, 4)}-${v.slice(4, 6)}-${v.slice(6, 8)}`); return true; } catch { return false; }
}
function attemptName(v) { const m = typeof v === 'string' && ATTEMPT_FILE.exec(v); return m && m[0] === v && UUID.test(m[1]) ? m : null; }
function unchanged(a, b) { if (!Buffer.from(a).equals(Buffer.from(b))) throw Error('MONITOR_SNAPSHOT_RACING'); }
async function directory(path) { const stat = await lstat(path); requireValue(stat.isDirectory() && !stat.isSymbolicLink()); }
// Trusted ancestors/readonly ACLs remain prerequisites, not an openat sandbox.
async function localBytes(root, relative, maxBytes = 8 * 1024 * 1024) {
  await directory(root); const parts = relative.split('/'); let path = root;
  for (let i = 0; i < parts.length; i++) {
    const part = parts[i]; requireValue(part && part !== '.' && part !== '..'); path = join(path, part);
    const stat = await lstat(path);
    requireValue(!stat.isSymbolicLink() && (i === parts.length - 1 ? stat.isFile() : stat.isDirectory()));
  }
  const handle = await open(path, constants.O_RDONLY | constants.O_NOFOLLOW);
  try { const stat = await handle.stat(); requireValue(stat.isFile() && stat.size <= maxBytes); const bytes = await handle.readFile(); requireValue(bytes.length <= maxBytes); return bytes; }
  finally { await handle.close(); }
}
export function createLocalReader({ root = '/var/lib/jcv-imap', siteRoot = join(root, 'site') } = {}) {
  root = resolve(root); siteRoot = resolve(siteRoot);
  async function currentId() {
    await directory(root); await directory(siteRoot);
    const path = join(siteRoot, 'current'); requireValue((await lstat(path)).isSymbolicLink());
    const target = await readlink(path); const id = target.slice('releases/'.length);
    requireValue(validId(id) && target === 'releases/' + id); return id;
  }
  const reader = async command => {
    await directory(root);
    if (command === 'status') return localBytes(siteRoot, 'status.json');
    const paths = { calls: 'state/finmind-calls.json', quota: 'state/finmind-quota.json', run: 'runs/latest.json' };
    if (Object.hasOwn(paths, command)) return localBytes(root, paths[command]);
    if (command === 'attempt-files') {
      await directory(join(root, 'runs')); await directory(join(root, 'runs/attempts'));
      const names = [];
      // Stop enumeration at the bound; never silently drop older accidents.
      for await (const e of await opendir(join(root, 'runs/attempts'))) {
        requireValue(names.length < MAX_ATTEMPT_FILES && attemptName(e.name) && e.isFile() && !e.isSymbolicLink()); names.push(e.name);
      }
      return Buffer.from(JSON.stringify({ names: names.sort() }));
    }
    if (command.startsWith('attempt ')) {
      const name = command.slice(8); const match = attemptName(name); requireValue(match);
      return localBytes(root, 'runs/attempts/' + name, match[2] === 'finish' ? 256 * 1024 : 4096);
    }
    if (command === 'latest') {
      const id = await currentId(); const statusBytes = await reader('status');
      const status = validateStatus(json(statusBytes)); requireValue(status.activeReleaseId === id);
      const record = await releaseRecord(reader, id);
      unchanged(record.internalBytes, await reader('manifest ' + id)); unchanged(record.publicBytes, await reader('release ' + id)); unchanged(record.bytes, await reader('packet ' + id));
      unchanged(statusBytes, await reader('status')); if (id !== await currentId()) throw Error('MONITOR_SNAPSHOT_RACING');
      return Buffer.from(JSON.stringify({ releaseId: id, statusReleaseId: id, marketTradeDate: record.packet.marketTradeDate, packetSha256: record.packetSha256, packetBytes: record.bytes.length, internalManifestSha256: sha256(record.internalBytes), publicManifestSha256: sha256(record.publicBytes) }));
    }
    if (command === 'release-ids') {
      await directory(siteRoot); await directory(join(siteRoot, 'releases'));
      const entries = await readdir(join(siteRoot, 'releases'), { withFileTypes: true });
      requireValue(entries.length <= 1024 && entries.every(e => validId(e.name) && e.isDirectory() && !e.isSymbolicLink()));
      return Buffer.from(JSON.stringify({ ids: entries.map(e => e.name).sort() }));
    }
    const match = /^(manifest|release|packet|release-path) (\d{8}-\d{4}-[a-f0-9]{8})$/.exec(command);
    requireValue(match && match[0] === command && validId(match[2]));
    if (match[1] === 'release-path') return Buffer.from(JSON.stringify({ path: join(root, 'site/releases', match[2]) }));
    // Receipt paths retain the producer logical root/site identity; payload
    // bytes come from an explicitly configured physical site, never a symlink.
    return match[1] === 'manifest' ? localBytes(root, `manifests/${match[2]}.json`)
      : localBytes(siteRoot, `releases/${match[2]}/${match[1] === 'release' ? 'release.json' : 'packet.json'}`);
  };
  return reader;
}
export function validateStatus(status) {
  requireValue(status.schema === 'imap.status/v1' && ['normal', 'stopped', 'stale'].includes(status.status));
  requireValue(scopes.includes(status.scope) && (status.activeReleaseId === null || validId(status.activeReleaseId)));
  requireValue(typeof status.reasonCode === 'string' && /^[A-Za-z0-9_-]{1,100}$/.test(status.reasonCode));
  requireValue(integer(status.consecutiveFailures) && instant(status.lastAttemptAt) && instant(status.nextExpectedAt));
  for (const key of ['earlyConfirmed', 'earlyMismatch', 'notificationPending']) requireValue(typeof status[key] === 'boolean');
  requireValue(status.previousReleaseId === null || validId(status.previousReleaseId));
  requireValue(status.lastSuccessAt === null || instant(status.lastSuccessAt));
  requireValue(status.lastFailure === null || (object(status.lastFailure) && instant(status.lastFailure.attemptedAt) && typeof status.lastFailure.reasonCode === 'string'));
  if (status.status === 'normal') requireValue(status.reasonCode === 'OK' && status.consecutiveFailures === 0);
  return status;
}
function validateQuota(quota, now) {
  requireValue(object(quota) && integer(quota.used) && integer(quota.limit) && quota.limit > 0 && quota.used <= quota.limit && quota.remaining === quota.limit - quota.used && integer(quota.reserve) && instant(quota.checkedAt) && Date.parse(quota.checkedAt) <= now.getTime()); return quota;
}
// Actual run-live variants; no invented producer schema marker.
export function validateRun(run, { now = new Date() } = {}) {
  requireValue(object(run) && ['STOP', 'NO_EARLY_SESSION', 'EARLY_ALREADY_PUBLISHED', 'LOCAL_PUBLISHED', 'PREVIEW_GATES_PASS_NOT_PUBLISHED'].includes(run.status));
  requireValue(typeof run.attemptId === 'string' && UUID.test(run.attemptId) && run.attemptId.length === 36);
  requireValue(object(run.finmind) && integer(run.finmind.actualCalls) && run.finmind.actualCalls <= DAILY_LIMIT && integer(run.finmind.cacheHits));
  if (run.finmind.quota !== null) validateQuota(run.finmind.quota, now);
  if (Object.hasOwn(run, 'finmindCalls')) requireValue(integer(run.finmindCalls) && run.finmindCalls === run.finmind.actualCalls);
  if (Object.hasOwn(run, 'scope')) requireValue(scopes.includes(run.scope) || (run.status === 'STOP' && run.scope === 'skip'));
  if (Object.hasOwn(run, 'reasonCode')) requireValue(typeof run.reasonCode === 'string' && /^[A-Z0-9_-]{1,100}$/.test(run.reasonCode));
  for (const key of ['runDate', 'date']) if (Object.hasOwn(run, key)) { validDate(run[key]); requireValue(run[key + 'Label'] === weekdayLabel(run[key])); }
  for (const key of ['historicalReplay', 'cacheComplete']) if (Object.hasOwn(run, key)) requireValue(typeof run[key] === 'boolean');
  if (Object.hasOwn(run, 'releaseId')) requireValue(validId(run.releaseId));
  requireValue(!Object.hasOwn(run, 'state'));
  if (run.status === 'STOP') {
    requireValue(typeof run.reasonCode === 'string');
    if (Object.hasOwn(run, 'scope')) requireValue(Object.hasOwn(run, 'runDate') && Object.hasOwn(run, 'date') && Object.hasOwn(run, 'finmindCalls'));
  } else {
    requireValue(Object.hasOwn(run, 'date') && Object.hasOwn(run, 'finmindCalls'));
    if (run.status === 'NO_EARLY_SESSION') requireValue(!Object.hasOwn(run, 'scope') && run.finmind.actualCalls === 0 && run.finmind.cacheHits === 0 && run.finmind.quota === null);
    else {
      requireValue(scopes.includes(run.scope) && validId(run.releaseId));
      if (run.status === 'EARLY_ALREADY_PUBLISHED') requireValue(run.scope === 'critical-early' && run.finmind.actualCalls === 0 && run.finmind.cacheHits === 0 && run.finmind.quota === null);
      else requireValue(Object.hasOwn(run, 'runDate') && typeof run.historicalReplay === 'boolean' && typeof run.cacheComplete === 'boolean');
    }
  }
  return run;
}
function exactKeys(value, keys) { requireValue(Object.keys(value).sort().join('|') === [...keys].sort().join('|')); }
// The filename is the only path input. Validate bytes against that identity,
// pair actual start/finish fields, and read back inventory + immutable receipts.
// No writer lock, PID probe, producer mutation or inferred finish from latest.
export async function readAttemptLifecycle(reader, { now = new Date() } = {}) {
  const inventoryBytes = Buffer.from(await reader('attempt-files')); const inventory = json(inventoryBytes); exactKeys(inventory, ['names']);
  const names = inventory.names;
  requireValue(Array.isArray(names) && names.length <= MAX_ATTEMPT_FILES && new Set(names).size === names.length && names.every(attemptName));
  const pairs = new Map(); const readback = [];
  for (const name of names) {
    const [, id, phase] = attemptName(name); const bytes = Buffer.from(await reader('attempt ' + name));
    requireValue(bytes.length <= (phase === 'finish' ? 256 * 1024 : 4096)); const v = json(bytes);
    requireValue(v.schema === 'imap.attempt/v1' && v.attemptId === id && instant(v.startedAt) && Date.parse(v.startedAt) <= now.getTime());
    const pair = pairs.get(id) ?? {}; pairs.set(id, pair); pair[phase] = v; readback.push(['attempt ' + name, bytes]);
    if (phase === 'start') {
      exactKeys(v, ['schema', 'attemptId', 'startedAt', 'state', 'runDate', 'evaluationDate', 'scheduled', 'historicalReplay']);
      requireValue(v.state === 'started' && typeof v.scheduled === 'boolean' && typeof v.historicalReplay === 'boolean');
      for (const key of ['runDate', 'evaluationDate']) if (v[key] !== null) validDate(v[key]);
    } else if (phase === 'finish') {
      exactKeys(v, ['schema', 'attemptId', 'startedAt', 'state', 'finishedAt', 'report']);
      requireValue(v.state === 'finished' && instant(v.finishedAt) && Date.parse(v.finishedAt) >= Date.parse(v.startedAt) && Date.parse(v.finishedAt) <= now.getTime());
      validateRun(v.report, { now }); requireValue(v.report.attemptId === id);
    } else {
      exactKeys(v, ['schema', 'attemptId', 'startedAt', 'status', 'reasonCode', 'state']);
      requireValue(v.state === 'lock-busy-not-started' && v.status === 'STOP' && v.reasonCode === 'IMAP_RUN_BUSY');
    }
  }
  const unfinished = [], failed = [], published = [], scheduled = [];
  for (const [id, p] of pairs) {
    requireValue(!(p.busy && (p.start || p.finish)) && (!p.finish || p.start));
    if (!p.start) continue; const s = p.start;
    if (p.finish) {
      requireValue(p.finish.startedAt === s.startedAt); const r = p.finish.report;
      if (Object.hasOwn(r, 'runDate') && s.runDate !== null) requireValue(r.runDate === s.runDate);
      if (Object.hasOwn(r, 'date') && s.evaluationDate !== null) requireValue(r.date === s.evaluationDate);
      if (Object.hasOwn(r, 'historicalReplay')) requireValue(r.historicalReplay === s.historicalReplay);
      // Terminal means NOT an orphan, not success. Start/STOP have no preview
      // flag: conservatively include failed scheduled previews too. Neither
      // mutable latest/status nor release bytes are needed to prove this STOP.
      if (s.scheduled && !s.historicalReplay) {
        const attempt = { attemptId: id, startedAt: s.startedAt, finishedAt: p.finish.finishedAt, status: r.status, reasonCode: r.reasonCode, stopDetail: r.stopDetail };
        scheduled.push(attempt);
        if (r.status === 'STOP') failed.push({ attemptId: id, startedAt: s.startedAt, finishedAt: p.finish.finishedAt, reasonCode: r.reasonCode });
      }
      if (r.status === 'LOCAL_PUBLISHED') {
        // publish() returns only AFTER switchCurrent and the success finally.
        const expected = json(await reader('release-path ' + r.releaseId)).path;
        requireValue(typeof expected === 'string' && isAbsolute(expected) && resolve(expected) === expected && expected.endsWith('/site/releases/' + r.releaseId) && r.path === expected);
        const root = expected.slice(0, -('/site/releases/' + r.releaseId).length);
        const prefix = root + '/staging/' + r.releaseId + '-';
        requireValue(typeof r.staging === 'string' && r.staging.startsWith(prefix) && UUID.test(r.staging.slice(prefix.length)) && r.staging.length === prefix.length + 36);
        requireValue(Array.isArray(r.gates) && r.gates.includes('G-PUB-01') && r.gates.every(g => typeof g === 'string' && /^[A-Z0-9_-]{1,100}$/.test(g)));
        published.push({ releaseId: r.releaseId, scope: r.scope, date: r.date });
        // A verified real publication closes an outage even when an operator
        // ran it manually. Manual/replay STOPs still never count as failures.
        if (!s.scheduled || s.historicalReplay) scheduled.push({ attemptId: id, startedAt: s.startedAt, finishedAt: p.finish.finishedAt, status: r.status });
      }
      // All genuine terminal branches, including STOP, are NOT hangs.
      continue;
    }
    // start has no preview field in producer. scheduled=false previews/manual
    // work are excluded. scheduled=true means an intended scheduled execution;
    // alert says completion UNCONFIRMED, never asserts SIGKILL or publication.
    if (s.scheduled && !s.historicalReplay) {
      scheduled.push({ attemptId: id, startedAt: s.startedAt, status: 'unfinished' });
      if (now.getTime() - Date.parse(s.startedAt) >= ATTEMPT_MAX_MS) unfinished.push({ attemptId: id, startedAt: s.startedAt });
    }
  }
  for (const [cmd, bytes] of readback) unchanged(bytes, await reader(cmd));
  unchanged(inventoryBytes, await reader('attempt-files'));
  return { unfinished, failed, published, scheduled, inventoryBytes };
}
async function releaseRecord(reader, id, withPacket = true) {
  requireValue(validId(id));
  const internalBytes = Buffer.from(await reader('manifest ' + id)); const manifest = json(internalBytes);
  const publicBytes = Buffer.from(await reader('release ' + id)); const publicManifest = json(publicBytes);
  requireValue(manifest.schema === 'imap.internal-release/v1' && publicManifest.schema === 'imap.public-release/v1');
  for (const item of [manifest, publicManifest]) { requireValue(item.releaseId === id && scopes.includes(item.scope)); validDate(item.marketTradeDate); }
  requireValue(manifest.scope === publicManifest.scope && manifest.marketTradeDate === publicManifest.marketTradeDate);
  const bind = (bytes, info) => requireValue(info && typeof info.sha256 === 'string' && HASH.test(info.sha256) && info.sha256.length === 64 && integer(info.bytes) && bytes.length === info.bytes && sha256(bytes) === info.sha256);
  bind(publicBytes, manifest.files?.['release.json']); const info = publicManifest.files?.['packet.json'];
  requireValue(info && typeof info.sha256 === 'string' && HASH.test(info.sha256) && info.sha256.length === 64 && integer(info.bytes) && info.sha256 === manifest.files?.['packet.json']?.sha256 && info.bytes === manifest.files?.['packet.json']?.bytes);
  const record = { manifest: publicManifest, internalManifest: manifest, internalBytes, publicBytes, packetSha256: info.sha256 };
  if (withPacket) {
    const bytes = Buffer.from(await reader('packet ' + id)); bind(bytes, info); const packet = json(bytes); validatePacket(packet);
    requireValue(packet.releaseId === id && packet.marketTradeDate === manifest.marketTradeDate && packet.coverage.directions === 20 && packet.coverage.repriced === 20 && packet.coverage.notRepriced.length === 0); Object.assign(record, { bytes, packet });
  }
  return record;
}
export async function readLocalSnapshot(reader = createLocalReader(), { now = new Date(), lifecycle } = {}) {
  lifecycle ??= await readAttemptLifecycle(reader, { now });
  const latestBytes = Buffer.from(await reader('latest')); const statusBytes = Buffer.from(await reader('status'));
  const latest = json(latestBytes); const status = validateStatus(json(statusBytes));
  requireValue(validId(latest.releaseId) && typeof latest.packetSha256 === 'string' && HASH.test(latest.packetSha256) && integer(latest.packetBytes)); validDate(latest.marketTradeDate);
  requireValue(latest.statusReleaseId === latest.releaseId && status.activeReleaseId === latest.releaseId);
  const current = await releaseRecord(reader, latest.releaseId);
  requireValue(current.packetSha256 === latest.packetSha256 && current.bytes.length === latest.packetBytes && current.packet.marketTradeDate === latest.marketTradeDate && sha256(current.internalBytes) === latest.internalManifestSha256 && sha256(current.publicBytes) === latest.publicManifestSha256);
  const idsBytes = Buffer.from(await reader('release-ids')); const ids = json(idsBytes).ids;
  requireValue(Array.isArray(ids) && ids.length <= 1024 && new Set(ids).size === ids.length && ids.every(validId) && ids.includes(latest.releaseId));
  // Directory inventory proves candidate bytes ONLY. current, status.previous,
  // or a paired LOCAL_PUBLISHED finish is required as activation evidence.
  const activated = new Set([latest.releaseId, status.previousReleaseId]);
  const receipts = new Map();
  for (const r of lifecycle.published) { activated.add(r.releaseId); receipts.set(r.releaseId, r); }
  let full = current.manifest.scope === 'full' ? current : null;
  for (const id of ids) {
    if (id === latest.releaseId || !activated.has(id)) continue;
    const candidate = await releaseRecord(reader, id, false); const receipt = receipts.get(id);
    if (receipt) requireValue(receipt.scope === candidate.manifest.scope && receipt.date === candidate.manifest.marketTradeDate);
    if (candidate.manifest.scope === 'full' && (!full || candidate.manifest.marketTradeDate > full.manifest.marketTradeDate || (candidate.manifest.marketTradeDate === full.manifest.marketTradeDate && id > full.manifest.releaseId))) full = await releaseRecord(reader, id);
  }
  const callsBytes = Buffer.from(await reader('calls')); const quotaBytes = Buffer.from(await reader('quota')); const runBytes = Buffer.from(await reader('run'));
  const calls = json(callsBytes); const quota = validateQuota(json(quotaBytes), now); const run = validateRun(json(runBytes), { now });
  validDate(calls.date); requireValue(integer(calls.calls) && calls.calls <= DAILY_LIMIT && calls.limit === DAILY_LIMIT && calls.date <= taipeiClock(now).date);
  for (const [command, bytes] of [['calls', callsBytes], ['quota', quotaBytes], ['run', runBytes], ['release-ids', idsBytes], ['status', statusBytes], ['latest', latestBytes], ['attempt-files', lifecycle.inventoryBytes]]) unchanged(bytes, await reader(command));
  if (full && full !== current) { unchanged(full.internalBytes, await reader('manifest ' + full.manifest.releaseId)); unchanged(full.publicBytes, await reader('release ' + full.manifest.releaseId)); unchanged(full.bytes, await reader('packet ' + full.manifest.releaseId)); }
  return { latest, status, ...current, full, calls, quota, run };
}
const weekdays = ['1510', '1540', '1610', '1640', '1830', '2000', '2240'];
export function nextSchedule(now, calendar = defaultCalendar()) {
  const clock = taipeiClock(now);
  for (let i = 0; i < 15; i++) {
    const date = offsetDate(clock.date, i); const day = dateValue(date).getUTCDay();
    for (const hhmm of day === 6 ? ['1000'] : day === 0 ? [] : weekdays) {
      if (i === 0 && hhmm <= clock.hhmm) continue; const trade = isTradeDate(date, calendar);
      if (day !== 6 && hhmm < '1830' && !trade) continue;
      const at = `${date}T${hhmm.slice(0, 2)}:${hhmm.slice(2)}:00+08:00`; const tradeDate = expectedTradeDate(at, calendar); requireValue(tradeDate !== 'unknown');
      return { at, dateLabel: weekdayLabel(date), time: hhmm.slice(0, 2) + ':' + hhmm.slice(2), scope: trade && hhmm < '1830' ? 'critical-early' : 'full', tradeDate };
    }
  }
  throw Error('MONITOR_CALENDAR_UNAVAILABLE');
}
function tradeLag(older, newer, calendar) {
  requireValue(older <= newer && isTradeDate(older, calendar)); let lag = 0;
  for (let day = offsetDate(older, 1), n = 0; day <= newer; day = offsetDate(day, 1), n++) { requireValue(n < 370); if (isTradeDate(day, calendar)) lag++; } return lag;
}
export function productionConditions(snapshot, now, { calendar = defaultCalendar(), fullEstimate = CURRENT_FULL_ESTIMATE } = {}) {
  const { date, hhmm } = taipeiClock(now); requireValue(integer(fullEstimate) && fullEstimate > 0 && fullEstimate <= DAILY_LIMIT);
  // calendar accepts seconds, whereas Date.toISOString always includes millis.
  const completed = expectedTradeDate(now.toISOString().replace(/\.\d{3}Z$/, 'Z'), calendar); requireValue(completed !== 'unknown');
  const currentDate = snapshot.packet.marketTradeDate; const fullDate = snapshot.full?.packet.marketTradeDate;
  requireValue(isTradeDate(currentDate, calendar) && currentDate <= completed && (!fullDate || fullDate <= completed)); const active = [];
  if (isTradeDate(date, calendar)) { if (hhmm >= '1645' && currentDate !== date && fullDate !== date) active.push('missing-early'); if (hhmm >= '1930' && fullDate !== date) active.push('missing-full'); }
  if (!fullDate || tradeLag(fullDate, completed, calendar) > 1) active.push('stale-full');
  if (releaseLag(currentDate, now, calendar).lag > RELEASE_LAG_LIMIT) active.push('stale-release');
  if (snapshot.status.consecutiveFailures >= 1 || snapshot.status.status === 'stopped') active.push('single-failure');
  if (snapshot.status.consecutiveFailures >= 2) active.push('consecutive-failures');
  if (snapshot.status.status === 'stale' || Date.parse(snapshot.status.nextExpectedAt) < now.getTime()) active.push('deadline-missed');
  if (snapshot.status.earlyMismatch) active.push('early-mismatch');
  const usedToday = snapshot.calls.date === date ? snapshot.calls.calls : 0;
  if (DAILY_LIMIT - usedToday < fullEstimate) active.push('daily-budget-low');
  if (snapshot.quota.remaining < fullEstimate + snapshot.quota.reserve) active.push('account-quota-low');
  if (taipeiClock(new Date(snapshot.quota.checkedAt)).date !== date) active.push('quota-unverified'); return active;
}
const descriptions = {
  'consecutive-stops': `排程已連續至少${STOP_THRESHOLD}次 STOP，保留舊地圖；持續同一事故不逐次通知。`,
  'stale-release': `學員目前看到的地圖落後最近已收盤交易日超過${RELEASE_LAG_LIMIT}個交易日。`,
  'monitor-heartbeat-missed': '監看超過30分鐘沒有完成心跳，或心跳無法驗證；請維運查核。',
  'reader-unavailable': '無法確認本機資料完整性；已保留既有發布，請維運查核。',
  'attempt-unfinished': '排程更新開始已滿30分鐘，仍無法確認完成；即使舊版本正常也需查核。',
  'single-failure': '有一次更新回報失敗；請維運查核既有版本與發布狀態。',
  'consecutive-failures': '已連續兩次以上更新失敗；請維運優先查核。',
  'missing-early': '早版到期仍未確認當日更新。', 'missing-full': '完整版到期仍未確認當日更新。',
  'stale-full': '完整版超過一個交易日未更新，或找不到可驗證的完整版。', 'deadline-missed': '更新已超過預期完成期限。',
  'early-mismatch': '早版與完整版比對有差異，需人工查核。',
  'daily-budget-low': '今天管線可用次數不足以依目前估計跑完完整版；不會提高管線每日上限。',
  'account-quota-low': '最近帳號額度紀錄不足以保留安全餘額後跑完整版。',
  'quota-unverified': '帳號額度只有舊紀錄，尚未確認今天可用額度；監看不會額外查詢。',
  recovered: '前次監看異常已解除；這不代表先前通知已送達，也不代表行情完成雙證。'
};
function safeReason(code) {
  const reasons = { 'G-CAL-01': '交易日或來源日期尚未通過驗證。', 'G-DATA-03': '資料完整性或市場身分未通過驗證。', FINMIND_DAILY_LIMIT: '今日管線次數已用完，保留既有資料。', FINMIND_QUOTA_LOW: '帳號額度不足，須保留安全餘額。', FINMIND_ENDPOINT_UNAVAILABLE: '資料服務暫時無法使用。', IMAP_DEADLINE_MISSED: '更新未在預期時間內完成。', IMAP_PUBLISH_BUSY: '發布程序忙碌，這次更新未完成。' };
  return Object.hasOwn(reasons, code) ? reasons[code] : '資料驗證或執行未通過；原始錯誤不外傳，請維運查核。';
}
function observeStopEpisode(episode, previous) {
  const attemptIds = [...new Set([...(previous?.attemptIds ?? []), ...episode.map(a => a.attemptId)])];
  const last = episode.at(-1);
  // A shorter receipt inventory must not erase earlier observations or move
  // the latest STOP backward. Break timestamp ties as stopEpisodes does.
  const elapsed = previous ? Date.parse(last.startedAt) - Date.parse(previous.latestStartedAt) : 0;
  if (previous && (elapsed < 0 || (elapsed === 0 && last.attemptId.localeCompare(previous.latestAttemptId) < 0))) {
    return { ...previous, attemptIds };
  }
  return { attemptIds, latestAttemptId: last.attemptId, latestStartedAt: last.startedAt,
    latestReasonCode: reasonLabel(last.reasonCode), latestDetailCode: stopDetailCodeLabel(last.stopDetail?.code) };
}
export function safeText(type, now, schedule, reasonCode, context) {
  requireValue(Object.hasOwn(descriptions, type));
  const next = schedule ? `${schedule.dateLabel} ${schedule.time}（台北），${schedule.scope === 'full' ? '完整版' : '早版'}，資料日 ${weekdayLabel(schedule.tradeDate)}` : '無法確認；需先更新或查核交易日曆。';
  const reason = ['single-failure', 'consecutive-failures'].includes(type) ? `\n安全原因：${safeReason(reasonCode)}` : '';
  let mapDate = '未證明';
  try { mapDate = validDate(context?.marketTradeDate); } catch { /* explicit unknown */ }
  const detail = context ? `\n異常起點：${instant(context.since) ? context.since : '未證明'}\n停止 reasonCode：${reasonLabel(context.reasonCode)}\n學員目前看到的地圖資料日：${mapDate}${context.lastVerified ? '（最後心跳核對值，目前未再確認）' : ''}\nstopDetail：\n${stopDetailLabel(context.stopDetail)}${integer(context.count) && context.count > 0 ? `\n連續 STOP：${context.count} 次` : ''}` : '';
  return `產業地圖 ${weekdayLabel(taipeiClock(now).date)}\n${descriptions[type]}${type === 'daily-budget-low' ? `（目前每日${DAILY_LIMIT}次）` : ''}${reason}${detail}\n事件建立時的下一次排程：${next}\n通知狀態以傳送收據與本人實收分別確認。`;
}
const brokerErrors = new Set(['EVENT_ID_INVALID', 'TEXT_INVALID', 'TIME_INVALID', 'CONFIG_INVALID', 'CREDENTIALS_UNAVAILABLE', 'TEXT_CONTAINS_CREDENTIAL', 'BUSY', 'STATE_INVALID', 'CLOCK_ROLLBACK', 'TRANSPORT_THREW', 'TRANSPORT_ERROR', 'TELEGRAM_CREDENTIALS_MISSING', 'TIMEOUT', 'NETWORK_ERROR', 'REQUEST_INVALID', 'BROKER_BUSY']);
const clientErrors = new Set(['BROKER_UNAVAILABLE', 'BROKER_TIMEOUT', 'BROKER_RESPONSE_INVALID', 'SENDER_TIMEOUT', 'SENDER_FAILURE']);
export function safeResponse(raw, eventId) {
  const fail = () => ({ status: 'error', error: 'BROKER_RESPONSE_INVALID' });
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return fail();
  const allowed = ['status', 'error', 'event_key', 'prior_status', 'semantics', 'retry_after_seconds', 'dry_run', 'available', 'hourly_limit', 'daily_limit', 'max_text_length'];
  if (Object.keys(raw).some(k => !allowed.includes(k)) || !['sent', 'deduped', 'rate_limited', 'disabled', 'error', 'dry_run', 'ready'].includes(raw.status)) return fail();
  if (raw.error != null && !(brokerErrors.has(raw.error) || clientErrors.has(raw.error) || /^HTTP_\d{3}_OK_(?:true|false)$/.test(raw.error))) return fail();
  if (raw.event_key !== undefined && (!HASH.test(raw.event_key) || (eventId && raw.event_key !== sha256(eventId)))) return fail();
  if (['sent', 'deduped'].includes(raw.status) && (!eventId || raw.event_key !== sha256(eventId))) return fail();
  if (raw.prior_status !== undefined && !['sent', 'claimed', 'error'].includes(raw.prior_status)) return fail();
  if (raw.status === 'deduped' && !['sent', 'claimed', 'error'].includes(raw.prior_status)) return fail();
  if (raw.semantics !== undefined && !['no_new_send', 'transport_accepted_not_read', 'configuration_only_no_network'].includes(raw.semantics)) return fail();
  for (const k of ['dry_run', 'available']) if (raw[k] !== undefined && typeof raw[k] !== 'boolean') return fail();
  for (const k of ['retry_after_seconds', 'hourly_limit', 'daily_limit', 'max_text_length']) if (raw[k] !== undefined && (!integer(raw[k]) || raw[k] > 86400)) return fail();
  if (eventId && raw.dry_run === true) return fail(); return raw;
}
export async function requestUnix({ socketFile, payload, timeoutMs = 15000 } = {}) {
  requireValue(typeof socketFile === 'string' && isAbsolute(socketFile) && integer(timeoutMs) && timeoutMs > 0 && timeoutMs <= 20000);
  const bytes = Buffer.from(JSON.stringify(payload) + '\n'); requireValue(bytes.length <= 16384);
  return new Promise(resolveResult => {
    const socket = net.createConnection(socketFile); let chunks = Buffer.alloc(0), done = false;
    const finish = value => { if (done) return; done = true; clearTimeout(timer); socket.destroy(); resolveResult(value); };
    const timer = setTimeout(() => finish({ status: 'error', error: 'BROKER_TIMEOUT' }), timeoutMs);
    socket.on('connect', () => socket.write(bytes)); socket.on('error', () => finish({ status: 'error', error: 'BROKER_UNAVAILABLE' }));
    socket.on('end', () => finish({ status: 'error', error: 'BROKER_RESPONSE_INVALID' })); socket.on('close', () => finish({ status: 'error', error: 'BROKER_UNAVAILABLE' }));
    socket.on('data', chunk => {
      chunks = Buffer.concat([chunks, chunk]); if (chunks.length > 4096) return finish({ status: 'error', error: 'BROKER_RESPONSE_INVALID' });
      const line = chunks.indexOf(10); if (line < 0) return;
      try { requireValue(line === chunks.length - 1); finish(safeResponse(JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(chunks.subarray(0, line))), payload.event_id)); }
      catch { finish({ status: 'error', error: 'BROKER_RESPONSE_INVALID' }); }
    });
  });
}
export function createSender({ mode = 'disabled', deploymentApproved = false, socketFile = SOCKET_FILE, timeoutMs = 15000 } = {}) {
  requireValue(['disabled', 'mock', 'live'].includes(mode));
  if (mode === 'live') requireValue(deploymentApproved === true && socketFile === SOCKET_FILE);
  if (mode === 'disabled') return async () => ({ status: 'disabled' });
  if (mode === 'mock') return async event => ({ status: 'sent', event_key: sha256(event.id), semantics: 'transport_accepted_not_read' });
  return event => requestUnix({ socketFile: SOCKET_FILE, payload: { action: 'send', event_id: event.id, text: event.text }, timeoutMs });
}
async function durableJson(path, value) {
  const bytes = Buffer.from(JSON.stringify(value) + '\n');
  if (bytes.length > MAX_OUTBOX_BYTES) throw Error('MONITOR_STATE_INVALID');
  await mkdir(dirname(path), { recursive: true, mode: 0o700 }); const tmp = path + '.' + randomUUID() + '.tmp'; let handle;
  try { handle = await open(tmp, 'wx', 0o600); await handle.writeFile(bytes); await handle.sync(); await handle.close(); handle = null; await rename(tmp, path); const dir = await open(dirname(path), 'r'); try { await dir.sync(); } finally { await dir.close(); } }
  finally { if (handle) await handle.close(); await rm(tmp, { force: true }); }
}
async function boundedSend(sender, event, timeoutMs) {
  let timer;
  try { return safeResponse(await Promise.race([Promise.resolve().then(() => sender(event)), new Promise(resolveResult => { timer = setTimeout(() => resolveResult({ status: 'error', error: 'SENDER_TIMEOUT' }), timeoutMs); })]), event.id); }
  catch { return { status: 'error', error: 'SENDER_FAILURE' }; } finally { clearTimeout(timer); }
}
export async function productionMonitor({ root = '/var/lib/jcv-imap-monitor', reader = createLocalReader(), now = new Date(), calendar, fullEstimate = CURRENT_FULL_ESTIMATE, mode = 'disabled', deploymentApproved = false, sender, timeoutMs = 15000, watchHeartbeat = null } = {}) {
  requireValue(instant(now.toISOString()) && integer(timeoutMs) && timeoutMs > 0 && timeoutMs <= 20000); requireValue(['disabled', 'mock', 'live'].includes(mode));
  if (sender) requireValue(mode === 'mock'); const send = sender ?? createSender({ mode, deploymentApproved, timeoutMs });
  await mkdir(root, { recursive: true, mode: 0o700 }); requireValue((await lstat(root)).isDirectory() && !(await lstat(root)).isSymbolicLink());
  return withFileLock(join(root, 'monitor.flock'), async () => {
    const path = join(root, 'outbox.json'); let state;
    try { state = json(await localBytes(resolve(root), 'outbox.json', MAX_OUTBOX_BYTES)); } catch (e) { if (e.code !== 'ENOENT') throw Error('MONITOR_STATE_INVALID'); }
    state ??= { schema: 'imap.monitor/v1', sequence: 0, active: [], outbox: [], checkedAt: null };
    requireValue(state.schema === 'imap.monitor/v1' && integer(state.sequence) && Array.isArray(state.active) && state.active.every(t => Object.hasOwn(descriptions, t)) && Array.isArray(state.outbox));
    if (state.checkedAt) requireValue(instant(state.checkedAt) && Date.parse(state.checkedAt) <= now.getTime());
    if (state.incidentSince) requireValue(instant(state.incidentSince) && Date.parse(state.incidentSince) <= now.getTime());
    requireValue(new Set(state.outbox.map(e => e.id)).size === state.outbox.length);
    const seenAttempts = new Map();
    for (const e of state.outbox) {
      requireValue(/^imap-s3:[a-f0-9]{32}:\d+$/.test(e.id) && Object.hasOwn(descriptions, e.type) && ['pending', 'dispatching', 'sent', 'mock-sent', 'rate_limited', 'disabled', 'retry', 'unconfirmed'].includes(e.state) && integer(e.attempts) && instant(e.createdAt) && instant(e.nextAttemptAt));
      if (e.type === 'consecutive-stops') {
        requireValue(typeof e.firstAttemptId === 'string' && UUID.test(e.firstAttemptId));
        if (Object.hasOwn(e, 'stopObservation')) {
          const observed = e.stopObservation;
          requireValue(object(observed) && Array.isArray(observed.attemptIds) && observed.attemptIds.length >= STOP_THRESHOLD
            && observed.attemptIds[0] === e.firstAttemptId && new Set(observed.attemptIds).size === observed.attemptIds.length
            && observed.attemptIds.every(id => typeof id === 'string' && UUID.test(id)) && observed.attemptIds.includes(observed.latestAttemptId)
            && instant(observed.latestStartedAt) && Date.parse(observed.latestStartedAt) <= now.getTime()
            && observed.latestReasonCode === reasonLabel(observed.latestReasonCode)
            && (!Object.hasOwn(observed, 'latestDetailCode') || observed.latestDetailCode === stopDetailCodeLabel(observed.latestDetailCode)));
        }
      }
      // Backward compatible: old status-only single-failure has no attemptId;
      // old orphan needs no terminal fields. Across both types, one attempt has
      // exactly one durable accident ID, including after a late STOP.
      if (e.type === 'attempt-unfinished' || Object.hasOwn(e, 'attemptId')) {
        requireValue(['attempt-unfinished', 'single-failure'].includes(e.type) && typeof e.attemptId === 'string' && UUID.test(e.attemptId) && instant(e.startedAt) && !seenAttempts.has(e.attemptId));
        if (Object.hasOwn(e, 'finishedAt')) requireValue(instant(e.finishedAt) && Date.parse(e.finishedAt) >= Date.parse(e.startedAt) && Date.parse(e.finishedAt) <= now.getTime());
        if (Object.hasOwn(e, 'failureReason')) requireValue(typeof e.failureReason === 'string' && e.failureReason.length <= 200);
        seenAttempts.set(e.attemptId, e);
      }
      if (e.state === 'dispatching') e.state = 'unconfirmed';
      requireValue(typeof e.text === 'string' && e.text.length <= 3893 && !/[\u0000-\u0008\u000b-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069]/u.test(e.text));
    }
    let snapshot, active, lifecycle, heartbeat, schedule = null;
    // Lifecycle survives stale/corrupt status/latest/packet. A validated STOP
    // (like an orphan) is independent of the mutable release snapshot.
    if (watchHeartbeat !== null) {
      requireValue(isAbsolute(watchHeartbeat) && resolve(watchHeartbeat) !== resolve(root));
      try {
        heartbeat = json(await localBytes(resolve(watchHeartbeat), 'heartbeat.json', 4096));
        requireValue(heartbeat.schema === 'imap.monitor-heartbeat/v1' && instant(heartbeat.checkedAt) && Date.parse(heartbeat.checkedAt) <= now.getTime());
        requireValue(heartbeat.marketTradeDate === null || validDate(heartbeat.marketTradeDate));
        requireValue(heartbeat.failureSince === null || (instant(heartbeat.failureSince) && Date.parse(heartbeat.failureSince) <= now.getTime()));
        requireValue(heartbeat.reasonCode === reasonLabel(heartbeat.reasonCode));
      } catch { heartbeat = null; }
      active = !heartbeat || now.getTime() - Date.parse(heartbeat.checkedAt) > HEARTBEAT_MAX_MS ? ['monitor-heartbeat-missed'] : [];
    } else {
      try { lifecycle = await readAttemptLifecycle(reader, { now }); } catch { /* safe generic alert below */ }
      try { calendar ??= defaultCalendar(); schedule = nextSchedule(now, calendar); requireValue(lifecycle); snapshot = await readLocalSnapshot(reader, { now, lifecycle }); active = productionConditions(snapshot, now, { calendar, fullEstimate }); }
      catch { active = ['reader-unavailable']; }
    }
    const stops = stopEpisodes(lifecycle?.scheduled);
    if (stops.current) active.push('consecutive-stops');
    const lastScheduled = lifecycle?.scheduled?.slice().sort((a, b) => Date.parse(a.startedAt) - Date.parse(b.startedAt) || a.attemptId.localeCompare(b.attemptId)).at(-1);
    const latestFailure = lastScheduled?.status === 'STOP' ? lastScheduled : null;
    const status = snapshot?.status;
    const watchdogDeadline = status?.status === 'stale' && status.reasonCode === 'IMAP_DEADLINE_MISSED';
    const stoppedStatus = status && (status.status === 'stopped' || status.consecutiveFailures > 0);
    const stopStatusReason = stoppedStatus && status.reasonCode !== 'IMAP_DEADLINE_MISSED' ? status.reasonCode : null;
    const context = { since: stops.current?.[0].startedAt ?? latestFailure?.startedAt ?? (stoppedStatus ? status.lastFailure?.attemptedAt : null) ?? heartbeat?.checkedAt ?? null,
      reasonCode: latestFailure?.reasonCode ?? (snapshot?.run.status === 'STOP' ? snapshot.run.reasonCode : null) ?? stopStatusReason ?? heartbeat?.reasonCode,
      marketTradeDate: snapshot?.packet.marketTradeDate ?? heartbeat?.marketTradeDate ?? null, stopDetail: latestFailure?.stopDetail };
    if (snapshot && !context.since && active.includes('stale-release')) context.since = releaseLag(snapshot.packet.marketTradeDate, now, calendar).firstMissingDate + 'T19:30:00+08:00';
    if (watchHeartbeat) { context.since = heartbeat?.checkedAt ?? null; context.lastVerified = true; }
    const orphans = lifecycle?.unfinished ?? []; const failures = lifecycle?.failed ?? [];
    // When latest explicitly identifies a proven STOP, its per-attempt event
    // replaces the aggregate single-failure notification, not its active status.
    // Never guess attribution from timestamps/counters. Other aggregate status
    // thresholds remain independent, as do unbound legacy status-only failures.
    const boundFailure = failures.some(f => f.attemptId === snapshot?.run.attemptId);
    // Coalesce overlapping map symptoms into one continuing incident. Quota and
    // unrelated unfinished attempts retain their existing independent evidence.
    const mapSymptoms = ['reader-unavailable', 'single-failure', 'consecutive-failures', 'missing-early', 'missing-full', 'stale-full', 'stale-release', 'deadline-missed'];
    const events = active.filter(type => !state.active.includes(type) && !(type === 'single-failure' && boundFailure)
      && !(stops.current && mapSymptoms.includes(type))
      && !(active.includes('stale-release') && ['stale-full', 'missing-early', 'missing-full', 'deadline-missed'].includes(type)));
    // Episode identity is independent of reason changes, poll date or restart.
    const coveredFailures = new Set(stops.episodes.flatMap(e => e.map(a => a.attemptId)));
    const seenEpisodes = new Map(state.outbox.filter(e => e.type === 'consecutive-stops').map(e => [e.firstAttemptId, e]));
    for (let i = events.length - 1; i >= 0; i--) if (events[i] === 'consecutive-stops') events.splice(i, 1);
    if (orphans.length) active.push('attempt-unfinished');
    if (active.length && !state.incidentSince) state.incidentSince = now.toISOString();
    if (!active.length && state.incidentSince && ((snapshot?.status.status === 'normal' && snapshot.status.consecutiveFailures === 0 && Date.parse(snapshot.status.lastSuccessAt) >= Date.parse(state.incidentSince)) || (watchHeartbeat && heartbeat && Date.parse(heartbeat.checkedAt) >= Date.parse(state.incidentSince)))) {
      events.push('recovered'); context.since = state.incidentSince;
      // Only the closing STOP incident may supply its historical reason; do not
      // borrow an unrelated closed STOP for a new freshness incident.
      const closing = state.active.includes('consecutive-stops') ? stops.episodes.at(-1) : null;
      if (closing) { context.since = closing[0].startedAt; context.reasonCode = closing.at(-1).reasonCode; context.stopDetail = closing.at(-1).stopDetail; }
      state.incidentSince = null;
    }
    state.namespace ??= randomUUID().replaceAll('-', ''); requireValue(/^[a-f0-9]{32}$/.test(state.namespace));
    const enqueue = (type, detail = {}, reasonCode = snapshot?.status.reasonCode, eventContext = context) => {
      const id = `imap-s3:${state.namespace}:${++state.sequence}`;
      const event = { id, type, ...detail, text: safeText(type, now, schedule, reasonCode, eventContext), state: 'pending', attempts: 0, createdAt: now.toISOString(), nextAttemptAt: now.toISOString() };
      state.outbox.push(event); return event;
    };
    for (const type of events) {
      if (watchdogDeadline && type === 'deadline-missed') {
        const { reasonCode, watchdogAt } = status;
        const since = instant(watchdogAt) && Date.parse(watchdogAt) <= now.getTime() ? watchdogAt : null;
        enqueue(type, {}, reasonCode, { ...context, since, reasonCode, stopDetail: null });
      } else if (['single-failure', 'consecutive-failures'].includes(type)) {
        // These alerts are triggered by the status counter. Its retained failure
        // may be newer than the last scheduled STOP and carries no stopDetail.
        const failure = status.lastFailure;
        const reasonCode = failure && failure.reasonCode !== 'IMAP_DEADLINE_MISSED' ? failure.reasonCode : stopStatusReason;
        const since = failure && Date.parse(failure.attemptedAt) <= now.getTime() ? failure.attemptedAt : null;
        enqueue(type, {}, reasonCode, { ...context, since, reasonCode, stopDetail: null });
      } else enqueue(type);
    }
    for (const episode of stops.episodes) {
      const first = episode[0];
      const existing = seenEpisodes.get(first.attemptId);
      if (existing) {
        // Update inspection evidence only. Keep the queued message and its
        // delivery receipt exactly as they were before this observation.
        existing.stopObservation = observeStopEpisode(episode, existing.stopObservation);
        continue;
      }
      if (episode.every(a => seenAttempts.has(a.attemptId))) continue;
      const last = episode.at(-1);
      enqueue('consecutive-stops', { firstAttemptId: first.attemptId, stopObservation: observeStopEpisode(episode) },
        last.reasonCode, { ...context, since: first.startedAt, reasonCode: last.reasonCode, stopDetail: last.stopDetail, count: episode.length });
      events.push('consecutive-stops');
    }
    // Per-attempt identity, not active-type transitions: two failures are two
    // accidents; later success/receipt deletion/restart never deletes history.
    for (const orphan of orphans) if (!seenAttempts.has(orphan.attemptId)) { seenAttempts.set(orphan.attemptId, enqueue('attempt-unfinished', orphan)); events.push('attempt-unfinished'); }
    for (const failure of failures) {
      const { reasonCode, ...detail } = failure; const prior = seenAttempts.get(failure.attemptId);
      if (prior) {
        requireValue(prior.startedAt === failure.startedAt);
        // Append safe evidence, but NEVER mutate original text, event ID,
        // delivery state, backoff or uncertain/mock-sent semantics on late STOP.
        prior.finishedAt = failure.finishedAt; prior.failureReason = safeReason(reasonCode);
      } else if (!coveredFailures.has(failure.attemptId)) {
        const stopDetail = lifecycle.scheduled.find(a => a.attemptId === failure.attemptId)?.stopDetail;
        seenAttempts.set(failure.attemptId, enqueue('single-failure', { ...detail, failureReason: safeReason(reasonCode) }, reasonCode, { ...context, since: failure.startedAt, reasonCode, stopDetail })); events.push('single-failure');
      }
    }
    // Historical terminal failures are one-shot facts, not permanent active
    // work. In particular, healthy later success cannot erase an unsent fact.
    state.active = active; state.checkedAt = now.toISOString(); await durableJson(path, state);
    const delivery = []; let dispatched = 0;
    for (const e of state.outbox) {
      if (['sent', 'unconfirmed'].includes(e.state) || (e.state === 'mock-sent' && mode === 'mock')) continue;
      if (Date.parse(e.nextAttemptAt) > now.getTime() || dispatched >= 6) continue;
      if (e.state === 'mock-sent') { e.state = 'unconfirmed'; continue; }
      e.state = 'dispatching'; e.attempts++; await durableJson(path, state); dispatched++;
      const result = await boundedSend(send, { id: e.id, text: e.text }, timeoutMs); e.result = result; e.attemptedAt = now.toISOString();
      if (result.status === 'sent' || (result.status === 'deduped' && result.prior_status === 'sent')) e.state = mode === 'mock' ? 'mock-sent' : 'sent';
      else if (result.status === 'rate_limited') e.state = 'rate_limited'; else if (result.status === 'disabled') e.state = 'disabled';
      else if (result.status === 'error' && ['BUSY', 'BROKER_BUSY'].includes(result.error)) e.state = 'retry'; else e.state = 'unconfirmed';
      const delay = result.status === 'rate_limited' ? Math.max(60, result.retry_after_seconds ?? 600) : Math.min(3600, 600 * 2 ** Math.min(e.attempts - 1, 3));
      e.nextAttemptAt = new Date(now.getTime() + delay * 1000).toISOString(); await durableJson(path, state);
      delivery.push({ eventId: e.id, status: e.state, brokerStatus: result.status, ...(result.prior_status ? { prior_status: result.prior_status } : {}) });
    }
    state.deliveryFault = state.outbox.some(e => !['sent', 'mock-sent'].includes(e.state)); state.unconfirmed = state.outbox.filter(e => e.state === 'unconfirmed').length; await durableJson(path, state);
    if (!watchHeartbeat) await durableJson(join(root, 'heartbeat.json'), { schema: 'imap.monitor-heartbeat/v1', checkedAt: now.toISOString(), marketTradeDate: context.marketTradeDate, reasonCode: reasonLabel(context.reasonCode), failureSince: active.length ? context.since : null });
    return { status: 'checked', sender: mode, active, events, delivery, notificationPending: state.deliveryFault, unconfirmed: state.unconfirmed, dateLabel: weekdayLabel(taipeiClock(now).date), nextSchedule: schedule, fullEstimate, estimateBasis: 'current_plan_including_quota_not_measured_cost' };
  }, { busyCode: 'MONITOR_BUSY' });
}
if (isMainModule(import.meta.url)) {
  try {
    const args = process.argv.slice(2); requireValue(args.every(a => ['--mock', '--enable-live-socket', '--deployment-approved'].includes(a)) && !(args.includes('--mock') && args.includes('--enable-live-socket')));
    const mode = args.includes('--enable-live-socket') ? 'live' : args.includes('--mock') ? 'mock' : 'disabled'; const report = await productionMonitor({ mode, deploymentApproved: args.includes('--deployment-approved') });
    console.log(JSON.stringify(report)); if (report.notificationPending) process.exitCode = 2;
  } catch { console.error('IMAP_MONITOR_STOP：監看或通知尚未確認，請維運查核；未輸出原始錯誤。'); process.exitCode = 2; }
}
