#!/bin/bash
# Install the pre-push guard in the local clones of the public repositories.
# Usage: install-hooks.sh <guard copy> <repository>...
# An existing pre-push hook is kept and runs after the guard. Running this again changes nothing.
set -euo pipefail
unset CDPATH
[ $# -ge 2 ] || { sed -n '2,4p' "$0"; exit 2; }
[ -f "$1" ] || { echo "guard not found: $1" >&2; exit 1; }
guard=$(printf %q "$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"); shift
for repo in "$@"; do
  common=$(git -C "$repo" rev-parse --path-format=absolute --git-common-dir) || exit 1
  if [ -n "$(git -C "$repo" config --get core.hooksPath || true)" ]; then
    echo "SKIP $repo: core.hooksPath is set, add the guard to its own hook" >&2; exit 1
  fi
  mkdir -p "$common/hooks"; hook=$common/hooks/pre-push
  if [ -f "$hook" ] && ! grep -q '^# public-guard hook$' "$hook"; then
    [ ! -e "$hook.before-public-guard" ] || { echo "SKIP $repo: $hook.before-public-guard exists" >&2; exit 1; }
    mv "$hook" "$hook.before-public-guard"
  fi
  cat > "$hook.new" <<HOOK
#!/bin/bash
# public-guard hook
refs=\$(cat)
printf '%s\n' "\$refs" | /usr/bin/python3 -I -B $guard pre-push "\$2" || exit 1
if [ -x "\$0.before-public-guard" ]; then
  if [ -n "\$refs" ]; then printf '%s\n' "\$refs"; fi | "\$0.before-public-guard" "\$@" || exit 1
fi
HOOK
  chmod 755 "$hook.new"; mv "$hook.new" "$hook"; echo "OK $hook"
done
