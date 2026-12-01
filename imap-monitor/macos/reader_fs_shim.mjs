// OPS-53 reader 續段：給上游 production-monitor.mjs 用的 `node:fs/promises` 替身。
// 每個呼叫都轉成一個有界 IPC 操作，交 reader_service.py 以 fd-relative 邊界執行；來源內容只經
// IPC 傳遞，不落盤。上游 reader 只用到 lstat、open（stat／readFile／close）、readlink、readdir、
// opendir；其餘（mkdir、rename、rm）屬 monitor 寫入路徑，一律拒絕。
// broker 的訊息：lstat／open／readlink／list／opendir 帶 path；read／close 帶 open 回的 handle；
// next／closedir 帶 opendir 回的 handle。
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
  // 上游 localBytes 只用 O_RDONLY | O_NOFOLLOW。服務端保留這個已驗的描述符（handle），
  // stat／readFile 都對同一個描述符，close 時釋放（等同上游的 FileHandle）。
  if (flags !== (constants.O_RDONLY | constants.O_NOFOLLOW)) throw refused();
  const { size, handle } = await call('open', { path });
  let closed = false;
  return {
    stat: async () => stats('file', size),
    readFile: async () => { if (closed) throw refused(); return call('read', { handle, size }); },
    close: async () => { if (!closed) { closed = true; await call('close', { handle }); } },
  };
}

export async function readlink(path) {
  return (await call('readlink', { path })).target;
}

// 上游 readdir 先收完整清單才驗（release-ids），維持一次列出。
export async function readdir(path, options) {
  if (!options?.withFileTypes) throw refused();
  return (await call('list', { path })).entries.map(dirent);
}

// 上游 opendir 逐筆驗、第一筆不合格即停止：服務端每次只讀一筆，上游停止迭代時 closedir。
export async function opendir(path) {
  const { handle } = await call('opendir', { path });
  let done = false;
  const finish = async () => { if (!done) { done = true; await call('closedir', { handle }); } };
  return {
    [Symbol.asyncIterator]() {
      return {
        next: async () => {
          if (done) return { done: true, value: undefined };
          const { entry } = await call('next', { handle });
          if (entry === null) { await finish(); return { done: true, value: undefined }; }
          return { done: false, value: dirent(entry) };
        },
        return: async () => { await finish(); return { done: true, value: undefined }; },
      };
    },
  };
}

export async function mkdir() { throw refused(); }
export async function rename() { throw refused(); }
export async function rm() { throw refused(); }
