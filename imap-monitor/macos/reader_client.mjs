// OPS-53 reader 續段：給 Node 端 requester（下一段的 monitor）用的 client。
// 介面與上游 createReaderClient 相同：command => Promise<Buffer>，錯誤碼 MONITOR_READER_INVALID／
// MONITOR_READER_UNAVAILABLE。Node 取不到 kernel peer UID，所以交由 reader_client.py（連上後先核
// reader 的 peer UID，再收送）完成一次請求。
//
// helper 的信任來源固定：每次請求前都核
// - Python 直譯器與 helper 三檔（reader_client.py、reader_protocol.py、reader_boundary.py）的路徑是
//   實際路徑、一般檔、owner 在信任集合、group／other 不可寫，沿途目錄亦同（root 的 sticky 目錄例外）；
// - 五者的 SHA-256 等於呼叫端給的釘選值（由 bootstrap 驗過的程式樹與 runtime 決定）。
// 延伸 ACL 無法從 Node 判定；由 reader_bootstrap.py 對整棵程式樹與 runtime 的檢查涵蓋。
import { execFile } from 'node:child_process';
import { createHash } from 'node:crypto';
import { lstatSync, readFileSync, realpathSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { validCommand } from './upstream/scripts/imap/monitor-reader.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
export const HELPER_FILES = ['reader_client.py', 'reader_protocol.py', 'reader_boundary.py'];
const MAX_OUTPUT = 17 * 1024 * 1024; // 12 MiB 回應的 base64 加上 JSON 外框

function trustedPath(path, trustedUids) {
  if (realpathSync(path) !== path) return false;
  const parts = path.split('/').filter(Boolean);
  for (let i = 0; i <= parts.length; i++) {
    const info = lstatSync('/' + parts.slice(0, i).join('/'));
    const last = i === parts.length;
    if (info.isSymbolicLink() || !trustedUids.includes(info.uid)) return false;
    if (last ? !info.isFile() : !info.isDirectory()) return false;
    if (info.mode & 0o022 && !(info.isDirectory() && info.mode & 0o1000 && info.uid === 0 && !last)) return false;
  }
  return true;
}

const sha256 = path => createHash('sha256').update(readFileSync(path)).digest('hex');

export function verifyHelper({ python, pythonSha256, helperSha256, trustedUids }) {
  const files = [[python, pythonSha256], ...HELPER_FILES.map(name => [join(HERE, name), helperSha256?.[name]])];
  return files.every(([path, expected]) => typeof expected === 'string' && trustedPath(path, trustedUids) && sha256(path) === expected);
}

export function createVerifiedReaderClient({ socketFile, serverUid, python, pythonSha256, helperSha256, trustedUids, timeoutMs = 20000 }) {
  if (!Number.isSafeInteger(serverUid) || serverUid < 0 || typeof python !== 'string' || !Array.isArray(trustedUids)
    || !trustedUids.length || trustedUids.includes(99)) throw Error('MONITOR_READER_CONFIG_INVALID');
  return command => new Promise((accept, reject) => {
    if (!validCommand(command)) return reject(Error('MONITOR_READER_INVALID'));
    let ok = false;
    try { ok = verifyHelper({ python, pythonSha256, helperSha256, trustedUids }); } catch { ok = false; }
    if (!ok) return reject(Error('MONITOR_READER_UNAVAILABLE'));
    const args = ['-I', '-B', join(HERE, 'reader_client.py'), '--socket', socketFile, '--server-uid', String(serverUid),
      '--timeout', String(timeoutMs / 1000), command];
    execFile(python, args, { env: {}, timeout: timeoutMs + 5000, maxBuffer: MAX_OUTPUT, encoding: 'utf8' }, (error, stdout) => {
      if (error) return reject(Error('MONITOR_READER_UNAVAILABLE'));
      try {
        const reply = JSON.parse(stdout);
        if (Object.keys(reply).join() === 'data' && typeof reply.data === 'string') return accept(Buffer.from(reply.data, 'base64'));
        reject(Error(reply.error === 'MONITOR_READER_INVALID' ? 'MONITOR_READER_INVALID' : 'MONITOR_READER_UNAVAILABLE'));
      } catch { reject(Error('MONITOR_READER_UNAVAILABLE')); }
    });
  });
}
