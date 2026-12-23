# public-guard

公開庫一推上去就等於公開，事後刪掉也留在歷史裡。這支程式在推送前擋三類內容：

- Google Drive 的檔案或資料夾 ID、連結。
- 本人裁示原文（規則見下）。
- 各庫自己的私有字詞（有放對應字詞表才查，見下）。

它逐個 commit 讀檔案原始內容，不是只看最後的差異；檔名、commit 訊息、標籤訊息、分支名稱也查。命中時只印位置和雜湊，不印內容。讀不到資料時一律不放行。

擋的是不小心推上去，不是防有心人：壓縮檔（zip、docx）裡面不看，`--no-verify` 也擋不住。

| 用在哪 | 指令 |
|---|---|
| 推送前（主要關卡） | `install-hooks.sh <public_guard.py 路徑> <本機 repo>...`，已有的 pre-push 會保留、接著跑 |
| CI（第二道） | `python3 public_guard.py range <base> <head>` |

## 什麼算裁示原文

1. 檔名是 `owner-rulings.*`、`rulings-<日期>.*`、`rulings.jsonl`，或放在 `owner-rulings/` 底下的 json、jsonl、yaml、md：每一行都算。
2. 其他檔案看欄位名稱：`owner_words`、`owner_ruling`、`owner_statement`、`owner_verbatim`、`owner_quote`、`user_quote`（大小寫、底線、連字號、空格都算），值裡有中文就算，`（無）` 不算。
   - JSON、JSONL：用解析器讀，欄位底下不管幾層都看；JSON Schema 除外。
   - 文件、YAML、shell、commit 訊息：欄位名稱後面 12 個字內（只有英數時 24 個）有冒號或等號，之後有中文；同一行沒有值時，看下面緊接的那一段（縮排、清單、引用、code fence、here-document 都算）。
   - 程式碼（py、js、ts、swift）：只看直接給這個欄位的字串，或給它的清單、物件裡的字串，要 4 個中文字以上；註解和錯誤訊息不算。

刻意不管的：測試資料夾、沒有中文的裁示、表格、CSV、沒有欄位名稱的引述（例如標題「本人裁示」下面接一段話）、程式碼註解、先存進別的變數再放進欄位、命令列參數（`--owner-words 中文`）、用函式組出來的字串。寧可偶爾誤擋：說明欄位用途的句子也會被擋，換個寫法或加進允許清單。

## 各庫私有字詞

某些公開庫不能出現特定字詞，但其他公開庫可以，所以字詞表按庫名分開：

1. **放哪裡**：`public_guard.py` 所在資料夾底下的 `private-terms/<庫名>.txt`。`pre-push` 取推送網址最後一段、去掉 `.git`；`range` 取 `git remote get-url origin` 的最後一段，沒有 `origin` 就當作沒有字詞表。庫名只允許英數、`.`、`_`、`-`，其他一律當作沒有字詞表。沒有這個檔案時，行為與原本完全相同（CI 就是這種情況）。
2. **格式**：UTF-8，一行一個 Python 正規表示式（不分大小寫）；空行和 `#` 開頭的行略過。例如：
   ```text
   # 僅為格式範例，請勿填入真實字詞
   ZZTERM
   範例字詞
   ```
   檔案存在但讀不到、不是 UTF-8、正規表示式寫錯，或某一行會配到空字串時，一律拒絕推送；訊息只說第幾行，不印那一行內容。請勿使用只會零長度配對的寫法（例如 `\b`、`(?=...)`），這類規則不會觸發命中。
3. **查什麼與例外**：檢查範圍同上（檔案內容原文與跳脫還原後、檔名、commit 訊息、標籤訊息、分支名稱），lock 檔與測試檔也查。命中時只印位置與 SHA-256，不印字詞或該行內容；檔名本身命中時，印出的檔名會把該段換成 `<term>`。既有的「同一個 commit 從別檔搬過來不算」對 `private-term` 只適用同一個檔案（同一檔修改前就有的字不擋，搬到別檔會擋）。`.public-guard-allow` 不適用 `private-term`。
4. **永遠不進任何庫**：`private-terms/` 和裡面的字詞表只留在各自本機安裝位置，永遠不要 commit 或推送到任何版本庫，也不要寫進 README、測試、commit 訊息或 PR。

真的可以公開的值，把完整 SHA-256 寫進該庫根目錄的 `.public-guard-allow`；下載來的第三方網頁用 `path:<glob>`，只放寬 Drive ID，不放寬裁示原文，也不放寬 `private-term`。

其他公開庫的 CI 直接下載本庫某個 commit 的這支程式，並核對 SHA-256，不放複本。改了這裡之後，到各庫的 workflow 更新 commit 和 SHA-256；本機的掛鉤用 `/Volumes/JCV-Projects/tools/public-guard/` 的複本，也要一起換。測試：`python3 -B tools/public-guard/test_public_guard.py`。
