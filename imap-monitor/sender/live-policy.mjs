// OPS-49 delivery policy for the pinned JC-106 monitor. No changes on disk to
// the release. The loader checks the exact module hash and unique edit anchors.
import { createHash } from 'node:crypto';
import { realpathSync } from 'node:fs';
import { register } from 'node:module';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

export function stopDeliveryPolicy(lifecycle, cutoff, now) {
  // The inventory can lose receipts. Never infer a streak begins at the
  // oldest visible STOP, even if historic STOPs were never observed at all.
  // Require a positively verified publication between cutover and this STOP.
  // Then any missing STOP *in the same streak* must also be after cutover.
  // Use the paired receipts from this poll, including on retry.
  const stops = new Map(lifecycle?.failed.map(row => [row.attemptId, row]));
  const boundary = (lifecycle?.scheduled ?? []).reduce((earliest, row) =>
    row.status === 'LOCAL_PUBLISHED' && Date.parse(row.startedAt) > cutoff
      ? Math.min(earliest, Date.parse(row.finishedAt)) : earliest, Infinity);
  return event => {
    if (event.type !== 'single-failure') return 'not_single_stop_local_only';
    const attempt = stops.get(event.attemptId);
    if (!attempt || attempt.startedAt !== event.startedAt || attempt.finishedAt !== event.finishedAt) {
      return 'incident_time_unproven_not_sent';
    }
    const start = Date.parse(attempt.startedAt);
    const times = [Date.parse(event.createdAt), start, Date.parse(attempt.finishedAt)];
    if (times.some(time => time <= cutoff)) return 'preactivation_incident_not_replayed';
    if (times.some(time => !Number.isFinite(time) || time > now) || !(boundary < start)) {
      return 'incident_time_unproven_not_sent';
    }
    return null;
  };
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
  const deliver = '    const delivery = []; let dispatched = 0;';
  let source = once(raw.toString('utf8'), deliver, `    const ops49Disposition = ops49StopDeliveryPolicy(lifecycle, ${settings.cutoff}, now.getTime());
    const ops49PollId = mode === 'live' ? randomUUID() : null;
${deliver}`);
  const gate = '      if (Date.parse(e.nextAttemptAt) > now.getTime() || dispatched >= 6) continue;';
  source = once(source, gate, `      if (mode === 'live') {
        const disposition = ops49Disposition(e);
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
    `#!/usr/bin/env node\nimport { stopDeliveryPolicy as ops49StopDeliveryPolicy } from ${JSON.stringify(import.meta.url)};\n`);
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
