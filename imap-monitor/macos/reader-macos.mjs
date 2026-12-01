// OPS-53 reader 續段：在 macOS 啟動上游原 reader（upstream/scripts/imap/monitor-reader.mjs）。
//
// 協定、指令白名單、讀取範圍、回應格式、上限與逾時全部沿用上游原碼，本檔不改也不重寫。
// 只換三件事：
//   1. 路徑：socket 與 producer root／site 由 reader_launch.py 依核准設定傳入，取代 Linux
//      的 /run/jcv-imap-reader/reader.sock、/var/lib/jcv-imap、/srv/jcv-imap/site。
//   2. 卷查核：每個請求前後，都核對 launcher 交下來的掛載根描述符仍有效、仍是同一個
//      (dev, ino)，且掛載點路徑仍指向它、仍是掛載根。不符就拒絕該請求並停止 reader。
//   3. 啟動邊界：只能由 reader_launch.py 在 sandbox-exec 內啟動（卷身分、信任前提、socket
//      目錄與 lock 都在 launcher 驗過）；本檔不接受替代來源。
import { fstatSync, lstatSync } from 'node:fs';
import { dirname, isAbsolute, normalize } from 'node:path';
import { createLocalReader } from './upstream/scripts/imap/production-monitor.mjs';
import { startReader } from './upstream/scripts/imap/monitor-reader.mjs';
import { isMainModule } from './upstream/lecture/新手投資講座/industry-map/lib/is-main-module.mjs';

export const VOLUME_CHANGED = 'MONITOR_READER_VOLUME_CHANGED';

function canonical(path) {
  return typeof path === 'string' && isAbsolute(path) && !path.includes('\0') && normalize(path) === path
    && (path === '/' || !path.endsWith('/'));
}

export function inside(child, parent) {
  return child !== parent && child.startsWith(parent.endsWith('/') ? parent : parent + '/');
}

// 掛載根描述符由 launcher 開啟並核過 VolumeUUID。卷被強制卸載時，macOS 會撤銷該描述符
// （fstat 得 EBADF），即使之後同一路徑再掛上同一或另一個卷也不會恢復。
export function createVolumeGuard({ mountPoint, fd, expected }) {
  if (!canonical(mountPoint) || mountPoint === '/') throw Error('MONITOR_READER_CONFIG_INVALID');
  if (!Number.isSafeInteger(fd) || fd < 3) throw Error('MONITOR_READER_CONFIG_INVALID');
  const dev = BigInt(expected.dev), ino = BigInt(expected.ino);
  return () => {
    try {
      const held = fstatSync(fd, { bigint: true });
      const named = lstatSync(mountPoint, { bigint: true });
      const parent = lstatSync(dirname(mountPoint), { bigint: true });
      if (held.isDirectory() && named.isDirectory() && !named.isSymbolicLink()
        && held.dev === dev && held.ino === ino && named.dev === dev && named.ino === ino && parent.dev !== dev) return;
    } catch { /* 描述符失效、路徑不存在都算卷已變 */ }
    throw Error(VOLUME_CHANGED);
  };
}

// 包住上游 reader 函式：請求前後都過 guard。違規只回報一次，由呼叫端停止服務。
export function createGuardedReader({ reader, guard, onViolation }) {
  let violated = false;
  const check = () => {
    try { guard(); } catch (error) {
      if (!violated) { violated = true; onViolation(error); }
      throw error;
    }
  };
  return async command => {
    if (violated) throw Error(VOLUME_CHANGED);
    check();
    const data = await reader(command);
    check();
    return data;
  };
}

export async function startMacosReader({ socketFile, mountPoint, root, site, fd, expected, onStop = () => {} }) {
  // 上游封存 systemDependencies：/usr/bin/node >=22。
  if (Number(process.versions.node.split('.')[0]) < 22) throw Error('MONITOR_READER_RUNTIME_UNSUPPORTED');
  for (const path of [socketFile, root, site]) if (!canonical(path)) throw Error('MONITOR_READER_CONFIG_INVALID');
  if (!inside(root, mountPoint) || !inside(site, mountPoint) || inside(socketFile, mountPoint)) throw Error('MONITOR_READER_CONFIG_INVALID');
  const guard = createVolumeGuard({ mountPoint, fd, expected });
  guard();
  let server = null, stopping = false;
  const stop = error => {
    if (stopping) return; stopping = true;
    onStop(error);
    if (server) server.close();
  };
  const reader = createGuardedReader({ reader: createLocalReader({ root, siteRoot: site }), guard, onViolation: stop });
  server = await startReader({ socketFile, reader });
  return { close: () => { stopping = true; return server.close(); }, stopped: () => stopping };
}

function parseArgs(argv) {
  const names = new Set(['--socket', '--mount', '--root', '--site', '--mount-fd', '--mount-dev', '--mount-ino']);
  const values = {};
  for (let i = 0; i < argv.length; i += 2) {
    if (!names.has(argv[i]) || Object.hasOwn(values, argv[i]) || i + 1 >= argv.length) throw Error('MONITOR_READER_CONFIG_INVALID');
    values[argv[i]] = argv[i + 1];
  }
  if (Object.keys(values).length !== names.size) throw Error('MONITOR_READER_CONFIG_INVALID');
  for (const key of ['--mount-fd', '--mount-dev', '--mount-ino']) if (!/^\d+$/.test(values[key])) throw Error('MONITOR_READER_CONFIG_INVALID');
  return {
    socketFile: values['--socket'], mountPoint: values['--mount'], root: values['--root'], site: values['--site'],
    fd: Number(values['--mount-fd']), expected: { dev: values['--mount-dev'], ino: values['--mount-ino'] },
  };
}

if (isMainModule(import.meta.url)) {
  // 結束碼：0 正常收到 SIGTERM／SIGINT；1 啟動失敗或執行中卷變動（停止，不重試、不換來源）。
  let options;
  try { options = parseArgs(process.argv.slice(2)); } catch {
    process.stderr.write('MONITOR_READER_CONFIG_INVALID\n'); process.exit(1);
  }
  const onStop = () => { process.stderr.write(VOLUME_CHANGED + '\n'); process.exitCode = 1; };
  startMacosReader({ ...options, onStop }).then(server => {
    process.on('SIGTERM', () => server.close()); process.on('SIGINT', () => server.close());
  }).catch(error => {
    process.stderr.write((error?.message === VOLUME_CHANGED ? VOLUME_CHANGED : 'MONITOR_READER_START_FAILED') + '\n');
    process.exitCode = 1;
  });
}
