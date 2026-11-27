// Real Unix stream to a disposable destination. Synthetic publisher receipts only.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdtemp, mkdir, readFile, writeFile, rm } from 'node:fs/promises';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { test } from 'node:test';
import { episodeOrigin, incidentOrigin } from './live-policy.mjs';

const program = process.env.OPS38_VERIFIED_PROGRAM;
assert(program, 'run offline-check.py to verify and extract the pinned program');
const entry = resolve(program, 'scripts/imap/production-monitor.mjs');
const { productionMonitor, requestUnix, DAILY_LIMIT } = await import(pathToFileURL(entry));
const at = minutes => new Date(Date.UTC(2026, 10, 20, 15, minutes));

test('every pinned JC-106 alert uses its own source or fails closed', async () => {
  const source = await readFile(entry, 'utf8');
  const descriptions = source.split('const descriptions = {\n')[1].split('\n};')[0];
  const names = [...descriptions.matchAll(/(?:'([a-z-]+)'|\b(recovered)):/g)].map(m => m[1] ?? m[2]);
  const past = at(-20).toISOString();
  const next = at(20).toISOString();
  const facts = { detail: {}, episodeStarts: new Map([['first', past]]),
    stops: { current: [{ startedAt: next }] }, boundStop: null, heartbeat: { checkedAt: past },
    closingOrigin: past, localDate: '2026-11-20', firstGap: date => ({
      '2026-11-17': '2026-11-18', '2026-11-16': '2026-11-17',
    })[date],
    snapshot: { packet: { marketTradeDate: '2026-11-17' }, full: { packet: { marketTradeDate: '2026-11-16' } },
      status: { status: 'normal', nextExpectedAt: next, lastSuccessAt: past }, calls: { date: '2026-11-20' } },
    eventContext: { since: next },
  };
  const expected = {
    'consecutive-stops': next, 'single-failure': null, 'attempt-unfinished': undefined,
    'stale-release': '2026-11-18T00:00:00+08:00', 'stale-full': '2026-11-17T00:00:00+08:00',
    'missing-early': '2026-11-18T16:45:00+08:00', 'missing-full': '2026-11-17T19:30:00+08:00',
    'deadline-missed': past, 'daily-budget-low': '2026-11-20T00:00:00+08:00',
    'monitor-heartbeat-missed': past, recovered: past, 'consecutive-failures': null,
    'early-mismatch': null, 'reader-unavailable': null, 'account-quota-low': null, 'quota-unverified': null,
  };
  assert.deepEqual(names.sort(), Object.keys(expected).sort());
  for (const name of names) assert.equal(incidentOrigin(name, facts), expected[name], name);
  assert.equal(incidentOrigin('consecutive-stops', { ...facts, detail: { firstAttemptId: 'first' } }), past);
  for (const type of ['single-failure', 'attempt-unfinished']) {
    assert.equal(incidentOrigin(type, { ...facts, detail: { attemptId: 'fixture', startedAt: past } }), past);
  }
  assert.equal(incidentOrigin('monitor-heartbeat-missed', { ...facts, heartbeat: null }), undefined);
  assert.equal(incidentOrigin('unknown-type', facts), null);
  assert.equal(episodeOrigin(null, true, [20]), null);
  assert.equal(episodeOrigin(10, true, [20, 30]), 10);
  assert.equal(episodeOrigin(10, true, [20, null]), null);
});

