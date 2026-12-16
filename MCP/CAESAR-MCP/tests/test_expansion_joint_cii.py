"""UIS原文有限长度膨胀节的五值EXPJT卡及目标默认，拒绝不完整刚度。"""

from copy import deepcopy
import unittest

import cii_v2
from test_document_cii import example_model, conditions, sections, numbers


def source_joint():
    # 原文混合单位1236/2482 lb/in、有效直径131.1mm；转换到writer的SI接口。
    return {'axial_stiffness_n_per_mm':1236 / 5.71014716277,
            'transverse_stiffness_n_per_mm':2482 / 5.71014716277,
            'effective_diameter_mm':131.1}


class ExpansionJointCiiTests(unittest.TestCase):
    def setUp(self):
        self.model = example_model()
        self.conditions = conditions()
        element = self.model['elements'][-1]
        element.update(kind='expansion_joint', dx=0, dy=444, dz=0, expansion_joint=source_joint())
        element.pop('weight_kg')
        element.pop('rigid_type')
        self.model['nodes'][-1]['xyz_mm'] = [2500,2944,0]

    def write(self):
        return cii_v2.write_cii(self.model, self.conditions, [])

    def test_uis_joint_preserves_finite_geometry_stiffness_pressure_thrust_and_default_provenance(self):
        self.model['elements'][0]['bend_flange_count'] = 2
        self.conditions['/DOCUMENT']['hydrotest_pressure_mpa'] = 2.94
        before = deepcopy(self.model)
        output = sections(self.write())
        self.assertEqual(numbers(output['CONTROL'])[7:9], [0,1])
        self.assertEqual(len(output['EXPJT']), 1)
        self.assertEqual(len(output['EXPJT'][0]), 67)
        values = numbers(output['EXPJT'])
        self.assertEqual(values[:4], [1236,2482,0,100000])
        self.assertAlmostEqual(values[4], 131.1 / 25.4, delta=1e-6)
        pointers = numbers(output['ELEMENTS'][4 * 15 + 12:5 * 15])
        self.assertEqual(pointers[1:3], [0,1])
        main = numbers(output['ELEMENTS'][4 * 15:4 * 15 + 9])
        self.assertAlmostEqual(main[3], 444 / 25.4, delta=1e-5)
        self.assertAlmostEqual(main[35], 2.94 * 145.03773773, delta=1e-4)
        self.assertEqual(numbers(output['BEND'])[1], 2)
        mapping = cii_v2.describe_mapping(self.model, self.conditions, [])['expansion_joint_mapping']
        entry = mapping['elements'][0]
        self.assertEqual(entry['calculated_by_native'], ['bending_stiffness_nm_per_deg'])
        self.assertEqual(entry['target_defaults']['torsional_stiffness']['value'], 100000)
        self.assertNotIn('torsional_stiffness_nm_per_deg', entry['source_properties'])
        self.assertFalse(mapping['native_readback_verified'])
        self.assertEqual(self.model, before)

    def test_explicit_rotations_and_zero_effective_id_are_not_replaced_by_defaults(self):
        properties = self.model['elements'][-1]['expansion_joint']
        properties.pop('transverse_stiffness_n_per_mm')
        properties.update(bending_stiffness_nm_per_deg=10, torsional_stiffness_nm_per_deg=20,
                          effective_diameter_mm=0)
        values = numbers(sections(self.write())['EXPJT'])
        self.assertEqual(values[1], 0)
        self.assertAlmostEqual(values[2], 10 * 8.85074579133, delta=1e-5)
        self.assertAlmostEqual(values[3], 20 * 8.85074579133, delta=1e-4)
        self.assertEqual(values[4], 0)
        entry = cii_v2.describe_mapping(self.model, self.conditions, [])['expansion_joint_mapping']['elements'][0]
        self.assertEqual(entry['target_defaults'], {})
        self.assertEqual(entry['calculated_by_native'], ['transverse_stiffness_n_per_mm'])

    def test_invalid_or_ambiguous_joint_fields_do_not_become_ordinary_pipe(self):
        original = source_joint()
        invalid = [None, {}, dict(original, axial_stiffness_n_per_mm=0),
                   dict(original, axial_stiffness_n_per_mm=True),
                   dict(original, transverse_stiffness_n_per_mm=0),
                   dict(original, bending_stiffness_nm_per_deg=10),
                   dict(original, torsional_stiffness_nm_per_deg=0),
                   dict(original, effective_diameter_mm=-1),
                   dict(original, axial_stiffness_n_per_mm=float('nan')),
                   dict(original, torsional_stiffness_nm_per_deg=float('inf')),
                   dict(original, axial_stiffness_n_per_mm=1e38),
                   dict(original, unknown_joint_type='rubber')]
        for properties in invalid:
            with self.subTest(properties=properties):
                self.model['elements'][-1]['expansion_joint'] = properties
                with self.assertRaises(ValueError):
                    self.write()

    def test_zero_length_joint_remains_explicitly_unadapted(self):
        self.model['elements'][-1].update(dx=0,dy=0,dz=0)
        self.model['nodes'][-1]['xyz_mm'] = [2500,2500,0]
        with self.assertRaisesRegex(ValueError, '零长度'):
            self.write()


if __name__ == '__main__':
    unittest.main()
