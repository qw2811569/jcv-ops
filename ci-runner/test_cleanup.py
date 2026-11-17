#!/usr/bin/python3
"""真實暫存樹的正負清理測試；不操作現役資料。"""
from pathlib import Path
import os
import tempfile
import time
import unittest
from unittest.mock import patch
import cleanup


class CleanupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'jcv-ops'
        self.root.mkdir()

    def file(self, relative):
        path = self.root / relative
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(b'fixture, not a credential')
        return path

    def test_dry_run_then_delete_finished_work_keeps_credentials_and_control(self):
        temp=self.file('_work/_temp/finished/data')
        checkout=self.file('_work/jcv-ops/jcv-ops/node_modules/module.js')
        credential=self.file('.credentials')
        control=self.file('_control/state')
        tool=self.file('_work/_tool/node/22/x64/node')
        before=temp.read_bytes()
        items=cleanup.clean(self.root,'jcv-ops',14,True,False)
        self.assertEqual(temp.read_bytes(),before)
        self.assertTrue(any(i['action']=='would-delete' for i in items))
        cleanup.clean(self.root,'jcv-ops',14,True,True)
        self.assertFalse(temp.exists())
        self.assertFalse(checkout.exists())
        self.assertTrue(credential.exists())
        self.assertTrue(control.exists())
        self.assertTrue(tool.exists())

    def test_cache_ttl_includes_access_modification_and_creation(self):
        tool=self.file('_work/_tool/node/22/x64/node')
        npm=self.file('home/.npm/_cacache/data')
        future=time.time()+30*86400
        # 使用未來觀測點，保留真 stat 行為；沒有偽造檔案的 ctime。
        cleanup.clean(self.root,'jcv-ops',14,True,False,now=future)
        self.assertTrue(tool.exists())
        with patch.object(cleanup,'scan',wraps=cleanup.scan) as scan:
            cleanup.clean(self.root,'jcv-ops',14,True,True,now=future)
        self.assertGreater(scan.call_count,0)
        self.assertFalse(tool.exists())
        self.assertFalse(npm.exists())

    def test_noatime_retains_old_cache_but_cleans_finished_temp(self):
        tool=self.file('_work/_tool/Python/3.12/x64/python')
        temp=self.file('_work/_temp/file')
        cleanup.clean(self.root,'jcv-ops',14,False,True,now=time.time()+30*86400)
        self.assertTrue(tool.exists())
        self.assertFalse(temp.exists())

    def test_root_and_parent_symlinks_never_touch_external_target(self):
        external=Path(self.temp.name)/'external'
        external.mkdir()
        keep=external/'valuable'
        keep.write_text('keep')
        (self.root/'_work').symlink_to(external,target_is_directory=True)
        self.assertEqual(cleanup.clean(self.root,'jcv-ops',14,True,True),[])
        self.assertEqual(keep.read_text(),'keep')

    def test_nested_symlink_is_unlinked_without_following_target(self):
        external=Path(self.temp.name)/'valuable'
        external.write_text('keep')
        temp=self.root/'_work/_temp/job'
        temp.mkdir(parents=True)
        (temp/'link').symlink_to(external)
        cleanup.clean(self.root,'jcv-ops',14,True,True)
        self.assertFalse(temp.exists())
        self.assertEqual(external.read_text(),'keep')

    def test_protected_name_anywhere_preserves_candidate(self):
        path=self.file('_work/_temp/job/.credentials_rsaparams')
        cleanup.clean(self.root,'jcv-ops',14,True,True)
        self.assertTrue(path.exists())

    def test_scan_does_not_refresh_directory_access_time(self):
        path=self.file('_work/_tool/node/22/data').parent
        old=time.time()-30*86400
        os.utime(path,(old,old))
        cleanup.scan(path,self.root.stat().st_dev)
        self.assertEqual(path.stat().st_atime,old)


if __name__=='__main__':
    unittest.main(verbosity=2)
