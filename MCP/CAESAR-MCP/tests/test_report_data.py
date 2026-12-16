"""报告数据的来源隔离、全量字段、当前求解证据及只读约束。"""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from compare_rkr_results import STRESS_FIELDS
from report_data import collect_report_data


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def _output(expression='W+P1', first_stress=10, second_stress=20):
    # 独立合成的原生输出；参考数据在另一函数中单独给定。
    return ('CAESAR II 2019 Ver.11.00.00.4800\n'
            'B31.3-2016 STRESSES REPORT: Stresses on Elements\n'
            f'CASE 1 (SUS) {expression}\n'
            'Node SLP MPa F/A MPa Bending MPa Torsion MPa SIF/Index In-Plane '
            'SIF/Index Out-Plane SIF/Index Torsion SIF/Index Axial Code MPa Allowable MPa Ratio %\n'
            f'10 0 0 0 0 1 1 1 1 {first_stress} 100 {first_stress}\n'
            f'20 1 -2 3 -4 1.1 1.2 1 1 {second_stress} 100 {second_stress}\n'
            'DISPLACEMENTS REPORT: Nodal Movements\n'
            f'CASE 1 (SUS) {expression}\n'
            'Node DX mm. DY mm. DZ mm. RX rad. RY rad. RZ rad.\n'
            '10 0 0 0 0 0 0\n')


def _reference():
    return {'schema': 'rkr-comparison-reference/1', 'source_report_results_only': True,
            'cases': [{'number': 1, 'stress_type': 'SUS', 'expression': 'W+P1',
                       'stress_rows': [
                           {'node': 10, 'numeric_columns_present': True, 'normalized': dict(zip(STRESS_FIELDS, [0, 0, 0, 0, 1, 1, 1, 1, 9, 100, 9])),
                            'evidence': {'page': 5, 'line': 7, 'raw': 'reference node10'}},
                           {'node': 20, 'numeric_columns_present': True, 'normalized': dict(zip(STRESS_FIELDS, [1, -2, 3, -4, 1.1, 1.2, 1, 1, 20, 100, 20])),
                            'evidence': {'page': 5, 'line': 8, 'raw': 'reference node20'}},
                       ], 'displacement_rows': [{'node': 10, 'normalized': dict(zip(('dx_mm', 'dy_mm', 'dz_mm', 'rx_rad', 'ry_rad', 'rz_rad'), [0] * 6))}],
                       'restraint_rows': []}]}


def _stress_summary(*, case='1 (SUS) W+P1', ratio=20, node=20, code=20, allowable=100,
                    check='CODE STRESS CHECK PASSED'):
    return ('CAESAR II 2019 Ver.11.00.00.4800\nJob:: SUMMARY-CASE\n'
            f'{check}: LOADCASE {case}\n'
            f'Highest Stresses: ( MPa ) LOADCASE {case}\n'
            f'Ratio (%): {ratio} @Node {node}\n'
            f'Code Stress: {code} Allowable Stress: {allowable}\n'
            'Axial Stress: 5 @Node 10\nBending Stress: 3 @Node 20\n'
            'Torsion Stress: -4 @Node 20\nHoop Stress: 6 @Node 10\n'
            'Max Stress Intensity: 20 @Node 20\n')


class ReportDataTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.job = Path(self.temporary.name) / 'r0001'
        self.job.mkdir()
        (self.job / 'source.txt').write_text('Original document input listing; no stress result table.\n', encoding='utf-8')
        evidence = {'page': 7, 'line': 4, 'text': 'Dia= 10 in.', 'raw_value': '10', 'raw_unit': 'in.', 'state': 'explicit'}
        source_element = {'id': 1, 'n1': 10, 'n2': 20, 'kind': 'pipe', 'dx': 1000.0, 'dy': 0.0, 'dz': 0.0,
                          'diameter_mm': 254.0, 'thickness_mm': 10.0,
                          'conditions': {'temperature_c': 100.0, 'pressure_mpa': 1.0,
                                         'temperature_cases_c': [100.0, None, 150.0, None, None, None, None, None, 200.0]},
                          'provenance': {'section.diameter_mm': deepcopy(evidence),
                                         'conditions.temperature_c': {'page': 8, 'line': 5, 'text': 'T1=212 F', 'raw_unit': 'F', 'raw_value': '212'}}}
        self.case = {'number': 1, 'type': 'SUS', 'expression': 'W+P1',
                     'provenance': {'page': 6, 'line': 4, 'text': '1 (SUS) W+P1'}}
        self.document = {'schema': 'piping-document/1', 'source': str(self.job / 'source.txt'), 'format': 'txt',
                         'sha256': _sha(self.job / 'source.txt'), 'name': '独立测试管系',
                         'elements': [source_element], 'nodes': [], 'forces': [], 'restraints': [], 'tees': [],
                         'configuration': {}, 'load_cases': [deepcopy(self.case)], 'review_issues': [], 'missing_fields': []}
        prepared = {**deepcopy(source_element), 'branch': 'document-element-1', 'pipe': '独立测试管系'}
        self.payload = {'schema': 'caesar-network/2', 'document_input': True, 'name': '独立测试管系', 'revision': 'r0001',
                        'source': str(self.job / 'source.txt'), 'sha256': self.document['sha256'],
                        'source_model': {'units': 'mm', 'elements': [prepared], 'nodes': [], 'forces': [], 'restraints': [], 'tees': []},
                        'conditions': {'document-element-1': {'cards': deepcopy(source_element['conditions']), 'provenance': {}}},
                        'load_cases_to_run': [deepcopy(self.case)], 'missing_conditions': [], 'document_overrides': {}, 'static_check': {}}
        self.write_inputs()

    def write_inputs(self):
        _write(self.job / 'document.json', self.document)
        _write(self.job / 'cards.json', self.payload)
        (self.job / 'model.cii').write_text('Independent CII fixture\n', encoding='ascii')

    def input_fingerprint(self):
        return {name: _sha(self.job / name) for name in ('cards.json', 'model.cii', 'MODEL._A', 'MODEL._J') if (self.job / name).is_file()}

    def snapshot(self, names):
        result = {}
        for name in names:
            path = self.job / name
            stat = path.stat()
            result[name] = {'sha256': _sha(path), 'bytes': stat.st_size, 'mtime_ns': stat.st_mtime_ns}
        return result

    def solved(self, output=None):
        (self.job / 'MODEL.OUT').write_text(output or _output(), encoding='utf-8')
        (self.job / 'MODEL._A').write_text('independent native input fingerprint\n', encoding='ascii')
        (self.job / 'MODEL._J').write_text('independent native load-case state\n', encoding='ascii')
        (self.job / 'MODEL._P').write_text('independent native binary result\n', encoding='ascii')
        # 使用固定列独立定义原生回显；读取器据此获得T1=100°C、P1约1MPa。
        (self.job / 'MODEL.NTXT').write_text(
            'VERS      11.00000\nUN06     in.       F                   ENGLISH\nUN04     in.lb.\n'
            + 'ELMT' + ' ' * 5 + ''.join(f'{n:10.4f}' for n in [10, 20, 1000 / 25.4, 0, 0, 10, 10 / 25.4, 0]) + '\n'
            + 'EL03' + ' ' * 5 + ''.join(f'{n:10.4f}' for n in [212, 0, 0, 145.0377377, 0, 0, 0, 0]) + '\n', encoding='ascii')
        names = ('model.cii', 'cards.json', 'MODEL._A', 'MODEL.NTXT', 'MODEL._J', 'MODEL._P', 'MODEL.OUT')
        after = self.snapshot(names)
        before = {name: deepcopy(value) for name, value in after.items() if name not in ('MODEL._P', 'MODEL.OUT')}
        self.attempt = {'schema': 'native-analysis-attempt/1', 'job': str(self.job), 'route': 'synthetic observed run fixture',
                        'started_at': (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat(),
                        'observed_native_solver_finished': True, 'observed_output_processor': True,
                        'files_before': before, 'files_after_observed_export': after}
        _write(self.job / 'analysis-attempt.json', self.attempt)

    def register_reference(self):
        path = self.job / 'explicit-source-reference.json'
        _write(path, _reference())
        manifest = {'schema': 'caesar-report-evidence/1', 'job': str(self.job), 'source_sha256': self.document['sha256'],
                    'input_fingerprint': self.input_fingerprint(),
                    'reference': {'path': str(path), 'sha256': _sha(path), 'source_sha256': self.document['sha256'],
                                  'input_fingerprint': self.input_fingerprint()}}
        _write(self.job / 'report-evidence.json', manifest)
        return manifest

    def source_result(self, text):
        (self.job / 'source.txt').write_text(text, encoding='utf-8')
        self.document['sha256'] = _sha(self.job / 'source.txt')
        self.payload['sha256'] = self.document['sha256']
        self.write_inputs()

    def refresh_input_binding(self, *names):
        for name, value in self.snapshot(names).items():
            self.attempt['files_before'][name] = deepcopy(value)
            self.attempt['files_after_observed_export'][name] = deepcopy(value)
        _write(self.job / 'analysis-attempt.json', self.attempt)

    def material_echo(self):
        # 新回读路径的独立NTXT输入；只对源有值的字段判断来源一致。
        def row(tag, values):
            return tag + ' ' * 5 + ''.join(' ' * 10 if v is None else f'{v:9.0f}.' if abs(v) >= 1e7 else f'{v:10.4f}' for v in values)
        data = {'ELMT': [10, 20, 1000 / 25.4, None, None, 10, 10 / 25.4, None],
                'EL01': [None, None, None, None, 12.5, None, .0006, None],
                'EL03': [212, None, None, 145.0377, None, None, None, None],
                'EL06': [106, 29000000, .292, .283, 29000000, 29000000, 29000000, None],
                'EL07': [29000000] * 6 + [None, None]}
        text = ('VERS      11.00000\nUN06     in.       F                   ENGLISH\nUN04     in.lb.\n'
                'UN03     lb./sq.in.lb./sq.in.lb./sq.in.lb./cu.in.lb./cu.in.lb./cu.in.in.lb./deglb./sq.ft.\n')
        text += '\n'.join(row(tag, data.get(tag, [None] * 8)) for tag in ['ELMT'] + [f'EL{i:02d}' for i in range(1, 8)]) + '\n'
        (self.job / 'MODEL.NTXT').write_text(text, encoding='ascii')
        self.refresh_input_binding('MODEL.NTXT')

    def native_geometry_without_origin(self):
        # 只在临时测试目录构造当前_A，故意不提供起点块。
        import native_geometry as ng
        header = bytearray(ng.HEADER_BYTES)
        header[:32] = ng.SIGNATURE
        struct.pack_into('<i', header, 32, 1)
        element = bytearray(ng.ELEMENT_BYTES)
        struct.pack_into('<7f', element, 0, 10, 20, 1000 / 25.4, ng.BLANK, ng.BLANK, 10, 10 / 25.4)
        (self.job / 'MODEL._A').write_bytes(header + element + struct.pack('<22f', *ng.UNIT_FACTORS) + ng.UNIT_LABELS)
        self.refresh_input_binding('MODEL._A')

    def test_native_material_without_source_stays_unverified_and_keeps_three_values(self):
        cards = self.payload['conditions']['document-element-1']['cards']
        cards['poisson_ratio'] = .292
        cards['corrosion_mm'] = 0.
        self.write_inputs()
        self.solved()
        self.material_echo()
        data = collect_report_data(self.job)
        row = next(r for r in data['module1']['rows'] if r['field'] == 'conditions.poisson_ratio')
        self.assertEqual(row['prepared_value'], .292)
        self.assertEqual(row['native_value'], .292)
        self.assertFalse(row['source_present'])
        self.assertIsNone(row['source_value'])
        self.assertEqual(row['status'], 'unverified')
        extra = next(r for r in data['module1']['rows'] if r['field'] == 'conditions.material_id')
        self.assertIsNone(extra['prepared_value'])
        self.assertEqual(extra['native_value'], 106)
        self.assertEqual(extra['status'], 'unverified')
        corrosion = next(r for r in data['module1']['rows'] if r['field'] == 'conditions.corrosion_mm')
        self.assertIsNone(corrosion['native_value'])
        self.assertEqual(corrosion['prepared_value'], 0.)
        self.assertEqual(corrosion['status'], 'unverified')

    def test_material_readback_uses_print_precision_and_requires_current_fingerprint(self):
        # .2830 lb/in3只打印四位；其半个末位不能误报为一个新的材料差异。
        density = .283049 / .000036127292
        self.document['elements'][0]['conditions']['pipe_density_kg_m3'] = density
        self.payload['conditions']['document-element-1']['cards']['pipe_density_kg_m3'] = density
        self.write_inputs()
        self.solved()
        self.material_echo()
        data = collect_report_data(self.job)
        density_row = next(r for r in data['module1']['rows'] if r['field'] == 'conditions.pipe_density_kg_m3')
        self.assertEqual(density_row['status'], 'native_match')
        self.assertGreater(density_row['source_value'], density_row['native_value'])
        (self.job / 'MODEL.NTXT').write_text((self.job / 'MODEL.NTXT').read_text() + '\nchanged echo', encoding='ascii')
        data = collect_report_data(self.job)
        density_row = next(r for r in data['module1']['rows'] if r['field'] == 'conditions.pipe_density_kg_m3')
        self.assertIsNone(density_row['native_value'])
        self.assertEqual(density_row['status'], 'prepared_match')

    def test_bound_coordinate_report_proves_zero_origin_without_defaulting_missing_block(self):
        nodes = [{'id': 10, 'xyz_mm': [0., 0., 0.]}, {'id': 20, 'xyz_mm': [1000., 0., 0.]}]
        self.document['nodes'] = deepcopy(nodes)
        self.payload['source_model']['nodes'] = deepcopy(nodes)
        self.write_inputs()
        output = _output() + '\nCAESAR II 2019\nCOORDINATE REPORT\n/----(in.)----/\nNODE X Y Z\n10 0 0 0\n20 39.3701 0 0\n'
        self.solved(output)
        self.native_geometry_without_origin()
        data = collect_report_data(self.job)
        rows = [r for r in data['module1']['rows'] if r['location'].startswith('节点')]
        self.assertTrue(rows)
        self.assertTrue(all(r['status'] == 'native_match' for r in rows))
        self.assertFalse(any(i['location'] == '原生全局坐标' for i in data['module2']['items']))
        # 同一_A没有坐标表时，仍须保留原警告，不能因为源是0就默认原生起点是0。
        self.solved()
        self.native_geometry_without_origin()
        data = collect_report_data(self.job)
        self.assertTrue(any(i['location'] == '原生全局坐标' for i in data['module2']['items']))
        self.assertTrue(all(r['native_value'] is None for r in data['module1']['rows'] if r['location'].startswith('节点')))

    def test_configuration_readback_keeps_review_only_role_and_reports_real_difference(self):
        self.document['configuration'] = {'raw_entries': [
            {'section': 'SETUP FILE PARAMETERS', 'text': 'Z AXIS UP= NO'},
            {'section': 'SETUP FILE PARAMETERS', 'text': 'AUTO NODE NUMBER INCREMENT= 5.000'},
            {'section': 'SETUP FILE PARAMETERS', 'text': 'ENFORCE B31J SIFS ONLY= FALSE'}]}
        self.write_inputs()
        self.solved(_output() + '\nSETUP FILE PARAMETERS\nZ AXIS UP= NO\nAUTO NODE NUMBER INCREMENT= 10.0\n')
        data = collect_report_data(self.job)
        rows = [r for r in data['module1']['rows'] if r['location'] == '源配置回显']
        self.assertEqual([r['status'] for r in rows], ['native_match', 'native_mismatch', 'unverified'])
        self.assertTrue(all(r['configuration_review_only'] and r['write_support'] == 'not_implied_by_readback' for r in rows))
        self.assertTrue(all(r['prepared_value'] is None for r in rows))
        self.assertTrue(any('AUTO NODE NUMBER INCREMENT' in i['issue'] or 'SETUP FILE PARAMETERS[2]' in i['location'] for i in data['module2']['items']))
        self.assertTrue(all(i.get('todo_id') and i.get('diagnosis') for i in data['module2']['items']))

    def test_prepared_values_retain_raw_provenance_all_slots_and_missing_defaults(self):
        self.payload['conditions']['document-element-1']['cards']['temperature_c'] = 120
        self.payload['conditions']['document-element-1']['cards']['thermal_expansion_per_c'] = .000012
        self.payload['conditions']['document-element-1']['provenance']['thermal_expansion_per_c'] = {
            'value': .000012, 'source': 'trial_default', 'missing': True, 'reason': '未提供热膨胀系数。'}
        self.write_inputs()
        data = collect_report_data(self.job)
        rows = data['module1']['rows']
        diameter = next(row for row in rows if row['field'] == 'diameter_mm')
        self.assertEqual(diameter['status'], 'prepared_match')
        self.assertEqual(diameter['unit'], 'mm')
        self.assertEqual(diameter['source_value'], 254)
        self.assertEqual(diameter['evidence']['source']['raw_unit'], 'in.')
        self.assertEqual(diameter['evidence']['source']['page'], 7)
        self.assertEqual(len([row for row in rows if row['field'].startswith('conditions.temperature_cases_c[')]), 9)
        self.assertEqual(next(row for row in rows if row['field'] == 'conditions.temperature_cases_c[9]')['source_value'], 200)
        self.assertEqual(next(row for row in rows if row['field'] == 'conditions.temperature_c')['status'], 'prepared_mismatch')
        self.assertEqual(data['module1']['source_pages'], [6, 7, 8])
        self.assertTrue(any('trial_default' in item['issue'] for item in data['module2']['items']))
        self.assertEqual(data['module3']['status'], 'pending')
        self.assertEqual(data['module3']['rows'], [])

    def test_stale_saved_comparison_never_supplies_current_native_values_or_global_reference(self):
        self.solved()
        _write(self.job / 'reference-comparison.json', {'passed': True, 'analysis_complete': True,
               'native_run_verified': True, 'maxima': {'native': 999999}, 'schema': 'rkr-result-comparison/1'})
        data = collect_report_data(self.job)
        self.assertEqual(data['module3']['status'], 'results_only')
        self.assertTrue(data['module3']['native_run_verified'])
        stresses = [r for r in data['module3']['rows'] if r['field'] == 'code_stress_mpa']
        self.assertEqual([r['actual_value'] for r in stresses], [10, 20])
        self.assertTrue(all(r['source_value'] is None for r in stresses))
        self.assertNotIn('999999', json.dumps(data['module3']))

    def test_explicit_reference_compares_current_out_with_relative_percent_and_zero_denominator(self):
        self.solved()
        self.register_reference()
        data = collect_report_data(self.job)
        module = data['module3']
        self.assertEqual(module['status'], 'compared')
        self.assertTrue(module['analysis_complete'])
        self.assertEqual(module['comparison_status'], 'failed')
        row = next(r for r in module['rows'] if r['field'] == 'code_stress_mpa' and 'node10' in r['location'])
        self.assertEqual(row['source_value'], 9)
        self.assertEqual(row['actual_value'], 10)
        self.assertEqual(row['absolute_difference'], 1)
        self.assertEqual(row['delta'], 1)
        self.assertAlmostEqual(row['relative_difference_percent'], 100 / 9)
        zero = next(r for r in module['rows'] if r['field'] == 'slp_mpa' and 'node10' in r['location'])
        self.assertIsNone(zero['relative_difference_percent'])

    def test_changed_input_or_output_invalidates_current_run_and_explicit_reference(self):
        for name in ('cards.json', 'model.cii', 'MODEL._A', 'MODEL.NTXT', 'MODEL.OUT'):
            with self.subTest(name=name):
                self.write_inputs()
                self.solved()
                self.register_reference()
                path = self.job / name
                if path.suffix == '.json':
                    value = json.loads(path.read_text(encoding='utf-8'))
                    value['changed_after_run'] = True
                    _write(path, value)
                else:
                    path.write_bytes(path.read_bytes() + b'\nchanged after observed run\n')
                data = collect_report_data(self.job)
                self.assertFalse(data['module3']['native_run_verified'])
                self.assertIn(data['module3']['status'], ('unverified', 'failed'))
                self.assertEqual(data['module3']['rows'], [])
                if name in ('cards.json', 'model.cii', 'MODEL._A'):
                    self.assertIsNone(data['evidence']['reference'])

    def test_source_reference_without_a_new_solve_is_not_a_current_result(self):
        self.source_result(_output(first_stress=1234))
        data = collect_report_data(self.job)
        self.assertEqual(data['module3']['status'], 'pending')
        self.assertFalse(data['module3']['analysis_complete'])
        self.assertEqual(data['module3']['rows'], [])
        self.assertTrue(any('来源参考' in value for value in data['module3']['summary']))

    def test_auto_source_stress_only_scope_and_maximum_node_change(self):
        self.source_result(_output(first_stress=30, second_stress=15))
        self.solved()
        data = collect_report_data(self.job)
        module = data['module3']
        self.assertEqual(module['status'], 'compared')
        self.assertTrue(module['native_run_verified'])
        self.assertFalse(module['comparison_scope']['displacements'])
        self.assertFalse(module['comparison_scope']['restraints'])
        self.assertEqual(len(module['rows']), 22)
        self.assertTrue(any('节点变化' in str(issue) for issue in module['issues']))
        self.assertTrue(any(row['status'] == 'difference' for row in module['rows']))

    def test_auto_reference_does_not_compare_different_load_expression(self):
        self.source_result(_output())
        self.payload['load_cases_to_run'][0]['expression'] = 'W-P1'
        self.write_inputs()
        self.solved(_output(expression='W-P1'))
        module = collect_report_data(self.job)['module3']
        self.assertTrue(module['native_run_verified'])
        self.assertEqual(module['status'], 'unverified')
        self.assertEqual(module['rows'], [])
        self.assertTrue(any('未跨工况' in item for item in module['issues']))

    def test_no_silent_row_limit(self):
        first = self.document['elements'][0]
        self.document['elements'] = [{**deepcopy(first), 'id': i, 'n1': i * 10, 'n2': i * 10 + 10} for i in range(1, 121)]
        self.payload['source_model']['elements'] = [{**deepcopy(e), 'branch': f'element-{e["id"]}'} for e in self.document['elements']]
        self.payload['conditions'] = {e['branch']: {'cards': deepcopy(first['conditions'])} for e in self.payload['source_model']['elements']}
        self.write_inputs()
        data = collect_report_data(self.job)
        self.assertEqual(len([r for r in data['module1']['rows'] if r['field'] == 'diameter_mm']), 120)
        self.assertTrue(any('单元120 ' in r['location'] and r['field'] == 'conditions.temperature_cases_c[9]' for r in data['module1']['rows']))

    def test_current_bound_native_echo_keeps_actual_temperature_and_source_independent(self):
        self.payload['conditions']['document-element-1']['cards']['temperature_c'] = 150
        self.write_inputs()
        self.solved()
        data = collect_report_data(self.job)
        temperature = next(r for r in data['module1']['rows'] if r['field'] == 'conditions.temperature_c')
        self.assertEqual(temperature['status'], 'native_match')
        self.assertEqual(temperature['source_value'], 100)
        self.assertEqual(temperature['actual_value'], 100)
        self.assertEqual(temperature['evidence']['prepared']['value'], 150)
        self.assertIn('native', temperature['evidence'])
        # 原文与原生巧合一致也不能掩盖准备请求不同。
        self.assertTrue(any('原生conditions.temperature_c' in item['location'] and '150' in item['issue'] for item in data['module2']['items']))

    def test_nested_bend_provenance_and_unrequested_switch_are_not_missing_inputs(self):
        provenance = {'page': 19, 'line': 25, 'document_line': 400, 'text': 'Node 15 at 45 deg', 'raw_unit': 'deg', 'state': 'explicit'}
        source = self.document['elements'][0]
        source['kind'] = 'bend'
        source['bend_intermediate_nodes'] = [{'node': 15, 'angle_deg': 45, 'slot': 1,
                                              'provenance': {'node': provenance, 'angle_deg': provenance}}]
        source['auxiliary_options'] = {'cycle max switch': {'raw': '---', 'evidence': provenance}}
        actual = self.payload['source_model']['elements'][0]
        actual['kind'] = 'bend'
        actual['bend_intermediate_nodes'] = [{'node': 15, 'angle_deg': 45, 'slot': 1}]
        self.write_inputs()
        data = collect_report_data(self.job)
        self.assertFalse(any('provenance' in row['field'] or 'evidence' in row['field'] for row in data['module1']['rows']))
        node = next(row for row in data['module1']['rows'] if row['field'] == 'bend_intermediate_nodes[1].node')
        self.assertEqual(node['status'], 'prepared_match')
        self.assertEqual(node['evidence']['source']['page'], 19)
        switch = next(row for row in data['module1']['rows'] if row['field'] == 'auxiliary_options.cycle max switch')
        self.assertEqual(switch['source_value'], '---')
        self.assertEqual(switch['status'], 'unverified')
        self.assertFalse(any('provenance' in item['location'] or 'cycle max switch' in item['location'] for item in data['module2']['items']))

    def test_auxiliary_stiffness_units_and_values_are_preserved(self):
        support = {'node': 10, 'type': 'Y', 'element_id': 1, 'stiffness_n_per_mm': 100.0,
                   'gap_mm': 2.0, 'friction': .3, 'provenance': {'stiffness_n_per_mm': {'page': 9, 'line': 8, 'raw_unit': 'lb/in'}}}
        self.document['restraints'] = [deepcopy(support)]
        self.payload['restraints'] = [deepcopy(support)]
        self.write_inputs()
        data = collect_report_data(self.job)
        row = next(r for r in data['module1']['rows'] if r['field'] == 'restraints[1].stiffness_n_per_mm')
        self.assertEqual(row['unit'], 'N/mm')
        self.assertEqual(row['source_value'], 100)
        self.assertEqual(row['evidence']['source']['raw_unit'], 'lb/in')

    def test_valid_screenshot_is_bound_to_input_and_rejected_after_change(self):
        from PIL import Image
        image = self.job / 'capture.png'
        Image.new('RGB', (8, 8), 'white').save(image)
        fingerprint = self.input_fingerprint()
        manifest = {'schema': 'caesar-report-evidence/1', 'job': str(self.job), 'source_sha256': self.document['sha256'],
                    'input_fingerprint': fingerprint, 'screenshots': [{'path': 'capture.png', 'label': '当前原生界面',
                    'source_page': 7, 'source_bbox': [1, 2, 20, 30], 'element': 1, 'sha256': _sha(image), 'input_fingerprint': fingerprint}]}
        _write(self.job / 'report-evidence.json', manifest)
        data = collect_report_data(self.job)
        self.assertEqual(len(data['evidence']['screenshots']), 1)
        self.assertTrue(Path(data['evidence']['screenshots'][0]['path']).is_absolute())
        self.assertFalse(data['evidence']['screenshots'][0]['content_machine_verified'])
        (self.job / 'model.cii').write_text('changed prepared CII', encoding='ascii')
        data = collect_report_data(self.job)
        self.assertEqual(data['evidence']['screenshots'], [])
        self.assertEqual(len(data['evidence']['rejected']), 1)

    def test_tampered_source_file_blocks_source_and_results_claim(self):
        self.solved()
        (self.job / 'source.txt').write_text('replacement source', encoding='utf-8')
        data = collect_report_data(self.job)
        self.assertFalse(data['source']['verified'])
        self.assertFalse(data['module3']['native_run_verified'])
        self.assertTrue(all(r['status'] == 'unverified' for r in data['module1']['rows']))

    def test_cli_result_needs_both_process_proof_and_current_input_fingerprint(self):
        self.solved()
        (self.job / 'analysis-attempt.json').unlink()
        output_evidence = {'files': {name: {**value, 'fresh': True} for name, value in self.snapshot(('MODEL.NTXT', 'MODEL.OUT')).items()}}
        proof = {'job': str(self.job), 'status': 'native_output_ready', 'native_output_ready': True, 'exit_code': 0,
                 'run_token': 'independent-test-token', 'output_evidence': output_evidence,
                 'input_fingerprint': self.input_fingerprint()}
        _write(self.job / 'analysis-process.json', proof)
        _write(self.job / 'analysis-proof.json', proof)
        self.assertEqual(collect_report_data(self.job)['module3']['status'], 'results_only')
        proof.pop('input_fingerprint')
        _write(self.job / 'analysis-proof.json', proof)
        self.assertEqual(collect_report_data(self.job)['module3']['status'], 'unverified')

    def test_cli_rejects_changed_native_load_cases_and_wrong_job(self):
        self.solved()
        (self.job / 'analysis-attempt.json').unlink()
        evidence = {'files': {name: {**value, 'fresh': True} for name, value in self.snapshot(('MODEL.NTXT', 'MODEL.OUT')).items()}}
        proof = {'job': str(self.job), 'status': 'native_output_ready', 'native_output_ready': True, 'exit_code': 0,
                 'run_token': 'independent-token', 'output_evidence': evidence, 'input_fingerprint': self.input_fingerprint()}
        _write(self.job / 'analysis-process.json', proof)
        _write(self.job / 'analysis-proof.json', proof)
        self.assertTrue(collect_report_data(self.job)['module3']['analysis_complete'])
        native_cases = self.job / 'MODEL._J'
        original = native_cases.read_bytes()
        native_cases.write_bytes(original + b'changed load case')
        self.assertFalse(collect_report_data(self.job)['module3']['analysis_complete'])
        native_cases.write_bytes(original)
        proof['job'] = str(self.job.parent / 'different-job')
        _write(self.job / 'analysis-process.json', proof)
        _write(self.job / 'analysis-proof.json', proof)
        module = collect_report_data(self.job)['module3']
        self.assertFalse(module['analysis_complete'])
        self.assertEqual(module['status'], 'unverified')

    def test_one_remaining_stress_row_does_not_make_current_model_complete(self):
        truncated = _output().replace('20 1 -2 3 -4 1.1 1.2 1 1 20 100 20\n', '')
        self.solved(truncated)
        data = collect_report_data(self.job)
        self.assertFalse(data['module3']['analysis_complete'])
        self.assertEqual(data['module3']['status'], 'unverified')
        self.assertEqual(data['module3']['rows'], [])

    def test_numeric_pipe_endpoint_cannot_be_replaced_by_a_blank_rigid_endpoint(self):
        truncated = _output().replace('20 1 -2 3 -4 1.1 1.2 1 1 20 100 20\n', '20\n')
        self.solved(truncated)
        module = collect_report_data(self.job)['module3']
        self.assertFalse(module['analysis_complete'])
        self.assertEqual(module['status'], 'unverified')

    def test_legacy_frozen_txt_remains_source_after_original_moves(self):
        (self.job / 'document.json').unlink()
        (self.job / 'source.txt').rename(self.job / 'e3d-source.txt')
        self.payload['document_input'] = False
        self.payload['source'] = str(self.job.parent / 'moved-original.txt')
        _write(self.job / 'cards.json', self.payload)
        data = collect_report_data(self.job)
        self.assertTrue(data['source']['verified'])
        self.assertEqual(data['source']['type'], 'txt')
        self.assertEqual(Path(data['source']['path']), self.job / 'e3d-source.txt')

    def test_non_document_json_source_is_not_labeled_pdf_or_txt(self):
        (self.job / 'document.json').unlink()
        (self.job / 'source.txt').unlink()
        source = self.job / 'source.json'
        _write(source, {'schema': 'independent-upstream/1', 'components': []})
        self.payload['source'] = str(source)
        self.payload['sha256'] = _sha(source)
        _write(self.job / 'cards.json', self.payload)
        data = collect_report_data(self.job)
        self.assertEqual(data['source']['type'], 'json')
        self.assertTrue(data['source']['verified'])

    def test_duplicate_endpoint_count_and_bend_extra_nodes_are_required(self):
        first = self.document['elements'][0]
        second = {**deepcopy(first), 'id': 2, 'n1': 20, 'n2': 30, 'kind': 'bend',
                  'bend_intermediate_nodes': [{'node': 25, 'angle_deg': 45, 'slot': 1}]}
        self.document['elements'].append(second)
        self.payload['source_model']['elements'].append({**deepcopy(second), 'branch': 'document-element-2'})
        self.payload['conditions']['document-element-2'] = deepcopy(self.payload['conditions']['document-element-1'])
        self.write_inputs()
        original = '20 1 -2 3 -4 1.1 1.2 1 1 20 100 20\n'
        complete = _output().replace(original, original + original + original.replace('20 ', '25 ', 1) * 2 + original.replace('20 ', '30 ', 1))
        self.solved(complete)
        self.assertTrue(collect_report_data(self.job)['module3']['analysis_complete'])
        # 唯一节点集合仍完整，但删去一个共享端行也必须被拒绝。
        missing_repeated_endpoint = complete.replace(original + original, original, 1)
        self.solved(missing_repeated_endpoint)
        self.assertFalse(collect_report_data(self.job)['module3']['analysis_complete'])
        # 弯头附加节点25的端行不可因为原始10/20/30均出现而省略。
        missing_bend = complete.replace(original.replace('20 ', '25 ', 1), '')
        self.solved(missing_bend)
        self.assertFalse(collect_report_data(self.job)['module3']['analysis_complete'])

    def test_incomplete_and_failed_states_are_not_current_results(self):
        self.payload['load_cases_to_run'].append({'number': 2, 'type': 'OCC', 'expression': 'W+P1+F1'})
        self.write_inputs()
        self.solved()
        data = collect_report_data(self.job)
        self.assertEqual(data['module3']['status'], 'unverified')
        self.assertEqual(data['module3']['rows'], [])
        _write(self.job / 'analysis-process.json', {'status': 'native_solver_failed', 'exit_code': 1})
        self.assertEqual(collect_report_data(self.job)['module3']['status'], 'failed')

    def test_collection_is_read_only_and_json_serializable(self):
        self.solved()
        self.register_reference()
        before = {p.name: (_sha(p), p.stat().st_mtime_ns) for p in self.job.iterdir() if p.is_file()}
        data = collect_report_data(self.job)
        after = {p.name: (_sha(p), p.stat().st_mtime_ns) for p in self.job.iterdir() if p.is_file()}
        self.assertEqual(before, after)
        json.dumps(data, ensure_ascii=False, allow_nan=False)
        self.assertEqual(data['schema'], 'caesar-modular-report/1')
        self.assertEqual(data['fingerprints'][str((self.job / 'MODEL.OUT').resolve())], _sha(self.job / 'MODEL.OUT'))
        self.assertTrue(any(a['path'].endswith('cards.json') for a in data['artifacts']))

    def test_source_summary_is_separate_and_pending_until_a_valid_new_solve(self):
        self.source_result(_stress_summary(code=1234, node=10))
        module = collect_report_data(self.job)['module3']
        self.assertEqual(module['status'], 'pending')
        self.assertFalse(module['analysis_complete'])
        self.assertFalse(module['native_run_verified'])
        self.assertEqual(module['rows'], [])
        self.assertEqual(module['source_summary']['schema'], 'caesar-source-stress-summary-reference/1')
        self.assertEqual(module['source_results']['scope']['result_kind'], 'stress_summary')
        source_rows = module['source_summary_rows']
        self.assertEqual(len(source_rows), 9)
        self.assertTrue(all(row['actual_value'] is None and row['status'] == 'source_reference' for row in source_rows))
        code = next(row for row in source_rows if row['field'] == 'code_stress_mpa')
        self.assertEqual(code['source_value'], 1234)
        self.assertIsNone(code['source_node'])
        self.assertTrue(any('另列来源应力摘要1个工况' in line for line in module['summary']))

    def test_load_case_self_label_is_not_a_false_native_input_mismatch(self):
        output = (_output() + '\nCAESAR II LOAD CASE REPORT\nCASE 1 (SUS) L1=W+P1\n'
                  'Keep/Discard: Keep\nWARNINGS REPORT\n')
        self.solved(output)
        rows = collect_report_data(self.job)['module1']['rows']
        expression = next(row for row in rows if row['location'] == '工况1' and row['field'] == 'expression')
        self.assertEqual(expression['source_value'], 'W+P1')
        self.assertEqual(expression['native_value'], 'L1=W+P1')
        self.assertEqual(expression['status'], 'native_match')

    def test_source_summary_json_labels_do_not_relabel_original_kpa_values_as_mpa(self):
        self.source_result(_stress_summary(code=55454.7, allowable=241316.5).replace('( MPa )', '( KPa )'))
        module = collect_report_data(self.job)['module3']
        saved = json.loads(json.dumps(module, ensure_ascii=False, allow_nan=False))
        for field, label, raw, normalized in (
                ('code_stress_mpa', '规范应力', 55454.7, 55.4547),
                ('allowable_mpa', '许用应力', 241316.5, 241.3165)):
            row = next(item for item in saved['source_summary_rows'] if item['field'] == field)
            self.assertEqual(row['source_field_label'], label)
            self.assertEqual(row['source_raw_value'], raw)
            self.assertEqual(row['source_token'], str(raw))
            self.assertEqual(row['source_unit'], 'KPa')
            self.assertAlmostEqual(row['source_value'], normalized)
            self.assertEqual(row['unit'], 'MPa')
            self.assertIsNone(row['actual_value'])
            self.assertEqual(saved['source_summary']['cases'][0]['metrics'][field]['label'], label)

    def test_summary_peak_values_and_node_changes_compare_against_valid_full_output(self):
        self.source_result(_stress_summary(node=10, code=30))
        self.solved()
        module = collect_report_data(self.job)['module3']
        self.assertEqual(module['status'], 'compared', module['summary'])
        self.assertTrue(module['native_run_verified'])
        ratio = next(row for row in module['rows'] if row['field'] == 'ratio_percent')
        self.assertEqual((ratio['source_value'], ratio['actual_value'], ratio['status']), (20, 20, 'matched'))
        nodes = [row for row in module['rows'] if row['field'] == 'node' and 'ratio_percent' in row['location']]
        self.assertEqual((nodes[0]['source_value'], nodes[0]['actual_value'], nodes[0]['status']), (10, 20, 'difference'))
        code = next(row for row in module['rows'] if row['field'] == 'code_stress_mpa')
        self.assertIsNone(code['actual_value'])
        self.assertEqual(code['status'], 'unverified')
        self.assertIsNone(code['source_node'])
        self.assertNotIn('code_stress_mpa', module['comparison_scope']['stress_fields'])
        self.assertFalse(module['comparison_scope']['code_compliance_verified'])
        self.assertFalse(any(row['field'] in ('code_stress_mpa', 'allowable_mpa') for row in module['maxima']))
        self.assertTrue(any('节点变化' in item for item in module['issues']))

    def test_native_highest_summary_compares_unlocated_code_values_without_inventing_maximum_nodes(self):
        self.source_result(_stress_summary(node=10, code=30))
        self.solved(_output() + _stress_summary(node=20, code=20))
        module = collect_report_data(self.job)['module3']
        self.assertEqual(module['status'], 'compared', module['summary'])
        code = next(row for row in module['rows'] if row['field'] == 'code_stress_mpa')
        self.assertEqual((code['source_value'], code['actual_value'], code['delta'], code['status']), (30, 20, -10, 'difference'))
        self.assertIsNone(code['source_node'])
        self.assertIsNone(code['actual_nodes'])
        self.assertEqual(code['evidence']['comparison_basis'], 'native_highest_stresses_summary')
        self.assertTrue(any(row['field'] == 'ratio_percent' for row in module['maxima']))
        self.assertFalse(any(row['field'] == 'code_stress_mpa' for row in module['maxima']))

    def test_summary_different_case_and_stale_native_output_do_not_compute_differences(self):
        self.source_result(_stress_summary(case='1 (SUS) W-P1'))
        self.solved()
        module = collect_report_data(self.job)['module3']
        self.assertTrue(module['native_run_verified'])
        self.assertEqual(module['status'], 'unverified')
        self.assertEqual(module['rows'], [])
        self.assertTrue(any('未跨工况' in issue for issue in module['issues']))
        self.source_result(_stress_summary())
        self.solved()
        with (self.job / 'MODEL.OUT').open('a', encoding='utf-8') as output:
            output.write('\nchanged after observed solve\n')
        module = collect_report_data(self.job)['module3']
        self.assertFalse(module['native_run_verified'])
        self.assertEqual(module['rows'], [])
        self.assertTrue(module['source_summary_rows'])

    def test_unknown_or_ope_zero_allowable_summary_is_not_code_compliance(self):
        case = '1 (OPE) W+T1+P1'
        self.payload['load_cases_to_run'] = [{'number': 1, 'type': 'OPE', 'expression': 'W+T1+P1'}]
        text = _stress_summary(case=case, ratio=0, allowable=0, check='NO CODE STRESS CHECK PROCESSED').replace('Code Stress:', 'OPE Stress:')
        self.source_result(text)
        self.solved(_output(expression='W+T1+P1').replace('(SUS)', '(OPE)') + text)
        module = collect_report_data(self.job)['module3']
        self.assertTrue(module['native_run_verified'], module['summary'])
        self.assertEqual(module['status'], 'compared')
        self.assertIsNone(module['source_summary']['cases'][0]['code_check']['qualified'])
        check = next(row for row in module['rows'] if row['field'] == 'source_code_check')
        self.assertEqual((check['source_value'], check['actual_value'], check['status']), ('not_checked', 'not_checked', 'not_applicable'))
        self.assertFalse(module['comparison_scope']['code_compliance_verified'])
        self.assertFalse(module['ready_for_engineering_use'])

    def test_summary_output_mutation_during_read_invalidates_the_current_result(self):
        from source_reference import read_source_stress_summary_reference
        self.source_result(_stress_summary())
        self.solved(_output() + _stress_summary())

        def changing_read(path, *args, **kwargs):
            result = read_source_stress_summary_reference(path, *args, **kwargs)
            if Path(path).name == 'MODEL.OUT':
                with Path(path).open('a', encoding='utf-8') as output:
                    output.write('\noutput changed during read\n')
            return result

        with patch('source_reference.read_source_stress_summary_reference', side_effect=changing_read):
            module = collect_report_data(self.job)['module3']
        self.assertEqual(module['status'], 'unverified')
        self.assertFalse(module['analysis_complete'])
        self.assertFalse(module['native_run_verified'])
        self.assertEqual(module['rows'], [])
        self.assertTrue(module['source_summary_rows'])

    def test_malformed_summary_is_reported_instead_of_claiming_no_reference(self):
        self.source_result(_stress_summary().replace('( MPa )', '( bar )'))
        self.solved()
        module = collect_report_data(self.job)['module3']
        self.assertTrue(module['native_run_verified'])
        self.assertEqual(module['status'], 'unverified')
        self.assertEqual(module['source_summary']['status'], 'unsupported')
        self.assertTrue(any('summary_unit_unsupported' in value for value in module['summary']))

    def test_source_summary_respects_document_physical_page_selection(self):
        from tests.test_source_reference import write_pdf
        source = self.job / 'source.pdf'
        write_pdf(source, [_stress_summary(code=999).replace('SUMMARY-CASE', 'UNRELATED-MODEL'), _stress_summary(code=20)])
        self.document.update(source=str(source), format='pdf', sha256=_sha(source), page_range=[2, 2])
        self.payload.update(source=str(source), sha256=_sha(source))
        self.write_inputs()
        self.solved()
        data = collect_report_data(self.job)
        module = data['module3']
        self.assertEqual(module['status'], 'compared', module['summary'])
        self.assertEqual(module['source_summary']['source']['sha256'], _sha(source))
        self.assertEqual(module['source_summary']['source']['page_range'], [2, 2])
        self.assertEqual(module['source_summary']['source']['stress_pdf_pages'], [2])
        code = next(row for row in module['source_summary_rows'] if row['field'] == 'code_stress_mpa')
        self.assertEqual(code['source_value'], 20)
        self.assertEqual(code['evidence']['source'][0]['pdf_page'], 2)

    def test_expansion_joint_and_uniform_input_layers_keep_native_unverified_and_defaults_separate(self):
        joint = {'axial_stiffness_n_per_mm': 216.456768, 'transverse_stiffness_n_per_mm': 434.664805,
                 'effective_diameter_mm': 131.1}
        element = self.document['elements'][0]
        element.update(kind='expansion_joint', expansion_joint=deepcopy(joint))
        element['provenance']['expansion_joint.axial_stiffness_n_per_mm'] = {'page': 87, 'line': 7, 'raw': 'Axial K=216.456768 N/mm'}
        self.payload['source_model']['elements'][0].update(kind='expansion_joint', expansion_joint=deepcopy(joint))
        uniforms = [{'element_id': 1, 'cases': [{'x': 0., 'y': -1., 'z': 0., 'g_factor': True}, None,
                                                {'x': 5., 'y': 0., 'z': 0., 'g_factor': False}],
                     'provenance': {'U1.y': {'page': 87, 'line': 9, 'raw': "Gy1=-1 g's"}},
                     'explicit_fields': ['U1.y'], 'inherited_fields': []}]
        self.document['uniform_loads'] = deepcopy(uniforms)
        self.payload['source_model']['uniform_loads'] = deepcopy(uniforms)
        self.payload['card_mapping'] = {'expansion_joint_mapping': {'elements': [
            {'element_id': 1, 'calculated_by_native': ['bending_stiffness_nm_per_deg'],
             'target_defaults': {'torsional_stiffness': {'value': 1e12, 'unit': 'in.lb./deg',
                                                        'source': 'target_2019_default', 'basis': '2019官方帮助2972.html'}}}]}}
        self.write_inputs()
        rows = collect_report_data(self.job)['module1']['rows']
        axial = next(row for row in rows if row['field'] == 'expansion_joint.axial_stiffness_n_per_mm')
        self.assertEqual(axial['unit'], 'N/mm')
        self.assertEqual(axial['source_value'], joint['axial_stiffness_n_per_mm'])
        self.assertEqual(axial['prepared_value'], axial['source_value'])
        self.assertIsNone(axial['native_value'])
        self.assertEqual(axial['status'], 'unverified')
        self.assertEqual(axial['prepared_comparison_status'], 'prepared_match')
        self.assertEqual(axial['evidence']['source']['page'], 87)
        uniform = next(row for row in rows if row['field'] == 'uniform_loads[1].cases[1].y')
        self.assertEqual(uniform['unit'], 'g')
        self.assertEqual((uniform['source_value'], uniform['prepared_value'], uniform['native_value']), (-1., -1., None))
        self.assertEqual(uniform['evidence']['source']['line'], 9)
        self.assertEqual(uniform['status'], 'unverified')
        force_length = next(row for row in rows if row['field'] == 'uniform_loads[1].cases[3].x')
        self.assertEqual(force_length['unit'], 'N/m')
        blank = next(row for row in rows if row['field'] == 'uniform_loads[1].cases[2]')
        self.assertIsNone(blank['source_value'])
        self.assertIsNone(blank['prepared_value'])
        default = next(row for row in rows if row.get('value_origin') == 'target_software_default')
        self.assertFalse(default['source_present'])
        self.assertIsNone(default['source_value'])
        self.assertEqual(default['prepared_value'], 1e12)
        self.assertIsNone(default['native_value'])
        calculated = next(row for row in rows if row.get('value_origin') == 'calculated_by_native')
        self.assertFalse(calculated['source_present'])
        self.assertIsNone(calculated['source_value'])
        self.assertEqual(calculated['status'], 'unverified')
        self.assertFalse(any(row['field'] in ('explicit_fields', 'inherited_fields') for row in rows))


if __name__ == '__main__':
    unittest.main()
