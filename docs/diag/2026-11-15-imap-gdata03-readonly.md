# OPS-14 正式機唯讀抄錄執行收據（2026-11-15）

本檔只保存執行指令、時間、讀取路徑、SHA 與本機暫存位置；正式機抄錄內容不進 Git。
工作目錄：`/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-14-g-data-03-p4`；分支 `task/14-g-data-03-p4`。以下五次由本人或 t2d 依授權在外層執行，worker 核對本機回傳檔。

## 實際執行時間與輸出位置

| 階段 | SSH 起始（UTC） | SSH 結束（UTC） | 本機輸出目錄 | SHA256SUMS 的 SHA-256 |
|---|---|---|---|---|
| structure | 2026-11-15T09:24:57.270504+00:00 | 2026-11-15T09:24:57.708700+00:00 | `/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-14-g-data-03-p4/.tmp/ops14/native/20261115T092457Z-bb5ca6f8` | `4fbca41d15f671ec3bd545aca31d5be12f0df830102aafb36588c6841492a4f7` |
| structure-attempts | 2026-11-15T09:48:15.635725+00:00 | 2026-11-15T09:48:16.546741+00:00 | `/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-14-g-data-03-p4/.tmp/ops14/native/20261115T094815Z-d6069ba3` | `fed8e0c54508fbd5b10dcfbd69d5060533ce23aa5033e4e77b830b566291f863` |
| extract | 2026-11-15T14:09:16.753222+00:00 | 2026-11-15T14:09:18.007860+00:00 | `/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-14-g-data-03-p4/.tmp/ops14/native/20261115T140916Z-cdfa1810` | `1e77d6c65317473907dbff186e2e9a20d21a2d5289237449401d178ee838b39d` |
| catalog-third | 2026-11-15T14:42:04.953550+00:00 | 2026-11-15T14:42:18.465417+00:00 | `/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-14-g-data-03-p4/.tmp/ops14/native/20261115T144204Z-61430605` | `8901a5909fa10d2a25f9b76e87b1be33ccb0fd3e3d9ee939cc7ecfcb4733a2a0` |
| copy-third | 2026-11-15T17:19:13.618202+00:00 | 2026-11-15T17:23:25.690165+00:00 | `/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-14-g-data-03-p4/.tmp/ops14/native/20261115T171913Z-093222bb` | `11f3d34c9052eb507253d433ee5245ca71049f2d66da2e4edf289996e7234c37` |

五次 transport.json 均記錄 localSharedContextCheckExit=0、sshExitCode=0；worker 自身先前 check 因沙箱 lock 唯讀失敗，不能替代上述外層收據。

## 開發機實際完整指令

各指令 cwd 均為前述工作目錄。

```bash
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-14-g-data-03-p4/.tmp/ops14/ops14-read-native.py --stage structure --ip 34.80.207.76
```

```bash
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-14-g-data-03-p4/.tmp/ops14/ops14-read-native.py --stage structure-attempts --ip 34.80.207.76
```

```bash
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-14-g-data-03-p4/.tmp/ops14/ops14-read-native.py --stage extract --ip 34.80.207.76
```

```bash
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-14-g-data-03-p4/.tmp/ops14/ops14-read-native.py --stage catalog-third --ip 34.80.207.76
```

```bash
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-14-g-data-03-p4/.tmp/ops14/ops14-read-native.py --stage copy-third --ip 34.80.207.76
```

每次 wrapper 先在開發機執行以下 check，核 metadata 的開發機身分並拒絕 SSH 自己：

```bash
python3 -B /home/chenkuichen/.config/jcv-development/shared-context.py check
```

## 實際 SSH argv 與正式端完整命令

下列命令由對應 transport.json 的 argv 重建；stdin 使用各輪收據中原封保留、已列 SHA 的 probe.py。正式端五輪命令均為 sudo Python stdin：

