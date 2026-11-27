// OPS-49 delivery policy for the pinned JC-106 monitor. No changes on disk to
// the release. The loader checks the exact module hash and unique edit anchors.
import { createHash } from 'node:crypto';
import { realpathSync } from 'node:fs';
import { register } from 'node:module';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

export function disposition(event, cutoff, now) {
  const times = [event.createdAt, event.ops49IncidentAt].map(value => Date.parse(value));
  if (times.some(time => time <= cutoff)) return 'preactivation_incident_not_replayed';
  if (times.some(time => !Number.isFinite(time) || time > now)) return 'incident_time_unproven_not_sent';
  return null;
}

// Origin (or a conservative earlier bound), not the detection timestamp.
// These are all 15 descriptions in the pinned JC-106 monitor. A status
// counter or latest snapshot alone cannot date the beginning of a streak.
export function incidentOrigin(type, { detail = {}, episodeStarts, stops, boundStop, snapshot, heartbeat,
  closingOrigin, firstGap, localDate }) {
  const status = snapshot?.status;
  const current = snapshot?.packet.marketTradeDate;
  const full = snapshot?.full?.packet.marketTradeDate;
  const gap = (date, at) => {
    const day = date && firstGap(date);
    return day ? `${day}T${at}:00+08:00` : null;
  };
  switch (type) {
    case 'consecutive-stops':
      return detail.firstAttemptId ? episodeStarts.get(detail.firstAttemptId) : stops.current?.[0].startedAt;
    case 'single-failure':
      // A validated STOP receipt, or a status-only symptom bound to the
      // current STOP receipt by JC-106 (and not a multi-failure streak).
      if (detail.attemptId) return detail.startedAt;
      if (status?.consecutiveFailures === 1 && boundStop && status.lastFailure?.reasonCode === boundStop.reasonCode) {
        const failureAt = Date.parse(status.lastFailure.attemptedAt);
        if (failureAt >= Date.parse(boundStop.startedAt) && failureAt <= Date.parse(boundStop.finishedAt)) {
          return boundStop.startedAt;
        }
      }
      return null;
    case 'attempt-unfinished':
      return detail.startedAt;
    case 'stale-release':
      return gap(current, '00:00');
    case 'stale-full':
      return gap(full, '00:00');
    case 'missing-early':
      return gap([current, full].filter(Boolean).sort().at(-1), '16:45');
    case 'missing-full':
      return gap(full, '19:30');
    case 'deadline-missed':
      // A normal status identifies the next explicit deadline. A stale or
      // stopped status can have rewritten the deadline; watchdogAt dates
      // detection, not the original deadline, so don't use it to qualify.
      return status?.status === 'normal' && Date.parse(status.lastSuccessAt) <= Date.parse(status.nextExpectedAt)
        ? status.lastSuccessAt : null;
    case 'daily-budget-low':
      return localDate && snapshot?.calls.date === localDate ? `${localDate}T00:00:00+08:00` : null;
    case 'monitor-heartbeat-missed':
      return heartbeat?.checkedAt;
    case 'recovered':
      return closingOrigin;
    case 'consecutive-failures':
    case 'early-mismatch':
    case 'reader-unavailable':
    case 'account-quota-low':
    case 'quota-unverified':
    default:
      return null;
  }
}

export function episodeOrigin(previous, continuing, origins) {
  const evidence = continuing ? [previous, ...origins] : origins;
  if (!evidence.length || evidence.some(value => !Number.isFinite(value))) return null;
  return Math.min(...evidence);
}

function once(source, anchor, replacement) {
  if (source.split(anchor).length !== 2) throw Error('OPS49_PATCH_ANCHOR');
  return source.replace(anchor, () => replacement);
}

let settings;
export function initialize(data) { settings = data; }

