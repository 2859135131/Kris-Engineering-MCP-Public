"""只模拟失败状态，不启动CAESAR、GUI或真实注册表操作。"""
from contextlib import contextmanager
import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import native_analysis as analysis
import native_process


class FakeThread:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.ident = None
        self.alive = False

    def start(self):
        self.ident = 123
        self.alive = True

    def is_alive(self):
        return self.alive


class NativeAnalysisTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='caesar-analysis-state-test-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / 'jobs' / 'source'
        self.job = self.root / 'jobs' / 'execution'
        self.install = self.root / 'install'
        for folder in (self.source, self.job, self.install):
            folder.mkdir(parents=True)
        for folder in (self.source, self.job):
            (folder / 'cards.json').write_text('{"schema":"caesar-network/2"}', encoding='utf-8')
            (folder / 'MODEL._A').write_bytes(b'fixture physical input; never executed')
            (folder / 'model.cii').write_text('fixture neutral input', encoding='ascii')
        for name in ('PIERCK.EXE', 'INCORE.EXE', 'OUTP01.EXE', 'SLCEData.dll', 'SLCEDataHandler.dll', 'SLCEditor.exe'):
            (self.install / name).write_bytes(b'never execute this placeholder')
        self.programdata = self.root / 'programdata'
        cfg = self.programdata / 'Intergraph CAS/CAESAR II/11.00/System/Caesar.cfg'
        cfg.parent.mkdir(parents=True)
        cfg.write_bytes(b'fixture config')
        self.plan = {'cases': [{'number': 1, 'definition': 'W', 'stress_type': 'SUS'}]}
        actual = {field: 'UNDEFINED' if field in analysis.native_load_cases.ENUM_FIELDS else None
                  for field in analysis.native_load_cases.FIELDS}
        actual.update(number=1, definition='W', stress_type='SUS', name='', exclude=False,
                      alternate_sus_occ=False, snubbers_active=False, load_cycles=1,
                      output_status='Keep', output_type='DFS')
        self.actual_cases = [actual]
        self.expected = {name: hashlib.sha256((self.job/name).read_bytes()).hexdigest()
                         for name in ('cards.json', 'MODEL._A', 'model.cii')}
        self.guard_depth = 0
        self.leases = []
        self.patch(patch.object(analysis.adapter, 'ROOT', self.root))
        self.patch(patch.object(analysis.adapter, 'INSTALL', self.install))
        self.patch(patch.dict(os.environ, {'CAESAR_JOBS_DIR': str(self.root/'jobs'), 'PROGRAMDATA': str(self.programdata)}))
        self.patch(patch.object(analysis, '_read_lease', side_effect=self.guard))
        self.preflight = self.patch(patch.object(analysis, '_preflight', return_value={'static_valid': True}))
        self.patch(patch.object(analysis.native_load_cases, 'requested_cases', side_effect=lambda *a: copy.deepcopy(self.plan)))
        self.patch(patch.object(analysis.native_preparation, 'unpack_native_model', return_value={'status': 'already_unpacked'}))
        self.patch(patch.object(analysis.native_preparation, 'write_initial_controlu', return_value={'created': True}))
        self.build = self.patch(patch.object(analysis.native_load_cases, 'build_worker', return_value={'fixture': True}))
        self.profile = self.patch(patch.object(analysis.native_load_cases, 'verify_profile', return_value={'verified': True}))
        self.worker = self.patch(patch.object(analysis.native_load_cases, 'run_worker', side_effect=self.worker_result))
        self.runner = self.patch(patch.object(native_process, 'run_stage', side_effect=self.stage))
        self.activate = self.patch(patch.object(analysis.native_job_context, 'activate', side_effect=self.activated))
        self.restore = self.patch(patch.object(analysis.native_job_context, 'restore', side_effect=self.restored))
        self.patch(patch.object(analysis.job_store, 'identify_task', return_value=None))
        self.gui_availability = self.patch(patch.object(analysis, '_gui_availability', return_value={'verified': True}))
        self.gui = self.patch(patch.object(analysis, '_run_gui', side_effect=self.gui_result))
        self.echo = self.patch(patch.object(analysis, 'read_network_echo', return_value={'mapped_fields_match': True}))
        self.forces = self.patch(patch.object(analysis, 'verify_native_forces', return_value={'verified': True}))
        self.patch(patch.object(analysis, 'decode_text', return_value='new GUI NTXT fixture'))
        self.copy_revision = self.patch(patch.object(analysis.native_preparation, 'create_execution_revision', return_value={
            'prepared': True, 'source_input_unchanged': True, 'job': str(self.job),
            'preparation_file': str(self.job/'native-preparation.json'), 'copied_files': self.expected}))
        analysis._RUNNING.clear()
        analysis._RECOVERY.clear()
        self.addCleanup(self.clear_owned_resources)

    def patch(self, item):
        value = item.start()
        self.addCleanup(item.stop)
        return value

    @contextmanager
    def guard(self, paths):
        self.guard_depth += 1
        try:
            yield
        finally:
            self.guard_depth -= 1

    def clear_owned_resources(self):
        for stack in list(analysis._HELD_GUARDS.values()):
            stack.close()
        analysis._HELD_GUARDS.clear()
        for lease in self.leases:
            analysis.native_operations.release(lease)
        analysis._RUNNING.clear()
        analysis._RECOVERY.clear()

    def lease(self):
        value = analysis.native_operations.acquire(self.job, 'mock_analysis')
        self.leases.append(value)
        return value

    def process(self, **changes):
        result = {'status': 'completed', 'exit_code': 0, 'process_tree_exit_confirmed': True,
                  'owned_processes_remaining': 0, 'started_epoch_ns': time.time_ns()-1_000_000,
                  'finished_epoch_ns': time.time_ns()}
        result.update(changes)
        return result

    def stage(self, argv, *, cwd, **kwargs):
        process = self.process()
        if Path(argv[0]).name.upper() == 'PIERCK.EXE':
            names = analysis.PREPROCESS_FILES
        elif Path(argv[0]).name.upper() == 'OUTP01.EXE':
            names = ('MODEL._P',)
        else:
            names = ()
        for name in names:
            file = Path(cwd)/name
            file.write_bytes(b'new mock stage output')
            stamp = process['started_epoch_ns']+1_000_000
            os.utime(file, ns=(stamp, stamp))
        return process

    def worker_result(self, job, lease, operation, **kwargs):
        result = {'field_provenance': ['fixture']}
        if operation == 'apply_cases':
            (Path(job)/'MODEL._J').write_bytes(b'fresh applied cases fixture')
        if operation == 'read':
            result.update(persisted_readback_verified=True, cases=copy.deepcopy(self.actual_cases))
        if operation == 'prepare_analysis':
            (Path(job)/'MODEL._J').write_bytes(b'fresh prepared cases fixture')
            result.update(analysis_prepared=True, chain_changed_since_prepare=True,
                          cases_after_save=copy.deepcopy(self.actual_cases), error_check_result='OK')
        return {'success': True, 'operation': operation, 'process': self.process(), 'result': result}

    def gui_result(self, job, lease, plan, timeout):
        started = time.time_ns()
        job = Path(job)
        for name, content in {'MODEL._A': b'GUI normalized physical input',
                              'MODEL._J': b'GUI saved and independently read cases',
                              'MODEL.NTXT': b'fresh GUI input echo',
                              'MODEL._P': b'fresh native result fixture'}.items():
            (job/name).write_bytes(content)
            # 为模拟文件显式设置本轮时间，避免Windows缓存时间精度造成倒序。
            os.utime(job/name, ns=(started+1_000_000, started+1_000_000))
        bindings = {name: analysis._fingerprint(job/name) for name in
                    ('cards.json', 'model.cii', 'MODEL._A', 'MODEL._J', 'MODEL.NTXT')}
        result = {'job': str(job), 'input_bindings': bindings, 'cases': copy.deepcopy(self.actual_cases),
                  'format_verified': True, 'persisted_readback_verified': True,
                  'native_output_ready': True, 'native_result_file': str(job/'MODEL._P'),
                  'native_result_fingerprint': analysis._fingerprint(job/'MODEL._P'),
                  'analysis_started_epoch_ns': started}
        return {'process': self.process(), 'result': result}

    def activated(self, job, lease):
        self.assertGreater(self.guard_depth, 0)
        return {'schema': analysis.native_job_context.SCHEMA, 'status': 'active', 'lease': lease,
                'original_values': {'fixture': 'previous'}, 'manual_recovery_required': False}

    def restored(self, transaction):
        self.assertGreater(self.guard_depth, 0, 'source guards must outlive context restoration')
        return {**transaction, 'status': 'restored', 'manual_recovery_required': False}

    def execute(self, *, prepare_only=True):
        lease = self.lease()
        state = {'schema': analysis.SCHEMA, 'job': str(self.job), 'status': 'native_analysis_starting',
                 'native_output_ready': False, 'native_solver_finished': False, 'native_analysis_prepared': False,
                 'prepared_input_fingerprints': copy.deepcopy(self.expected), 'stages': []}
        analysis._RUNNING[str(self.job)] = FakeThread()
        analysis._execute(self.job, self.source, lease, state, copy.deepcopy(self.plan), 5, prepare_only)
        return state

    def assert_locks(self, held):
        self.assertEqual((self.root/'native-operation.lock').exists(), held)
        self.assertEqual((self.job/'native-operation.lock').exists(), held)

    def test_full_backend_is_blocked_before_copy_or_native_calls(self):
        self.gui_availability.return_value = {'verified': False, 'message': 'no interactive desktop'}
        with patch.object(analysis.native_operations, 'acquire') as acquire:
            result = analysis.start_analysis(self.source)
        self.assertEqual(result['status'], 'native_analysis_gui_unavailable')
        self.assertIn('no interactive desktop', result['message'])
        self.assertFalse(result['native_output_ready'])
        acquire.assert_not_called()
        self.copy_revision.assert_not_called()
        self.activate.assert_not_called()
        self.runner.assert_not_called()

    def test_native_only_full_request_stops_without_revision_or_ui(self):
        self.gui_availability.return_value = {'verified': False, 'status': 'native_gui_disabled'}
        with patch.object(analysis.native_operations, 'acquire') as acquire:
            result = analysis.start_analysis(self.source)
        self.assertEqual(result['status'], 'native_analysis_backend_incomplete')
        self.assertEqual(result['execution_policy'], 'native_only')
        self.assertFalse(result['ui_input_used'])
        self.assertFalse(result['visible_ui'])
        self.assertFalse(result['analysis_complete'])
        acquire.assert_not_called()
        self.copy_revision.assert_not_called()
        self.activate.assert_not_called()
        self.runner.assert_not_called()

    def test_prepare_only_stops_after_verified_worker_without_solver_chain(self):
        state = self.execute()
        self.assertEqual(state['status'], 'native_analysis_prepared_waiting_main_application')
        self.assertTrue(state['native_analysis_prepared'])
        self.assertTrue(state['job_context_restored'])
        self.assertFalse(state['native_output_ready'])
        self.assertFalse(state['native_solver_finished'])
        self.assertFalse(state['analysis_complete'])
        self.assertEqual([c.args[2] for c in self.worker.call_args_list], ['apply_cases', 'read', 'prepare_analysis', 'read'])
        self.assertEqual(len(self.runner.call_args_list), 1)
        readback = json.loads((self.job/'native-load-cases.json').read_text())
        prepared = json.loads((self.job/'execution-preparation.json').read_text())
        self.assertEqual(readback['schema'], 'caesar-native-load-cases/1')
        self.assertTrue(readback['readback_after_prepare_in_new_process'])
        self.assertEqual(readback['unknown_fields'], [])
        self.assertEqual(readback['input_fingerprint']['MODEL._J'], hashlib.sha256((self.job/'MODEL._J').read_bytes()).hexdigest())
        self.assertEqual(len(readback['raw_cases'][0]), 20)
        self.assertEqual(prepared['schema'], 'caesar-execution-preparation/1')
        self.assertEqual(prepared['cases'], readback['cases'])
        self.assertEqual(prepared['field_provenance'][0]['fields']['name'], 'this_run_native_recommendation_or_constructor_default')
        self.assertEqual(self.guard_depth, 0)
        self.assert_locks(False)

    def test_parent_exit_zero_without_confirmed_tree_retains_guards_context_and_locks(self):
        self.runner.side_effect = lambda *a, **k: self.process(process_tree_exit_confirmed=False, owned_processes_remaining=1)
        state = self.execute()
        self.assertEqual(state['status'], 'native_analysis_indeterminate')
        self.assertTrue(state['source_guards_retained'])
        self.assertGreater(self.guard_depth, 0)
        self.restore.assert_not_called()
        self.worker.assert_not_called()
        self.assert_locks(True)

    def test_worker_success_flag_cannot_hide_live_child(self):
        def live_worker(*args, **kwargs):
            record = self.worker_result(*args, **kwargs)
            record['process'] = self.process(status='indeterminate', process_tree_exit_confirmed=False,
                                             owned_processes_remaining=None)
            return record
        self.worker.side_effect = live_worker
        state = self.execute()
        self.assertEqual(state['status'], 'native_analysis_indeterminate')
        self.assertEqual(self.worker.call_count, 1)
        self.restore.assert_not_called()
        self.assert_locks(True)

    def test_timed_out_tree_with_parent_exit_zero_is_failure_after_confirmed_exit(self):
        self.runner.side_effect = lambda *a, **k: self.process(status='timed_out', exit_code=0, timed_out=True)
        state = self.execute()
        self.assertEqual(state['status'], 'native_analysis_failed')
        self.assertFalse(state['native_output_ready'])
        self.restore.assert_called_once()
        self.assertEqual(self.guard_depth, 0)
        self.assert_locks(False)

    def test_unexpected_runner_exception_does_not_prove_child_exit(self):
        self.runner.side_effect = RuntimeError('unexpected wait failure')
        state = self.execute()
        self.assertEqual(state['status'], 'native_analysis_indeterminate')
        self.restore.assert_not_called()
        self.assert_locks(True)

    def test_unconfirmed_compiler_is_before_context_activation(self):
        error = RuntimeError('compile process unresolved')
        error.process = self.process(status='indeterminate', process_tree_exit_confirmed=False,
                                     owned_processes_remaining=None)
        self.build.side_effect = error
        state = self.execute()
        self.assertEqual(state['status'], 'native_analysis_indeterminate')
        self.activate.assert_not_called()
        self.restore.assert_not_called()
        self.runner.assert_not_called()
        self.assert_locks(True)

    def activation_error(self, manual):
        return analysis.native_job_context.NativeJobContextError('partial activation', {
            'schema': analysis.native_job_context.SCHEMA,
            'status': 'manual_recovery_required' if manual else 'activation_failed',
            'manual_recovery_required': manual, 'original_values': {'fixture': 'must survive'},
            'restoration_status': 'manual_recovery_required' if manual else 'restored'})

    def test_activation_partial_failure_persists_credentials_and_retains_lease(self):
        self.activate.side_effect = self.activation_error(True)
        state = self.execute()
        self.assertEqual(state['status'], 'native_analysis_manual_recovery_required')
        stored = json.loads((self.job/'native-job-context.json').read_text())
        self.assertEqual(stored['original_values'], {'fixture': 'must survive'})
        self.assertFalse(state['job_context_restored'])
        self.restore.assert_not_called()
        self.assert_locks(True)

    def test_activation_rolled_back_failure_releases_without_second_restore(self):
        self.activate.side_effect = self.activation_error(False)
        state = self.execute()
        self.assertEqual(state['status'], 'native_analysis_failed')
        self.assertTrue(state['job_context_restored'])
        self.restore.assert_not_called()
        self.runner.assert_not_called()
        self.assert_locks(False)

    def test_restore_exception_retains_all_recovery_ownership(self):
        self.restore.side_effect = RuntimeError('restore failed unexpectedly')
        state = self.execute()
        self.assertEqual(state['status'], 'native_analysis_manual_recovery_required')
        self.assertFalse(state['native_analysis_prepared'])
        self.assertIn('context_recovery_transaction', state)
        self.assert_locks(True)
        self.assertNotIn(str(self.job), analysis._RUNNING)

    def test_context_evidence_write_failure_does_not_skip_proven_restore_and_release(self):
        original = analysis._save
        def save(path, value):
            if path.name == 'native-job-context.json' and value.get('status') == 'restored':
                raise OSError('read-only evidence destination')
            return original(path, value)
        with patch.object(analysis, '_save', side_effect=save):
            state = self.execute()
        self.assertTrue(state['job_context_restored'])
        self.assertEqual(state['status'], 'native_analysis_evidence_persistence_failed')
        self.assertFalse(state['native_analysis_prepared'])
        self.assertNotIn(str(self.job), analysis._RUNNING)
        self.assert_locks(False)

    def test_final_state_write_failure_is_pollable_and_does_not_leak_clean_lease(self):
        original = analysis._save
        def save(path, value):
            if path.name == analysis.STATE_FILE and value.get('finished_at'):
                raise OSError('disk full')
            return original(path, value)
        with patch.object(analysis, '_save', side_effect=save):
            state = self.execute()
        polled = analysis.poll_analysis(self.job)
        self.assertEqual(polled['status'], 'native_analysis_evidence_persistence_failed')
        self.assertIn('state_persistence_error', polled)
        self.assertFalse(polled['native_analysis_prepared'])
        self.assertFalse(polled['native_output_ready'])
        self.assert_locks(False)
        self.assertNotIn(str(self.job), analysis._RUNNING)

    def test_changed_execution_copy_stops_before_any_vendor_boundary(self):
        (self.job/'model.cii').write_text('changed after preparation')
        state = self.execute()
        self.assertEqual(state['status'], 'native_analysis_failed')
        self.activate.assert_not_called()
        self.build.assert_not_called()
        self.runner.assert_not_called()
        self.assert_locks(False)

    def test_wrong_profile_blocks_before_compiler_context_and_pierck(self):
        self.profile.return_value = {'verified': False, 'failures': ['wrong installed build']}
        state = self.execute()
        self.assertEqual(state['status'], 'native_analysis_failed')
        self.build.assert_not_called()
        self.activate.assert_not_called()
        self.runner.assert_not_called()
        self.assert_locks(False)

    def test_worker_rechecks_copied_preflight_before_context_or_native(self):
        self.preflight.side_effect = ValueError('copied physical inputs do not match cards')
        state = self.execute()
        self.assertEqual(state['status'], 'native_analysis_failed')
        self.activate.assert_not_called()
        self.build.assert_not_called()
        self.assert_locks(False)

    def test_prepare_only_rejects_native_a_changed_by_case_worker(self):
        def mutate_a(*args, **kwargs):
            record = self.worker_result(*args, **kwargs)
            if args[2] == 'prepare_analysis':
                (self.job/'MODEL._A').write_bytes(b'unexpectedly changed physical input')
            return record
        self.worker.side_effect = mutate_a
        state = self.execute()
        self.assertEqual(state['status'], 'native_analysis_failed')
        self.assertFalse(state['native_analysis_prepared'])
        self.assert_locks(False)

    def test_prepare_only_requires_all_twenty_fields_to_survive_final_new_process_read(self):
        reads = 0
        def changed_final_read(*args, **kwargs):
            nonlocal reads
            record = self.worker_result(*args, **kwargs)
            if args[2] == 'read':
                reads += 1
                if reads == 2:
                    record['result']['cases'][0]['name'] = 'changed unrequested field'
            return record
        self.worker.side_effect = changed_final_read
        state = self.execute()
        self.assertEqual(state['status'], 'native_analysis_failed')
        self.assertFalse(state['native_analysis_prepared'])
        self.assertFalse((self.job/'native-load-cases.json').exists())
        self.assert_locks(False)

    def test_unconfirmed_final_reader_retains_context_and_does_not_write_prepared_proof(self):
        reads = 0
        def live_final_read(*args, **kwargs):
            nonlocal reads
            record = self.worker_result(*args, **kwargs)
            if args[2] == 'read':
                reads += 1
                if reads == 2:
                    record['process'] = self.process(process_tree_exit_confirmed=False, owned_processes_remaining=1)
            return record
        self.worker.side_effect = live_final_read
        state = self.execute()
        self.assertEqual(state['status'], 'native_analysis_indeterminate')
        self.assertFalse(state['native_analysis_prepared'])
        self.assertFalse((self.job/'execution-preparation.json').exists())
        self.restore.assert_not_called()
        self.assert_locks(True)

    def test_gui_failure_never_falls_back_to_independent_pierck_or_solver(self):
        self.gui.side_effect = RuntimeError('unexpected GUI controller failure')
        state = self.execute(prepare_only=False)
        self.assertEqual(state['status'], 'native_analysis_indeterminate')
        self.runner.assert_not_called()
        self.worker.assert_not_called()
        self.assertFalse(state['native_output_ready'])
        self.assert_locks(True)

    def geometry_failure(self):
        return analysis._GeometryUnverified(
            {'static_valid': True, 'document_cards_match': True, 'source_native_rigids': {'verified': True}},
            {'verified': False, 'reason': 'unknown origin without fresh execution echo'})

    def test_exact_native_a_can_inherit_freshly_rechecked_guarded_source_geometry(self):
        (self.source/'MODEL.NTXT').write_text('source echo fixture, never copied')
        source_check = {'source_native_geometry': {'verified': True, 'origin_source': 'same_generation_NTXT_explicit_zero'}}
        self.preflight.side_effect = [self.geometry_failure(), source_check]
        state = self.execute()
        self.assertEqual(state['status'], 'native_analysis_prepared_waiting_main_application')
        proof = state['execution_preflight']['geometry_evidence_transfer']
        self.assertTrue(proof['inherited_identical_input'])
        self.assertFalse(proof['fresh_execution_echo'])
        self.assertEqual(proof['source_a']['sha256'], proof['target_a']['sha256'])
        self.assertFalse((self.job/'MODEL.NTXT').exists())
        self.assertEqual(self.preflight.call_args_list[1].args[0], self.source)
        self.assert_locks(False)

    def test_geometry_inheritance_rejects_changed_source_native_a(self):
        (self.source/'MODEL.NTXT').write_text('source echo fixture')
        (self.source/'MODEL._A').write_bytes(b'different source physical input')
        self.preflight.side_effect = self.geometry_failure()
        state = self.execute()
        self.assertEqual(state['status'], 'native_analysis_failed')
        self.activate.assert_not_called()
        self.runner.assert_not_called()
        self.assert_locks(False)

    def test_geometry_inheritance_requires_real_source_echo_and_current_recheck(self):
        self.preflight.side_effect = self.geometry_failure()
        state = self.execute()
        self.assertEqual(state['status'], 'native_analysis_failed')
        self.assertEqual(self.preflight.call_count, 1)
        self.activate.assert_not_called()
        self.assert_locks(False)

    def test_dead_tracked_thread_is_not_reported_as_running(self):
        state = {'schema': analysis.SCHEMA, 'job': str(self.job), 'status': 'native_solver_running',
                 'native_output_ready': True, 'analysis_complete': True}
        (self.job/analysis.STATE_FILE).write_text(json.dumps(state))
        analysis._RUNNING[str(self.job)] = FakeThread()
        polled = analysis.poll_analysis(self.job)
        self.assertEqual(polled['status'], 'native_analysis_indeterminate')
        self.assertFalse(polled['native_output_ready'])
        self.assertFalse(polled['analysis_complete'])

    def test_preflight_and_copy_share_source_lock_and_read_guard(self):
        def preflight(*args):
            self.assertTrue((self.root/'native-operation.lock').exists())
            self.assertTrue((self.source/'native-operation.lock').exists())
            self.assertGreater(self.guard_depth, 0)
            return {'static_valid': True}
        self.preflight.side_effect = preflight
        with patch.object(analysis.threading, 'Thread', side_effect=lambda **kw: FakeThread(**kw)):
            result = analysis.prepare_analysis(self.source)
        self.assertEqual(result['status'], 'native_analysis_starting')
        self.assertTrue(result['prepare_only'])
        # 模拟线程不执行target；测试清理时只释放它自己的lease。
        self.leases.append(json.loads((self.job/'native-operation.lock').read_text()))

    def test_identify_task_failure_after_execution_acquire_releases_both_locks(self):
        with patch.object(analysis.job_store, 'identify_task', side_effect=ValueError('bad task metadata')):
            result = analysis.prepare_analysis(self.source)
        self.assertEqual(result['status'], 'native_analysis_preparation_failed')
        self.assert_locks(False)

    def test_thread_start_failure_persists_terminal_state_and_releases(self):
        class CannotStart(FakeThread):
            def start(self):
                raise RuntimeError('cannot start thread')
        with patch.object(analysis.threading, 'Thread', side_effect=lambda **kw: CannotStart(**kw)):
            result = analysis.prepare_analysis(self.source)
        self.assertEqual(result['status'], 'native_analysis_preparation_failed')
        polled = analysis.poll_analysis(self.job)
        self.assertEqual(polled['status'], 'native_analysis_start_failed')
        self.assertFalse(polled['lock_retained'])
        self.assert_locks(False)

    def test_start_response_is_frozen_before_background_mutation(self):
        class MutatingThread(FakeThread):
            def start(self):
                super().start()
                self.kwargs['args'][3].update(status='changed-in-worker', native_output_ready=True)
        with patch.object(analysis.threading, 'Thread', side_effect=lambda **kw: MutatingThread(**kw)):
            result = analysis.prepare_analysis(self.source)
        self.assertEqual(result['status'], 'native_analysis_starting')
        self.assertFalse(result['native_output_ready'])
        self.leases.append(json.loads((self.job/'native-operation.lock').read_text()))

    def test_successful_mock_full_chain_still_never_claims_engineering_verification(self):
        old_a = self.expected['MODEL._A']
        state = self.execute(prepare_only=False)
        self.assertEqual(state['status'], 'native_analysis_finished')
        self.assertTrue(state['native_output_ready'])
        self.assertNotEqual(state['gui_input_bindings']['MODEL._A']['sha256'], old_a)
        self.assertTrue(state['ui_input_used'])
        self.assertTrue(state['visible_ui'])
        self.assertFalse(state['analysis_complete'])
        self.assertFalse(state['stress_analysis_verified'])
        self.assertFalse(state['ready_for_engineering_use'])
        self.assertTrue(state['job_context_restored'])
        self.assertEqual(self.preflight.call_count, 2)
        self.activate.assert_called_once()
        self.gui.assert_called_once()
        self.build.assert_not_called()
        self.runner.assert_not_called()
        self.worker.assert_not_called()
        proof = json.loads((self.job/'native-load-cases.json').read_text())
        self.assertTrue(proof['readback_after_gui_solve_in_new_process'])
        self.assertEqual(proof['input_fingerprint']['MODEL._A'], state['gui_input_bindings']['MODEL._A']['sha256'])
        self.assert_locks(False)

    def test_gui_live_tree_cannot_claim_success_despite_fresh_output(self):
        def live(*args):
            result = self.gui_result(*args)
            result['process'].update(process_tree_exit_confirmed=False, owned_processes_remaining=1)
            return result
        self.gui.side_effect = live
        state = self.execute(prepare_only=False)
        self.assertEqual(state['status'], 'native_analysis_indeterminate')
        self.restore.assert_not_called()
        self.assertFalse(state['native_output_ready'])
        self.assert_locks(True)

    def test_gui_timed_out_parent_exit_zero_is_not_success(self):
        def timed_out(*args):
            result = self.gui_result(*args)
            result['process'].update(status='timed_out', exit_code=0)
            return result
        self.gui.side_effect = timed_out
        state = self.execute(prepare_only=False)
        self.assertEqual(state['status'], 'native_analysis_failed')
        self.assertFalse(state['native_output_ready'])
        self.restore.assert_called_once()
        self.assert_locks(False)

    def test_gui_cannot_mutate_frozen_cards_even_with_matching_new_binding(self):
        def changed_cards(*args):
            (self.job/'cards.json').write_text('{"schema":"caesar-network/2","changed":true}')
            return self.gui_result(*args)
        self.gui.side_effect = changed_cards
        state = self.execute(prepare_only=False)
        self.assertEqual(state['status'], 'native_analysis_failed')
        self.assertFalse(state['native_output_ready'])
        self.assert_locks(False)

    def test_gui_binding_must_match_current_normalized_input(self):
        def stale_binding(*args):
            result = self.gui_result(*args)
            result['result']['input_bindings']['MODEL._A']['sha256'] = '0'*64
            return result
        self.gui.side_effect = stale_binding
        state = self.execute(prepare_only=False)
        self.assertEqual(state['status'], 'native_analysis_failed')
        self.assertFalse(state['native_output_ready'])
        self.assert_locks(False)

    def test_gui_postsolve_ntxt_mismatch_rejects_existing_new_p(self):
        self.echo.return_value = {'mapped_fields_match': False}
        state = self.execute(prepare_only=False)
        self.assertEqual(state['status'], 'native_analysis_failed')
        self.assertIn('native_output_observed', state)
        self.assertFalse(state['native_output_ready'])
        self.assert_locks(False)

    def test_gui_requires_current_complete_twenty_field_readback(self):
        def incomplete(*args):
            result = self.gui_result(*args)
            del result['result']['cases'][0]['name']
            return result
        self.gui.side_effect = incomplete
        state = self.execute(prepare_only=False)
        self.assertEqual(state['status'], 'native_analysis_failed')
        self.assertFalse(state['native_output_ready'])
        self.assert_locks(False)

    def test_gui_existing_p_is_rejected_before_activation_or_ui(self):
        (self.job/'MODEL._P').write_bytes(b'old output')
        state = self.execute(prepare_only=False)
        self.assertEqual(state['status'], 'native_analysis_failed')
        self.activate.assert_not_called()
        self.gui.assert_not_called()
        self.assert_locks(False)

    def test_gui_stale_result_timestamp_is_not_fresh_output(self):
        def stale(*args):
            result = self.gui_result(*args)
            old = result['result']['analysis_started_epoch_ns']-1_000_000_000
            os.utime(self.job/'MODEL._P', ns=(old, old))
            result['result']['native_result_fingerprint'] = analysis._fingerprint(self.job/'MODEL._P')
            return result
        self.gui.side_effect = stale
        state = self.execute(prepare_only=False)
        self.assertEqual(state['status'], 'native_analysis_failed')
        self.assertFalse(state['native_output_ready'])
        self.assert_locks(False)

    def test_gui_wrong_job_result_is_rejected(self):
        def wrong_job(*args):
            result = self.gui_result(*args)
            result['result']['job'] = str(self.source)
            return result
        self.gui.side_effect = wrong_job
        state = self.execute(prepare_only=False)
        self.assertEqual(state['status'], 'native_analysis_failed')
        self.assertFalse(state['native_output_ready'])
        self.assert_locks(False)

    def test_gui_availability_is_rechecked_before_context_activation(self):
        self.gui_availability.return_value = {'verified': False, 'message': 'desktop disappeared'}
        state = self.execute(prepare_only=False)
        self.assertEqual(state['status'], 'native_analysis_gui_unavailable')
        self.activate.assert_not_called()
        self.gui.assert_not_called()
        self.assert_locks(False)


if __name__ == '__main__':
    unittest.main()