function stopReader(count = 3, offset = 0) {
  const receipts = {};
  for (const [index, minute] of [-25, -15, -5].entries()) {
    if (index >= count) break;
    const attemptId = `00000000-0000-4000-a000-00000000000${index}`;
    const startedAt = at(minute + offset).toISOString();
    const identity = { schema: 'imap.attempt/v1', attemptId, startedAt };
    receipts[`${attemptId}-start.json`] = {
      ...identity, state: 'started', scheduled: true, historicalReplay: false,
      runDate: null, evaluationDate: null,
    };
    receipts[`${attemptId}-finish.json`] = {
      ...identity, state: 'finished', finishedAt: at(minute + offset + 1).toISOString(),
      report: { attemptId, status: 'STOP', reasonCode: 'G-CAL-01',
        finmind: { actualCalls: 0, cacheHits: 0, quota: null } },
    };
  }
  return async command => {
    if (command === 'attempt-files') return Buffer.from(JSON.stringify({ names: Object.keys(receipts).sort() }));
    const name = command.slice(8);
    if (command.startsWith('attempt ') && receipts[name]) return Buffer.from(JSON.stringify(receipts[name]));
    throw Error('no site fixture: deliberately exercise independent STOP detection');
  };
}

// Schema-valid synthetic release and hash-bound reader responses, never
// production payloads. Runs the complete JC-106 snapshot and condition code.
function siteReader(marketDate, stops, { success = at(0), now = at(40) } = {}) {
  const date = '2026-11-20';
  const releaseId = marketDate.replaceAll('-', '') + '-1830-abcdef01';
  const info = bytes => ({ sha256: createHash('sha256').update(bytes).digest('hex'), bytes: bytes.length });
  const pack = value => Buffer.from(JSON.stringify(value));
  const packet = pack({ schema: 'imap.packet/v1', releaseId, marketTradeDate: marketDate,
    marketTradeDateLabel: marketDate + '(Fri)', evaluationDate: marketDate, baselineRef: null,
    judgment: { bundleId: 'fixture', sha256: 'a'.repeat(64), approvedAt: marketDate },
    rubric: { version: 'fixture', sha256: 'b'.repeat(64) },
    coverage: { directions: 20, repriced: 20, notRepriced: [] },
    directions: Array.from({ length: 20 }, (_, i) => ({
      directionId: i + 1, direction: 'fixture', status: 'initial', representative: { code: String(9000 + i), name: 'fixture' },
      close: { value: '100', date: marketDate }, scores: { total: 0, rank: i + 1,
        breakdown: { 轉: 0, 缺: 0, 漲: 0, 財: 0, valuation: 0, catalyst: 0 } },
      seat: 'none', seatExclusions: [], valuation: { method: 'none', quality: null, comparable: false,
        window: null, fairValue: null, upsidePct: null, bandPct: null, valuationScore: 0, thresholds: [] },
      majorGaps: [], factorGaps: [], expiry: { expired: [], epsWindowStale: false }, headline: 'fixture',
      scenarios: [], rankingSensitivity: [], diff: { reasons: [], before: null }, sources: [], internalSourceCount: 0,
    })),
  });
  const common = { releaseId, scope: 'full', marketTradeDate: marketDate };
  const pub = pack({ schema: 'imap.public-release/v1', ...common, files: { 'packet.json': info(packet) } });
  const internal = pack({ schema: 'imap.internal-release/v1', ...common,
    files: { 'release.json': info(pub), 'packet.json': info(packet) } });
  const props = {
    latest: { releaseId, statusReleaseId: releaseId, marketTradeDate: marketDate, packetSha256: info(packet).sha256,
      packetBytes: packet.length, internalManifestSha256: info(internal).sha256, publicManifestSha256: info(pub).sha256 },
    status: { schema: 'imap.status/v1', status: 'normal', reasonCode: 'OK', scope: 'full', activeReleaseId: releaseId,
      previousReleaseId: null, earlyConfirmed: false, earlyMismatch: false, notificationPending: false,
      consecutiveFailures: 0, lastAttemptAt: success.toISOString(), lastSuccessAt: success.toISOString(),
      lastFailure: null, nextExpectedAt: date + 'T23:59:00+08:00' },
    'release-ids': { ids: [releaseId] },
    calls: { date, calls: 0, limit: DAILY_LIMIT },
    quota: { used: 0, limit: 6000, remaining: 6000, reserve: 100, checkedAt: now.toISOString() },
    run: { status: 'NO_EARLY_SESSION', attemptId: '22222222-2222-4333-8444-555555555555',
      date, dateLabel: date + '(Fri)', finmindCalls: 0, finmind: { actualCalls: 0, cacheHits: 0, quota: null } },
  };
  const payloads = { ['manifest ' + releaseId]: internal, ['release ' + releaseId]: pub, ['packet ' + releaseId]: packet };
  return async command => payloads[command] ?? (Object.hasOwn(props, command) ? pack(props[command]) : stops(command));
}

