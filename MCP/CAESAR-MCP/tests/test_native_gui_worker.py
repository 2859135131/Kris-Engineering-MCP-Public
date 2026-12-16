"""只编译自有GUI桥并验证静态守卫；不枚举/读取UI，不加载或运行厂商程序。"""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
COMPILER = Path('C:/Windows/Microsoft.NET/Framework/v4.0.30319/csc.exe')


@unittest.skipUnless(os.name == 'nt' and COMPILER.is_file(), '仅Windows本机.NET Framework托管编译测试。')
class NativeGuiManagedGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        (ROOT/'tmp').mkdir(exist_ok=True)
        cls.temporary = tempfile.TemporaryDirectory(prefix='gui-managed-guards-', dir=ROOT/'tmp')
        cls.root = Path(cls.temporary.name)
        cls.executable = cls.root/'gui-worker.exe'
        wpf = COMPILER.parent/'WPF'
        command = [str(COMPILER), '/nologo', '/platform:x86', '/target:exe',
                   '/reference:System.Web.Extensions.dll',
                   *(f'/reference:{wpf/name}' for name in ('UIAutomationClient.dll', 'UIAutomationTypes.dll', 'WindowsBase.dll')),
                   f'/out:{cls.executable}', str(ROOT/'native_bridge/gui_worker.cs')]
        compiled = subprocess.run(command, capture_output=True, timeout=30)
        if compiled.returncode:
            raise AssertionError(compiled.stdout.decode(errors='replace')+compiled.stderr.decode(errors='replace'))

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def setUp(self):
        self.base = self.root/uuid4().hex
        self.base.mkdir()
        self.job = self.base/'new-copy'
        self.source = self.base/'source'
        self.install = self.base/'empty-fake-install'
        for path in (self.job, self.source, self.install):
            path.mkdir()
        for path in (self.job/'MODEL._A', self.source/'MODEL._A'):
            path.write_bytes(b'only-managed-tests-not-native-input')
        self.model_hash = hashlib.sha256((self.job/'MODEL._A').read_bytes()).hexdigest()
        self.now = datetime.now(timezone.utc).isoformat()
        self.lease = {'token': uuid4().hex, 'job': str(self.base), 'operation': 'gui_managed_guard',
                      'root_lock': str(self.root/'native-operation.lock'),
                      'job_lock': str(self.base/'native-operation.lock'), 'created_at': self.now}
        for key in ('root_lock', 'job_lock'):
            Path(self.lease[key]).write_text(json.dumps(self.lease), encoding='utf-8')
        self.session_path = self.job/'gui-session.json'
        self.session = {'schema': 'caesar-native-gui-session/1', 'lease_token': self.lease['token'],
                        'job_directory': str(self.job), 'source_job_directory': str(self.source),
                        'created_as_new_copy': True, 'created_at_utc': self.now,
                        'source_model_a_sha256': self.model_hash, 'initial_model_a_sha256': self.model_hash,
                        'root_mode': 'new_process', 'phase': 'before_open', 'root_pid': 123,
                        'processes': [{'pid': 123, 'executable_name': 'c2.exe', 'started_at_utc': self.now}]}
        self.request = {'schema': 'caesar-native-gui-request/1', 'operation': 'inspect',
                        'parent_root': str(self.root), 'job_directory': str(self.job),
                        'source_job_directory': str(self.source), 'install_directory': str(self.install),
                        'model_a_sha256': self.model_hash, 'lease': deepcopy(self.lease),
                        'session_file': str(self.session_path), 'session_sha256': None,
                        'target': {'pid': 123}}

    def bind_session(self):
        self.session_path.write_text(json.dumps(self.session), encoding='utf-8')
        self.request['session_sha256'] = hashlib.sha256(self.session_path.read_bytes()).hexdigest()

    def invoke(self, *, result=None):
        self.bind_session()
        path = self.job/(uuid4().hex+'.request.json')
        path.write_text(json.dumps(self.request), encoding='utf-8')
        output = result or self.job/(uuid4().hex+'.result.json')
        source_before = (self.source/'MODEL._A').read_bytes()
        process = subprocess.run([str(self.executable), str(path), str(output)], capture_output=True, timeout=10)
        value = json.loads(process.stdout.decode('utf-8', errors='replace').strip())
        self.assertEqual(process.returncode, 1)
        self.assertFalse(value['ui_queried'])
        self.assertFalse(value['gui_action_invoked'])
        self.assertFalse(value['action_completed'])
        self.assertFalse(value['solver_completion_verified'])
        self.assertFalse(value['native_output_ready'])
        self.assertEqual(value['bitness'], 32)
        self.assertEqual(source_before, (self.source/'MODEL._A').read_bytes())
        return value, output

    def test_valid_static_request_stops_at_fake_profile_before_any_ui(self):
        value, _ = self.invoke()
        self.assertIn('Required real path does not exist', value['error'])
        self.assertIn('c2.exe', value['error'])

    def test_existing_root_requires_explicit_parent_attestation(self):
        self.session['processes'][0]['started_at_utc'] = (datetime.now(timezone.utc)-timedelta(days=1)).isoformat()
        value, _ = self.invoke()
        self.assertIn('predates', value['error'])
        self.session['root_mode'] = 'parent_attested_existing_c2'
        value, _ = self.invoke()
        self.assertIn('c2.exe', value['error'])
        self.assertIn('Required real path', value['error'])

    def test_source_job_cannot_be_the_gui_copy(self):
        self.request['source_job_directory'] = str(self.job)
        value, _ = self.invoke()
        self.assertIn('not the source job', value['error'])

    def test_new_copy_claim_is_required(self):
        self.session['created_as_new_copy'] = False
        value, _ = self.invoke()
        self.assertIn('newly created copy', value['error'])

    def test_both_lock_owner_and_parent_root_are_bound(self):
        self.request['lease']['token'] = 'different'
        value, _ = self.invoke()
        self.assertIn('ownership changed', value['error'])
        self.request['lease'] = deepcopy(self.lease)
        self.request['parent_root'] = str(self.install)
        value, _ = self.invoke()
        self.assertIn('parent_root', value['error'])

    def test_result_outside_copy_is_not_written(self):
        path = self.source/(uuid4().hex+'.json')
        value, _ = self.invoke(result=path)
        self.assertIn('within the copy job', value['error'])
        self.assertFalse(path.exists())

    def test_existing_result_is_not_overwritten(self):
        output = self.job/'cards.json'
        output.write_text('preserve-existing', encoding='utf-8')
        value, _ = self.invoke(result=output)
        self.assertIn('cannot be overwritten', value['error'])
        self.assertEqual(output.read_text(encoding='utf-8'), 'preserve-existing')

    def test_model_fingerprint_must_match_current_copy(self):
        self.request['model_a_sha256'] = '0'*64
        value, _ = self.invoke()
        self.assertIn('Copy _A fingerprint mismatch', value['error'])

    def test_source_hash_and_initial_copy_identity_are_preserved(self):
        self.session['source_model_a_sha256'] = '0'*64
        value, _ = self.invoke()
        self.assertIn('Initial copy must preserve source', value['error'])
        self.session['initial_model_a_sha256'] = '0'*64
        value, _ = self.invoke()
        self.assertIn('Source _A fingerprint mismatch', value['error'])

    def test_unowned_target_and_non_caesar_roles_are_rejected(self):
        self.request['target']['pid'] = 456
        value, _ = self.invoke()
        self.assertIn('not owned', value['error'])
        self.request['target']['pid'] = 123
        self.session['processes'][0]['executable_name'] = 'notepad.exe'
        value, _ = self.invoke()
        self.assertIn('not allowlisted', value['error'])

    def test_before_open_does_not_allow_arbitrary_invoke(self):
        self.request.update(operation='invoke_control', action='invoke',
                            selector_path=[{'automation_id': 'observed-control'}])
        value, _ = self.invoke()
        self.assertIn('Before opening the copy', value['error'])

    def test_coordinate_or_index_selectors_are_rejected(self):
        self.request.update(operation='invoke_control', action='invoke', selector_path=[{'index': 1}])
        value, _ = self.invoke()
        self.assertIn('Unsupported selector', value['error'])

    def test_shortcut_whitelist_and_prepip_role_are_strict(self):
        self.request['operation'] = 'send_shortcut'
        for shortcut in ('Ctrl+S', 'Alt+F4', '2024'):
            self.request['shortcut'] = shortcut
            value, _ = self.invoke()
            self.assertIn('Only Ctrl+R', value['error'])
        self.session.update(phase='job_open', root_window_handle=1, root_full_window_title='CAESAR II - ['+str(self.job/'MODEL')+']')
        for shortcut in ('Ctrl+R', 'Ctrl+E'):
            self.request['shortcut'] = shortcut
            value, _ = self.invoke()
            self.assertIn('Classic Piping Input', value['error'])

    def test_allowed_shortcuts_require_owned_prepip_and_stop_before_ui(self):
        self.session.update(phase='job_open', root_window_handle=1,
                            root_full_window_title='CAESAR II - ['+str(self.job/'MODEL')+']')
        self.session['processes'].append({'pid': 456, 'executable_name': 'prepip.exe',
                                          'started_at_utc': self.now,
                                          'window_title': 'CAESAR II - ['+str(self.job/'MODEL')+']'})
        self.request.update(operation='send_shortcut', target={'pid': 456})
        for shortcut in ('Ctrl+R', 'Ctrl+E'):
            self.request['shortcut'] = shortcut
            value, _ = self.invoke()
            self.assertIn('Required real path', value['error'])
            self.assertIn('c2.exe', value['error'])

    def test_selection_actions_are_accepted_without_executing_ui(self):
        self.session.update(phase='job_open', root_window_handle=1,
                            root_full_window_title='CAESAR II - ['+str(self.job/'MODEL')+']')
        self.request.update(operation='invoke_control', selector_path=[{'name': 'observed item', 'control_type': 'ControlType.ListItem'}])
        for action in ('select', 'add_to_selection'):
            self.request['action'] = action
            value, _ = self.invoke()
            self.assertIn('Required real path', value['error'])

    def test_legacy_fallback_is_explicit_boolean_and_never_bypasses_guards(self):
        self.request.update(operation='invoke_control', action='invoke',
                            selector_path=[{'automation_id': 'observed-control'}],
                            allow_legacy_default_action='true')
        value, _ = self.invoke()
        self.assertIn('Expected boolean', value['error'])
        self.request['allow_legacy_default_action'] = True
        value, _ = self.invoke()
        self.assertIn('Before opening the copy', value['error'])

    def test_open_job_cannot_choose_source_or_another_filename(self):
        self.request.update(operation='open_job', path_selector=[{'automation_id': '1148'}],
                            open_selector=[{'automation_id': '1'}], model_file=str(self.source/'MODEL._A'))
        value, _ = self.invoke()
        self.assertIn('bound MODEL.C2 or MODEL._A copy', value['error'])


if __name__ == '__main__':
    unittest.main()
