"""复杂连接卡片的格式、单位与分支条件回归；不启动 CAESAR。"""

from copy import deepcopy
import math
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cii_v2


def cards(**changes):
    result = {'material_description': '试算材料', 'elastic_modulus_mpa': 200000,
              'poisson_ratio': 0.3, 'pipe_density_kg_m3': 7850, 'fluid_density_kg_m3': 1000,
              'temperature_c': 50, 'ambient_c': 20, 'pressure_mpa': 0,
              'allowable_mpa': 138, 'yield_mpa': 240, 'insulation_mm': 0,
              'insulation_density_kg_m3': 0, 'corrosion_mm': 0,
              'mill_tolerance_percent': 12.5, 'thermal_expansion_per_c': 12e-6, 'material_id': 1}
    result.update(changes)
    return result


def model():
    points = {10: [0, 0, 0], 20: [1000, 0, 0], 30: [1000, 1000, 0],
              40: [1000, 1500, 0], 50: [1000, 1800, 0], 60: [1000, 2100, 0],
              70: [2000, 1000, 0]}
    rows = [(10, 20, 'bend'), (20, 30, 'pipe'), (30, 40, 'pipe'),
            (40, 50, 'rigid'), (50, 60, 'reducer'), (30, 70, 'pipe')]
    elements = []
    for i, (n1, n2, kind) in enumerate(rows, 1):
        elements.append({'id': i, 'n1': n1, 'n2': n2, 'kind': kind,
                         **dict(zip(('dx', 'dy', 'dz'), [points[n2][j] - points[n1][j] for j in range(3)])),
                         'diameter_mm': 114.3, 'thickness_mm': 6,
                         'pipe': '/PIPE-A', 'branch': '/PIPE-A/BR1' if i != 6 else '/PIPE-A/BR2',
                         'source_type': {'pipe': 'TUBE', 'bend': 'ELBO', 'rigid': 'VALV', 'reducer': 'REDU'}[kind],
                         'source': f'/SOURCE/{i}', 'bend_radius_mm': 152.4,
                         'weight_kg': 10, 'second_diameter_mm': 88.9, 'second_thickness_mm': 4})
    return {'name': '复杂试算', 'sha256': 'a' * 64, 'units': 'mm', 'elements': elements,
            'nodes': [{'id': n, 'xyz_mm': p} for n, p in points.items()],
            'tees': [{'node': 30, 'type': 3, 'pipe': '/PIPE-A', 'source': '/TEE'}]}


def sections(text):
    result = {}
    for line in text.splitlines():
        if line.startswith('#$ '):
            current = line[3:].strip()
            result[current] = []
        else:
            result[current].append(line)
    return result


def numeric(lines):
    # 原生格式固定13列；负数满列时与上一字段之间可以没有空格。
    return [float(line[i:i + 13]) for line in lines for i in range(2, len(line), 13) if line[i:i + 13].strip()]


