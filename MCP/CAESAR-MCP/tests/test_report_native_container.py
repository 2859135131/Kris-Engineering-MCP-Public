"""未展开C2的报告回读与指纹绑定；不启动软件。"""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from report_data import _Context, _module1, _native_inputs
from report_rules import input_fingerprint


class NativeContainerReportTests(unittest.TestCase):
    def test_native_quantization_tolerances_remain_field_specific(self):
        # 独立给出量化误差与真实差异；长度/质量容差不能扩散到温压条件。
        for delta, expected_status in ((.02, 'native_match'), (.04, 'native_mismatch')):
            with self.subTest(coordinate_delta=delta), tempfile.TemporaryDirectory() as directory:
                document = {'elements': [{'id': 1, 'weight_kg': 1000.,
                                         'conditions': {'pressure_mpa': 1.}}],
                            'nodes': [{'id': 10, 'xyz_mm': [0., 0., 0.]}]}
                native = {'elements': {'1': {'weight_kg': (1000.0005, {}),
                                             'conditions.pressure_mpa': (1.01, {})}},
                          'nodes': {'10': ([delta, 0., 0.], {})}}
                result = _module1(_Context(Path(directory)), {}, document,
                                  {'verified': True}, native, {'screenshots': []})
                rows = {row['field']: row for row in result['rows']}
                self.assertEqual(rows['xyz_mm[1]']['status'], expected_status)
                self.assertEqual(rows['weight_kg']['status'], 'native_match')
                self.assertEqual(rows['conditions.pressure_mpa']['status'], 'native_mismatch')

    def test_reads_existing_c2_when_no_unpacked_a_without_promoting_other_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            job=Path(directory);(job/'model.C2').write_bytes(b'native-container-fixture')
            geometry={'evidence':{},'diagnostics':[],
                'elements':[{'id':1,'n1':10,'n2':20,'dx':120,'dy':0,'dz':0,'diameter_mm':45,'thickness_mm':3}],
                'nodes':[{'id':10,'xyz_mm':[0,0,0]},{'id':20,'xyz_mm':[120,0,0]}]}
            with patch('native_geometry.read_geometry',return_value=geometry) as read_geometry, \
                 patch('native_rigids.read_rigids',return_value={'rigids':[]}):
                result=_native_inputs(_Context(job),{}, {}, {})
            read_geometry.assert_called_once_with(job/'model.C2')
            self.assertEqual(result['elements']['1']['diameter_mm'][0],45)
            self.assertNotIn('conditions.temperature_c',result['elements']['1'])
            self.assertEqual(result['nodes']['20'][0],[120,0,0])
            self.assertIn('model.C2',input_fingerprint(job))
            previous=input_fingerprint(job)
            (job/'model.C2').write_bytes(b'changed-container')
            self.assertNotEqual(previous,input_fingerprint(job))
