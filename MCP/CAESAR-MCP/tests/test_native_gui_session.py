"""新root长寿命会话：mock自有Job成员，不运行CAESAR或GUI。"""

import ctypes as ct
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import native_gui_session as gui
import native_process as stages


class FakeApi:
    def __init__(self, exe):
        self.exe, self.events, self.warnings = exe, [], []
        self.members = [12345]
        self.closed_pids = set()
        self.foreign = set()
        self.times = {12345: 134100000000000001, 23456: 134100000000000099}
        self.images = {12345: str(exe), 23456: str(exe)}
        self.root_exit, self.child_exit = None, None
        self.fail_assign, self.fail_query, self.fail_terminate = False, False, False
        self.delay_exception_after_creation = False

    def create_job(self):
        self.events.append(('create_job',))
        return 101

    def create_suspended(self, argv, cwd, output, stdin, owner, visible=False):
        self.events.append(('create_suspended', argv, str(cwd), visible))
        owner.update(created=True, process=201, thread=301, pid=12345)
        if self.delay_exception_after_creation:
            raise RuntimeError('fake post-creation failure')

    def assign(self, job, process):
        self.events.append(('assign', job, process))
        if self.fail_assign:
            raise OSError('fake assign failure')

    def resume(self, thread):
        self.events.append(('resume', thread))

    def exit_code(self, process):
        return self.root_exit if process == 201 else self.child_exit

    def active_count(self, job):
        self.events.append(('active_count', job))
        if self.fail_query:
            raise OSError('fake accounting failure')
        return len(self.members)

    def job_pids(self, job):
        self.events.append(('job_pids', job))
        return list(self.members)

    def open_process(self, pid):
        self.events.append(('open_process', pid))
        return pid + 100000

    def pid(self, process):
        return 12345 if process == 201 else process - 100000

    def is_in_job(self, process, job):
        return self.pid(process) not in self.foreign

    def creation_time_filetime(self, process):
        return self.times[self.pid(process)]

    def process_image(self, process):
        return self.images[self.pid(process)]

    def terminate_job(self, job):
        self.events.append(('terminate_job', job))
        if self.fail_terminate:
            raise OSError('fake termination denied')
        self.members = []
        self.root_exit = self.child_exit = 124

    def terminate_unassigned(self, process):
        self.events.append(('terminate_unassigned', process))
        if self.fail_terminate:
            raise OSError('fake own-root termination denied')
        self.members = []
        self.root_exit = 125

    def close(self, handle):
        self.events.append(('close', handle))


class GuiSessionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='caesar-gui-session-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.exe = self.root / 'c2.exe'
        self.exe.write_bytes(b'never execute this fixture')
        self.model = self.root / 'MODEL._A'
        self.model.write_bytes(b'input fixture')
        self.log = self.root / 'gui.log'
        self.api = FakeApi(self.exe)
        self.factory = Mock(return_value=self.api)
        change = patch.object(stages, '_WindowsApi', self.factory)
        change.start(); self.addCleanup(change.stop)
        self.old_tokens = set(gui._SESSIONS)
        self.addCleanup(self.clear_fake_sessions)

    def clear_fake_sessions(self):
        for token in set(gui._SESSIONS) - self.old_tokens:
            gui._SESSIONS.pop(token)

    def start(self):
        return gui.start_session(self.exe, self.model, self.log)

    def test_new_root_starts_visible_and_returns_without_waiting_or_terminating(self):
        with patch.object(stages.time, 'sleep') as sleep:
            session = self.start()
        sleep.assert_not_called()
        events = [row[0] for row in self.api.events]
        self.assertLess(events.index('create_suspended'), events.index('assign'))
        self.assertLess(events.index('assign'), events.index('resume'))
        created = next(row for row in self.api.events if row[0] == 'create_suspended')
        self.assertEqual(created[1], [str(self.exe), str(self.model)])
        self.assertTrue(created[3])
        self.assertNotIn('terminate_job', events)
        self.assertNotIn('close', events)
        record = session.record()
        self.assertEqual(record['root_mode'], 'new_process')
        self.assertEqual(record['phase'], 'before_open')
        self.assertTrue(record['new_process'])
        self.assertEqual(record['root_pid'], 12345)
        self.assertEqual(record['job_path'], str(self.root))
        self.assertEqual(record['exe_sha256'], hashlib.sha256(self.exe.read_bytes()).hexdigest())
        self.assertTrue(record['start_time_utc'].endswith('.0000001Z'))
        self.assertEqual(record['processes'][0]['started_at_utc'], record['start_time_utc'])
        self.assertEqual(gui.get_session(record['process_group_token']), session)
        json.dumps(record)

    def test_wait_timeout_does_not_kill_or_close_the_gui_job(self):
        session = self.start()
        result = session.wait_tree_exit(0)
        self.assertTrue(result['wait_timed_out'])
        self.assertEqual(result['status'], 'running')
        self.assertFalse(result['process_tree_exit_confirmed'])
        self.assertFalse(any(event[0].startswith('terminate') or event[0] == 'close' for event in self.api.events))

    def test_current_and_historical_processes_come_only_from_our_job(self):
        session = self.start()
        self.api.members.append(23456)
        result = session.record()
        self.assertEqual({row['pid'] for row in result['processes']}, {12345, 23456})
        self.assertEqual({row['pid'] for row in result['historical_processes']}, {12345, 23456})
        self.assertIn(('open_process', 23456), self.api.events)
        self.assertIn(('close', 123456), self.api.events)
        self.api.members = [12345]
        self.api.child_exit = 0
        result = session.record()
        self.assertEqual([row['pid'] for row in result['processes']], [12345])
        old = next(row for row in result['historical_processes'] if row['pid'] == 23456)
        self.assertFalse(old['currently_in_job'])
        self.assertEqual(old['creation_time_filetime'], self.api.times[23456])

    def test_pid_reused_outside_our_job_is_not_registered_or_terminated(self):
        session = self.start()
        self.api.members.append(23456)
        self.api.foreign.add(23456)
        result = session.record()
        self.assertEqual([row['pid'] for row in result['processes']], [12345])
        self.assertEqual([row['pid'] for row in result['historical_processes']], [12345])
        self.assertFalse(any(row[0].startswith('terminate') for row in self.api.events))

    def test_root_exit_does_not_close_job_while_descendants_are_active(self):
        session = self.start()
        self.api.root_exit = 0
        self.api.members = [23456]
        result = session.poll()
        self.assertEqual(result['status'], 'running')
        self.assertEqual(result['exit_code'], 0)
        self.assertFalse(result['process_tree_exit_confirmed'])
        self.assertFalse(any(event == ('close', 101) for event in self.api.events))
        self.api.members = []
        self.api.child_exit = 0
        result = session.wait_tree_exit(0)
        self.assertEqual(result['status'], 'exited')
        self.assertTrue(result['process_tree_exit_confirmed'])
        self.assertEqual(result['owned_processes_remaining'], 0)
        self.assertIsNotNone(result['finished_epoch_ns'])
        self.assertIsNone(gui.get_session(session.process_group_token))
        closed = len(self.api.events)
        session.poll()
        self.assertEqual(len(self.api.events), closed)

    def test_termination_only_targets_our_job_and_waits_for_its_tree(self):
        session = self.start()
        self.api.members.append(23456)
        result = session.terminate_owned(0)
        self.assertEqual(result['status'], 'exited')
        self.assertTrue(result['process_tree_exit_confirmed'])
        self.assertTrue(result['termination_requested'])
        self.assertEqual([row for row in self.api.events if row[0].startswith('terminate')], [('terminate_job', 101)])
        self.assertEqual([row[1] for row in self.api.events if row[0] == 'close'], [301, 201, 101])

    def test_unknown_exit_keeps_session_handles_and_does_not_claim_clean(self):
        session = self.start()
        self.api.fail_query = self.api.fail_terminate = True
        result = session.terminate_owned(0)
        self.assertEqual(result['status'], 'indeterminate')
        self.assertFalse(result['process_tree_exit_confirmed'])
        self.assertIsNone(result['finished_epoch_ns'])
        self.assertIs(gui.get_session(session.process_group_token), session)
        self.assertFalse(any(row == ('close', 101) for row in self.api.events))

    def test_assign_failure_never_resumes_and_cleans_only_created_root(self):
        self.api.fail_assign = True
        with self.assertRaises(gui.NativeGuiSessionError) as raised:
            self.start()
        record = raised.exception.record
        self.assertEqual(record['status'], 'launch_failed')
        self.assertEqual(record['root_pid'], 12345)
        self.assertTrue(record['process_tree_exit_confirmed'])
        self.assertIn(('terminate_unassigned', 201), self.api.events)
        self.assertFalse(any(row[0] == 'resume' for row in self.api.events))
        json.dumps(record)

    def test_postcreation_exception_keeps_partial_ownership_if_cleanup_cannot_be_confirmed(self):
        self.api.delay_exception_after_creation = self.api.fail_terminate = True
        with patch.object(gui.time, 'monotonic', side_effect=[0, 10]):
            with self.assertRaises(gui.NativeGuiSessionError) as raised:
                self.start()
        self.assertEqual(raised.exception.record['status'], 'indeterminate')
        self.assertEqual(raised.exception.record['root_pid'], 12345)
        self.assertIs(gui.get_session(raised.exception.session.process_group_token), raised.exception.session)

    def test_invalid_model_and_existing_log_never_start_any_executable(self):
        for path in (self.root / 'MODEL', self.root / 'MISSING._A', Path('MODEL._A')):
            with self.subTest(path=path), self.assertRaises(gui.NativeGuiSessionError):
                gui.start_session(self.exe, path, self.log)
        self.log.write_bytes(b'old log')
        with self.assertRaises(gui.NativeGuiSessionError):
            self.start()
        self.factory.assert_not_called()
        self.assertEqual(self.log.read_bytes(), b'old log')


