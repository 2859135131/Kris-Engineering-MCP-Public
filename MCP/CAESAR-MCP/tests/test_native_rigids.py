"""原生刚性辅助卡片只读核验；合成二进制覆盖指针、节点、空值及格式守卫。"""

import io
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import native_geometry as ng
import native_rigids as nr
from cii_v2 import LBM_PER_KG
from tests.test_native_geometry import container


def model():
    rows = [('pipe', 'TUBE', 0), ('rigid', 'VALV', 10), ('rigid', 'FLAN', 0),
            ('rigid', 'GASK', 0), ('bend', 'ELBO', 0)]
    return {'units': 'mm', 'sha256': 'a' * 64,
            'elements': [{'id': i + 1, 'kind': kind, 'source_type': source_type,
                          'source': f'/SOURCE/{i + 1}', 'n1': (i + 1) * 10, 'n2': (i + 2) * 10,
                          'dx': 254, 'dy': 0, 'dz': 0, 'diameter_mm': 114.3,
                          'thickness_mm': 6, 'weight_kg': weight}
                         for i, (kind, source_type, weight) in enumerate(rows)]}


def native_bytes():
    source = model()
    data = bytearray(nr.ELEMENT_RECORD_OFFSET)
    data[:32] = ng.SIGNATURE
    struct.pack_into('<3i', data, 32, len(source['elements']), 1, 3)
    pointer = 0
    for e in source['elements']:
        row = bytearray(ng.ELEMENT_BYTES)
        if e['kind'] == 'rigid':
            pointer += 1
            struct.pack_into('<i', row, 4, pointer)
        elif e['kind'] == 'bend':
            struct.pack_into('<i', row, 0, 1)
        struct.pack_into('<7f', row, nr.POINTER_BYTES, e['n1'], e['n2'], 10, ng.BLANK, ng.BLANK,
                         e['diameter_mm'] / 25.4, e['thickness_mm'] / 25.4)
        data.extend(row)
    data.extend(bytes(nr.BEND_BYTES))
    for weight, rigid_type in ((10 * LBM_PER_KG, 1), (ng.BLANK, 2), (ng.BLANK, ng.BLANK)):
        data.extend(struct.pack('<5f', weight, ng.BLANK, rigid_type, 0, 0))
    data.extend(struct.pack('<22f', *ng.UNIT_FACTORS) + ng.UNIT_LABELS)
    data.extend(struct.pack('<i4f', 1, 10, 0, 0, 0))
    return bytes(data)


def rigid_offset():
    return nr.ELEMENT_RECORD_OFFSET + len(model()['elements']) * ng.ELEMENT_BYTES + nr.BEND_BYTES


class NativeRigidTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='caesar-native-rigids-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def write(self, data=None, name='MODEL._A'):
        path = self.root / name
        path.write_bytes(native_bytes() if data is None else data)
        return path

    def test_raw_rigid_weights_types_pointers_and_nodes_are_verified(self):
        result = nr.verify_native_rigids(self.write(), model())
        self.assertTrue(result['verified'], result['failures'])
        self.assertEqual(result['counts']['rigid_elements_actual'], 3)
        self.assertEqual(result['counts']['pointer_and_node_associations_checked'], 3)
        self.assertEqual(result['counts']['native_types'], {'0': 1, '1': 1, '2': 1, '3': 0, '4': 0})
        self.assertFalse(result['all_input_conditions_verified'])
        self.assertFalse(result['native_solver_verified'])
        self.assertFalse(result['engineering_ready'])
        self.assertEqual(result['evidence']['association_mode'], 'IEL_rigid_pointer_and_original_element_nodes')

    def test_blank_type_is_unspecified_normalization_not_explicit_zero(self):
        result = nr.verify_native_rigids(self.write(), model())
        actual = result['native_rigids'][2]
        self.assertEqual(actual['rigid_type'], 0)
        self.assertTrue(actual['type_was_blank'])
        self.assertAlmostEqual(actual['raw_type'], ng.BLANK)
        self.assertEqual(actual['native_semantics'], 'unspecified_not_explicit_zero')
        check = next(c for c in result['checks'] if c.get('element_id') == 4 and c['field'] == 'rigid_type')
        self.assertTrue(check['matches'])
        self.assertTrue(check['native_blank'])

    def test_explicit_types_zero_through_four_roundtrip_without_blank_claim(self):
        for value in range(5):
            with self.subTest(value=value):
                source = model()
                source['elements'][1]['rigid_type'] = value
                data = bytearray(native_bytes())
                struct.pack_into('<f', data, rigid_offset() + 8, value)
                result = nr.verify_native_rigids(self.write(data), source)
                self.assertTrue(result['verified'], result['failures'])
                self.assertFalse(result['native_rigids'][0]['type_was_blank'])

    def test_wrong_type_weight_or_rigid_node_is_detected(self):
        for offset, value, expected_field in ((rigid_offset() + 8, 2, 'rigid_type'),
                                               (rigid_offset(), 50, 'weight_kg'),
                                               (ng.HEADER_BYTES + ng.ELEMENT_BYTES, 15, 'n1')):
            with self.subTest(field=expected_field):
                data = bytearray(native_bytes())
                struct.pack_into('<f', data, offset, value)
                result = nr.verify_native_rigids(self.write(data), model())
                self.assertFalse(result['verified'])
                self.assertTrue(any(c['field'] == expected_field for c in result['failures']))

    def test_source_rigid_order_and_membership_must_match_native_pointer(self):
        source = model()
        source['elements'][1], source['elements'][2] = source['elements'][2], source['elements'][1]
        result = nr.verify_native_rigids(self.write(), source)
        self.assertFalse(result['verified'])
        self.assertTrue(any(c['field'] == 'n1' for c in result['failures']))
        source = model()
        source['elements'][1]['kind'] = 'pipe'
        result = nr.verify_native_rigids(self.write(), source)
        self.assertTrue(any(c['field'] == 'is_rigid_element' for c in result['failures']))

    def test_pointer_selects_actual_auxiliary_row_instead_of_assuming_ordinal(self):
        data = bytearray(native_bytes())
        first = bytes(data[rigid_offset():rigid_offset() + nr.RIGID_BYTES])
        second = bytes(data[rigid_offset() + nr.RIGID_BYTES:rigid_offset() + 2 * nr.RIGID_BYTES])
        data[rigid_offset():rigid_offset() + nr.RIGID_BYTES] = second
        data[rigid_offset() + nr.RIGID_BYTES:rigid_offset() + 2 * nr.RIGID_BYTES] = first
        for index, pointer in ((1, 2), (2, 1)):
            struct.pack_into('<i', data, nr.ELEMENT_RECORD_OFFSET + index * ng.ELEMENT_BYTES + 4, pointer)
        result = nr.verify_native_rigids(self.write(data), model())
        self.assertTrue(result['verified'], result['failures'])
        self.assertEqual(result['native_rigids'][0]['auxiliary_index'], 2)

    def test_zero_weight_semantics_cannot_be_matched_to_tiny_positive_weight_by_tolerance(self):
        source = model()
        source['elements'][2]['weight_kg'] = 1e-9
        result = nr.verify_native_rigids(self.write(), source)
        self.assertFalse(result['verified'])
        check = next(c for c in result['failures'] if c['field'] == 'weight_kg')
        self.assertEqual(check['tolerance'], 0)

    def test_explicit_zero_and_blank_weights_are_distinct_construction_elements(self):
        data = bytearray(native_bytes())
        struct.pack_into('<f', data, rigid_offset() + nr.RIGID_BYTES, 0)
        result = nr.verify_native_rigids(self.write(data), model())
        self.assertTrue(result['verified'], result['failures'])
        explicit, blank = result['native_rigids'][1:]
        self.assertTrue(explicit['weight_was_explicit_zero'])
        self.assertFalse(explicit['weight_was_blank'])
        self.assertEqual(explicit['weight_native_semantics'], 'explicit_zero_weight_construction_element')
        self.assertTrue(blank['weight_was_blank'])
        self.assertFalse(blank['weight_was_explicit_zero'])
        for row in (explicit, blank):
            self.assertTrue(row['construction_element'])
            self.assertFalse(row['automatic_fluid_and_insulation_weight_enabled'])
        self.assertFalse(result['native_rigids'][0]['construction_element'])
        self.assertEqual(result['counts']['construction_elements'], 2)

    def test_c2_and_zip_are_read_in_memory_without_extraction(self):
        memory = io.BytesIO()
        with zipfile.ZipFile(memory, 'w') as archive:
            archive.writestr('folder/MODEL._A', native_bytes())
        for data in (container(native_bytes()), memory.getvalue()):
            with self.subTest():
                result = nr.verify_native_rigids(self.write(data, 'model.C2'), model())
                self.assertTrue(result['verified'], result['failures'])
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ['model.C2'])

    def test_invalid_count_pointer_type_weight_and_nonfinite_block_fail_closed(self):
        changes = [(36, '<i', -1), (40, '<i', 6),
                   (nr.ELEMENT_RECORD_OFFSET + ng.ELEMENT_BYTES + 4, '<i', 4),
                   (rigid_offset(), '<f', -2), (rigid_offset() + 8, '<f', 1.5),
                   (rigid_offset() + 8, '<f', 5), (rigid_offset() + 8, '<f', float('nan')),
                   (rigid_offset() + 4, '<f', float('inf'))]
        for offset, fmt, value in changes:
            with self.subTest(offset=offset, value=value):
                data = bytearray(native_bytes())
                struct.pack_into(fmt, data, offset, value)
                self.assertFalse(nr.verify_native_rigids(self.write(data), model())['verified'])

    def test_unknown_version_units_truncated_auxiliary_and_corrupt_c2_fail(self):
        bad_version = bytearray(native_bytes())
        bad_version[2] ^= 1
        for data in (bad_version, native_bytes().replace(b'ENGLISH', b'METRIC '),
                     native_bytes()[:rigid_offset() + 19]):
            with self.subTest(size=len(data)):
                self.assertFalse(nr.verify_native_rigids(self.write(data), model())['verified'])
        self.assertFalse(nr.verify_native_rigids(self.write(container(native_bytes())[:-2], 'model.C2'), model())['verified'])

    def test_real_local_corrected_exercise8_matches_but_old_all_valves_does_not(self):
        root = ROOT / 'jobs' / 'exercise8' / 'revisions'
        corrected, old = root / 'r0005', root / 'r0003'
        if not (corrected / 'model.C2').is_file() or not (old / 'MODEL.C2').is_file():
            self.skipTest('本机原生练习8样本不随仓库分发。')
        source = json.loads((corrected / 'model.json').read_text(encoding='utf-8'))
        result = nr.verify_native_rigids(corrected / 'model.C2', source)
        self.assertTrue(result['verified'], result['failures'])
        self.assertEqual(result['counts']['native_types'], {'0': 80, '1': 31, '2': 63, '3': 0, '4': 0})
        self.assertEqual(result['counts']['types_stored_blank'], 80)
        self.assertEqual(result['counts']['weights_stored_blank'], 174)
        self.assertFalse(nr.verify_native_rigids(old / 'MODEL.C2', source)['verified'])


if __name__ == '__main__':
    unittest.main()