```bash
ssh -F /dev/null -i /home/chenkuichen/.ssh/google_compute_engine -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o HostKeyAlias=compute.6713727124463636319 -o UserKnownHostsFile=/home/chenkuichen/.ssh/google_compute_known_hosts -o GlobalKnownHostsFile=/dev/null -o ConnectTimeout=15 -o ClearAllForwardings=yes chenkuichen@34.80.207.76 'sudo -n /usr/bin/python3 -I -' < /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-14-g-data-03-p4/.tmp/ops14/native/20261115T092457Z-bb5ca6f8/probe.py
```

```bash
ssh -F /dev/null -i /home/chenkuichen/.ssh/google_compute_engine -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o HostKeyAlias=compute.6713727124463636319 -o UserKnownHostsFile=/home/chenkuichen/.ssh/google_compute_known_hosts -o GlobalKnownHostsFile=/dev/null -o ConnectTimeout=15 -o ClearAllForwardings=yes chenkuichen@34.80.207.76 'sudo -n /usr/bin/python3 -I -' < /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-14-g-data-03-p4/.tmp/ops14/native/20261115T094815Z-d6069ba3/probe.py
```

```bash
ssh -F /dev/null -i /home/chenkuichen/.ssh/google_compute_engine -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o HostKeyAlias=compute.6713727124463636319 -o UserKnownHostsFile=/home/chenkuichen/.ssh/google_compute_known_hosts -o GlobalKnownHostsFile=/dev/null -o ConnectTimeout=15 -o ClearAllForwardings=yes chenkuichen@34.80.207.76 'sudo -n /usr/bin/python3 -I -' < /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-14-g-data-03-p4/.tmp/ops14/native/20261115T140916Z-cdfa1810/probe.py
```

```bash
ssh -F /dev/null -i /home/chenkuichen/.ssh/google_compute_engine -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o HostKeyAlias=compute.6713727124463636319 -o UserKnownHostsFile=/home/chenkuichen/.ssh/google_compute_known_hosts -o GlobalKnownHostsFile=/dev/null -o ConnectTimeout=15 -o ClearAllForwardings=yes chenkuichen@34.80.207.76 'sudo -n /usr/bin/python3 -I -' < /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-14-g-data-03-p4/.tmp/ops14/native/20261115T144204Z-61430605/probe.py
```

```bash
ssh -F /dev/null -i /home/chenkuichen/.ssh/google_compute_engine -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o HostKeyAlias=compute.6713727124463636319 -o UserKnownHostsFile=/home/chenkuichen/.ssh/google_compute_known_hosts -o GlobalKnownHostsFile=/dev/null -o ConnectTimeout=15 -o ClearAllForwardings=yes chenkuichen@34.80.207.76 'sudo -n /usr/bin/python3 -I -' < /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-14-g-data-03-p4/.tmp/ops14/native/20261115T171913Z-093222bb/probe.py
```

正式機只有 extraction 輪呼叫一個子命令，完整 argv 為：

```bash
journalctl -u jcv-imap.service --since 2026-10-30 --no-pager -o short-iso _PID=1 _COMM=systemd
```

## 正式機實際讀取路徑

- 五輪均讀 GCE metadata 的 instance/name、project/project-id、instance/id，只核身分。
- structure：列 /var/lib/jcv-imap/runs/ 直接子項名稱、大小、mtime、類型；讀 /var/lib/jcv-imap/runs/latest.json 鍵名。檔名選擇器沒有命中其他 JSON，因此未讀其他直接子項 JSON。
- structure-attempts：列 /var/lib/jcv-imap/runs/attempts/ 已存在樹的 metadata；只讀 11/14 mtime 選中的兩份檔案鍵名：
  - /var/lib/jcv-imap/runs/attempts/1f75df27-9146-4257-886a-08ac02bfba57-start.json
  - /var/lib/jcv-imap/runs/attempts/1f75df27-9146-4257-886a-08ac02bfba57-finish.json
