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
  // The package passes the first attempt's start for a STOP episode, the
  // attempt receipt for per-attempt alerts, and the incident origin otherwise.
  const enqueue = '      state.outbox.push(event); return event;';
  let source = once(raw.toString('utf8'), enqueue, `      if (mode === 'live') event.ops49IncidentAt = detail.startedAt ?? eventContext.since ?? null;
${enqueue}`);
  const gate = '      if (Date.parse(e.nextAttemptAt) > now.getTime() || dispatched >= 6) continue;';
  source = once(source, gate, `      if (mode === 'live') {
        const disposition = ops49Disposition(e, ${settings.cutoff}, now.getTime());
        if (disposition) {
          e.state = 'unconfirmed';
          e.ops38DeliveryDisposition = disposition;
          continue;
        }
      }
${gate}`);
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
    `#!/usr/bin/env node\nimport { disposition as ops49Disposition } from ${JSON.stringify(import.meta.url)};\n`);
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
