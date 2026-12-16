"""防止新_P配旧OUT、输入变化及历史结果比较切换当前模型。"""
from copy import deepcopy
from datetime import datetime,timezone,timedelta
import hashlib
import json
import os
from pathlib import Path
import tempfile
import shutil
import unittest
from unittest.mock import patch
import adapter
import document_results as results
import job_store

class DocumentResultsTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.task=job_store.allocate_revision(self.root,'public-test')
        self.path=Path(self.task['job'])
        self.before={}
        self.after={}
        for name in ('model.cii','cards.json','MODEL._A','MODEL.NTXT','MODEL._J','MODEL._P','MODEL.OUT'):
            p=self.path/name;p.write_bytes((name+' observed').encode())
            self.after[name]={'sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'bytes':p.stat().st_size,'mtime_ns':p.stat().st_mtime_ns}
            if name not in ('MODEL._P','MODEL.OUT'):self.before[name]=self.after[name]
        self.attempt={'started_at':(datetime.now(timezone.utc)-timedelta(seconds=5)).isoformat(),
            'observed_native_solver_finished':True,'observed_output_processor':True,
            'files_before':self.before,'files_after_observed_export':self.after}
        self.comparison={'status':'failed','passed':False,'summary':{'expected_cases':5,'matched_cases':5,'mismatches':1},'cases':[]}

    def test_bound_observed_native_result_stays_separate_from_reference_failure(self):
        self.assertTrue(results.observed_run_evidence(self.path,self.comparison,self.attempt)['verified'])
        self.assertFalse(self.comparison['passed'])

    def test_copied_revision_cannot_reuse_prior_run_identity(self):
        copied=self.path.with_name('r0002')
        shutil.copytree(self.path,copied)
        self.assertFalse(results.observed_run_evidence(copied,self.comparison,self.attempt)['verified'])

    def test_new_P_with_old_OUT_is_not_this_run(self):
        self.attempt['files_before']['MODEL.OUT']=deepcopy(self.after['MODEL.OUT'])
        self.assertFalse(results.observed_run_evidence(self.path,self.comparison,self.attempt)['verified'])

    def test_changed_input_or_output_after_observation_invalidates_run_binding(self):
        for name in ('model.cii','MODEL.OUT'):
            self.assertTrue(results.observed_run_evidence(self.path,self.comparison,self.attempt)['verified'])
            p=self.path/name;original=p.read_bytes();stat=p.stat();p.write_bytes(original+b' changed')
            self.assertFalse(results.observed_run_evidence(self.path,self.comparison,self.attempt)['verified'])
            p.write_bytes(original)
            os.utime(p,ns=(stat.st_atime_ns,stat.st_mtime_ns))

    def test_historical_comparison_does_not_reactivate_old_revision(self):
        (self.path/'analysis-attempt.json').write_text(json.dumps(self.attempt),encoding='utf8')
        current=job_store.allocate_revision(self.root,'public-test',parent_job=str(self.path))
        (Path(current['job'])/'cards.json').write_text('{}',encoding='utf8')
        job_store.activate_revision(current['job'],'current-report.html')
        active=Path(current['task_job'])/'active.json';before=active.read_bytes()
        with patch.object(adapter,'ROOT',self.root),patch.object(results,'compare_results',return_value=deepcopy(self.comparison)):
            result=results.compare_job(str(self.path),'unused-reference.json')
        self.assertEqual(active.read_bytes(),before)
        self.assertTrue(result['analysis_complete'])
        self.assertFalse(result['reference_matches'])
