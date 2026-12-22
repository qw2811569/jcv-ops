# public-guard

公開庫一推上去就等於公開，事後刪掉也留在歷史裡。這支程式在推送前擋兩類內容：

- Google Drive 的檔案或資料夾 ID、連結。
- 本人裁示原文（`owner-rulings.jsonl` 新增的列，或 `owner_words` 這類欄位）。

它逐個 commit 讀檔案原始內容，不是只看最後的差異；檔名、commit 訊息、標籤訊息、分支名稱也查。命中時只印位置和短雜湊，不印內容。讀不到資料時一律不放行。

擋的是不小心推上去，不是防有心人：壓縮檔（zip、docx）裡面不看，`--no-verify` 也擋不住。

| 用在哪 | 指令 |
|---|---|
| 推送前（主要關卡） | `install-hooks.sh <public_guard.py 路徑> <本機 repo>...`，已有的 pre-push 會保留、接著跑 |
| CI（第二道） | `python3 public_guard.py range <base> <head>` |

真的可以公開的值，把完整 SHA-256 寫進該庫根目錄的 `.public-guard-allow`；下載來的第三方網頁用 `path:<glob>`，只放寬 Drive ID，不放寬裁示原文。

Podcast 和自媒體庫的 CI 用的是這支程式的複本，改這裡之後要同步過去。測試：`python3 -B tools/public-guard/test_public_guard.py`。
