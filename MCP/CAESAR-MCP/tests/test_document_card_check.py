"""独立卡片审计的真实字段损坏检查；不启动CAESAR。

writer仅用于生成被检查的文件；审计期望值来自单独保存的SI数据，
随后分别破坏源值或固定列内容，检查器须检出而非沿用writer的计算结果。
"""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cii_v2
from document_card_check import verify_document_cards
from test_document_cii import conditions, example_model, vector


class DocumentCardCheckTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.job = Path(temporary.name)
        model = example_model()
        model['forces'] = [{'node': 60, 'cases': [vector(fy_n=100), vector(fx_n=-10),
                                                 None, vector(mx_nm=5)]},
                           {'node': 15, 'cases': [None, vector(fy_n=-20)]}]
        restraints = [{'node': 15, 'type': 'Guide', 'stiffness_n_per_mm': 100, 'friction': .25},
                      {'node': 40, 'type': '+Y', 'gap_mm': 2.54, 'friction': .3},
                      {'node': 50, 'type': '-Y', 'stiffness_native': 500000, 'gap_mm': 1.27}]
        model['restraints'] = restraints
        resolved = conditions()
        resolved['/DOCUMENT'].update(temperature_cases_c=[None, -3.888888888888889],
                                     pressure_cases_mpa=[None, .2192530597764648],
                                     hot_elastic_modulus_mpa=[190000, None, 180000],
                                     hot_allowable_mpa=[130, None, 120],
                                     stress_range_reduction_factors=[.9, None, .8])
        self.payload = {'source_model': model, 'conditions': resolved, 'restraints': restraints}
        self.cii = cii_v2.write_cii(model, resolved, restraints)
        self.reset()

    def reset(self):
        (self.job / 'cards.json').write_text(json.dumps(self.payload), encoding='utf-8')
        (self.job / 'model.cii').write_text(self.cii, encoding='ascii', newline='')

    def verify(self):
        return verify_document_cards(self.job)

    def change_number(self, section, relative_line, column, value):
        path = self.job / 'model.cii'
        lines = path.read_text(encoding='ascii').splitlines()
        index = lines.index('#$ ' + section) + 1 + relative_line
        start = 2 + column * 13
        lines[index] = lines[index][:start] + f'{float(value):13.6E}' + lines[index][start + 13:]
        path.write_text('\r\n'.join(lines) + '\r\n', encoding='ascii', newline='')

    def assert_rejected(self, result):
        self.assertFalse(result['document_cards_match'])
        self.assertFalse(result['verified'])
        self.assertFalse(result['native_input_readback_verified'])
        self.assertFalse(result['analysis_complete'])
        self.assertTrue(result['errors'] or result['mismatched'])

    def test_all_source_cards_match_without_claiming_native_readback_and_without_writes(self):
        before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in self.job.iterdir()}
        result = self.verify()
        self.assertTrue(result['document_cards_match'], result)
        self.assertGreater(result['checks_total'], 500)
        self.assertEqual(result['mismatched'], 0)
        self.assertEqual(result['errors'], [])
        self.assertFalse(result['native_input_readback_verified'])
        self.assertFalse(result['analysis_complete'])
        self.assertEqual(result['counts']['elements'], 5)
        self.assertEqual(result['counts']['source_force_nodes'], 2)
        self.assertEqual(result['counts']['source_restraints'], 3)
        self.assertEqual(result['requested_force_slots'], [{'node': 60, 'slots': [1, 2, 4]},
                                                         {'node': 15, 'slots': [2]}])
        self.assertEqual(before, {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in self.job.iterdir()})

    def test_temperature_pressure_cold_hot_modulus_material_sc_sh_and_force_corruption_are_detected(self):
        changes = [('ELEMENTS', 1, 3, 999), ('ELEMENTS', 3, 0, 999),
                   ('ELEMENTS', 4, 3, 999), ('ELEMENTS', 6, 0, 999),
                   ('MISCEL_1', 0, 0, 107), ('ALLOWBLS', 0, 0, 999),
                   ('ALLOWBLS', 0, 1, 999), ('FORCMNT', 1, 2, 999)]
        for section, line, column, value in changes:
            with self.subTest(section=section, line=line, column=column):
                self.reset()
                self.change_number(section, line, column, value)
                self.assert_rejected(self.verify())

    def test_independently_changed_source_values_are_detected(self):
        for key in ['pressure_mpa', 'elastic_modulus_mpa', 'allowable_mpa', 'ambient_c']:
            with self.subTest(key=key):
                payload = deepcopy(self.payload)
                payload['conditions']['/DOCUMENT'][key] += 1
                (self.job / 'cards.json').write_text(json.dumps(payload), encoding='utf-8')
                self.assert_rejected(self.verify())
        payload = deepcopy(self.payload)
        payload['source_model']['forces'][0]['cases'][0]['fy_n'] += 1
        (self.job / 'cards.json').write_text(json.dumps(payload), encoding='utf-8')
        self.assert_rejected(self.verify())

    def test_bend_explicit_node_and_angle_and_sparse_slot_are_checked(self):
        self.change_number('BEND', 0, 2, 44)
        self.assert_rejected(self.verify())
        self.reset()
        self.change_number('BEND', 0, 3, 20)
        result = self.verify()
        self.assert_rejected(result)
        self.assertTrue(any('冲突' in error for error in result['errors']))
        payload = deepcopy(self.payload)
        payload['source_model']['elements'][0]['bend_intermediate_nodes'] = [
            {'node': 15, 'angle_deg': 45, 'slot': 2}]
        cii = cii_v2.write_cii(payload['source_model'], payload['conditions'], payload['restraints'])
        (self.job / 'cards.json').write_text(json.dumps(payload), encoding='utf-8')
        (self.job / 'model.cii').write_text(cii, encoding='ascii', newline='')
        self.assertTrue(self.verify()['document_cards_match'])
        self.change_number('BEND', 0, 2, 45)
        self.assert_rejected(self.verify())

    def test_guide_stiffness_friction_and_directional_restraint_types_are_checked(self):
        changes = [(0, 2, 99), (0, 4, .1), (24, 1, 17), (48, 1, 14)]
        for line, column, value in changes:
            with self.subTest(line=line, column=column):
                self.reset()
                self.change_number('RESTRANT', line, column, value)
                self.assert_rejected(self.verify())

    def test_rigid_type_four_reducer_and_girth_weld_seven_are_checked(self):
        for section, column in [('RIGID', 1), ('REDUCERS', 0), ('SIF&TEES', 1)]:
            with self.subTest(section=section):
                self.reset()
                self.change_number(section, 0, column, 3)
                self.assert_rejected(self.verify())

    def test_removed_force_pointer_is_detected_even_when_vector_values_survive(self):
        self.change_number('ELEMENTS', 12, 5, 0)
        result = self.verify()
        self.assert_rejected(result)
        self.assertTrue(any(c['field'] == 'force.auxiliary_reference_count' and not c['matches']
                            for c in result['checks']))

    def test_execution_rows_cannot_omit_or_append_complete_fixed_columns(self):
        for relative_row in range(4):
            for append in (False, True):
                with self.subTest(relative_row=relative_row, append=append):
                    self.reset()
                    path = self.job / 'model.cii'
                    lines = path.read_text(encoding='ascii').splitlines()
                    index = lines.index('#$ MISCEL_1') + 2 + relative_row
                    # 单元数为5，所以材料数组占一行；只移除/添加完整13字符列。
                    lines[index] = lines[index] + f'{0:13d}' if append else lines[index][:-13]
                    path.write_text('\n'.join(lines) + '\n', encoding='ascii')
                    result = self.verify()
                    self.assert_rejected(result)
                    self.assertTrue(any('执行卡' in error and '列' in error for error in result['errors']))

    def test_execution_decimal_rounding_is_accepted_but_real_changes_are_detected(self):
        self.payload['source_model']['execution_options'] = {
            'thermal_bowing_delta_f': 1 / 3, 'frp_alpha': 12.123456789,
            'frp_shear_ratio': .123456789, 'liberal_allowable': 1}
        self.cii = cii_v2.write_cii(self.payload['source_model'], self.payload['conditions'], self.payload['restraints'])
        self.reset()
        self.assertTrue(self.verify()['document_cards_match'])
        self.change_number('MISCEL_1', 3, 4, .12346)
        self.assert_rejected(self.verify())
        self.reset()
        self.change_number('MISCEL_1', 1, 5, 0)
        self.assert_rejected(self.verify())

    def test_near_zero_ambient_uses_the_execution_card_decimal_resolution(self):
        self.payload['conditions']['/DOCUMENT']['ambient_c'] = (.123456789 - 32) / 1.8
        self.cii = cii_v2.write_cii(self.payload['source_model'], self.payload['conditions'], self.payload['restraints'])
        self.reset()
        self.assertTrue(self.verify()['document_cards_match'])
        self.change_number('MISCEL_1', 2, 2, .12346)
        self.assert_rejected(self.verify())

    def test_execution_rounding_tolerance_does_not_grow_with_value(self):
        self.payload['source_model']['execution_options'] = {'thermal_bowing_delta_f':100000 + 1 / 3}
        self.cii = cii_v2.write_cii(self.payload['source_model'], self.payload['conditions'], self.payload['restraints'])
        self.reset()
        self.assertTrue(self.verify()['document_cards_match'])
        path = self.job / 'model.cii'
        lines = path.read_text(encoding='ascii').splitlines()
        index = lines.index('#$ MISCEL_1') + 2
        start = 2 + 4 * 13
        lines[index] = lines[index][:start] + f'{100000.333343:13.6f}' + lines[index][start + 13:]
        path.write_text('\n'.join(lines) + '\n', encoding='ascii')
        self.assert_rejected(self.verify())

    def test_unadapted_or_invalid_source_execution_values_cannot_be_silently_ignored(self):
        for options in ({'unknown_execution_option':1}, {'liberal_allowable':2},
                        {'frp_shear_ratio':float('nan')}):
            with self.subTest(options=options):
                self.payload['source_model']['execution_options'] = options
                self.reset()
                self.assert_rejected(self.verify())

    def uniform_fixture(self):
        self.payload['source_model']['uniform_loads'] = [
            {'element_id':2, 'cases':[{'x':.25,'y':0,'z':0,'g_factor':True}] + [None] * 7 +
             [{'x':0,'y':-175.126835246476,'z':0,'g_factor':False}]},
            {'element_id':4, 'cases':[{'x':0,'y':0,'z':0,'g_factor':True}]}]
        self.cii = cii_v2.write_cii(self.payload['source_model'], self.payload['conditions'], self.payload['restraints'])
        self.reset()

    def test_uniform_source_units_inheritance_and_explicit_zero_are_independently_checked(self):
        self.uniform_fixture()
        result = self.verify()
        self.assertTrue(result['document_cards_match'], result)
        self.assertEqual(result['counts']['source_uniform_changes'], 2)
        self.assertEqual(result['counts']['uniform_auxiliary_groups'], 4)
        rows = [c for c in result['checks'] if c['field'] == 'U9.y']
        self.assertEqual([r['element_id'] for r in rows], [2,3,4,5])
        self.assertEqual([r['expected_native'] for r in rows], [-1,-1,0,0])
        self.change_number('UNIFORM', 0, 3, 0)
        self.assert_rejected(self.verify())
        self.reset()
        self.change_number('UNIFORM', 12, 0, .25)
        self.assert_rejected(self.verify())
        self.reset()
        self.payload['source_model']['uniform_loads'].pop()
        (self.job / 'cards.json').write_text(json.dumps(self.payload), encoding='utf-8')
        self.assert_rejected(self.verify())

    def test_uniform_missing_pointer_count_and_wrong_row_boundaries_cannot_pass(self):
        self.uniform_fixture()
        self.change_number('ELEMENTS', 2 * 15 + 13, 0, 0)
        self.assert_rejected(self.verify())
        self.reset()
        self.change_number('CONTROL', 2, 0, 3)
        self.assert_rejected(self.verify())
        self.reset()
        path = self.job / 'model.cii'
        lines = path.read_text(encoding='ascii').splitlines()
        index = lines.index('#$ UNIFORM') + 1
        moved = lines[index][-13:]
        lines[index] = lines[index][:-13]
        lines[index + 1] = lines[index + 1][:2] + moved + lines[index + 1][2:]
        path.write_text('\n'.join(lines) + '\n', encoding='ascii')
        result = self.verify()
        self.assert_rejected(result)
        self.assertTrue(any('UNIFORM' in e for e in result['errors']))

    def test_uniform_invalid_or_ambiguous_source_cards_are_rejected(self):
        self.uniform_fixture()
        for invalid in ([{'element_id':2,'cases':[None]}],
                        [{'element_id':2,'cases':[{'x':0,'y':0,'z':0,'g_factor':1}]}],
                        self.payload['source_model']['uniform_loads'][:1] * 2):
            with self.subTest(invalid=invalid):
                payload = deepcopy(self.payload)
                payload['source_model']['uniform_loads'] = invalid
                (self.job / 'cards.json').write_text(json.dumps(payload), encoding='utf-8')
                self.assert_rejected(self.verify())

    def test_dual_stiffness_anchor_checks_all_six_native_degrees_of_freedom(self):
        self.payload['restraints'].append({'node':60,'type':'ANC','stiffness_n_per_mm':600000,
                                            'stiffness_nm_per_deg':6000000})
        self.cii = cii_v2.write_cii(self.payload['source_model'], self.payload['conditions'], self.payload['restraints'])
        self.reset()
        result = self.verify()
        self.assertTrue(result['document_cards_match'], result)
        self.assertEqual(result['counts']['source_restraints'], 4)
        self.assertEqual(result['counts']['native_restraint_records'], 9)
        # 第四辅助组的RX刚度被错误写成平动刚度，单位错位必须检出。
        self.change_number('RESTRANT', 3 * 24 + 3 * 4, 2, 3426088)
        self.assert_rejected(self.verify())
        self.reset()
        self.payload['restraints'][-1]['stiffness_nm_per_deg'] = 6060000
        (self.job / 'cards.json').write_text(json.dumps(self.payload), encoding='utf-8')
        self.assert_rejected(self.verify())

    def expansion_joint_fixture(self):
        element = self.payload['source_model']['elements'][-1]
        element['kind'] = 'expansion_joint'
        element.pop('weight_kg')
        element.pop('rigid_type')
        element['expansion_joint'] = {'axial_stiffness_n_per_mm':1236 / 5.71014716277,
                                      'transverse_stiffness_n_per_mm':2482 / 5.71014716277,
                                      'effective_diameter_mm':131.1}
        self.cii = cii_v2.write_cii(self.payload['source_model'], self.payload['conditions'], self.payload['restraints'])
        self.reset()

    def test_expansion_joint_values_pointer_and_target_default_are_independently_checked(self):
        self.expansion_joint_fixture()
        result = self.verify()
        self.assertTrue(result['document_cards_match'], result)
        self.assertEqual(result['counts']['expansion_joint_blocks'], 1)
        self.assertTrue(any('不是源厂家参数' in text for text in result['unverified_fields']))
        for column, value in ((0,1240),(1,2400),(2,1),(3,0),(4,1)):
            with self.subTest(column=column):
                self.reset()
                self.change_number('EXPJT',0,column,value)
                self.assert_rejected(self.verify())
        self.reset()
        self.change_number('ELEMENTS',4 * 15 + 12,2,0)
        self.assert_rejected(self.verify())
        self.reset()
        self.payload['source_model']['elements'][-1]['expansion_joint']['effective_diameter_mm'] = 132
        (self.job / 'cards.json').write_text(json.dumps(self.payload), encoding='utf-8')
        self.assert_rejected(self.verify())

    def test_expansion_joint_wrong_width_and_unadapted_source_fields_are_rejected(self):
        self.expansion_joint_fixture()
        path = self.job / 'model.cii'
        lines = path.read_text(encoding='ascii').splitlines()
        index = lines.index('#$ EXPJT') + 1
        lines[index] += f'{0:13d}'
        path.write_text('\n'.join(lines) + '\n',encoding='ascii')
        self.assert_rejected(self.verify())
        self.reset()
        self.payload['source_model']['elements'][-1]['expansion_joint']['bending_stiffness_nm_per_deg'] = 10
        (self.job / 'cards.json').write_text(json.dumps(self.payload),encoding='utf-8')
        self.assert_rejected(self.verify())

    def test_hydrotest_pressure_is_checked_in_its_own_rel_slot(self):
        self.payload['conditions']['/DOCUMENT']['hydrotest_pressure_mpa'] = 1.25
        self.cii = cii_v2.write_cii(self.payload['source_model'], self.payload['conditions'], self.payload['restraints'])
        self.reset()
        result = self.verify()
        self.assertTrue(result['document_cards_match'], result)
        rows = [c for c in result['checks'] if c['field'] == 'hydrotest_pressure_mpa']
        self.assertEqual(len(rows), 5)
        self.assertTrue(all(row['source_unit'] == 'MPa' and row['native_unit'] == 'psi' for row in rows))
        self.change_number('ELEMENTS',5,5,0)
        self.assert_rejected(self.verify())
        self.reset()
        self.payload['conditions']['/DOCUMENT']['hydrotest_pressure_mpa'] = 1.5
        (self.job / 'cards.json').write_text(json.dumps(self.payload),encoding='utf-8')
        self.assert_rejected(self.verify())

    def test_old_55_value_line_packing_is_rejected_even_with_identical_flat_values(self):
        path = self.job / 'model.cii'
        lines = path.read_text(encoding='ascii').splitlines()
        first = lines.index('#$ FORCMNT') + 1
        last = lines.index('#$ UNIFORM')
        original = lines[first:last]
        malformed = []
        for start in range(0, len(original), 10):
            values = [float(line[i:i + 13]) for line in original[start:start + 10]
                      for i in range(2, len(line), 13)]
            self.assertEqual(len(values), 55)
            malformed.extend('  ' + ''.join(f'{v:13.6E}' for v in values[i:i + 6])
                             for i in range(0, 55, 6))
        # 所有110值及20行总数都未变；只有每节点的行边界错误。
        self.assertEqual(len(malformed), len(original))
        lines[first:last] = malformed
        path.write_text('\r\n'.join(lines) + '\r\n', encoding='ascii', newline='')
        result = self.verify()
        self.assert_rejected(result)
        self.assertTrue(any('节点号必须独占一行' in error for error in result['errors']))

    def test_unknown_units_version_and_truncated_fixed_columns_are_rejected(self):
        for old, new in [('ENGLISH        ', 'METRIC         '),
                         ('1.100000E+01', '1.300000E+01')]:
            with self.subTest(old=old):
                self.reset()
                path = self.job / 'model.cii'
                path.write_bytes(path.read_bytes().replace(old.encode('ascii'), new.encode('ascii'), 1))
                self.assert_rejected(self.verify())
        self.reset()
        path = self.job / 'model.cii'
        lines = path.read_text(encoding='ascii').splitlines()
        first_force = lines.index('#$ FORCMNT') + 1
        lines[first_force] = lines[first_force][:-1]
        path.write_text('\n'.join(lines), encoding='ascii')
        self.assert_rejected(self.verify())


if __name__ == '__main__':
    unittest.main()