- extract：讀 /var/lib/jcv-imap/runs/latest.json，以及已觀察白名單內的 finish／必要 start。實際逐檔路徑及原檔 SHA 完整保存在該輪 source-sha256.json；沒有另讀其他應用資料根目錄。
- catalog-third：讀指定 input-manifest、兩次 attempt 四檔、指定 baseline inputs 與 calculation inputs metadata；讀 official-admissions／indices 的 URL 與參照 metadata，僅對相關官方 raw 做壓縮檔 SHA。完整回傳路徑與 SHA 在該輪 catalog.json，由該輪 SHA256SUMS 綁定。
- copy-third：只讀 third-whitelist.json 固定的路徑；指定 input-manifest、四份 attempt、指定 baseline inputs、五份 official-admissions、511 份 indices 與135份 raw。實際逐檔來源路徑與 SHA 在該輪 whitelist.json／copy-manifest.json，由該輪 SHA256SUMS 綁定；沒有另讀其他 calculation 內容。
- journalctl 由系統選取現存 /run/log/journal/ 或 /var/log/journal/，加可信 _PID=1、_COMM=systemd，正式端先篩結束行再回傳。沒有把程式輸出帶回。

正式端程式沒有檔案寫入、chmod、restart、unit 觸發或主流程重跑，不讀 /etc/jcv-imap.env，不呼叫 FinMind API。Python 匯入前關閉 bytecode 寫入。SSH／sudo 的系統紀錄、OS 或讀取造成的 atime 等正常副作用未宣稱為零。
開發機採集寫入為環境 check 的既有 lock、本任務 .tmp 收據、報告與本文件；native/ 與各輪輸出目錄 0700，其內檔案及 .tmp P4 報告 0600。交件另保留下面明列的 proof v1 副本，不再宣稱寫入只在 .tmp。

## 每份輸出 SHA-256

各列檔名均相對該輪輸出目錄；SHA256SUMS 本身的 SHA 已列於前表。

