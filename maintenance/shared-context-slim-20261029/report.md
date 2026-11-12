# 共用環境頁瘦身驗收

完成：2026-10-29(Thu) 23:01:02 +0800。`PASS_SHARED_CONTEXT_SLIM_AND_AUTOSYNC`。

常駐頁由 **105,160 → 5,976 字元**，縮減 94.32%，低於 20,000。原始歷史與數字均保留；四台 VM 的角色／狀態／IP／資源／操作界線、repo 路由、AI 分工與帳號／project 留在常駐頁。這些 VM facts 仍使用原 native 快照，這次沒有重新驗收服務或 CI 功能。

- revision：**112**（原 111）。
- state SHA256：`30282ad7f806c41bc5d6f57b41941749a137724c96a725de0b6dff4fce561d7f`。
- 開發與正式 `jcv-dev` 的 candidate check、交換後 check、獨立 CLI check 均 PASS；revision／SHA 相同。
- autosync 於 2026-10-29(Thu) 22:58:50 +0800 PASS；既有 `dependency outside nonsecret allowlist` 告警解除，未刪歷史 WARNING。

## 變更清單

| 檔案（相對 ~/.config/jcv-development/） | 變更 |
|---|---|
| `shared-context.py` | 新增決定性拆頁、state 綁 hash、check 驗拆頁、20,000 字元上限與 receipt 驅動的 `refresh-layout`；既有 refresh／refresh-ci／render 自動更新拆頁與 hash；保留 legacy render |
| `state.json` | revision 112；新增 contextLayout 摘要／舊頁原件／receipt／兩拆頁 hash；CI facts、acceptance、checkedAt 不變，僅 evidence 指向 profile 內同來源搬遷收據 |
| `AI_CONTEXT.md` | 短摘要與按需讀取路徑 |
| `CI_ACCEPTANCE.md` | 完整 dedicatedCi JSON（含全部負件／歷史／界線），123,759 字元 |
| `HISTORY.md` | 其餘完整 state 與 VM 原始 purpose／重複歷史，27,027 字元 |
| `autosync/sync.py` | 封包帶入 state 綁定的拆頁、layout receipt、舊 state／頁原件；原非秘密來源白名單保留 |
| `autosync/remote-apply.py` | 兩拆頁加入 mutable generation，跟 state／page／tool 同批原子交換；原 receipt 衝突保護不變 |
| `evidence/shared-context-slim-20261029/` | 原 state／閱讀頁完整 bytes、CI 必要來源原樣複製與搬遷 snapshot、layout native receipt；13 份必要收據納入 autosync，原路徑原件不改；初稿 receipt 另保留未引用 |
| `maintenance/shared-context-slim-20261029/` | 三個程式修改前備份、候選、測試、安裝與驗收原件；不複製 repo |
| `autosync/shared-context-autosync-report.md` | 追加本次拆頁與同步結果 |

`state.json` 仍保有原本的完整業務欄位，不是用截斷或省略取代歷史。HISTORY 與 CI_ACCEPTANCE 可重組所有舊 state 欄位；revision 與 evidence 路徑變動前的 exact state、原閱讀頁另受 hash 保護並同步，避免遺失舊 renderer 的固定文案。兩拆頁 hash 不把自身 manifest 再寫入拆頁，避免循環 hash。

## 驗證

33 tests PASS：拆頁與原件 14、兩拆頁原子替換／回退 4、安裝後既有 autosync 15。覆蓋 legacy bytes、所有舊欄位重建、主要環境 facts、render 決定性、compose 只帶短頁、拆頁 tamper／缺檔／symlink／transport 重算 hash 後仍拒絕、refresh／refresh-ci 與人工升版 render、重送 receipt 拒絕、超長頁拒絕、收據衝突與交換後中斷／回退。正式 profile 的一般與 `-O` check 均 PASS，render 重跑四檔 bytes 不變。

實際封包 60 檔；所有檔案在正式切換後均由 receiver 逐檔 hash 讀回驗證。正式原 revision 109 → 112；正式 VM identity 是 jcv-dev／jcv-dev-joyce-20260605／6713727124463636319。保留原正式世代 `/home/chenkuichen/.config/jcv-development-autosync-generation-85c067892103421388aeaa0eabd51ac8`；不把舊世代當成新的環境權威。

- [完整最終驗收](final-acceptance.json)
- [本機驗收](local-acceptance.json)
- [封包檔案與 hash](bundle-verification.json)
- [正式傳輸原件](/home/chenkuichen/.config/jcv-development/autosync/attempts/03a8db819c674048ad1091d226105fa0/transport.json)
- [14 項測試](tests-slim.log)、[4 項拆頁交換測試](tests-detail-mirror.log)、[安裝後 15 項 autosync 測試](tests-installed-autosync.log)
- native layout receipt：`/home/chenkuichen/.config/jcv-development/evidence/shared-context-slim-20261029/layout-native-receipt-v2.json`。

後續照原 `refresh --receipt`／`refresh-ci --receipt`；`render` 會更新拆頁與 state hash，人工改 state 仍須先升 revision。需改摘要時用新的原生 layout receipt 與 `refresh-layout --receipt`，必須綁當前 baseline 且不得改 CI vm／acceptance／checkedAt。autosync 每分鐘沿既有通道同步，仍以兩端 check 相同及 status PASS 才可報完成。
