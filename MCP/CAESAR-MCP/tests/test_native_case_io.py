"""只读工况接口的源保护、定位恢复与未确认进程回归；不启动厂商程序。"""

from contextlib import contextmanager
from copy import deepcopy
import json
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

import adapter
from model_import import _read_lease as real_read_lease
import native_case_io as case_io
import native_geometry
import native_job_context
import native_operations
from tests.test_native_load_cases import native_rows


class NativeCaseIoTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='caesar-case-read-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.job = self.root / 'jobs' / 'trial' / 'revisions' / 'r0003'
        self.job.mkdir(parents=True)
        self.programdata = self.root / 'programdata'
        self.patch(patch.object(adapter, 'ROOT', self.root))
        self.patch(patch.dict(os.environ, {'PROGRAMDATA': str(self.programdata)}, clear=False))
        os.environ.pop('CAESAR_JOBS_DIR', None)
        (self.job / 'cards.json').write_text('{"schema":"caesar-network/2","analysis_complete":true}', encoding='utf-8')
        (self.job / 'model.cii').write_bytes(b'prepared neutral source, not executed in this test')
        (self.job / 'MODEL._A').write_bytes(native_geometry.SIGNATURE + b'mocked physical data; never given to native code')
        (self.job / 'MODEL._J').write_bytes(b'VER' + struct.pack('<f', 11.) + b'mocked saved case data')
        for name in case_io.PREPROCESS_FILES:
            (self.job / name).write_bytes(b'mocked preprocessed input ' + name.encode('ascii'))
        (self.job / 'MODEL._P').write_bytes(b'existing solved result must remain untouched')
        prefix = str(self.job / 'MODEL').upper().encode('utf-16-le')
        (self.job / 'CONTROLU').write_bytes(prefix.ljust(520, b'\0') + struct.pack('<34i', len(prefix) // 2, *([0] * 33)))
        self.cfg = self.programdata / 'Intergraph CAS/CAESAR II/11.00/System/Caesar.cfg'
        self.cfg.parent.mkdir(parents=True); self.cfg.write_bytes(b'existing global config must remain untouched')
        self.guard_depth = 0
        self.guarded_paths = []
        self.guard_mock = self.patch(patch.object(case_io, '_read_lease', side_effect=self.guard))
        self.profile = self.patch(patch.object(case_io.native_load_cases, 'verify_profile', return_value={'verified': True}))
        self.build = self.patch(patch.object(case_io.native_load_cases, 'build_worker', return_value={'process': self.process()}))
        self.activate = self.patch(patch.object(case_io.native_job_context, 'activate', side_effect=self.activated))
        self.restore = self.patch(patch.object(case_io.native_job_context, 'restore', side_effect=self.restored))
        self.worker = self.patch(patch.object(case_io.native_load_cases, 'run_worker', side_effect=self.worker_result))
        self.addCleanup(self.clear_retained)

    def patch(self, change):
        value = change.start(); self.addCleanup(change.stop); return value

    def clear_retained(self):
        for token, stack in list(case_io._HELD_GUARDS.items()):
            stack.close()
            state = case_io._RECOVERY.get(token, {})
            if state.get('lease'):
                native_operations.release(state['lease'])
        case_io._HELD_GUARDS.clear(); case_io._RECOVERY.clear()

    @contextmanager
    def guard(self, paths):
        self.guarded_paths.extend(paths)
        self.guard_depth += 1
        try:
            yield
        finally:
            self.guard_depth -= 1

    def process(self, **values):
        return {'status': 'completed', 'exit_code': 0, 'process_tree_exit_confirmed': True,
                'owned_processes_remaining': 0, **values}

    def activated(self, path, lease):
        self.assertGreater(self.guard_depth, 0)
        self.assertTrue(Path(path).is_relative_to(self.job / 'readback'))
        self.view = Path(path)
        return {'schema': native_job_context.SCHEMA, 'status': 'active', 'job_directory': str(path),
                'lease': lease, 'transaction_id': lease['token'], 'manual_recovery_required': False,
                'original_values': {'Default Data Path': {'value': 'original-data-path', 'type': 1},
                                    'JobName': {'value': 'ORIGINAL', 'type': 1}}}

    def restored(self, transaction):
        self.assertGreater(self.guard_depth, 0, 'source guards must outlive context restoration')
        return {**transaction, 'status': 'restored', 'restoration_status': 'restored', 'manual_recovery_required': False}

    def worker_result(self, path, lease, operation, **kwargs):
        self.assertEqual(Path(path), self.view)
        self.assertEqual(operation, 'read')
        self.assertNotIn('cases', kwargs)
        self.assertGreater(self.guard_depth, 0)
        contexts = [json.loads(p.read_text(encoding='utf-8')) for p in self.job.glob('native-case-read-*.context.json')]
        self.assertTrue(any(record.get('status') == 'active' and record.get('transaction_id') == lease['token'] for record in contexts),
                        'active context must be durable before native worker')
        return {'operation': 'read', 'success': True, 'process': self.process(),
                'request': str(self.view / 'mock-request.json'), 'result_file': str(self.view / 'mock-result.json'),
                'result_sha256': 'mock-unit-fixture-not-native-proof',
                'result': {'schema': case_io.native_load_cases.RESULT_SCHEMA, 'status': 'native_load_cases_read',
                           'operation': 'read', 'solver_invoked': False, 'format_verified': True,
                           'persisted_readback_verified': True, 'cases': native_rows()}}

    def read(self):
        return case_io.read_load_cases(str(self.job))

    def model_snapshot(self):
        return {p.name: p.read_bytes() for p in self.job.iterdir() if p.name.startswith('MODEL.') or p.name in ('cards.json', 'model.cii')}

    def assert_released(self, state):
        self.assertFalse(state['lock_retained'])
        self.assertFalse(state['source_guards_retained'])
        self.assertEqual(self.guard_depth, 0)
        self.assertFalse((self.root / 'native-operation.lock').exists())
        self.assertFalse((self.job / 'native-operation.lock').exists())

    def assert_retained(self, state):
        self.assertTrue(state['lock_retained'])
        self.assertTrue(state['source_guards_retained'])
        self.assertGreater(self.guard_depth, 0)
        self.assertTrue((self.root / 'native-operation.lock').is_file())
        self.assertTrue((self.job / 'native-operation.lock').is_file())

    def test_existing_saved_cases_return_all_twenty_fields_and_bound_normalized_evidence(self):
        before = self.model_snapshot(); cfg = self.cfg.read_bytes()
        state = self.read()
        self.assertEqual(state['status'], 'native_case_read_completed', state)
        self.assertTrue(state['success'])
        self.assertTrue(state['input_files_unchanged'])
        self.assertTrue(state['job_context_restored'])
        self.assertTrue(all(set(row) == set(case_io.native_load_cases.FIELDS) for row in state['cases']))
        self.assertEqual(state['normalized_cases'][2]['type'], 'ALT-SUS')
        self.assertEqual(state['readback_evidence']['input_fingerprint'], state['input_fingerprint'])
        self.assertEqual(state['readback_evidence']['schema'], 'caesar-native-load-cases/1')
        self.assertFalse(state['analysis_complete'])
        self.assertFalse(state['solver_invoked'])
        self.assertFalse(state['ui_input_used'])
        self.assertEqual(self.model_snapshot(), before)
        self.assertEqual(self.cfg.read_bytes(), cfg)
        self.assertIn(self.cfg, self.guarded_paths)
        self.assertIn(self.job / 'CONTROLU', self.guarded_paths)
        self.assertNotIn(Path(state['reader_job']) / 'CONTROLU', self.guarded_paths)
        self.assertTrue(state['view_inputs_match_source'])
        self.assertTrue(state['source_files_unchanged'])
        self.assertFalse((Path(state['reader_job']) / 'MODEL._P').exists())
        self.assertTrue(Path(state['audit_file']).is_file())
        self.assertEqual(json.loads(Path(state['context_file']).read_text(encoding='utf-8'))['status'], 'restored')
        self.assertEqual([path.name for path in self.job.parent.iterdir()], ['r0003'])
        self.assert_released(state)

    def test_missing_or_empty_j_and_missing_preprocessed_input_never_compile_or_activate(self):
        targets = ('MODEL._J', case_io.PREPROCESS_FILES[0])
        for name in targets:
            file = self.job / name; original = file.read_bytes(); file.unlink()
            state = self.read()
            self.assertEqual(state['status'], 'native_case_read_failed')
            self.assert_released(state)
            file.write_bytes(original)
        self.build.assert_not_called(); self.activate.assert_not_called(); self.worker.assert_not_called()

    def test_unknown_native_header_cannot_activate_and_foreign_source_controlu_is_not_used(self):
        original = (self.job / 'MODEL._J').read_bytes()
        (self.job / 'MODEL._J').write_bytes(b'VER' + struct.pack('<f', 10.) + b'unsupported version')
        self.assertEqual(self.read()['status'], 'native_case_read_failed')
        self.activate.assert_not_called(); self.worker.assert_not_called()
        (self.job / 'MODEL._J').write_bytes(original)
        prefix = str(self.root / 'FOREIGN').encode('utf-16-le')
        (self.job / 'CONTROLU').write_bytes(prefix.ljust(656, b'\0'))
        state = self.read()
        self.assertTrue(state['success'], state)
        self.assertEqual((self.job / 'CONTROLU').read_bytes(), prefix.ljust(656, b'\0'))

    def test_shared_busy_lock_does_not_touch_inputs_or_launch_anything(self):
        lock = self.root / 'native-operation.lock'; lock.write_text('unknown owner', encoding='ascii')
        before = self.model_snapshot()
        state = self.read()
        self.assertEqual(state['status'], 'native_case_read_busy')
        self.assertEqual(before, self.model_snapshot())
        self.assertEqual(lock.read_text(encoding='ascii'), 'unknown owner')
        self.build.assert_not_called(); self.activate.assert_not_called(); self.worker.assert_not_called()

    def test_unknown_profile_stops_before_compiler_and_context(self):
        self.profile.return_value = {'verified': False}
        state = self.read()
        self.assertEqual(state['status'], 'native_case_read_failed')
        self.assert_released(state)
        self.build.assert_not_called(); self.activate.assert_not_called(); self.worker.assert_not_called()

    def test_unconfirmed_compiler_retains_source_guards_and_locks_without_context_activation(self):
        error = RuntimeError('compiler exit unknown')
        error.process = self.process(status='indeterminate', exit_code=None, process_tree_exit_confirmed=False,
                                     owned_processes_remaining=None)
        self.build.side_effect = error
        state = self.read()
        self.assertEqual(state['status'], 'native_case_read_indeterminate')
        self.assert_retained(state)
        self.activate.assert_not_called(); self.worker.assert_not_called(); self.restore.assert_not_called()
        self.assertEqual(state['unconfirmed_process']['process'], error.process)

    def test_confirmed_compile_failure_keeps_process_evidence_and_releases(self):
        error = RuntimeError('confirmed compile failure'); error.process = self.process(status='failed', exit_code=1)
        self.build.side_effect = error
        state = self.read()
        self.assertEqual(state['status'], 'native_case_read_failed')
        self.assertEqual(state['failed_stage']['process'], error.process)
        self.assert_released(state)

    def test_active_context_must_be_persisted_before_worker_or_be_restored_without_read(self):
        real = case_io._save
        def broken(path, value):
            if path.name.endswith('.context.json') and value.get('status') == 'active':
                raise OSError('mock context persistence failure')
            real(path, value)
        with patch.object(case_io, '_save', side_effect=broken):
            state = self.read()
        self.assertEqual(state['status'], 'native_case_read_failed')
        self.assertTrue(state['job_context_restored'])
        self.worker.assert_not_called(); self.restore.assert_called_once()
        self.assert_released(state)

    def test_partial_activation_rollback_or_conflict_preserves_the_right_ownership(self):
        transaction = {'schema': native_job_context.SCHEMA, 'original_values': {'JobName': {'value': 'ORIGINAL', 'type': 1}}}
        transaction.update(status='activation_failed', manual_recovery_required=False, restoration_status='restored')
        self.activate.side_effect = native_job_context.NativeJobContextError('rolled back activation', transaction)
        state = self.read()
        self.assertTrue(state['job_context_restored']); self.assert_released(state)
        self.restore.assert_not_called(); self.worker.assert_not_called()
        transaction.update(status='manual_recovery_required', manual_recovery_required=True)
        self.activate.side_effect = native_job_context.NativeJobContextError('activation conflict', transaction)
        state = self.read()
        self.assertEqual(state['status'], 'native_case_read_manual_recovery_required')
        self.assert_retained(state)
        self.assertEqual(state['context_recovery_transaction']['original_values'], transaction['original_values'])

    def test_restore_conflict_retains_context_guards_and_prevents_another_read(self):
        self.restore.side_effect = lambda tx: {**tx, 'status': 'manual_recovery_required', 'manual_recovery_required': True}
        state = self.read()
        self.assertEqual(state['status'], 'native_case_read_manual_recovery_required')
        self.assertFalse(state['readback_verified']); self.assert_retained(state)
        second = self.read()
        self.assertEqual(second['status'], 'native_case_read_busy')
        self.assertEqual(self.worker.call_count, 1)

    def test_unexpected_restore_exception_also_retains_recovery_transaction(self):
        self.restore.side_effect = RuntimeError('mock restore failure')
        state = self.read()
        self.assertEqual(state['status'], 'native_case_read_manual_recovery_required')
        self.assert_retained(state)
        self.assertIn('original_values', state['context_recovery_transaction'])

    def test_bad_json_with_unconfirmed_process_keeps_process_and_does_not_restore(self):
        stage = self.process(status='indeterminate', exit_code=None, process_tree_exit_confirmed=False, owned_processes_remaining=None)
        self.worker.return_value = {'operation': 'read', 'success': False, 'process': stage, 'result': None,
                                    'validation_errors': ['bad result JSON']}
        self.worker.side_effect = None
        state = self.read()
        self.assertEqual(state['status'], 'native_case_read_indeterminate')
        self.assertEqual(state['stages'][0]['process'], stage)
        self.assertEqual(state['stages'][0]['validation_errors'], ['bad result JSON'])
        self.restore.assert_not_called(); self.assert_retained(state)

    def test_bad_json_after_confirmed_exit_can_restore_and_release_without_claiming_readback(self):
        self.worker.return_value = {'operation': 'read', 'success': False, 'process': self.process(), 'result': None,
                                    'validation_errors': ['bad result JSON']}
        self.worker.side_effect = None
        state = self.read()
        self.assertEqual(state['status'], 'native_case_read_failed')
        self.assertFalse(state['readback_verified']); self.assertTrue(state['job_context_restored'])
        self.assert_released(state)

    def test_changed_j_or_new_result_file_cannot_verify_a_read(self):
        original = self.worker_result
        def changed(*args, **kwargs):
            record = original(*args, **kwargs)
            (self.job / 'MODEL._J').write_bytes(b'VER' + struct.pack('<f', 11.) + b'external concurrent edit')
            return record
        self.worker.side_effect = changed
        state = self.read()
        self.assertEqual(state['status'], 'native_case_read_input_changed')
        self.assertFalse(state['success']); self.assert_released(state)

    def test_current_controlu_changes_are_recorded_as_runtime_artifact(self):
        original = self.worker_result
        def changed(*args, **kwargs):
            record = original(*args, **kwargs)
            file = self.view / 'CONTROLU'; raw = bytearray(file.read_bytes()); raw[-4:] = struct.pack('<i', 1)
            file.write_bytes(raw)
            return record
        self.worker.side_effect = changed
        state = self.read()
        self.assertTrue(state['success'], state)
        self.assertTrue(state['controlu_changed'])
        self.assertTrue(state['input_files_unchanged'])

    def test_view_j_change_cannot_rebind_case_values_to_unchanged_source(self):
        original = self.worker_result
        def changed(*args, **kwargs):
            record = original(*args, **kwargs)
            (self.view / 'MODEL._J').write_bytes(b'VER' + struct.pack('<f', 11.) + b'view mutation')
            return record
        self.worker.side_effect = changed
        state = self.read()
        self.assertFalse(state['success'])
        self.assertTrue(state['source_files_unchanged'])
        self.assertFalse(state['view_inputs_match_source'])
        self.assert_released(state)

    def test_malformed_twenty_field_readback_never_claims_success(self):
        original = self.worker_result
        def bad(*args, **kwargs):
            record = original(*args, **kwargs); record['result']['cases'][0]['alternate_sus_occ'] = 'false'
            return record
        self.worker.side_effect = bad
        state = self.read()
        self.assertFalse(state['success']); self.assert_released(state)
        self.restore.assert_called_once()

    @unittest.skipUnless(os.name == 'nt', 'Windows真实拒写句柄')
    def test_read_guards_block_native_input_and_result_writes_but_allow_controlu(self):
        @contextmanager
        def guarded(paths):
            with real_read_lease(paths), self.guard(paths):
                yield
        self.guard_mock.side_effect = guarded
        original = self.worker_result
        def checked(*args, **kwargs):
            for name in ('MODEL._A', 'MODEL._J', 'MODEL._P', *case_io.PREPROCESS_FILES):
                with self.assertRaises(PermissionError):
                    (self.job / name).write_bytes(b'cannot modify source')
            # 厂商可对视图按OS读写方式打开，但不需要也不允许改变_A/J字节。
            with (self.view / 'MODEL._A').open('r+b'), (self.view / 'MODEL._J').open('r+b'):
                pass
            return original(*args, **kwargs)
        self.worker.side_effect = checked
        state = self.read()
        self.assertTrue(state['success'], state)
        self.assert_released(state)


if __name__ == '__main__':
    unittest.main()
