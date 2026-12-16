"""以本项目真实生成的演示输出检查解析，防止报告列、单位和章节误读。"""

from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import reporting

FIXTURES = Path(__file__).parent / 'fixtures'


def requested_payload():
    """DN80演示的已知输入，负公差采用新回显的显式12.5%；不读用户任务文件。"""
    return {
        'source_model': {'elements': [{'N1': 10, 'N2': 20, 'DX': 0, 'DY': 2500, 'DZ': 0, 'DIAM': 88.9, 'THK': 4}]},
        'cards': {
            'insulation_mm': 0, 'temperature_c': 21.11111111111111, 'pressure_mpa': 1,
            'elastic_modulus_mpa': 200000, 'poisson_ratio': 0.3, 'pipe_density_kg_m3': 7850,
            'fluid_density_kg_m3': 1000, 'allowable_mpa': 138, 'yield_mpa': 240,
            'anchor_node': 10, 'ambient_c': 21.11111111111111, 'mill_tolerance_percent': 12.5,
            'corrosion_mm': 0, 'insulation_density_kg_m3': 0,
        },
    }


class ReportingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='caesar-report-test-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.native_text = (FIXTURES / 'dn80-native.out').read_text(encoding='utf-8')

    def parse_modified(self, text):
        path = self.root / 'MODEL.OUT'
        path.write_text(text, encoding='utf-8')
        return reporting.parse_output(path)

    def test_real_native_demonstration_results_match_observed_tables(self):
        result = reporting.parse_output(FIXTURES / 'dn80-native.out')
        self.assertTrue(result['native_solver_output_found'])
        self.assertFalse(result['ready_for_engineering_use'])
        self.assertAlmostEqual(result['max_code_stress_mpa'], 4.818056396473, places=6)
        self.assertEqual(result['max_ratio_percent'], 3.5)
        self.assertEqual([row['node'] for row in result['stresses']], [10, 20])
        endpoint = next(row for row in result['displacements'] if row['node'] == 20)
        self.assertEqual(endpoint['translation_mm'], [0, -0.00254, 0])
        anchor = next(row for row in result['restraints'] if row['node'] == 10)
        self.assertEqual(anchor['force_lb'], [0, -74, 0])
        self.assertEqual(anchor['moment_ft_lb'], [0, 0, 0])
        self.assertTrue(all(row['case'] == 'CASE 1 (SUS) W+P1' for kind in ('stresses', 'displacements', 'restraints') for row in result[kind]))

    def test_numeric_internal_force_rows_are_not_displacements(self):
        # 在位移节之后插入另一个REPORT，保留其余真实应力/约束报告。
        next_report = self.native_text.index('CAESAR II 2019', self.native_text.index('CAESAR II 2019') + 1)
        force_report = ('\nElement Forces REPORT: internal forces\nCASE 1 (SUS) W+P1\n'
                        'Node\tFX lb.\tFY lb.\tFZ lb.\tMX ft.lb.\tMY ft.lb.\tMZ ft.lb.\n'
                        '99\t1\t2\t3\t4\t5\t6\n')
        result = self.parse_modified(self.native_text[:next_report] + force_report + self.native_text[next_report:])
        self.assertEqual([row['node'] for row in result['displacements']], [10, 20])
        self.assertEqual([row['node'] for row in result['stresses']], [10, 20])

    def test_unknown_native_version_is_rejected(self):
        with self.assertRaisesRegex(ValueError, '版本|单位'):
            self.parse_modified(self.native_text.replace('CAESAR II 2019', 'CAESAR II 2025'))

    def test_other_case_types_are_parsed_and_tagged(self):
        """工况类型不再一律拒绝：逐行记录类型与组合式，判据等价性交给报告标注待核验。"""
        result = self.parse_modified(self.native_text.replace('CASE 1 (SUS) W+P1', 'CASE 2 (OPE) W+T1+P1'))
        self.assertEqual([item['number'] for item in result['cases']], [2])
        self.assertEqual(result['case_types'], ['OPE'])
        self.assertEqual(result['cases'][0]['expression'], 'W+T1+P1')
        self.assertEqual({row['case_type'] for row in result['stresses']}, {'OPE'})
        self.assertIn('人工核对', result['case_coverage_note'])

    def test_missing_load_case_is_rejected(self):
        with self.assertRaises(ValueError):
            self.parse_modified(self.native_text.replace('CASE 1 (SUS) W+P1', ''))

    def test_each_report_must_declare_its_own_load_case(self):
        case = 'CASE 1 (SUS) W+P1'
        first = self.native_text.index(case)
        second = self.native_text.index(case, first + len(case))
        # 只去掉应力节工况，不能继续沿用上一张位移报告的CASE。
        text = self.native_text[:second] + self.native_text[second + len(case):]
        with self.assertRaises(ValueError):
            self.parse_modified(text)

    def test_unknown_stress_or_length_unit_is_rejected(self):
        for old, new in (('lb./sq.in.', 'MPa'), ('DY in.', 'DY mm.')):
            with self.subTest(unit=new):
                with self.assertRaisesRegex(ValueError, '版本|单位'):
                    self.parse_modified(self.native_text.replace(old, new))

    def test_non_finite_stress_is_rejected(self):
        for invalid in ('NaN', 'inf', '-inf'):
            with self.subTest(invalid=invalid):
                # 只变更表格的应力值，不变更摘要中的698.8。
                text = self.native_text.replace('\t   698.8\t 20015.2', f'\t{invalid}\t 20015.2')
                self.assertNotEqual(text, self.native_text)
                with self.assertRaisesRegex(ValueError, '非有限'):
                    self.parse_modified(text)

    def test_non_finite_anchor_force_is_rejected(self):
        text = self.native_text.replace('\t       -74\t', '\tNaN\t')
        self.assertNotEqual(text, self.native_text)
        with self.assertRaisesRegex(ValueError, '非有限'):
            self.parse_modified(text)

    def test_stress_header_with_no_data_cannot_claim_results(self):
        filtered = '\n'.join(line for line in self.native_text.splitlines()
                             if not (line.strip().startswith(('10\t', '20\t')) and len(line.strip().split('\t')) >= 12))
        with self.assertRaisesRegex(ValueError, '没有可识别'):
            self.parse_modified(filtered)

    def test_native_input_echo_matches_known_mapped_conditions(self):
        result = reporting.readback(FIXTURES / 'dn80-native.ntxt', requested_payload())
        self.assertTrue(result['mapped_fields_match'])
        self.assertFalse(result['all_conditions_verified'])
        self.assertEqual(result['configuration_default_mill_tolerance_percent'], 12.5)

    def test_changed_requested_pressure_is_detected_in_native_echo(self):
        payload = deepcopy(requested_payload())
        payload['cards']['pressure_mpa'] = 2
        result = reporting.readback(FIXTURES / 'dn80-native.ntxt', payload)
        self.assertFalse(result['mapped_fields_match'])
        failed = [row for row in result['checks'] if not row['matches']]
        self.assertEqual(len(failed), 1)
        self.assertIn('压力', failed[0]['field'])
        self.assertEqual(failed[0]['requested'], 2)
        self.assertAlmostEqual(failed[0]['actual'], 1, places=5)

    def test_zero_requested_mill_tolerance_is_reported_as_native_default_mismatch(self):
        payload = deepcopy(requested_payload())
        payload['cards']['mill_tolerance_percent'] = 0
        result = reporting.readback(FIXTURES / 'dn80-native.ntxt', payload)
        self.assertFalse(result['mapped_fields_match'])
        failed = [row for row in result['checks'] if not row['matches']]
        self.assertEqual(len(failed), 1)
        self.assertIn('公差', failed[0]['field'])
        self.assertEqual(failed[0]['requested'], 0)
        self.assertEqual(failed[0]['actual'], 12.5)


if __name__ == '__main__':
    unittest.main()