| 階段 | 檔案 | SHA-256 |
|---|---|---|
| structure | operator.py | `83690e32498701251665f0e1a0e7fb698a438fa24f27bed7b3d382c744a49c8c` |
| structure | probe.py | `97fe911f290d02c4437fd03b7b88cd6213018e0d8ea2d96773ce2ac1b1ca0b96` |
| structure | stdout.json | `b2c653e86b6e6767d428fc0aba657fb28a46b5e37488cd14ba7c527f17da6934` |
| structure | transport.json | `cfb167d0c03cdfcc503a2eb5f82a1da91f8ccf0df54e94f708ca203677ca42c1` |
| structure-attempts | operator.py | `1136c0e7ae4a9a17127063142abbd620b92a22993e5f0524c2b37244f6ab4698` |
| structure-attempts | probe.py | `fea171d0c47ee34adf4658e21dc2e51297b3559a9e87e8f3c360a78963da8104` |
| structure-attempts | stdout.json | `ef49501bb813aa83eed970a46d4ae174a1ce2188c2daff3e83dd3f6a9113a3a2` |
| structure-attempts | transport.json | `ca1a895a1551d0a078642056d5956a8941e54e5e1498e1bc5f8823483aff3cca` |
| extract | gdata03-details.json | `7f0a7b621d1647116ba2e1295d39aa45d4a9873766238ecbaa0e5064eee98363` |
| extract | journal-endings.json | `7b963a1ebc7c04fed16a965cdb1f78d8eb1182ff350634f869627376b748486d` |
| extract | latest.json | `d1c2401fc5d98c547e0b0d134c8a6894c88c8e62f48a3bd2774d8d80ac34a7b2` |
| extract | operator.py | `509425198af2410ef050dc13d3308abf24a64f6fc18cd4842db1ad311dadefeb` |
| extract | probe.py | `e81328904fcfaa8500289df71b0f79aff8357f4e36fa57e109574a3f6c9f50fd` |
| extract | run-list.json | `5050db12a54fdaf78d269d119697d7b372689072cc9ff0b3dda09f49aa0d9ee4` |
| extract | scan-support.py | `e9e78f7e5fea887c38fd01ae1cc7d002d65cb54336b56511259c7d0ff8645721` |
| extract | source-sha256.json | `e991cc1aa03d5ef6bc925a9824168115b121d8fdf6d3e5ce85c77baa725b45ef` |
| extract | stdout.json | `1868e04cdca638b938c7ec7d4e188287ba4f1528ef7bdd36d1a26e2898f4d6c2` |
| extract | transport.json | `38ccfe295567676a27d34fead4ac3f2afe77ab55905b06561460ae4917c35bad` |
| catalog-third | catalog.json | `d759e33f084877649bca7e74c1ccf32bd6ea57834d57d466ee96074c387503e6` |
| catalog-third | operator.py | `396dc1893f4371be2deb8de3dd3e11ac07f5783a9f3a3328f46c5abe3509f37b` |
| catalog-third | probe.py | `3b67d0985f021915fd8c54a87113c59ce7af5283ac6cef05872fcf829edb4a2c` |
| catalog-third | scan-support.py | `7d6d70a9f7db539f15d0b7c85e806c9155e17ce4d8e28c75a04b2bddd14c7117` |
| catalog-third | stdout.json | `d759e33f084877649bca7e74c1ccf32bd6ea57834d57d466ee96074c387503e6` |
| catalog-third | transport.json | `4ee1d95cac6bba60b5128d6ab8370a081373028851234d6856a5e15e22881d2e` |
| copy-third | copy-manifest.json | `7a167a739c989ceb7332a9b3ac0e0a77ea42e6a227ee91acfdeaca3b29a8ac55` |
| copy-third | operator.py | `091267ac60301fd24b544455a960dc03c1646b6fe71ce92301f0a8c76775804b` |
| copy-third | probe.py | `9fe80b5b87e81c336d6c5b7c8594c7a1f1d820692fb156f9e0fe3f5061cbb2fc` |
| copy-third | scan-support.py | `4b713843f56084c1ca0e00e8ca2e2c97b77f345515b431882a78492b546e6618` |
| copy-third | stdout.json | `77b13af6b2abaf068681782d12efa85d0187504d5aa68653238a022312c7397f` |
| copy-third | transport.json | `276cd3b8c172f8ee13ab593117106645d0c49caa8ce0c17ec7ff9cd6b518ad67` |
| copy-third | whitelist.json | `34089319ac9e76853e8db32c4bf2f222765e703433f5d5fcbf539537359e53e5` |

copy-third 的 files/ 原件逐檔 SHA 不另複製為長表；完整清單在該輪 SHA256SUMS（SHA 已列首表），copy-manifest.json 另對照正式來源路徑與 SHA。上述兩個檔案的 SHA 均已列出，可逐檔對帳，Git 不保存原件內容。

copy-third 為 656 copied／1 omitted；唯一省略來源 `/var/lib/jcv-imap/calculations/20261030-2000-df56be70/inputs.json`，66,532,204 bytes，超過單檔 50,000,000 bytes，只保留 SHA-256 `4a1b086994ddcccdf92285bae2b7f1a871ab98842dc5f4cbd26e38854ab8b2b8`。兩次失敗的精確來源選取與歷史 active calculation 均未證明。

## proof v1 副本位置、權限與 SHA

既有 artifact `g-data-03-p4-proof-8965` 的 v1 目錄：`/home/chenkuichen/.local/share/shepherdr/artifacts/files/g-data-03-p4-proof-8965/v1`。依 t2d 第一輪裁示，只收緊此版本權限，不重新發布、不改內容；v1 保留第一輪交付時的驗證快照，其原收據 SHA 對應 commit d8b2281。

外層於 2026-11-15T18:05:01.376009+00:00 完成 chmod 後讀回：v1 目錄 0700、其內全部七份檔案 0600，內容 SHA 不變。權限收據：`/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-14-g-data-03-p4/.tmp/ops14/proof-v1-permissions.json`；SHA-256：`d8139bec92b683584ecbfff6273ba24a862b026f44f85283a83beccc717b809d`。

