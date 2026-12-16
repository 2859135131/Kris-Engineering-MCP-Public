"""核验失败必须阻止原生后续分析；不运行真实程序。"""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import adapter
import native_backend
import reporting
import server


class NativeGeometryIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='caesar-native-geometry-gate-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.job = self.root/'jobs'/'trial'
        self.job.mkdir(parents=True)
        self.payload = {'schema':'caesar-network/2','source_model':{},'native_import_verified':False}
        (self.job/'cards.json').write_text(json.dumps(self.payload),encoding='utf-8')
        (self.job/'model.cii').write_text('test-only',encoding='ascii')
        self.root_patch = patch.object(adapter,'ROOT',self.root)
        self.root_patch.start()
        self.addCleanup(self.root_patch.stop)

    def test_missing_native_file_stays_unverified(self):
        result=adapter.check_native_geometry(str(self.job))
        self.assertFalse(result['verified'])
        self.assertEqual(result['status'],'native_geometry_unavailable')
        self.assertTrue((self.job/'native-geometry.json').is_file())

    def test_converter_exit_zero_does_not_override_native_geometry_mismatch(self):
        process=Mock(pid=123)
        process.poll.return_value=0
        def launch(*args,**kwargs):
            (self.job/'model.C2').write_bytes(b'test-only'*6)
            return process
        mismatch={'verified':False,'status':'native_geometry_mismatch','checks':[],
                  'failures':[{'field':'global.X','matches':False}]}
        with patch.object(adapter.subprocess,'Popen',side_effect=launch), \
             patch.object(adapter,'check_native_geometry',return_value=mismatch), \
             patch.object(reporting,'write_report',return_value='test-report.html'):
            result=adapter.launch_neutral(str(self.job))
        self.assertTrue(result['converter_accepted'])
        self.assertEqual(result['status'],'native_geometry_mismatch')
        self.assertFalse(result['native_geometry_verified'])
        saved=json.loads((self.job/'cards.json').read_text(encoding='utf-8'))
        self.assertFalse(saved['native_import_verified'])

    def test_mcp_analysis_cannot_bypass_geometry_gate(self):
        with patch.object(adapter,'check_native_geometry',return_value={'verified':False,'checks':[],'failures':[]}), \
             patch.object(native_backend,'start_analysis') as launch, \
             patch.object(reporting,'write_report',return_value='test-report.html'):
            result=server.caesar_run_analysis(str(self.job))
        self.assertEqual(result['status'],'native_geometry_not_verified')
        launch.assert_not_called()

    def test_mcp_analysis_cannot_bypass_rigid_card_gate(self):
        with patch.object(adapter,'check_native_geometry',return_value={'verified':True}), \
             patch.object(adapter,'check_native_rigids',return_value={'verified':False,'checks':[],'failures':[]}), \
             patch.object(native_backend,'start_analysis') as launch, \
             patch.object(reporting,'write_report',return_value='test-report.html'):
            result=server.caesar_run_analysis(str(self.job))
        self.assertEqual(result['status'],'native_rigids_not_verified')
        launch.assert_not_called()

    def test_cached_success_is_rechecked_and_cannot_hide_coordinate_bug(self):
        (self.job/'native-import.json').write_text(json.dumps({'status':'native_model_created','exit_code':0}),encoding='utf-8')
        mismatch={'verified':False,'status':'native_geometry_mismatch','checks':[], 'failures':[]}
        with patch.object(adapter,'check_native_geometry',return_value=mismatch), \
             patch.object(adapter.subprocess,'Popen') as launch, \
             patch.object(reporting,'write_report',return_value='test-report.html'):
            result=adapter.launch_neutral(str(self.job))
        self.assertEqual(result['status'],'native_geometry_mismatch')
        self.assertFalse(result['native_geometry_verified'])
        self.assertFalse(json.loads((self.job/'cards.json').read_text(encoding='utf-8'))['native_import_verified'])
        launch.assert_not_called()


if __name__=='__main__':
    unittest.main()
