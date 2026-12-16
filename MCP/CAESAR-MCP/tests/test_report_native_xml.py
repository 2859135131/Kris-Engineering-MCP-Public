"""XML报告只验证既有结果导出，不把它升级为本次求解或当前输入绑定。"""

from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from native_xml_results import load_native_xml_results
from report_data import collect_report_data
from tests.test_native_xml_results import fixture
from tests.test_report_data import ReportDataTests, _write, _sha, _stress_summary, _reference

_setup_inputs = ReportDataTests.setUp
_write_inputs = ReportDataTests.write_inputs
_input_fingerprint = ReportDataTests.input_fingerprint
del ReportDataTests


class ReportNativeXmlTests(unittest.TestCase):
    # 复用输入样本的初始化；不重复运行父类整套ASCII测试。
    write_inputs = _write_inputs
    input_fingerprint = _input_fingerprint

    def setUp(self):
        _setup_inputs(self)
        for name, raw in [('MODEL._A', b'independent native model'), ('MODEL._J', b'independent native cases'),
                          ('MODEL._P', b'independent existing native results'), ('MODEL.NTXT', b'independent current input echo')]:
            (self.job / name).write_bytes(raw)

    def fingerprint(self, path):
        stat = path.stat()
        return {'exists': True, 'sha256': _sha(path), 'bytes': stat.st_size, 'mtime_ns': stat.st_mtime_ns}

    def make_export(self, *, three_cases=False, source_summary=False):
        if source_summary:
            (self.job / 'source.txt').write_text(_stress_summary(), encoding='utf-8')
            self.document['sha256'] = self.payload['sha256'] = _sha(self.job / 'source.txt')
        if three_cases:
            cases = [dict(number=1, type='SUS', expression='W+P1'), dict(number=2, type='OPE', expression='W+T1+P1'),
                     dict(number=3, type='ALT-SUS', expression='W+P1')]
            self.payload['load_cases_to_run'] = deepcopy(cases)
            self.document['load_cases'] = deepcopy(cases)
        self.write_inputs()
        view = self.job / 'native-results' / 'test-token'
        view.mkdir(parents=True)
        copy_names = ('cards.json', 'MODEL._A', 'MODEL._J', 'MODEL.NTXT', 'MODEL._P')
        for name in copy_names:
            (view / name).write_bytes((self.job / name).read_bytes())
        root = fixture()
        model = root.find('PIPINGMODEL')
        model.set('JOBNAME', str(view / 'MODEL._P'))
        if not three_cases:
            for report in list(model):
                if not report.get('LOADCASE').startswith('CASE 1 '):
                    model.remove(report)
        xml = view / 'MODEL_OUTPUT.xml'
        xml.write_bytes(ET.tostring(root))
        archive = view / 'parsed-results.json'
        _write(archive, load_native_xml_results(xml))
        hashes = {name: _sha(view / name) for name in copy_names}
        self.proof = {'schema': 'caesar-native-xml-export/1', 'job': str(self.job),
                      'status': 'native_xml_export_completed', 'success': True,
                      'source_files_unchanged': True, 'view_inputs_unchanged': True, 'job_context_restored': True,
                      'lock_retained': False, 'source_guards_retained': False,
                      'source_result_fingerprint': self.fingerprint(self.job / 'MODEL._P'),
                      'input_fingerprint': {name: _sha(self.job / name) for name in ('cards.json', 'model.cii', 'MODEL._A', 'MODEL._J', 'MODEL.NTXT')},
                      'xml_file': str(xml), 'xml_fingerprint': self.fingerprint(xml), 'parsed_results_file': str(archive),
                      'view_fingerprints_before': hashes, 'view_fingerprints_after': deepcopy(hashes),
                      'worker': {'process': {'status': 'completed', 'exit_code': 0, 'process_tree_exit_confirmed': True,
                                             'owned_processes_remaining': 0, 'finished_epoch_ns': 1, 'timed_out': False}},
                      'context_transaction': {'status': 'restored', 'manual_recovery_required': False},
                      'analysis_complete': False, 'new_solver_run_verified': False}
        _write(self.job / 'native-results.json', self.proof)
        return view

    def test_existing_results_are_shown_without_claiming_a_new_solve(self):
        self.make_export()
        before = {str(path): self.fingerprint(path) for path in self.job.rglob('*') if path.is_file()}
        report = collect_report_data(self.job)
        module = report['module3']
        self.assertEqual(module['status'], 'results_only')
        self.assertTrue(module['result_export_verified'])
        for field in ('analysis_complete', 'native_run_verified', 'new_solver_run_verified', 'ready_for_engineering_use'):
            self.assertFalse(module[field])
        self.assertEqual(module['current_input_solver_binding'], 'pending')
        actual = [row for row in module['rows'] if row['field'] == 'code_stress_mpa']
        self.assertTrue(actual)
        self.assertIsNone(actual[0]['source_value'])
        self.assertAlmostEqual(actual[0]['actual_value'], 6.894757293168361)
        after = {str(path): self.fingerprint(path) for path in self.job.rglob('*') if path.is_file()}
        self.assertEqual(before, after)

    def test_summary_compares_real_xml_values_while_binding_stays_pending(self):
        self.make_export(source_summary=True)
        report = collect_report_data(self.job)
        module = report['module3']
        self.assertEqual(module['status'], 'compared')
        self.assertTrue(module['result_export_verified'])
        self.assertFalse(module['analysis_complete'])
        self.assertEqual(module['comparison_scope']['result_kind'], 'native_xml_stress_summary')
        row = next(row for row in module['rows'] if row['field'] == 'code_stress_mpa')
        self.assertEqual(row['source_value'], 20)
        self.assertAlmostEqual(row['actual_value'], 6.894757293168361)
        self.assertEqual(row['status'], 'difference')
        self.assertIn('待确认', module['summary'][0])

    def test_ope_no_check_and_alt_stress_only_remain_explicit(self):
        self.make_export(three_cases=True)
        cases = collect_report_data(self.job)['module3']['case_summaries']
        self.assertEqual(cases[1]['code_check_status'], 'not_processed')
        self.assertIsNone(cases[1]['summary']['max_ratio_percent'])
        self.assertEqual(cases[2]['stress_type'], 'ALT-SUS')
        self.assertFalse(cases[2]['reports_available']['restraints'])
        self.assertFalse(cases[2]['reports_available']['displacements'])
        self.assertIsNone(cases[2]['summary']['max_translation_mm'])

    def test_changed_a_is_not_disguised_as_only_metadata(self):
        self.make_export()
        _write(self.job / 'gui-analysis-attempt.json', {'started_epoch_ns': 1, 'input_fingerprints': {'MODEL._A': '0' * 64}})
        report = collect_report_data(self.job)
        items = report['module2']['items']
        self.assertTrue(any(item['location'] == 'MODEL._A 求解前后SHA' for item in items))
        self.assertFalse(report['module3']['analysis_complete'])

    def test_changed_input_result_and_view_are_rejected(self):
        view = self.make_export()
        for name in ['cards.json', 'MODEL._A', 'MODEL._J', 'MODEL.NTXT', 'MODEL._P']:
            with self.subTest(name=name):
                path = self.job / name
                raw = path.read_bytes()
                before = path.stat()
                # cards须仍可读取；只变mtime不会突破纯SHA输入绑定，所以改变实际字段。
                path.write_bytes(raw + (b' ' if name == 'cards.json' else b'changed'))
                module = collect_report_data(self.job)['module3']
                self.assertFalse(module.get('result_export_verified', False))
                path.write_bytes(raw)
                import os
                os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        (view / 'MODEL._P').write_bytes(b'another result')
        self.assertFalse(collect_report_data(self.job)['module3']['result_export_verified'])

    def test_export_exit_zero_does_not_override_active_tree_or_restore_failure(self):
        self.make_export()
        mutations = [lambda proof: proof['worker']['process'].update(status='timed_out', timed_out=True),
                     lambda proof: proof['worker']['process'].update(process_tree_exit_confirmed=False),
                     lambda proof: proof['worker']['process'].update(owned_processes_remaining=1),
                     lambda proof: proof.update(job_context_restored=False),
                     lambda proof: proof['context_transaction'].update(status='conflict'),
                     lambda proof: proof['input_fingerprint'].pop('MODEL.NTXT')]
        for index, mutate in enumerate(mutations):
            proof = deepcopy(self.proof)
            mutate(proof)
            _write(self.job / 'native-results.json', proof)
            with self.subTest(index=index):
                module = collect_report_data(self.job)['module3']
                self.assertFalse(module['result_export_verified'])
                self.assertEqual(module['rows'], [])

    def test_tampered_parsed_json_cannot_supply_result_values(self):
        view = self.make_export()
        archive = view / 'parsed-results.json'
        data = json.loads(archive.read_text(encoding='utf-8'))
        data['cases'][0]['stress_rows'][0]['normalized']['code_stress_mpa'] = 999
        _write(archive, data)
        report = collect_report_data(self.job)
        self.assertFalse(report['module3'].get('result_export_verified', False))
        self.assertFalse(report['module3']['analysis_complete'])
        self.assertTrue(any(item['location'] == '原生XML结果' for item in report['module2']['items']))

    def test_reference_table_only_compares_known_intersection(self):
        self.make_export()
        reference = self.job / 'reference.json'
        _write(reference, _reference())
        input_fingerprint = self.input_fingerprint()
        _write(self.job / 'report-evidence.json', {'schema': 'caesar-report-evidence/1', 'job': str(self.job),
               'input_fingerprint': input_fingerprint, 'source_sha256': self.document['sha256'],
               'reference': {'path': str(reference), 'sha256': _sha(reference), 'source_sha256': self.document['sha256']}})
        module = collect_report_data(self.job)['module3']
        self.assertEqual(module['status'], 'compared')
        self.assertEqual(module['comparison_scope']['result_kind'], 'xml_reference_intersection')
        self.assertIn('f_over_a_mpa', module['comparison_scope']['unavailable_native_stress_fields'])
        self.assertNotIn('slp_mpa', {row['field'] for row in module['rows']})
        self.assertFalse(module['native_run_verified'])
