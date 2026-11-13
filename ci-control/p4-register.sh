#!/bin/bash
set +x
set -euo pipefail
# 開發端指紋錨點／部署範本，非現役 guest 檔；直接執行本副本時在讀 stdin 前拒絕。
printf '%s\n' 'P4 VM lane disabled' >&2
exit 2
