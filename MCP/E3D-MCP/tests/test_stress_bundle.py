"""结构化应力交换包回归；E3D与回读模块完全mock，不启动任何应用。"""

from copy import deepcopy
import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]


def sample_model(name='/MCP-EX8-100-A'):
    """保留零压力、温度、规格参照、连接参照与端口，而非仅保留几何。"""
    branch = name + '/BR1'
    return {'pipe': name, 'pipe_attributes': {'pspec': '/A3B', 'ref': '=100/1'},
            'branches': [{'name': branch, 'temperature': '50degC', 'pressure': '0pascal',
                          'href': 'Nulref', 'tref': '/MCP-BOUNDARY/N1',
                          'components': [{'name': branch + '/E1', 'ref': '=100/2', 'type': 'ELBO',
                                          'spref': '/A3B/EA100', 'cref': '/MCP-EX8-100-B/BR2',
                                          'arrive_mm': [0, 0, 0], 'leave_mm': [100, 0, 100]}]}]}


class StressBundleTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='e3d-stress-bundle-test-')
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.report = self.directory / 'historical-report'
        self.report.mkdir()
        self.e3d = ModuleType('e3d')
        self.e3d.ROOT = self.directory
        self.e3d.pipe_name = Mock(side_effect=lambda name: '/' + name.strip('/').upper())
        self.e3d.run = Mock()
        self.e3d.read_position = Mock(return_value=[-100, 200, 300])
        self.model_report = ModuleType('model_report')
        self.model_report.read_model = Mock()
        self.model_report.fields = Mock()
        # 只把本模块依赖替换为fake；不import真正e3d/model_report，也不触发旧验收脚本。
        dependency_patch = patch.dict(sys.modules, {'e3d': self.e3d, 'model_report': self.model_report})
        dependency_patch.start()
        self.addCleanup(dependency_patch.stop)
        spec = importlib.util.spec_from_file_location('stress_bundle_test_subject', ROOT / 'stress_bundle.py')
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.first = sample_model('/MCP-EX8-100-A')
        self.second = sample_model('/MCP-EX8-80-B')
        self.conditions = {'tool': 'historical-build', 'boundary_interfaces': [
            {'name': '/MCP-BOUNDARY/N1', 'description': '几何接口，非应力约束'}]}
        self.write_report(self.first, self.conditions)
        self.write_report(self.second, {'source': 'second historical input'})

    def write_report(self, model, conditions):
        folder = self.report / model['pipe'].lstrip('/')
        folder.mkdir()
        (folder / '模型回读.json').write_text(json.dumps(model, ensure_ascii=False), encoding='utf-8')
        (folder / '构造条件.json').write_text(json.dumps(conditions, ensure_ascii=False), encoding='utf-8')

    def read_payload(self, result):
        return json.loads(Path(result['bundle']).read_text(encoding='utf-8'))

    def test_historical_json_and_structured_txt_have_identical_complete_content(self):
        result = self.module.export(report_dir=str(self.report), read_live=False)
        json_path, txt_path = Path(result['bundle']), Path(result['bundle_txt'])
        raw = json_path.read_bytes()
        self.assertEqual(raw, txt_path.read_bytes())
        payload = json.loads(raw)
        self.assertEqual(payload, json.loads(txt_path.read_text(encoding='utf-8')))
        self.assertEqual(payload['schema'], 'e3d-stress-bundle/1')
        self.assertEqual(payload['units'], 'mm')
        self.assertEqual(payload['axis_order'], ['E', 'N', 'U'])
        self.assertEqual(payload['name'], '练习8')
        self.assertEqual(result['pipes'], 2)
        self.assertEqual(result['branches'], 2)
        self.assertEqual(result['components'], 2)
        self.assertEqual(result['sha256'], hashlib.sha256(raw).hexdigest())
        self.assertFalse(result['ready_for_stress_analysis'])
        first = next(m for m in payload['models'] if m['pipe'] == self.first['pipe'])
        self.assertEqual(first, self.first)
        self.assertEqual(first['branches'][0]['pressure'], '0pascal')
        self.assertEqual(first['branches'][0]['temperature'], '50degC')
        self.assertEqual(first['branches'][0]['components'][0]['cref'], '/MCP-EX8-100-B/BR2')
        self.assertEqual(first['branches'][0]['components'][0]['spref'], '/A3B/EA100')
        self.assertEqual(payload['model_conditions'][self.first['pipe']], self.conditions)
        self.e3d.run.assert_not_called()
        self.model_report.read_model.assert_not_called()

    def test_names_filter_accepts_full_pipe_name(self):
        result = self.module.export(names=[self.second['pipe']], report_dir=str(self.report), read_live=False)
        payload = self.read_payload(result)
        self.assertEqual([m['pipe'] for m in payload['models']], [self.second['pipe']])
        self.assertEqual(set(payload['model_conditions']), {self.second['pipe']})
        self.assertEqual(result['pipes'], 1)

    def test_names_filter_accepts_name_without_leading_slash(self):
        result = self.module.export(names=[self.first['pipe'].lstrip('/')], report_dir=str(self.report), read_live=False)
        self.assertEqual(self.read_payload(result)['models'], [self.first])

    def test_unmatched_or_empty_historical_report_is_rejected(self):
        empty = self.directory / 'empty-report'
        empty.mkdir()
        for arguments in ({'names': ['/NO-MATCH'], 'report_dir': str(self.report)}, {'report_dir': str(empty)}):
            with self.subTest(arguments=arguments):
                with self.assertRaisesRegex(ValueError, '没有匹配'):
                    self.module.export(**arguments, read_live=False)
        self.assertFalse((self.directory / 'exports').exists())

    def test_live_read_adds_pipca_and_skips_known_null_and_unsafe_targets(self):
        live = deepcopy(self.first)
        safe = '/MCP-EX8-100-A/PCA'
        unsafe = '/MCP-EX8-100-A\nDELETE ALL'
        known_component = live['branches'][0]['components'][0]['name']
        live['branches'][0].update(href=safe, tref='/MCP-BOUNDARY/N1')
        live['branches'] += [
            {'name': live['pipe'] + '/BR2', 'href': unsafe, 'tref': 'Nulref', 'components': []},
            {'name': live['pipe'] + '/BR3', 'href': known_component, 'tref': '', 'components': []},
        ]
        self.model_report.read_model.return_value = live
        log = self.directory / 'read-pipca.log'

        def native_query(command):
            if command.splitlines()[0] == safe:
                return 'PIPCA DATA', log
            if command.splitlines()[0] == '/MCP-BOUNDARY/N1':
                return 'NOZZLE DATA', log
            raise AssertionError('不能查询已知、空或不安全目标')

        self.e3d.run.side_effect = native_query
        self.model_report.fields.side_effect = lambda text: (
            {'type': 'PIPCA', 'owner': '/MCP-EX8-100-A/INST', 'bore': '100mm',
             'cref': '/MCP-EX8-80-B/BR1', 'ddirection': 'D'} if text == 'PIPCA DATA' else {'type': 'NOZZLE'})
        result = self.module.export(names=[self.first['pipe']], report_dir=str(self.report), read_live=True)
        payload = self.read_payload(result)
        model = payload['models'][0]
        self.assertEqual(model['attachment_connections'], [
            {'name': safe, 'owner': '/MCP-EX8-100-A/INST', 'position_mm': [-100, 200, 300],
             'bore': '100mm', 'cref': '/MCP-EX8-80-B/BR1', 'direction': 'D',
             'native_type': 'PIPCA', 'source': str(log)}])
        self.model_report.read_model.assert_called_once_with(self.first['pipe'])
        self.assertEqual(self.e3d.run.call_count, 2)
        self.e3d.read_position.assert_called_once_with('PIPCA DATA', 'Position', log)
        queried = [call.args[0] for call in self.e3d.run.call_args_list]
        self.assertTrue(all(unsafe not in command and known_component != command.splitlines()[0] for command in queried))
        self.assertTrue(all('Q TYPE' in command for command in queried))
        self.assertEqual(payload['model_conditions'][self.first['pipe']], self.conditions)
        self.assertTrue(result['read_live'])

    def test_live_names_are_normalized_before_reading(self):
        live = sample_model('/MCP-EX8-100-A')
        live['branches'][0].update(href='Nulref', tref='Nulref')
        self.model_report.read_model.return_value = live
        result = self.module.export(names=['mcp-ex8-100-a'], read_live=True)
        self.e3d.pipe_name.assert_called_once_with('mcp-ex8-100-a')
        self.model_report.read_model.assert_called_once_with('/MCP-EX8-100-A')
        self.e3d.run.assert_not_called()
        self.assertEqual(self.read_payload(result)['models'][0]['attachment_connections'], [])

    def test_names_without_report_cannot_be_exported_as_if_live_geometry_when_live_disabled(self):
        with self.assertRaises(ValueError):
            self.module.export(names=['MCP-EX8-100-A'], read_live=False)
        self.model_report.read_model.assert_not_called()
        self.e3d.run.assert_not_called()
        self.assertFalse((self.directory / 'exports').exists())

    def test_missing_selection_is_rejected(self):
        with self.assertRaisesRegex(ValueError, '指定'):
            self.module.export()
        self.e3d.run.assert_not_called()

    def test_missing_construction_conditions_are_retained_as_empty_not_invented(self):
        (self.report / self.first['pipe'].lstrip('/') / '构造条件.json').unlink()
        result = self.module.export(names=[self.first['pipe']], report_dir=str(self.report), read_live=False)
        payload = self.read_payload(result)
        self.assertEqual(payload['model_conditions'][self.first['pipe']], {})
        self.assertEqual(payload['models'][0]['branches'][0]['pressure'], '0pascal')


if __name__ == '__main__':
    unittest.main()
