// OPS-53 reader 續段：在 sandbox 內執行上游原 reader 邏輯（不碰來源卷、不開網路、不寫檔）。
//
// 上游 createLocalReader 以「邏輯根」與「虛擬 site 根」為路徑執行指令；它對 `node:fs/promises`
// 的每個呼叫，經 reader_fs_hook.mjs 解析到 reader_fs_shim.mjs，再透過 stdin／stdout 的有界
// IPC 交給 reader_service.py 執行。所以讀取順序、每一步的驗證、`latest` 的重讀與最後讀回順序、
// 列舉上限、`release-path` 的回傳值（上游以 root＝邏輯根組路徑）全部由上游原碼決定。
//
// IPC（一行一個 JSON）：
//   worker → 服務：{"type":"ready",...}｜{"type":"op","op":...,"path":...}｜{"type":"done","data"|"error":...}
//   服務 → worker：{"type":"request","command":...,"root":...,"site":...}｜{"type":"result","ok":...}
import { register, createRequire } from 'node:module';
import { createInterface } from 'node:readline';
import { isAbsolute, normalize } from 'node:path';

register('./reader_fs_hook.mjs', import.meta.url);
const { setBroker } = await import('./reader_fs_shim.mjs');
const { createLocalReader } = await import('./upstream/scripts/imap/production-monitor.mjs');
const { validCommand } = await import('./upstream/scripts/imap/monitor-reader.mjs');

const canonical = path => typeof path === 'string' && isAbsolute(path) && !path.includes('\0') && normalize(path) === path && path !== '/' && !path.endsWith('/');

// 上游 packet-validation.mjs 實際會載入的 ajv（ajv 沒有 exports 欄位，CJS 與 ESM 解析相同）。
export function ajvResolution() {
  return createRequire(new URL('./upstream/lecture/新手投資講座/industry-map/lib/packet-validation.mjs', import.meta.url))
    .resolve('ajv/dist/2020.js');
}

// 確認上游拿到的是替身：以本地 broker 跑一次 release-path（上游先 lstat(root)）。
async function shimSelfTest() {
  const seen = [];
  setBroker(async (op, args) => { seen.push([op, args.path]); return { kind: 'dir', size: 0 }; });
  const out = JSON.parse(Buffer.from(await createLocalReader({ root: '/ops53-self-test', siteRoot: '/ops53-self-test-site' })('release-path 20261022-1930-0a1b2c3d')).toString());
  setBroker(null);
  return seen.length === 1 && seen[0][0] === 'lstat' && seen[0][1] === '/ops53-self-test'
    && out.path === '/ops53-self-test/site/releases/20261022-1930-0a1b2c3d';
}

const lines = createInterface({ input: process.stdin, crlfDelay: Infinity })[Symbol.asyncIterator]();
async function receive() {
  const { value, done } = await lines.next();
  if (done) process.exit(0);
  return JSON.parse(value);
}
const send = message => process.stdout.write(JSON.stringify(message) + '\n');

const shim = await shimSelfTest();
send({ type: 'ready', node: process.version, ajv: ajvResolution(), shim });

setBroker(async (op, args) => {
  send({ type: 'op', op, ...args });
  const message = await receive();
  if (message.type !== 'result') process.exit(3);
  if (message.ok !== true) throw Object.assign(Error('MONITOR_SOURCE_REFUSED'), { code: 'EACCES' });
  return op === 'read' ? Buffer.from(message.data, 'base64') : message.value;
});

for (;;) {
  const message = await receive();
  if (message.type !== 'request') process.exit(3);
  let reply;
  try {
    if (!canonical(message.root) || !canonical(message.site)) throw Error('WORKER_REQUEST_INVALID');
    if (!validCommand(message.command)) throw Error('MONITOR_READER_INVALID');
    const data = Buffer.from(await createLocalReader({ root: message.root, siteRoot: message.site })(message.command));
    reply = { type: 'done', data: data.toString('base64') };
  } catch (error) {
    reply = { type: 'done', error: /^[A-Z_]+$/.test(error?.message ?? '') ? error.message : 'READER_UNAVAILABLE' };
  }
  send(reply);
}
