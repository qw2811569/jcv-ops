#!/bin/sh
set -eu

handoff=/home/chenkuichen/.local/share/jcv-imap-candidates-20261116/ops28-handoff
if [ "$#" -eq 0 ]; then
    exec sh "$handoff/readbackFull.sh"
fi
if [ "$#" -ne 1 ]; then
    printf 'Usage: sh readbackSlot.sh [18:30|20:00|22:40]\n' >&2
    exit 2
fi

exec python3 -B /home/chenkuichen/app/jcv-ops/imap-carry/readback-slot-ops28.py \
    "--slot-local=$1" \
    --control-manifest "$handoff/ops32-readback-control.manifest" \
    --expected-control-sha 7ce56f6dc4dbd0f137d863e8e42ec507dc0784cf8191ae67670444576f272062 \
    --restore-point /opt/jcv-imap/backups/ops28-20261120T114640+0800-58ad7a1f
