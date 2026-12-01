import { isMainModule } from '../../lecture/新手投資講座/industry-map/lib/is-main-module.mjs';
// Fixed-command readonly broker. Separate root service avoids granting any new
// ACL on publisher files. This process never starts a monitor or sender.
import net from 'node:net';
import { chmod, lstat } from 'node:fs/promises';
import { createLocalReader } from './production-monitor.mjs';
export const READER_SOCKET = '/run/jcv-imap-reader/reader.sock';
const MAX_REPLY = 12 * 1024 * 1024;
export function validCommand(command) {
  return typeof command === 'string' && /^(?:latest|status|calls|quota|run|attempt-files|release-ids|attempt [a-f0-9-]{36}-(?:start|finish|busy)\.json|(?:manifest|release|packet|release-path) \d{8}-\d{4}-[a-f0-9]{8})$/.test(command);
}
export function createReaderClient({ socketFile = READER_SOCKET, timeoutMs = 20000 } = {}) {
  return command => new Promise((accept, reject) => {
    if (!validCommand(command)) return reject(Error('MONITOR_READER_INVALID'));
    const socket = net.createConnection(socketFile); let bytes = Buffer.alloc(0), done = false;
    const finish = (error, value) => { if (done) return; done = true; socket.destroy(); error ? reject(Error('MONITOR_READER_UNAVAILABLE')) : accept(value); };
    socket.setTimeout(timeoutMs, () => finish(true)); socket.on('error', () => finish(true)); socket.on('end', () => finish(true));
    socket.on('connect', () => socket.end(JSON.stringify({ command }) + '\n'));
    socket.on('data', chunk => {
      bytes = Buffer.concat([bytes, chunk]); if (bytes.length > MAX_REPLY) return finish(true);
      if (!bytes.includes(10)) return;
      try { const reply = JSON.parse(bytes.toString('utf8')); if (Object.keys(reply).join() !== 'data' || typeof reply.data !== 'string') return finish(true); finish(false, Buffer.from(reply.data, 'base64')); } catch { finish(true); }
    });
  });
}
export async function startReader({ socketFile = READER_SOCKET, reader = createLocalReader({ siteRoot: '/srv/jcv-imap/site' }) } = {}) {
  try { await lstat(socketFile); throw Error('READER_SOCKET_EXISTS'); } catch (error) { if (error.code !== 'ENOENT') throw error; }
  const clients = new Set(); let ready = false, activeReads = 0;
  const server = net.createServer({ allowHalfOpen: true }, socket => {
    if (!ready || clients.size >= 16 || activeReads >= 16) { socket.destroy(); return; }
    clients.add(socket); socket.on('close', () => clients.delete(socket)); socket.on('error', () => {}); socket.setTimeout(20000, () => socket.destroy());
    let input = '', used = false;
    socket.on('data', async chunk => {
      input += chunk.toString('utf8'); if (Buffer.byteLength(input) > 256) { socket.destroy(); return; }
      if (!input.includes('\n') || used) return; used = true;
      try {
        const request = JSON.parse(input); if (Object.keys(request).join() !== 'command' || !validCommand(request.command)) throw Error();
        if (activeReads >= 16) throw Error();
        activeReads++;
        let data;
        try { data = await reader(request.command); } finally { activeReads--; }
        const bytes = Buffer.from(data); const output = JSON.stringify({ data: bytes.toString('base64') }) + '\n';
        if (Buffer.byteLength(output) > MAX_REPLY) throw Error(); socket.end(output);
      } catch { socket.end('{"error":"READER_UNAVAILABLE"}\n'); }
    });
  });
  await new Promise((accept, reject) => { server.once('error', reject); server.listen(socketFile, async () => { try { await chmod(socketFile, 0o660); ready = true; accept(); } catch (error) { server.close(); reject(error); } }); });
  return { close: () => new Promise(accept => { for (const socket of clients) socket.destroy(); server.close(accept); }) };
}
if (isMainModule(import.meta.url)) {
  startReader().then(server => { process.on('SIGTERM', () => server.close()); process.on('SIGINT', () => server.close()); }).catch(() => { process.stderr.write('MONITOR_READER_START_FAILED\n'); process.exitCode = 1; });
}
