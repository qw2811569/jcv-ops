import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import fs from 'node:fs';
import vm from 'node:vm';
import { test } from 'node:test';
import { WebSocket, WebSocketServer } from '/home/chenkuichen/app/test/node_modules/ws/wrapper.mjs';

const source = fs.readFileSync(new URL('./operator.mjs', import.meta.url), 'utf8');
const body = source.slice(source.indexOf('const ws=new WebSocket'));

async function run({ mode = 'success', Socket, beforeCreate, sources = ['fixture'], timeout = 700 } = {}) {
  let creates = 0, writes = 0, socket, options;
  const scheduled = new Set();
  const failure = { code: 'WS_ERR_UNSUPPORTED_MESSAGE_LENGTH' };
  class FakeSocket extends EventEmitter {
    constructor(url, opts) {
      super(); socket = this; options = opts;
      setImmediate(() => {
        if (mode === 'handshake-error') return this.emit('error', failure);
        if (mode === 'handshake-close') return this.emit('close', 1006);
        this.emit('open');
        if (mode === 'after-open-error') this.emit('error', failure);
      });
    }
    close() { this.emit('close', 1000); }
  }
  const context = {
    WebSocket: class extends (Socket || FakeSocket) {
      constructor(url, opts) { super(url, opts); socket = this; }
    }, base: 'https://fixture.invalid', token: 'fixture', cookie: 'fixture',
    task: { sources, output: 'fixture.json' },
    fs: { writeFileSync() { writes++; } },
    crypto: { randomUUID: () => 'fixture', createHash: () => ({ update: () => ({ digest: () => 'fixture' }) }) },
    Buffer, Date, Map, Error, Promise, AbortSignal,
    setTimeout(fn, ms) {
      const timer = setTimeout(() => { scheduled.delete(timer); fn(); }, ms);
      scheduled.add(timer); return timer;
    },
    console: { log() {} },
    fetch: async () => {
      if (beforeCreate) await beforeCreate;
      creates++;
      const sessionId = `fixture-${creates}`;
      if (mode === 'during-create-error' || mode === 'during-create-close') {
        setImmediate(() => socket.emit(mode.endsWith('error') ? 'error' : 'close', mode.endsWith('error') ? failure : 1006));
        return new Promise(() => {});
      }
      if (mode === 'waiting-error' || mode === 'waiting-close') {
        setTimeout(() => socket.emit(mode.endsWith('error') ? 'error' : 'close', mode.endsWith('error') ? failure : 1006), 10);
      } else if (mode !== 'missing-exit' && mode !== 'nonzero-exit') {
        setTimeout(() => {
          socket.emit('message', Buffer.from(JSON.stringify({ type: 'terminal:data', sessionId, data: '\n__JCV_MAINT_EXIT__ 0\n' })));
          socket.emit('message', Buffer.from(JSON.stringify({ type: 'session:close', sessionId })));
          if (mode === 'between-sources-close') socket.emit('close', 1006);
        }, 10);
      } else {
        setTimeout(() => {
          socket.emit('message', Buffer.from(JSON.stringify({ type: 'terminal:data', sessionId, data: mode === 'missing-exit' ? 'fixture' : '\n__JCV_MAINT_EXIT__ 1\n' })));
          socket.emit('message', Buffer.from(JSON.stringify({ type: 'session:close', sessionId })));
        }, 10);
      }
      return { ok: true, json: async () => ({ ok: true, sessionId }) };
    },
  };
  let timer;
  try {
    await Promise.race([
      vm.runInNewContext(`(async()=>{${body}\n})()`, context),
      new Promise((_, reject) => { timer = setTimeout(() => reject(Error('FAIL_FAST_DEADLINE')), timeout); }),
    ]);
    return { creates, writes, options };
  } catch (error) {
    return { creates, writes, options, error: error.message };
  } finally { clearTimeout(timer); for (const timer of scheduled) clearTimeout(timer); }
}

for (const mode of ['handshake-error', 'after-open-error', 'during-create-error', 'waiting-error']) {
  test(`${mode} reports safe WS error before deadline`, async () => {
    const result = await run({ mode });
    assert.match(result.error || '', /operator websocket error WS_ERR_UNSUPPORTED_MESSAGE_LENGTH/);
    assert.equal(result.writes, 0);
  });
}
for (const mode of ['handshake-close', 'during-create-close', 'waiting-close', 'between-sources-close']) {
  test(`${mode} reports close before deadline`, async () => {
    const result = await run({ mode, sources: ['fixture', 'fixture2'] });
    assert.match(result.error || '', /operator websocket closed 1006/);
    assert.ok(result.creates <= 1);
  });
}
test('successful terminal still requires exit witness and writes receipts', async () => {
  const result = await run({ sources: ['fixture', 'fixture2'] });
  assert.equal(result.error, undefined);
  assert.equal(result.writes, 2);
});
for (const [mode, expected] of [['missing-exit', 'operator exit witness missing'], ['nonzero-exit', 'operator remote failure']]) {
  test(mode, async () => assert.match((await run({ mode })).error, new RegExp(expected)));
}
test('native ws accepts a 116 MiB snapshot with bounded headroom', async () => {
  const server = new WebSocketServer({ host: '127.0.0.1', port: 0 });
  await new Promise(resolve => server.once('listening', resolve));
  server.on('connection', peer => {
    peer.on('error', () => {});
    peer.send(JSON.stringify({ type: 'snapshot', padding: 'x'.repeat(116 * 1024 * 1024) }));
    peer.on('message', () => {});
  });
  let options;
  let received;
  const beforeCreate = new Promise(resolve => { received = resolve; });
  class LocalSocket extends WebSocket {
    constructor(url, opts) {
      options = opts; super(`ws://127.0.0.1:${server.address().port}`, opts);
      this.once('message', received);
    }
  }
  try {
    const result = await run({ Socket: LocalSocket, beforeCreate, timeout: 5000 });
    assert.equal(result.error, undefined);
    assert.ok(options.maxPayload >= 116 * 1024 * 1024);
    assert.ok(options.maxPayload <= 256 * 1024 * 1024);
  } finally {
    for (const client of server.clients) client.terminate();
    await new Promise(resolve => server.close(resolve));
  }
});
