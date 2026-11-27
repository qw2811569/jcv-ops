// Real Unix stream to a disposable destination. Synthetic publisher receipts only.
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdtemp, mkdir, readFile, writeFile, rm } from 'node:fs/promises';
import { createServer } from 'node:net';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { test } from 'node:test';

const program = process.env.OPS38_VERIFIED_PROGRAM;
assert(program, 'run offline-check.py to verify and extract the pinned program');
const entry = resolve(program, 'scripts/imap/production-monitor.mjs');
const { productionMonitor, requestUnix } = await import(pathToFileURL(entry));
const at = minutes => new Date(Date.UTC(2026, 10, 20, 15, minutes));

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
    assert.ok(rows.every(e => e.state === 'unconfirmed' && e.attempts === 0
      && e.ops38DeliveryDisposition === 'preactivation_incident_not_replayed'));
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
  dropReply = true;
  await poll('lost', 40, reader);
  assert.equal((await events('lost'))[0].state, 'unconfirmed');
  await poll('lost', 60, reader);
  assert.deepEqual(seen, [(await events('main'))[0].id, (await events('lost'))[0].id]);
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
