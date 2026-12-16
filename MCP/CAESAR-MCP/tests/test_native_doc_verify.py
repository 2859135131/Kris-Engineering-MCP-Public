"""原生文档核验的范围、缺项及损坏拒绝；不启动原生程序。"""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from native_doc_verify import (verify_native_document, verify_document_native, read_native_material_echo,
                               verify_native_materials, verify_native_configuration, read_native_coordinate_report,
                               verify_native_load_cases, read_native_load_case_report)


OPTIONS = {'Keep/Discard': 'Keep', 'Display': 'Disp/Force/Stress', 'Elastic Modulus': 'EC',
           'Friction Mult.': '1.0000', 'SUS/OCC case SH': 'SH_MIN',
           'OCC Load Factor': '0.0000', 'Flg Analysis Temp': 'None'}


def force_case(fx=0, fy=0, fz=0, mx=0, my=0, mz=0):
    return dict(zip(('fx_n', 'fy_n', 'fz_n', 'mx_nm', 'my_nm', 'mz_nm'),
                    [fx * 4.4482216152605, fy * 4.4482216152605, fz * 4.4482216152605,
                     mx / 8.85074579133, my / 8.85074579133, mz / 8.85074579133]))


def ntxt_text(force_vectors):
    lines = ['VERS      11.00000', 'UN04        lb./in.   lb./in.    in.lb.    ft.lb.',
             'UN06     in.       F                   ENGLISH']
    for node, vectors in force_vectors.items():
        for j in range(18):
            tag = 'FORC' if j == 0 else f'FR{j:02d}'
            vector = vectors[j] if j < len(vectors) else [0] * 6
            values = [node if j == 0 else 0, *vector, 0]
            lines.append(tag + ' ' * 5 + ''.join(f'{v:10.4f}' if v else ' ' * 10 for v in values))
    return '\n'.join(lines) + '\n'


def native_row(tag, values):
    return tag + ' ' * 5 + ''.join(' ' * 10 if value is None else f'{value:10.4f}' for value in values)


def material_text(second=False):
    # 独立给定材料常数及有意各不相同的九个热E，避免错槽仍通过。
    lines = ['VERS      11.00000', 'UN06     in.       F                   ENGLISH',
             'UN03     ' + ''.join(label.ljust(10) for label in ['lb./sq.in.'] * 3 + ['lb./cu.in.'] * 3) + 'in.lb./deglb./sq.ft.']
    data = {'ELMT': [10, 20, 10, None, None, 4.5, .2, None],
            'EL01': [None, None, None, None, 12.5, None, .0006, None],
            'EL06': [106, 29000000, .292, .283, 28000000, 27000000, 26000000, None],
            'EL07': [25000000, 24000000, 23000000, 22000000, 21000000, 20000000, None, None]}
    for tag in ['ELMT'] + [f'EL{i:02d}' for i in range(1, 8)]:
        values = data.get(tag, [None] * 8)
        # 原生大数在10字符内保留整数和小数点，不能沿用小数4位的测试格式。
        row = tag + ' ' * 5 + ''.join(' ' * 10 if v is None else f'{v:9.0f}.' if abs(v) >= 1e7 else f'{v:10.4f}' for v in values)
        lines.append(row)
    if second:
        for tag in ['ELMT'] + [f'EL{i:02d}' for i in range(1, 8)]:
            values = [None] * 8
            if tag == 'ELMT':
                values[:3] = [20, 30, 5]
            if tag == 'EL01':
                values[4], values[6] = 0, 0
            if tag == 'EL06':
                values[2] = 0
            lines.append(native_row(tag, values))
    lines += ['NMAT        1', 'MATN         A106 Grade B    ',
              native_row('MT01', [106, 3, None, None, None, None, .283, None])]
    return '\n'.join(lines) + '\n'


