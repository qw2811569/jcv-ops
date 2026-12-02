"""OPS-54 ↔ P4 publish 交接：全域鎖的「先驗持鎖＋同一開檔實體」驗證（契約 v1 參考實作）。

信任邊界：合作的同一 UID。flock 不能認證身分；同 UID 的程式若刻意偽造（自己開檔、上鎖、
lseek 到記錄值）就能通過——那等同它自己持有全域鎖，互斥仍成立，但不在本機制的防範範圍。
本機制要擋的是：沒有經過 Ops 而直接執行 adapter publish、拿未上鎖的 fd、或在別人持鎖時誤收。

Ops（持鎖方）：
  1. open(LOCK_PATH, O_RDWR) → flock(LOCK_EX|LOCK_NB)（取不到＝忙碌，不排隊）。
  2. stamp(fd)：產生隨機 marker N（1..2**40），ftruncate＋pwrite 寫入「N\\n」，再 lseek(fd, N)。
     繼承的 fd 與父程序共用同一個開檔實體（open file description），因此共用這個 offset。
  3. 用 pass_fds 把 fd 傳給 adapter，request 帶 "lock_fd": fd。持鎖直到 adapter（含其子程序）結束、
     commit／失敗收尾完成；最後 clear(fd)（ftruncate 0）再解鎖。

Adapter（驗證方，publish 在任何切版前）：verify_inherited_lock(lock_fd, LOCK_PATH)。全程不阻塞、
不對任何 fd 呼叫 flock（不取得原本沒持有的鎖、不解父鎖）、不讀寫 lock_fd（不移動共用 offset）：
  a. lock_fd 是 ≥3 的整數、開著、指向一般檔，且 (st_dev, st_ino) == os.stat(LOCK_PATH)。
  b. 同一開檔實體＋持鎖：另開 LOCK_PATH（唯讀）讀出 marker N，N 必須 > 0，且
     lseek(lock_fd, 0, SEEK_CUR) == N（SEEK_CUR 0 只查不動）。
     為何能證明持鎖：Ops 的不變式是「先 flock 成功才 stamp、先 clear 才解鎖」，所以 N>0 只在 Ops
     持鎖期間存在；而 offset == N 只會出現在 Ops stamp 的那個開檔實體上（自己新開的 fd offset 是 0）。
     flock 屬於開檔實體，只要有任何繼承的 fd 還開著，鎖就還在。
  任一不符回錯誤代碼，不發布。直接執行（沒有繼承 fd）、同 inode 但未持鎖（marker 已清）、
  別人持鎖時拿自己開的 fd（offset 對不上）都會被拒。

下一層：外層 adapter 驗證通過後，若還要呼叫「仍會用到鎖」的子程序，必須用 subprocess 的
pass_fds=(lock_fd,) 顯式傳遞同一個 fd，request 原封不動帶 lock_fd；不需要的受信內部子程序就不傳
（Python 預設 close_fds=True，不會意外繼承）。不得用 close_fds=False、不得掃描 fd、不得以
「flock 取得成功」當放行條件。
"""
import os
import secrets
import stat

MAX_MARKER = 2 ** 40


def stamp(fd):
    """Ops 端：持鎖後寫入隨機 marker 並把 fd offset 移到 marker。回傳 marker。"""
    marker = secrets.randbelow(MAX_MARKER) + 1
    os.ftruncate(fd, 0)
    os.pwrite(fd, b'%d\n' % marker, 0)
    os.lseek(fd, marker, os.SEEK_SET)
    return marker


def clear(fd):
    """Ops 端：解鎖前清掉 marker（之後的舊 marker 不可再用）。"""
    os.ftruncate(fd, 0)
    os.lseek(fd, 0, os.SEEK_SET)


def verify_inherited_lock(lock_fd, lock_path):
    """回傳 None 表示通過；否則回固定錯誤代碼。不阻塞、不呼叫 flock、不讀寫 lock_fd。"""
    if not isinstance(lock_fd, int) or isinstance(lock_fd, bool) or lock_fd < 3:
        return 'not_via_ops_lock'
    try:
        inherited = os.fstat(lock_fd)
        expected = os.stat(lock_path)
    except OSError:
        return 'not_via_ops_lock'
    if (not stat.S_ISREG(inherited.st_mode)
            or (inherited.st_dev, inherited.st_ino) != (expected.st_dev, expected.st_ino)):
        return 'not_via_ops_lock'
    try:
        probe = os.open(lock_path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    except OSError:
        return 'not_via_ops_lock'
    try:
        info = os.fstat(probe)
        if (info.st_dev, info.st_ino) != (expected.st_dev, expected.st_ino):
            return 'not_via_ops_lock'
        raw = os.pread(probe, 32, 0)
    finally:
        os.close(probe)
    try:
        marker = int(raw.strip() or b'0')
    except ValueError:
        return 'not_via_ops_lock'
    if marker <= 0:
        return 'lock_not_held'
    try:
        offset = os.lseek(lock_fd, 0, os.SEEK_CUR)
    except OSError:
        return 'not_via_ops_lock'
    if offset != marker:
        return 'not_same_open_file'
    return None
