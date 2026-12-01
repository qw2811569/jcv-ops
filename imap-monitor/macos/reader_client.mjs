// OPS-53 reader 續段：給 Node 端 requester（下一段的 monitor）用的 client。
// 介面與上游 createReaderClient 相同：command => Promise<Buffer>，錯誤碼 MONITOR_READER_INVALID／
// MONITOR_READER_UNAVAILABLE。Node 取不到 kernel peer UID，所以每次請求都交由 helper（reader_client.py：
// 連上後先核 reader 的 peer UID，再收送）完成。
//
// 與服務端同一條信任鏈：helper 一律經 reader_entry.pl（系統的 /usr/bin/perl）啟動。perl 入口在任何
// Python 載入前，驗 Python 本體、整棵 runtime 前綴（含 symlink 目標、ACL、檔案系統所有權）與 helper
// 三檔的摘要，驗過才 exec。Node 這端在每次請求前先核入口檔本身：實際路徑、每層 owner 在信任集合、
// group／other 不可寫、沒有延伸 ACL（系統 /bin/ls -e），以及 SHA-256 等於呼叫端釘選值。
import { execFile, execFileSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { lstatSync, readFileSync, realpathSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { validCommand } from './upstream/scripts/imap/monitor-reader.mjs';

const HERE = dirname(fileURLToPath(import.meta.url));
const ENTRY = join(HERE, 'reader_entry.pl');
const PERL = '/usr/bin/perl';
export const HELPER_FILES = ['reader_client.py', 'reader_protocol.py', 'reader_boundary.py'];
const MAX_OUTPUT = 17 * 1024 * 1024; // 12 MiB 回應的 base64 加上 JSON 外框

function hasAcl(path) {
  const flags = process.platform === 'darwin' ? '-lden' : '-ldn';
  const out = execFileSync('/bin/ls', [flags, path], { encoding: 'utf8', env: {} });
  return out.split('\n').some(line => /^\s*\d+: /.test(line) || /^[-dlbcps][-rwxsStT]{9}\+/.test(line));
}

function trustedPath(path, trustedUids) {
  if (realpathSync(path) !== path) return false;
  const parts = path.split('/').filter(Boolean);
  for (let i = 0; i <= parts.length; i++) {
    const p = '/' + parts.slice(0, i).join('/');
    const info = lstatSync(p);
    const last = i === parts.length;
    if (info.isSymbolicLink() || !trustedUids.includes(info.uid)) return false;
    if (last ? !info.isFile() : !info.isDirectory()) return false;
    if (info.mode & 0o022 && !(info.isDirectory() && info.mode & 0o1000 && info.uid === 0 && !last)) return false;
    if (hasAcl(p)) return false;
  }
  return true;
}

export function verifyEntry({ entrySha256, trustedUids }) {
  return typeof entrySha256 === 'string' && trustedPath(ENTRY, trustedUids)
    && createHash('sha256').update(readFileSync(ENTRY)).digest('hex') === entrySha256;
}

// helper 三檔的摘要（reader_entry.pl 以同一格式核對）。
export function helperDigest(directory = HERE) {
  const text = HELPER_FILES.map(name => `${name}\0${createHash('sha256').update(readFileSync(join(directory, name))).digest('hex')}\n`).join('');
  return createHash('sha256').update(text).digest('hex');
}

export function createVerifiedReaderClient({ socketFile, serverUid, trustedUids, entrySha256, python, pythonSha256,
  pythonPrefix, pythonPrefixDigest, helperDigest: helper, timeoutMs = 20000 }) {
  if (!Number.isSafeInteger(serverUid) || serverUid < 0 || !Array.isArray(trustedUids) || !trustedUids.length
    || trustedUids.includes(99) || [python, pythonSha256, pythonPrefix, pythonPrefixDigest, helper].some(v => typeof v !== 'string')) {
    throw Error('MONITOR_READER_CONFIG_INVALID');
  }
  const pins = ['client', ...trustedUids.flatMap(uid => ['--trusted-uid', String(uid)]), '--python', python,
    '--python-sha256', pythonSha256, '--python-prefix', pythonPrefix, '--python-prefix-digest', pythonPrefixDigest,
    '--helper-digest', helper, '--'];
  return command => new Promise((accept, reject) => {
    if (!validCommand(command)) return reject(Error('MONITOR_READER_INVALID'));
    let ok = false;
    try { ok = verifyEntry({ entrySha256, trustedUids }); } catch { ok = false; }
    if (!ok) return reject(Error('MONITOR_READER_UNAVAILABLE'));
    const args = [ENTRY, ...pins, '--socket', socketFile, '--server-uid', String(serverUid), '--timeout', String(timeoutMs / 1000), command];
    execFile(PERL, args, { env: {}, timeout: timeoutMs + 15000, maxBuffer: MAX_OUTPUT, encoding: 'utf8' }, (error, stdout) => {
      if (error) return reject(Error('MONITOR_READER_UNAVAILABLE'));
      try {
        const reply = JSON.parse(stdout);
        if (Object.keys(reply).join() === 'data' && typeof reply.data === 'string') return accept(Buffer.from(reply.data, 'base64'));
        reject(Error(reply.error === 'MONITOR_READER_INVALID' ? 'MONITOR_READER_INVALID' : 'MONITOR_READER_UNAVAILABLE'));
      } catch { reject(Error('MONITOR_READER_UNAVAILABLE')); }
    });
  });
}
