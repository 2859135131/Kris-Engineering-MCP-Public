"""20字段工况、编译缓存及进程证据；全部进程均为mock，不加载厂商程序集。"""

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import adapter
import native_load_cases as cases
import native_operations


def plan():
    return [{'number': 1, 'type': 'HYD', 'expression': 'WW+HP'},
            {'number': 2, 'type': 'OPE', 'expression': 'W+T1+P1'},
            {'number': 3, 'type': 'ALT-SUS', 'expression': 'W+P1'},
            {'number': 4, 'type': 'SUS', 'expression': 'W+P1'},
            {'number': 5, 'type': 'EXP', 'expression': 'L5=L2-L4'}]


def enum(name, code):
    return {'name': name, 'code': code}


def native_rows():
    rows = []
    for source in plan():
        number = source['number']; alternate = source['type'].startswith('ALT-')
        stress = source['type'].removeprefix('ALT-')
        rows.append({'number': number, 'exclude': False, 'name': 'native-case-' + str(number),
                     'definition': source['expression'], 'stress_type': enum(stress, {'HYD': 6, 'OPE': 3, 'SUS': 1, 'EXP': 0}[stress]),
                     'alternate_sus_occ': alternate, 'load_cycles': None,
                     'output_status': enum('Keep', 0), 'output_type': enum('S', 6) if alternate else enum('DFS', 0),
                     'combination_method': enum('Algebraic', 0) if number == 5 else enum('UNDEFINED', -1),
                     'snubbers_active': False, 'hanger_stiffness': enum('AsDesigned', 2),
                     'elastic_modulus': enum('EC', 0), 'elbow_stiffening_pressure': enum('PMax', 0),
                     'elbow_stiffening_elastic_modulus': enum('EC', 0), 'sus_occ_case_sh': enum('Sh_Min', 0),
                     'friction_multiplier': 0., 'occ_load_factor': None,
                     'flange_analysis_temperature': enum('None', 0), 'limit_state_load_type': enum('None', 0)})
    return rows


