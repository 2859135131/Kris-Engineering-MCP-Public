"""文档卡片至CII的单位、槽位和拒绝边界；不启动原生程序。"""

from copy import deepcopy
from pathlib import Path
import math
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cii_v2


def sections(text):
    result = {}
    for line in text.splitlines():
        if line.startswith('#$ '):
            current = line[3:].strip()
            result[current] = []
        else:
            result[current].append(line)
    return result


def numbers(lines):
    return [float(line[i:i + 13]) for line in lines for i in range(2, len(line), 13)
            if line[i:i + 13].strip()]


def vector(**changes):
    result = dict.fromkeys(cii_v2.FORCE_COMPONENTS, 0.0)
    result.update(changes)
    return result


def example_model():
    points = {10: [0, 0, 0], 20: [1000, 0, 0], 30: [1000, 1000, 0],
              40: [2000, 2000, 0], 50: [2500, 2500, 0], 60: [3000, 3000, 0]}
    elements = []
    for i, (a, b, kind) in enumerate([(10, 20, 'bend'), (20, 30, 'bend'),
                                      (30, 40, 'pipe'), (40, 50, 'reducer'),
                                      (50, 60, 'rigid')], 1):
        elements.append({'id': i, 'n1': a, 'n2': b, 'kind': kind,
                         **dict(zip(('dx', 'dy', 'dz'), [points[b][j] - points[a][j] for j in range(3)])),
                         'diameter_mm': 114.3, 'thickness_mm': 6,
                         'pipe': '/DOCUMENT', 'source': f'/DOCUMENT/{i}'})
    elements[0].update(bend_radius_mm=152.4, bend_angle_deg=90,
                       bend_intermediate_nodes=[{'node': 15, 'angle_deg': 45},
                                                {'node': 16, 'angle_deg': 90}])
    elements[1].update(bend_radius_mm=152.4, bend_angle_deg=45,
                       bend_intermediate_nodes=[{'node': 25, 'angle_deg': 22.5}])
    elements[3].update(second_diameter_mm=88.9, second_thickness_mm=4,
                       reducer_alpha_deg=20)
    elements[4].update(weight_kg=12.5, rigid_type=4)
    return {'units': 'mm', 'elements': elements,
            'nodes': [{'id': node, 'xyz_mm': point} for node, point in points.items()],
            'tees': [{'node': 30, 'type': 7}]}


def conditions():
    return {'/DOCUMENT': {'temperature_c': 143.33333333333334, 'ambient_c': 21.11111111111111,
                          'pressure_mpa': 1.6306101287551177, 'elastic_modulus_mpa': 200000,
                          'poisson_ratio': .3, 'pipe_density_kg_m3': 7850,
                          'fluid_density_kg_m3': 1000, 'insulation_density_kg_m3': 0,
                          'insulation_mm': 0, 'corrosion_mm': 0,
                          'mill_tolerance_percent': 12.5, 'allowable_mpa': 138,
                          'yield_mpa': 240, 'material_id': 106, 'code_id': 3}}


