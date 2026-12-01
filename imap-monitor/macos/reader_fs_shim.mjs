// OPS-53 reader 續段：給上游 production-monitor.mjs 用的 `node:fs/promises` 替身。
// 每個呼叫都轉成一個有界 IPC 操作，交 reader_service.py 以 fd-relative 邊界執行；來源內容只經
// IPC 傳遞，不落盤。上游 reader 只用到 lstat、open（stat／readFile／close）、readlink、readdir、
// opendir；其餘（mkdir、rename、rm）屬 monitor 寫入路徑，一律拒絕。
import { constants } from 'node:fs';

let broker = null;
export function setBroker(fn) { broker = fn; }

const refused = () => Object.assign(Error('MONITOR_SOURCE_REFUSED'), { code: 'EACCES' });
async function call(op, args) {
  if (typeof broker !== 'function') throw refused();
  return broker(op, args);
}
const stats = (kind, size) => ({ isFile: () => kind === 'file', isDirectory: () => kind === 'dir', isSymbolicLink: () => kind === 'symlink', size });
const dirent = ([name, kind]) => ({ name, isFile: () => kind === 'file', isDirectory: () => kind === 'dir', isSymbolicLink: () => kind === 'symlink' });

export async function lstat(path) {
  const { kind, size } = await call('lstat', { path });
  return stats(kind, size);
}

export async function open(path, flags) {
  // 上游 localBytes 只用 O_RDONLY | O_NOFOLLOW。
  if (flags !== (constants.O_RDONLY | constants.O_NOFOLLOW)) throw refused();
  const { size } = await call('open', { path });
  let closed = false;
  return {
    stat: async () => stats('file', size),
    readFile: async () => { if (closed) throw refused(); return call('read', { path, size }); },
    close: async () => { closed = true; },
  };
}

export async function readlink(path) {
  return (await call('readlink', { path })).target;
}

export async function readdir(path, options) {
  if (!options?.withFileTypes) throw refused();
  return (await call('list', { path })).entries.map(dirent);
}

export async function opendir(path) {
  const { entries } = await call('list', { path });
  return { async *[Symbol.asyncIterator]() { for (const entry of entries) yield dirent(entry); } };
}

export async function mkdir() { throw refused(); }
export async function rename() { throw refused(); }
export async function rm() { throw refused(); }