class NativeMaterialReadbackTests(unittest.TestCase):
    def test_material_constants_hot_slots_units_and_library_name_are_native_values(self):
        result = read_native_material_echo(material_text())
        values = result['elements'][0]['fields']
        self.assertEqual(values['material_id']['value'], 106)
        self.assertEqual(values['material_description']['value'], 'A106 Grade B')
        self.assertAlmostEqual(values['elastic_modulus_mpa']['value'], 199947.9615018, places=4)
        self.assertAlmostEqual(values['pipe_density_kg_m3']['value'], 7833.413033, places=4)
        self.assertAlmostEqual(values['fluid_density_kg_m3']['value'], 16.60794283, places=6)
        self.assertEqual(values['poisson_ratio']['value'], .292)
        self.assertEqual(values['mill_tolerance_percent']['value'], 12.5)
        for slot, psi in enumerate(range(28000000, 19000000, -1000000), 1):
            self.assertAlmostEqual(values[f'hot_elastic_modulus_mpa[{slot}]']['value'] * 145.03773773, psi)
        self.assertFalse(values['material_description']['evidence']['material_library_curve_verified'])
        self.assertNotIn('insulation_density_kg_m3', values)
        self.assertNotIn('corrosion_mm', values)
        self.assertNotIn('thermal_expansion_per_c', values)

    def test_inherited_constants_and_explicit_zero_have_distinct_evidence(self):
        values = read_native_material_echo(material_text(second=True))['elements'][1]['fields']
        self.assertEqual(values['elastic_modulus_mpa']['evidence']['state'], 'inherited')
        self.assertEqual(values['elastic_modulus_mpa']['evidence']['defined_on_element'], 1)
        for field in ('poisson_ratio', 'fluid_density_kg_m3', 'mill_tolerance_percent'):
            self.assertEqual(values[field]['value'], 0)
            self.assertEqual(values[field]['evidence']['state'], 'explicit')

    def test_first_blank_is_unknown_and_is_not_replaced_by_library_or_zero(self):
        text = material_text().replace('29400000.', '         ')
        lines = text.splitlines()
        index = next(i for i, line in enumerate(lines) if line.startswith('EL06'))
        row = lines[index]
        lines[index] = row[:19] + ' ' * 10 + row[29:]
        value = read_native_material_echo('\n'.join(lines))['elements'][0]['fields']['elastic_modulus_mpa']
        self.assertIsNone(value['value'])
        self.assertEqual(value['evidence']['state'], 'unresolved_initial_blank')

    def test_unknown_version_density_unit_and_damaged_rows_are_rejected(self):
        text = material_text()
        for invalid in (text.replace('11.00000', '13.00000'), text.replace('lb./cu.in.', 'kg/m3     ', 1),
                        text.replace('EL07', 'EL08', 1), text.replace('EL06     ', 'EL06    ', 1),
                        text.replace('    0.2920', '       nan', 1)):
            with self.subTest(fragment=invalid[:50]), self.assertRaises(ValueError):
                read_native_material_echo(invalid)

    def test_conversion_constants_cannot_contradict_english_labels(self):
        def unit_row(tag, values):
            return tag + ' ' * 4 + ''.join(f'{v:10.5f}' for v in values)
        units = [unit_row('UNIT', [1] * 7 + [144]),
                 unit_row('UN01', [1, 1, 1, .08333, 1, 1, 1, 1]),
                 unit_row('UN02', [.08333, .08333, 1, 1, 1, 0])]
        text = material_text() + '\n'.join(units) + '\n'
        self.assertEqual(len(read_native_material_echo(text)['elements']), 1)
        with self.assertRaisesRegex(ValueError, '转换量不一致'):
            read_native_material_echo(text.replace(units[0], unit_row('UNIT', [2] + [1] * 6 + [144])))
        with self.assertRaisesRegex(ValueError, '缺行'):
            read_native_material_echo(text.replace(units[1] + '\n', ''))

    def test_library_count_and_element_association_cannot_be_guessed(self):
        text = material_text()
        with self.assertRaises(ValueError):
            read_native_material_echo(text.replace('NMAT        1', 'NMAT        2'))
        payload = {'source_model': {'elements': [{'id': 7, 'n1': 20, 'n2': 10, 'branch': 'P'}]}, 'conditions': {}}
        with self.assertRaisesRegex(ValueError, '起终节点'):
            verify_native_materials(payload, text)

    def test_native_value_and_matching_prepared_default_do_not_supply_missing_source(self):
        payload = {'source_model': {'elements': [{'id': 7, 'n1': 10, 'n2': 20, 'branch': 'P'}]},
                   'conditions': {'P': {'cards': {'material_id': 106, 'poisson_ratio': .292}}}}
        result = verify_native_materials(payload, material_text(), {'elements': [{'id': 7, 'conditions': {}}]})
        self.assertTrue(result['mapped_fields_match'])
        self.assertTrue(all(c['source_present'] is False and c['source_matches'] is None for c in result['checks']))
        self.assertTrue(any(c['field'] == 'poisson_ratio' for c in result['missing_source_fields']))
        self.assertFalse(result['all_material_inputs_verified'])


