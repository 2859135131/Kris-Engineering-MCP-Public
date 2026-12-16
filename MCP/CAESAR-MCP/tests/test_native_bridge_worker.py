"""只编译并运行自有JSON/路径/双锁guard；不加载任何厂商程序集或修改注册表。"""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
COMPILER = Path('C:/Windows/Microsoft.NET/Framework/v4.0.30319/csc.exe')


@unittest.skipUnless(os.name == 'nt' and COMPILER.is_file(), '仅在Windows本机.NET Framework编译自有代码。')
class NativeBridgeManagedGuardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        (ROOT/'tmp').mkdir(exist_ok=True)
        cls.temporary = tempfile.TemporaryDirectory(prefix='slce-managed-guards-', dir=ROOT/'tmp')
        cls.root = Path(cls.temporary.name)
        cls.executable = cls.root/'slce-worker.exe'
        wpf = COMPILER.parent/'WPF'
        command = [str(COMPILER), '/nologo', '/platform:x86', '/target:exe',
                   '/reference:System.Web.Extensions.dll', '/reference:System.Xaml.dll',
                   *(f'/reference:{wpf/name}' for name in ('PresentationFramework.dll','PresentationCore.dll','WindowsBase.dll')),
                   f'/out:{cls.executable}', str(ROOT/'native_bridge/slce_worker.cs')]
        compiled = subprocess.run(command, capture_output=True, timeout=30)
        if compiled.returncode:
            raise AssertionError(compiled.stdout.decode(errors='replace')+compiled.stderr.decode(errors='replace'))

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def setUp(self):
        self.job = self.root/uuid4().hex
        self.job.mkdir()
        self.install = self.job/'fake-install'
        self.install.mkdir()
        self.a = self.job/'MODEL._A'
        self.a.write_bytes(b'pure-managed-guard-test-not-native')
        self.j = self.job/'MODEL._J'
        self.lease = {'token': uuid4().hex, 'job': str(self.job), 'operation': 'managed_guard_test',
                      'root_lock': str(self.root/'native-operation.lock'),
                      'job_lock': str(self.job/'native-operation.lock'),
                      'created_at': datetime.now(timezone.utc).isoformat()}
        for key in ('root_lock','job_lock'):
            Path(self.lease[key]).write_text(json.dumps(self.lease), encoding='utf-8')
        self.request = {'schema':'caesar-native-load-cases-request/1', 'operation':'read',
                        'job_directory':str(self.job), 'install_directory':str(self.install),
                        'parent_root':str(self.root),
                        'model_a_sha256':hashlib.sha256(self.a.read_bytes()).hexdigest(),
                        'model_j_sha256':None, 'lease':deepcopy(self.lease)}

    def invoke(self, request=None, result=None):
        request = self.request if request is None else request
        path = self.job/f'{uuid4().hex}-request.json'
        path.write_text(json.dumps(request), encoding='utf-8')
        out = result or self.job/f'{uuid4().hex}-result.json'
        process = subprocess.run([str(self.executable), str(path), str(out)], capture_output=True, timeout=10)
        value = json.loads(process.stdout.decode('utf-8',errors='replace').strip())
        self.assertEqual(process.returncode, 1)
        self.assertFalse(value['vendor_code_loaded'])
        self.assertFalse(value['format_verified'])
        self.assertFalse(value['persisted_readback_verified'])
        self.assertFalse(value['analysis_prepared'])
        self.assertFalse(value['solver_invoked'])
        self.assertEqual(value['bitness'], 32)
        return value, out

    def test_missing_lease_rejects_before_vendor_load(self):
        del self.request['lease']
        value, _ = self.invoke()
        self.assertIn('lease is required', value['error'])

    def test_token_and_other_owner_fields_must_match_both_locks(self):
        for field in ('token','operation','created_at'):
            with self.subTest(field=field):
                request = deepcopy(self.request)
                request['lease'][field] = 'wrong-owner'
                value, _ = self.invoke(request)
                self.assertIn('ownership changed', value['error'])

    def test_forged_job_lock_path_is_rejected(self):
        self.request['lease']['job_lock'] = self.lease['root_lock']
        value, _ = self.invoke()
        self.assertIn('Job lock path', value['error'])

    def test_parent_root_binds_software_lock(self):
        for root in (None, str(self.install)):
            with self.subTest(root=root):
                request = deepcopy(self.request)
                if root is None:
                    request.pop('parent_root')
                else:
                    request['parent_root'] = root
                value, _ = self.invoke(request)
                self.assertIn('parent_root', value['error'])

    def test_request_must_be_inside_job(self):
        self.request['job_directory'] = str(self.install)
        value, out = self.invoke()
        self.assertIn('Request JSON must be within', value['error'])
        self.assertFalse(out.exists())

    def test_result_outside_job_is_not_written(self):
        out = self.root/(uuid4().hex+'.json')
        value, _ = self.invoke(result=out)
        self.assertIn('Result must be a separate JSON', value['error'])
        self.assertFalse(out.exists())

    def test_existing_json_and_native_input_cannot_be_overwritten_by_result(self):
        for name in ('cards.json','MODEL._A'):
            with self.subTest(name=name):
                out = self.job/name
                if not out.exists():
                    out.write_bytes(b'keep-existing-source')
                before = out.read_bytes()
                self.invoke(result=out)
                self.assertEqual(out.read_bytes(), before)

    def test_read_never_uses_missing_or_empty_j_recommendations_as_saved_input(self):
        for empty in (False, True):
            with self.subTest(empty=empty):
                if empty:
                    self.j.write_bytes(b'')
                value, _ = self.invoke()
                self.assertIn('recommendations are not saved input', value['error'])

    def test_roundtrip_requires_nonempty_persisted_j(self):
        self.request['operation'] = 'save_roundtrip'
        value, _ = self.invoke()
        self.assertIn('require a non-empty persisted', value['error'])

    def test_nonempty_unknown_version_j_is_rejected_before_vendor_load(self):
        for raw in (b'not-a-j', b'VER'+struct.pack('<f',12.0)):
            with self.subTest(raw=raw):
                self.j.write_bytes(raw)
                self.request['model_j_sha256'] = hashlib.sha256(raw).hexdigest()
                value, _ = self.invoke()
                self.assertIn('version/header', value['error'])

    def test_persisted_j_requires_matching_sha(self):
        self.j.write_bytes(b'VER'+struct.pack('<f',11.0))
        value, _ = self.invoke()
        self.assertIn('expected SHA256', value['error'])
        self.request['model_j_sha256'] = '0'*64
        value, _ = self.invoke()
        self.assertIn('_J fingerprint mismatch', value['error'])

    def test_missing_j_apply_and_prepare_require_explicit_cases(self):
        for operation in ('apply_cases','prepare_analysis'):
            with self.subTest(operation=operation):
                self.request['operation'] = operation
                value, _ = self.invoke()
                self.assertIn('Explicit cases are required', value['error'])

    def test_missing_j_apply_prepare_with_cases_pass_missing_j_guard_but_fail_fake_profile(self):
        self.request['cases'] = [{'number':1,'definition':'W+P1','stress_type':'SUS'}]
        for operation in ('apply_cases','prepare_analysis'):
            with self.subTest(operation=operation):
                self.request['operation'] = operation
                value, _ = self.invoke()
                self.assertIn('SLCEData.dll', value['error'])


if __name__ == '__main__':
    unittest.main()
