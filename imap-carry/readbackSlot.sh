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
    --expected-control-sha e284e3d5b8e3955ff841affcea3b42a0399d53f1770038562437063bba5b498a \
    --restore-point /opt/jcv-imap/backups/ops28-20261120T114640+0800-58ad7a1f
