import { realpathSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

/** Compare physical paths so a release's current symlink remains a CLI entry. */
export function isMainModule(importMetaUrl) {
  if (!process.argv[1]) return false;
  try {
    return realpathSync(process.argv[1]) === realpathSync(fileURLToPath(importMetaUrl));
  } catch {
    return false;
  }
}
