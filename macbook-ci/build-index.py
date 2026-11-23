#!/usr/bin/env python3
"""Build INDEX.md for the dev machine's /mnt/data copy from mnt_data.files.tsv.gz and mnt_data.dirs.tsv."""
import gzip, os, re, collections
base = os.path.expanduser("~/jcv-archive/jcv-code-dev")
size, count, newest, exts = collections.Counter(), collections.Counter(), {}, collections.defaultdict(collections.Counter)
for line in gzip.open(f"{base}/mnt_data.files.tsv.gz", "rt", errors="replace"):
    parts = line.rstrip("\n").split("\t")
    if len(parts) != 3: continue
    p, s, d = parts
    top = p.split("/", 1)[0]; s = int(s)
    size[top] += s; count[top] += 1; newest[top] = max(newest.get(top, ""), d)
    e = os.path.splitext(p)[1].lower() or "(無副檔名)"; exts[top][e] += s
notes, gits = {}, {}
for line in open(f"{base}/mnt_data.dirs.tsv", errors="replace"):
    d, g, h = (line.rstrip("\n").split("\t") + ["", ""])[:3]; notes[d] = h; gits[d] = int(g or 0)
def kind(d):
    if re.match(r"^(cold|archive|mac-archives|p\d-archive.*|p3-archive.*|disk-preserve.*|p\d-disk-preserve.*|p1-worktree-archive|jcv-archive|conversation-archives)$", d): return "封存（舊備份）"
    if re.match(r"^(jcv-imap-research|jcv-podcast-valuation-v1|g1\d-.*)$", d): return "研究／證據資料"
    if d == "worktrees": return "工作樹（分支已備份到 GitHub）"
    if re.search(r"(tmp|probe|negative|operator-bounded|independent|candidate|runtime|http-|-r\d+|cards-r\d|ep6\d|friday|bug-ledger|p3-ledger|postrecord)", d): return "暫存／單次驗證輸出"
    return "其他"
order = sorted(size, key=lambda k: -size[k])
gb = lambda b: f"{b/1e9:.2f} GB" if b >= 1e8 else f"{b/1e6:.1f} MB"
out = ["# 開發機 /mnt/data 備份索引", "",
       "來源：jcv-code-dev 的 `/mnt/data`，2026-11-22 清理後的內容（2026-11-23 複製並逐檔核對：檔案數與大小和開發機一致）。備份位置：本資料夾的 `mnt_data/`。",
       "同層還有：`home/`（家目錄的憑證與工具設定）、`app/`（各 repo 未進 git 的檔案與 .tmp）、`local/`（~/.local 的資料）。有用的非 git 資料也放在各 repo 的 GitHub Release `data-archive-20261122`；刪掉的項目列在 `~/jcv-archive/cleanup-20261122-deleted.txt`。",
       "**含憑證**（.ssh、.env、token 等都在），所以 `~/jcv-archive` 必須維持 chmod 700，不可上傳或分享。不含：node_modules、各種快取、gh-runner／ght（CI runner）、lost+found。",
       "完整檔案清單：`mnt_data.files.tsv.gz`（路徑、大小、修改日；`zcat < mnt_data.files.tsv.gz | grep 關鍵字` 可搜尋）。",
       "搬到 Mac mini：整個 `~/jcv-archive` 資料夾複製過去即可，路徑都是相對的。", "",
       f"共 {len(order)} 個資料夾、{sum(count.values()):,} 個檔案、{gb(sum(size.values()))}。", "",
       "## 依類型", ""]
bykind = collections.defaultdict(list)
for d in order: bykind[kind(d)].append(d)
for k, ds in bykind.items(): out.append(f"- **{k}**：{len(ds)} 個，{gb(sum(size[d] for d in ds))}")
out += ["", "## 每個資料夾", "", "| 資料夾 | 類型 | 大小 | 檔案數 | 最後修改 | 主要檔案類型 | 說明 |", "|---|---|---|---|---|---|---|"]
for d in order:
    top3 = ", ".join(e for e, _ in exts[d].most_common(3))
    note = (notes.get(d) or "").replace("|", "\\|").lstrip("# ")
    if gits.get(d): note = (note + f"（含 {gits[d]} 個 git repo）").strip()
    out.append(f"| `{d}` | {kind(d)} | {gb(size[d])} | {count[d]:,} | {newest[d]} | {top3} | {note} |")
open(f"{base}/INDEX.md", "w").write("\n".join(out) + "\n")
print("\n".join(out[:20]))