async function offline(t, scenarios) {
  const area = await mkdtemp(join(tmpdir(), 'ops38-'));
  const socketFile = join(area, 'test-only.sock');
  const received = [];
  const accepted = new Set();
  const server = createServer(socket => {
    let payload = '';
    socket.on('data', bytes => {
      payload += bytes;
      if (!payload.endsWith('\n')) return;
      const request = JSON.parse(payload);
      assert.equal(request.action, 'send');
      received.push(request.event_id);
      const event_key = createHash('sha256').update(request.event_id).digest('hex');
      const status = scenarios.shift();
      if (status === 'busy') return socket.end('{"status":"error","error":"BROKER_BUSY"}\n');
      if (status === 'lost') { accepted.add(request.event_id); return socket.destroy(); }
      assert.equal(status, 'accept', 'unexpected duplicate request');
      accepted.add(request.event_id);
      socket.end(JSON.stringify({ status: 'sent', event_key, semantics: 'transport_accepted_not_read' }) + '\n');
    });
  });
  t.after(async () => {
    if (server.listening) await new Promise(done => server.close(done));
    await rm(area, { force: true, recursive: true });
  });
  await new Promise((done, fail) => server.once('error', fail).listen(socketFile, done));
  const sender = ({ id, text }) => requestUnix({
    socketFile, payload: { action: 'send', event_id: id, text }, timeoutMs: 1000,
  });
  const root = join(area, 'state');
  const poll = (minutes, count) => productionMonitor({ root, reader: stopReader(count),
    now: at(minutes), mode: 'mock', sender });
  const state = () => readFile(join(root, 'outbox.json'), 'utf8').then(JSON.parse);
  return { area, root, sender, received, accepted, poll, state };
}

test('three scheduled STOP receipts send one event to a local socket, including after repeat poll', async t => {
  const f = await offline(t, ['accept']);
  const first = await f.poll(0);
  assert.deepEqual(first.events, ['consecutive-stops']);
  assert.deepEqual((await f.poll(15)).events, []);
  assert.equal(f.received.length, 1);
  assert.equal(f.accepted.size, 1);
  const outbox = (await f.state()).outbox;
  assert.deepEqual(outbox.map(e => [e.type, e.state, e.attempts]), [['consecutive-stops', 'mock-sent', 1]]);
  assert.match(outbox[0].text, /停止 reasonCode：G-CAL-01/);
});

test('when each STOP arrives after a separate poll, send two singles and one summary using three IDs', async t => {
  const f = await offline(t, ['accept', 'accept', 'accept', 'accept']);
  // The no-site fixture registers its independent diagnostic before any STOP.
  assert.deepEqual((await f.poll(-30, 0)).events, ['reader-unavailable']);
  assert.deepEqual((await f.poll(-20, 1)).events, ['single-failure']);
  assert.deepEqual((await f.poll(-10, 2)).events, ['single-failure']);
  assert.deepEqual((await f.poll(0, 3)).events, ['consecutive-stops']);
  assert.deepEqual((await f.poll(10, 3)).delivery, []);
  const ids = (await f.state()).outbox.filter(event => event.type !== 'reader-unavailable').map(event => event.id);
  assert.equal(ids.length, 3);
  assert.deepEqual(f.received.slice(1), ids);
  assert.equal(new Set(ids).size, 3);
});

