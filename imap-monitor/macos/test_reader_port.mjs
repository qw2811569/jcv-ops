// OPS-53 reader 續段：上游原 client／server 的離線正反測（合成資料、真 Unix socket）。
// 執行：先在 imap-monitor/macos/upstream 跑 `npm ci --ignore-scripts`，再
//   node --test imap-monitor/macos/test_reader_port.mjs
// 卷查核在這裡用真 fstat／lstat 驗邏輯（/dev 是真掛載根）；真卷（APFS 映像）的端到端在
// test_reader_launch.py 的 DiskImageVolume。
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { closeSync, constants, lstatSync, openSync, readFileSync, readdirSync } from 'node:fs';
import { lstat, mkdtemp, readFile, readdir, rename, rm, symlink, writeFile, mkdir } from 'node:fs/promises';
import net from 'node:net';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { createGuardedReader, createVolumeGuard, startMacosReader, VOLUME_CHANGED } from './reader-macos.mjs';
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

async function fixture(t) {
  const directory = await temp(t);
  const root = join(directory, 'vol/producer'), site = join(directory, 'vol/site');
  const { expected, outside } = await writeProducerFixture(root, site);
  return { directory, root, site, expected, outside, socketFile: join(directory, 'reader.sock') };
}

// guard 注入：這一組只驗協定與讀取範圍；卷查核另有真 fstat 測試。
async function serve(t, f, guard = () => {}, onViolation = () => {}) {
  const reader = createGuardedReader({ reader: createLocalReader({ root: f.root, siteRoot: f.site }), guard, onViolation });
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

test('upstream Linux defaults are unchanged; macOS paths come only from startMacosReader arguments', () => {
  assert.equal(READER_SOCKET, '/run/jcv-imap-reader/reader.sock');
  const source = readFileSync(join(UPSTREAM, 'scripts/imap/monitor-reader.mjs'), 'utf8');
  assert.match(source, /createLocalReader\(\{ siteRoot: '\/srv\/jcv-imap\/site' \}\)/);
  const port = readFileSync(join(HERE, 'reader-macos.mjs'), 'utf8').split('\n').filter(line => !line.trimStart().startsWith('//')).join('\n');
  assert.doesNotMatch(port, /\/srv\/jcv-imap|\/var\/lib\/jcv-imap|\/run\/jcv-imap/);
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

// ---- 卷查核（真 fstat／lstat） ------------------------------------------------------

function mountRoot() {
  // /dev 在 macOS（devfs）與 Linux（devtmpfs）都是獨立掛載；不是的平台就略過。
  try { return lstatSync('/dev', { bigint: true }).dev !== lstatSync('/', { bigint: true }).dev ? '/dev' : null; } catch { return null; }
}

test('volume guard accepts the held mount-root descriptor only while the path still names it', { skip: mountRoot() ? false : '/dev 不是獨立掛載' }, async t => {
  const fd = openSync('/dev', constants.O_RDONLY | constants.O_DIRECTORY);
  t.after(() => { try { closeSync(fd); } catch {} });
  const info = lstatSync('/dev', { bigint: true });
  createVolumeGuard({ mountPoint: '/dev', fd, expected: { dev: info.dev, ino: info.ino } })();
  // 身分不同（模擬換卷後的 dev／ino）。
  assert.throws(() => createVolumeGuard({ mountPoint: '/dev', fd, expected: { dev: info.dev + 1n, ino: info.ino } })(), { message: VOLUME_CHANGED });
  assert.throws(() => createVolumeGuard({ mountPoint: '/dev', fd, expected: { dev: info.dev, ino: info.ino + 1n } })(), { message: VOLUME_CHANGED });
  // 描述符失效（強制卸載後 macOS 回 EBADF；這裡以關閉模擬）。
  const guard = createVolumeGuard({ mountPoint: '/dev', fd, expected: { dev: info.dev, ino: info.ino } });
  closeSync(fd);
  assert.throws(guard, { message: VOLUME_CHANGED });
});

test('volume guard refuses a same-name plain directory, a symlink and a descriptor for another directory', async t => {
  const directory = await temp(t);
  const plain = join(directory, 'vol'); await mkdir(plain);
  const fd = openSync(plain, constants.O_RDONLY | constants.O_DIRECTORY); t.after(() => closeSync(fd));
  const info = lstatSync(plain, { bigint: true });
  // 同名普通目錄：與上一層同一裝置，不是掛載根。
  assert.throws(() => createVolumeGuard({ mountPoint: plain, fd, expected: { dev: info.dev, ino: info.ino } })(), { message: VOLUME_CHANGED });
  if (mountRoot()) {
    const dev = lstatSync('/dev', { bigint: true });
    const link = join(directory, 'link'); await symlink('/dev', link);
    const devFd = openSync('/dev', constants.O_RDONLY | constants.O_DIRECTORY); t.after(() => closeSync(devFd));
    assert.throws(() => createVolumeGuard({ mountPoint: link, fd: devFd, expected: { dev: dev.dev, ino: dev.ino } })(), { message: VOLUME_CHANGED });
    // 路徑是真掛載根，但手上描述符是別的目錄。
    assert.throws(() => createVolumeGuard({ mountPoint: '/dev', fd, expected: { dev: dev.dev, ino: dev.ino } })(), { message: VOLUME_CHANGED });
  }
  for (const bad of [{ mountPoint: 'relative', fd: 3 }, { mountPoint: '/', fd: 3 }, { mountPoint: '/a/', fd: 3 }, { mountPoint: '/a', fd: 1 }]) {
    assert.throws(() => createVolumeGuard({ ...bad, expected: { dev: 1, ino: 1 } }), /MONITOR_READER_CONFIG_INVALID/);
  }
});

test('a volume violation mid-service rejects the request, reports once and stops the reader', async t => {
  const f = await fixture(t);
  let healthy = true, reports = 0;
  const guard = () => { if (!healthy) throw Error(VOLUME_CHANGED); };
  const { server, client } = await serve(t, f, guard, () => { reports++; server.close(); });
  assert.deepEqual(await client('status'), f.expected.status);
  healthy = false;
  await assert.rejects(client('status'), /MONITOR_READER_UNAVAILABLE/);
  assert.equal(reports, 1);
  // 停止後 socket 由 Node 關閉時移除，之後任何請求都失敗；即使卷恢復也不自動重開。
  healthy = true;
  await assert.rejects(client('status'), /MONITOR_READER_UNAVAILABLE/);
  await assert.rejects(lstat(f.socketFile), { code: 'ENOENT' });
});

test('a violation detected after the read discards the data', async t => {
  const f = await fixture(t);
  let calls = 0;
  const guard = () => { if (++calls === 2) throw Error(VOLUME_CHANGED); };
  const reader = createGuardedReader({ reader: createLocalReader({ root: f.root, siteRoot: f.site }), guard, onViolation: () => {} });
  await assert.rejects(reader('status'), { message: VOLUME_CHANGED });
  await assert.rejects(reader('status'), { message: VOLUME_CHANGED }); // 已違規：之後一律拒絕
  assert.equal(calls, 2);
});

test('startMacosReader refuses roots outside the mount, a socket inside it and non-canonical paths', async t => {
  const f = await fixture(t);
  const mount = join(f.directory, 'vol');
  const base = { socketFile: f.socketFile, mountPoint: mount, root: f.root, site: f.site, fd: 3, expected: { dev: 1, ino: 1 } };
  for (const change of [{ root: f.directory }, { site: '/elsewhere/site' }, { root: mount }, { socketFile: join(mount, 'reader.sock') },
    { root: f.root + '/' }, { site: 'relative' }, { socketFile: f.directory + '/../x.sock' }]) {
    await assert.rejects(startMacosReader({ ...base, ...change }), /MONITOR_READER_CONFIG_INVALID/, JSON.stringify(change));
  }
  // 設定合格但掛載點不是掛載根：在 listen 之前就拒絕，不建立 socket。
  const fd = openSync(mount, constants.O_RDONLY | constants.O_DIRECTORY); t.after(() => closeSync(fd));
  const info = lstatSync(mount, { bigint: true });
  await assert.rejects(startMacosReader({ ...base, fd, expected: { dev: info.dev, ino: info.ino } }), { message: VOLUME_CHANGED });
  await assert.rejects(lstat(f.socketFile), { code: 'ENOENT' });
});

test('the fixture attempt name and release id satisfy the upstream patterns used by the sandbox scope', () => {
  assert(validCommand(`attempt ${ATTEMPT_ID}-start.json`));
  assert(validCommand(`packet ${RELEASE_ID}`));
  assert.deepEqual(readdirSync(join(UPSTREAM, 'node_modules')).filter(n => !n.startsWith('.')).sort(), Object.keys(PIN.npm).sort());
});
