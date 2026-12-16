"""2019 UNIFORM的真实单位、九槽、继承和显式清零；不启动原生程序。"""

from copy import deepcopy
import unittest

import cii_v2
from test_document_cii import example_model, conditions, sections, numbers, vector


def uniform(x=0, y=0, z=0, g_factor=False):
    return {'x':x, 'y':y, 'z':z, 'g_factor':g_factor}


class UniformCiiTests(unittest.TestCase):
    def setUp(self):
        self.model = example_model()
        self.conditions = conditions()

    def write(self):
        return cii_v2.write_cii(self.model, self.conditions, [])

    def test_mixed_g_and_force_per_length_retain_u9_and_explicit_zero_inheritance(self):
        self.model['uniform_loads'] = [
            {'element_id':2, 'cases':[uniform(x=.32, g_factor=True)] + [None] * 7 +
             [uniform(x=350.253670492952, y=-175.126835246476, z=87.563417623238)]},
            {'element_id':4, 'cases':[uniform(g_factor=True)]}]
        before = deepcopy(self.model)
        output = sections(self.write())
        self.assertEqual(numbers(output['CONTROL'])[12], 4)
        self.assertEqual(len(output['UNIFORM']), 24)
        self.assertTrue(all(len(line) == 80 for line in output['UNIFORM']))
        pointers = [numbers(output['ELEMENTS'][i * 15 + 12:i * 15 + 15])[6] for i in range(5)]
        self.assertEqual(pointers, [0, 1, 2, 3, 4])
        values = numbers(output['UNIFORM'])
        blocks = [values[i:i + 36] for i in range(0, len(values), 36)]
        self.assertEqual(blocks[0][:4], [.32, 0, 0, 1])
        self.assertEqual(blocks[0][4:32], [0] * 28)
        self.assertEqual(blocks[0][32:], [2, -1, .5, 0])
        self.assertEqual(blocks[0], blocks[1])
        self.assertEqual(blocks[2], [0, 0, 0, 1] + [0] * 32)
        self.assertEqual(blocks[2], blocks[3])
        mapping = cii_v2.describe_mapping(self.model, self.conditions, [])['uniform_load_mapping']
        self.assertEqual(mapping['source_change_count'], 2)
        self.assertEqual(mapping['auxiliary_group_count'], 4)
        self.assertEqual([r['source_element_id'] for r in mapping['elements']], [2, 2, 4, 4])
        self.assertEqual([r['inherited'] for r in mapping['elements']], [False, True, False, True])
        self.assertFalse(mapping['native_readback_verified'])
        self.assertEqual(self.model, before)

    def test_each_of_nine_vectors_has_its_own_g_flag_and_force_f9_stays_independent(self):
        self.model['execution_options'] = {'uniform_load_g':1}
        self.model['uniform_loads'] = [{'element_id':5, 'cases':[
            uniform(x=i + 1, y=-(i + 1), z=i / 10, g_factor=i % 2 == 0) for i in range(9)]}]
        self.model['forces'] = [{'node':60, 'cases':[None] * 8 + [vector(fx_n=44.482216152605)]}]
        output = sections(self.write())
        self.assertEqual(numbers(output['CONTROL'])[11:13], [1, 1])
        pointers = numbers(output['ELEMENTS'][4 * 15 + 12:5 * 15])
        self.assertEqual(pointers[5:7], [1, 1])
        values = numbers(output['UNIFORM'])
        for slot in range(9):
            factor = 1 if slot % 2 == 0 else 1 / 175.126835246476
            self.assertAlmostEqual(values[slot * 4], (slot + 1) * factor, delta=1e-6)
            self.assertAlmostEqual(values[slot * 4 + 1], -(slot + 1) * factor, delta=1e-6)
            self.assertEqual(values[slot * 4 + 3], int(slot % 2 == 0))
        force = numbers(output['FORCMNT'])
        self.assertEqual(force[49], 10)
        self.assertEqual(force[1:49], [0] * 48)

    def test_invalid_schema_units_slots_nodes_and_nonfinite_values_are_rejected(self):
        invalid = [None, {}, 'U1', [{'element_id':2, 'cases':[]}],
                   [{'element_id':2, 'cases':[None]}],
                   [{'element_id':2, 'cases':[uniform()] * 10}],
                   [{'element_id':2, 'cases':[{'x':1, 'y':0, 'z':0}]}],
                   [{'element_id':2, 'cases':[uniform(g_factor=1)]}],
                   [{'element_id':2, 'cases':[uniform(x=True)]}],
                   [{'element_id':2, 'cases':[uniform(y=float('nan'))]}],
                   [{'element_id':2, 'cases':[uniform(z=float('inf'))]}],
                   [{'element_id':2, 'cases':[uniform(x=1e39, g_factor=True)]}],
                   [{'element_id':2, 'cases':[dict(uniform(), units='lb/in')]}],
                   [{'element_id':2, 'cases':[uniform()], 'node':20}],
                   [{'element_id':999, 'cases':[uniform()]}],
                   [{'element_id':True, 'cases':[uniform()]}],
                   [{'element_id':2.5, 'cases':[uniform()]}],
                   [{'element_id':2, 'cases':[uniform()]}] * 2]
        for records in invalid:
            with self.subTest(records=records):
                self.model['uniform_loads'] = records
                with self.assertRaises(ValueError):
                    self.write()

    def test_absent_or_empty_uniform_records_preserve_legacy_cii(self):
        original = self.write()
        self.model['uniform_loads'] = []
        self.assertEqual(self.write(), original)
        self.assertEqual(sections(original)['UNIFORM'], [])


if __name__ == '__main__':
    unittest.main()
