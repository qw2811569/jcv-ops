// OPS-53 reader 續段：只把上游 production-monitor.mjs 的 `node:fs/promises` 解析到 reader_fs_shim.mjs。
// 上游原碼 bytes 不變；它的檔案系統呼叫因此全部經 reader_service.py 的 fd-relative 邊界，
// 並且照上游自己的順序、只在上游前一步驗證通過後才發出。其他模組（含上游的 schema／行事曆
// 載入）照常解析。
const TARGET = new URL('./upstream/scripts/imap/production-monitor.mjs', import.meta.url).href;
const SHIM = new URL('./reader_fs_shim.mjs', import.meta.url).href;

export async function resolve(specifier, context, next) {
  if ((specifier === 'node:fs/promises' || specifier === 'fs/promises') && context.parentURL === TARGET) {
    return { url: SHIM, shortCircuit: true };
  }
  return next(specifier, context);
}
