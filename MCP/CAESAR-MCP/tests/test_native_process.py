"""Job Object阶段执行：假WinAPI、假时钟和临时二进制日志，不运行厂商程序。"""

import ctypes as ct
import json
import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import native_process as stages


class Clock:
    def __init__(self):
        self.now = 0.0

    def sleep(self, seconds):
        self.now += seconds

    def epoch(self):
        return 1800000000000000000 + int(self.now * 1e9)


class FakeApi:
    def __init__(self, clock):
        self.clock, self.events, self.warnings = clock, [], []
        self.parent_end, self.children_end, self.code = .1, .1, 0
        self.fail_create = self.fail_assign = self.fail_resume = False
        self.query_failures, self.query_always_fails = 0, False
        self.termination_fails, self.termination_has_effect, self.terminated = False, True, False
        self.create_delay = 0
        self.close_error = None

    def create_job(self):
        self.events.append(('job',))
        return 101

    def create_suspended(self, argv, cwd, output, stdin, owner, *, temp_directory=None):
        self.temp_directory = temp_directory
        self.events.append(('create_suspended', list(argv), str(cwd)))
        if self.fail_create:
            raise OSError('fake CreateProcess failure')
        self.clock.now += self.create_delay
        owner.update(created=True, process=201, thread=301, pid=12345)
        output.write(b'\xff\x80native\x00stdout\r\nstderr\xfe')
        self.output, self.stdin = output, stdin

    def assign(self, job, process):
        self.events.append(('assign', job, process))
        if self.fail_assign:
            raise OSError('fake Assign failure')

    def resume(self, thread):
        self.events.append(('resume', thread))
        if self.fail_resume:
            raise RuntimeError('fake unexpected Resume failure')

    def exit_code(self, process):
        self.events.append(('query_parent', process))
        return 124 if self.terminated else self.code if self.clock.now >= self.parent_end else None

    def active_count(self, job):
        self.events.append(('query_job', job))
        if self.query_always_fails or self.query_failures:
            self.query_failures = max(0, self.query_failures - 1)
            raise RuntimeError('fake unexpected accounting failure')
        if self.terminated:
            return 0
        return int(self.clock.now < self.parent_end) + int(self.clock.now < self.children_end)

    def terminate_job(self, job):
        self.events.append(('terminate_job', job))
        if self.termination_fails:
            raise OSError('fake Job termination denied')
        self.terminated = self.termination_has_effect

    def terminate_unassigned(self, process):
        self.events.append(('terminate_unassigned', process))
        if self.termination_fails:
            raise OSError('fake own-process termination denied')
        self.terminated = self.termination_has_effect

    def close(self, handle):
        self.events.append(('close', handle))
        if self.close_error == handle:
            raise OSError('fake CloseHandle failure')


class NativeProcessTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='caesar-native-stage-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.exe = self.root / 'fake worker.exe'
        self.exe.write_bytes(b'never execute this test fixture')
        self.log = self.root / 'stage.bin.log'
        self.clock = Clock()
        self.api = FakeApi(self.clock)
        self.factory = Mock(return_value=self.api)
        for change in (patch.object(stages, '_WindowsApi', self.factory),
                       patch.object(stages.time, 'monotonic', side_effect=lambda: self.clock.now),
                       patch.object(stages.time, 'sleep', side_effect=self.clock.sleep),
                       patch.object(stages.time, 'time_ns', side_effect=self.clock.epoch)):
            change.start()
            self.addCleanup(change.stop)
        self.previous_tokens = set(stages._HELD)
        self.addCleanup(self.clear_fake_handles)

    def clear_fake_handles(self):
        for token in set(stages._HELD) - self.previous_tokens:
            stages._HELD.pop(token)

    def run_stage(self, timeout=1):
        return stages.run_stage([str(self.exe), 'space value', '&literal', ''], self.root, self.log, timeout)

    def test_hidden_argv_stage_assigns_before_resume_and_preserves_raw_bytes(self):
        result = self.run_stage()
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(result['pid'], 12345)
        self.assertEqual(result['exit_code'], 0)
        self.assertFalse(result['shell'])
        self.assertTrue(result['window_hidden'])
        self.assertTrue(result['process_tree_exit_confirmed'])
        self.assertEqual(result['owned_processes_remaining'], 0)
        self.assertGreaterEqual(result['finished_epoch_ns'], result['started_epoch_ns'])
        self.assertEqual(result['argv'], [str(self.exe), 'space value', '&literal', ''])
        names = [event[0] for event in self.api.events]
        self.assertLess(names.index('create_suspended'), names.index('assign'))
        self.assertLess(names.index('assign'), names.index('resume'))
        self.assertNotIn('terminate_job', names)
        self.assertEqual(self.log.read_bytes(), b'\xff\x80native\x00stdout\r\nstderr\xfe')
        self.assertEqual([event[1] for event in self.api.events if event[0] == 'close'], [301, 201, 101])
        json.dumps(result)

    def test_parent_exit_does_not_finish_until_owned_descendants_are_gone(self):
        self.api.parent_end, self.api.children_end = 0, .3
        result = self.run_stage()
        self.assertEqual(result['status'], 'completed')
        self.assertGreaterEqual(self.clock.now, .3)
        self.assertFalse(result['timed_out'])
        self.assertTrue(result['process_tree_exit_confirmed'])

    def test_timeout_terminates_just_our_job_and_waits_for_tree_exit(self):
        self.api.parent_end = self.api.children_end = math.inf
        result = self.run_stage(timeout=.1)
        self.assertEqual(result['status'], 'timed_out')
        self.assertTrue(result['timed_out'])
        self.assertEqual(result['exit_code'], 124)
        self.assertTrue(result['process_tree_exit_confirmed'])
        self.assertEqual(result['owned_processes_remaining'], 0)
        self.assertEqual([event for event in self.api.events if event[0].startswith('terminate')], [('terminate_job', 101)])

    def test_timeout_also_waits_for_children_when_parent_has_already_exited_zero(self):
        self.api.parent_end, self.api.children_end = 0, math.inf
        self.api.exit_code = lambda process: 0
        result = self.run_stage(timeout=.1)
        self.assertEqual(result['status'], 'timed_out')
        self.assertEqual(result['exit_code'], 0)
        self.assertTrue(result['timed_out'])
        self.assertTrue(result['process_tree_exit_confirmed'])

    def test_unconfirmed_drain_retains_owned_handles_and_never_claims_finished(self):
        self.api.parent_end = self.api.children_end = math.inf
        self.api.termination_has_effect = False
        result = self.run_stage(timeout=.1)
        self.assertEqual(result['status'], 'indeterminate')
        self.assertTrue(result['timed_out'])
        self.assertFalse(result['process_tree_exit_confirmed'])
        self.assertEqual(result['owned_processes_remaining'], 2)
        self.assertIsNone(result['finished_epoch_ns'])
        self.assertIn(result['ownership_token'], stages._HELD)
        self.assertFalse(any(event[0] == 'close' for event in self.api.events))

    def test_assignment_failure_never_resumes_and_terminates_only_created_handle(self):
        self.api.fail_assign = True
        self.api.parent_end = math.inf
        result = self.run_stage()
        self.assertEqual(result['status'], 'launch_failed')
        self.assertTrue(result['process_tree_exit_confirmed'])
        self.assertFalse(any(event[0] == 'resume' for event in self.api.events))
        self.assertEqual([event for event in self.api.events if event[0].startswith('terminate')], [('terminate_unassigned', 201)])

    def test_unconfirmed_assignment_failure_is_indeterminate_and_retains_handles(self):
        self.api.fail_assign, self.api.termination_fails = True, True
        self.api.parent_end = math.inf
        result = self.run_stage()
        self.assertEqual(result['status'], 'indeterminate')
        self.assertEqual(result['owned_processes_remaining'], 1)
        self.assertFalse(result['process_tree_exit_confirmed'])
        self.assertIn('termination_error', result)

    def test_unexpected_postlaunch_exception_still_stops_and_confirms_the_tree(self):
        self.api.parent_end = self.api.children_end = math.inf
        self.api.query_failures = 1
        result = self.run_stage()
        self.assertEqual(result['status'], 'failed')
        self.assertTrue(result['process_tree_exit_confirmed'])
        self.assertEqual(result['owned_processes_remaining'], 0)
        self.assertIn('accounting failure', result['error'])
        self.assertIn(('terminate_job', 101), self.api.events)

    def test_accounting_failure_never_turns_an_unknown_tree_into_zero_remaining(self):
        self.api.query_always_fails = True
        result = self.run_stage()
        self.assertEqual(result['status'], 'indeterminate')
        self.assertIsNone(result['owned_processes_remaining'])
        self.assertIsNone(result['finished_epoch_ns'])
        self.assertFalse(result['process_tree_exit_confirmed'])
        self.assertIn(result['ownership_token'], stages._HELD)

    def test_resume_failure_stays_inside_job_and_is_cleaned_up(self):
        self.api.fail_resume = True
        self.api.parent_end = self.api.children_end = math.inf
        result = self.run_stage()
        self.assertEqual(result['status'], 'launch_failed')
        self.assertTrue(result['process_tree_exit_confirmed'])
        self.assertIn(('terminate_job', 101), self.api.events)

    def test_expired_startup_budget_terminates_suspended_job_without_resuming(self):
        self.api.create_delay = .2
        self.api.parent_end = math.inf
        result = self.run_stage(timeout=.1)
        self.assertEqual(result['status'], 'timed_out')
        self.assertFalse(any(event[0] == 'resume' for event in self.api.events))
        self.assertIn(('terminate_job', 101), self.api.events)

    def test_creation_failure_does_not_invent_pid_or_leave_owned_handles(self):
        self.api.fail_create = True
        result = self.run_stage()
        self.assertEqual(result['status'], 'launch_failed')
        self.assertIsNone(result['pid'])
        self.assertIsNone(result['exit_code'])
        self.assertTrue(result['process_tree_exit_confirmed'])
        self.assertEqual(result['owned_processes_remaining'], 0)
        self.assertEqual([event for event in self.api.events if event[0] == 'close'], [('close', 101)])

    def test_api_initialization_exception_is_returned_as_unstarted_failure(self):
        self.factory.side_effect = RuntimeError('fake unexpected API initialization failure')
        result = self.run_stage()
        self.assertEqual(result['status'], 'launch_failed')
        self.assertIsNone(result['pid'])
        self.assertTrue(result['process_tree_exit_confirmed'])
        self.assertEqual(result['owned_processes_remaining'], 0)
        self.assertIn('API initialization', result['error'])

    def test_nonzero_root_exit_is_failure_after_descendants_exit(self):
        self.api.code = 9
        result = self.run_stage()
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['exit_code'], 9)
        self.assertTrue(result['process_tree_exit_confirmed'])

    def test_existing_log_is_never_reused_or_overwritten(self):
        self.log.write_bytes(b'previous log')
        result = self.run_stage()
        self.assertEqual(result['status'], 'launch_failed')
        self.assertEqual(self.log.read_bytes(), b'previous log')
        self.factory.assert_not_called()

    def test_invalid_argv_paths_and_timeouts_do_not_create_log_or_api(self):
        for argv in ('worker.exe --a', [], ['relative.exe'], [str(self.exe.with_suffix('.cmd'))],
                     [str(self.exe), 1], [str(self.exe), 'bad\0argument']):
            with self.subTest(argv=argv):
                result = stages.run_stage(argv, self.root, self.log)
                self.assertEqual(result['status'], 'launch_failed')
        for timeout in (0, -1, True, '60', math.inf, math.nan):
            with self.subTest(timeout=timeout):
                self.assertEqual(self.run_stage(timeout)['status'], 'launch_failed')
        for cwd, log in ((Path('relative'), self.log), (self.root, Path('relative.log'))):
            with self.subTest(cwd=cwd, log=log):
                self.assertEqual(stages.run_stage([str(self.exe)], cwd, log)['status'], 'launch_failed')
        self.factory.assert_not_called()
        self.assertFalse(self.log.exists())

    def test_handle_close_failure_does_not_erase_confirmed_exit_evidence(self):
        self.api.close_error = 301
        result = self.run_stage()
        self.assertEqual(result['status'], 'completed')
        self.assertTrue(result['process_tree_exit_confirmed'])
        self.assertIn('cleanup_errors', result)
        self.assertIn(('close', 201), self.api.events)
        self.assertIn(('close', 101), self.api.events)

    def test_private_temporary_directory_is_child_only_and_logged_without_inherited_environment(self):
        temporary = self.root / '编译临时目录'
        temporary.mkdir()
        with patch.dict(os.environ, {'TEMP': 'original-temp', 'TMP': 'original-tmp', 'PRIVATE_TEST_VALUE': 'do-not-log'}):
            result = stages.run_stage([str(self.exe)], self.root, self.log, temp_directory=temporary)
            self.assertEqual(os.environ['TEMP'], 'original-temp')
            self.assertEqual(os.environ['TMP'], 'original-tmp')
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(self.api.temp_directory, temporary)
        self.assertEqual(result['temporary_directory'], str(temporary))
        self.assertNotIn('do-not-log', json.dumps(result))

    def test_invalid_temporary_directories_fail_before_log_creation_or_process_launch(self):
        for path in (Path('relative'), self.root / 'missing', self.exe, self.root.parent,
                     self.root / '..' / self.root.name):
            with self.subTest(path=path):
                result = stages.run_stage([str(self.exe)], self.root, self.log, temp_directory=path)
                self.assertEqual(result['status'], 'launch_failed')
        self.factory.assert_not_called()
        self.assertFalse(self.log.exists())

    def test_temporary_directory_links_are_rejected(self):
        real, linked = self.root / 'real', self.root / 'linked'
        real.mkdir()
        try:
            linked.symlink_to(real, target_is_directory=True)
        except OSError as exc:
            self.skipTest(str(exc))
        with self.assertRaises(ValueError):
            stages._temporary_environment(linked, self.root)

    def test_unicode_environment_is_double_terminated_and_replaces_both_temp_names(self):
        temporary = self.root / '编译临时目录'
        temporary.mkdir()
        with patch.dict(os.environ, {'Temp': 'old', 'TMP': 'old2', 'KEEP_ME': 'unicode-中文'}, clear=True):
            before = dict(os.environ)
            block = stages._temporary_environment(temporary, self.root)
            self.assertEqual(dict(os.environ), before)
        entries = block[:].split('\0')
        self.assertEqual(entries[-2:], ['', ''])
        values = dict(entry.split('=', 1) for entry in entries[:-2])
        self.assertEqual(values, {'TEMP': str(temporary), 'TMP': str(temporary), 'KEEP_ME': 'unicode-中文'})
        self.assertEqual(entries[:-2], sorted(entries[:-2]))