test('sealed live policy withholds old, straddling and unproven incidents; absent broker preserves both monitors', async t => {
  const area = await mkdtemp(join(tmpdir(), 'ops49-live-'));
  const socketFile = join(area, 'test.sock');
  const seen = [];
  let dropReply = false;
  const server = createServer(socket => {
    let text = '';
    socket.on('data', bytes => {
      text += bytes;
      if (!text.endsWith('\n')) return;
      const request = JSON.parse(text);
      seen.push(request.event_id);
      if (dropReply) return socket.destroy();
      socket.end(JSON.stringify({ status: 'sent', event_key: createHash('sha256').update(request.event_id).digest('hex') }) + '\n');
    });
  });
  t.after(async () => {
    if (server.listening) await new Promise(done => server.close(done));
    await rm(area, { recursive: true, force: true });
  });
  const policy = await readFile(new URL('./live-policy.mjs', import.meta.url));
  const entrySha = process.env.OPS38_VERIFIED_ENTRY_SHA;
  const cutoff = at(0).getTime();
  // Import a data URL as the unit does. The loader uses a distinct entry URL
  // from the package's unmodified mock tests above.
  const { monitor } = await import(`data:text/javascript;base64,${policy.toString('base64')}`);
  const { productionMonitor: live } = await monitor(program, cutoff, entrySha, socketFile);
  const poll = (name, when, reader, fields = {}) => live({ root: join(area, name), now: at(when),
    mode: 'live', deploymentApproved: true, reader, ...fields });
  const events = async name => JSON.parse(await readFile(join(area, name, 'outbox.json'))).outbox;

  for (const [name, reader] of [['old', stopReader()], ['mixed', stopReader(3, 10)],
    ['old-single', stopReader(1)], ['equal', stopReader(3, 25)]]) {
    await poll(name, 40, reader);
    const rows = await events(name);
    assert.ok(rows.length > 0);
    assert.ok(rows.every(e => e.state === 'unconfirmed' && e.attempts === 0));
    const stops = rows.filter(e => ['single-failure', 'consecutive-stops'].includes(e.type));
    assert.equal(stops.length, 1);
    assert.equal(stops[0].ops38DeliveryDisposition, 'preactivation_incident_not_replayed');
  }
  await poll('unknown', 40, stopReader(0));
  assert.equal((await events('unknown'))[0].ops38DeliveryDisposition, 'incident_time_unproven_not_sent');

  const reader = stopReader(3, 30);
  const first = await poll('main', 40, reader);
  assert.equal(first.delivery[0].status, 'retry');
  assert.equal((await events('main'))[0].state, 'retry');
  assert.equal(JSON.parse(await readFile(join(area, 'main', 'heartbeat.json'))).checkedAt, at(40).toISOString());
  const heartbeat = await poll('heartbeat', 90, undefined, { watchHeartbeat: join(area, 'main') });
  assert.equal(heartbeat.status, 'checked');
  assert.equal(heartbeat.delivery[0].status, 'retry');
  assert.equal((await events('heartbeat'))[0].state, 'retry');
  assert.deepEqual(seen, []);

  await new Promise((done, fail) => server.once('error', fail).listen(socketFile, done));
  assert.equal((await poll('main', 50, reader)).delivery[0].status, 'sent');
  assert.equal((await poll('main', 60, reader)).delivery.length, 0);

  // Same poll, two genuinely distinct source times. The old stale map must
  // never get the new STOP's time, even with a working broker.
  const stale = siteReader('2026-11-13', stopReader(1, 30));
  const stalePoll = await poll('old-map', 40, stale);
  assert.ok(stalePoll.active.includes('stale-release'));
  assert.ok(!stalePoll.active.includes('reader-unavailable'));
  const firstRows = await events('old-map');
  const late = firstRows.find(e => e.type === 'stale-release');
  const fresh = firstRows.find(e => e.type === 'single-failure');
  assert.equal(late.ops49IncidentAt, '2026-11-15T16:00:00.000Z');
  assert.equal(late.ops38DeliveryDisposition, 'preactivation_incident_not_replayed');
  assert.equal(late.attempts, 0);
  assert.equal(fresh.state, 'sent');
  const stored = JSON.parse(await readFile(join(area, 'old-map', 'outbox.json')));
  assert.equal(stalePoll.ops49PollId, stored.ops49PollId);

  // JC-106 first sees this old incident after cutover, and later sees a clean
  // release. Only the polling timestamp is new, not the recovered incident.
  const recovery = await poll('old-map', 50, siteReader('2026-11-20', stopReader(0), { success: at(45) }));
  assert.ok(recovery.events.includes('recovered'));
  const oldRecovery = (await events('old-map')).find(e => e.type === 'recovered');
  assert.equal(oldRecovery.ops49IncidentAt, late.ops49IncidentAt);
  assert.equal(oldRecovery.ops38DeliveryDisposition, 'preactivation_incident_not_replayed');
  assert.equal(oldRecovery.attempts, 0);

  // Positive recovery: a proven post-cutover heartbeat incident does recover.
  await writeFile(join(area, 'main', 'heartbeat.json'), JSON.stringify({
    schema: 'imap.monitor-heartbeat/v1', checkedAt: at(92).toISOString(),
    marketTradeDate: null, reasonCode: '未記錄', failureSince: null,
  }), { mode: 0o600 });
  assert.ok((await poll('heartbeat', 100, undefined, { watchHeartbeat: join(area, 'main') })).events.includes('recovered'));
  const newRecovery = (await events('heartbeat')).find(e => e.type === 'recovered');
  assert.equal(newRecovery.ops49IncidentAt, at(40).toISOString());
  assert.equal(newRecovery.state, 'sent');

  dropReply = true;
  await poll('lost', 40, reader);
  assert.equal((await events('lost'))[0].state, 'unconfirmed');
  await poll('lost', 60, reader);
  assert.deepEqual(seen, [(await events('main')).find(e => e.state === 'sent').id, fresh.id,
    ...(await events('heartbeat')).map(e => e.id), (await events('lost')).find(e => e.type === 'consecutive-stops').id]);
});

