"""无界面求解后端状态机：所有Popen均被mock，绝不启动本机应用。"""

import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import native_backend


class NativeBackendTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='caesar-native-backend-test-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.job = self.root / 'jobs' / 'trial'
        self.job.mkdir(parents=True)
        (self.job / 'cards.json').write_text('{}', encoding='utf-8')
        (self.job / 'model.cii').write_text('test fixture', encoding='ascii')
        self.executable = self.root / 'installer-worker.exe'
        # 空白占位文件只通过路径校验；Popen从未真实执行。
        self.executable.write_bytes(b'never execute this fixture')
        root_patch = patch.object(native_backend.adapter, 'ROOT', self.root)
        root_patch.start()
        self.addCleanup(root_patch.stop)
        self.process = Mock()
        self.process.pid = 12345
        self.process.poll.return_value = None
        spawn_patch = patch.object(native_backend.subprocess, 'Popen', return_value=self.process)
        self.spawn = spawn_patch.start()
        self.addCleanup(spawn_patch.stop)
        native_backend._RUNNING.clear()
        self.addCleanup(self.clear_registry)

    def clear_registry(self):
        for record in native_backend._RUNNING.values():
            record['log'].close()
        native_backend._RUNNING.clear()

    def settings(self, **changes):
        analysis = {'command': [str(self.executable), '--job', '{job_dir}', '--model={model}', '{cii}'],
                    'timeout_seconds': 60}
        analysis.update(changes)
        return {'analysis': analysis}

    def start(self, **changes):
        return native_backend.start_analysis(str(self.job), self.settings(**changes))

    def assert_shared_locks(self, present):
        for location in (self.root, self.job):
            with self.subTest(lock=str(location / 'native-operation.lock')):
                self.assertEqual((location / 'native-operation.lock').exists(), present)

    def fresh_outputs(self, started_ns, **content):
        for i, name in enumerate(('MODEL.NTXT', 'MODEL.OUT')):
            path = self.job / name
            path.write_text(content.get(name, 'new native output ' + name), encoding='utf-8')
            stamp = started_ns + (i + 1) * 100_000_000
            os.utime(path, ns=(stamp, stamp))

    def test_missing_command_is_explicitly_unconfigured_and_does_not_spawn(self):
        state = native_backend.start_analysis(str(self.job), {})
        self.assertEqual(state['status'], 'native_solver_not_configured')
        self.assertFalse(state['native_output_ready'])
        self.assertFalse(state['backend_verified'])
        self.spawn.assert_not_called()
        self.assertFalse((self.root / 'analysis-backend.lock').exists())
        self.assert_shared_locks(False)
        self.assertEqual(native_backend.poll_analysis(str(self.job))['status'], 'native_solver_not_configured')

    def test_missing_command_does_not_acquire_a_shared_native_lease(self):
        with patch.object(native_backend.native_operations, 'acquire') as acquire:
            state = native_backend.start_analysis(str(self.job), {})
        self.assertEqual(state['status'], 'native_solver_not_configured')
        acquire.assert_not_called()
        self.spawn.assert_not_called()

    def test_changed_input_invalidates_fresh_outputs(self):
        state=self.start()
        self.assertIn('cards.json',state['input_fingerprint'])
        self.fresh_outputs(state['started_epoch_ns'])
        (self.job/'model.cii').write_text('changed input after start',encoding='ascii')
        self.process.poll.return_value=0
        result=native_backend.poll_analysis(str(self.job))
        self.assertFalse(result['native_output_ready'])
        self.assertFalse(result['output_evidence']['input_unchanged'])
        proof=json.loads((self.job/'analysis-proof.json').read_text(encoding='utf-8'))
        self.assertEqual(proof['input_fingerprint'],state['input_fingerprint'])

    def test_not_started_and_outside_job_are_distinguished(self):
        self.assertEqual(native_backend.poll_analysis(str(self.job))['status'], 'native_solver_not_started')
        external = self.root / 'external'
        external.mkdir()
        (external / 'cards.json').write_text('{}')
        with self.assertRaises(ValueError):
            native_backend.start_analysis(str(external), {})
        with self.assertRaises(ValueError):
            native_backend.poll_analysis(str(external))

    def test_invalid_command_forms_do_not_spawn(self):
        bad_commands = ['worker.exe --model model.C2', ['relative.exe'], [str(self.executable.with_suffix('.bat'))],
                        [str(self.root / 'missing.exe')], [str(self.executable), 1]]
        for command in bad_commands:
            with self.subTest(command=command):
                state = native_backend.start_analysis(str(self.job), {'analysis': {'command': command}})
                self.assertEqual(state['status'], 'native_solver_configuration_error')
                self.assertFalse(state['native_output_ready'])
        self.spawn.assert_not_called()

    def test_invalid_timeout_does_not_spawn(self):
        for value in (0, -1, float('nan'), float('inf'), True, 90000):
            with self.subTest(timeout=value):
                self.assertEqual(self.start(timeout_seconds=value)['status'], 'native_solver_configuration_error')
        self.spawn.assert_not_called()

    def test_start_is_async_argv_only_hidden_on_windows_and_substitutes_paths(self):
        state = self.start(backend_verified=True)
        self.assertEqual(state['status'], 'native_solver_running')
        self.assertEqual(state['pid'], 12345)
        self.assertTrue(state['backend_verified'])
        argv, kwargs = self.spawn.call_args
        command = argv[0]
        self.assertEqual(command[0], str(self.executable.resolve()))
        self.assertEqual(command[2], str(self.job))
        self.assertEqual(command[3], '--model=' + str(self.job / 'model.C2'))
        self.assertEqual(command[4], str(self.job / 'model.cii'))
        self.assertIs(kwargs['shell'], False)
        self.assertEqual(kwargs['cwd'], str(self.job))
        self.assertEqual(kwargs['stderr'], native_backend.subprocess.STDOUT)
        if os.name == 'nt':
            self.assertEqual(kwargs['startupinfo'].wShowWindow, native_backend.subprocess.SW_HIDE)
            self.assertEqual(kwargs['creationflags'], native_backend.subprocess.CREATE_NO_WINDOW)
        self.process.wait.assert_not_called()
        self.assertTrue((self.job / 'native-solver.log').is_file())
        self.assertTrue((self.root / 'analysis-backend.lock').exists())
        self.assert_shared_locks(True)
        lease = native_backend._RUNNING[str(self.job)]['native_operation_lease']
        self.assertEqual(lease['operation'], 'legacy_cli_analysis')
        self.assertEqual(json.loads((self.root / 'native-operation.lock').read_text(encoding='utf-8'))['token'], lease['token'])
        # 共用helper本身尊重旧锁；成功启动也证明取得lease没有递归卡住旧入口。
        with self.assertRaises(native_backend.native_operations.NativeOperationBusy):
            native_backend.native_operations.acquire(self.job, 'model_import')

    def test_unpacked_native_model_is_used_when_no_c2_exists(self):
        (self.job / 'MODEL._A').write_bytes(b'native input')
        state = self.start()
        self.assertIn('--model=' + str(self.job / 'MODEL._A'), state['command'])

    def test_string_verified_flag_cannot_masquerade_as_verified_backend(self):
        state = self.start(backend_verified='false')
        self.assertFalse(state['backend_verified'])

    def test_exit_zero_without_both_outputs_is_failure(self):
        state = self.start()
        self.process.poll.return_value = 0
        self.fresh_outputs(state['started_epoch_ns'])
        (self.job / 'MODEL.OUT').unlink()
        result = native_backend.poll_analysis(str(self.job))
        self.assertEqual(result['status'], 'native_solver_missing_outputs')
        self.assertFalse(result['native_output_ready'])
        self.assertFalse((self.root / 'analysis-backend.lock').exists())
        self.assert_shared_locks(False)
        self.assertTrue((self.job / 'analysis-proof.json').is_file())

    def test_empty_and_old_outputs_do_not_count_as_new_analysis(self):
        for name in ('MODEL.NTXT', 'MODEL.OUT'):
            path = self.job / name
            path.write_text('old result')
            old = time.time_ns() - 10_000_000_000
            os.utime(path, ns=(old, old))
        state = self.start()
        self.process.poll.return_value = 0
        result = native_backend.poll_analysis(str(self.job))
        self.assertEqual(result['status'], 'native_solver_missing_outputs')
        self.assertFalse(result['output_evidence']['all_fresh'])
        self.assertIn('启动前', ' '.join(result['output_evidence']['files']['MODEL.OUT']['reasons']))

    def test_future_timestamp_on_unchanged_baseline_is_not_accepted(self):
        stamp = time.time_ns() + 10_000_000_000
        for name in ('MODEL.NTXT', 'MODEL.OUT'):
            path = self.job / name
            path.write_text('old future-dated result')
            os.utime(path, ns=(stamp, stamp))
        self.start()
        self.process.poll.return_value = 0
        result = native_backend.poll_analysis(str(self.job))
        self.assertEqual(result['status'], 'native_solver_missing_outputs')
        self.assertFalse(result['native_output_ready'])

    def test_only_exit_zero_and_fresh_nonempty_changed_outputs_become_ready(self):
        state = self.start()
        self.fresh_outputs(state['started_epoch_ns'])
        self.process.poll.return_value = 0
        result = native_backend.poll_analysis(str(self.job))
        self.assertEqual(result['status'], 'native_output_ready')
        self.assertTrue(result['native_output_ready'])
        self.assertFalse(result['stress_analysis_verified'])
        self.assertFalse(result['ready_for_engineering_use'])
        proof = json.loads((self.job / 'analysis-proof.json').read_text(encoding='utf-8'))
        self.assertTrue(proof['native_output_ready'])
        self.assertEqual(proof['exit_code'], 0)
        self.assertFalse((self.root / 'analysis-backend.lock').exists())
        self.assert_shared_locks(False)
        self.assertEqual(native_backend.poll_analysis(str(self.job))['status'], 'native_output_ready')

    def test_nonzero_exit_does_not_claim_success_even_with_new_files(self):
        state = self.start()
        self.fresh_outputs(state['started_epoch_ns'])
        self.process.poll.return_value = 9
        result = native_backend.poll_analysis(str(self.job))
        self.assertEqual(result['status'], 'native_solver_failed')
        self.assertFalse(result['native_output_ready'])
        self.assertEqual(result['exit_code'], 9)
        self.assert_shared_locks(False)

    def test_empty_fresh_output_is_not_ready(self):
        state = self.start()
        self.fresh_outputs(state['started_epoch_ns'], **{'MODEL.OUT': ''})
        self.process.poll.return_value = 0
        result = native_backend.poll_analysis(str(self.job))
        self.assertEqual(result['status'], 'native_solver_missing_outputs')
        self.assertIn('文件为空', result['output_evidence']['files']['MODEL.OUT']['reasons'])

    def test_running_process_with_new_outputs_is_still_not_finished(self):
        state = self.start()
        self.fresh_outputs(state['started_epoch_ns'])
        result = native_backend.poll_analysis(str(self.job))
        self.assertEqual(result['status'], 'native_solver_running')
        self.assertFalse(result['native_output_ready'])
        self.assertTrue((self.root / 'analysis-backend.lock').exists())
        self.assert_shared_locks(True)

    def test_ready_output_modified_after_completion_requires_new_review(self):
        state = self.start()
        self.fresh_outputs(state['started_epoch_ns'])
        self.process.poll.return_value = 0
        native_backend.poll_analysis(str(self.job))
        (self.job / 'MODEL.OUT').write_text('replacement output from another analysis')
        result = native_backend.poll_analysis(str(self.job))
        self.assertEqual(result['status'], 'native_solver_outputs_changed')
        self.assertFalse(result['native_output_ready'])

    def test_finished_registered_job_is_reaped_before_starting_another(self):
        state = self.start()
        self.fresh_outputs(state['started_epoch_ns'])
        second = self.root / 'jobs' / 'second'
        second.mkdir()
        (second / 'cards.json').write_text('{}')
        self.process.poll.return_value = 0
        result = native_backend.start_analysis(str(second), self.settings())
        self.assertEqual(result['status'], 'native_solver_running')
        self.assertEqual(self.spawn.call_count, 2)
        previous = json.loads((self.job / 'analysis-process.json').read_text(encoding='utf-8'))
        self.assertEqual(previous['status'], 'native_output_ready')

    def test_repeated_start_does_not_launch_another_process(self):
        first = self.start()
        second = self.start()
        self.assertEqual(first['run_token'], second['run_token'])
        self.assertEqual(second['status'], 'native_solver_running')
        self.assertEqual(self.spawn.call_count, 1)

    def test_project_lock_rejects_concurrent_jobs(self):
        self.start()
        second = self.root / 'jobs' / 'second'
        second.mkdir()
        (second / 'cards.json').write_text('{}')
        state = native_backend.start_analysis(str(second), self.settings())
        self.assertEqual(state['status'], 'native_solver_busy')
        self.assertEqual(self.spawn.call_count, 1)

    def test_shared_native_operation_prevents_legacy_launch_without_stealing_its_lease(self):
        lease = native_backend.native_operations.acquire(self.job, 'model_import')
        self.addCleanup(native_backend.native_operations.release, lease)
        state = self.start()
        self.assertEqual(state['status'], 'native_solver_busy')
        self.spawn.assert_not_called()
        self.assert_shared_locks(True)
        for key in ('root_lock', 'job_lock'):
            self.assertEqual(json.loads(Path(lease[key]).read_text(encoding='utf-8'))['token'], lease['token'])
        self.assertFalse((self.root / 'analysis-backend.lock').exists())

    def test_unknown_job_operation_lock_is_preserved_and_partial_shared_lease_is_released(self):
        lock = self.job / 'native-operation.lock'
        lock.write_text('unknown operation, requires review', encoding='utf-8')
        state = self.start()
        self.assertEqual(state['status'], 'native_solver_busy')
        self.spawn.assert_not_called()
        self.assertEqual(lock.read_text(encoding='utf-8'), 'unknown operation, requires review')
        self.assertFalse((self.root / 'native-operation.lock').exists())
        self.assertFalse((self.root / 'analysis-backend.lock').exists())

    def test_unknown_legacy_lock_prevents_shared_acquisition_and_is_not_stolen(self):
        lock = self.root / 'analysis-backend.lock'
        lock.write_text('unknown legacy owner', encoding='utf-8')
        state = self.start()
        self.assertEqual(state['status'], 'native_solver_busy')
        self.spawn.assert_not_called()
        self.assertEqual(lock.read_text(encoding='utf-8'), 'unknown legacy owner')
        self.assert_shared_locks(False)

    def test_legacy_lock_race_after_shared_acquisition_releases_only_our_shared_lease(self):
        acquire = native_backend.native_operations.acquire
        lock = self.root / 'analysis-backend.lock'

        def competing_legacy_lock(job, operation):
            lease = acquire(job, operation)
            lock.write_text('{"token":"foreign-owner"}', encoding='utf-8')
            return lease

        with patch.object(native_backend.native_operations, 'acquire', side_effect=competing_legacy_lock):
            state = self.start()
        self.assertEqual(state['status'], 'native_solver_busy')
        self.spawn.assert_not_called()
        self.assertEqual(lock.read_text(encoding='utf-8'), '{"token":"foreign-owner"}')
        self.assert_shared_locks(False)

    def test_legacy_lock_creation_failure_releases_shared_lease_without_launching(self):
        original_open = os.open

        def fail_legacy_lock(path, *args, **kwargs):
            if Path(path) == self.root / 'analysis-backend.lock':
                raise PermissionError('mock cannot create legacy lock')
            return original_open(path, *args, **kwargs)

        with patch.object(native_backend.os, 'open', side_effect=fail_legacy_lock):
            state = self.start()
        self.assertEqual(state['status'], 'native_solver_launch_failed')
        self.spawn.assert_not_called()
        self.assertFalse((self.root / 'analysis-backend.lock').exists())
        self.assert_shared_locks(False)

    def test_postlaunch_persistence_failure_keeps_both_locks_until_process_exit(self):
        original_save = native_backend._save

        def fail_pid_save(path, state):
            if path.name == 'analysis-process.json' and state.get('pid') == self.process.pid:
                raise OSError('mock state persistence failed after launch')
            return original_save(path, state)

        with patch.object(native_backend, '_save', side_effect=fail_pid_save):
            state = self.start()
        self.assertEqual(state['status'], 'native_solver_indeterminate')
        self.spawn.assert_called_once()
        self.assertTrue((self.root / 'analysis-backend.lock').exists())
        self.assert_shared_locks(True)
        self.assertIn(str(self.job), native_backend._RUNNING)
        self.process.poll.return_value = 0
        native_backend.poll_analysis(str(self.job))
        self.assertFalse((self.root / 'analysis-backend.lock').exists())
        self.assert_shared_locks(False)

    def test_finished_process_releases_locks_even_if_proof_cannot_be_saved(self):
        self.start()
        record = native_backend._RUNNING[str(self.job)]
        self.process.poll.return_value = 0
        original_save = native_backend._save

        def fail_proof(path, state):
            if path.name == 'analysis-proof.json':
                raise OSError('mock cannot save finished proof')
            return original_save(path, state)

        with patch.object(native_backend, '_save', side_effect=fail_proof):
            with self.assertRaisesRegex(OSError, 'finished proof'):
                native_backend.poll_analysis(str(self.job))
        self.assertTrue(record['log'].closed)
        self.assertNotIn(str(self.job), native_backend._RUNNING)
        self.assertFalse((self.root / 'analysis-backend.lock').exists())
        self.assert_shared_locks(False)

    def test_finished_process_releases_locks_when_output_evidence_cannot_be_read(self):
        self.start()
        record = native_backend._RUNNING[str(self.job)]
        self.process.poll.return_value = 0
        with patch.object(native_backend, '_evidence', side_effect=OSError('mock output read failed')):
            with self.assertRaisesRegex(OSError, 'output read failed'):
                native_backend.poll_analysis(str(self.job))
        self.assertTrue(record['log'].closed)
        self.assertNotIn(str(self.job), native_backend._RUNNING)
        self.assertFalse((self.root / 'analysis-backend.lock').exists())
        self.assert_shared_locks(False)

    def test_finish_preserves_a_replaced_shared_lock_owned_by_another_operation(self):
        self.start()
        lock = self.root / 'native-operation.lock'
        lock.write_text('{"token":"another-operation"}', encoding='utf-8')
        self.process.poll.return_value = 0
        native_backend.poll_analysis(str(self.job))
        self.assertEqual(lock.read_text(encoding='utf-8'), '{"token":"another-operation"}')
        self.assertFalse((self.job / 'native-operation.lock').exists())
        self.assertFalse((self.root / 'analysis-backend.lock').exists())

    def test_unknown_legacy_replacement_is_preserved_without_leaking_shared_lease(self):
        self.start()
        lock = self.root / 'analysis-backend.lock'
        lock.write_text('[]', encoding='utf-8')
        self.process.poll.return_value = 0
        native_backend.poll_analysis(str(self.job))
        self.assertEqual(lock.read_text(encoding='utf-8'), '[]')
        self.assert_shared_locks(False)

    def test_service_restart_is_indeterminate_without_killing_unknown_pid(self):
        state = self.start()
        self.fresh_outputs(state['started_epoch_ns'])
        self.clear_registry()
        result = native_backend.poll_analysis(str(self.job))
        self.assertEqual(result['status'], 'native_solver_indeterminate')
        self.assertTrue(result['output_evidence']['all_fresh'])
        self.assertFalse(result['native_output_ready'])
        self.assertTrue((self.root / 'analysis-backend.lock').exists())
        self.assert_shared_locks(True)
        self.process.terminate.assert_not_called()
        self.process.kill.assert_not_called()
        native_backend.start_analysis(str(self.job), self.settings())
        self.assertEqual(self.spawn.call_count, 1)

    def test_timeout_terminates_only_own_instance_and_keeps_lock_until_exit(self):
        self.start(timeout_seconds=1)
        native_backend._RUNNING[str(self.job)]['started_monotonic'] -= 2
        result = native_backend.poll_analysis(str(self.job))
        self.assertEqual(result['status'], 'native_solver_timeout')
        self.process.terminate.assert_called_once_with()
        self.assertTrue((self.root / 'analysis-backend.lock').exists())
        self.assert_shared_locks(True)
        self.process.poll.return_value = 0
        result = native_backend.poll_analysis(str(self.job))
        self.assertEqual(result['status'], 'native_solver_timeout')
        self.assertFalse(result['native_output_ready'])
        self.assertFalse((self.root / 'analysis-backend.lock').exists())
        self.assert_shared_locks(False)
        self.assertEqual(native_backend.poll_analysis(str(self.job))['status'], 'native_solver_timeout')

    def test_after_termination_grace_only_registered_instance_is_killed(self):
        self.start(timeout_seconds=1)
        record = native_backend._RUNNING[str(self.job)]
        record['started_monotonic'] -= 2
        native_backend.poll_analysis(str(self.job))
        record['terminated_at_monotonic'] -= 3
        native_backend.poll_analysis(str(self.job))
        self.process.kill.assert_called_once_with()
        self.process.terminate.assert_called_once_with()

    def test_spawn_failure_releases_own_lock_and_records_failure(self):
        self.spawn.side_effect = OSError('mock spawn failed')
        result = self.start()
        self.assertEqual(result['status'], 'native_solver_launch_failed')
        self.assertFalse(result['native_output_ready'])
        self.assertFalse((self.root / 'analysis-backend.lock').exists())
        self.assert_shared_locks(False)
        self.assertFalse(native_backend._RUNNING)


if __name__ == '__main__':
    unittest.main()
