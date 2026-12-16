"""IDF身份→中心线→原生卡片及重量来源回归；只使用临时文件，不启动CAESAR。"""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import cii_v2
import conditions
import rich
import upstream
from tests.test_cii_v2 import numeric, sections


def idf_record(code, text):
    """按真实IDF的13字符续行形成记录，测试不能假定ref一定在一行内。"""
    chunks = [text[i:i + 13] for i in range(0, len(text), 13)] or ['']
    return [f'{code if i == 0 else -1:5d} {chunk}' for i, chunk in enumerate(chunks)]


class ComponentPipelineTests(unittest.TestCase):
    source = '/P1/I1'

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='caesar-component-pipeline-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def fixture(self, skey='CVFL', weight=None):
        path = self.root / 'native-transfer.txt'
        database_ref = '123456789/12345'
        lines = idf_record(-6, 'P1')
        component_line = len(lines) + 1
        lines.append(f'{90:5d} 0 0 0 100 0 0 64 1,      ,       0 ,{skey:<4},      0     1')
        reference_line = len(lines) + 1
        lines += idf_record(-39, database_ref)
        reference_end = len(lines)
        stock_line = len(lines) + 1
        lines += idf_record(-20, 'CV01' if skey == 'CVFL' else 'OP3')
        description = 'CONTROL VALVE #300' if skey == 'CVFL' else 'ORIFICE PLATE 3MM THK'
        description_line = len(lines) + 1
        lines += idf_record(-21, description)
        path.write_bytes(b'\xef\xbb\xbf' + ('\n'.join(lines) + '\n').encode('ascii'))
        identity = {'schema': 'e3d-native-identity/1', 'source_pipe': '/P1',
                    'source_ref': '=' + database_ref, 'matched_ref': '=' + database_ref, 'source_type': 'INST',
                    'raw': {'component_code': 90, 'skey': skey, 'stockcode': 'CV01' if skey == 'CVFL' else 'OP3',
                            'description': description, 'database_ref': database_ref},
                    'display_kind': 'valve' if skey == 'CVFL' else 'instrument',
                    'subtype': 'control_valve' if skey == 'CVFL' else 'orifice_plate',
                    'classification_basis': 'native_skey_with_source_type_guard',
                    'evidence': {'idf_path': str(path), 'idf_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                                 'pipe_line': 1, 'pipe_end_line': 1,
                                 'component_line': component_line, 'component_end_line': component_line,
                                 'reference_line': reference_line, 'reference_end_line': reference_end,
                                 'stockcode_line': stock_line, 'stockcode_end_line': stock_line,
                                 'description_line': description_line, 'description_end_line': len(lines)}}
        part = {'name': self.source, 'ref': '=' + database_ref, 'type': 'INST',
                'spref': '/A3B/' + identity['raw']['stockcode'],
                'arrive_mm': [100, 0, 0], 'position_mm': [150, 0, 0], 'leave_mm': [200, 0, 0],
                'abore': '80mm', 'lbore': '80mm', 'atwall': '5mm', 'ltwall': '5mm',
                'side_ports': {}, 'native_identity': identity}
        if weight is not None:
            part['weight_kg'] = weight
        branch = {'name': '/P1/B1', 'start_mm': [0, 0, 0], 'end_mm': [400, 0, 0],
                  'hbore': '80mm', 'tbore': '80mm', 'href': 'Nulref', 'tref': 'Nulref', 'components': [part]}
        payload = {'schema': 'e3d-stress-bundle/1', 'name': '身份及重量测试', 'units': 'mm',
                   'axis_order': ['E', 'N', 'U'],
                   'models': [{'pipe': '/P1', 'pipe_attributes': {}, 'branches': [branch]}], 'model_conditions': {}}
        return payload, part, path

    def build(self, payload):
        path = self.root / 'bundle.json'
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        return upstream.build_stress_geometry(path)

    def rigid(self, model):
        return next(e for e in model['elements'] if e['source'] == self.source and e['kind'] == 'rigid')

    def weight_missing(self, model):
        return [m for m in model['missing_fields'] if m.get('source') == self.source
                and m.get('field') in ('weight_kg', 'unconfirmed_zero_weight', 'closure_weight_kg')]

    def write_cii(self, model):
        cards = conditions.resolve_conditions({}, installer_config=str(self.root / 'not-installed.json'))['cards']
        return sections(cii_v2.write_cii(model, {'/P1': cards}, []))

    def test_verified_wrapped_idf_identity_and_original_metadata_survive_into_element(self):
        payload, part, path = self.fixture()
        before = deepcopy(payload)
        original_idf = path.read_bytes()
        model = self.build(payload)
        e = self.rigid(model)
        self.assertTrue(e['native_identity_verified'])
        self.assertEqual(e['native_identity'], part['native_identity'])
        self.assertEqual(e['component_ref'], part['ref'])
        self.assertEqual(e['component_spec'], part['spref'])
        self.assertEqual((e['pipe'], e['branch'], e['source_type']), ('/P1', '/P1/B1', 'INST'))
        self.assertGreater(e['native_identity']['evidence']['reference_end_line'],
                           e['native_identity']['evidence']['reference_line'])
        self.assertEqual(payload, before)
        e['native_identity']['raw']['description'] = 'changed copy'
        self.assertEqual(payload, before)
        self.assertEqual(path.read_bytes(), original_idf)

    def test_verified_cvfl_instrument_uses_valve_graphic_but_orifice_keeps_generic_type(self):
        for skey, expected_type, descriptor in [('CVFL', 1, 'CONTROL_VALVE'), ('OP', 0, 'ORIFICE_PLATE')]:
            with self.subTest(skey=skey):
                payload, _, _ = self.fixture(skey)
                model = self.build(payload)
                e = self.rigid(model)
                self.assertEqual(e['source_type'], 'INST')
                self.assertEqual(cii_v2._rigid_type(e)[0], expected_type)
                self.assertEqual(numeric(self.write_cii(model)['RIGID'])[1], expected_type)
                self.assertEqual(cii_v2.element_name(e), descriptor + ' | ' + self.source)

    def test_explicit_type_zero_overrides_verified_control_valve_without_changing_identity_or_geometry(self):
        payload, _, _ = self.fixture()
        model = self.build(payload)
        before = deepcopy(model)
        rich._apply_component_overrides(model, {self.source: {'rigid_type': 0}})
        e = self.rigid(model)
        self.assertEqual(cii_v2._rigid_type(e), (0, 'explicit_override'))
        self.assertEqual(numeric(self.write_cii(model)['RIGID'])[1], 0)
        self.assertEqual(e['native_identity'], self.rigid(before)['native_identity'])
        self.assertEqual(model['nodes'], before['nodes'])
        for key in ('n1', 'n2', 'dx', 'dy', 'dz', 'diameter_mm', 'thickness_mm', 'source_type'):
            self.assertEqual(e[key], self.rigid(before)[key])

    def test_changed_sha_ref_pipe_or_source_type_is_rejected(self):
        mutations = [('digest', lambda p, c: c['native_identity']['evidence'].update(idf_sha256='0' * 64)),
                     ('part_ref', lambda p, c: c.update(ref='=123456789/12346')),
                     ('source_ref', lambda p, c: c['native_identity'].update(source_ref='=1/2')),
                     ('matched_ref', lambda p, c: c['native_identity'].update(matched_ref='=1/2')),
                     ('pipe', lambda p, c: c['native_identity'].update(source_pipe='/OTHER')),
                     ('model_pipe', lambda p, c: p['models'][0].update(pipe='/OTHER')),
                     ('type', lambda p, c: c['native_identity'].update(source_type='VALV'))]
        for label, mutate in mutations:
            with self.subTest(label=label):
                payload, part, _ = self.fixture()
                mutate(payload, part)
                with self.assertRaises(ValueError):
                    self.build(payload)
        payload, _, path = self.fixture()
        path.write_bytes(path.read_bytes() + b'\n')
        with self.assertRaisesRegex(ValueError, '指纹'):
            self.build(payload)

    def test_reference_prefix_and_tampered_skey_cannot_reuse_valid_file_fingerprint(self):
        payload, part, _ = self.fixture()
        prefix = '=123456789/1234'
        part['ref'] = prefix
        part['native_identity'].update(source_ref=prefix, matched_ref=prefix)
        with self.assertRaisesRegex(ValueError, 'ref'):
            self.build(payload)
        payload, part, _ = self.fixture('OP')
        part['native_identity']['raw']['skey'] = 'CVFL'
        part['native_identity'].update(display_kind='valve', subtype='control_valve')
        with self.assertRaisesRegex(ValueError, 'SKEY'):
            self.build(payload)

    def test_raw_description_stockcode_and_database_ref_must_match_original_records(self):
        # 文件SHA、管号、ref及SKEY均正确，也不能篡改返回字段后继续声称已验证。
        for field, changed in (('description', 'CONTROL VALVE #150'), ('stockcode', 'OTHER-CATALOG-ITEM'),
                               ('database_ref', '123456789/12346')):
            with self.subTest(field=field):
                payload, part, _ = self.fixture()
                part['native_identity']['raw'][field] = changed
                with self.assertRaises(ValueError):
                    self.build(payload)

    def test_changed_original_pipe_stockcode_or_description_is_rejected_even_with_updated_sha(self):
        replacements = [('pipe', b'   -6 P1', b'   -6 P2'),
                        ('stockcode', b'CV01', b'CV02'),
                        ('description', b'#300', b'#150')]
        for field, old, new in replacements:
            with self.subTest(field=field):
                payload, part, path = self.fixture()
                data = path.read_bytes()
                self.assertIn(old, data)
                changed = data.replace(old, new, 1)
                path.write_bytes(changed)
                part['native_identity']['evidence']['idf_sha256'] = hashlib.sha256(changed).hexdigest()
                with self.assertRaises(ValueError):
                    self.build(payload)

    def test_original_record_line_ranges_and_continuation_codes_are_verified(self):
        for field in ('pipe', 'stockcode', 'description'):
            with self.subTest(field=field):
                payload, part, _ = self.fixture()
                evidence = part['native_identity']['evidence']
                self.assertIn(field + '_line', evidence)
                self.assertIn(field + '_end_line', evidence)
                evidence[field + '_line'] = evidence['reference_line']
                evidence[field + '_end_line'] = evidence['reference_end_line']
                with self.assertRaises(ValueError):
                    self.build(payload)

    def test_verified_raw_skey_controls_descriptor_even_if_external_subtype_is_changed(self):
        for skey, expected in [('CVFL', 'CONTROL_VALVE'), ('OP', 'ORIFICE_PLATE')]:
            with self.subTest(skey=skey):
                payload, part, _ = self.fixture(skey)
                part['native_identity']['subtype'] = 'spec_blind'
                e = self.rigid(self.build(payload))
                self.assertEqual(cii_v2.element_name(e), expected + ' | ' + self.source)

    def test_physical_zero_keeps_pending_weight_and_positive_provided_weight_clears_it(self):
        payload, _, _ = self.fixture(weight=0)
        model = self.build(payload)
        self.assertTrue(self.weight_missing(model))
        rich._apply_component_overrides(model, {self.source: {'weight_kg': 0}})
        e = self.rigid(model)
        self.assertEqual(e['weight_state'], 'missing')
        self.assertTrue(e['weight_assumed'])
        self.assertTrue(e['construction_element'])
        self.assertTrue(self.weight_missing(model))
        geometry = deepcopy(model['nodes'])
        rich._apply_component_overrides(model, {self.source: {'weight_kg': 12.5}})
        e = self.rigid(model)
        self.assertEqual(e['weight_state'], 'provided')
        self.assertFalse(e['weight_assumed'])
        self.assertFalse(e['construction_element'])
        self.assertFalse(self.weight_missing(model))
        self.assertEqual(model['nodes'], geometry)

    def test_unconfirmed_catalog_weight_retains_pending_status_and_reference(self):
        payload, _, _ = self.fixture()
        model = self.build(payload)
        reference = {'record_id': 'cadworx:' + 'a' * 64, 'source_file': 'synthetic.300',
                     'source_sha256': 'b' * 64, 'source_line': 9, 'unconfirmed_trial': True}
        rich._apply_component_overrides(model, {self.source: {'weight_kg': 74.84,
                                                             'weight_assumed': True, 'weight_reference': reference}})
        e = self.rigid(model)
        self.assertEqual(e['weight_state'], 'assumed')
        self.assertTrue(e['weight_assumed'])
        self.assertEqual(e['weight_reference'], reference)
        self.assertEqual(self.weight_missing(model)[0]['reference'], reference)
        self.assertTrue(self.weight_missing(model)[0]['missing'])
        self.assertFalse(e['construction_element'])

    def test_explicit_construction_zero_does_not_inherit_physical_missing_weight(self):
        for fields in ({'component_role': 'construction'}, {'component_role': 'construction', 'weight_kg': 0}):
            with self.subTest(fields=fields):
                payload, _, _ = self.fixture(weight=0)
                model = self.build(payload)
                rich._apply_component_overrides(model, {self.source: fields})
                e = self.rigid(model)
                self.assertEqual(e['weight_state'], 'intentional_zero')
                self.assertFalse(e['weight_assumed'])
                self.assertTrue(e['construction_element'])
                self.assertFalse(self.weight_missing(model))

    def test_manual_weight_edit_clears_old_catalog_reference_and_assumption(self):
        payload, _, _ = self.fixture()
        model = self.build(payload)
        rich._apply_component_overrides(model, {self.source: {'weight_kg': 74.84, 'weight_assumed': True,
                                                             'weight_reference': {'record_id': 'old-catalog'}}})
        rich._apply_component_overrides(model, {self.source: {'weight_kg': 80}})
        e = self.rigid(model)
        self.assertNotIn('weight_reference', e)
        self.assertFalse(e['weight_assumed'])
        self.assertEqual(e['weight_state'], 'provided')
        self.assertFalse(self.weight_missing(model))

    def test_update_merging_removes_old_catalog_fields_before_next_preparation(self):
        prior = self.root / 'prior_fixture'
        prior.mkdir()
        original = {'schema': 'caesar-network/2', 'name': 'test', 'overrides': {}, 'restraints': [],
                    'component_overrides': {self.source: {'weight_kg': 74.84, 'weight_assumed': True,
                                                        'weight_reference': {'record_id': 'old-catalog'}, 'rigid_type': 1}}}
        (prior / 'cards.json').write_text(json.dumps(original), encoding='utf-8')
        with (patch.object(rich.adapter, 'job_path', return_value=prior),
              patch.object(rich.job_store, 'identify_task', return_value=None),
              patch.object(rich, 'prepare_network', return_value={'job': str(self.root / 'next_fixture')}) as prepare,
              patch.object(rich, 'dump')):
            rich.update_network('unused', component_overrides={self.source: {'weight_kg': 80}})
        self.assertEqual(prepare.call_args.kwargs['component_overrides'][self.source], {'weight_kg': 80, 'rigid_type': 1})
        self.assertFalse((self.root / 'next_fixture').exists())


if __name__ == '__main__':
    unittest.main()