class NativeConfigurationReadbackTests(unittest.TestCase):
    def check(self, entries, output):
        configuration = {'raw_entries': [{'section': section, 'text': text} for section, text in entries]}
        return verify_native_configuration(configuration, 'CAESAR II 2019\n' + output)['checks']

    def test_same_label_in_distinct_sections_is_not_cross_paired(self):
        checks = self.check([
            ('SETUP FILE PARAMETERS', 'LIBERAL EXPANSION ALLOWABLE= YES'),
            ('EXECUTION CONTROL PARAMETERS', 'Liberal Allowable Flag ..... 1.000'),
            ('EXECUTION CONTROL PARAMETERS', 'Loop Closure Flag .......... 2.000'),
            ('EXECUTION CONTROL PARAMETERS', 'North Direction ............ -Z')],
            'SETUP FILE PARAMETERS\nLIBERAL EXPANSION ALLOWABLE= YES\n'
            'EXECUTION CONTROL PARAMETERS\nLiberal Allowable Flag ..... .000\n'
            'Loop Closure Flag .......... 2.0\nNorth Direction ............ -Z\n')
        self.assertEqual([c['matches'] for c in checks], [True, False, True, True])
        self.assertTrue(all(c['configuration_review_only'] for c in checks))

    def test_units_and_print_format_are_checked_without_guessing_conversions(self):
        checks = self.check([
            ('SETUP FILE PARAMETERS', 'LOOP CLOSURE TOLERANCE = 1.00000 in.'),
            ('EXECUTION CONTROL PARAMETERS', 'Thermal Bowing Delta Temp .. .000 F'),
            ('SETUP FILE PARAMETERS', 'DEFAULT CODE = B31.3 2020')],
            'SETUP FILE PARAMETERS\nLOOP CLOSURE TOLERANCE = 1.0 in.\nDEFAULT CODE = B31.3\n'
            'EXECUTION CONTROL PARAMETERS\nThermal Bowing Delta Temp .. .000 C\n')
        self.assertEqual([c['matches'] for c in checks], [True, False, False])

    def test_missing_and_conflicting_native_settings_remain_unverified(self):
        checks = self.check([
            ('SETUP FILE PARAMETERS', 'AUTO NODE NUMBER INCREMENT= 5.000'),
            ('SETUP FILE PARAMETERS', 'ENFORCE B31J SIFS ONLY= FALSE')],
            'SETUP FILE PARAMETERS\nAUTO NODE NUMBER INCREMENT= 5.0\nAUTO NODE NUMBER INCREMENT= 10.0\n')
        self.assertTrue(all(c['actual'] is None and c['matches'] is False for c in checks))
        self.assertIn('冲突', checks[0]['reason'])

    def test_unit_listing_and_unsupported_output_version(self):
        checks = self.check([('INPUT UNITS USED...', 'LENGTH   inches x 1.000 = in.')],
                            'INPUT UNITS USED...\nLENGTH   inches x 1.000 = in.\n')
        self.assertTrue(checks[0]['matches'])
        with self.assertRaisesRegex(ValueError, '2019'):
            verify_native_configuration({}, 'CAESAR II 2023\nSETUP FILE PARAMETERS\n')


