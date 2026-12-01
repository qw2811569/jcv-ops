// Called only by the legacy mkdir helper while it holds the matching .flock.
import { lstatSync, readdirSync, mkdtempSync, writeFileSync, renameSync } from 'node:fs';
import { join, resolve } from 'node:path';

try {
  const path = resolve(process.argv[2]);
  const stat = lstatSync(path);
  if (!stat.isDirectory() || !lstatSync(join(path, 'owner-v34')).isFile()) process.exit(75);
  const entries = readdirSync(path).sort().map(name => {
    const entry = lstatSync(join(path, name));
    return { name, inode: entry.ino, type: entry.isFile() ? 'file' : entry.isDirectory() ? 'directory' : entry.isSymbolicLink() ? 'symlink' : 'other' };
  });
  const recovery = mkdtempSync(path + '.recovery-');
  const now = new Date();
  const receipt = { schema: 'imap.lock-recovery/v1', path, inode: stat.ino, device: stat.dev, entries, recoveredAt: now.toISOString(), dateLabel: now.toISOString().slice(0, 10) + '(' + ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'][now.getUTCDay()] + ')', preservedAt: join(recovery, 'orphan') };
  // Record names and metadata only, never file contents. Preserve the entire
  // orphan after writing the receipt, including any unexpected evidence files.
  writeFileSync(join(recovery, 'receipt.json'), JSON.stringify(receipt, null, 2) + '\n', { flag: 'wx', mode: 0o600, flush: true });
  const current = lstatSync(path);
  if (!current.isDirectory() || current.ino !== stat.ino || current.dev !== stat.dev) process.exit(75);
  renameSync(path, receipt.preservedAt);
} catch { process.exit(75); }
