// OPS-53 reader 續段：上游原 client／server 的離線正反測（合成資料、真 Unix socket）。
// 執行：先在 imap-monitor/macos/upstream 跑 `npm ci --ignore-scripts`，再
//   node --test imap-monitor/macos/test_reader_port.mjs
// 卷查核在這裡用真 fstat／lstat 驗邏輯（/dev 是真掛載根）；真卷（APFS 映像）的端到端在
// test_reader_launch.py 的 DiskImageVolume。
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { lstatSync, readFileSync, readdirSync } from 'node:fs';
import { lstat, mkdtemp, readFile, readdir, rename, rm, symlink, writeFile } from 'node:fs/promises';
import net from 'node:net';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { writeProducerFixture, RELEASE_ID, ATTEMPT_ID } from './reader_port_fixture.mjs';
import { createLocalReader } from './upstream/scripts/imap/production-monitor.mjs';
import { createReaderClient, startReader, validCommand, READER_SOCKET } from './upstream/scripts/imap/monitor-reader.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const UPSTREAM = join(HERE, 'upstream');
const PIN = JSON.parse(readFileSync(join(UPSTREAM, 'PIN.json'), 'utf8'));
const sha256 = bytes => createHash('sha256').update(bytes).digest('hex');

async function temp(t) {
  const directory = await mkdtemp(join(tmpdir(), 'ops53-reader-'));
  t.after(() => rm(directory, { recursive: true, force: true }));
  return directory;
}

async function fixture(t, logicalRoot) {
  const directory = await temp(t);
  const root = join(directory, 'vol/producer'), site = join(directory, 'vol/site');
  const { expected, outside } = await writeProducerFixture(root, site, logicalRoot);
  return { directory, root, site, expected, outside, socketFile: join(directory, 'reader.sock') };
}

// 上游原 server 直接讀合成目錄（參考行為）。
async function serve(t, f) {
  const reader = createLocalReader({ root: f.root, siteRoot: f.site });
  const server = await startReader({ socketFile: f.socketFile, reader });
  t.after(() => server.close());
  return { server, client: createReaderClient({ socketFile: f.socketFile, timeoutMs: 5000 }) };
}

function raw(socketFile, payload, { end = true } = {}) {
  return new Promise((accept, reject) => {
    const socket = net.createConnection(socketFile);
    let data = Buffer.alloc(0);
    socket.on('connect', () => (end ? socket.end(payload) : socket.write(payload)));
    socket.on('data', chunk => { data = Buffer.concat([data, chunk]); });
    socket.on('close', () => accept(data.toString('utf8')));
    socket.on('error', error => (error.code === 'ECONNRESET' || error.code === 'EPIPE' ? accept(data.toString('utf8')) : reject(error)));
  });
}

async function treeState(path) {
  const out = {};
  async function walk(current) {
    const info = await lstat(current);
    const key = current.slice(path.length) || '/';
    if (info.isSymbolicLink()) out[key] = ['link', info.mtimeMs, info.mode];
    else if (info.isDirectory()) {
      out[key] = ['dir', info.mtimeMs, info.ctimeMs, info.mode];
      for (const name of (await readdir(current)).sort()) await walk(join(current, name));
    } else out[key] = ['file', sha256(await readFile(current)), info.mtimeMs, info.ctimeMs, info.mode, info.size];
  }
  await walk(path);
  return out;
}

// ---- 上游釘選 -------------------------------------------------------------------

test('vendored upstream files match the approved manifest pins byte for byte', () => {
  assert.equal(PIN.source.manifestSha256, '4c7b1fbd058536809be1adbd21751fb115f150d6c5b2eda0328db5a4262cb8e5');
  assert.equal(PIN.source.baseCommit, '6d09874ca91a5fb326236d14dd1997f5e2ae9dfe');
  assert.equal(Object.keys(PIN.files).length, 17);
  for (const [path, { sha256: digest, bytes }] of Object.entries(PIN.files)) {
    const info = lstatSync(join(UPSTREAM, path));
    assert(info.isFile() && !info.isSymbolicLink(), path);
    const data = readFileSync(join(UPSTREAM, path));
    assert.equal(data.length, bytes, path);
    assert.equal(sha256(data), digest, path);
  }
});

