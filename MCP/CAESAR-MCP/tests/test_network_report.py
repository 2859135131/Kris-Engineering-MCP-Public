"""复杂报告解析与真实性回归；不启动CAESAR，不操作UI。

英文表头场景基于本项目自行生成的DN80原生数据构造，非厂商示例模型。
"""

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import network_report

FIXTURES = Path(__file__).parent / 'fixtures'
BRANCH = '/PIPE-A/B1'


def english_output(case='CASE 1 (SUS) W+P1'):
    """保留实测数值/列序，仅转换相关中文表头以验证英文场景。"""
    text = (FIXTURES / 'dn80-native.out').read_text(encoding='utf-8')
    replacements = {'节点位移': 'Displacements', '单元应力': 'Stresses', '约束反力': 'Restraints',
                    '比率 %': 'Ratio %', '节点': 'Node', '许用值': 'Allowable',
                    '平面内': 'In-plane', '平面外': 'Out-plane', '扭转': 'Torsion',
                    '弯曲': 'Bending', '轴向': 'Axial', '规范': 'Code'}
    for old, new in replacements.items():
        text = text.replace(old, new)
    return text.replace('CASE 1 (SUS) W+P1', case)


def model_payload():
    restraint = {'node': 10, 'type': 'ANC', 'source': 'explicit', 'assumed': False, 'reason': '测试边界'}
    element = {'id': 1, 'pipe': '/PIPE-A', 'branch': BRANCH, 'source': '/PIPE-A/TUBE', 'kind': 'pipe',
               'n1': 10, 'n2': 20, 'dx': 0, 'dy': 2500, 'dz': 0, 'diameter_mm': 88.9, 'thickness_mm': 4}
    records = {'temperature_c': {'value': 21.11111111111111, 'source': 'call_override', 'missing': False,
                                'raw': 21.11111111111111, 'reason': '测试显式输入'},
               'ambient_c': {'value': 25, 'source': 'call_override', 'missing': False, 'raw': 25, 'reason': '测试显式输入'}}
    return {
        'schema': 'caesar-network/2', 'sha256': '0' * 64,
        'source_model': {'name': '完整管系测试', 'elements': [element],
                         'nodes': [{'id': 10, 'xyz_mm': [0, 0, 0]}, {'id': 20, 'xyz_mm': [0, 2500, 0]}],
                         'tees': [], 'restraints': [restraint], 'mapping': [], 'missing_fields': [], 'warnings': [],
                         'source_model': {'pipes': [{'pipe': '/PIPE-A', 'branches': [{'name': BRANCH, 'components': []}]}]}},
        'conditions': {BRANCH: {'cards': {'temperature_c': 21.11111111111111, 'pressure_mpa': 1}, 'provenance': records}},
        'missing_conditions': [], 'restraints': [restraint], 'card_mapping': {},
        'load_cases_to_run': ['W+T1+P1 (OPE)', 'W+P1 (SUS)', 'L1-L2 (EXP)'],
    }


class NetworkReportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='caesar-network-report-test-')
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name)
        self.root = self.temp / 'workspace'
        self.job = self.root / 'jobs' / 'trial'
        self.job.mkdir(parents=True)
        self.payload = model_payload()
        self.echo = (FIXTURES / 'dn80-native.ntxt').read_text(encoding='utf-8')
        self.native = english_output()
        self.root_patch = patch.object(network_report.adapter, 'ROOT', self.root)
        self.root_patch.start()
        self.addCleanup(self.root_patch.stop)

    def write(self, name, text):
        path = self.job / name
        path.write_text(text, encoding='utf-8')
        return path

    def parse(self, text):
        return network_report.parse_network_output(self.write('MODEL.OUT', text))

    def write_payload(self):
        self.write('cards.json', json.dumps(self.payload, ensure_ascii=False))

    def multi_output(self):
        return '\n'.join(english_output(case) for case in
                         ('CASE 1 (OPE) W+T1+P1', 'CASE 2 (SUS) W+P1', 'CASE 3 (EXP) L1-L2'))

    def ready_evidence(self):
        """生成本地测试证据，不是运行原生程序；仅供验证采集端是否检查证据。"""
        stamp = time.time_ns() - 5_000_000_000
        files = {}
        for name in ('MODEL.NTXT', 'MODEL.OUT'):
            path = self.job / name
            current = path.stat()
            files[name] = {'exists': True, 'valid_file': True, 'fresh': True, 'bytes': current.st_size,
                           'mtime_ns': current.st_mtime_ns, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
        state = {'status': 'native_output_ready', 'native_output_ready': True, 'exit_code': 0,
                 'run_token': 'fixture-current-run', 'started_epoch_ns': stamp,
                 'started_at': datetime.fromtimestamp(stamp / 1e9, timezone.utc).isoformat(),
                 'finished_at': datetime.now(timezone.utc).isoformat(),
                 'output_baseline': {name: {'exists': False} for name in files},
                 'output_evidence': {'all_fresh': True, 'files': files}, 'ready_for_engineering_use': False}
        self.write('analysis-process.json', json.dumps(state))
        self.write('analysis-proof.json', json.dumps(state))

    def prepare_collect(self, output=None, echo=None, proof=True):
        self.write_payload()
        self.write('MODEL.NTXT', self.echo if echo is None else echo)
        self.write('MODEL.OUT', self.multi_output() if output is None else output)
        if proof:
            self.ready_evidence()
        # 这些测试隔离OUT/NTXT和运行证据逻辑；二进制原生几何由专门测试负责。
        geometry = {'verified': True, 'counts': {}, 'checks': [], 'failures': [],
                    'native_nodes': deepcopy(self.payload['source_model']['nodes']),
                    'native_elements': deepcopy(self.payload['source_model']['elements'])}
        self.write('native-geometry.json', json.dumps(geometry))
        geometry_patch = patch.object(network_report.adapter, 'check_native_geometry', return_value=geometry)
        geometry_patch.start()
        self.addCleanup(geometry_patch.stop)
        rigids_patch = patch.object(network_report.adapter, 'check_native_rigids', return_value={
            'verified': True, 'counts': {}, 'checks': [], 'failures': []})
        rigids_patch.start()
        self.addCleanup(rigids_patch.stop)

    def assert_incomplete(self, result):
        # 原始解析值可保留作为未验证证据；完整性以显式状态及缺项/错误列表为准。
        self.assertFalse(result['analysis_complete'], result)
        self.assertTrue(result['errors'] or result.get('pending') or result['analysis'] is None)
        self.assertFalse(result['ready_for_engineering_use'])

    def test_english_2019_tables_preserve_observed_values_and_units(self):
        result = self.parse(self.native)
        self.assertFalse(result['engineering_ready'])
        self.assertEqual(result['cases'], ['CASE 1 (SUS) W+P1'])
        self.assertEqual([s['node'] for s in result['stresses']], [10, 20])
        self.assertAlmostEqual(result['stresses'][1]['code_stress_mpa'], 4.818056396473, places=7)
        self.assertEqual(result['max_ratio_percent'], 3.5)
        self.assertEqual(result['displacements'][1]['translation_mm'], [0, -.00254, 0])
        self.assertAlmostEqual(result['reactions'][0]['force_n'][1], -74 * 4.448221615)

    def test_multiple_operating_sustained_expansion_tables_keep_own_case(self):
        result = self.parse(self.multi_output())
        self.assertEqual(len(result['stresses']), 6)
        self.assertEqual(set(result['cases']), {'CASE 1 (OPE) W+T1+P1', 'CASE 2 (SUS) W+P1', 'CASE 3 (EXP) L1-L2'})
        self.assertEqual({r['case'] for r in result['reactions']}, set(result['cases']))

    def test_alt_cases_and_own_expression_labels_parse_without_becoming_sus(self):
        text = '\n'.join(english_output(case) for case in
                         ('CASE 3 (Alt-SUS) W+P1', 'CASE 4 (SUS) W+P1', 'CASE 5 (EXP) L5=L2-L4',
                          'CASE 6 (Alt-OCC) W+P1+F1'))
        result = self.parse(text)
        self.assertEqual(set(result['cases']), {'CASE 3 (ALT-SUS) W+P1', 'CASE 4 (SUS) W+P1',
                                               'CASE 5 (EXP) L2-L4', 'CASE 6 (ALT-OCC) W+P1+F1'})

    def test_each_report_requires_its_own_case(self):
        case = 'CASE 1 (SUS) W+P1'
        start = self.native.index('Stresses REPORT:')
        case_pos = self.native.index(case, start)
        text = self.native[:case_pos] + self.native[case_pos + len(case):]
        with self.assertRaises(ValueError):
            self.parse(text)

    def test_unknown_case_cannot_reuse_previous_supported_case(self):
        text = self.native.replace('CASE 1 (SUS) W+P1', 'CASE 1 (DYN) W+P1')
        with self.assertRaises(ValueError):
            self.parse(text)

    def test_mixed_stress_units_are_rejected_even_with_global_english_marker(self):
        text = self.native.replace('\tlb./sq.in.', '\tMPa')
        self.assertIn('lb./sq.in.', text)  # 摘要仍有psi，不能拿全局文本代替每表单位检查。
        with self.assertRaises(ValueError):
            self.parse(text)

    def test_mixed_displacement_units_are_not_silently_skipped(self):
        text = self.native.replace('DX in.', 'DX mm.').replace('DY in.', 'DY mm.').replace('DZ in.', 'DZ mm.')
        with self.assertRaises(ValueError):
            self.parse(text)

    def test_mixed_reaction_force_or_moment_units_are_rejected(self):
        for old, new in [('FX lb.', 'FX N'), ('FY lb.', 'FY N'), ('MX ft.lb.', 'MX N.m'), ('MY ft.lb.', 'MY N.m')]:
            with self.subTest(unit=new), self.assertRaises(ValueError):
                self.parse(self.native.replace(old, new))

    def test_nonfinite_output_and_fractional_nodes_are_rejected(self):
        for invalid in ('NaN', 'inf', '-inf'):
            with self.subTest(value=invalid), self.assertRaises(ValueError):
                self.parse(self.native.replace('\t   698.8\t 20015.2', f'\t{invalid}\t 20015.2'))
        for node in ('10.5', '-10', '0'):
            with self.subTest(node=node), self.assertRaises(ValueError):
                self.parse(self.native.replace('   10\t', f'   {node}\t'))

    def test_numeric_force_rows_cannot_become_displacements(self):
        text = self.native + ('\nElement Forces REPORT: internal forces\nCASE 1 (SUS) W+P1\n'
                              'Node\tFX lb.\tFY lb.\tFZ lb.\tMX ft.lb.\tMY ft.lb.\tMZ ft.lb.\n'
                              '99\t1\t2\t3\t4\t5\t6\n')
        result = self.parse(text)
        self.assertEqual([r['node'] for r in result['displacements']], [10, 20])

    def test_no_stress_table_cannot_claim_results(self):
        rows = [line for line in self.native.splitlines() if not (line.strip().startswith(('10\t', '20\t'))
                                                                  and len(line.strip().split('\t')) >= 12)]
        with self.assertRaises(ValueError):
            self.parse('\n'.join(rows))

    def test_ntxt_known_geometry_section_and_conditions_match(self):
        result = network_report.read_network_echo(self.write('MODEL.NTXT', self.echo), self.payload)
        self.assertTrue(result['mapped_fields_match'])
        self.assertFalse(result['all_conditions_verified'])
        self.assertEqual(len(result['checks']), 9)

    def test_ntxt_requested_pressure_change_is_detected(self):
        changed = deepcopy(self.payload)
        changed['conditions'][BRANCH]['cards']['pressure_mpa'] = 2
        result = network_report.read_network_echo(self.write('MODEL.NTXT', self.echo), changed)
        self.assertFalse(result['mapped_fields_match'])
        self.assertEqual([c['field'] for c in result['checks'] if not c['matches']], ['P1MPa'])

    def test_ntxt_element_count_wrong_units_and_nonfinite_values_reject(self):
        with self.assertRaises(ValueError):
            network_report.read_network_echo(self.write('MODEL.NTXT', self.echo + self.echo), self.payload)
        with self.assertRaises(ValueError):
            network_report.read_network_echo(self.write('MODEL.NTXT', self.echo.replace('ENGLISH', 'SI')), self.payload)
        nonfinite = self.echo.replace('   20.0000', '       NaN')
        self.assertNotEqual(nonfinite, self.echo)
        with self.assertRaises(ValueError):
            network_report.read_network_echo(self.write('MODEL.NTXT', nonfinite), self.payload)

    def test_ntxt_english_name_with_metric_unit_labels_is_not_accepted(self):
        text = self.echo.replace('in.       F', 'mm        C')
        self.assertNotEqual(text, self.echo)
        self.assertIn('ENGLISH', text)
        with self.assertRaises(ValueError):
            network_report.read_network_echo(self.write('MODEL.NTXT', text), self.payload)

    def test_collect_without_outputs_is_pending_not_success(self):
        self.write_payload()
        result = network_report.collect_network(str(self.job))
        self.assertIsNone(result['analysis'])
        self.assertFalse(result['ready_for_engineering_use'])

    def test_collect_current_complete_matching_three_cases_stays_not_engineering_ready(self):
        self.prepare_collect()
        result = network_report.collect_network(str(self.job))
        self.assertIsNotNone(result['analysis'])
        self.assertTrue(result['native_input_readback']['mapped_fields_match'])
        self.assertFalse(result['ready_for_engineering_use'])
        self.assertEqual(result['errors'], [])
        self.assertTrue(result['analysis_complete'], result.get('pending'))

    def test_collect_document_dict_plan_keeps_alt_sus_and_combo_semantics(self):
        self.payload['load_cases_to_run'] = [
            {'number': 1, 'type': 'HYD', 'expression': 'WW+HP'},
            {'number': 2, 'type': 'OPE', 'expression': 'W+T1+P1'},
            {'number': 3, 'type': 'ALT-SUS', 'expression': 'W+P1'},
            {'number': 4, 'type': 'SUS', 'expression': 'W+P1'},
            {'number': 5, 'type': 'EXP', 'expression': 'L5=L2-L4'}]
        output = '\n'.join(english_output(f"CASE {case['number']} ({case['type']}) {case['expression']}")
                           for case in self.payload['load_cases_to_run'])
        self.prepare_collect(output=output)
        with patch.object(network_report, 'write_network_report', return_value='synthetic report suppressed'):
            result = network_report.collect_network(str(self.job))
        self.assertTrue(result['analysis_complete'], result)
        self.assertFalse(result['ready_for_engineering_use'])
        for bad in (output.replace('CASE 3 (ALT-SUS)', 'CASE 3 (SUS)'),
                    output.replace('L5=L2-L4', 'L5=L2+L4'),
                    output.replace('L5=L2-L4', 'L6=L2-L4')):
            self.write('MODEL.OUT', bad)
            self.ready_evidence()
            with patch.object(network_report, 'write_network_report', return_value='synthetic report suppressed'):
                self.assert_incomplete(network_report.collect_network(str(self.job)))

    def test_collect_invalid_duplicate_or_extra_case_identities_remain_incomplete(self):
        self.prepare_collect()
        baseline = deepcopy(self.payload['load_cases_to_run'])
        invalid_plans = [baseline + [{'number': 1, 'type': 'OPE', 'expression': 'W+T1+P1'}],
                         baseline + ['not a defined case'],
                         [{'type': 'OPE', 'expression': 'W+T1+P1'}, *baseline[1:]], baseline[:2]]
        for plan in invalid_plans:
            with self.subTest(plan=plan):
                self.payload['load_cases_to_run'] = plan
                self.write_payload()
                with patch.object(network_report, 'write_network_report', return_value='synthetic report suppressed'):
                    self.assert_incomplete(network_report.collect_network(str(self.job)))

    def test_collect_missing_required_cases_cannot_be_complete(self):
        self.prepare_collect(output=self.native)
        self.assert_incomplete(network_report.collect_network(str(self.job)))

    def test_fresh_stress_output_cannot_override_native_global_coordinate_mismatch(self):
        self.prepare_collect()
        mismatch = {'verified': False, 'status': 'native_geometry_mismatch', 'checks': [], 'failures': [],
                    'reason': '全局起点坐标放大12倍。'}
        self.write('native-geometry.json', json.dumps(mismatch, ensure_ascii=False))
        with patch.object(network_report.adapter, 'check_native_geometry', return_value=mismatch):
            result = network_report.collect_network(str(self.job))
        self.assert_incomplete(result)
        self.assertFalse(result['native_geometry']['verified'])
        self.assertTrue(any('原生几何' in note for note in result['pending']))

    def test_fresh_stress_output_cannot_override_rigid_type_mismatch(self):
        self.prepare_collect()
        mismatch={'verified':False,'status':'native_rigids_mismatch','checks':[], 'failures':[{'field':'rigid_type'}]}
        with patch.object(network_report.adapter,'check_native_rigids',return_value=mismatch):
            result=network_report.collect_network(str(self.job))
        self.assert_incomplete(result)
        self.assertFalse(result['native_rigids']['verified'])

    def test_collect_case_type_alone_does_not_prove_planned_load_combination(self):
        # OPE标签仍在，但删掉T1后不再是请求的W+T1+P1，不能把热工况当完整。
        self.prepare_collect(output=self.multi_output().replace('(OPE) W+T1+P1', '(OPE) W+P1'))
        self.assert_incomplete(network_report.collect_network(str(self.job)))

    def test_collect_input_mismatch_cannot_be_complete(self):
        self.payload['conditions'][BRANCH]['cards']['pressure_mpa'] = 2
        self.prepare_collect()
        self.assert_incomplete(network_report.collect_network(str(self.job)))

    def test_collect_missing_ntxt_cannot_be_complete(self):
        self.prepare_collect()
        (self.job / 'MODEL.NTXT').unlink()
        self.assert_incomplete(network_report.collect_network(str(self.job)))

    def test_collect_unrelated_output_nodes_cannot_be_complete(self):
        unrelated = self.multi_output().replace('   10\t', '   99\t').replace('   20\t', '   100\t')
        self.prepare_collect(output=unrelated)
        self.assert_incomplete(network_report.collect_network(str(self.job)))

    def test_collect_old_outputs_without_current_run_proof_cannot_be_complete(self):
        self.prepare_collect(proof=False)
        self.assert_incomplete(network_report.collect_network(str(self.job)))

    def test_collect_failed_solver_even_with_parseable_outputs_cannot_be_complete(self):
        self.prepare_collect()
        state = json.loads((self.job / 'analysis-process.json').read_text())
        state.update({'status': 'native_solver_failed', 'exit_code': 1, 'native_output_ready': False})
        self.write('analysis-process.json', json.dumps(state))
        self.assert_incomplete(network_report.collect_network(str(self.job)))

    def test_collect_replaced_output_does_not_reuse_previous_ready_evidence(self):
        self.prepare_collect()
        output = self.job / 'MODEL.OUT'
        output.write_text(output.read_text(encoding='utf-8') + '\nchanged after readiness\n', encoding='utf-8')
        self.assert_incomplete(network_report.collect_network(str(self.job)))

    def test_report_uses_current_conditions_instead_of_hardcoded_50_and_20(self):
        self.payload['conditions'][BRANCH]['cards']['temperature_c'] = 70
        self.payload['conditions'][BRANCH]['provenance']['temperature_c'].update({'value': 70, 'raw': 70})
        self.write_payload()
        report = Path(network_report.write_network_report(self.job)).read_text(encoding='utf-8')
        self.assertNotIn('运行温度来自上游50℃', report)
        self.assertNotIn('安装温度缺失默认20℃', report)
        self.assertIn('70', report)
        self.assertIn('25', report)

    def test_report_displays_unverified_result_reason_before_raw_details(self):
        self.write_payload()
        reason = '缺少本轮原生运行证据，解析值尚未验证'
        parsed = self.parse(self.multi_output())
        self.write('results.json', json.dumps({'analysis': parsed, 'analysis_complete': False, 'pending': [reason],
                                               'errors': [], 'ready_for_engineering_use': False}, ensure_ascii=False))
        report = Path(network_report.write_network_report(self.job)).read_text(encoding='utf-8')
        # 不能只把pending藏在收起的原始JSON，结果表附近须可见本次尚未完成。
        visible_summary = report.split('<details>', 1)[0]
        self.assertIn(reason, visible_summary)


if __name__ == '__main__':
    unittest.main()