class DocumentCiiTests(unittest.TestCase):
    def setUp(self):
        self.model = example_model()
        self.conditions = conditions()
        self.restraints = []

    def write(self):
        return cii_v2.write_cii(self.model, self.conditions, self.restraints)

    def test_f1_f4_are_distinct_force_and_moment_vectors_with_input_units(self):
        self.model['forces'] = [{'node': 60, 'cases': [
            vector(fx_n=cii_v2.NEWTONS_PER_LBF, my_nm=1),
            vector(fy_n=-2 * cii_v2.NEWTONS_PER_LBF, mz_nm=-2),
            vector(fz_n=3 * cii_v2.NEWTONS_PER_LBF, mx_nm=3),
            vector(fx_n=-4 * cii_v2.NEWTONS_PER_LBF, fy_n=4 * cii_v2.NEWTONS_PER_LBF)]}]
        s = sections(self.write())
        force = numbers(s['FORCMNT'])
        self.assertEqual(len(s['FORCMNT']), 20)
        self.assertEqual([len(numbers([line])) for line in s['FORCMNT']],
                         ([1] + [6] * 9) * 2)
        self.assertEqual(len(force), 110)
        self.assertEqual(force[0], 60)
        self.assertEqual(force[1:4], [1, 0, 0])
        self.assertAlmostEqual(force[5], 8.85074579133, delta=1e-6)
        self.assertEqual(force[7:10], [0, -2, 0])
        self.assertAlmostEqual(force[12], -17.70149158266, delta=1e-5)
        self.assertEqual(force[13:16], [0, 0, 3])
        self.assertAlmostEqual(force[16], 26.55223737399, delta=1e-5)
        self.assertEqual(force[19:25], [-4, 4, 0, 0, 0, 0])
        self.assertEqual(force[25:], [0] * 85)
        self.assertEqual(numbers(s['CONTROL'])[11], 1)
        pointers = [numbers(s['ELEMENTS'][i * 15 + 12:i * 15 + 15]) for i in range(5)]
        self.assertEqual([p[5] for p in pointers], [0, 0, 0, 0, 1])

    def test_two_node_specs_share_one_auxiliary_and_can_address_bend_node(self):
        self.model['forces'] = [{'node': 10, 'cases': [vector(fx_n=10)]},
                                {'node': 15, 'cases': [None, vector(fy_n=-20)]}]
        s = sections(self.write())
        force = numbers(s['FORCMNT'])
        self.assertEqual((force[0], force[55]), (10, 15))
        self.assertEqual(force[56:62], [0] * 6)
        self.assertAlmostEqual(force[63], -20 / cii_v2.NEWTONS_PER_LBF, delta=1e-6)
        self.assertEqual(numbers(s['CONTROL'])[11], 1)
        self.assertEqual(numbers(s['ELEMENTS'][12:15])[5], 1)

    def test_sparse_requested_slots_and_explicit_zero_are_preserved(self):
        self.model['forces'] = [{'node': 60, 'cases': [vector(), None, None, vector(fz_n=4),
                                                     None, None, None, None, vector(mx_nm=9)]}]
        summary = cii_v2.describe_mapping(self.model, self.conditions, self.restraints)
        self.assertEqual(summary['force_mapping']['nodes'][0]['requested_slots'], [1, 4, 9])
        self.assertEqual(summary['force_mapping']['native_units']['moment'], 'in.lb.')
        self.assertFalse(summary['force_mapping']['native_readback_verified'])
        force = numbers(sections(self.write())['FORCMNT'])
        self.assertEqual(force[7:19], [0] * 12)
        self.assertAlmostEqual(force[52], 9 * cii_v2.IN_LBF_PER_NM, delta=1e-5)

    def test_unknown_incomplete_or_nonfinite_force_values_are_rejected(self):
        bad = [None, {}, {'node': 60, 'cases': []},
               {'node': 60, 'cases': [vector()] * 10},
               {'node': 60, 'cases': [None]},
               {'node': 60, 'cases': [{'fx_n': 1}]},
               {'node': 60, 'cases': [vector(uniform_load=1)]},
               {'node': 60, 'cases': [vector(fx_n=math.nan)]},
               {'node': 60, 'cases': [vector(my_nm=math.inf)]},
               {'node': 60, 'cases': [vector(fx_n=True)]},
               {'node': 60, 'cases': [vector(mx_nm=1e39)]},
               {'node': 60, 'cases': [vector()], 'earthquake': 1},
               {'node': 999, 'cases': [vector()]},
               {'node': 60.5, 'cases': [vector()]},
               {'node': True, 'cases': [vector()]},
               {'node': 60, 'element_id': 1, 'cases': [vector()]}]
        for record in bad:
            with self.subTest(record=record):
                self.model['forces'] = [record]
                with self.assertRaises(ValueError):
                    self.write()
        self.model['forces'] = 'F1'
        with self.assertRaises(ValueError):
            self.write()

    def test_duplicate_or_unattachable_loads_cannot_be_silently_dropped(self):
        self.model['forces'] = [{'node': 60, 'cases': [vector()]}] * 2
        with self.assertRaisesRegex(ValueError, '重复'):
            self.write()
        self.model['forces'] = [{'node': n, 'cases': [vector()]} for n in (10, 15, 16)]
        with self.assertRaisesRegex(ValueError, '两个力节点槽'):
            self.write()
        self.model.pop('forces')
        self.model['wind_loads'] = [{'wx_n_m': 1}]
        with self.assertRaisesRegex(ValueError, '未适配负荷'):
            self.write()

    def test_explicit_45_and_90_degree_points_are_not_replaced_by_generated_near_nodes(self):
        bend = numbers(sections(self.write())['BEND'])
        self.assertEqual(bend[2:8], [45, 15, 90, 16, 0, 0])
        self.assertEqual(bend[16:22], [22.5, 25, 0, 0, 0, 0])
        mapping = cii_v2.describe_mapping(self.model, self.conditions, [])['bend_additional_nodes']
        self.assertEqual(mapping[0]['midpoint_node'], 15)
        self.assertIsNone(mapping[0]['near_node'])
        self.assertEqual(mapping[1]['midpoint_node'], 25)
        self.assertTrue(all(m['explicit_positions'] for m in mapping))
        self.assertEqual({p['node'] for m in mapping for p in m['positions']}, {15, 16, 25})

    def test_legacy_auto_bend_nodes_stay_unique_and_skip_explicit_reservations(self):
        self.model['elements'][0].pop('bend_intermediate_nodes')
        self.model['elements'][1]['bend_intermediate_nodes'] = [{'node': 61, 'angle_deg': 22.5}]
        bend = numbers(sections(self.write())['BEND'])
        self.assertEqual(bend[2:6], [-2.0202, 62, 0, 63])
        self.assertEqual(bend[16:18], [22.5, 61])

    def test_sparse_bend_slot_two_is_not_reordered_to_slot_one(self):
        self.model['elements'][0]['bend_intermediate_nodes'] = [
            {'node': 15, 'angle_deg': 45, 'slot': 2, 'provenance': {'page': 40}}]
        bend = numbers(sections(self.write())['BEND'])
        self.assertEqual(bend[2:8], [0, 0, 45, 15, 0, 0])
        self.model['elements'][0]['bend_intermediate_nodes'][0]['slot'] = 4
        with self.assertRaisesRegex(ValueError, '槽位'):
            self.write()

    def test_colliding_or_invalid_bend_positions_are_rejected(self):
        bad = [[{'node': 20, 'angle_deg': 45}], [{'node': 15, 'angle_deg': 91}],
               [{'node': 15, 'angle_deg': -1}], [{'node': 15, 'angle_deg': 45}] * 2,
               [{'node': True, 'angle_deg': 45}], [{'node': 15, 'angle_deg': 45, 'unknown': 1}],
               [{'node': 14 + i, 'angle_deg': i} for i in range(4)], None]
        for positions in bad:
            with self.subTest(positions=positions):
                self.model = example_model()
                self.model['elements'][0]['bend_intermediate_nodes'] = positions
                with self.assertRaises(ValueError):
                    self.write()
        self.model = example_model()
        self.model['elements'][1]['bend_intermediate_nodes'] = [{'node': 15, 'angle_deg': 22.5}]
        with self.assertRaisesRegex(ValueError, '冲突'):
            self.write()

    def test_guide_positive_negative_y_keep_stiffness_gap_friction_and_bend_association(self):
        self.restraints = [{'node': 15, 'type': 'Guide', 'stiffness_n_per_mm': 100,
                            'gap_mm': 2.54, 'friction': .25},
                           {'node': 40, 'type': '+Y', 'stiffness_n_per_mm': 200, 'friction': .3},
                           {'node': 50, 'type': '-Y', 'stiffness_n_per_mm': 300, 'gap_mm': 1.27}]
        rows = sections(self.write())['RESTRANT']
        nonzero = [numbers(rows[i:i + 2]) for i in range(0, len(rows), 4)
                   if numbers(rows[i:i + 2])[0]]
        self.assertEqual([r[:2] for r in nonzero], [[15, 8], [40, 14], [50, 17]])
        self.assertAlmostEqual(nonzero[0][2], 571.014716277, delta=1e-4)
        self.assertEqual(nonzero[0][3:5], [.1, .25])
        self.assertAlmostEqual(nonzero[1][2], 1142.029432554, delta=.001)
        self.assertEqual(nonzero[1][4], .3)
        self.assertEqual(nonzero[2][3], .05)

    def test_reducer_rigid_type_four_and_girth_weld_seven_remain_distinct(self):
        s = sections(self.write())
        reducer = numbers(s['REDUCERS'])
        self.assertEqual(reducer[0], 3.5)
        self.assertAlmostEqual(reducer[1], 4 / 25.4, delta=1e-6)
        self.assertEqual(reducer[2], 20)
        rigid = numbers(s['RIGID'])
        self.assertAlmostEqual(rigid[0], 12.5 * cii_v2.LBM_PER_KG, delta=1e-5)
        self.assertEqual(rigid[1], 4)
        self.assertEqual(numbers(s['SIF&TEES'])[:2], [30, 7])

    def test_load_combinations_and_2020_edition_are_preserved_as_unwritten_metadata(self):
        self.model['load_cases'] = [{'number': 2, 'type': 'OCC', 'expression': 'W+P1+F1'},
                                    {'number': 6, 'type': 'EXP', 'expression': 'L5-L1'}]
        self.model['requested_code_edition'] = 'B31.3-2020'
        requested = deepcopy(self.model['load_cases'])
        mapping = cii_v2.describe_mapping(self.model, self.conditions, [])
        self.assertEqual(mapping['load_case_mapping']['requested'], requested)
        self.assertFalse(mapping['load_case_mapping']['written_to_cii'])
        self.assertFalse(mapping['load_case_mapping']['native_configuration_verified'])
        self.assertEqual(mapping['code_edition_mapping']['requested'], 'B31.3-2020')
        self.assertFalse(mapping['code_edition_mapping']['edition_selected_by_writer'])
        self.assertFalse(mapping['code_edition_mapping']['cross_version_compatibility_verified'])
        self.assertNotIn('W+P1+F1', self.write())
        self.assertNotIn('B31.3-2020', self.write())
        self.assertEqual(self.model['load_cases'], requested)

    def test_absent_and_empty_forces_have_identical_legacy_output(self):
        for element in self.model['elements'][:2]:
            element.pop('bend_intermediate_nodes')
        original = self.write()
        self.model['forces'] = []
        self.assertEqual(self.write(), original)
        self.assertEqual(sections(original)['FORCMNT'], [])
        self.assertEqual(numbers(sections(original)['CONTROL'])[11], 0)

    def test_document_component_name_is_preserved_without_rigid_prefix(self):
        element = self.model['elements'][4]
        element.update(source_origin='document', name='PSV-1908 SOURCE VALVE NAME')
        self.assertEqual(cii_v2.element_name(element), 'PSV-1908 SOURCE VALVE NAME')
        self.assertIn('PSV-1908 SOURCE VALVE NAME', self.write())
        element.pop('source_origin')
        self.assertTrue(cii_v2.element_name(element).startswith('RIGID |'))


if __name__ == '__main__':
    unittest.main()