test('the vendored set is exactly the manifest import closure of monitor-reader.mjs', () => {
  const closure = new Set(); const stack = [PIN.entry];
  while (stack.length) {
    const path = stack.pop(); if (closure.has(path)) continue; closure.add(path);
    for (const dependency of PIN.imports[path] ?? []) if (!dependency.startsWith('node:') && !dependency.startsWith('ajv')) stack.push(dependency);
  }
  assert.deepEqual([...closure].sort(), Object.keys(PIN.files).sort());
  // 原碼內的靜態 import／re-export 與 manifest 記載一致（避免漏帶相依檔）。manifest 另把執行時
  // 以 new URL 讀的 JSON（schema、行事曆）列為相依，這些只核已隨附。
  for (const path of Object.keys(PIN.files).filter(p => p.endsWith('.mjs'))) {
    const source = readFileSync(join(UPSTREAM, path), 'utf8');
    const found = [...new Set([...source.matchAll(/^(?:import|export)\s[^'"]*?from\s+'([^']+)'/gm)].map(m => m[1])
      .map(spec => (spec.startsWith('.') ? join(dirname(path), spec) : spec)))].sort();
    const urls = [...source.matchAll(/new URL\('(\.[^']+)', import\.meta\.url\)/g)].map(m => join(dirname(path), m[1]));
    const listed = PIN.imports[path] ?? [];
    const runtime = listed.filter(p => !found.includes(p));
    for (const p of runtime) assert(urls.some(u => p === u || p.startsWith(u.endsWith('/') ? u : u + '/')), `${path} -> ${p}`);
    for (const p of found) assert(listed.includes(p), `${path} -> ${p}`);
    for (const p of listed.filter(p => !p.startsWith('node:') && !p.startsWith('ajv'))) assert(Object.hasOwn(PIN.files, p), p);
  }
});

test('upstream Linux defaults are unchanged; the worker carries no Linux path', () => {
  assert.equal(READER_SOCKET, '/run/jcv-imap-reader/reader.sock');
  const source = readFileSync(join(UPSTREAM, 'scripts/imap/monitor-reader.mjs'), 'utf8');
  assert.match(source, /createLocalReader\(\{ siteRoot: '\/srv\/jcv-imap\/site' \}\)/);
  for (const name of ['reader_worker.mjs', 'reader_client.mjs', 'reader_fs_shim.mjs', 'reader_fs_hook.mjs']) {
    const code = readFileSync(join(HERE, name), 'utf8').split('\n').filter(line => !line.trimStart().startsWith('//')).join('\n');
    assert.doesNotMatch(code, /\/srv\/jcv-imap|\/var\/lib\/jcv-imap|\/run\/jcv-imap/, name);
  }
});

// ---- 協定：正測 -------------------------------------------------------------------

test('original client and server: every fixed command returns the exact synthetic producer bytes', async t => {
  const f = await fixture(t); const { client } = await serve(t, f);
  assert.equal(Object.keys(f.expected).length, 14);
  for (const [command, expected] of Object.entries(f.expected)) {
    assert(validCommand(command), command);
    assert.deepEqual(await client(command), expected, command);
  }
});

test('wire format is the upstream one: one JSON line in, base64 data line out; socket mode 0660', async t => {
  const f = await fixture(t); await serve(t, f);
  assert.equal((await lstat(f.socketFile)).mode & 0o777, 0o660);
  const reply = await raw(f.socketFile, JSON.stringify({ command: 'status' }) + '\n');
  assert(reply.endsWith('\n'));
  const parsed = JSON.parse(reply);
  assert.deepEqual(Object.keys(parsed), ['data']);
  assert.deepEqual(Buffer.from(parsed.data, 'base64'), f.expected.status);
});

// ---- 協定：反測 -------------------------------------------------------------------

test('client refuses invalid commands before connecting', async t => {
  const f = await fixture(t); let connections = 0;
  const server = net.createServer(socket => { connections++; socket.destroy(); });
  await new Promise(accept => server.listen(f.socketFile, accept)); t.after(() => server.close());
  const client = createReaderClient({ socketFile: f.socketFile, timeoutMs: 2000 });
  for (const command of ['', 'secret', 'status ', 'attempt ../secret.json', `packet ${RELEASE_ID}/../x`, 'manifest 2026', 'latest\n', 7, null]) {
    await assert.rejects(client(command), /MONITOR_READER_INVALID/, String(command));
  }
  assert.equal(connections, 0);
});

test('server rejects malformed, oversized, extra-key and non-whitelisted requests', async t => {
  const f = await fixture(t); await serve(t, f);
  const unavailable = '{"error":"READER_UNAVAILABLE"}\n';
  assert.equal(await raw(f.socketFile, 'not json\n'), unavailable);
  assert.equal(await raw(f.socketFile, JSON.stringify({ command: 'status', extra: 1 }) + '\n'), unavailable);
  assert.equal(await raw(f.socketFile, JSON.stringify({ command: 'cat /etc/passwd' }) + '\n'), unavailable);
  assert.equal(await raw(f.socketFile, JSON.stringify({ command: 'attempt ../../secret.json' }) + '\n'), unavailable);
  assert.equal(await raw(f.socketFile, JSON.stringify({ command: 'x'.repeat(300) }) + '\n'), '');
  // 沒有換行：伺服端不回應，等到上游 20 秒逾時前由客戶端自行放棄。
  const pending = raw(f.socketFile, JSON.stringify({ command: 'status' }), { end: false });
  const outcome = await Promise.race([pending.then(() => 'replied'), new Promise(r => setTimeout(() => r('waiting'), 300))]);
  assert.equal(outcome, 'waiting');
});

test('client treats an error reply, a malformed reply and a silent server as unavailable', async t => {
  const f = await fixture(t);
  const replies = ['{"error":"READER_UNAVAILABLE"}\n', '{"data":"x","more":1}\n', 'garbage\n', null];
  let index = 0;
  const server = net.createServer({ allowHalfOpen: true }, socket => {
    const reply = replies[index++];
    socket.on('data', () => { if (reply !== null) socket.end(reply); });
  });
  await new Promise(accept => server.listen(f.socketFile, accept)); t.after(() => server.close());
  const client = createReaderClient({ socketFile: f.socketFile, timeoutMs: 300 });
  for (let i = 0; i < replies.length; i++) await assert.rejects(client('status'), /MONITOR_READER_UNAVAILABLE/);
  await assert.rejects(createReaderClient({ socketFile: join(f.directory, 'absent.sock'), timeoutMs: 300 })('status'), /MONITOR_READER_UNAVAILABLE/);
});

test('reads outside the upstream scope, symlinks and broken pointers are refused', async t => {
  const f = await fixture(t); const { client } = await serve(t, f);
  // 不在範圍內的檔沒有任何指令可讀；release-path 只回邏輯路徑，不讀檔。
  for (const command of Object.keys(f.expected)) {
    const reply = await client(command);
    for (const path of Object.values(f.outside)) assert(!reply.includes(readFileSync(path)), `${command} leaked ${path}`);
  }
  // 中間層換成 symlink（即使指向合法內容）即拒絕。
  await rename(join(f.root, 'state'), join(f.root, 'state-real'));
  await symlink('state-real', join(f.root, 'state'));
  await assert.rejects(client('calls'), /MONITOR_READER_UNAVAILABLE/);
  // current 指向非核准形式。
  await rm(join(f.site, 'current'));
  await symlink('../elsewhere', join(f.site, 'current'));
  await assert.rejects(client('latest'), /MONITOR_READER_UNAVAILABLE/);
  // 缺檔。
  await rm(join(f.root, 'runs/latest.json'));
  await assert.rejects(client('run'), /MONITOR_READER_UNAVAILABLE/);
  // attempts 目錄出現不合格名稱：整份清單拒絕，不靜默略過。
  await writeFile(join(f.root, 'runs/attempts/unexpected.json'), '{}');
  await assert.rejects(client('attempt-files'), /MONITOR_READER_UNAVAILABLE/);
});

test('upstream start refuses an existing socket path and never removes it', async t => {
  const f = await fixture(t);
  await writeFile(f.socketFile, 'not a socket');
  await assert.rejects(startReader({ socketFile: f.socketFile, reader: async () => Buffer.alloc(0) }), /READER_SOCKET_EXISTS/);
  assert.equal(await readFile(f.socketFile, 'utf8'), 'not a socket');
  // 活端點衝突：第二個 reader 同樣拒絕，第一個不受影響。
  const live = join(f.directory, 'live.sock');
  const first = await startReader({ socketFile: live, reader: async () => Buffer.from('ok') }); t.after(() => first.close());
  await assert.rejects(startReader({ socketFile: live, reader: async () => Buffer.alloc(0) }), /READER_SOCKET_EXISTS/);
  assert.deepEqual(await createReaderClient({ socketFile: live })('status'), Buffer.from('ok'));
});

// ---- 唯讀 -------------------------------------------------------------------------

test('a full command sweep leaves the producer tree and the producer lock byte-for-byte unchanged', async t => {
  const f = await fixture(t);
  const volume = join(f.directory, 'vol');
  const before = await treeState(volume);
  const lockBefore = await readFile(f.outside.lock);
  const { client } = await serve(t, f);
  for (let round = 0; round < 2; round++) for (const command of Object.keys(f.expected)) await client(command);
  assert.deepEqual(await treeState(volume), before);
  assert.deepEqual(await readFile(f.outside.lock), lockBefore);
});

// ---- reader_worker.mjs：上游原碼的檔案系統呼叫全部經 IPC ----------------------------------

// 測試用 broker：把上游路徑（邏輯根／虛擬 site 根）對應到合成目錄，用真檔案系統回答。
// 真正的服務以 fd-relative 邊界回答（test_reader_service.py）；這裡只驗 worker 端的行為。
function localBroker(map) {
  const resolvePath = path => {
    if (typeof path !== 'string') return null;
    for (const [virtual, real] of map) if (path === virtual || path.startsWith(virtual + '/')) return real + path.slice(virtual.length);
    return null;
  };
  const kind = info => (info.isSymbolicLink() ? 'symlink' : info.isFile() ? 'file' : info.isDirectory() ? 'dir' : 'other');
  const handles = new Map();
  return async message => {
    try {
      if (message.op === 'read' || message.op === 'close' || message.op === 'next' || message.op === 'closedir') {
        const h = handles.get(message.handle);
        if (!h) return { ok: false };
        if (message.op === 'read') return { ok: true, data: readFileSync(h.real).toString('base64') };
        if (message.op === 'next') return { ok: true, value: { entry: h.entries.length ? h.entries.shift() : null } };
        handles.delete(message.handle);
        return { ok: true, value: {} };
      }
      const real = resolvePath(message.path);
      if (real === null) return { ok: false };
      if (message.op === 'lstat') { const info = lstatSync(real); return { ok: true, value: { kind: kind(info), size: info.size } }; }
      if (message.op === 'open') {
        const info = lstatSync(real); if (!info.isFile()) return { ok: false };
        const handle = handles.size + 100; handles.set(handle, { real });
        return { ok: true, value: { size: info.size, handle } };
      }
      if (message.op === 'readlink') return { ok: true, value: { target: (await import('node:fs')).readlinkSync(real) } };
      const entries = readdirSync(real, { withFileTypes: true }).map(e => [e.name, kind(e)]).sort();
      if (message.op === 'list') return { ok: true, value: { entries } };
      if (message.op === 'opendir') { const handle = handles.size + 100; handles.set(handle, { entries }); return { ok: true, value: { handle } }; }
    } catch { return { ok: false }; }
    return { ok: false };
  };
}

async function startWorker(t) {
  const child = spawn(process.execPath, [join(HERE, 'reader_worker.mjs')], { stdio: ['pipe', 'pipe', 'inherit'] });
  t.after(() => child.kill());
  const lines = createInterface({ input: child.stdout })[Symbol.asyncIterator]();
  const next = async () => JSON.parse((await lines.next()).value);
  const ready = await next();
  const ask = async (command, root, site, broker) => {
    const ops = [];
    child.stdin.write(JSON.stringify({ type: 'request', command, root, site }) + '\n');
    for (;;) {
      const message = await next();
      if (message.type === 'done') return { ...message, ops };
      ops.push([message.op, message.path ?? `#${message.handle}`]);
      child.stdin.write(JSON.stringify({ type: 'result', ...(await broker(message)) }) + '\n');
    }
  };
  return { ready, ask };
}

const LOGICAL = '/var/lib/jcv-imap', SITE_VIRTUAL = '/ops53-reader-site';

test('worker reports an active fs shim and the pinned ajv', async t => {
  const { ready } = await startWorker(t);
  assert.equal(ready.type, 'ready');
  assert.equal(ready.shim, true);
  assert.equal(ready.ajv, join(UPSTREAM, 'node_modules/ajv/dist/2020.js'));
});

test('every fixed command returns the upstream bytes through IPC; release-path uses the logical root', async t => {
  const f = await fixture(t, LOGICAL);
  const { ask } = await startWorker(t);
  const broker = localBroker([[LOGICAL, f.root], [SITE_VIRTUAL, f.site]]);
  for (const [command, data] of Object.entries(f.expected)) {
    const reply = await ask(command, LOGICAL, SITE_VIRTUAL, broker);
    assert.deepEqual(Buffer.from(reply.data, 'base64'), data, command);
    for (const [, path] of reply.ops) assert(path.startsWith('#') || path === LOGICAL || path.startsWith(LOGICAL + '/') || path.startsWith(SITE_VIRTUAL), path);
  }
});

test('the worker never reads the file system directly: a refusing broker fails every command', async t => {
  const f = await fixture(t, LOGICAL);
  const { ask } = await startWorker(t);
  for (const command of Object.keys(f.expected)) {
    const reply = await ask(command, f.root, f.site, async () => ({ ok: false }));
    assert.equal(reply.data, undefined, command);
    assert(reply.ops.length >= 1, command);
  }
});

test('upstream order: rejected steps stop further reads; latest ends with status then current', async t => {
  const f = await fixture(t, LOGICAL);
  const { ask } = await startWorker(t);
  const broker = localBroker([[LOGICAL, f.root], [SITE_VIRTUAL, f.site]]);
  const latest = await ask('latest', LOGICAL, SITE_VIRTUAL, broker);
  assert(latest.data);
  // 上游最後先重讀 status，再重查 current（currentId：lstat root／site／current 後 readlink）。
  const opens = latest.ops.filter(op => op[0] === 'open');
  assert.equal(opens.at(-1)[1], `${SITE_VIRTUAL}/status.json`);
  assert.deepEqual(latest.ops.at(-1), ['readlink', `${SITE_VIRTUAL}/current`]);
  // 每次 open 之後都是 read 再 close（同一個 handle）。
  latest.ops.forEach((op, i) => { if (op[0] === 'open') assert.deepEqual([latest.ops[i + 1][0], latest.ops[i + 2][0]], ['read', 'close']); });
  // UUID 不是 v4：上游在開檔前就拒絕，只做了 directory(root)。
  const attempt = await ask('attempt 00000000-0000-0000-0000-000000000000-start.json', LOGICAL, SITE_VIRTUAL, broker);
  assert.equal(attempt.data, undefined);
  assert.deepEqual(attempt.ops.map(op => op[0]), ['lstat']);
  // status 不合 schema：不讀 manifest／release／packet。
  await writeFile(join(f.site, 'status.json'), JSON.stringify({ schema: 'imap.status/v1', status: 'bogus' }));
  const broken = await ask('latest', LOGICAL, SITE_VIRTUAL, broker);
  assert.equal(broken.data, undefined);
  assert(!broken.ops.some(([, path]) => /manifests|release\.json|packet\.json/.test(path)), JSON.stringify(broken.ops));
});

test('opendir is consumed one entry at a time and closed as soon as upstream rejects an entry', async t => {
  const f = await fixture(t, LOGICAL);
  for (let i = 0; i < 5; i++) await writeFile(join(f.root, `runs/attempts/zz-unexpected-${i}.json`), '{}');
  await writeFile(join(f.root, 'runs/attempts/00-unexpected.json'), '{}');  // 排序後第一筆就不合格
  const { ask } = await startWorker(t);
  const reply = await ask('attempt-files', LOGICAL, SITE_VIRTUAL, localBroker([[LOGICAL, f.root], [SITE_VIRTUAL, f.site]]));
  assert.equal(reply.data, undefined);
  assert.deepEqual(reply.ops.map(op => op[0]), ['lstat', 'lstat', 'lstat', 'opendir', 'next', 'closedir']);
});

test('worker rejects invalid commands and roots before any IPC', async t => {
  const { ask } = await startWorker(t);
  const broker = async () => assert.fail('no fs call expected');
  assert.equal((await ask('secret', LOGICAL, SITE_VIRTUAL, broker)).error, 'MONITOR_READER_INVALID');
  assert.equal((await ask('status', 'relative', SITE_VIRTUAL, broker)).error, 'WORKER_REQUEST_INVALID');
  assert.equal((await ask('status', LOGICAL, '/', broker)).error, 'WORKER_REQUEST_INVALID');
});

test('the fixture attempt name and release id satisfy the upstream patterns used by the sandbox scope', () => {
  assert(validCommand(`attempt ${ATTEMPT_ID}-start.json`));
  assert(validCommand(`packet ${RELEASE_ID}`));
  assert.deepEqual(readdirSync(join(UPSTREAM, 'node_modules')).filter(n => !n.startsWith('.')).sort(), Object.keys(PIN.npm).sort());
});
