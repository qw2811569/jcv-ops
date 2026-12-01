// OPS-53 reader 續段：給 Node 端 requester（下一段的 monitor）用的 client。
// 介面與上游 createReaderClient 相同：command => Promise<Buffer>，錯誤碼 MONITOR_READER_INVALID／
// MONITOR_READER_UNAVAILABLE。Node 取不到 kernel peer UID，所以交由 reader_client.py
// （連上後先核 reader 的 peer UID，再收送）完成一次請求。
import { execFile } from 'node:child_process';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { validCommand } from './upstream/scripts/imap/monitor-reader.mjs';

const CLIENT = join(dirname(fileURLToPath(import.meta.url)), 'reader_client.py');
const MAX_OUTPUT = 17 * 1024 * 1024; // 12 MiB 回應的 base64 加上 JSON 外框

export function createVerifiedReaderClient({ socketFile, serverUid, python, timeoutMs = 20000 }) {
  if (!Number.isSafeInteger(serverUid) || serverUid < 0 || typeof python !== 'string') throw Error('MONITOR_READER_CONFIG_INVALID');
  return command => new Promise((accept, reject) => {
    if (!validCommand(command)) return reject(Error('MONITOR_READER_INVALID'));
    const args = ['-I', '-B', CLIENT, '--socket', socketFile, '--server-uid', String(serverUid), '--timeout', String(timeoutMs / 1000), command];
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
