#!/usr/bin/python3
"""停止接單與排空的隔離測試；不寫真 GitHub、不停止任何服務。"""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import drain
import manage


class DrainTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/'original-labels.json'
        self.runners=[{'repo':repo,'id':i+1,'name':manage.name(repo),'busy':False,'status':'online',
                       'labels':[{'name':l,'type':'read-only' if l in drain.DEFAULT_LABELS else 'custom'}
                                 for l in manage.labels(repo)]} for i,repo in enumerate(manage.REPOS)]
        self.live=json.loads(json.dumps(self.runners))

    def collect(self):
        return {'at':'2026-11-17T00:00:00+00:00','runners':json.loads(json.dumps(self.live))}

    def current(self,saved):
        return next(r for r in self.live if r['id']==saved['id'])

    def set_custom(self,saved,labels):
        # 第一個寫入動作之前，原始 labels 必須已經落盤。
        self.assertTrue(self.path.exists())
        self.assertEqual(drain.read_state(self.path)['runners'],self.runners)
        runner=self.current(saved)
        runner['labels']=[{'name':l} for l in sorted(drain.DEFAULT_LABELS)]+[{'name':l} for l in labels]

    def test_pause_saves_originals_then_restore_readback_without_stopping_jobs(self):
        with patch.object(drain,'collect',side_effect=self.collect), \
                patch.object(drain,'current',side_effect=self.current), \
                patch.object(drain,'set_custom',side_effect=self.set_custom), \
                patch.object(manage,'run',side_effect=AssertionError('no service operations')), \
                contextlib.redirect_stdout(io.StringIO()):
            drain.pause(self.path,True)
            self.assertTrue(all(drain.label_names(r)==drain.DEFAULT_LABELS for r in self.live))
            drain.restore(self.path,True)
        self.assertEqual([drain.label_names(r) for r in self.live],[drain.label_names(r) for r in self.runners])

    def test_dry_run_never_writes_state_or_labels(self):
        with patch.object(drain,'collect',side_effect=self.collect), \
                patch.object(drain,'current',side_effect=self.current), \
                patch.object(drain,'set_custom',side_effect=AssertionError), \
                contextlib.redirect_stdout(io.StringIO()):
            drain.pause(self.path,False)
        self.assertFalse(self.path.exists())

    def test_job_assigned_between_first_snapshot_and_label_removal_is_drained(self):
        clock=[0]
        def assign(saved,labels):
            self.set_custom(saved,labels)
            if saved['id']==1:
                self.current(saved)['busy']=True
        def sleep(seconds):
            clock[0]+=seconds
            if clock[0]>=5:
                self.live[0]['busy']=False
        with patch.object(drain,'collect',side_effect=self.collect), \
                patch.object(drain,'current',side_effect=self.current), \
                patch.object(drain,'set_custom',side_effect=assign), \
                patch.object(drain.time,'monotonic',side_effect=lambda:clock[0]), \
                patch.object(drain.time,'sleep',side_effect=sleep), \
                patch.object(drain,'workers_present',side_effect=lambda saved:saved['id']==1 and clock[0]<10), \
                patch.object(manage,'run',side_effect=AssertionError('must not stop service')), \
                contextlib.redirect_stdout(io.StringIO()):
            drain.pause(self.path,True)
            self.assertTrue(self.live[0]['busy'])
            drain.wait_idle(self.path,timeout=60,quiet_seconds=10)
        self.assertGreaterEqual(clock[0],20)

    def test_labels_restored_during_drain_blocks_stop_permission(self):
        self.path.write_text(json.dumps({'marker':'OPS-22-drain-v1',**self.collect()}))
        with patch.object(drain,'current',side_effect=self.current):
            with self.assertRaisesRegex(RuntimeError,'labels 已恢復'):
                drain.wait_idle(self.path,timeout=30)

    def test_failed_pause_keeps_originals_for_recovery(self):
        with patch.object(drain,'collect',side_effect=self.collect), \
                patch.object(drain,'current',side_effect=self.current), \
                patch.object(drain,'set_custom',side_effect=RuntimeError('fixture failure')):
            with self.assertRaises(RuntimeError):
                drain.pause(self.path,True)
        self.assertEqual(drain.read_state(self.path)['runners'],self.runners)

    def test_unknown_labels_not_overwritten_on_restore(self):
        self.path.write_text(json.dumps({'marker':'OPS-22-drain-v1',**self.collect()}))
        self.live[0]['labels'].append({'name':'someone-elses-label'})
        with patch.object(drain,'current',side_effect=self.current), \
                patch.object(drain,'set_custom',side_effect=AssertionError):
            with self.assertRaisesRegex(RuntimeError,'labels 漂移'):
                drain.restore(self.path,True)

    def test_wrong_host_stops_before_label_mutation(self):
        with patch.object(drain.sys,'argv',['drain.py','pause','--state',str(self.path),'--apply']), \
                patch.object(manage,'host_gate',side_effect=RuntimeError('wrong host')), \
                patch.object(drain,'pause',side_effect=AssertionError('must not mutate')):
            with self.assertRaisesRegex(RuntimeError,'wrong host'):
                drain.main()

    def test_removed_instance_does_not_block_restore_of_remaining_five(self):
        second={**self.runners[0],'id':6,'name':manage.name('portfolio-dashboard-2')}
        self.runners.append(second)
        self.live=json.loads(json.dumps(self.runners))
        self.path.write_text(json.dumps({'marker':'OPS-22-drain-v1',**self.collect()}))
        self.live=[r for r in self.live if r['repo']!='jcv-ops']
        for runner in self.live:
            runner['labels']=[{'name':l} for l in drain.DEFAULT_LABELS]
        with patch.object(drain,'current',side_effect=self.current),patch.object(drain,'pages',return_value=[]), \
                patch.object(drain,'set_custom',side_effect=self.set_custom), \
                contextlib.redirect_stdout(io.StringIO()):
            drain.restore(self.path,True,removed=['jcv-ops'])
        for runner in self.live:
            original=next(r for r in self.runners if r['id']==runner['id'])
            self.assertEqual(drain.label_names(runner),drain.label_names(original))

    def test_removed_id_requires_remote_absence_before_any_restore(self):
        self.path.write_text(json.dumps({'marker':'OPS-22-drain-v1',**self.collect()}))
        with patch.object(drain,'pages',return_value=self.live), \
                patch.object(drain,'set_custom',side_effect=AssertionError):
            with self.assertRaisesRegex(RuntimeError,'舊 runner ID 仍存在'):
                drain.restore(self.path,True,removed=['jcv-ops'])

    def test_replacement_id_must_already_have_original_labels(self):
        self.path.write_text(json.dumps({'marker':'OPS-22-drain-v1',**self.collect()}))
        replacement={**self.runners[1],'id':99}
        with patch.object(drain,'pages',return_value=[replacement]), \
                patch.object(drain,'current',side_effect=self.current), \
                patch.object(drain,'set_custom',side_effect=self.set_custom), \
                contextlib.redirect_stdout(io.StringIO()):
            drain.restore(self.path,True,removed=['jcv-ops'])
        replacement['labels']=[{'name':l} for l in drain.DEFAULT_LABELS]
        with patch.object(drain,'pages',return_value=[replacement]), \
                patch.object(drain,'set_custom',side_effect=AssertionError):
            with self.assertRaisesRegex(RuntimeError,'同名新實例'):
                drain.restore(self.path,True,removed=['jcv-ops'])


if __name__=='__main__':
    unittest.main(verbosity=2)