class NativeCoordinateReadbackTests(unittest.TestCase):
    def setUp(self):
        self.elements = [{'id': 1, 'n1': 10, 'n2': 20, 'dx': 254., 'dy': 0., 'dz': 0.}]
        self.output = ('CAESAR II 2019\nCOORDINATE REPORT\n/----(in.)----/\nNODE X Y Z\n'
                       '10 0 0 0\n20 10 0 0\n20 10 0 0\nCAESAR II 2019\nOTHER REPORT\n')

    def test_explicit_zero_origin_and_repeated_nodes_are_supported(self):
        result = read_native_coordinate_report(self.output, self.elements)
        self.assertEqual(result['nodes'][0]['xyz_mm'], [0., 0., 0.])
        self.assertEqual(result['nodes'][1]['xyz_mm'], [254., 0., 0.])
        self.assertEqual(len(result['nodes'][1]['evidence']['rows']), 2)

    def test_nonzero_declared_origin_is_read_from_output_not_source(self):
        output = self.output.replace('10 0 0 0', '10 100 -2 3').replace('20 10 0 0', '20 110 -2 3')
        result = read_native_coordinate_report(output, self.elements)
        self.assertEqual(result['nodes'][0]['xyz_mm'], [2540., -50.8, 76.19999999999999])

    def test_absent_unit_missing_node_conflicting_node_or_wrong_delta_is_rejected(self):
        for invalid in (self.output.replace('(in.)', '(ft.)'), self.output.replace('10 0 0 0\n', ''),
                        self.output.replace('20 10 0 0\n', '20 11 0 0\n', 1),
                        self.output.replace('20 10 0 0', '20 11 0 0'),
                        self.output.replace('2019', '2023'), self.output.replace('10 0 0 0', '10 nan 0 0')):
            with self.subTest(fragment=invalid[:80]), self.assertRaises(ValueError):
                read_native_coordinate_report(invalid, self.elements)


class NativeDocumentVerifyTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)
        self.forces = [
            {'node': 140, 'cases': [force_case(950, 950), force_case(475, 475), force_case(475, 475)]},
            {'node': 160, 'cases': [None, force_case(-950, 950), force_case(-475, 475)]},
            {'node': 170, 'cases': [None, None, force_case(0, -950), force_case(0, 475)]},
        ]
        self.vectors = {140: [[950, 950, 0, 0, 0, 0], [475, 475, 0, 0, 0, 0], [475, 475, 0, 0, 0, 0]],
                        160: [[0] * 6, [-950, 950, 0, 0, 0, 0], [-475, 475, 0, 0, 0, 0]],
                        170: [[0] * 6, [0] * 6, [0, -950, 0, 0, 0, 0], [0, 475, 0, 0, 0, 0]]}
        self.cases = [{'number': i, 'type': kind, 'expression': expression,
                       'raw_options': {**OPTIONS, 'Fluid Den Mult.': '1.0000'}}
                      for i, kind, expression in [(1, 'SUS', 'W+P1'), (2, 'OCC', 'W+P1+F1'),
                                                   (3, 'OCC', 'W+P1+F2'), (4, 'OCC', 'W+P1+F3'),
                                                   (5, 'SUS', 'W+P1+F4')]]
        self.document = {'load_cases': self.cases, 'configuration': {'raw_entries': [
            {'text': '    Liberal Allowable Flag .....    1.000 '}]}}
        self.payload = {'source_model': {'units': 'mm', 'forces': self.forces,
                                        'requested_code_edition': 'B31.3-2020'}}
        self.output = 'CAESAR II 2019\nB31.3-2016 STRESSES REPORT\nLiberal Allowable Flag ..... .000\n'
        self.output += 'CAESAR II  LOAD CASE REPORT\n'
        for case in self.cases:
            self.output += f"CASE {case['number']} ({case['type']}) {case['expression']}\n"
            self.output += '\n'.join(f'     {key}: {value}' for key, value in OPTIONS.items()) + '\n'
        self.output += 'WARNINGS REPORT\n'
        self.write_files()
        self.reader = patch('native_doc_verify.read_network_echo', return_value={
            'mapped_fields_match': True, 'all_conditions_verified': False,
            'checks': [{'matches': True}] * 180})
        self.mock_reader = self.reader.start()
        self.addCleanup(self.reader.stop)

    def write_files(self):
        (self.path / 'cards.json').write_text(json.dumps(self.payload), encoding='utf-8')
        (self.path / 'document.json').write_text(json.dumps(self.document), encoding='utf-8')
        (self.path / 'MODEL.NTXT').write_text(ntxt_text(self.vectors), encoding='utf-8')
        (self.path / 'MODEL.OUT').write_text(self.output, encoding='utf-8')

    def test_force_162_basic_180_loadcase_45_pass_without_claiming_full_input_or_equivalence(self):
        before = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in self.path.iterdir()}
        result = verify_native_document(self.path)
        self.assertTrue(result['force_verified'])
        self.assertTrue(result['basic_input_verified'])
        self.assertTrue(result['load_cases_verified'])
        self.assertEqual(result['force_verification']['matched'], 162)
        self.assertEqual(result['load_case_verification']['matched'], 45)
        self.assertEqual(len(result['basic_input_verification']['checks']), 180)
        self.assertFalse(result['code_edition_match'])
        self.assertEqual(result['code_editions']['actual'], ['B31.3-2016'])
        self.assertFalse(result['execution_options_match'])
        self.assertEqual(result['execution_options']['checks'][0]['actual'], 0)
        self.assertTrue(result['cannot_equivalent'])
        self.assertFalse(result['native_input_readback_verified'])
        self.assertFalse(result['all_native_inputs_verified'])
        self.assertEqual(len(result['load_case_verification']['unverified_source_options']), 5)
        self.assertFalse(result['load_case_verification']['all_load_case_options_verified'])
        self.assertEqual(before, {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in self.path.iterdir()})

    def test_r4_style_xyz_and_f1_loss_is_detected(self):
        self.vectors[140][0] = [0, 475, 475, 0, 0, 0]
        self.write_files()
        result = verify_native_document(self.path)
        self.assertFalse(result['force_verified'])
        self.assertTrue(result['load_cases_verified'])
        mismatches = [c for c in result['force_verification']['checks'] if not c['matches']]
        self.assertEqual({c['component'] for c in mismatches}, {'fx_n', 'fy_n', 'fz_n'})

    def test_missing_f4_and_extra_native_force_node_are_rejected(self):
        self.vectors[170][3] = [0] * 6
        self.write_files()
        self.assertFalse(verify_native_document(self.path)['force_verified'])
        self.vectors[999] = [[1, 0, 0, 0, 0, 0]]
        self.write_files()
        result = verify_native_document(self.path)
        self.assertFalse(result['force_verified'])
        self.assertEqual(result['force_verification']['unexpected_nodes'], [999])

    def test_case_expression_and_friction_option_changes_are_detected(self):
        self.output = self.output.replace('CASE 5 (SUS) W+P1+F4', 'CASE 5 (SUS) W+P1+F3')
        self.output = self.output.replace('Friction Mult.: 1.0000', 'Friction Mult.: 2.0000', 1)
        self.write_files()
        result = verify_native_document(self.path)
        self.assertFalse(result['load_cases_verified'])
        fields = {c['field'] for c in result['load_case_verification']['checks'] if not c['matches']}
        self.assertEqual(fields, {'expression', 'Friction Mult.'})

    def test_result_headers_without_load_case_report_do_not_verify_options(self):
        self.output = 'CAESAR II 2019\nB31.3-2016 STRESSES REPORT\nCASE 1 (SUS) W+P1\n'
        self.write_files()
        result = verify_native_document(self.path)
        self.assertFalse(result['load_cases_verified'])
        self.assertTrue(any(e['scope'] == 'load_cases' for e in result['errors']))

    def test_unknown_force_version_is_rejected_independently_of_other_domains(self):
        path = self.path / 'MODEL.NTXT'
        path.write_text(path.read_text().replace('11.00000', '13.00000'), encoding='utf-8')
        result = verify_native_document(self.path)
        self.assertFalse(result['force_verified'])
        self.assertTrue(result['load_cases_verified'])
        self.assertTrue(any(e['scope'] == 'forces' for e in result['errors']))

    def test_source_explicit_zero_execution_flag_is_preserved(self):
        self.document['configuration']['raw_entries'][0]['text'] = 'Liberal Allowable Flag ..... .000'
        self.payload['source_model']['requested_code_edition'] = 'B31.3-2016'
        self.write_files()
        result = verify_native_document(self.path)
        self.assertTrue(result['execution_options_match'])
        self.assertTrue(result['code_edition_match'])
        self.assertTrue(result['cannot_equivalent'])
        self.assertFalse(result['all_native_inputs_verified'])

    def test_compact_mcp_summary_archives_checks_and_propagates_basic_failure(self):
        self.mock_reader.return_value = {'mapped_fields_match': False, 'all_conditions_verified': False,
                                          'checks': [{'matches': False}]}
        result = verify_document_native(self.path)
        self.assertFalse(result['basic_input_verified'])
        self.assertTrue(result['force_verified'])
        self.assertNotIn('force_verification', result)
        self.assertEqual(result['counts']['force_matched'], 162)
        report = Path(result['report'])
        self.assertEqual(result['report_sha256'], hashlib.sha256(report.read_bytes()).hexdigest())
        full = json.loads(report.read_text(encoding='utf-8'))
        self.assertEqual(len(full['force_verification']['checks']), 162)
        self.assertTrue(full['cannot_equivalent'])


