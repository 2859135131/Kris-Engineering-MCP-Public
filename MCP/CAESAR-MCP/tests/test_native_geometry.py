"""原生几何只读核验回归；二进制为自行构造，不复制厂商原生模型。"""

from copy import deepcopy
from datetime import datetime
import io
import json
import os
from pathlib import Path
import re
import struct
import sys
import tempfile
import time
import unittest
import zipfile
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import native_geometry as ng


def model():
    return {'units': 'mm', 'sha256': 'a' * 64,
            'nodes': [{'id': 10, 'xyz_mm': [30480, 60960, -30480]},
                      {'id': 20, 'xyz_mm': [33020, 60960, -30480]},
                      {'id': 30, 'xyz_mm': [33020, 63500, -30480]},
                      {'id': 50, 'xyz_mm': [38100, 60960, -30480]},
                      {'id': 60, 'xyz_mm': [38100, 63500, -30480]}],
            'elements': [{'id': 1, 'n1': 10, 'n2': 20, 'dx': 2540, 'dy': 0, 'dz': 0, 'diameter_mm': 88.9, 'thickness_mm': 4},
                         {'id': 2, 'n1': 20, 'n2': 30, 'dx': 0, 'dy': 2540, 'dz': 0, 'diameter_mm': 88.9, 'thickness_mm': 4},
                         {'id': 3, 'n1': 50, 'n2': 60, 'dx': 0, 'dy': 2540, 'dz': 0, 'diameter_mm': 88.9, 'thickness_mm': 4}]}


def native_bytes(source=None, origin_scale=1, with_origins=True):
    source = model() if source is None else source
    header = bytearray(ng.HEADER_BYTES)
    header[:32] = ng.SIGNATURE
    struct.pack_into('<i', header, 32, len(source['elements']))
    body = bytearray(header)
    for index, e in enumerate(source['elements']):
        row = bytearray(ng.ELEMENT_BYTES)
        values = [e['n1'], e['n2'], *(e[k] / 25.4 if e[k] else ng.BLANK for k in ('dx', 'dy', 'dz')),
                  e['diameter_mm'] / 25.4 if index == 0 else ng.BLANK,
                  e['thickness_mm'] / 25.4 if index == 0 else ng.BLANK]
        struct.pack_into('<7f', row, 0, *values)
        body.extend(row)
    body.extend(struct.pack('<22f', *ng.UNIT_FACTORS) + ng.UNIT_LABELS)
    if with_origins:
        roots = [source['nodes'][0], source['nodes'][3]]
        body.extend(struct.pack('<i', len(roots)))
        for n in roots:
            body.extend(struct.pack('<4f', n['id'], *(v / 25.4 * origin_scale for v in n['xyz_mm'])))
    return bytes(body)


def container(data, name=b'model._A'):
    metadata = struct.pack('<I', 264) + name.ljust(260, b'\0')
    compressed = zlib.compress(metadata + data)
    return struct.pack('<2I3Q', len(data), len(compressed), 0, 0, 0) + compressed


class NativeGeometryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='caesar-native-geometry-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def write(self, data, name='MODEL._A'):
        path = self.root / name
        path.write_bytes(data)
        return path

    def test_raw_geometry_reconstructs_all_world_nodes_and_bounds(self):
        result = ng.verify_native_geometry(self.write(native_bytes()), model())
        self.assertTrue(result['verified'], result['failures'])
        self.assertEqual(result['counts']['checked_elements'], 3)
        self.assertEqual(result['counts']['checked_roots'], 2)
        self.assertEqual(result['counts']['checked_world_nodes'], 5)
        self.assertLess(result['counts']['max_world_coordinate_error_mm'], .001)
        self.assertFalse(result['engineering_ready'])
        self.assertFalse(result['all_input_conditions_verified'])

    def test_twelve_fold_origin_error_is_detected_while_elements_match(self):
        result = ng.verify_native_geometry(self.write(native_bytes(origin_scale=12)), model())
        self.assertFalse(result['verified'])
        self.assertTrue(all(r['matches'] for r in result['checks'] if r['scope'] == 'element'))
        self.assertTrue(any(r['scope'] == 'origin' for r in result['failures']))
        self.assertGreater(result['counts']['max_world_coordinate_error_mm'], 600000)

    def test_native_2019_c2_first_member_roundtrip(self):
        a = native_bytes()
        result = ng.verify_native_geometry(self.write(container(a), 'model.C2'), model())
        self.assertTrue(result['verified'], result['failures'])
        self.assertEqual(result['evidence']['container'], 'C2_2019_zlib_first_A')

    def test_zip_reads_unique_native_member_without_extracting(self):
        memory = io.BytesIO()
        with zipfile.ZipFile(memory, 'w') as archive:
            archive.writestr('folder/MODEL._A', native_bytes())
        result = ng.verify_native_geometry(self.write(memory.getvalue(), 'model.C2'), model())
        self.assertTrue(result['verified'])
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ['model.C2'])

    def test_zip_with_multiple_native_members_is_rejected(self):
        memory = io.BytesIO()
        with zipfile.ZipFile(memory, 'w') as archive:
            archive.writestr('A._A', native_bytes()); archive.writestr('B._A', native_bytes())
        self.assertFalse(ng.verify_native_geometry(self.write(memory.getvalue(), 'model.C2'), model())['verified'])

    def test_unknown_version_signature_and_truncated_record_fail_closed(self):
        data = bytearray(native_bytes()); data[2] ^= 1
        for bad in (bytes(data), ng.SIGNATURE, native_bytes()[:ng.HEADER_BYTES + ng.ELEMENT_BYTES - 1]):
            with self.subTest(size=len(bad)):
                result = ng.verify_native_geometry(self.write(bad), model())
                self.assertFalse(result['verified'])
                self.assertTrue(result['failures'])

    def test_invalid_numelt_and_fractional_native_node_fail(self):
        for offset, fmt, value in ((32, '<i', 0), (32, '<i', 32001), (ng.HEADER_BYTES, '<f', 10.5)):
            data = bytearray(native_bytes()); struct.pack_into(fmt, data, offset, value)
            self.assertFalse(ng.verify_native_geometry(self.write(data), model())['verified'])

    def test_nonfinite_element_or_origin_is_rejected(self):
        for offset in (ng.HEADER_BYTES + 8, len(native_bytes()) - 12):
            data = bytearray(native_bytes()); struct.pack_into('<f', data, offset, float('nan'))
            self.assertFalse(ng.verify_native_geometry(self.write(data), model())['verified'])

    def test_missing_global_origins_cannot_be_assumed_zero(self):
        result = ng.verify_native_geometry(self.write(native_bytes(with_origins=False)), model())
        self.assertFalse(result['verified'])
        self.assertEqual(result['native_nodes'], [])
        self.assertTrue(any(r['field'] == 'one_origin_per_component' for r in result['failures']))

    def test_duplicate_or_missing_component_origin_is_rejected(self):
        data = bytearray(native_bytes()); struct.pack_into('<f', data, len(data) - 16, 10)
        result = ng.verify_native_geometry(self.write(data), model())
        self.assertFalse(result['verified'])

    def test_changed_local_increment_or_section_fails(self):
        for offset, value in ((ng.HEADER_BYTES + 8, 101), (ng.HEADER_BYTES + 20, 4)):
            data = bytearray(native_bytes()); struct.pack_into('<f', data, offset, value)
            result = ng.verify_native_geometry(self.write(data), model())
            self.assertFalse(result['verified'])
            self.assertTrue(any(r['scope'] == 'element' for r in result['failures']))

    def test_bad_unit_factor_or_label_fails(self):
        unit_offset = ng.HEADER_BYTES + len(model()['elements']) * ng.ELEMENT_BYTES
        data = bytearray(native_bytes()); struct.pack_into('<f', data, unit_offset, 25.4)
        for bad in (data, native_bytes().replace(b'ENGLISH', b'METRIC ')):
            self.assertFalse(ng.verify_native_geometry(self.write(bad), model())['verified'])

    def test_missing_first_section_inheritance_fails(self):
        data = bytearray(native_bytes()); struct.pack_into('<f', data, ng.HEADER_BYTES + 20, ng.BLANK)
        self.assertFalse(ng.verify_native_geometry(self.write(data), model())['verified'])

    def test_corrupt_c2_size_member_name_or_zlib_is_rejected(self):
        raw = container(native_bytes())
        bad_size = bytearray(raw); struct.pack_into('<I', bad_size, 0, 200)
        for bad in (raw[:-2], bad_size, container(native_bytes(), b'model.XML'), raw[:32] + b'x' * (len(raw) - 32)):
            self.assertFalse(ng.verify_native_geometry(self.write(bad, 'model.C2'), model())['verified'])

    def one_component(self):
        source = deepcopy(model())
        source['elements'] = source['elements'][:2]
        source['nodes'] = source['nodes'][:3]
        start = source['nodes'][0]['xyz_mm'][:]
        for node in source['nodes']:
            node['xyz_mm'] = [value - origin for value, origin in zip(node['xyz_mm'], start)]
        return source

    def origin_echo(self, source, stamp, *, xyz=(0., 0., 0.), inherit=True):
        date = datetime.fromtimestamp(stamp / 1e9)
        rows = [f'* Date: {date:%m/%d/%Y} Time: {date:%H:%M}', 'VERS      11.00000']
        for tag, values in (('UNIT', [1.] * 7 + [144.]),
                            ('UN01', [1., 1., 1., .08333, 1., 1., 1., 1.]),
                            ('UN02', [.08333, .08333, 1., 1., 1., 0.])):
            rows.append(f'{tag:<8}' + ''.join(f'{value:10.5f}' for value in values))
        rows.append('UN06     in.       F                   ENGLISH        ')

        def card(tag, values):
            return f'{tag:<9}' + ''.join(' ' * 10 if value is None else f'{value:10.4f}' for value in values)

        for index, element in enumerate(source['elements']):
            values = [element['n1'], element['n2'], *(element[k] / 25.4 if element[k] else None for k in ('dx', 'dy', 'dz')),
                      element['diameter_mm'] / 25.4, element['thickness_mm'] / 25.4, None]
            if inherit and index:
                values[5:7] = [None, None]
            rows.append(card('ELMT', values))
            rows.extend(card(f'EL{i:02d}', [None] * 8) for i in range(1, 8))
        rows.extend([card('COOR', [1.] + [None] * 7), card('CO01', [10., *xyz] + [None] * 4)])
        return '\n'.join(rows) + '\n'

    def paired_origin(self, *, xyz=(0., 0., 0.), transform=lambda text: text):
        source = self.one_component()
        path = self.write(native_bytes(source, with_origins=False) + b'opaque-material-extension')
        echo = path.with_suffix('.NTXT')
        stamp = time.time_ns() // 100 * 100
        echo.write_text(transform(self.origin_echo(source, stamp, xyz=xyz)), encoding='ascii')
        for current in (path, echo):
            os.utime(current, ns=(stamp, stamp))
        return source, path, echo

    def test_same_generation_explicit_zero_ntxt_witness_after_native_extension(self):
        source, path, echo = self.paired_origin()
        snapshots = [(p.read_bytes(), p.stat().st_mtime_ns) for p in (path, echo)]
        result = ng.verify_native_geometry(path, source)
        self.assertTrue(result['verified'], result['failures'])
        self.assertEqual(result['counts']['checked_world_nodes'], 3)
        self.assertEqual(result['evidence']['origin_source'], 'same_generation_NTXT_explicit_zero')
        self.assertIsNone(result['evidence']['origin_block_offset'])
        proof = result['evidence']['origin_witness']
        self.assertEqual(proof['matched_local_geometry_fields'], 14)
        self.assertEqual(proof['coordinate_unit'], 'unit_invariant_explicit_zero')
        self.assertFalse(proof['binary_origin_layout_verified'])
        self.assertEqual(len(proof['sha256']), 64)
        self.assertFalse(result['native_solver_verified'])
        self.assertFalse(result['all_input_conditions_verified'])
        self.assertTrue(any('非EOF' in field for field in result['unverified_fields']))
        self.assertEqual(snapshots, [(p.read_bytes(), p.stat().st_mtime_ns) for p in (path, echo)])

    def test_ntxt_nonzero_origin_is_not_converted_using_guessed_units(self):
        source, path, echo = self.paired_origin(xyz=(1., 0., 0.))
        result = ng.verify_native_geometry(path, source)
        self.assertFalse(result['verified'])
        self.assertEqual(result['native_nodes'], [])
        self.assertIn('单位仍待核实', result['evidence']['origin_witness']['reason'])

    def test_ntxt_zero_origin_is_independent_of_requested_source_origin(self):
        source, path, echo = self.paired_origin()
        for node in source['nodes']:
            node['xyz_mm'][0] += 1000.
        result = ng.verify_native_geometry(path, source)
        self.assertFalse(result['verified'])
        self.assertEqual(result['native_nodes'][0]['xyz_mm'], [0., 0., 0.])
        self.assertTrue(any(row['scope'] == 'origin' for row in result['failures']))
        self.assertTrue(all(row['matches'] for row in result['checks'] if row['scope'] == 'element'))

    def test_paired_ntxt_cannot_supply_origins_for_a_c2_container(self):
        source, path, echo = self.paired_origin()
        packed = self.write(container(path.read_bytes()), 'MODEL.C2')
        stamp = echo.stat().st_mtime_ns
        os.utime(packed, ns=(stamp, stamp))
        result = ng.verify_native_geometry(packed, source)
        self.assertFalse(result['verified'])
        self.assertEqual(result['native_nodes'], [])
        self.assertIn('只有展开_A', result['evidence']['origin_witness']['reason'])

    def test_old_ntxt_does_not_supply_origins_for_current_a(self):
        source, path, echo = self.paired_origin()
        stale = echo.stat().st_mtime_ns - 60_000_000_000
        os.utime(echo, ns=(stale, stale))
        result = ng.verify_native_geometry(path, source)
        self.assertFalse(result['verified'])
        self.assertEqual(result['native_nodes'], [])
        self.assertIn('旧回显', result['evidence']['origin_witness']['reason'])

    def test_wrong_header_time_even_with_equal_filesystem_times_is_rejected(self):
        source, path, echo = self.paired_origin(transform=lambda text: re.sub(
            r'Date: \d{2}/\d{2}/\d{4}', 'Date: 01/01/2001', text))
        result = ng.verify_native_geometry(path, source)
        self.assertFalse(result['verified'])
        self.assertIn('页头生成时间', result['evidence']['origin_witness']['reason'])

    def test_ntxt_missing_zero_coordinate_is_not_treated_as_explicit_zero(self):
        def omit_x(text):
            return '\n'.join(line[:19] + ' ' * 10 + line[29:] if line.startswith('CO01') else line
                             for line in text.splitlines()) + '\n'
        source, path, echo = self.paired_origin(transform=omit_x)
        result = ng.verify_native_geometry(path, source)
        self.assertFalse(result['verified'])
        self.assertEqual(result['native_nodes'], [])

    def test_ntxt_geometry_count_node_section_or_delta_must_bind_current_a(self):
        transforms = {
            'delta': lambda text: text.replace('  100.0000', '  101.0000', 1),
            'node': lambda text: text.replace('   20.0000', '   21.0000', 1),
            'section': lambda text: text.replace('    3.5000', '    4.5000', 1),
            'count': lambda text: text.replace('ELMT', 'XXXX', 1),
            'truncated': lambda text: text.replace('EL07', 'XXXX', 1),
        }
        for name, transform in transforms.items():
            with self.subTest(name=name):
                source, path, echo = self.paired_origin(transform=transform)
                result = ng.verify_native_geometry(path, source)
                self.assertFalse(result['verified'])
                self.assertEqual(result['native_nodes'], [])
                self.assertTrue(all(row['matches'] for row in result['checks'] if row['scope'] == 'element'))

    def test_ntxt_unknown_units_version_or_additional_coordinate_fields_stay_unverified(self):
        transforms = {
            'version': lambda text: text.replace('11.00000', '12.00000', 1),
            'unit': lambda text: text.replace('UN06     in.', 'UN06     mm.', 1),
            'factor': lambda text: text.replace('   0.08333', '   0.10000', 1),
            'extra': lambda text: '\n'.join(line[:49] + '    5.0000' + line[59:] if line.startswith('CO01') else line
                                           for line in text.splitlines()) + '\n',
            'no_origins': lambda text: '\n'.join(line for line in text.splitlines() if not line.startswith(('COOR', 'CO01'))) + '\n',
            'count': lambda text: text.replace('COOR         1.0000', 'COOR         2.0000'),
            'nonfinite': lambda text: '\n'.join(line[:19] + '       nan' + line[29:] if line.startswith('CO01') else line
                                               for line in text.splitlines()) + '\n',
        }
        for name, transform in transforms.items():
            with self.subTest(name=name):
                source, path, echo = self.paired_origin(transform=transform)
                result = ng.verify_native_geometry(path, source)
                self.assertFalse(result['verified'])
                self.assertEqual(result['native_nodes'], [])

    def test_real_local_exercise8_twelve_fold_bug_is_detected(self):
        job = ROOT / 'jobs' / 'exercise8-scale-regression'
        native = job / 'MODEL._A'
        if not native.exists():
            native = job / 'model.C2'
        if not native.exists() or not (job / 'model.json').exists():
            self.skipTest('本机原生bug回归样本不随仓库分发。')
        source = json.loads((job / 'model.json').read_text(encoding='utf-8'))
        result = ng.verify_native_geometry(native, source)
        self.assertFalse(result['verified'])
        self.assertEqual(result['counts']['checked_elements'], 329)
        self.assertEqual(result['counts']['checked_roots'], 6)
        self.assertEqual(result['counts']['checked_world_nodes'], 330)
        self.assertTrue(all(r['matches'] for r in result['checks'] if r['scope'] == 'element'))
        self.assertGreater(result['counts']['max_world_coordinate_error_mm'], 3000000)


if __name__ == '__main__':
    unittest.main()
