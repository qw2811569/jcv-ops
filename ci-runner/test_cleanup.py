#!/usr/bin/python3
"""真實暫存樹的正負清理測試；不操作現役資料。"""
from pathlib import Path
import os
import contextlib
import io
import json
import runpy
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import cleanup


requires_noatime = unittest.skipIf(
    sys.platform == 'darwin',
    'macOS 沒有 Linux 的 O_NOATIME，無法驗證 runner 清理時保留存取時間的行為',
)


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

    @requires_noatime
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

    @requires_noatime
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

    @requires_noatime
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

    @requires_noatime
    def test_nested_symlink_is_unlinked_without_following_target(self):
        external=Path(self.temp.name)/'valuable'
        external.write_text('keep')
        temp=self.root/'_work/_temp/job'
        temp.mkdir(parents=True)
        (temp/'link').symlink_to(external)
        cleanup.clean(self.root,'jcv-ops',14,True,True)
        self.assertFalse(temp.exists())
        self.assertEqual(external.read_text(),'keep')

    @requires_noatime
    def test_protected_name_anywhere_preserves_candidate(self):
        path=self.file('_work/_temp/job/.credentials_rsaparams')
        cleanup.clean(self.root,'jcv-ops',14,True,True)
        self.assertTrue(path.exists())

    @requires_noatime
    def test_scan_does_not_refresh_directory_access_time(self):
        path=self.file('_work/_tool/node/22/data').parent
        old=time.time()-30*86400
        os.utime(path,(old,old))
        cleanup.scan(path,self.root.stat().st_dev)
        self.assertEqual(path.stat().st_atime,old)

    @requires_noatime
    def test_home_cache_mount_roots_are_retained_and_only_contents_removed(self):
        roots=[]
        for cache in ('home/.npm','home/.cache/pip','home/.cache/ms-playwright'):
            self.file(cache+'/content/data')
            roots.append(self.root/cache)
        original=cleanup.shutil.rmtree
        def mounted_rmtree(path,*args,**kwargs):
            if path in roots:
                raise OSError('EBUSY: mount point')
            return original(path,*args,**kwargs)
        with patch.object(cleanup.shutil,'rmtree',side_effect=mounted_rmtree) as remove:
            remove.avoids_symlink_attacks=True
            records=cleanup.clean(self.root,'jcv-ops',14,True,True,now=time.time()+30*86400)
        self.assertTrue(all(p.is_dir() and not list(p.iterdir()) for p in roots))
        self.assertTrue(all(r['action']=='delete-contents' for r in records))

    @requires_noatime
    def test_delete_error_is_reported_as_possibly_partial_not_kept(self):
        self.file('_work/_temp/job/data')
        with patch.object(cleanup.shutil,'rmtree',side_effect=OSError('fixture failure')) as remove:
            remove.avoids_symlink_attacks=True
            records=cleanup.clean(self.root,'jcv-ops',14,True,True)
        self.assertEqual(records[0]['action'],'delete-failed-may-be-partial')

    @requires_noatime
    def test_cli_propagates_partial_delete_failure_with_json(self):
        self.file('_work/_temp/job/data')
        with patch.object(cleanup.shutil,'rmtree',side_effect=OSError('fixture failure')) as remove, \
                patch.object(cleanup.os,'geteuid',return_value=999), \
                patch('sys.argv',['cleanup.py',str(self.root),'jcv-ops','--days','14','--delete']), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            remove.avoids_symlink_attacks=True
            with self.assertRaises(SystemExit) as result:
                runpy.run_path(str(Path(cleanup.__file__)),run_name='__main__')
        self.assertEqual(result.exception.code,1)
        self.assertEqual(json.loads(output.getvalue())['items'][0]['action'],'delete-failed-may-be-partial')

    @requires_noatime
    def test_finished_short_tmp_contents_are_cleaned_but_root_and_other_instance_remain(self):
        temporary = Path(self.temp.name)/'ght/p1'
        temporary.mkdir(parents=True, mode=0o700)
        other = temporary.parent/'p2'
        other.mkdir(mode=0o700)
        (other/'keep').write_text('other instance')
        job = temporary/'job/data'
        job.parent.mkdir()
        job.write_text('finished fixture')
        protected = temporary/'.credentials_fixture'
        protected.write_text('not a credential')
        records = cleanup.clean(self.root,'jcv-ops',14,True,False,job_tmp=temporary)
        self.assertTrue(job.exists())
        self.assertTrue(any(r['kind']=='finished-job-tmp' and r['action']=='would-delete' for r in records))
        cleanup.clean(self.root,'jcv-ops',14,True,True,job_tmp=temporary)
        self.assertFalse(job.exists())
        self.assertTrue(protected.exists())
        self.assertEqual(temporary.stat().st_mode & 0o7777, 0o700)
        self.assertEqual((other/'keep').read_text(), 'other instance')

    def test_short_tmp_parent_symlink_never_reads_or_deletes_external_data(self):
        outside = Path(self.temp.name)/'outside'
        (outside/'p1/job').mkdir(parents=True)
        valuable = outside/'p1/job/data'
        valuable.write_text('keep')
        alias = Path(self.temp.name)/'ght'
        alias.symlink_to(outside, target_is_directory=True)
        self.assertEqual(cleanup.clean(self.root,'jcv-ops',14,True,True,job_tmp=alias/'p1'), [])
        self.assertEqual(valuable.read_text(), 'keep')


if __name__=='__main__':
    unittest.main(verbosity=2)