class ConnectedCiiTests(unittest.TestCase):
    def setUp(self):
        self.model = model()
        self.conditions = {'/PIPE-A': cards()}
        self.restraints = [{'node': 40, 'type': 'ANC', 'tag': 'A40'}]

    def write(self):
        return cii_v2.write_cii(self.model, self.conditions, self.restraints)

    def test_mixed_auxiliary_counts_and_record_lengths_match_native_2019(self):
        s = sections(self.write())
        control = numeric(s['CONTROL'])
        self.assertEqual(control[:6], [6, 0, 0, 0, 1, 0])
        self.assertEqual(control[6:], [1, 1, 0, 1, 0, 0, 0, 0, 0, 1, 1, 0, 0])
        self.assertEqual(len(numeric(s['BEND'])), 14)
        self.assertEqual(len(numeric(s['RIGID'])), 2)
        self.assertEqual(len(numeric(s['ALLOWBLS'])), 153)
        self.assertEqual(len(numeric(s['SIF&TEES'])), 60)
        self.assertEqual(len(numeric(s['REDUCERS'])), 5)
        self.assertEqual(len(s['RESTRANT']), 24)

    def test_anchors_attach_to_an_incident_element(self):
        rows = sections(self.write())['ELEMENTS']
        pointers = [numeric(rows[i * 15 + 12:i * 15 + 15]) for i in range(6)]
        self.assertEqual(pointers[0][3], 0)
        self.assertEqual(pointers[2][3], 1)
        # 每单元都显式关联许用卡片，不把一整组分支条件交给隐式继承。
        self.assertEqual([p[9] for p in pointers], [1] * 6)

    def test_bend_nodes_are_unique_and_do_not_collide_with_source_nodes(self):
        bend = numeric(sections(self.write())['BEND'])
        self.assertEqual(bend[2], -2.0202)
        self.assertGreater(bend[3], 70)
        self.assertGreater(bend[5], 70)
        self.assertNotEqual(bend[3], bend[5])
        self.assertAlmostEqual(bend[0], 6)

    def test_rigid_weight_and_reducer_sections_use_explicit_units(self):
        s = sections(self.write())
        self.assertAlmostEqual(numeric(s['RIGID'])[0], 22.0462262185, places=4)
        self.assertEqual(numeric(s['RIGID'])[1], 1)
        self.assertAlmostEqual(numeric(s['REDUCERS'])[0], 3.5)
        self.assertAlmostEqual(numeric(s['REDUCERS'])[1], 4 / 25.4, places=6)

    def test_rigid_graphics_follow_source_component_type_without_changing_other_cards(self):
        baseline = sections(self.write())
        rigid = self.model['elements'][3]
        before = deepcopy(rigid)
        for source_type, expected in [('VALV', 1), ('FLAN', 2), ('GASK', 0), ('INST', 0), ('PCOM', 0), ('UNKNOWN', 0)]:
            with self.subTest(source_type=source_type):
                rigid['source_type'] = source_type
                actual = sections(self.write())
                self.assertEqual(numeric(actual['RIGID'])[1], expected)
                self.assertEqual(numeric(actual['RIGID'])[0], numeric(baseline['RIGID'])[0])
                expected_rigids = numeric(baseline['RIGID'])
                expected_rigids[1] = expected
                self.assertEqual(numeric(actual['RIGID']), expected_rigids)
                for key in set(baseline) - {'RIGID', 'ELEMENTS'}:
                    self.assertEqual(actual[key], baseline[key], f'{key}不应因图形类型变化而变化')
                labels = {'VALV': 'VALVE', 'FLAN': 'FLANGE', 'GASK': 'GASKET', 'INST': 'INSTRUMENT',
                          'PCOM': 'PIPING_COMPONENT', 'UNKNOWN': 'RIGID'}
                self.assertEqual(len(actual['ELEMENTS']), len(baseline['ELEMENTS']))
                for i in range(len(self.model['elements'])):
                    old = baseline['ELEMENTS'][i * 15:(i + 1) * 15]
                    new = actual['ELEMENTS'][i * 15:(i + 1) * 15]
                    # 全部53项实数、管线名、颜色/可见性和15项辅助指针必须严格不变。
                    self.assertEqual(new[:9], old[:9])
                    self.assertEqual(numeric(new[:9]), numeric(old[:9]))
                    self.assertEqual(new[10:], old[10:])
                    if i == 3:
                        descriptor = labels[source_type] + ' | ' + rigid['source']
                        self.assertEqual(new[9], '       ' + f'{len(descriptor):5d} ' + descriptor)
                    else:
                        self.assertEqual(new[9], old[9])
        self.assertEqual({k: v for k, v in rigid.items() if k != 'source_type'},
                         {k: v for k, v in before.items() if k != 'source_type'})

    def test_explicit_rigid_type_including_zero_has_priority_over_source_type(self):
        rigid = self.model['elements'][3]
        rigid['source_type'] = 'FLAN'
        for explicit in (0, 1, 2, 3, 4, 2.0):
            with self.subTest(rigid_type=explicit):
                rigid['rigid_type'] = explicit
                self.assertEqual(numeric(sections(self.write())['RIGID'])[1], int(explicit))
                description = cii_v2.describe_mapping(self.model, self.conditions, self.restraints)
                self.assertEqual(description['rigid_mapping']['elements'][0]['type_source'], 'explicit_override')

    def test_invalid_explicit_rigid_type_is_rejected_without_truncating_or_defaulting(self):
        for invalid in (-1, 5, 10**1000, 1.5, True, False, None, '1', float('nan'), float('inf'), {}, []):
            with self.subTest(rigid_type=invalid):
                self.model['elements'][3]['rigid_type'] = invalid
                with self.assertRaisesRegex(ValueError, 'rigid_type'):
                    self.write()
                with self.assertRaisesRegex(ValueError, 'rigid_type'):
                    cii_v2.describe_mapping(self.model, self.conditions, self.restraints)

    def test_zero_weight_is_preserved_and_missing_source_graphic_defaults_to_unspecified(self):
        rigid = self.model['elements'][3]
        rigid.pop('source_type')
        rigid['weight_kg'] = 0
        before = deepcopy(self.model)
        self.assertEqual(numeric(sections(self.write())['RIGID']), [0, 0])
        self.assertEqual(self.model, before)
        description = cii_v2.describe_mapping(self.model, self.conditions, self.restraints)['rigid_mapping']
        self.assertEqual(description['unknown_source_default_count'], 1)
        self.assertEqual(description['counts_by_type']['0'], 1)

    def test_rigid_mapping_reports_type_and_source_counts_with_explicit_unspecified_defaults(self):
        self.model['elements'][3]['source_type'] = 'FLAN'
        self.model['elements'][4].update(kind='rigid', source_type='GASK')
        self.model['elements'][5].update(kind='rigid')
        self.model['elements'][5].pop('source_type')
        self.model['elements'][1].update(kind='rigid', source_type='VALV', rigid_type=4)
        description = cii_v2.describe_mapping(self.model, self.conditions, self.restraints)['rigid_mapping']
        self.assertEqual(description['counts_by_type'], {'0': 2, '1': 0, '2': 1, '3': 0, '4': 1})
        self.assertEqual(description['counts_by_source_type'], {'VALV': 1, 'FLAN': 1, 'GASK': 1, 'UNKNOWN': 1})
        self.assertEqual(description['unspecified_type_count'], 2)
        self.assertEqual(description['unknown_source_default_count'], 1)
        self.assertEqual(len(description['elements']), 4)

    def test_real_temperature_and_valid_zero_pressure_are_preserved(self):
        values = numeric(sections(self.write())['ELEMENTS'][:9])
        self.assertEqual(len(values), 53)
        self.assertEqual(values[9], 122)
        self.assertEqual(values[18], 0)
        self.assertAlmostEqual(values[27], 200000 * 145.03773773, delta=10)

    def test_unrequested_optional_cards_preserve_legacy_slots_and_do_not_enable_other_cases(self):
        s = sections(self.write())
        values = numeric(s['ELEMENTS'][:9])
        self.assertEqual(values[9:18], [122] + [0] * 8)
        self.assertEqual(values[18:27], [0] * 9)
        self.assertEqual(values[33:36], [0, 0, 0])
        self.assertEqual(values[36:45], [values[27]] * 9)
        self.assertEqual(values[45:48], [1, 9999.99, 9999.99])
        self.assertEqual(values[48:53], [0] * 5)
        allowable = numeric(s['ALLOWBLS'])
        self.assertEqual(allowable[:4], [allowable[0]] * 4)
        self.assertEqual(allowable[4:8], [1] * 4)
        self.assertEqual(allowable[12:18], [allowable[0]] * 6)
        self.assertEqual(allowable[18:24], [1] * 6)
        self.assertTrue(all(v == 0 for v in allowable[24:]))

    def test_all_nine_temperature_and_pressure_slots_use_exact_documented_rel_indices(self):
        temperatures = [20 + 10 * i for i in range(9)]
        pressures = [i / 10 for i in range(9)]
        self.conditions = {'/PIPE-A': cards(temperature_cases_c=temperatures, pressure_cases_mpa=pressures)}
        values = numeric(sections(self.write())['ELEMENTS'][:9])
        self.assertEqual(values[9:18], [v * 1.8 + 32 for v in temperatures])
        for i, value in enumerate(pressures):
            self.assertAlmostEqual(values[18 + i], value * cii_v2.PSI_PER_MPA, delta=.0001)
        summary = cii_v2.describe_mapping(self.model, self.conditions, self.restraints)['thermal_by_scope']['/PIPE-A']
        self.assertEqual(summary['requested_temperature_slots'], list(range(1, 10)))
        self.assertEqual(summary['temperature_c'], 20)
        self.assertEqual(summary['native_temperature_f'], 68)

    def test_sparse_arrays_preserve_unrequested_temperature_and_pressure_slots_and_hot_defaults(self):
        self.conditions = {'/PIPE-A': cards(temperature_cases_c=[None, 100, None, 80],
                                          pressure_cases_mpa=[None, None, 2],
                                          hot_elastic_modulus_mpa=[190000, None, 180000],
                                          hot_allowable_mpa=[120, None, 110],
                                          stress_range_reduction_factors=[.9, None, .8])}
        s = sections(self.write())
        values = numeric(s['ELEMENTS'][:9])
        self.assertEqual(values[9:18], [122, 212, 0, 176] + [0] * 5)
        self.assertEqual(values[18:20], [0, 0])
        self.assertAlmostEqual(values[20], 2 * cii_v2.PSI_PER_MPA, delta=.0001)
        self.assertEqual(values[21:27], [0] * 6)
        for i, value in enumerate([190000, 200000, 180000] + [200000] * 6):
            self.assertAlmostEqual(values[36 + i], value * cii_v2.PSI_PER_MPA, delta=10)
        allowable = numeric(s['ALLOWBLS'])
        self.assertAlmostEqual(allowable[0], 138 * cii_v2.PSI_PER_MPA, delta=.01)
        self.assertAlmostEqual(allowable[1], 120 * cii_v2.PSI_PER_MPA, delta=.01)
        self.assertEqual(allowable[2], allowable[0])
        self.assertAlmostEqual(allowable[3], 110 * cii_v2.PSI_PER_MPA, delta=.01)
        self.assertEqual(allowable[4:7], [.9, 1, .8])
        self.assertEqual(allowable[12:18], [allowable[0]] * 6)

    def test_nine_hot_allowables_and_reduction_factors_skip_other_allowable_fields(self):
        hot = [130 - i for i in range(9)]
        factors = [1 - i / 20 for i in range(9)]
        self.conditions = {'/PIPE-A': cards(hot_allowable_mpa=hot,
                                          stress_range_reduction_factors=factors,
                                          weld_joint_efficiency=.85)}
        allowable = numeric(sections(self.write())['ALLOWBLS'])
        for i, value in enumerate(hot):
            index = i + 1 if i < 3 else i + 9
            self.assertAlmostEqual(allowable[index], value * cii_v2.PSI_PER_MPA, delta=.01)
        for i, value in enumerate(factors):
            index = i + 4 if i < 3 else i + 15
            self.assertEqual(allowable[index], value)
        self.assertEqual(allowable[7], .85)
        self.assertAlmostEqual(allowable[8], 240 * cii_v2.PSI_PER_MPA, delta=.01)
        self.assertEqual(allowable[9:12], [0, 0, 3])
        self.assertTrue(all(v == 0 for v in allowable[24:]))

    def test_seam_weld_positive_tolerance_hydro_and_layers_have_explicit_units(self):
        self.conditions = {'/PIPE-A': cards(positive_mill_tolerance_percent=10, seam_welded=True,
                                          hydrotest_pressure_mpa=2, weld_strength_reduction_factor=.9,
                                          cladding_thickness_mm=1.27, cladding_density_kg_m3=2700,
                                          insulation_cladding_weight_n_per_m=175.126835246476,
                                          refractory_thickness_mm=2.54, refractory_density_kg_m3=2000)}
        values = numeric(sections(self.write())['ELEMENTS'][:9])
        self.assertEqual(values[33:35], [10, 1])
        self.assertAlmostEqual(values[35], 2 * cii_v2.PSI_PER_MPA, delta=.0001)
        self.assertEqual(values[45], .9)
        self.assertEqual(values[48], .05)
        self.assertAlmostEqual(values[49], 2700 * cii_v2.DENSITY_FACTOR, delta=1e-7)
        self.assertEqual(values[50], 1)
        self.assertEqual(values[51], .1)
        self.assertAlmostEqual(values[52], 2000 * cii_v2.DENSITY_FACTOR, delta=1e-7)

    def test_optional_direct_writer_inputs_are_validated_and_refractory_cannot_close_bore(self):
        invalids = [('temperature_cases_c', [None, -32 / 1.8]), ('pressure_cases_mpa', [1] * 10),
                    ('pressure_cases_mpa', [None, -1]), ('hot_elastic_modulus_mpa', [0]),
                    ('hot_allowable_mpa', [math.inf]), ('stress_range_reduction_factors', [1.2]),
                    ('positive_mill_tolerance_percent', -1), ('hydrotest_pressure_mpa', True),
                    ('seam_welded', 1), ('refractory_thickness_mm', 50)]
        for field, value in invalids:
            with self.subTest(field=field, value=value):
                self.conditions = {'/PIPE-A': cards(**{field: value})}
                with self.assertRaises(ValueError):
                    self.write()

    def test_branch_conditions_override_parent_pipe_for_pressure_and_temperature(self):
        self.conditions['/PIPE-A/BR2'] = {'cards': cards(pressure_mpa=1.2, temperature_c=80, allowable_mpa=120)}
        s = sections(self.write())
        first = numeric(s['ELEMENTS'][:9])
        last = numeric(s['ELEMENTS'][5 * 15:5 * 15 + 9])
        self.assertEqual(first[18], 0)
        self.assertAlmostEqual(last[18], 174.0453)
        self.assertEqual(last[9], 176)
        self.assertEqual(len(numeric(s['ALLOWBLS'])), 306)
        self.assertEqual(numeric(s['ELEMENTS'][5 * 15 + 12:6 * 15])[9], 2)

    def test_material_array_has_one_entry_for_every_element(self):
        s = sections(self.write())['MISCEL_1']
        self.assertEqual(numeric(s[:1]), [1] * 6)
        self.conditions['/PIPE-A/BR2'] = cards(material_id=2)
        self.assertEqual(numeric(sections(self.write())['MISCEL_1'][:1]), [1, 1, 1, 1, 1, 2])

    def test_legacy_native_integer_metadata_and_execution_options_stay_decimal(self):
        s = sections(self.write())
        for i in range(len(self.model['elements'])):
            color = s['ELEMENTS'][i * 15 + 11]
            self.assertEqual(color, '  ' + f'{-1:13d}{-1:13d}')
            self.assertNotIn('E', color)
        execution = s['MISCEL_1'][-4:]
        self.assertTrue(all('E' not in row for row in execution))
        self.assertEqual(numeric([execution[1]])[2:4], [68, 12])

    def test_tee_type_and_unique_definition(self):
        s = numeric(sections(self.write())['SIF&TEES'])
        self.assertEqual(s[:2], [30, 3])
        self.assertEqual(s[30:32], [0, 0])
        self.assertEqual(s[22:24], [9999.99, 9999.99])

    def test_global_origins_use_english_compound_feet_while_deltas_use_inches(self):
        self.model['nodes'] += [{'id': 100, 'xyz_mm': [2540, 5080, 7620]}, {'id': 110, 'xyz_mm': [2794, 5080, 7620]}]
        e = deepcopy(self.model['elements'][1])
        e.update(id=7, n1=100, n2=110, dx=254, dy=0, dz=0)
        self.model['elements'].append(e)
        coords = numeric(sections(self.write())['COORDS'])
        self.assertEqual(coords[0], 2)
        self.assertEqual(coords[1:5], [10, 0, 0, 0])
        # 2540/5080/7620mm分别为8.3333/16.6667/25ft，而不是100/200/300in。
        self.assertEqual(coords[5:], [100, 8.3333, 16.6667, 25])
        for source, native in zip((2540, 5080, 7620), coords[6:]):
            self.assertAlmostEqual(source, native * 304.8, delta=.02)
        self.assertAlmostEqual(numeric(sections(self.write())['ELEMENTS'][6*15:6*15+9])[2], 10)

    def test_thermal_mapping_discloses_unused_alpha(self):
        summary = cii_v2.describe_mapping(self.model, self.conditions, self.restraints)
        thermal = summary['thermal_by_scope']['/PIPE-A']
        self.assertFalse(thermal['supplied_thermal_expansion_used'])
        self.assertEqual(thermal['native_temperature_f'], 122)
        self.assertEqual(thermal['material_id'], 1)
        self.assertEqual(thermal['supplied_thermal_expansion_per_c'], 12e-6)

    def test_mixed_global_ambient_is_rejected_instead_of_silently_changing_one_branch(self):
        self.conditions['/PIPE-A/BR2'] = cards(ambient_c=25)
        with self.assertRaisesRegex(ValueError, '安装温度'):
            self.write()

    def test_coordinate_disagreement_and_invalid_sections_are_rejected(self):
        self.model['elements'][0]['dx'] = 2000
        with self.assertRaisesRegex(ValueError, '增量'):
            self.write()
        self.model = model()
        self.model['elements'][4]['second_thickness_mm'] = 50
        with self.assertRaisesRegex(ValueError, '第二截面'):
            self.write()

    def test_non_finite_conditions_and_unknown_auxiliaries_are_rejected(self):
        self.conditions = {'/PIPE-A': cards(pressure_mpa=math.inf)}
        with self.assertRaisesRegex(ValueError, '有限'):
            self.write()
        self.conditions = {'/PIPE-A': cards()}
        self.model['elements'][0]['kind'] = 'spring_hanger'
        with self.assertRaisesRegex(ValueError, '单元类型'):
            self.write()

    def test_user_defined_material_cannot_be_misread_as_native_library_temperature(self):
        self.conditions = {'/PIPE-A': cards(material_id=21)}
        with self.assertRaisesRegex(ValueError, '材料ID'):
            self.write()

    def test_directional_restraint_code_and_metric_stiffness(self):
        self.restraints = [{'node': 40, 'type': '+Y', 'stiffness_n_per_mm': 100,
                            'gap_mm': 2.54, 'friction': 0.3}]
        row = numeric(sections(self.write())['RESTRANT'][:2])
        self.assertEqual(row[:2], [40, 14])
        self.assertAlmostEqual(row[2], 571.0147, places=3)
        self.assertAlmostEqual(row[3], 0.1)
        self.assertEqual(row[4], 0.3)
        self.assertEqual(row[6:], [0, 1, 0])


if __name__ == '__main__':
    unittest.main()