test('fresh independent heartbeat emits no event and never opens the destination', async t => {
  const f = await offline(t, []);
  const heartbeat = join(f.area, 'main-monitor');
  await mkdir(heartbeat, { mode: 0o700 });
  await writeFile(join(heartbeat, 'heartbeat.json'), JSON.stringify({
    schema: 'imap.monitor-heartbeat/v1', checkedAt: at(-5).toISOString(),
    marketTradeDate: null, reasonCode: '未記錄', failureSince: null,
  }), { mode: 0o600 });
  const result = await productionMonitor({ root: f.root, watchHeartbeat: heartbeat,
    now: at(0), mode: 'mock', sender: f.sender });
  assert.deepEqual(result.events, []);
  assert.deepEqual(f.received, []);
});

test('broker explicitly refuses before claiming: delay 10 minutes then retry the same ID once', async t => {
  const f = await offline(t, ['busy', 'accept']);
  assert.equal((await f.poll(0)).delivery[0].status, 'retry');
  for (const minute of [1, 5, 9]) assert.deepEqual((await f.poll(minute)).delivery, []);
  assert.equal((await f.poll(10)).delivery[0].status, 'mock-sent');
  assert.deepEqual((await f.poll(25)).delivery, []);
  assert.equal(f.received.length, 2);
  assert.equal(new Set(f.received).size, 1);
  assert.equal(f.accepted.size, 1);
});

test('destination receives event but loses reply: record unconfirmed and do not send again', async t => {
  const f = await offline(t, ['lost']);
  assert.equal((await f.poll(0)).delivery[0].status, 'unconfirmed');
  assert.deepEqual((await f.poll(30)).delivery, []);
  assert.equal(f.received.length, 1);
  assert.equal(f.accepted.size, 1);
});
