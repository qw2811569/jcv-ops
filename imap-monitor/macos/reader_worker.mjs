// OPS-53 reader 續段：在 sandbox 內執行上游原 reader 邏輯（不碰來源卷、不開網路、不寫檔）。
//
// reader_service.py 先以 fd-relative 邊界從來源卷讀出該指令會用到的檔、目錄清單與 symlink，
// 在私有工作目錄建一份快照；本 worker 再用上游 createLocalReader 對快照執行同一個指令，
// 回傳上游產生的 bytes。指令白名單、驗證（status、manifest、packet schema、current 指標、
// 列舉上限）與回應內容都由上游原碼決定。
//
// 唯一改寫：`release-path` 的回傳值。上游以 root 組路徑；macOS 讀取根（快照）與 producer
// 邏輯根不同，所以先核上游輸出確實是「快照 root/site/releases/<id>」，再用同一個
// JSON.stringify 換成邏輯根（等同 Linux 上 root 同時是邏輯根與讀取根）。
//
// 協定（stdin／stdout，一行一個 JSON）：
//   啟動後先印 {"ready":true,"node":...,"ajv":...}
//   請求 {"snapshot":<絕對路徑>,"command":<指令>,"logicalRoot":<絕對路徑>}
//   回應 {"data":<base64>} 或 {"error":<代碼>}
import { createInterface } from 'node:readline';
import { createRequire } from 'node:module';
import { isAbsolute, join, normalize } from 'node:path';
import { createLocalReader } from './upstream/scripts/imap/production-monitor.mjs';
import { validCommand } from './upstream/scripts/imap/monitor-reader.mjs';
import { isMainModule } from './upstream/lecture/新手投資講座/industry-map/lib/is-main-module.mjs';

const canonical = path => typeof path === 'string' && isAbsolute(path) && !path.includes('\0') && normalize(path) === path && path !== '/' && !path.endsWith('/');

export async function serveCommand({ snapshot, command, logicalRoot }) {
  if (!canonical(snapshot) || !canonical(logicalRoot)) throw Error('WORKER_REQUEST_INVALID');
  if (!validCommand(command)) throw Error('MONITOR_READER_INVALID');
  const root = join(snapshot, 'root'), siteRoot = join(snapshot, 'site');
  const data = Buffer.from(await createLocalReader({ root, siteRoot })(command));
  if (!command.startsWith('release-path ')) return data;
  const id = command.slice('release-path '.length);
  const parsed = JSON.parse(data.toString('utf8'));
  if (Object.keys(parsed).join() !== 'path' || parsed.path !== join(root, 'site/releases', id)) throw Error('WORKER_RELEASE_PATH');
  return Buffer.from(JSON.stringify({ path: join(logicalRoot, 'site/releases', id) }));
}

// 上游 packet-validation.mjs 實際會載入的 ajv（ajv 沒有 exports 欄位，CJS 與 ESM 解析相同）。
export function ajvResolution() {
  return createRequire(new URL('./upstream/lecture/新手投資講座/industry-map/lib/packet-validation.mjs', import.meta.url))
    .resolve('ajv/dist/2020.js');
}

if (isMainModule(import.meta.url)) {
  process.stdout.write(JSON.stringify({ ready: true, node: process.version, ajv: ajvResolution() }) + '\n');
  const lines = createInterface({ input: process.stdin, crlfDelay: Infinity });
  for await (const line of lines) {
    let reply;
    try {
      const request = JSON.parse(line);
      if (Object.keys(request).sort().join() !== 'command,logicalRoot,snapshot') throw Error('WORKER_REQUEST_INVALID');
      reply = { data: (await serveCommand(request)).toString('base64') };
    } catch (error) {
      reply = { error: /^[A-Z_]+$/.test(error?.message ?? '') ? error.message : 'READER_UNAVAILABLE' };
    }
    process.stdout.write(JSON.stringify(reply) + '\n');
  }
}
