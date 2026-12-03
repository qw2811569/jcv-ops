import { spawn } from 'node:child_process';
import { AsyncLocalStorage } from 'node:async_hooks';
import { mkdir, readFile, readdir } from 'node:fs/promises';
import { join, dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { GateError } from '../lib/core-data.mjs';
export const RUN_LOCK_MAX_WAIT_SECONDS = 3600;
const runScope = new AsyncLocalStorage();
const attemptStart = /^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}-start\.json$/;

async function attemptStarts(directory) {
  try { return (await readdir(directory)).filter(name => attemptStart.test(name)); }
  catch (error) { return error.code === 'ENOENT' ? [] : null; }
}

/** Only the start receipt created under this run lock can authorize an official read. */
export async function activeRunHistoricalReplay(root, tradeDate) {
  const active = runScope.getStore();
  if (!active?.previous || !root || resolve(root) !== active.root) return null;
  const { previous } = active;
  const starts = await attemptStarts(active.directory);
  const added = starts?.filter(name => !previous.has(name)) ?? [];
  if (added.length !== 1) return null;
  const [name] = added;
  try {
    const receipt = JSON.parse(await readFile(join(active.directory, name), 'utf8'));
    if (active.previous === previous && receipt.schema === 'imap.attempt/v1' && receipt.state === 'started'
      && receipt.attemptId + '-start.json' === name
      && (receipt.evaluationDate === null || receipt.evaluationDate === tradeDate)
      && typeof receipt.historicalReplay === 'boolean') return receipt.historicalReplay;
  } catch { /* absent or invalid controller receipt */ }
  return null;
}
/**
 * Kernel flock held by a helper process: it releases on crash, SIGTERM or a
 * closed pipe. The persistent inode must never be unlinked. waitSeconds 0 = nonblock.
 * For former mkdir locks, also acquire that directory atomically inside the
 * helper, closing the check-then-write race with old binaries. Only our own
 * marked directory is removed on EOF. Under the flock, marked v3.4 orphans
 * are receipted and quarantined; unmarked legacy locks remain busy.
 */
export async function withFileLock(path, callback, { busyCode, busyMessage = 'lock held by another process', waitSeconds = 0, legacyDirectory } = {}) {
  if (!(Number.isInteger(waitSeconds) && waitSeconds >= 0 && waitSeconds <= RUN_LOCK_MAX_WAIT_SECONDS)) throw new GateError('IMAP_LOCK_UNAVAILABLE', 'invalid lock wait');
  await mkdir(dirname(path), { recursive: true, mode: 0o700 });
  const mode = waitSeconds > 0 ? ['--wait', String(waitSeconds)] : ['--nonblock'];
  const script = legacyDirectory
    ? `if ! mkdir -m 700 -- "$1"; then
         "$2" "$3" "$1" || exit 75
         mkdir -m 700 -- "$1" || exit 75
       fi
       : >"$1/owner-v34" || { rmdir -- "$1"; exit 75; }
       trap 'rm -f -- "$1/owner-v34"; rmdir -- "$1"' EXIT
       trap 'exit 1' HUP INT TERM
       printf READY; cat >/dev/null`
    : 'printf READY; cat >/dev/null';
  const holder = spawn('flock', [...mode, '--conflict-exit-code', '75', path, '/bin/sh', '-c', script, 'imap-lock', ...(legacyDirectory ? [legacyDirectory, process.execPath, fileURLToPath(new URL('./recover-lock.mjs', import.meta.url))] : [])], { stdio: ['pipe', 'pipe', 'ignore'] });
  let ready = false;
  const closed = new Promise(resolve => holder.once('close', resolve));
  try {
    await new Promise((resolve, reject) => {
      holder.once('error', () => reject(new GateError('IMAP_LOCK_UNAVAILABLE', 'flock unavailable')));
      holder.once('close', () => { if (!ready) reject(new GateError(busyCode, busyMessage)); });
      holder.stdout.once('data', bytes => {
        if (bytes.toString() === 'READY') { ready = true; resolve(); }
        else reject(new GateError('IMAP_LOCK_UNAVAILABLE', 'lock handshake failed'));
      });
    });
    return await callback();
  } finally { holder.stdin.end(); if (!ready) holder.kill(); await closed; }
}
/**
 * S0 run lock. Watchdog, rollback and monitor keep the nonblock default and
 * skip their round when busy; only the scheduled publisher passes waitSeconds.
 */
export async function withRunLock(root, callback, { waitSeconds = 0 } = {}) {
  return withFileLock(join(root, 'state/run.lock'), async () => {
    const directory = join(root, 'runs/attempts');
    const starts = await attemptStarts(directory);
    const context = { root: resolve(root), directory, previous: starts && new Set(starts) };
    try { return await runScope.run(context, callback); }
    finally { context.previous = null; }
  }, { busyCode: 'IMAP_RUN_BUSY', busyMessage: 'another run holds the lock', waitSeconds });
}
