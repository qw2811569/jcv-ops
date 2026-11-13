#!/bin/bash
set +x
set -euo pipefail
# 在讀取 stdin 或執行 config.sh 前拒絕；舊入口也不能重新登記。
printf '%s\n' 'P3 VM lane disabled' >&2
exit 2
