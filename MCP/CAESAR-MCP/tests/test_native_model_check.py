"""独立输入检查：假原生程序、真实任务副本与报告，不触碰本机CAESAR或注册表。"""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import adapter
import native_model_check as checks
import native_operations
from tests.test_native_geometry import native_bytes

REPORT = ('错误和警告报告\n\n注意 164E 单元 100 至 110 连续定义许用应力。\n'
          '警告 24E 在分支节点 20 处，三条管道连接。\n警告 24E 在分支节点 160 处，三条管道连接。\n'
          '警告 172E 单元 100 至 110 的异径管alpha未定义，采用16.443。\n')
TOTALS = '错误: 0\n警告: 3\n注意: 1\n'


class ImmediateThread:
    def __init__(self, target, args, **kwargs):
        self.target, self.args, self.ident = target, args, None

    def start(self):
        self.ident = 1
        self.target(*self.args)

    def is_alive(self):
        return False


class ModelCheckTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='caesar-model-check-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.job = self.root / 'jobs/case'
        self.job.mkdir(parents=True)
        for name, raw in (('cards.json', b'{}'), ('model.cii', b'input'), ('MODEL._A', native_bytes())):
            (self.job / name).write_bytes(raw)
        self.install = self.root / 'install'
        self.install.mkdir()
        (self.install / 'PIERCK.EXE').write_bytes(b'never run this fixture')
        self.patch(patch.object(adapter, 'ROOT', self.root))
        self.patch(patch.object(adapter, 'INSTALL', self.install))
        self.patch(patch.dict(os.environ, {'CAESAR_JOBS_DIR': str(self.root / 'jobs'), 'PROGRAMDATA': str(self.root / 'programdata')}))
        self.patch(patch.object(checks, 'ENGINE_SHA256', hashlib.sha256(b'never run this fixture').hexdigest()))
        self.patch(patch.object(checks.threading, 'Thread', ImmediateThread))
        self.guard_depth = 0
        self.patch(patch.object(checks, '_read_lease', self.guard))
        self.access = self.patch(patch.object(checks.context, 'check_access', return_value={'available': True, 'status': 'job_context_access_available'}))
        self.activate = self.patch(patch.object(checks.context, 'activate', return_value={'status': 'active'}))
        self.restore = self.patch(patch.object(checks.context, 'restore', return_value={'status': 'restored'}))
        self.runner = self.patch(patch.object(checks, 'run_stage', side_effect=self.run_engine))
        self.report_bytes = (REPORT + TOTALS).encode('gb18030')
        self.stage = {'status': 'completed', 'exit_code': 0, 'process_tree_exit_confirmed': True,
                      'owned_processes_remaining': 0, 'started_epoch_ns': 1}
        self.mutate = None
        checks._HELD.clear(); checks._RECOVERY.clear(); checks._RUNNING.clear()
        self.addCleanup(self.release_held)

    def patch(self, value):
        result = value.start()
        self.addCleanup(value.stop)
        return result

    def release_held(self):
        for stack, lease in list(checks._HELD.values()):
            stack.close()
            native_operations.release(lease)
        checks._HELD.clear(); checks._RECOVERY.clear(); checks._RUNNING.clear()

    @contextmanager
    def guard(self, paths):
        self.guard_depth += 1
        try:
            yield
        finally:
            self.guard_depth -= 1

    def run_engine(self, argv, *, cwd, **kwargs):
        self.assertGreater(self.guard_depth, 0)
        self.assertEqual(argv, [str(self.install / 'PIERCK.EXE'), '1'])
        self.assertFalse((cwd / 'MODEL._J').exists())
        self.assertFalse((cwd / 'MODEL._P').exists())
        self.assertTrue(kwargs['temp_directory'].is_relative_to(cwd))
        if self.report_bytes is not None:
            (cwd / 'MODEL.WRN').write_bytes(self.report_bytes)
        if self.mutate:
            self.mutate(cwd)
        return dict(self.stage)

    def run_check(self, **kwargs):
        result = checks.check_model(str(self.job), **kwargs)
        return checks.get_status(str(self.job), result['check_id']) if result.get('audit_file') else result

    def test_run_reports_complete_counts_with_source_preserved_and_context_restored(self):
        before = {p.name: p.read_bytes() for p in self.job.iterdir() if p.is_file()}
        state = self.run_check()
        self.assertTrue(state['success'])
        self.assertTrue(state['native_error_check_verified'])
        self.assertTrue(state['zero_errors_verified'])
        self.assertEqual((state['errors'], state['warnings'], state['notes']), (0, 3, 1))
        self.assertEqual([m['nodes'] for m in state['report']['messages'] if m['code'] == '24E'], [[20], [160]])
        self.assertFalse(state['solver_invoked'])
        self.assertFalse(state['analysis_complete'])
        self.assertEqual(before, {name: (self.job / name).read_bytes() for name in before})
        self.assertFalse((self.root / 'native-operation.lock').exists())
        self.restore.assert_called_once()

    def test_missing_report_never_becomes_zero_errors(self):
        self.report_bytes = None
        state = self.run_check()
        self.assertEqual(state['status'], 'native_model_check_report_unavailable')
        self.assertIsNone(state['errors'])
        self.assertFalse(state['completed'])
        self.assertFalse(state['zero_errors_verified'])

    def test_existing_source_reports_and_results_are_not_copied_into_fresh_run(self):
        (self.job / 'MODEL.WRN').write_bytes(self.report_bytes)
        (self.job / 'MODEL._P').write_bytes(b'existing result must not change')
        self.report_bytes = None
        state = self.run_check()
        self.assertEqual(state['status'], 'native_model_check_report_unavailable')
        self.assertEqual((self.job / 'MODEL._P').read_bytes(), b'existing result must not change')

    def test_native_errors_are_returned_and_never_pass(self):
        self.report_bytes = b'ERRORS AND WARNINGS REPORT\nERROR 5E Element 10 to 20 invalid\nErrors: 1\nWarnings: 0\nNotes: 0\n'
        state = self.run_check()
        self.assertTrue(state['completed'])
        self.assertEqual(state['errors'], 1)
        self.assertFalse(state['zero_errors_verified'])

    def test_no_totals_cannot_claim_zero_errors_even_with_native_exit_zero(self):
        self.report_bytes = REPORT.encode('gb18030')
        state = self.run_check()
        self.assertTrue(state['success'])
        self.assertEqual(state['warnings'], 3)
        self.assertFalse(state['native_error_check_verified'])

    def test_existing_report_can_be_read_without_registry_access_but_is_not_new_check(self):
        outside = self.root / 'manual.WRN'
        outside.write_bytes(self.report_bytes)
        self.access.return_value = {'available': False, 'status': 'job_context_access_denied'}
        state = self.run_check(mode='read_existing', report_path=str(outside))
        self.assertTrue(state['success'])
        self.assertEqual(state['warnings'], 3)
        self.assertFalse(state['completed'])
        self.assertFalse(state['zero_errors_verified'])
        self.access.assert_not_called(); self.runner.assert_not_called(); self.activate.assert_not_called()

    def test_permission_denied_is_early_and_never_starts_engine(self):
        self.access.return_value = {'available': False, 'status': 'job_context_access_denied'}
        state = self.run_check()
        self.assertEqual(state['status'], 'native_model_check_access_denied')
        self.assertIsNone(state['errors'])
        self.assertFalse((self.job / 'model-checks').exists())
        self.runner.assert_not_called(); self.activate.assert_not_called()

    def test_context_failure_during_execution_is_not_lost_or_reported_as_pass(self):
        failure = {'status': 'activation_failed', 'manual_recovery_required': False,
                   'failure_kind': 'job_context_access_denied'}
        self.activate.side_effect = checks.context.NativeJobContextError('access denied', failure)
        state = self.run_check()
        self.assertEqual(state['failure_kind'], 'job_context_access_denied')
        self.assertFalse(state['lock_retained'])
        self.runner.assert_not_called()

    def test_unexpected_context_exception_retains_ownership_instead_of_assuming_no_change(self):
        self.activate.side_effect = RuntimeError('unknown partial activation')
        state = self.run_check()
        self.assertTrue(state['lock_retained'])
        self.assertTrue(state['context_activation_state_unknown'])
        self.runner.assert_not_called(); self.restore.assert_not_called()

    def test_unknown_engine_stops_without_creating_operation(self):
        (self.install / 'PIERCK.EXE').write_bytes(b'unknown version')
        self.assertEqual(self.run_check()['status'], 'native_model_check_unsupported_engine')
        self.runner.assert_not_called()

    def test_failure_timeout_or_malformed_report_never_passes(self):
        for stage in ({'status': 'timed_out', 'exit_code': 124}, {'status': 'failed', 'exit_code': 2}):
            with self.subTest(stage=stage):
                self.stage.update(stage)
                state = self.run_check()
                self.assertFalse(state['completed'])
                self.assertFalse(state['success'])
        self.stage.update(status='completed', exit_code=0)
        self.report_bytes = b'not an error-check report'
        self.assertFalse(self.run_check()['success'])

    def test_changed_source_or_copy_prevents_pass(self):
        self.mutate = lambda cwd: (cwd / 'MODEL._A').write_bytes(b'changed')
        self.assertFalse(self.run_check()['success'])
        self.mutate = lambda cwd: (self.job / 'model.cii').write_bytes(b'changed source')
        self.assertEqual(self.run_check()['status'], 'native_model_check_input_changed')

    def test_stale_report_is_rejected(self):
        self.stage['started_epoch_ns'] = 9999999999999999999
        self.assertFalse(self.run_check()['success'])

    def test_unknown_owned_tree_retains_guards_locks_and_context(self):
        self.stage.update(status='indeterminate', process_tree_exit_confirmed=False, owned_processes_remaining=None)
        state = self.run_check()
        self.assertTrue(state['lock_retained'])
        self.assertTrue((self.root / 'native-operation.lock').exists())
        self.assertGreater(self.guard_depth, 0)
        self.restore.assert_not_called()
        self.assertEqual(self.run_check()['status'], 'native_model_check_busy')

    def test_restore_conflict_retains_recovery(self):
        self.restore.return_value = {'status': 'manual_recovery_required', 'manual_recovery_required': True}
        state = self.run_check()
        self.assertTrue(state['lock_retained'])
        self.assertFalse(state['native_error_check_verified'])

    def test_launch_exception_does_not_lose_process_ownership(self):
        self.runner.side_effect = RuntimeError('unknown launch outcome')
        state = self.run_check()
        self.assertTrue(state['lock_retained'])
        self.restore.assert_not_called()

    def test_read_pagination_preserves_repeated_codes_and_full_audit(self):
        self.run_check()
        page = checks.get_status(str(self.job), offset=1, limit=1)
        self.assertEqual(page['report']['messages'][0]['nodes'], [20])
        self.assertEqual(page['report']['next_offset'], 2)
        full = json.loads(Path(page['audit_file']).read_text(encoding='utf-8'))
        self.assertEqual(len(full['report']['messages']), 4)

    def test_evidence_write_failure_preserves_cleanup_and_is_returned_in_memory(self):
        persist = checks._persist
        def broken(job, state):
            if state['status'] == 'native_model_check_reported':
                raise OSError('test evidence write failure')
            return persist(job, state)
        with patch.object(checks, '_persist', side_effect=broken):
            state = self.run_check()
        self.assertEqual(state['status'], 'native_model_check_evidence_failed')
        self.assertFalse(state['success'])
        self.assertFalse((self.root / 'native-operation.lock').exists())
        self.restore.assert_called_once()

    def test_lost_running_thread_is_indeterminate(self):
        state = self.run_check()
        raw = json.loads(Path(state['audit_file']).read_text(encoding='utf-8'))
        raw.update(status='native_model_check_running', completed=False)
        Path(state['audit_file']).write_text(json.dumps(raw), encoding='utf-8')
        checks._RUNNING.clear()
        result = checks.get_status(str(self.job))
        self.assertEqual(result['status'], 'native_model_check_indeterminate')

    def test_thread_start_failure_releases_lease(self):
        with patch.object(ImmediateThread, 'start', side_effect=RuntimeError('cannot start thread')):
            state = self.run_check()
        self.assertFalse(state['success'])
        self.assertFalse((self.root / 'native-operation.lock').exists())

    @unittest.skipUnless(os.name == 'nt', '验证真实Windows源文件拒写句柄')
    def test_real_source_guard_denies_writes_during_engine_execution(self):
        from model_import import _read_lease
        @contextmanager
        def real_guard(paths):
            with _read_lease(paths), self.guard(paths):
                yield
        def attempt(cwd):
            for name in ('cards.json', 'model.cii', 'MODEL._A'):
                with self.assertRaises(PermissionError):
                    (self.job / name).write_bytes(b'forbidden source write')
        self.mutate = attempt
        with patch.object(checks, '_read_lease', real_guard):
            self.assertTrue(self.run_check()['success'])

    def test_invalid_requests_unknown_reports_and_unknown_locks_are_rejected(self):
        for args in ({'mode': 'unknown'}, {'timeout_seconds': True}, {'timeout_seconds': float('nan')},
                     {'timeout_seconds': 0}, {'report_path': str(self.job / 'MODEL.WRN')}):
            with self.subTest(args=args), self.assertRaises(ValueError):
                checks.check_model(str(self.job), **args)
        state = self.run_check(mode='read_existing')
        self.assertFalse(state['success'])
        (self.root / 'native-operation.lock').write_text('unknown', encoding='ascii')
        self.assertEqual(self.run_check()['status'], 'native_model_check_busy')

    def test_status_cannot_follow_other_job_or_fake_check_id(self):
        state = self.run_check()
        for check_id in ('../escape', True, 'a' * 31):
            with self.subTest(check_id=check_id), self.assertRaises(ValueError):
                checks.get_status(str(self.job), check_id)
        audit = Path(state['audit_file'])
        raw = json.loads(audit.read_text(encoding='utf-8')); raw['job'] = str(self.root / 'other')
        audit.write_text(json.dumps(raw), encoding='utf-8')
        with self.assertRaises(ValueError):
            checks.get_status(str(self.job), state['check_id'])

    def test_source_change_after_completed_check_invalidates_current_status(self):
        state = self.run_check()
        self.assertTrue(state['zero_errors_verified'])
        (self.job / 'model.cii').write_bytes(b'new revision of physical input')
        current = checks.get_status(str(self.job), state['check_id'])
        self.assertEqual(current['status'], 'native_model_check_stale')
        self.assertFalse(current['zero_errors_verified'])
        self.assertEqual(len(current['report']['messages']), 4)