修正完整指令（cwd 為本任務工作樹，只修改既有 v1 權限並在 .tmp 留收據）：

```bash
python3 -B /home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-14-g-data-03-p4/.tmp/ops14/fix-proof-v1-permissions.py
```

| proof v1 副本 | SHA-256 | 權限要求 |
|---|---|---|
| /home/chenkuichen/.local/share/shepherdr/artifacts/files/g-data-03-p4-proof-8965/v1/gdata03-for-p4.md | `4ce92348d7d3bbe3fd54c18c7ec06553250f85e891d3192307a0b748bdbc2ade` | 0600，所在 v1 目錄 0700 |
| /home/chenkuichen/.local/share/shepherdr/artifacts/files/g-data-03-p4-proof-8965/v1/third-source-map.csv | `30fb925796d377b3dcb63d222f15f476d20374d6b2d1bd96d68027b4fc91b0d1` | 0600，所在 v1 目錄 0700 |

## 本機交付物與檢查位置

- P4 報告：`/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-14-g-data-03-p4/.tmp/ops14/gdata03-for-p4.md`；SHA-256：`4ce92348d7d3bbe3fd54c18c7ec06553250f85e891d3192307a0b748bdbc2ade`。
- 可能讀取路徑清單：`/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-14-g-data-03-p4/.tmp/ops14/extract-read-paths.txt`；SHA-256：`2bd37139f8469f94595cb4187a409cbc22e85bf7f71b8f4ea0fa6bdd489c95dd`；實際讀取路徑以前述 source-sha256.json 為準。
- 第三段實際白名單路徑：`/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-14-g-data-03-p4/.tmp/ops14/native/20261115T171913Z-093222bb/whitelist.json`；SHA-256：`34089319ac9e76853e8db32c4bf2f222765e703433f5d5fcbf539537359e53e5`。
- 第三段來源對照檔：`/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-14-g-data-03-p4/.tmp/ops14/third-source-map.csv`；SHA-256：`30fb925796d377b3dcb63d222f15f476d20374d6b2d1bd96d68027b4fc91b0d1`；內容留 .tmp，不進本收據。
- 第三段下載原件再次掃描記錄：`/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-14-g-data-03-p4/.tmp/ops14/third-content-verification.json`；SHA-256：`8fa0ebda232afd1917ff00703cc46aad3ce6e7aded339c892d69b56c9e7b5496`。
- 秘密掃描記錄：`/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-14-g-data-03-p4/.tmp/ops14/delivery-scan.json`；掃描精確來源原文、解析 JSON、白名單輸出、報告與本收據，結果另由掃描檔記錄。
- 本任務隔離測試輸出：`/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-14-g-data-03-p4/.tmp/ops14/test_structure-results.txt`、`/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-14-g-data-03-p4/.tmp/ops14/test_extract_support-results.txt`、`/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-14-g-data-03-p4/.tmp/ops14/test_extract-results.txt`。
- proof 沿用 v1（d8b2281 快照，依 t2d 裁示不重發）；最終 commit 核對見 .tmp/ops14/delivery-verification.txt。

專案必要檢查由外層於 2026-11-15T17:42:16.145953+00:00 至 2026-11-15T17:42:35.889243+00:00 執行 `python3 -B scripts/check.py`，exit 0；輸出 `/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-14-g-data-03-p4/.tmp/ops14/project-checks.txt`，SHA-256 `e57c184e944751226cea5990f20a3a644526b150f87df3e86469ab76e0fd00cd`；執行收據 `/home/chenkuichen/.local/share/shepherdr/worktrees/jcv-ops/task-14-g-data-03-p4/.tmp/ops14/project-checks.json`，SHA-256 `a0b377c87f5494f7aedd008269544f9c59481b7e8ebf3c6e01717e6f59e8a912`。這是本分支當時程式的離線檢查，worker 已核對輸出 SHA，不冒充 worker 親跑或合併最新 main 後的驗證。
