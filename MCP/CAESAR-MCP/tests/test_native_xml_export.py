"""已有_P的只读XML导出回归；只用临时文件及模拟进程，不调用厂商程序。"""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

import adapter
from model_import import _read_lease as real_read_lease
import native_job_context
import native_operations
import native_xml_export as exporter
from tests.test_native_xml_results import fixture


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


class NativeXmlExportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='caesar-xml-export-test-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.job = self.root / 'jobs/trial/revisions/r0003'
        self.job.mkdir(parents=True)
        self.programdata = self.root / 'programdata'
        self.system = self.programdata / 'Intergraph CAS/CAESAR II/11.00/System'
        self.system.mkdir(parents=True)
        self.cfg = self.system / 'Caesar.cfg'
        self.cfg.write_bytes(b'UNITS_FILE_NAME = ENGLISH.FIL\n')
        self.units = self.system / 'ENGLISH.FIL'
        self.units.write_bytes(b'test-only english unit profile; never read by native code')
        self.install = self.root / 'install'
        self.install.mkdir()
        self.dll = self.install / 'StressIsoProject.dll'
        self.dll.write_bytes(b'test-only library placeholder; never loaded')
        inputs = {
            'MODEL._P': b'existing solved result; never execute this test data',
            'MODEL._A': b'original native input', 'MODEL._J': b'original persisted load cases',
            'MODEL.c2db': b'original database', 'MODEL.NTXT': b'original title',
            'MODEL.WRN': b'original warning record', 'model.cii': b'original neutral input',
            'CONTROLU': b'original job control must not be replaced',
            'cards.json': b'{"analysis_complete":true,"provenance":"old-run"}',
            'document.json': b'{"source":"test-only"}',
            'source.pdf': b'test-only source file',
        }
        for name, raw in inputs.items():
            (self.job / name).write_bytes(raw)
        self.source_names = tuple(inputs)
        self.patch(patch.object(adapter, 'ROOT', self.root))
        self.patch(patch.object(adapter, 'INSTALL', self.install))
        self.patch(patch.dict(os.environ, {'PROGRAMDATA': str(self.programdata),
                                          'WINDIR': str(self.root / 'windows')}, clear=False))
        os.environ.pop('CAESAR_JOBS_DIR', None)
        self.patch(patch.object(exporter, 'DLL_SHA', sha(self.dll.read_bytes())))
        self.guard_depth = 0
        self.guarded_paths = []
        self.guard_mock = self.patch(patch.object(exporter, '_read_lease', side_effect=self.guard))
        self.real_build = exporter._build
        self.build = self.patch(patch.object(exporter, '_build', side_effect=self.built))
        self.activate = self.patch(patch.object(native_job_context, 'activate', side_effect=self.activated))
        self.restore = self.patch(patch.object(native_job_context, 'restore', side_effect=self.restored))
        # 保留真正的_run，以覆盖启动异常、进程退出凭证及worker输出校验。
        self.stage = self.patch(patch.object(exporter, 'run_stage', side_effect=self.worker))
        self.addCleanup(self.clear_retained)

    def patch(self, change):
        result = change.start()
        self.addCleanup(change.stop)
        return result

    def clear_retained(self):
        # 只清理本测试产生的保留栈，不影响其它调用的恢复凭证。
        for token, state in list(exporter._RECOVERY.items()):
            if state.get('job') == str(self.job):
                exporter._HELD_GUARDS.pop(token).close()
                native_operations.release(state['lease'])
                exporter._RECOVERY.pop(token)

    @contextmanager
    def guard(self, paths):
        self.guarded_paths.extend(Path(path) for path in paths)
        self.guard_depth += 1
        try:
            yield
        finally:
            self.guard_depth -= 1

    @staticmethod
    def process(**values):
        return {'status': 'completed', 'exit_code': 0, 'process_tree_exit_confirmed': True,
                'owned_processes_remaining': 0, **values}

    def built(self, view):
        self.assertGreater(self.guard_depth, 0)
        executable = view / 'mock-worker.exe'
        executable.write_bytes(b'test-only executable placeholder; never launched')
        return {'executable': str(executable), 'executable_sha256': sha(executable.read_bytes()),
                'source': 'test-only mocked compilation', 'process': self.process()}

    def activated(self, directory, lease):
        self.assertGreater(self.guard_depth, 0)
        self.view = Path(directory)
        self.assertTrue(self.view.is_relative_to(self.job / 'native-results'))
        self.assertEqual(json.loads(Path(lease['root_lock']).read_text(encoding='utf-8'))['token'], lease['token'])
        self.assertEqual(json.loads(Path(lease['job_lock']).read_text(encoding='utf-8'))['token'], lease['token'])
        return {'schema': native_job_context.SCHEMA, 'status': 'active',
                'job_directory': str(directory), 'lease': lease, 'transaction_id': lease['token'],
                'manual_recovery_required': False,
                'original_values': {'Default Data Path': {'value': 'original-data-path', 'type': 1},
                                    'JobName': {'value': 'ORIGINAL', 'type': 1}}}

    def restored(self, transaction):
        self.assertGreater(self.guard_depth, 0, '原件保护必须覆盖定位恢复')
        return {**transaction, 'status': 'restored', 'restoration_status': 'restored',
                'manual_recovery_required': False}

    def worker(self, argv, *, cwd, log, timeout_seconds):
        self.assertGreater(self.guard_depth, 0)
        self.assertEqual(Path(cwd), self.view)
        self.assertEqual(Path(log), self.view / 'worker.log')
        self.assertEqual(timeout_seconds, 30)
        request = json.loads(Path(argv[1]).read_text(encoding='utf-8'))
        self.assertEqual(request['schema'], exporter.REQUEST_SCHEMA)
        context = json.loads(Path(request['context_file']).read_text(encoding='utf-8'))
        self.assertEqual(context['status'], 'active', '启动前必须持久化active定位凭证')
        self.assertEqual(context['transaction_id'], request['lease']['token'])
        self.assertEqual(request['input_sha256'], sha((self.view / 'MODEL._P').read_bytes()))
        self.assertEqual(request['cfg_sha256'], sha((self.view / 'caesar.cfg').read_bytes()))
        self.assertEqual(request['units_sha256'], sha((self.view / request['units_file']).read_bytes()))
        root = fixture()
        root.find('PIPINGMODEL').set('JOBNAME', str(self.view / 'MODEL._P'))
        self.write_result(request, ET.tostring(root))
        return self.process()

    def write_result(self, request, raw, **values):
        Path(request['output_file']).write_bytes(raw)
        result = {'schema': exporter.RESULT_SCHEMA, 'status': 'native_xml_exported',
                  'success': True, 'solver_invoked': False, 'gui_input_used': False,
                  'xml_sha256': sha(raw), 'xml_bytes': len(raw), **values}
        Path(request['result_file']).write_text(json.dumps(result), encoding='utf-8')

    def export(self):
        return exporter.export_native_results(str(self.job))

    def snapshot(self):
        return {name: (self.job / name).read_bytes() for name in self.source_names}

    def old_pointer(self):
        path = self.job / 'native-results.json'
        path.write_bytes(b'{"status":"previous-export-must-survive-failure"}')
        return path, path.read_bytes()

    def assert_released(self, state):
        self.assertFalse(state['lock_retained'])
        self.assertFalse(state['source_guards_retained'])
        self.assertEqual(self.guard_depth, 0)
        self.assertFalse((self.root / 'native-operation.lock').exists())
        self.assertFalse((self.job / 'native-operation.lock').exists())

    def assert_retained(self, state):
        self.assertFalse(state['success'])
        self.assertTrue(state['lock_retained'])
        self.assertTrue(state['source_guards_retained'])
        self.assertGreater(self.guard_depth, 0)
        self.assertTrue((self.root / 'native-operation.lock').is_file())
        self.assertTrue((self.job / 'native-operation.lock').is_file())
        self.assertIs(exporter._RECOVERY[state['lease']['token']], state)
        self.assertIn(state['lease']['token'], exporter._HELD_GUARDS)

    def assert_not_launched(self):
        self.build.assert_not_called()
        self.activate.assert_not_called()
        self.stage.assert_not_called()

    def test_existing_result_is_exported_without_claiming_new_analysis_or_changing_source(self):
        before = self.snapshot()
        cfg, units = self.cfg.read_bytes(), self.units.read_bytes()
        state = self.export()
        self.assertEqual(state['status'], 'native_xml_export_completed', state)
        self.assertTrue(state['success'])
        for flag in ('solver_invoked', 'ui_input_used', 'new_solver_run_verified',
                     'analysis_complete', 'ready_for_engineering_use'):
            self.assertIs(state[flag], False)
        self.assertEqual(state['scope'], 'export_existing_native_result')
        self.assertEqual(state['source_result_fingerprint']['sha256'], sha(before['MODEL._P']))
        self.assertTrue(state['source_files_unchanged'])
        self.assertTrue(state['view_inputs_unchanged'])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual((self.cfg.read_bytes(), self.units.read_bytes()), (cfg, units))
        self.assertEqual((self.view / 'caesar.cfg').read_bytes(), cfg)
        self.assertEqual((self.view / self.units.name).read_bytes(), units)
        for file in (self.cfg, self.units, self.dll, self.job / 'MODEL._P', self.job / 'CONTROLU',
                     self.job / 'document.json', self.job / 'model.cii'):
            self.assertIn(file, self.guarded_paths)
        parsed = json.loads(Path(state['parsed_results_file']).read_text(encoding='utf-8'))
        self.assertEqual([case['stress_type'] for case in parsed['cases']], ['SUS', 'OPE', 'ALT-SUS'])
        self.assertEqual(parsed['cases'][0]['summary']['max_ratio_percent'], 50)
        self.assertIsNone(parsed['cases'][2]['restraint_rows'])
        pointer = json.loads((self.job / 'native-results.json').read_text(encoding='utf-8'))
        self.assertEqual(pointer['xml_fingerprint'], state['xml_fingerprint'])
        self.assertEqual(pointer['case_summaries'], state['case_summaries'])
        self.assertEqual(json.loads(Path(state['context_file']).read_text(encoding='utf-8'))['status'], 'restored')
        self.assertEqual([p.name for p in self.job.parent.iterdir()], ['r0003'])
        self.assert_released(state)

    def test_local_cfg_and_its_named_units_take_priority_over_global_profile(self):
        cfg, units = self.job / 'caesar.cfg', self.job / 'CUSTOM.FIL'
        cfg.write_bytes(b'UNITS_FILE_NAME = CUSTOM.FIL\n')
        units.write_bytes(b'explicit local custom units')
        state = self.export()
        self.assertTrue(state['success'], state)
        self.assertEqual(state['configuration_source'], str(cfg))
        self.assertEqual(state['units_source'], str(units))
        self.assertEqual((self.view / 'caesar.cfg').read_bytes(), cfg.read_bytes())
        self.assertEqual((self.view / 'CUSTOM.FIL').read_bytes(), units.read_bytes())
        self.assertIn(cfg, self.guarded_paths)
        self.assertIn(units, self.guarded_paths)
        self.assert_released(state)

    def test_job_units_override_system_units_with_same_explicit_name(self):
        local = self.job / 'ENGLISH.FIL'
        local.write_bytes(b'local units distinct from system profile')
        state = self.export()
        self.assertTrue(state['success'], state)
        self.assertEqual(state['units_source'], str(local))
        self.assertEqual((self.view / local.name).read_bytes(), local.read_bytes())
        self.assert_released(state)

    def test_missing_named_units_fails_instead_of_guessing_existing_english_profile(self):
        (self.job / 'caesar.cfg').write_bytes(b'UNITS_FILE_NAME = MISSING.FIL\n')
        state = self.export()
        self.assertFalse(state['success'])
        self.assert_not_launched()
        self.assert_released(state)
        self.assertFalse((self.job / 'native-results.json').exists())

    def test_missing_or_ambiguous_or_unsafe_cfg_never_launches(self):
        self.cfg.unlink()
        state = self.export()
        self.assert_not_launched()
        self.assert_released(state)
        for raw in (b'NO_UNIT_SETTING = ENGLISH.FIL\n',
                    b'UNITS_FILE_NAME=ENGLISH.FIL\nUNITS_FILE_NAME=CUSTOM.FIL\n',
                    b'UNITS_FILE_NAME=../ENGLISH.FIL\n',
                    b'UNITS_FILE_NAME=C:\\elsewhere\\ENGLISH.FIL\n'):
            with self.subTest(cfg=raw):
                self.cfg.write_bytes(raw)
                state = self.export()
                self.assertFalse(state['success'])
                self.assert_not_launched()
                self.assert_released(state)

    def test_missing_or_empty_native_inputs_fail_without_solver_or_publication(self):
        pointer, old = self.old_pointer()
        for name in ('MODEL._P', 'MODEL._A', 'MODEL._J'):
            file = self.job / name
            original = file.read_bytes()
            for missing in (True, False):
                with self.subTest(file=name, missing=missing):
                    if missing:
                        file.unlink()
                    else:
                        file.write_bytes(b'')
                    state = self.export()
                    self.assertFalse(state['success'])
                    self.assertIs(state['solver_invoked'], False)
                    self.assertIs(state['analysis_complete'], False)
                    self.assertEqual(pointer.read_bytes(), old)
                    self.assert_not_launched()
                    self.assert_released(state)
                    file.write_bytes(original)

    def test_unverified_vendor_library_stops_before_compilation(self):
        self.dll.write_bytes(b'different unverified build')
        state = self.export()
        self.assertFalse(state['success'])
        self.assert_not_launched()
        self.assert_released(state)

    def test_foreign_shared_lock_is_preserved_without_touching_model_or_launching(self):
        lock = self.root / 'native-operation.lock'
        lock.write_bytes(b'unknown foreign owner')
        before = self.snapshot()
        state = self.export()
        self.assertEqual(state['status'], 'native_xml_export_busy')
        self.assertEqual(lock.read_bytes(), b'unknown foreign owner')
        self.assertEqual(self.snapshot(), before)
        self.assert_not_launched()
        self.assertFalse((self.job / 'native-operation.lock').exists())

    def test_initial_source_view_mismatch_for_result_cfg_or_units_prevents_native_launch(self):
        copy_view = exporter._copy_view
        pointer, old = self.old_pointer()
        for name in ('MODEL._P', 'caesar.cfg', 'ENGLISH.FIL'):
            def corrupt(*args, _name=name):
                view = copy_view(*args)
                (view / _name).write_bytes(b'copy corruption')
                return view
            with self.subTest(name=name), patch.object(exporter, '_copy_view', side_effect=corrupt):
                state = self.export()
                self.assertFalse(state['success'])
                self.assertTrue(state['source_files_unchanged'])
                self.assert_not_launched()
                self.assert_released(state)
                self.assertEqual(pointer.read_bytes(), old)

    def test_runtime_view_input_mutation_is_a_failure_even_with_valid_xml(self):
        pointer, old = self.old_pointer()
        for name in ('MODEL._P', 'caesar.cfg', 'ENGLISH.FIL'):
            def changed(*args, _name=name, **kwargs):
                result = self.worker(*args, **kwargs)
                (self.view / _name).write_bytes(b'concurrent view mutation')
                return result
            self.stage.side_effect = changed
            with self.subTest(name=name):
                state = self.export()
                self.assertFalse(state['success'])
                self.assertEqual(state['status'], 'native_xml_export_input_changed')
                self.assertTrue(state['source_files_unchanged'])
                self.assertFalse(state['view_inputs_unchanged'])
                self.assertEqual(pointer.read_bytes(), old)
                self.assert_released(state)

    def test_original_changed_or_new_native_file_is_detected_before_pointer_publication(self):
        pointer, old = self.old_pointer()
        for name in ('MODEL._J', 'MODEL.NEW'):
            def changed(*args, _name=name, **kwargs):
                result = self.worker(*args, **kwargs)
                (self.job / _name).write_bytes(b'external write simulated without OS guard')
                return result
            self.stage.side_effect = changed
            with self.subTest(name=name):
                state = self.export()
                self.assertFalse(state['success'])
                self.assertFalse(state['source_files_unchanged'])
                self.assertTrue(state['view_inputs_unchanged'])
                self.assertEqual(pointer.read_bytes(), old)
                self.assert_released(state)

    def test_malformed_xml_after_confirmed_exit_restores_context_but_never_publishes(self):
        pointer, old = self.old_pointer()
        def malformed(*args, **kwargs):
            result = self.worker(*args, **kwargs)
            request = json.loads(Path(args[0][1]).read_text(encoding='utf-8'))
            self.write_result(request, b'<CAESARII><broken>')
            return result
        self.stage.side_effect = malformed
        state = self.export()
        self.assertEqual(state['status'], 'native_xml_export_failed')
        self.assertTrue(state['job_context_restored'])
        self.assertEqual(pointer.read_bytes(), old)
        self.assertFalse((self.view / 'parsed-results.json').exists())
        self.restore.assert_called_once()
        self.assert_released(state)

    def test_xml_with_unverified_native_version_is_not_published(self):
        def changed(*args, **kwargs):
            result = self.worker(*args, **kwargs)
            request = json.loads(Path(args[0][1]).read_text(encoding='utf-8'))
            root = fixture()
            root.set('VERSION', '12.00.00.0000')
            self.write_result(request, ET.tostring(root))
            return result
        self.stage.side_effect = changed
        state = self.export()
        self.assertFalse(state['success'])
        self.assertFalse((self.job / 'native-results.json').exists())
        self.assert_released(state)

    def test_verified_2019_xml_version_with_vendor_build_suffix_is_accepted(self):
        def changed(*args, **kwargs):
            result = self.worker(*args, **kwargs)
            request = json.loads(Path(args[0][1]).read_text(encoding='utf-8'))
            root = fixture()
            root.set('VERSION', '11.00.00.4800,  (Build 190424)')
            self.write_result(request, ET.tostring(root))
            return result
        self.stage.side_effect = changed
        state = self.export()
        self.assertTrue(state['success'], state)
        self.assertIs(state['new_solver_run_verified'], False)
        self.assert_released(state)

    def test_worker_json_flags_and_hash_must_match_independent_xml(self):
        pointer, old = self.old_pointer()
        variants = ({'schema': 'unexpected'}, {'success': False}, {'solver_invoked': True},
                    {'gui_input_used': True}, {'xml_sha256': '0' * 64}, {'xml_bytes': 1})
        for values in variants:
            def changed(*args, _values=values, **kwargs):
                result = self.worker(*args, **kwargs)
                output = self.view / 'worker-result.json'
                record = json.loads(output.read_text(encoding='utf-8'))
                record.update(_values)
                output.write_text(json.dumps(record), encoding='utf-8')
                return result
            self.stage.side_effect = changed
            with self.subTest(values=values):
                state = self.export()
                self.assertFalse(state['success'])
                self.assertTrue(state['job_context_restored'])
                self.assertEqual(pointer.read_bytes(), old)
                self.assert_released(state)

    def test_invalid_json_after_confirmed_worker_exit_does_not_retain_locks(self):
        def changed(*args, **kwargs):
            result = self.worker(*args, **kwargs)
            (self.view / 'worker-result.json').write_bytes(b'{not json')
            return result
        self.stage.side_effect = changed
        state = self.export()
        self.assertEqual(state['status'], 'native_xml_export_failed')
        self.assertTrue(state['job_context_restored'])
        self.assert_released(state)

    def test_confirmed_worker_error_or_timeout_is_not_a_success_despite_valid_xml(self):
        for process in (self.process(status='failed', exit_code=30),
                        self.process(status='timed_out', timed_out=True, exit_code=0)):
            def failed(*args, _process=process, **kwargs):
                self.worker(*args, **kwargs)
                return _process
            self.stage.side_effect = failed
            with self.subTest(process=process):
                state = self.export()
                self.assertEqual(state['status'], 'native_xml_export_failed')
                self.assertEqual(state['failed_process'], process)
                self.assertTrue(state['job_context_restored'])
                self.assertFalse((self.job / 'native-results.json').exists())
                self.assert_released(state)

    def test_unconfirmed_worker_keeps_active_context_sources_and_shared_lease(self):
        process = self.process(status='indeterminate', exit_code=None,
                               process_tree_exit_confirmed=False, owned_processes_remaining=None)
        def unknown(*args, **kwargs):
            self.worker(*args, **kwargs)
            return process
        self.stage.side_effect = unknown
        state = self.export()
        self.assertEqual(state['status'], 'native_xml_export_indeterminate')
        self.assertEqual(state['unconfirmed_process']['process'], process)
        self.assert_retained(state)
        self.restore.assert_not_called()
        context = json.loads(Path(state['context_file']).read_text(encoding='utf-8'))
        self.assertEqual(context['status'], 'active')
        self.assertIn('original_values', context)
        self.assertEqual(self.export()['status'], 'native_xml_export_busy')
        self.stage.assert_called_once()
        self.assertFalse((self.job / 'native-results.json').exists())

    def test_root_exit_without_confirmed_child_tree_exit_keeps_protections(self):
        self.stage.side_effect = None
        self.stage.return_value = self.process(owned_processes_remaining=1)
        state = self.export()
        self.assertEqual(state['status'], 'native_xml_export_indeterminate')
        self.assert_retained(state)
        self.restore.assert_not_called()

    def test_unexpected_launch_callback_exception_is_conservatively_indeterminate(self):
        self.stage.side_effect = RuntimeError('launcher failed without child exit proof')
        state = self.export()
        self.assertEqual(state['status'], 'native_xml_export_indeterminate')
        self.assertEqual(state['unconfirmed_process']['stage'], 'xml_export_worker')
        self.assert_retained(state)
        self.restore.assert_not_called()
        self.assertEqual(state['context_transaction']['status'], 'active')
        self.assertTrue(state['source_files_unchanged'])

    def test_source_audit_failure_does_not_hide_unconfirmed_process_recovery_status(self):
        def changed_then_unknown(*args, **kwargs):
            (self.job / 'MODEL._J').write_bytes(b'concurrent source change under mocked guard')
            raise RuntimeError('launcher exit remains unknown')
        self.stage.side_effect = changed_then_unknown
        state = self.export()
        self.assertEqual(state['status'], 'native_xml_export_indeterminate')
        self.assertFalse(state['source_files_unchanged'])
        self.assert_retained(state)
        self.restore.assert_not_called()

    def prepare_real_build(self):
        source = self.root / 'test-worker.cs'
        source.write_bytes(b'// test source is never compiled')
        framework = self.root / 'windows/Microsoft.NET/Framework/v4.0.30319'
        framework.mkdir(parents=True)
        for name in ('csc.exe', 'System.Web.Extensions.dll'):
            (framework / name).write_bytes(b'test-only placeholder; never loaded')
        self.patch(patch.object(exporter, 'SOURCE', source))
        self.build.side_effect = self.real_build
        return framework, source

    def test_compiler_launch_exception_retains_originals_without_activating_context(self):
        self.prepare_real_build()
        self.stage.side_effect = RuntimeError('compiler launcher exit unknown')
        state = self.export()
        self.assertEqual(state['status'], 'native_xml_export_indeterminate')
        self.assertEqual(state['unconfirmed_process']['stage'], 'build_xml_worker')
        self.assert_retained(state)
        self.activate.assert_not_called()
        self.restore.assert_not_called()

    def test_missing_compiler_before_launch_is_clean_failure_without_context_switch(self):
        framework, _ = self.prepare_real_build()
        (framework / 'csc.exe').unlink()
        state = self.export()
        self.assertEqual(state['status'], 'native_xml_export_failed')
        self.stage.assert_not_called()
        self.activate.assert_not_called()
        self.assert_released(state)

    def test_confirmed_compiler_failure_releases_without_context_activation(self):
        self.prepare_real_build()
        self.stage.side_effect = None
        self.stage.return_value = self.process(status='failed', exit_code=1)
        state = self.export()
        self.assertEqual(state['status'], 'native_xml_export_failed')
        self.assertEqual(state['failed_process']['exit_code'], 1)
        self.activate.assert_not_called()
        self.assert_released(state)

    def test_compiler_uses_only_xml_worker_source_and_pins_new_executable(self):
        framework, source = self.prepare_real_build()
        def compiled_or_exported(argv, **kwargs):
            if Path(argv[0]) == framework / 'csc.exe':
                self.assertEqual(argv[-1], str(source))
                self.assertIn('/platform:x86', argv)
                output = next(value[len('/out:'):] for value in argv if value.startswith('/out:'))
                Path(output).write_bytes(b'test-only compiled worker placeholder')
                return self.process()
            return self.worker(argv, **kwargs)
        self.stage.side_effect = compiled_or_exported
        state = self.export()
        self.assertTrue(state['success'], state)
        self.assertEqual(state['bridge_build']['source_sha256'], sha(source.read_bytes()))
        self.assertEqual(state['bridge_build']['executable_sha256'],
                         sha(Path(state['bridge_build']['executable']).read_bytes()))
        self.assertEqual(self.stage.call_count, 2)
        self.assert_released(state)

    def test_context_restore_conflict_keeps_recovery_credentials_and_blocks_next_export(self):
        self.restore.side_effect = lambda tx: {**tx, 'status': 'manual_recovery_required',
                                              'manual_recovery_required': True}
        state = self.export()
        self.assertEqual(state['status'], 'native_xml_export_manual_recovery_required')
        self.assertFalse(state['job_context_restored'])
        self.assert_retained(state)
        self.assertIn('original_values', state['context_transaction'])
        self.assertFalse((self.job / 'native-results.json').exists())
        self.assertEqual(self.export()['status'], 'native_xml_export_busy')

    def test_context_restore_exception_also_retains_original_values_and_locks(self):
        self.restore.side_effect = RuntimeError('simulated registry restore failure')
        state = self.export()
        self.assertEqual(state['status'], 'native_xml_export_manual_recovery_required')
        self.assert_retained(state)
        self.assertIn('original_values', state['context_transaction'])
        self.assertIn('context_restore_error', state)

    def test_rolled_back_activation_releases_but_partial_conflict_preserves_lease(self):
        transaction = {'schema': native_job_context.SCHEMA, 'status': 'activation_failed',
                       'manual_recovery_required': False,
                       'original_values': {'JobName': {'value': 'ORIGINAL', 'type': 1}}}
        self.activate.side_effect = native_job_context.NativeJobContextError('known rollback', transaction)
        state = self.export()
        self.assertFalse(state['success'])
        self.assertTrue(state['job_context_restored'])
        self.assert_released(state)
        self.stage.assert_not_called()
        self.restore.assert_not_called()
        transaction = {**transaction, 'status': 'manual_recovery_required', 'manual_recovery_required': True}
        self.activate.side_effect = native_job_context.NativeJobContextError('partial activation conflict', transaction)
        state = self.export()
        self.assert_retained(state)
        self.assertEqual(state['context_transaction'], transaction)
        self.stage.assert_not_called()
        self.restore.assert_not_called()

    def test_unknown_context_activation_exception_retains_locks_without_launch(self):
        self.activate.side_effect = RuntimeError('activation result unknown')
        state = self.export()
        self.assertEqual(state['status'], 'native_xml_export_manual_recovery_required')
        self.assertTrue(state['context_activation_state_unknown'])
        self.assert_retained(state)
        self.stage.assert_not_called()
        self.restore.assert_not_called()

    def test_active_context_persistence_is_required_before_worker_starts(self):
        save = exporter._save
        def cannot_persist_active(path, value):
            if path.name.endswith('.context.json') and value.get('status') == 'active':
                raise OSError('simulated context persistence failure')
            save(path, value)
        with patch.object(exporter, '_save', side_effect=cannot_persist_active):
            state = self.export()
        self.assertEqual(state['status'], 'native_xml_export_failed')
        self.assertTrue(state['job_context_restored'])
        self.stage.assert_not_called()
        self.restore.assert_called_once()
        self.assert_released(state)

    def test_worker_changed_after_compilation_is_rejected_before_process_launch(self):
        def changed(directory, lease):
            transaction = self.activated(directory, lease)
            (Path(directory) / 'mock-worker.exe').write_bytes(b'replaced worker')
            return transaction
        self.activate.side_effect = changed
        state = self.export()
        self.assertFalse(state['success'])
        self.assertTrue(state['job_context_restored'])
        self.stage.assert_not_called()
        self.assertFalse((self.job / 'native-results.json').exists())
        self.assert_released(state)

    def test_failed_parsed_evidence_write_never_replaces_previous_pointer(self):
        pointer, old = self.old_pointer()
        save = exporter._save
        def cannot_persist_parsed(path, value):
            if path.name == 'parsed-results.json':
                raise OSError('simulated evidence disk failure')
            save(path, value)
        with patch.object(exporter, '_save', side_effect=cannot_persist_parsed):
            state = self.export()
        self.assertEqual(state['status'], 'native_xml_export_evidence_failed')
        self.assertFalse(state['success'])
        self.assertEqual(pointer.read_bytes(), old)
        self.assertTrue(state['job_context_restored'])
        self.assert_released(state)

    def test_failed_pointer_write_reports_failure_and_preserves_previous_pointer(self):
        pointer, old = self.old_pointer()
        save = exporter._save
        def cannot_publish(path, value):
            if path == pointer:
                raise OSError('simulated pointer publication failure')
            save(path, value)
        with patch.object(exporter, '_save', side_effect=cannot_publish):
            state = self.export()
        self.assertEqual(state['status'], 'native_xml_export_evidence_failed')
        self.assertFalse(state['success'])
        self.assertEqual(pointer.read_bytes(), old)
        self.assertTrue(state['job_context_restored'])
        audit = json.loads(Path(state['audit_file']).read_text(encoding='utf-8'))
        self.assertEqual(audit['status'], state['status'])
        self.assertIs(audit['success'], False)
        self.assert_released(state)

    @unittest.skipUnless(os.name == 'nt', 'Windows临时文件拒写保护验证')
    def test_real_denywrite_handles_protect_only_original_files_and_allow_view_rw(self):
        @contextmanager
        def real_guard(paths):
            with real_read_lease(paths), self.guard(paths):
                yield
        self.guard_mock.side_effect = real_guard
        def inspect_guards(*args, **kwargs):
            for file in (self.job / 'MODEL._P', self.job / 'MODEL._A', self.job / 'MODEL._J',
                         self.cfg, self.units, self.dll):
                with self.subTest(path=file), self.assertRaises(PermissionError):
                    with file.open('r+b'):
                        pass
            for file in (self.view / 'MODEL._P', self.view / 'caesar.cfg', self.view / self.units.name):
                with file.open('r+b'):
                    pass
            return self.worker(*args, **kwargs)
        self.stage.side_effect = inspect_guards
        state = self.export()
        self.assertTrue(state['success'], state)
        self.assert_released(state)

    @unittest.skipUnless(os.name == 'nt', 'Windows临时文件拒写保护验证')
    def test_real_original_denywrite_handles_remain_open_after_unconfirmed_launch(self):
        @contextmanager
        def real_guard(paths):
            with real_read_lease(paths), self.guard(paths):
                yield
        self.guard_mock.side_effect = real_guard
        self.stage.side_effect = RuntimeError('launch exception without exit proof')
        state = self.export()
        self.assertEqual(state['status'], 'native_xml_export_indeterminate')
        self.assert_retained(state)
        for file in (self.job / 'MODEL._P', self.job / 'MODEL._J', self.cfg, self.units):
            with self.subTest(path=file), self.assertRaises(PermissionError):
                with file.open('r+b'):
                    pass
        self.restore.assert_not_called()


if __name__ == '__main__':
    unittest.main()
