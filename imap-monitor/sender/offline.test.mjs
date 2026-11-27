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
const { productionMonitor, requestUnix } = await import(pathToFileURL(resolve(program, 'scripts/imap/production-monitor.mjs')));
const at = minutes => new Date(Date.UTC(2026, 10, 20, 15, minutes));

function stopReader(count = 3) {
  const receipts = {};
  for (const [index, minute] of [-25, -15, -5].entries()) {
    if (index >= count) break;
    const attemptId = `00000000-0000-4000-a000-00000000000${index}`;
    const startedAt = at(minute).toISOString();
    const identity = { schema: 'imap.attempt/v1', attemptId, startedAt };
    receipts[`${attemptId}-start.json`] = {
      ...identity, state: 'started', scheduled: true, historicalReplay: false,
      runDate: null, evaluationDate: null,
    };
    receipts[`${attemptId}-finish.json`] = {
      ...identity, state: 'finished', finishedAt: at(minute + 1).toISOString(),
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

test('a pre-cutover STOP first observed after cutover is eligible because it was not in outbox', async t => {
  const f = await offline(t, ['accept']);
  const cutover = at(-1);
  const reader = stopReader();
  const inventory = JSON.parse(await reader('attempt-files')).names;
  for (const name of inventory.filter(name => name.endsWith('-finish.json'))) {
    const finish = JSON.parse(await reader('attempt ' + name));
    assert.ok(new Date(finish.finishedAt) < cutover);
  }
  await f.poll(0);
  const [event] = (await f.state()).outbox;
  assert.ok(new Date(event.createdAt) > cutover);
  assert.deepEqual(f.received, [event.id]);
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