class NativeLoadCaseIdentityTests(unittest.TestCase):
    def setUp(self):
        self.requested = [{'number': 3, 'type': 'ALT-SUS', 'expression': 'W+P1', 'raw_options': dict(OPTIONS)},
                          {'number': 4, 'type': 'SUS', 'expression': 'W+P1', 'raw_options': dict(OPTIONS)},
                          {'number': 5, 'type': 'EXP', 'expression': 'L5=L2-L4', 'raw_options': dict(OPTIONS)}]

    def report(self, cases):
        return ('CAESAR II LOAD CASE REPORT\n' + ''.join(
            f"CASE {case['number']} ({case['type']}) {case['expression']}\n" +
            '\n'.join(f'{key}: {value}' for key, value in case.get('raw_options', OPTIONS).items()) + '\n'
            for case in cases) + 'WARNINGS REPORT\n')

    def test_alt_sus_and_own_l5_label_are_matched_without_losing_option_checks(self):
        native = deepcopy(self.requested)
        native[0]['type'] = 'Alt-SUS'
        native[2]['expression'] = 'L2-L4'
        result = verify_native_load_cases(self.requested, self.report(native))
        self.assertTrue(result['verified'], result)
        self.assertEqual(result['checks_total'], 27)
        self.assertEqual(result['matched'], 27)
        self.assertTrue(result['all_load_case_options_verified'])

    def test_changed_alt_type_math_or_option_are_still_rejected(self):
        for field, value in [('type', 'SUS'), ('expression', 'W-P1')]:
            native = deepcopy(self.requested)
            native[0][field] = value
            self.assertFalse(verify_native_load_cases(self.requested, self.report(native))['verified'])
        for expression in ('L2+L4', 'L6=L2-L4'):
            native = deepcopy(self.requested)
            native[2]['expression'] = expression
            self.assertFalse(verify_native_load_cases(self.requested, self.report(native))['verified'])
        native = deepcopy(self.requested)
        native[0]['raw_options']['Friction Mult.'] = '2.0000'
        self.assertFalse(verify_native_load_cases(self.requested, self.report(native))['verified'])

    def test_duplicate_missing_and_unexpected_numbers_cannot_be_merged(self):
        with self.assertRaises(ValueError):
            read_native_load_case_report(self.report(self.requested + [self.requested[0]]))
        with self.assertRaises(ValueError):
            verify_native_load_cases(self.requested + [self.requested[0]], self.report(self.requested))
        missing = verify_native_load_cases(self.requested, self.report(self.requested[:2]))
        self.assertFalse(missing['verified'])
        self.assertEqual(missing['missing_cases'], [5])
        extra = deepcopy(self.requested[0]); extra['number'] = 6
        unexpected = verify_native_load_cases(self.requested, self.report(self.requested + [extra]))
        self.assertFalse(unexpected['verified'])
        self.assertEqual(unexpected['unexpected_cases'], [6])


if __name__ == '__main__':
    unittest.main()