class NewProcessQueryApiTests(unittest.TestCase):
    def kernel(self):
        return Mock()

    def test_job_member_list_uses_pointer_sized_pid_array_and_retries_more_data(self):
        kernel = self.kernel()
        calls = []

        def query(job, kind, pointer, size, returned):
            calls.append((job, kind, size))
            header = (stages._DWORD * 2).from_buffer(pointer)
            if len(calls) == 1:
                header[0], header[1] = 50, 0
                return 0
            header[0], header[1] = 2, 2
            pids = (ct.c_size_t * 2).from_buffer(pointer, 8)
            pids[0], pids[1] = 12345, 23456
            return 1

        kernel.QueryInformationJobObject.side_effect = query
        api = stages._WindowsApi(kernel)
        with patch.object(stages, '_last_error', return_value=234):
            self.assertEqual(api.job_pids(101), [12345, 23456])
        self.assertEqual([call[:2] for call in calls], [(101, 3), (101, 3)])
        self.assertGreater(calls[1][2], calls[0][2])

    def test_creation_filetime_keeps_all_100ns_bits(self):
        kernel = self.kernel()
        expected = 134100000000000099

        def times(process, created, exited, user, system):
            value = ct.cast(created, ct.POINTER(stages._DWORD * 2)).contents
            value[0], value[1] = expected & 0xffffffff, expected >> 32
            return 1

        kernel.GetProcessTimes.side_effect = times
        api = stages._WindowsApi(kernel)
        self.assertEqual(api.creation_time_filetime(201), expected)
        self.assertTrue(gui._filetime_utc(expected).endswith('.0000099Z'))

    def test_successful_but_partial_job_member_list_is_retried(self):
        kernel = self.kernel()
        calls = []

        def query(job, kind, pointer, size, returned):
            calls.append(size)
            header = (stages._DWORD * 2).from_buffer(pointer)
            if len(calls) == 1:
                header[0], header[1] = 40, 32
            else:
                header[0], header[1] = 1, 1
                (ct.c_size_t * 1).from_buffer(pointer, 8)[0] = 12345
            return 1

        kernel.QueryInformationJobObject.side_effect = query
        self.assertEqual(stages._WindowsApi(kernel).job_pids(101), [12345])
        self.assertEqual(len(calls), 2)
        self.assertGreater(calls[1], calls[0])


if __name__ == '__main__':
    unittest.main()
