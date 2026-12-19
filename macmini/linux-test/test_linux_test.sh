#!/bin/bash
# Only exercise the VM command tail. Never start Lima or run real sudo.
set -eu
wrapper="$(dirname "$0")/linux-test"
bash -n "$wrapper"
tail_code=$(awk '/^  cd "\$dst"/ {copy=1} /^. _ "\$APP/ {exit} copy' "$wrapper")
test -n "$tail_code"

for command_rc in 0 42; do
  for trim_rc in 0 1; do
    actual=0
    output=$(
      (
        set +e
        dst=.
        cmd=example
        bash() { echo "command $*"; return "$command_rc"; }
        sudo() { echo "sudo $*" >&2; return "$trim_rc"; }
        eval "$tail_code"
      ) 2>&1
    ) || actual=$?
    expected=$'command -lc example\nsudo -n fstrim /'
    if [ "$trim_rc" -ne 0 ]; then
      expected+=$'\nlinux-test: warning: fstrim / failed'
    fi
    if [ "$actual" -ne "$command_rc" ] || [ "$output" != "$expected" ]; then
      echo "command=$command_rc trim=$trim_rc got exit $actual and: $output" >&2
      exit 1
    fi
  done
done
echo 'linux-test: command and fstrim exit cases PASS'
