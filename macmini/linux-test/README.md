# linux-test

由 t8 在 mac-mini 從已審查的 repo 根目錄安裝。等現有測試結束後，複製腳本並保留執行權限。

```sh
install -m 755 macmini/linux-test/linux-test /Volumes/JCV-Projects/tools/linux-test
cmp macmini/linux-test/linux-test /Volumes/JCV-Projects/tools/linux-test
```

每次 `linux-test <repo> <command...>` 執行完，VM 內會跑一次 `sudo -n fstrim /`，讓主機有機會收回空間。指令失敗也會跑。若無法 trim，只在 stderr 警告，仍回傳原指令的退出碼。

在 repo 根目錄執行 `bash macmini/linux-test/test_linux_test.sh` 可檢查語法和四種成敗組合。測試用替身，不啟動 VM。
