#!/bin/sh
# 在 MacBook 執行（HA 照跑）：跳出 macOS 隱藏輸入框，請本人打 podcast 帳號的新密碼兩次，
# 兩次相同才經 ssh 的 stdin 交給 mac-mini 的總入口 set_podcast_password.py，
# 然後只印總入口回的結果行。兩邊都設好後會多印「PD 登入 OK」或「PD 登入 FAIL：<原因>」。
# 結束碼 3 表示兩邊已設好，但 PD 登入驗收失敗，兩邊都保留新密碼。
# 密碼只存在本腳本的變數裡：不進命令列參數、不寫檔、不印出；printf 是 shell 內建指令，不會出現在 ps。
# 用法：sh macbook-set-password.sh [ssh 主機名，預設 mac-mini]
set +x
set -u
set +a
unset p1 p2 2>/dev/null
p1=; p2=
PATH=/usr/bin:/bin
export PATH
HOST=${1:-mac-mini}
ENTRY=/Volumes/JCV-Projects/runtime/jcv-ops/podcast-login/current/set_podcast_password.py

ask() {
  /usr/bin/osascript - "$1" <<'APPLESCRIPT'
on run argv
  set r to display dialog (item 1 of argv) default answer "" with hidden answer with title "podcast 帳號密碼（課程地圖＋持倉看板）" buttons {"取消", "確定"} default button "確定" cancel button "取消"
  set t to text returned of r
  if t contains linefeed or t contains return or t contains tab then error "密碼不可以有換行或 tab" number 2
  return t
end run
APPLESCRIPT
}

p1=$(ask "請輸入 podcast 帳號的新密碼（至少 6 個字，課程地圖和持倉看板共用）") || { echo "已取消，沒有改任何東西"; exit 1; }
p2=$(ask "請再輸入一次同一個密碼") || { p1=; echo "已取消，沒有改任何東西"; exit 1; }
if [ "$p1" != "$p2" ]; then
  p1=; p2=
  echo "兩次輸入不一樣，沒有改任何東西；請重跑"
  exit 1
fi
p2=
if [ -z "$p1" ]; then
  echo "沒有輸入密碼，沒有改任何東西"
  exit 1
fi
printf '%s\n' "$p1" | /usr/bin/ssh -o BatchMode=yes -T "$HOST" "/usr/bin/python3 -I -B $ENTRY"
rc=$?
p1=
exit $rc