export async function load(url, context, nextLoad) {
  const result = await nextLoad(url, context);
  if (url !== settings.entry) return result;
  const raw = Buffer.from(result.source);
  if (createHash('sha256').update(raw).digest('hex') !== settings.entrySha) throw Error('OPS49_RELEASE_ENTRY_DRIFT');
  // Track all active conditions, even those JC-106 coalesces and never
  // enqueues. An old/unknown component taints the entire recovery until the
  // real healthy transition clears it. Never use incidentSince (observation).
  const activeIncident = '    if (active.length && !state.incidentSince) state.incidentSince = now.toISOString();';
  let source = once(raw.toString('utf8'), activeIncident, `    const ops49Cutoff = ${settings.cutoff};
    const ops49PollId = mode === 'live' ? randomUUID() : null;
    const ops49Time = value => instant(value) && Date.parse(value) <= now.getTime() ? Date.parse(value) : null;
    const origin = state.ops49Incident?.origin;
    const ops49Prior = state.ops49Incident?.cutoff === ops49Cutoff && Number.isSafeInteger(origin)
      && origin > 0 && origin <= now.getTime() ? origin : null;
    const ops49Facts = {
      episodeStarts: new Map(stops.episodes.map(episode => [episode[0].attemptId, episode[0].startedAt])),
      stops, boundStop: failures.find(f => f.attemptId === snapshot?.run.attemptId), snapshot, heartbeat, closingOrigin: null,
      firstGap: date => {
        try { return releaseLag(date, now, calendar).firstMissingDate; } catch { return null; }
      },
      localDate: taipeiClock(now).date,
    };
    const ops49Origin = (type, detail) => ops49Time(ops49IncidentOrigin(type, { ...ops49Facts, detail }));
    if (mode === 'live') {
      if (active.length) {
        const origins = [...new Set(active)].flatMap(type => type === 'attempt-unfinished'
          ? orphans.map(orphan => ops49Origin(type, orphan)) : [ops49Origin(type)]);
        state.ops49Incident = { cutoff: ops49Cutoff,
          origin: ops49EpisodeOrigin(ops49Prior, Boolean(state.incidentSince) || state.active.length > 0, origins) };
      } else if (state.incidentSince) {
        // JC-106 decides whether recovery is real below. If it isn't, keep
        // the original evidence for a later poll; don't invent a new onset.
        ops49Facts.closingOrigin = ops49Prior === null ? null : new Date(ops49Prior).toISOString();
      }
    }
${activeIncident}`);
  source = once(source, '      state.incidentSince = null;',
    "      state.incidentSince = null;\n      if (mode === 'live') delete state.ops49Incident;");
  const eventStart = "      const event = { id, type, ...detail, text: safeText(";
  source = once(source, eventStart, `      const ops49Proof = mode === 'live' ? ops49Origin(type, detail) : null;
      if (ops49Proof !== null) eventContext = { ...eventContext, since: new Date(ops49Proof).toISOString() };
${eventStart}`);
  const enqueue = '      state.outbox.push(event); return event;';
  source = once(source, enqueue, `      if (mode === 'live') event.ops49IncidentAt = ops49Proof === null ? null : new Date(ops49Proof).toISOString();
${enqueue}`);
  const gate = '      if (Date.parse(e.nextAttemptAt) > now.getTime() || dispatched >= 6) continue;';
  source = once(source, gate, `      if (mode === 'live') {
        const disposition = ops49Disposition(e, ops49Cutoff, now.getTime());
        if (disposition) {
          e.state = 'unconfirmed';
          e.ops38DeliveryDisposition = disposition;
          continue;
        }
      }
${gate}`);
  const finalized = '    state.deliveryFault = state.outbox.some(';
  source = once(source, finalized, `    if (mode === 'live') state.ops49PollId = ops49PollId;
${finalized}`);
  const report = "    return { status: 'checked', sender: mode,";
  source = once(source, report, "    return { status: 'checked', ops49PollId, sender: mode,");
  // Only absence/refusal BEFORE connect proves the request was never sent.
  // A lost reply after connect retains JC-106's unconfirmed/no-resend rule.
  source = once(source,
    "socket.on('connect', () => socket.write(bytes)); socket.on('error', () => finish({ status: 'error', error: 'BROKER_UNAVAILABLE' }));",
    `let connected = false;
    socket.on('connect', () => { connected = true; socket.write(bytes); });
    socket.on('error', error => finish({ status: 'error', error:
      !connected && ['ENOENT', 'ECONNREFUSED'].includes(error.code) ? 'BROKER_BUSY' : 'BROKER_UNAVAILABLE' }));`);
  // Only the offline harness passes a disposable socket; the unit cannot.
  if (settings.testSocket) {
    source = once(source, "const SOCKET_FILE = '/run/jcv-imap-alert/sender.sock';",
      `const SOCKET_FILE = ${JSON.stringify(settings.testSocket)};`);
  }
  source = once(source, '#!/usr/bin/env node\n',
    `#!/usr/bin/env node\nimport { disposition as ops49Disposition, incidentOrigin as ops49IncidentOrigin, episodeOrigin as ops49EpisodeOrigin } from ${JSON.stringify(import.meta.url)};\n`);
  return { ...result, source };
}

export async function monitor(program, cutoff, entrySha, testSocket) {
  if (!Number.isSafeInteger(cutoff) || cutoff <= 0 || !/^[a-f0-9]{64}$/.test(entrySha)) throw Error('OPS49_CONFIG');
  const entry = pathToFileURL(join(realpathSync(program), 'scripts/imap/production-monitor.mjs')).href + '?ops49-live';
  register(import.meta.url, { data: { entry, cutoff, entrySha, testSocket } });
  return import(entry);
}

export async function main([role, cutoffText, entrySha, live, approval]) {
  try {
    if (live !== '--enable-live-socket' || approval !== '--deployment-approved') throw Error('OPS49_CONFIG');
    const { productionMonitor } = await monitor(process.cwd(), Number(cutoffText), entrySha);
    const options = { mode: 'live', deploymentApproved: true };
    if (role === 'main') {
      const { createReaderClient } = await import(pathToFileURL(join(process.cwd(), 'scripts/imap/monitor-reader.mjs')));
      options.reader = createReaderClient();
    } else if (role === 'heartbeat') {
      options.root = '/var/lib/jcv-imap-monitor-heartbeat';
      options.watchHeartbeat = '/var/lib/jcv-imap-monitor';
    } else throw Error('OPS49_CONFIG');
    const result = await productionMonitor(options);
    console.log(JSON.stringify(result));
    if (result.notificationPending) process.exitCode = 2;
  } catch {
    console.error('OPS49_MONITOR_FAILED');
    process.exitCode = 1;
  }
}
