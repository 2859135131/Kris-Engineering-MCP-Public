"""源ANC的K/Kr分别进入六个原生自由度，不能静默舍弃转动刚度。"""

from copy import deepcopy
import unittest

import cii_v2
from test_document_cii import example_model, conditions, sections, numbers


class FiniteAnchorCiiTests(unittest.TestCase):
    def setUp(self):
        self.model = example_model()
        self.conditions = conditions()
        self.restraints = [{'node':60, 'type':'ANC', 'stiffness_n_per_mm':600000,
                            'stiffness_nm_per_deg':6000000, 'tag':'SOURCE ANC'}]

    def write(self):
        return cii_v2.write_cii(self.model, self.conditions, self.restraints)

    def test_source_dual_stiffness_anchor_has_six_independently_dimensioned_native_rows(self):
        before = deepcopy(self.restraints)
        output = sections(self.write())
        self.assertEqual(numbers(output['CONTROL'])[9], 1)
        rows = [numbers(output['RESTRANT'][i:i + 2]) for i in range(0, 24, 4)]
        self.assertEqual([row[0] for row in rows], [60] * 6)
        self.assertEqual([row[1] for row in rows], [2, 3, 4, 5, 6, 7])
        for row in rows[:3]:
            self.assertAlmostEqual(row[2], 600000 * 5.71014716277, delta=1)
        for row in rows[3:]:
            self.assertAlmostEqual(row[2], 6000000 * 8.85074579133, delta=10)
        self.assertEqual([row[6:] for row in rows], [[1,0,0],[0,1,0],[0,0,1]] * 2)
        mapping = cii_v2.describe_mapping(self.model, self.conditions, self.restraints)['restraint_mapping']
        self.assertEqual(mapping['source_record_count'], 1)
        self.assertEqual(mapping['native_record_count'], 6)
        self.assertEqual(mapping['expanded_anchors'][0]['source_record'], before[0])
        self.assertFalse(mapping['native_readback_verified'])
        self.assertEqual(self.restraints, before)

    def test_simple_anchor_retains_single_anc_row(self):
        self.restraints = [{'node':60, 'type':'ANC'}]
        rows = sections(self.write())['RESTRANT']
        self.assertEqual(numbers(rows[:2])[:3], [60, 1, 1e12])
        self.assertTrue(all(value == 0 for offset in range(4, 24, 4) for value in numbers(rows[offset:offset + 2])))

    def test_other_mixed_stiffness_fields_and_unsupported_dual_anchor_attributes_are_rejected(self):
        original = self.restraints[0]
        invalid = [dict(original, type='Y'), dict(original, stiffness_native=100),
                   dict(original, stiffness_n_per_mm=0), dict(original, stiffness_nm_per_deg=-1),
                   dict(original, stiffness_nm_per_deg=float('inf')),
                   dict(original, gap_mm=1), dict(original, friction=.3),
                   dict(original, direction_cosines=[1,0,0])]
        for record in invalid:
            with self.subTest(record=record):
                self.restraints = [record]
                with self.assertRaises(ValueError):
                    self.write()

    def test_expansion_cannot_truncate_constraints_beyond_six_slots_on_only_incident_element(self):
        self.restraints.append({'node':60, 'type':'Y'})
        with self.assertRaisesRegex(ValueError, '六项'):
            self.write()


if __name__ == '__main__':
    unittest.main()
