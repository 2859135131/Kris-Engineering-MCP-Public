"""独立导入入口的证据、占用及旧结果保护；全部转换器调用均被替换。"""

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import adapter
import cii_v2
import job_store
import model_import


class ModelImportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='caesar-safe-import-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.job = self.root / 'jobs' / 'trial' / 'revisions' / 'r0001'
        self.job.mkdir(parents=True)
        self.install = self.root / 'install'
        self.install.mkdir()
        (self.install / 'Iecho.exe').write_bytes(b'never execute test fixture')
        from tests.test_document_cii import conditions
        element = {'id': 1, 'n1': 10, 'n2': 20, 'kind': 'pipe', 'dx': 1000., 'dy': 0., 'dz': 0.,
                   'diameter_mm': 114.3, 'thickness_mm': 6., 'pipe': '/DOCUMENT',
                   'branch': '/DOCUMENT', 'source': '/DOCUMENT/1'}
        self.model = {'name': 'safe-import-test', 'units': 'mm', 'elements': [element],
                      'nodes': [{'id': 10, 'xyz_mm': [0., 0., 0.]}, {'id': 20, 'xyz_mm': [1000., 0., 0.]}]}
        self.conditions = conditions()
        self.restraints = [{'node': 10, 'type': 'ANC'}]
        self.payload = {'schema': 'caesar-network/2', 'source_model': self.model,
                        'conditions': self.conditions, 'restraints': self.restraints,
                        'static_check': {'summary': {'static_valid': True}}}
        for change in (patch.object(adapter, 'ROOT', self.root), patch.object(adapter, 'INSTALL', self.install),
                       patch.dict(os.environ, {}, clear=False)):
            change.start(); self.addCleanup(change.stop)
        os.environ.pop('CAESAR_JOBS_DIR', None)
        self.reset()
        verified = {'verified': True, 'checks': [{'matches': True}], 'counts': {}, 'failures': []}
        self.readers = []
        for name in ('verify_native_geometry', 'verify_native_rigids', 'verify_native_names'):
            change = patch.object(model_import, name, return_value=deepcopy(verified))
            self.readers.append(change.start()); self.addCleanup(change.stop)
        change = patch.object(adapter, 'convert_neutral_file', side_effect=self.convert)
        self.converter = change.start(); self.addCleanup(change.stop)

    def reset(self):
        (self.job / 'cards.json').write_text(json.dumps(self.payload), encoding='utf-8')
        (self.job / 'model.json').write_text(json.dumps(self.model), encoding='utf-8')
        (self.job / 'model.cii').write_bytes(cii_v2.write_cii(self.model, self.conditions, self.restraints).encode('ascii'))

    def convert(self, job):
        self.assertEqual(Path(job), self.job)
        (self.job / 'model.C2').write_bytes(b'synthetic native file for mocked readers only' * 2)
        (self.job / 'native-import.log').write_text('mocked converter', encoding='ascii')
        return {'status': 'native_model_created', 'converter_accepted': True, 'pid': 321,
                'exit_code': 0, 'timed_out': False, 'process_still_running': False,
                'native_model': str(self.job / 'model.C2'),
                'cii_sha256': hashlib.sha256((self.job / 'model.cii').read_bytes()).hexdigest()}

    def run_import(self):
        return model_import.import_current_model(str(self.job))

    def snapshot(self):
        return {p.name: p.read_bytes() for p in self.job.iterdir() if p.is_file()}

    def assert_not_run(self, result, status):
        self.assertEqual(result['status'], status, result)
        self.assertFalse(result['native_import_verified'])
        self.assertFalse(result['import_started'])
        self.converter.assert_not_called()
        self.assertFalse((self.root / 'native-operation.lock').exists())

    def test_prepared_revision_imports_exact_current_cii_and_binds_fingerprints(self):
        before = {name: (self.job / name).read_bytes() for name in ('cards.json', 'model.json', 'model.cii')}
        result = self.run_import()
        self.assertEqual(result['status'], 'native_model_created', result)
        self.assertTrue(result['native_import_verified'])
        self.assertTrue(result['import_started'])
        self.assertFalse(result['analysis_complete'])
        self.assertFalse(result['all_input_conditions_verified'])
        self.assertEqual(result['revision'], 'r0001')
        self.assertEqual(result['job'], str(self.job))
        self.assertTrue(result['static_check']['summary']['static_valid'])
        self.assertTrue(result['document_card_check']['verified'])
        self.assertNotIn('checks', result['document_card_check'])
        self.assertEqual(result['input_fingerprint']['model.cii'], result['cii_sha256'])
        proof = json.loads(Path(result['proof']).read_text(encoding='utf-8'))
        self.assertEqual(proof['native_model_fingerprint']['sha256'], hashlib.sha256((self.job / 'model.C2').read_bytes()).hexdigest())
        self.assertEqual(before, {name: (self.job / name).read_bytes() for name in before})
        self.converter.assert_called_once_with(str(self.job))
        self.assertFalse((self.root / 'native-operation.lock').exists())

    def test_idempotence_requires_same_proof_and_rechecks_actual_native_file(self):
        self.run_import()
        before = self.snapshot()
        result = self.run_import()
        self.assertEqual(result['status'], 'already_imported', result)
        self.assertTrue(result['native_import_verified'])
        self.assertFalse(result['import_started'])
        self.assertEqual(self.converter.call_count, 1)
        self.assertTrue(all(reader.call_count == 2 for reader in self.readers))
        self.assertEqual(before, self.snapshot())

    def test_existing_c2_without_current_proof_never_claims_imported_or_overwrites(self):
        (self.job / 'model.C2').write_bytes(b'old native model')
        before = self.snapshot()
        self.assert_not_run(self.run_import(), 'current_native_model_in_use')
        self.assertEqual(before, self.snapshot())

    def test_edited_or_solved_revisions_are_read_only_rejections(self):
        for name, status in [('MODEL._A', 'current_native_model_in_use'), ('MODEL.c2db', 'current_native_model_in_use'),
                             ('MODEL.NTXT', 'current_native_model_in_use'), ('MODEL.OUT', 'current_native_model_in_use'),
                             ('MODEL._J', 'current_native_model_in_use'), ('MODEL.lck', 'current_native_model_in_use'),
                             ('results.json', 'current_revision_has_results'), ('analysis-proof.json', 'current_revision_has_results')]:
            with self.subTest(name=name):
                target = self.job / name; target.write_bytes(b'protected original')
                before = self.snapshot()
                self.assert_not_run(self.run_import(), status)
                self.assertEqual(before, self.snapshot())
                target.unlink()

    def test_edited_c2_fingerprint_cannot_reuse_success(self):
        self.run_import()
        (self.job / 'model.C2').write_bytes(b'changed native input' * 10)
        before = self.snapshot()
        result = self.run_import()
        self.assertEqual(result['status'], 'current_native_model_in_use')
        self.assertFalse(result['native_import_verified'])
        self.assertEqual(self.converter.call_count, 1)
        self.assertEqual(before, self.snapshot())

    def test_edited_input_cannot_reuse_old_success_even_when_rewritten_cii_matches(self):
        self.run_import()
        self.conditions['/DOCUMENT']['pressure_mpa'] = 2
        self.reset()
        result = self.run_import()
        self.assertEqual(result['status'], 'current_native_model_in_use')
        self.assertEqual(self.converter.call_count, 1)

    def test_fresh_static_check_rejects_bad_model_despite_cached_success(self):
        self.restraints.clear()
        self.reset()
        self.assert_not_run(self.run_import(), 'static_validation_failed')

    def test_bad_cii_is_independently_rejected_despite_cached_success(self):
        target = self.job / 'model.cii'
        target.write_bytes(target.read_bytes().replace(b'#$ ELEMENTS', b'#$ UNKNOWN!'))
        self.assert_not_run(self.run_import(), 'document_card_validation_failed')

    def test_fresh_valid_check_does_not_trust_cached_failure(self):
        self.payload['static_check']['summary']['static_valid'] = False
        self.reset()
        self.assertEqual(self.run_import()['status'], 'native_model_created')

    def test_deferred_or_readiness_metadata_is_not_a_completed_analysis_or_native_model(self):
        for name in ('analysis-deferred.json', 'analysis-readiness.json', 'analysis-preview.json'):
            (self.job / name).write_text('{"analysis_complete":false}', encoding='utf-8')
        self.assertEqual(self.run_import()['status'], 'native_model_created')

    def test_missing_converter_and_unsupported_schema_do_not_spawn(self):
        (self.install / 'Iecho.exe').unlink()
        self.assert_not_run(self.run_import(), 'native_import_not_available')
        self.payload.pop('schema'); self.reset()
        self.assert_not_run(self.run_import(), 'unsupported_input_schema')

    def test_shared_busy_lock_blocks_import_without_touching_revision(self):
        lock = self.root / 'native-operation.lock'; lock.write_text('unknown', encoding='ascii')
        before = self.snapshot()
        result = self.run_import()
        self.assertEqual(result['status'], 'native_import_busy')
        self.converter.assert_not_called()
        self.assertEqual(before, self.snapshot())
        self.assertEqual(lock.read_text(encoding='ascii'), 'unknown')

    def test_failure_and_native_mismatch_never_claim_success_or_rerun(self):
        self.readers[0].return_value = {'verified': False, 'checks': [], 'counts': {}, 'failures': [{'matches': False}]}
        result = self.run_import()
        self.assertEqual(result['status'], 'native_input_readback_mismatch')
        self.assertFalse(result['native_import_verified'])
        second = self.run_import()
        self.assertEqual(second['status'], 'current_native_model_in_use')
        self.assertEqual(self.converter.call_count, 1)

    def test_input_fingerprint_change_before_converter_cannot_launch(self):
        real = model_import._inputs
        calls = []
        def changed(path):
            value = real(path); calls.append(1)
            if len(calls) >= 2:value['model.cii'] = 'changed between preflight and launch'
            return value
        with patch.object(model_import, '_inputs', side_effect=changed):
            self.assert_not_run(self.run_import(), 'native_import_input_changed')

    def test_converter_cii_identity_mismatch_never_marks_success(self):
        def changed(job):
            value = self.convert(job); value['cii_sha256'] = 'different input'
            return value
        self.converter.side_effect = changed
        result = self.run_import()
        self.assertEqual(result['status'], 'native_import_input_changed')
        self.assertFalse(result['native_import_verified'])
        self.assertTrue(all(not reader.called for reader in self.readers))

    def test_unconfirmed_process_exit_keeps_global_and_job_locks(self):
        self.converter.return_value = {'converter_accepted': False, 'pid': 321, 'process_still_running': True}
        self.converter.side_effect = None
        result = self.run_import()
        self.assertEqual(result['status'], 'native_import_indeterminate')
        self.assertTrue((self.root / 'native-operation.lock').exists())
        self.assertTrue((self.job / 'native-operation.lock').exists())

    def test_converter_launch_exception_releases_only_own_lock_and_no_fake_pid(self):
        self.converter.side_effect = OSError('mock spawn failure')
        result = self.run_import()
        self.assertEqual(result['status'], 'native_import_failed')
        self.assertFalse(result['import_started'])
        self.assertFalse((self.root / 'native-operation.lock').exists())

    def test_document_requires_unchanged_frozen_source(self):
        self.payload.update(document_input=True, sha256='wrong source')
        self.reset()
        (self.job / 'document.json').write_text(json.dumps({'sha256': 'wrong source'}), encoding='utf-8')
        (self.job / 'source.txt').write_text('source snapshot', encoding='utf-8')
        self.assert_not_run(self.run_import(), 'input_validation_failed')

    def test_document_import_uses_frozen_snapshot_even_when_external_source_is_unavailable(self):
        source = b'frozen source input'
        digest = hashlib.sha256(source).hexdigest()
        self.payload.update(document_input=True, sha256=digest, source='external-original-no-longer-present.pdf')
        self.reset()
        (self.job / 'document.json').write_text(json.dumps({'sha256': digest}), encoding='utf-8')
        (self.job / 'source.txt').write_bytes(source)
        self.assertEqual(self.run_import()['status'], 'native_model_created')

    def test_task_alias_and_external_jobs_root_return_actual_revision(self):
        (self.job.parent.parent / 'active.json').write_text(json.dumps({'schema': job_store.SCHEMA, 'revision_path': 'revisions/r0001'}), encoding='utf-8')
        with patch.dict(os.environ, {'CAESAR_JOBS_DIR': str(self.root / 'jobs')}):
            result = model_import.import_current_model('trial')
        self.assertEqual(result['status'], 'native_model_created', result)
        self.assertEqual(result['job'], str(self.job))

    def test_task_alias_switch_during_preflight_cannot_import_old_revision(self):
        task = self.job.parent.parent
        active = task / 'active.json'
        active.write_text(json.dumps({'schema': job_store.SCHEMA, 'revision_path': 'revisions/r0001'}), encoding='utf-8')
        other = self.job.parent / 'r0002'; other.mkdir()
        (other / 'cards.json').write_text('{}', encoding='utf-8')
        real = model_import._preflight
        def switched(*args):
            result = real(*args)
            active.write_text(json.dumps({'schema': job_store.SCHEMA, 'revision_path': 'revisions/r0002'}), encoding='utf-8')
            return result
        with patch.object(model_import, '_preflight', side_effect=switched):
            result = model_import.import_current_model('trial')
        self.assert_not_run(result, 'native_import_input_changed')
        self.assertEqual(result['job'], str(self.job))

    @unittest.skipUnless(os.name == 'nt', 'Windows输入句柄共享守卫')
    def test_read_lease_blocks_writes_during_converter(self):
        def blocked(job):
            with self.assertRaises(PermissionError):
                (self.job / 'model.cii').write_bytes(b'cannot replace current input')
            return self.convert(job)
        self.converter.side_effect = blocked
        self.assertEqual(self.run_import()['status'], 'native_model_created')


class NeutralConverterTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='caesar-converter-wrapper-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.job = self.root / 'jobs' / 'trial'
        self.job.mkdir(parents=True)
        (self.job / 'cards.json').write_text('{}', encoding='utf-8')
        (self.job / 'model.cii').write_bytes(b'isolated test input')
        for change in (patch.object(adapter, 'ROOT', self.root), patch.dict(os.environ, {}, clear=False)):
            change.start(); self.addCleanup(change.stop)
        os.environ.pop('CAESAR_JOBS_DIR', None)
        self.process = Mock(pid=123)
        self.process.poll.return_value = 0

    def test_wrapper_uses_current_job_hidden_argv_and_does_not_write_cards_or_report(self):
        def spawned(*args, **kwargs):
            (self.job / 'model.C2').write_bytes(b'synthetic converter output' * 2)
            return self.process
        with patch.object(adapter.subprocess, 'Popen', side_effect=spawned) as spawn:
            result = adapter.convert_neutral_file(str(self.job))
        self.assertTrue(result['converter_accepted'])
        args, kwargs = spawn.call_args
        self.assertEqual(args[0], [str(adapter.INSTALL / 'Iecho.exe'), str(self.job / 'model.cii')])
        self.assertEqual(kwargs['cwd'], str(self.job))
        self.assertFalse(kwargs['shell'])
        self.assertEqual(kwargs['stdin'], adapter.subprocess.DEVNULL)
        if os.name == 'nt':
            self.assertEqual(kwargs['startupinfo'].wShowWindow, adapter.subprocess.SW_HIDE)
            self.assertEqual(kwargs['creationflags'], adapter.subprocess.CREATE_NO_WINDOW)
        self.assertEqual((self.job / 'cards.json').read_text(encoding='utf-8'), '{}')
        self.assertFalse((self.job / 'native-import.json').exists())
        self.assertFalse((self.job / 'report.html').exists())

    def test_existing_native_or_import_log_is_preserved_without_spawn(self):
        for name in ('model.C2', 'MODEL._A', 'native-import.log'):
            with self.subTest(name=name), patch.object(adapter.subprocess, 'Popen') as spawn:
                target = self.job / name; target.write_bytes(b'preserve this file')
                with self.assertRaises((ValueError, FileExistsError)):
                    adapter.convert_neutral_file(str(self.job))
                spawn.assert_not_called()
                self.assertEqual(target.read_bytes(), b'preserve this file')
                target.unlink()

    def test_timeout_terminates_only_owned_process_and_never_reports_success(self):
        self.process.poll.return_value = None
        self.process.terminate.side_effect = lambda: setattr(self.process.poll, 'return_value', 1)
        with patch.object(adapter.subprocess, 'Popen', return_value=self.process), \
             patch.object(adapter.time, 'monotonic', side_effect=[0, 100]):
            result = adapter.convert_neutral_file(str(self.job), timeout_seconds=.001)
        self.assertTrue(result['timed_out'])
        self.assertFalse(result['converter_accepted'])
        self.assertFalse(result['process_still_running'])
        self.process.terminate.assert_called_once_with()

    def test_post_spawn_poll_failure_reports_unknown_live_process(self):
        self.process.poll.side_effect = OSError('mocked process status failure')
        with patch.object(adapter.subprocess, 'Popen', return_value=self.process):
            result = adapter.convert_neutral_file(str(self.job))
        self.assertFalse(result['converter_accepted'])
        self.assertTrue(result['process_still_running'])
        self.assertEqual(result['pid'], 123)

    def test_legacy_import_obeys_same_busy_lock_without_mutation_or_spawn(self):
        (self.root / 'native-operation.lock').write_text('unknown owner', encoding='ascii')
        before = {p.name: p.read_bytes() for p in self.job.iterdir()}
        with patch.object(adapter.subprocess, 'Popen') as spawn:
            result = adapter.launch_neutral(str(self.job))
        self.assertEqual(result['status'], 'native_import_busy')
        self.assertFalse(result['import_started'])
        self.assertIsNone(result['report'])
        spawn.assert_not_called()
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.job.iterdir()})

    def test_legacy_unknown_running_converter_keeps_common_locks_and_skips_report(self):
        state = {'process_still_running': True, 'converter_accepted': False, 'pid': 321}
        with patch.object(adapter, 'convert_neutral_file', return_value=state), \
             patch('reporting.write_report') as report:
            result = adapter.launch_neutral(str(self.job))
        self.assertEqual(result['status'], 'native_import_indeterminate')
        self.assertTrue((self.root / 'native-operation.lock').exists())
        self.assertTrue((self.job / 'native-operation.lock').exists())
        report.assert_not_called()
        self.assertEqual((self.job / 'cards.json').read_text(encoding='utf-8'), '{}')


if __name__ == '__main__':
    unittest.main()