class CaseMappingTests(unittest.TestCase):
    def test_defaults_are_explicit_trial_policy_and_alt_is_not_plain_sustained(self):
        result = cases.requested_cases({'load_cases_to_run': plan()})
        self.assertEqual(result['cases'][2]['stress_type'], 'SUS')
        self.assertIs(result['cases'][2]['alternate_sus_occ'], True)
        self.assertEqual(result['cases'][2]['output_type'], 'S')
        self.assertEqual(result['cases'][4]['definition'], 'L2-L4')
        self.assertEqual(result['cases'][4]['combination_method'], 'Algebraic')
        self.assertEqual(result['provenance'][4]['fields']['combination_method'], 'trial_execution_policy')
        self.assertNotIn('elastic_modulus', result['cases'][0])

    def test_source_canonical_options_are_preserved_including_zero_and_scalar_method(self):
        source = plan()
        source[0].update(exclude=True, output_status='SUPPRESS', load_cycles=0, friction_multiplier=0.)
        source[-1].update(combination_method='SCALAR', options={'elastic_modulus': 'EC'}, name='source custom name')
        result = cases.requested_cases({'load_cases_to_run': source})
        self.assertTrue(result['cases'][0]['exclude'])
        self.assertEqual(result['cases'][0]['output_status'], 'Suppress')
        self.assertEqual(result['cases'][0]['load_cycles'], 0)
        self.assertEqual(result['cases'][0]['friction_multiplier'], 0.)
        self.assertEqual(result['cases'][-1]['combination_method'], 'Scalar')
        self.assertEqual(result['cases'][-1]['elastic_modulus'], 'EC')
        self.assertEqual(result['provenance'][-1]['fields']['combination_method'], 'current_cards_plan')

    def test_unmapped_source_text_is_disclosed_without_guessing_its_defaults(self):
        source = plan(); source[0]['raw_options'] = {'Elastic Modulus': 'EC', 'Keep/Discard': 'Keep'}
        result = cases.requested_cases({'load_cases_to_run': source})
        self.assertEqual(result['unmapped_source_options'][0]['raw_options'], source[0]['raw_options'])
        self.assertNotIn('elastic_modulus', result['cases'][0])

    def test_explicit_empty_current_plan_does_not_fall_back_to_a_stale_source_plan(self):
        with self.assertRaises(ValueError):
            cases.requested_cases({'load_cases_to_run': [], 'source_model': {'load_cases': plan()}})

    def test_legacy_expression_type_labels_and_native_definition_alias_are_supported(self):
        result = cases.requested_cases({'load_cases_to_run': ['W+T1+P1 (OPE)', 'W+P1 (SUS)', 'L1-L2 (EXP)']})
        self.assertEqual(result['cases'][-1]['definition'], 'L1-L2')
        native = [{'number': 1, 'stress_type': 'SUS', 'definition': 'W+P1'}]
        self.assertEqual(cases.requested_cases({'load_cases_to_run': native})['cases'][0]['definition'], 'W+P1')

    def test_overrides_cannot_change_identity_or_use_boolean_numeric_coercion(self):
        for changed in ({'number': True}, {'stress_type': 'OPE'}, {'alternate_sus_occ': 1},
                        {'definition': 'W+P2'}, {'output_status': {'name': 'Keep', 'code': 1}},
                        {'load_cycles': 1.5}, {'friction_multiplier': float('nan')}, {'snubbers_active': 'false'}):
            with self.subTest(changed=changed):
                overrides = [{} for _ in plan()]; overrides[2] = changed
                with self.assertRaises(ValueError):
                    cases.requested_cases({'load_cases_to_run': plan()}, overrides)

    def test_legal_override_is_recorded_without_rewriting_source_identity(self):
        overrides = [{} for _ in plan()]
        overrides[2] = {'friction_multiplier': 0., 'output_status': 'Suppress'}
        result = cases.requested_cases({'load_cases_to_run': plan()}, overrides)
        self.assertTrue(result['cases'][2]['alternate_sus_occ'])
        self.assertEqual(result['cases'][2]['friction_multiplier'], 0.)
        self.assertEqual(result['provenance'][2]['fields']['friction_multiplier'], 'call_override')

    def test_conflicting_source_aliases_or_options_fail_instead_of_last_wins(self):
        source = plan(); source[-1]['definition'] = 'L2-L3'
        with self.assertRaises(ValueError):
            cases.requested_cases({'load_cases_to_run': source})
        source = plan(); source[0].update(friction_multiplier=1., options={'friction_multiplier': 0.})
        with self.assertRaises(ValueError):
            cases.requested_cases({'load_cases_to_run': source})

    def test_bad_dependencies_alt_association_and_expression_grammar_fail_before_native_calls(self):
        invalid = [plan()[:1] + [{'number': 2, 'type': 'EXP', 'expression': 'L2-L1'}],
                   [{'number': 1, 'type': 'ALT-SUS', 'expression': 'W+P1'}],
                   [{'number': 1, 'type': 'OPE', 'expression': 'W+P1'},
                    {'number': 2, 'type': 'EXP', 'expression': 'L1'},
                    {'number': 3, 'type': 'SUS', 'expression': 'W+P1'}],
                   [{'number': 1, 'type': 'SUS', 'expression': '(W+P1)'}]]
        for source in invalid:
            with self.subTest(source=source), self.assertRaises(ValueError):
                cases.requested_cases({'load_cases_to_run': source})

    def test_weighted_combination_is_preserved(self):
        source = plan()[:2] + [{'number': 3, 'type': 'EXP', 'expression': '1.5L1-.5L2'}]
        self.assertEqual(cases.requested_cases({'load_cases_to_run': source})['cases'][-1]['definition'], '1.5L1-.5L2')

    def test_twenty_field_readback_normalizes_identity_and_preserves_zero(self):
        source = native_rows(); before = deepcopy(source)
        result = cases.normalize_readback(source)
        self.assertEqual(result[2]['type'], 'ALT-SUS')
        self.assertEqual(result[2]['associated_ope_case'], 2)
        self.assertEqual(result[-1]['combination_method'], 'ALGEBRAIC')
        self.assertEqual(result[0]['options']['friction_multiplier'], 0.)
        self.assertEqual(source, before)

    def test_malformed_readback_types_fields_and_enum_codes_cannot_verify(self):
        bad = [('number', True), ('number', 1.), ('alternate_sus_occ', 'false'), ('exclude', 0),
               ('load_cycles', 2.2), ('friction_multiplier', 10 ** 400), ('occ_load_factor', float('inf')),
               ('stress_type', {'name': 'HYD', 'code': 3}), ('output_status', 'UNDEFINED')]
        for field, value in bad:
            with self.subTest(field=field, value_type=type(value).__name__):
                source = native_rows(); source[0][field] = value
                with self.assertRaises(ValueError):
                    cases.normalize_readback(source)
        source = native_rows(); source[0].pop('name')
        with self.assertRaises(ValueError):
            cases.normalize_readback(source)


class WorkerEvidenceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='caesar-native-cases-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.job = self.root / 'jobs' / 'trial'; self.job.mkdir(parents=True)
        (self.job / 'cards.json').write_text('{}', encoding='utf-8')
        (self.job / 'MODEL._A').write_bytes(b'mocked current physical input; never passed to vendor code')
        (self.job / 'MODEL._J').write_bytes(b'mocked persisted native cases; never parsed by vendor code')
        self.source = self.root / 'repo' / 'native_bridge' / 'slce_worker.cs'
        self.source.parent.mkdir(parents=True); self.source.write_text('// self-authored synthetic compiler input', encoding='utf-8')
        self.install = self.root / 'install'; self.install.mkdir()
        pins = {}
        for name in ('SLCEData.dll', 'SLCEDataHandler.dll', 'SLCEditor.exe'):
            raw = ('mock never loaded ' + name).encode('ascii')
            (self.install / name).write_bytes(raw); pins[name] = hashlib.sha256(raw).hexdigest()
        windows = self.root / 'windows'
        framework = windows / 'Microsoft.NET' / 'Framework' / 'v4.0.30319'
        for name in ('csc.exe', 'System.Web.Extensions.dll', 'System.Xaml.dll', 'WPF/WindowsBase.dll',
                     'WPF/PresentationCore.dll', 'WPF/PresentationFramework.dll'):
            target = framework / name; target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b'mock compiler/reference never executed')
        changes = [patch.object(adapter, 'ROOT', self.root), patch.object(adapter, 'INSTALL', self.install),
                   patch.object(cases, 'SOURCE', self.source), patch.object(cases, 'PROFILE_PINS', pins),
                   patch.dict(os.environ, {'WINDIR': str(windows)}, clear=False)]
        for change in changes:
            change.start(); self.addCleanup(change.stop)
        os.environ.pop('CAESAR_JOBS_DIR', None)
        self.lease = native_operations.acquire(str(self.job), 'unit_test_load_cases')
        self.addCleanup(lambda: native_operations.release(self.lease))
        change = patch('native_process.run_stage', side_effect=self.spawn)
        self.stage = change.start(); self.addCleanup(change.stop)
        self.result_mutation = None
        self.bad_json = False
        self.stage_result = {'status': 'completed', 'exit_code': 0, 'process_tree_exit_confirmed': True}
        self.build = cases.build_worker(str(self.job), source=self.source)
        self.stage.reset_mock()

    def spawn(self, argv, **kwargs):
        if Path(argv[0]).name == 'csc.exe':
            output = next(value[5:] for value in argv if value.startswith('/out:'))
            Path(output).write_bytes(b'mock x86 worker executable; never executed')
            self.assertIn('/reference:' + str(Path(os.environ['WINDIR']) / 'Microsoft.NET/Framework/v4.0.30319/System.Xaml.dll'), argv)
        else:
            request = json.loads(Path(argv[1]).read_text(encoding='utf-8')); output = Path(argv[2])
            if self.bad_json:
                output.write_text('{broken json', encoding='utf-8')
                return self.stage_result
            operation = request['operation']; original_j = request['model_j_sha256']
            if operation != 'read':
                (self.job / 'MODEL._J').write_bytes(b'mocked newly saved native case data')
            digest = lambda name: hashlib.sha256((self.job / name).read_bytes()).hexdigest()
            a_digest, j_digest = digest('MODEL._A'), digest('MODEL._J')
            status = {'read': 'native_load_cases_read', 'apply_cases': 'native_load_cases_saved_pending_new_process_readback',
                      'save_roundtrip': 'native_load_cases_saved_pending_new_process_readback',
                      'prepare_analysis': 'native_analysis_prepared_pending_solver'}[operation]
            result = {'schema': cases.RESULT_SCHEMA, 'status': status, 'operation': operation,
                      'job_directory': str(self.job), 'parent_root': str(self.root), 'lease_token': self.lease['token'],
                      'model_a_sha256': a_digest, 'final_model_a': {'sha256': a_digest},
                      'input_j': {'sha256': original_j}, 'output_j': {'sha256': j_digest},
                      'final_j': {'sha256': j_digest}, 'file_sha256': j_digest,
                      'unknown_fields': [], 'solver_invoked': False, 'case_count': 5, 'cases': native_rows(),
                      'format_verified': operation == 'read', 'persisted_readback_verified': operation == 'read',
                      'analysis_prepared': operation == 'prepare_analysis'}
            if self.result_mutation:
                self.result_mutation(result)
            output.write_text(json.dumps(result), encoding='utf-8')
        return self.stage_result

    def run_worker(self, **kwargs):
        return cases.run_worker(str(self.job), self.lease, 'read', build=self.build, **kwargs)

    def test_profile_pins_are_checked_without_loading_assemblies(self):
        self.assertTrue(cases.verify_profile()['verified'])
        (self.install / 'SLCEData.dll').write_bytes(b'unknown build')
        record = cases.verify_profile()
        self.assertFalse(record['verified'])
        with self.assertRaises(ValueError):
            self.run_worker()
        self.stage.assert_not_called()

    def test_compiled_cache_is_reused_only_with_current_job_source_and_compiler(self):
        self.assertEqual(cases.build_worker(str(self.job), source=self.source), self.build)
        self.stage.assert_not_called()
        compiler = Path(self.build['compiler']); compiler.write_bytes(b'different compiler')
        with self.assertRaises(ValueError):
            cases.build_worker(str(self.job), source=self.source)

    def test_build_passes_private_temp_under_the_actual_compiler_working_directory(self):
        self.source.write_text('// compile with private temp', encoding='utf-8')
        record = cases.build_worker(str(self.job), source=self.source)
        call = self.stage.call_args
        self.assertEqual(call.kwargs['temp_directory'], Path(record['executable']).parent / 'temp')
        self.assertEqual(call.kwargs['cwd'], Path(record['executable']).parent)
        self.assertTrue(call.kwargs['temp_directory'].is_dir())

    def test_orphan_executable_and_failure_log_are_preserved_and_never_adopted(self):
        self.source.write_text('// retry legacy failure', encoding='utf-8')
        base = self.job / 'native-bridge' / ('slce_worker-' + cases.sha(self.source)[:16])
        base.mkdir()
        orphan, log = base / 'slce_worker.exe', base / 'compile.log'
        orphan.write_bytes(b'unproven executable')
        log.write_bytes(b'original CS0016 evidence')
        record = cases.build_worker(str(self.job), source=self.source)
        self.assertNotEqual(Path(record['executable']), orphan)
        self.assertEqual(orphan.read_bytes(), b'unproven executable')
        self.assertEqual(log.read_bytes(), b'original CS0016 evidence')
        self.stage.assert_called_once()
        self.stage.reset_mock()
        self.assertEqual(cases.build_worker(str(self.job), source=self.source), record)
        self.stage.assert_not_called()

    def test_failed_attempt_can_retry_in_a_new_directory_without_overwriting_evidence(self):
        self.source.write_text('// retry current failure', encoding='utf-8')
        self.stage_result = {'status': 'failed', 'exit_code': 1, 'process_tree_exit_confirmed': True}
        with self.assertRaises(cases.NativeWorkerError):
            cases.build_worker(str(self.job), source=self.source)
        first = self.stage.call_args.kwargs['cwd']
        (first / 'compile.log').write_bytes(b'first failure')
        self.stage_result = {'status': 'completed', 'exit_code': 0, 'process_tree_exit_confirmed': True}
        record = cases.build_worker(str(self.job), source=self.source)
        self.assertNotEqual(Path(record['executable']).parent, first)
        self.assertEqual((first / 'compile.log').read_bytes(), b'first failure')
        self.assertFalse((first / 'build.json').exists())

    def test_legacy_valid_build_remains_reusable_but_tampered_attempt_proof_is_rejected(self):
        record = dict(self.build)
        original = Path(record['executable'])
        base = original.parent.parent
        legacy = base / original.name
        legacy.write_bytes(original.read_bytes())
        record['executable'] = str(legacy)
        record.pop('build_attempt')
        (base / 'build.json').write_text(json.dumps(record), encoding='utf-8')
        self.assertEqual(cases.build_worker(str(self.job), source=self.source), record)
        self.stage.assert_not_called()
        (base / 'build.json').write_text(json.dumps(self.build), encoding='utf-8')
        (original.parent / 'build.json').write_text('{}', encoding='utf-8')
        with self.assertRaises(ValueError):
            cases.build_worker(str(self.job), source=self.source)
        self.stage.assert_not_called()

    def test_foreign_executable_or_forged_build_schema_is_rejected_before_worker_launch(self):
        outside = self.root / 'outside.exe'; outside.write_bytes(Path(self.build['executable']).read_bytes())
        for changed in ({'executable': str(outside)}, {'schema': 'forged-build'}):
            with self.subTest(changed=changed):
                record = {**self.build, **changed}
                with self.assertRaises(ValueError):
                    cases.run_worker(str(self.job), self.lease, 'read', build=record)
                self.stage.assert_not_called()

    def test_compile_indeterminate_error_preserves_process_tree_record(self):
        self.source.write_text('// new compilation version', encoding='utf-8')
        self.stage_result = {'status': 'indeterminate', 'exit_code': None, 'process_tree_exit_confirmed': False}
        with self.assertRaises(cases.NativeWorkerError) as captured:
            cases.build_worker(str(self.job), source=self.source)
        self.assertEqual(captured.exception.process, self.stage_result)
        self.assertFalse(captured.exception.execution['process']['process_tree_exit_confirmed'])

    def test_failed_proof_persistence_preserves_confirmed_compiler_exit(self):
        self.source.write_text('// successful compiler, failed evidence write', encoding='utf-8')
        with patch.object(cases, '_write_new', side_effect=PermissionError('proof write denied')):
            with self.assertRaises(cases.NativeWorkerError) as raised:
                cases.build_worker(str(self.job), source=self.source)
        self.assertEqual(raised.exception.process['exit_code'], 0)
        self.assertTrue(raised.exception.process['process_tree_exit_confirmed'])

    def test_read_success_binds_parent_root_lease_operation_and_actual_input_files(self):
        record = self.run_worker()
        self.assertTrue(record['success'], record['validation_errors'])
        request = json.loads(Path(record['request']).read_text(encoding='utf-8'))
        self.assertEqual(request['parent_root'], str(self.root))
        self.assertEqual(request['lease'], self.lease)
        self.assertTrue(record['result']['persisted_readback_verified'])

    def test_schema_and_exit_zero_cannot_hide_wrong_status_identity_or_fingerprints(self):
        changes = [{'status': 'native_load_cases_worker_failed'}, {'operation': 'apply_cases'},
                   {'job_directory': str(self.root / 'another-job')}, {'parent_root': str(self.root / 'fake-root')},
                   {'lease_token': 'stale-owner'}, {'model_a_sha256': 'stale-A'}, {'file_sha256': 'stale-J'},
                   {'final_j': {'sha256': 'changed-after-cleanup'}}, {'case_count': True},
                   {'unknown_fields': ['unmapped']}, {'cleanup_error': 'cleanup failed'}, {'solver_invoked': True},
                   {'persisted_readback_verified': False}]
        for changed in changes:
            with self.subTest(changed=changed):
                self.result_mutation = lambda record, values=changed: record.update(values)
                record = self.run_worker()
                self.assertFalse(record['success'])
                self.assertTrue(record['validation_errors'])

    def test_broken_result_json_keeps_indeterminate_process_information(self):
        self.bad_json = True
        self.stage_result = {'status': 'indeterminate', 'exit_code': None, 'process_tree_exit_confirmed': False}
        record = self.run_worker()
        self.assertFalse(record['success'])
        self.assertEqual(record['process'], self.stage_result)
        self.assertIsNone(record['result'])

    def test_missing_persisted_j_or_illegal_read_overrides_do_not_launch(self):
        with self.assertRaises(ValueError):
            self.run_worker(cases=[{'number': 1, 'definition': 'W+P1', 'stress_type': 'SUS'}])
        (self.job / 'MODEL._J').unlink()
        with self.assertRaises(ValueError):
            self.run_worker()
        self.stage.assert_not_called()

    def test_apply_and_prepare_are_not_persisted_readback_success(self):
        request = cases.requested_cases({'load_cases_to_run': plan()})['cases']
        for operation in ('apply_cases', 'prepare_analysis'):
            record = cases.run_worker(str(self.job), self.lease, operation, cases=request, build=self.build)
            self.assertTrue(record['success'], record['validation_errors'])
            self.assertFalse(record['result']['persisted_readback_verified'])
            self.assertFalse(record['result']['solver_invoked'])

    def test_fake_root_lock_or_replaced_owner_does_not_launch(self):
        forged = {**self.lease, 'root_lock': str(self.root / 'elsewhere' / 'native-operation.lock')}
        with self.assertRaises(ValueError):
            cases.run_worker(str(self.job), forged, 'read', build=self.build)
        Path(self.lease['job_lock']).write_text(json.dumps({**self.lease, 'token': 'other owner'}), encoding='utf-8')
        with self.assertRaises(ValueError):
            self.run_worker()
        self.stage.assert_not_called()


if __name__ == '__main__':
    unittest.main()
