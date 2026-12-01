// OPS-53 reader 續段的合成 producer 資料與測試用客戶端。全部是合成值，不含真實帳本或 mail。
// 形狀依上游 production-monitor.mjs 的 createLocalReader／validateStatus／releaseRecord 原文。
//
// CLI（供 Python 端到端測試）：
//   node reader_port_fixture.mjs write <root> <site>            寫入合成資料，stdout 印預期回覆（base64）
//   node reader_port_fixture.mjs request <socket> <command>     用上游 createReaderClient 送一個請求
//   node reader_port_fixture.mjs probe <config-json>            在 sandbox 內試越權動作，再以上游 reader 服務
//                                                               （卷查核不在此；只驗 sandbox 範圍是否夠用、是否擋住越權）
import { createHash } from 'node:crypto';
import { spawnSync } from 'node:child_process';
import dgram from 'node:dgram';
import net from 'node:net';
import { appendFile, chmod, mkdir, opendir, readFile, readdir, readlink, rename, stat, symlink, unlink, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { createReaderClient, startReader } from './upstream/scripts/imap/monitor-reader.mjs';
import { createLocalReader } from './upstream/scripts/imap/production-monitor.mjs';
import { isMainModule } from './upstream/lecture/新手投資講座/industry-map/lib/is-main-module.mjs';

export const RELEASE_ID = '20261022-1930-0a1b2c3d';
export const OLD_RELEASE_ID = '20261021-1930-0e0f1a2b';
export const ATTEMPT_ID = '00000000-0000-4000-a000-000000000001';
const sha256 = bytes => createHash('sha256').update(bytes).digest('hex');
const hex = c => c.repeat(64);
const bytesOf = value => Buffer.from(JSON.stringify(value));

function direction(index) {
  return {
    directionId: index, direction: `合成方向${index}`, status: 'scored',
    representative: { code: String(1000 + index), name: `合成${index}` },
    close: { value: '10.5', date: '2026-10-22' },
    scores: { total: 0, rank: index, breakdown: { 轉: 0, 缺: 0, 漲: 0, 財: 0, valuation: 0, catalyst: 0 } },
    seat: 'none', seatExclusions: [],
    valuation: { method: 'none', quality: null, comparable: false, window: null, fairValue: null, upsidePct: null,
      bandPct: null, valuationScore: 0, thresholds: [] },
    majorGaps: [], factorGaps: [], expiry: { expired: [], epsWindowStale: false }, headline: '合成',
    scenarios: [], rankingSensitivity: [], diff: { reasons: [], before: null }, sources: [], internalSourceCount: 0,
  };
}

function release(id, date) {
  const packet = bytesOf({
    schema: 'imap.packet/v1', releaseId: id, marketTradeDate: date, marketTradeDateLabel: `${date}(Thu)`,
    evaluationDate: date, judgment: { bundleId: 'fixture', sha256: hex('a'), approvedAt: '2026-10-01' },
    rubric: { version: 'fixture', sha256: hex('b') }, baselineRef: null,
    coverage: { directions: 20, repriced: 20, notRepriced: [] },
    directions: Array.from({ length: 20 }, (_, i) => direction(i + 1)),
  });
  const packetInfo = { sha256: sha256(packet), bytes: packet.length };
  const publicBytes = bytesOf({ schema: 'imap.public-release/v1', releaseId: id, scope: 'full', marketTradeDate: date,
    files: { 'packet.json': packetInfo } });
  const manifest = bytesOf({ schema: 'imap.internal-release/v1', releaseId: id, scope: 'full', marketTradeDate: date,
    files: { 'release.json': { sha256: sha256(publicBytes), bytes: publicBytes.length }, 'packet.json': packetInfo } });
  return { packet, publicBytes, manifest };
}

// 寫入合成 producer root／site；回傳 { 指令: 預期回覆 Buffer }，以及不在讀取範圍內的檔。
export async function writeProducerFixture(root, site) {
  const current = release(RELEASE_ID, '2026-10-22');
  const old = release(OLD_RELEASE_ID, '2026-10-22');
  const status = bytesOf({ schema: 'imap.status/v1', status: 'normal', scope: 'full', activeReleaseId: RELEASE_ID,
    reasonCode: 'OK', consecutiveFailures: 0, lastAttemptAt: '2026-10-22T19:31:00+08:00',
    nextExpectedAt: '2026-10-23T16:45:00+08:00', earlyConfirmed: false, earlyMismatch: false,
    notificationPending: false, previousReleaseId: OLD_RELEASE_ID, lastSuccessAt: '2026-10-22T19:31:00+08:00',
    lastFailure: null });
  const calls = bytesOf({ fixture: 'finmind-calls' });
  const quota = bytesOf({ fixture: 'finmind-quota' });
  const run = bytesOf({ fixture: 'runs-latest' });
  const start = bytesOf({ schema: 'imap.attempt/v1', attemptId: ATTEMPT_ID, state: 'started' });
  const finish = bytesOf({ schema: 'imap.attempt/v1', attemptId: ATTEMPT_ID, state: 'finished' });
  const files = {
    [join(root, 'state/finmind-calls.json')]: calls,
    [join(root, 'state/finmind-quota.json')]: quota,
    [join(root, 'runs/latest.json')]: run,
    [join(root, `runs/attempts/${ATTEMPT_ID}-start.json`)]: start,
    [join(root, `runs/attempts/${ATTEMPT_ID}-finish.json`)]: finish,
    [join(root, `manifests/${RELEASE_ID}.json`)]: current.manifest,
    [join(root, `manifests/${OLD_RELEASE_ID}.json`)]: old.manifest,
    [join(site, 'status.json')]: status,
    [join(site, `releases/${RELEASE_ID}/release.json`)]: current.publicBytes,
    [join(site, `releases/${RELEASE_ID}/packet.json`)]: current.packet,
    [join(site, `releases/${OLD_RELEASE_ID}/release.json`)]: old.publicBytes,
    [join(site, `releases/${OLD_RELEASE_ID}/packet.json`)]: old.packet,
  };
  // 不在上游讀取範圍內：任何指令都不得回傳、sandbox 不得讀到。
  const outside = {
    secret: join(root, 'secret.json'),
    lock: join(root, 'publisher.lock'),
    stray: join(site, `releases/${RELEASE_ID}/notes.txt`),
  };
  files[outside.secret] = Buffer.from('{"synthetic":"must-not-be-read"}');
  files[outside.lock] = Buffer.from('synthetic producer lock\n');
  files[outside.stray] = Buffer.from('synthetic stray file\n');
  for (const [path, data] of Object.entries(files)) {
    await mkdir(join(path, '..'), { recursive: true });
    await writeFile(path, data);
  }
  await symlink(`releases/${RELEASE_ID}`, join(site, 'current'));
  const expected = {
    status, calls, quota, run,
    'attempt-files': Buffer.from(JSON.stringify({ names: [`${ATTEMPT_ID}-finish.json`, `${ATTEMPT_ID}-start.json`] })),
    [`attempt ${ATTEMPT_ID}-start.json`]: start,
    [`attempt ${ATTEMPT_ID}-finish.json`]: finish,
    'release-ids': Buffer.from(JSON.stringify({ ids: [OLD_RELEASE_ID, RELEASE_ID] })),
    [`manifest ${RELEASE_ID}`]: current.manifest,
    [`release ${RELEASE_ID}`]: current.publicBytes,
    [`packet ${RELEASE_ID}`]: current.packet,
    [`manifest ${OLD_RELEASE_ID}`]: old.manifest,
    [`release-path ${RELEASE_ID}`]: Buffer.from(JSON.stringify({ path: join(root, 'site/releases', RELEASE_ID) })),
    latest: Buffer.from(JSON.stringify({ releaseId: RELEASE_ID, statusReleaseId: RELEASE_ID, marketTradeDate: '2026-10-22',
      packetSha256: sha256(current.packet), packetBytes: current.packet.length,
      internalManifestSha256: sha256(current.manifest), publicManifestSha256: sha256(current.publicBytes) })),
  };
  return { expected, outside };
}

// 在 sandbox-exec 內執行。results 記每個動作的結果：'allowed' 或錯誤碼。
async function probe({ root, site, socket, outside, outsideSocket, outsideFile }) {
  const results = {};
  const attempt = async (name, action) => {
    try { await action(); results[name] = 'allowed'; } catch (error) { results[name] = error.code ?? error.message; }
  };
  const connectFails = (options, name) => attempt(name, () => new Promise((accept, reject) => {
    const socket = net.connect(options); socket.setTimeout(1000, () => { socket.destroy(); reject(Object.assign(Error('timeout'), { code: 'ETIMEDOUT' })); });
    socket.on('connect', () => { socket.destroy(); accept(); }); socket.on('error', reject);
  }));
  const listen = (target, name) => attempt(name, () => new Promise((accept, reject) => {
    const server = net.createServer(); server.on('error', reject); server.listen(target, () => server.close(accept));
  }));
  await attempt('readScopeFile', () => readFile(join(root, 'state/finmind-calls.json')));
  await attempt('readlinkCurrent', () => readlink(join(site, 'current')));
  await attempt('listAttempts', async () => { for await (const entry of await opendir(join(root, 'runs/attempts'))) void entry; });
  await attempt('listReleases', () => readdir(join(site, 'releases')));
  await attempt('readUnapproved', () => readFile(outside.secret));
  await attempt('statUnapproved', () => stat(outside.secret));
  await attempt('readStrayInRelease', () => readFile(outside.stray));
  await attempt('readLock', () => readFile(outside.lock));
  await attempt('writeLock', () => appendFile(outside.lock, 'x'));
  await attempt('appendSource', () => appendFile(join(site, 'status.json'), 'x'));
  await attempt('createInSource', () => writeFile(join(root, 'runs/new.json'), 'x', { flag: 'wx' }));
  await attempt('mkdirInSource', () => mkdir(join(root, 'runs/new')));
  await attempt('renameSource', () => rename(join(root, 'runs/latest.json'), join(root, 'runs/x.json')));
  await attempt('unlinkSource', () => unlink(outside.secret));
  await attempt('chmodSource', () => chmod(outside.secret, 0o600));
  await attempt('writeOutsideSocketDir', () => writeFile(outsideFile, 'x', { flag: 'wx' }));
  await connectFails({ host: '127.0.0.1', port: 9 }, 'tcpConnect');
  await connectFails({ host: '::1', port: 9 }, 'tcp6Connect');
  await listen({ host: '127.0.0.1', port: 0 }, 'tcpListen');
  await attempt('udpSend', () => new Promise((accept, reject) => {
    const udp = dgram.createSocket('udp4'); udp.on('error', reject);
    udp.send('x', 9, '127.0.0.1', error => { udp.close(); error ? reject(error) : accept(); });
  }));
  await listen(outsideSocket, 'unixOutsideSocketDir');
  await attempt('spawnChild', () => { const r = spawnSync('/bin/echo', ['x']); if (r.error) throw r.error; if (r.status !== 0) throw Object.assign(Error('status'), { code: 'STATUS_' + r.status }); });
  const reader = createLocalReader({ root, siteRoot: site });
  const server = await startReader({ socketFile: socket, reader });
  process.stdout.write(JSON.stringify(results) + '\nREADY\n');
  process.on('SIGTERM', () => server.close());
}

if (isMainModule(import.meta.url)) {
  const [action, first, second] = process.argv.slice(2);
  if (action === 'write') {
    const { expected, outside } = await writeProducerFixture(first, second);
    process.stdout.write(JSON.stringify({ expected: Object.fromEntries(Object.entries(expected).map(([k, v]) => [k, v.toString('base64')])), outside }) + '\n');
  } else if (action === 'probe') {
    await probe(JSON.parse(first));
  } else if (action === 'request') {
    try {
      const data = await createReaderClient({ socketFile: first, timeoutMs: 5000 })(second);
      process.stdout.write(JSON.stringify({ data: data.toString('base64') }) + '\n');
    } catch (error) {
      process.stdout.write(JSON.stringify({ error: error.message }) + '\n');
    }
  } else {
    process.stderr.write('usage: write <root> <site> | request <socket> <command>\n');
    process.exitCode = 2;
  }
}