class WindowsAbiTests(unittest.TestCase):
    def test_fixed_dword_and_pointer_sized_layouts_for_32_and_64_bit_python(self):
        self.assertEqual(ct.sizeof(stages._DWORD), 4)
        for pointer, startup, startup_ex, process, basic, extended in (
                (ct.c_uint32, 68, 72, 16, 48, 112), (ct.c_uint64, 104, 112, 24, 64, 144)):
            with self.subTest(bits=ct.sizeof(pointer)*8):
                value = stages._structures(pointer)
                self.assertEqual(ct.sizeof(value.Startup), startup)
                self.assertEqual(ct.sizeof(value.StartupEx), startup_ex)
                self.assertEqual(ct.sizeof(value.ProcessInfo), process)
                self.assertEqual(ct.sizeof(value.BasicLimit), basic)
                self.assertEqual(ct.sizeof(value.ExtendedLimit), extended)
                self.assertEqual(ct.sizeof(value.Accounting), 48)

    def kernel(self):
        kernel = Mock()
        kernel.CreateJobObjectW.return_value = 101
        kernel.SetInformationJobObject.return_value = 1
        kernel.CloseHandle.return_value = 1
        kernel.GetCurrentProcess.return_value = -1
        return kernel

    def test_job_object_is_unnamed_kill_on_close_without_breakaway(self):
        kernel = self.kernel()
        captured = []

        def set_limits(job, kind, pointer, size):
            limits = ct.cast(pointer, ct.POINTER(stages._TYPES.ExtendedLimit)).contents
            captured.append((job, kind, limits.BasicLimitInformation.LimitFlags, size))
            return 1

        kernel.SetInformationJobObject.side_effect = set_limits
        api = stages._WindowsApi(kernel)
        self.assertEqual(api.create_job(), 101)
        kernel.CreateJobObjectW.assert_called_once_with(None, None)
        self.assertEqual(captured, [(101, 9, stages.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE, ct.sizeof(stages._TYPES.ExtendedLimit))])
        self.assertIs(kernel.CreateJobObjectW.restype, ct.c_void_p)
        self.assertIs(kernel.AssignProcessToJobObject.argtypes[0], ct.c_void_p)

    def test_job_configuration_failure_closes_our_empty_job_without_spawning(self):
        kernel = self.kernel()
        kernel.SetInformationJobObject.return_value = 0
        api = stages._WindowsApi(kernel)
        with self.assertRaises(OSError):
            api.create_job()
        kernel.CloseHandle.assert_called_once_with(101)
        kernel.CreateProcessW.assert_not_called()

    def test_suspended_creation_hides_window_and_inherits_only_binary_log_and_null_input(self):
        kernel = self.kernel()
        duplicates = iter((401, 402, 501, 502, 601, 602))

        def duplicate(current, source, target, output, access, inheritable, flags):
            ct.cast(output, ct.POINTER(ct.c_void_p)).contents.value = next(duplicates)
            self.assertTrue(inheritable)
            self.assertEqual(flags, 2)
            return 1

        def initialize(attributes, count, reserved, required):
            ct.cast(required, ct.POINTER(ct.c_size_t)).contents.value = 64
            return 0 if attributes is None else 1

        captured = {}

        def update(attributes, flags, name, handles, length, previous, returned):
            captured['inherited'] = list(ct.cast(handles, ct.POINTER(ct.c_void_p * 2)).contents)
            self.assertEqual(name, stages.PROC_THREAD_ATTRIBUTE_HANDLE_LIST)
            return 1

        def create(exe, command, process_attrs, thread_attrs, inherit, flags, env, cwd, start, info):
            startup = ct.cast(start, ct.POINTER(stages._TYPES.StartupEx)).contents
            captured.update(exe=exe, command=command.value, inherit=inherit, flags=flags, cwd=cwd,
                            environment=env[:] if env is not None else None,
                            startup_size=startup.StartupInfo.cb, show=startup.StartupInfo.wShowWindow,
                            startup_flags=startup.StartupInfo.dwFlags,
                            stdout=startup.StartupInfo.hStdOutput, stderr=startup.StartupInfo.hStdError,
                            stdin=startup.StartupInfo.hStdInput)
            value = ct.cast(info, ct.POINTER(stages._TYPES.ProcessInfo)).contents
            value.hProcess, value.hThread, value.dwProcessId, value.dwThreadId = 201, 301, 12345, 54321
            return 1

        kernel.DuplicateHandle.side_effect = duplicate
        kernel.InitializeProcThreadAttributeList.side_effect = initialize
        kernel.UpdateProcThreadAttribute.return_value = 1
        kernel.UpdateProcThreadAttribute.side_effect = update
        kernel.CreateProcessW.side_effect = create
        api = stages._WindowsApi(kernel)
        owner = {}
        with patch.object(stages, '_file_handle', return_value=500), patch.object(stages, '_last_error', return_value=122):
            api.create_suspended(['C:\\fake path\\worker.exe', 'space arg', '&literal'], Path('C:/work'), Mock(), Mock(), owner)
        self.assertEqual(captured['exe'], 'C:\\fake path\\worker.exe')
        self.assertEqual(captured['inherited'], [401, 402])
        self.assertEqual(captured['stdout'], captured['stderr'])
        self.assertEqual(captured['stdin'], 401)
        self.assertEqual(captured['stdout'], 402)
        self.assertEqual(captured['show'], 0)
        self.assertEqual(captured['startup_flags'], 0x101)
        self.assertEqual(captured['startup_size'], ct.sizeof(stages._TYPES.StartupEx))
        self.assertEqual(captured['flags'], stages.CREATE_SUSPENDED | stages.CREATE_NO_WINDOW | stages.EXTENDED_STARTUPINFO_PRESENT)
        self.assertIsNone(captured['environment'])
        self.assertTrue(captured['inherit'])
        self.assertEqual(owner, {'created': True, 'process': 201, 'thread': 301, 'pid': 12345})
        self.assertEqual([call.args[0] for call in kernel.CloseHandle.call_args_list], [402, 401])
        kernel.DeleteProcThreadAttributeList.assert_called_once()
        kernel.AssignProcessToJobObject.assert_not_called()
        kernel.ResumeThread.assert_not_called()
        with patch.object(stages, '_file_handle', return_value=500), patch.object(stages, '_last_error', return_value=122):
            api.create_suspended(['C:\\fake path\\worker.exe', 'input._A'], Path('C:/work'), Mock(), Mock(), {}, visible=True)
        self.assertEqual(captured['show'], 1)
        self.assertEqual(captured['flags'], stages.CREATE_SUSPENDED | stages.EXTENDED_STARTUPINFO_PRESENT)
        self.assertEqual(captured['inherited'], [501, 502])
        block = ct.create_unicode_buffer('TEMP=C:\\work\\temp\0TMP=C:\\work\\temp\0')
        with patch.object(stages, '_temporary_environment', return_value=block) as environment, \
                patch.object(stages, '_file_handle', return_value=500), patch.object(stages, '_last_error', return_value=122):
            api.create_suspended(['C:\\fake path\\worker.exe'], Path('C:/work'), Mock(), Mock(), {},
                                 temp_directory=Path('C:/work/temp'))
        environment.assert_called_once_with(Path('C:/work/temp'), Path('C:/work'))
        self.assertEqual(captured['environment'], block[:])
        self.assertEqual(captured['flags'], stages.CREATE_SUSPENDED | stages.CREATE_NO_WINDOW
                         | stages.EXTENDED_STARTUPINFO_PRESENT | stages.CREATE_UNICODE_ENVIRONMENT)


if __name__ == '__main__':
    unittest.main()
