"""分析前置条件的过期、错配与缺证据回归；仅使用合成文件，不运行CAESAR。"""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

import analysis_readiness as readiness
import cii_v2
import native_geometry as ng
import native_rigids as nr
from tests.test_document_cii import conditions


class AnalysisReadinessTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='caesar-readiness-')
        self.addCleanup(temporary.cleanup)
        self.job = Path(temporary.name)
        self.element = {'id': 1, 'kind': 'pipe', 'source': '/SOURCE/1', 'pipe': '/DOCUMENT',
                        'branch': '/DOCUMENT', 'n1': 10, 'n2': 20, 'dx': 254, 'dy': 0, 'dz': 0,
                        'diameter_mm': 114.3, 'thickness_mm': 6}
        restraint = {'node': 10, 'type': 'ANC'}
        model = {'units': 'mm', 'nodes': [{'id': 10, 'xyz_mm': [0, 0, 0]}, {'id': 20, 'xyz_mm': [254, 0, 0]}],
                 'elements': [self.element], 'restraints': [restraint], 'tees': [], 'forces': []}
        self.plan = [dict(number=1, type='HYD', expression='WW+HP'),
                     dict(number=2, type='OPE', expression='W+T1+P1'),
                     dict(number=3, type='ALT-SUS', expression='W+P1'),
                     dict(number=4, type='SUS', expression='W+P1'),
                     dict(number=5, type='EXP', expression='L5=L2-L4')]
        cards = conditions()['/DOCUMENT']
        self.payload = {'schema': 'caesar-network/2', 'document_input': True, 'source_model': model,
                        'conditions': {'/DOCUMENT': {'cards': cards}}, 'restraints': [restraint],
                        'load_cases_to_run': deepcopy(self.plan), 'missing_conditions': [],
                        'analysis_blockers': ['静态荷载组合尚未写入并完成原生回显核验。', '源规范与目标版本须单独说明。']}
        self.write_cards()
        # 仅合成已公开于本项目测试的_A几何/指针布局，不使用真实厂商模型。
        data = bytearray(nr.ELEMENT_RECORD_OFFSET)
        data[:32] = ng.SIGNATURE
        struct.pack_into('<3i', data, 32, 1, 0, 0)
        row = bytearray(ng.ELEMENT_BYTES)
        struct.pack_into('<7f', row, nr.POINTER_BYTES, 10, 20, 10, ng.BLANK, ng.BLANK, 4.5, 6 / 25.4)
        data.extend(row)
        data.extend(bytes(nr.POINTER_BYTES))
        data.extend(struct.pack('<22f', *ng.UNIT_FACTORS) + ng.UNIT_LABELS)
        data.extend(struct.pack('<i4f', 1, 10, 0, 0, 0))
        (self.job / 'MODEL._A').write_bytes(data)
        (self.job / 'MODEL._J').write_bytes(b'fixture native load cases; not an actual vendor serialization')
        echo = ['VERS      11.00000', 'UN04     in.lb.', 'UN06     in. F ENGLISH',
                'ELMT     ' + ''.join(f'{v:10.4f}' for v in (10, 20, 10, 0, 0, 4.5, 6 / 25.4, 0)),
                'EL03     ' + ''.join(f'{v:10.4f}' for v in (290, 0, 0, cards['pressure_mpa'] * 145.03773773, 0, 0, 0, 0))]
        (self.job / 'MODEL.NTXT').write_text('\n'.join(echo) + '\n', encoding='utf-8')
        (self.job / 'MODEL.WRN').write_text('fixture: zero native errors and zero warnings', encoding='utf-8')
        self.cases = [{**case, 'alternate_sus_occ': case['type'].startswith('ALT-'), 'exclude': False,
                       'output_status': 'Keep', 'output_type': 'S' if case['number'] == 3 else 'DFS', 'options': {}}
                      for case in self.plan]
        self.cases[2]['associated_ope_case'] = 2
        self.cases[4]['combination_method'] = 'Algebraic'
        self.make_evidence()

    def write_cards(self):
        (self.job / 'cards.json').write_text(json.dumps(self.payload), encoding='utf-8')
        (self.job / 'model.cii').write_text(cii_v2.write_cii(self.payload['source_model'], self.payload['conditions'],
                                                          self.payload['restraints']), encoding='ascii', newline='')

    def make_evidence(self):
        # 这些记录仅供测试验证证据消费契约；不冒充实际运行记录。
        basic = readiness.input_fingerprints(self.job, include_load_cases=False)
        common = {'job': str(self.job), 'input_fingerprint': basic}
        files = {}
        for name in ('MODEL.NTXT', 'MODEL.WRN'):
            path = self.job / name
            files[name] = {'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                           'bytes': path.stat().st_size, 'mtime_ns': path.stat().st_mtime_ns}
        self.error = {**common, 'schema': readiness.ERROR_CHECK_SCHEMA, 'completed': True,
                      'errors': 0, 'warnings': 0, 'files': files}
        self.prepared = {**common, 'schema': readiness.EXECUTION_PREPARATION_SCHEMA, 'cases': deepcopy(self.cases)}
        self.actual = {**common, 'schema': readiness.LOAD_CASE_READBACK_SCHEMA,
                       'input_fingerprint': readiness.input_fingerprints(self.job),
                       'format_verified': True, 'reader_version': 'synthetic-unit-test/1',
                       'unknown_fields': [], 'cases': deepcopy(self.cases)}

    def evaluate(self):
        return readiness.evaluate_analysis_readiness(self.job, error_check=self.error,
                                                      load_case_readback=self.actual, execution_preparation=self.prepared)

    def codes(self, result):
        return {row['code'] for row in result['blockers']}

    def test_current_evidence_recomputes_ready_without_clearing_history_or_writing_files(self):
        before = {path.name: path.read_bytes() for path in self.job.iterdir()}
        result = self.evaluate()
        self.assertTrue(result['ready'], result['blockers'])
        self.assertEqual(result['legacy_analysis_blockers'], self.payload['analysis_blockers'])
        self.assertFalse(result['analysis_complete'])
        self.assertFalse(result['ready_for_engineering_use'])
        self.assertEqual(before, {path.name: path.read_bytes() for path in self.job.iterdir()})

    def test_empty_legacy_blockers_and_saved_plans_do_not_replace_native_evidence(self):
        self.payload['analysis_blockers'] = []
        self.write_cards()
        result = readiness.evaluate_analysis_readiness(self.job)
        self.assertFalse(result['ready'])
        self.assertIn('error_check_unavailable', self.codes(result))
        self.assertIn('load_case_readback_unavailable', self.codes(result))
        self.assertIn('execution_preparation_unavailable', self.codes(result))

    def test_evidence_files_use_same_contract_as_direct_backend_records(self):
        for kind, record in (('error_check', self.error), ('load_case_readback', self.actual),
                             ('execution_preparation', self.prepared)):
            (self.job / readiness.EVIDENCE_FILES[kind]).write_text(json.dumps(record), encoding='utf-8')
        self.assertTrue(readiness.evaluate_analysis_readiness(self.job)['ready'])

    def test_changed_or_empty_j_cannot_reuse_verified_readback(self):
        for content in (b'changed native cases', b''):
            with self.subTest(content=content):
                (self.job / 'MODEL._J').write_bytes(content)
                result = self.evaluate()
                self.assertFalse(result['ready'])
                self.assertIn('load_case_readback_bound', self.codes(result))

    def test_plan_headers_or_unknown_binary_format_are_not_native_readback(self):
        for field, value in (('format_verified', False), ('format_verified', 'true'),
                             ('reader_version', ''), ('unknown_fields', ['combination_method'])):
            with self.subTest(field=field, value=value):
                record = deepcopy(self.actual)
                record[field] = value
                result = readiness.evaluate_analysis_readiness(self.job, error_check=self.error,
                                                                load_case_readback=record, execution_preparation=self.prepared)
                self.assertFalse(result['ready'])
                self.assertIn('native_load_cases_available', self.codes(result))

    def test_job_schema_and_each_current_input_sha_are_required(self):
        for name in readiness.MODEL_INPUTS:
            with self.subTest(name=name):
                original = deepcopy(self.error)
                self.error['input_fingerprint'] = {**self.error['input_fingerprint'], name: '0' * 64}
                result = self.evaluate()
                self.assertFalse(result['ready'])
                self.assertIn('error_check_bound', self.codes(result))
                self.error = original
        for field, value in (('job', str(self.job.parent)), ('schema', 'unknown/1')):
            original = self.prepared[field]
            self.prepared[field] = value
            self.assertIn('execution_preparation_bound', self.codes(self.evaluate()))
            self.prepared[field] = original

    def test_native_error_count_must_be_zero_and_evidence_must_match_files(self):
        for changes in ({'completed': False}, {'completed': 'true'}, {'errors': 1}, {'errors': False},
                        {'warnings': -1}, {'warnings': False}, {'files': {}}):
            with self.subTest(changes=changes):
                original = self.error
                self.error = {**original, **changes}
                result = self.evaluate()
                self.assertFalse(result['ready'])
                self.assertIn('native_error_check', self.codes(result))
                self.error = original
        (self.job / 'MODEL.WRN').write_text('replacement warning report', encoding='utf-8')
        self.assertIn('native_error_check', self.codes(self.evaluate()))

    def test_native_warnings_are_reported_without_claiming_engineering_approval(self):
        self.error['warnings'] = 2
        result = self.evaluate()
        self.assertTrue(result['ready'], result['blockers'])
        self.assertIn('2', result['notes'][0])
        self.assertFalse(result['ready_for_engineering_use'])

    def test_zero_warning_file_can_be_empty_but_native_input_cannot(self):
        (self.job / 'MODEL.WRN').write_bytes(b'')
        self.make_evidence()
        self.assertTrue(self.evaluate()['ready'])
        (self.job / 'MODEL.NTXT').write_bytes(b'')
        self.make_evidence()
        self.assertFalse(self.evaluate()['ready'])

    def test_declared_extra_configuration_dependency_is_checked(self):
        config = self.job / 'MODEL.CFG'
        config.write_text('original native settings', encoding='ascii')
        digest = hashlib.sha256(config.read_bytes()).hexdigest()
        self.error['input_fingerprint'] = {**self.error['input_fingerprint'], 'MODEL.CFG': digest}
        self.assertTrue(self.evaluate()['ready'])
        config.write_text('changed native settings', encoding='ascii')
        self.assertIn('error_check_bound', self.codes(self.evaluate()))

    def test_duplicate_json_keys_do_not_hide_stale_evidence(self):
        path = self.job / readiness.EVIDENCE_FILES['load_case_readback']
        text = json.dumps(self.actual)
        path.write_text(text[:-1] + ',"format_verified":false}', encoding='utf-8')
        result = readiness.evaluate_analysis_readiness(self.job, error_check=self.error,
                                                        execution_preparation=self.prepared)
        self.assertFalse(result['ready'])
        self.assertIn('load_case_readback_unavailable', self.codes(result))

    def test_tampered_cii_is_rechecked_even_with_refreshed_backend_fingerprints(self):
        path = self.job / 'model.cii'
        lines = path.read_text(encoding='ascii').splitlines()
        index, column = lines.index('#$ ELEMENTS') + 2, 2 + 3 * 13
        lines[index] = lines[index][:column] + f'{999:13.6E}' + lines[index][column + 13:]
        path.write_text('\r\n'.join(lines) + '\r\n', encoding='ascii', newline='')
        self.make_evidence()
        self.assertIn('generated_cards', self.codes(self.evaluate()))

    def test_native_geometry_is_reread_instead_of_trusting_cached_verified_flags(self):
        path = self.job / 'MODEL._A'
        data = bytearray(path.read_bytes())
        struct.pack_into('<f', data, ng.HEADER_BYTES + 5 * 4, 8)
        path.write_bytes(data)
        (self.job / 'native-geometry.json').write_text('{"verified":true}', encoding='utf-8')
        self.payload['native_geometry_verified'] = True
        (self.job / 'cards.json').write_text(json.dumps(self.payload), encoding='utf-8')
        self.make_evidence()
        self.assertIn('native_geometry', self.codes(self.evaluate()))

    def test_mismatched_native_temperature_cannot_be_hidden_by_error_check_success(self):
        path = self.job / 'MODEL.NTXT'
        path.write_text(path.read_text(encoding='utf-8').replace('  290.0000', '  190.0000'), encoding='utf-8')
        self.make_evidence()
        self.assertIn('native_input_echo', self.codes(self.evaluate()))

    def test_alt_flag_ope_link_combination_method_and_display_are_verified_separately(self):
        changes = [(2, 'alternate_sus_occ', False), (2, 'associated_ope_case', 1),
                   (4, 'combination_method', 'Scalar'), (2, 'output_type', 'DFS'),
                   (0, 'exclude', True), (3, 'output_status', 'Suppress')]
        for index, field, value in changes:
            with self.subTest(index=index, field=field):
                original = deepcopy(self.actual)
                self.actual['cases'][index][field] = value
                self.assertFalse(self.evaluate()['ready'])
                self.actual = original

    def test_own_l5_label_can_differ_but_plus_or_wrong_dependency_cannot(self):
        self.actual['cases'][4]['expression'] = 'L2 - L4'
        self.actual['cases'][2]['type'] = 'SUS'
        self.assertTrue(self.evaluate()['ready'])
        for expression in ('L2+L4', 'L2-L3', 'L6=L2-L4'):
            with self.subTest(expression=expression):
                self.actual['cases'][4]['expression'] = expression
                self.assertFalse(self.evaluate()['ready'])

    def test_missing_extra_duplicate_or_reordered_native_cases_do_not_cover_plan(self):
        for cases in (self.cases[:-1], self.cases + [{**self.cases[-1], 'number': 6}],
                      self.cases + [self.cases[-1]], list(reversed(self.cases))):
            with self.subTest(numbers=[case['number'] for case in cases]):
                self.actual['cases'] = deepcopy(cases)
                self.assertFalse(self.evaluate()['ready'])

    def test_execution_plan_cannot_silently_change_source_identity_or_omit_critical_options(self):
        for index, field, value in ((4, 'expression', 'L2+L4'), (2, 'associated_ope_case', None),
                                   (4, 'combination_method', None), (0, 'exclude', None),
                                   (0, 'output_status', 'Suppress')):
            with self.subTest(index=index, field=field):
                original = deepcopy(self.prepared)
                self.prepared['cases'][index][field] = value
                self.assertIn('execution_cases', self.codes(self.evaluate()))
                self.prepared = original

    def test_explicit_advanced_options_are_compared_and_extra_actual_values_are_retained(self):
        self.prepared['cases'][0]['options'] = {'elastic_modulus': 'EC'}
        self.actual['cases'][0]['options'] = {'elastic_modulus': 'EC', 'friction_multiplier': 1}
        result = self.evaluate()
        self.assertTrue(result['ready'], result['blockers'])
        record = next(row for row in result['checks'] if row['code'] == 'native_load_cases')
        self.assertEqual(record['actual'][0]['options']['friction_multiplier'], 1)
        self.actual['cases'][0]['options']['elastic_modulus'] = 'EH1'
        self.assertIn('native_load_cases', self.codes(self.evaluate()))

    def test_advanced_option_comparison_reuses_native_print_precision_tolerance(self):
        self.prepared['cases'][0]['options'] = {'friction_multiplier': .1, 'elastic_modulus': 'EC'}
        self.actual['cases'][0]['options'] = {'friction_multiplier': .10000000149011612, 'elastic_modulus': 'ec'}
        self.assertTrue(self.evaluate()['ready'])
        self.actual['cases'][0]['options']['friction_multiplier'] = .11
        self.assertIn('native_load_cases', self.codes(self.evaluate()))

    def test_static_check_is_recomputed_when_last_constraint_is_removed(self):
        self.payload['restraints'] = []
        self.payload['source_model']['restraints'] = []
        self.payload['static_check'] = {'summary': {'static_valid': True}}
        self.write_cards()
        self.make_evidence()
        self.assertIn('static_model', self.codes(self.evaluate()))

    def test_input_change_during_check_invalidates_whole_readiness(self):
        original = readiness.verify_native_rigids

        def changing_reader(path, model):
            record = original(path, model)
            (self.job / 'MODEL._J').write_bytes(b'changed while readiness was checking')
            return record

        with patch.object(readiness, 'verify_native_rigids', side_effect=changing_reader):
            self.assertIn('inputs_unchanged_during_check', self.codes(self.evaluate()))


if __name__ == '__main__':
    unittest.main()
