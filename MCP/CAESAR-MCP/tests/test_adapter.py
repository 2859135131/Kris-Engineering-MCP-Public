"""检查交换数据和工程条件边界；不启动原生程序，也不向正式任务目录写入。"""

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import adapter
import reporting


def element(number=1, n1=10, n2=20, dx=0, dy=2500, dz=0, diameter=88.9, thickness=4):
    """以固定的毫米制数据构造一根测试直管。"""
    return [number, n1, n2, dx, dy, dz, diameter, thickness, 0, 0, 0, 0]


def conditions(**changes):
    cards = {
        'material_description': '测试碳钢：所有常数为明确的演示输入',
        'elastic_modulus_mpa': 200000,
        'poisson_ratio': 0.3,
        'pipe_density_kg_m3': 7850,
        'fluid_density_kg_m3': 1000,
        'temperature_c': 21.11111111111111,
        'ambient_c': 21.11111111111111,
        'pressure_mpa': 1,
        'allowable_mpa': 138,
        'yield_mpa': 240,
        'insulation_mm': 0,
        'insulation_density_kg_m3': 0,
        'corrosion_mm': 0,
        'mill_tolerance_percent': 12.5,
        'anchor_node': 10,
    }
    cards.update(changes)
    return cards


class AdapterBoundaryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='caesar-adapter-test-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        # prepare会生成图纸和条件报告，两者均隔离到临时目录。
        self.addCleanup(patch.stopall)
        patch.object(adapter, 'ROOT', self.root).start()
        patch.object(reporting, 'ROOT', self.root).start()
        self.source = self.root / 'pipe.txt'

    def write_matrix(self, *rows):
        self.source.write_bytes(('\r\n'.join(''.join(f'{value:13.6E}' for value in row) for row in rows) + '\r\n').encode('ascii'))
        return self.source

    def assert_prepare_rejects(self, rows, cards=None, message=None):
        source = self.write_matrix(*rows)
        with self.assertRaisesRegex(ValueError, message or '.'):
            adapter.prepare(str(source), conditions() if cards is None else cards, demo=True)
        self.assertFalse((self.root / 'jobs').exists(), '无效条件不应创建原生任务')

    def test_dn80_reading_keeps_section_coordinates_and_source_fingerprint(self):
        source = self.write_matrix(element())
        model = adapter.read_matrix(source)
        self.assertEqual(model['connected_components'], 1)
        self.assertEqual(model['relative_nodes_mm'][20], [0, 2500, 0])
        self.assertEqual(model['elements'][0]['DIAM'], 88.9)
        self.assertEqual(model['elements'][0]['THK'], 4)
        self.assertEqual(model['sha256'], hashlib.sha256(source.read_bytes()).hexdigest())

    def test_panel_update_routes_legacy_scalar_to_compatible_writer(self):
        import server
        import json
        source=self.write_matrix(element())
        old=adapter.prepare(str(source),conditions(),demo=True)
        changed=server.caesar_update_input_modules(old['task_job'],1,
            {'temperature_pressure':{'pressure_1_mpa':2}},import_native=False)
        new=json.loads((Path(changed['job'])/'cards.json').read_text(encoding='utf-8'))
        original=json.loads((Path(old['job'])/'cards.json').read_text(encoding='utf-8'))
        self.assertEqual(new['cards']['pressure_mpa'],2)
        self.assertEqual(original['cards']['pressure_mpa'],1)
        self.assertEqual(changed['task_job'],old['task_job'])

    def test_wrong_fixed_width_is_rejected(self):
        self.source.write_text(' ' * 155, encoding='ascii')
        with self.assertRaisesRegex(ValueError, '156'):
            adapter.read_matrix(self.source)

    def test_empty_input_is_rejected(self):
        self.source.write_bytes(b'')
        with self.assertRaisesRegex(ValueError, '没有单元'):
            adapter.read_matrix(self.source)

    def test_non_finite_geometry_is_rejected(self):
        for invalid in (float('nan'), float('inf'), -float('inf')):
            with self.subTest(invalid=invalid):
                row = element()
                row[4] = invalid
                self.write_matrix(row)
                with self.assertRaisesRegex(ValueError, '非有限'):
                    adapter.read_matrix(self.source)

    def test_invalid_identifiers_are_rejected(self):
        for change in ({0: 2}, {1: 0}, {1: -10}, {1: 10.5}, {2: 10}, {2: 32001}, {8: 2}):
            with self.subTest(change=change):
                row = element()
                for index, value in change.items():
                    row[index] = value
                self.write_matrix(row)
                with self.assertRaises(ValueError):
                    adapter.read_matrix(self.source)

    def test_duplicate_undirected_edge_is_rejected(self):
        self.write_matrix(element(), element(2, 20, 10, dy=-2500))
        with self.assertRaisesRegex(ValueError, '重复'):
            adapter.read_matrix(self.source)

    def test_inconsistent_loop_is_rejected(self):
        self.write_matrix(element(dy=1000), element(2, 20, 30, dy=1000), element(3, 30, 10, dy=-1999))
        with self.assertRaisesRegex(ValueError, '闭环'):
            adapter.read_matrix(self.source)

    def test_disconnected_system_is_rejected_at_preparation(self):
        self.assert_prepare_rejects([element(), element(2, 30, 40)], message='连通')

    def test_corner_without_bend_definition_is_rejected(self):
        self.assert_prepare_rejects([element(dy=1000), element(2, 20, 30, dx=1000, dy=0)], message='共线')

    def test_collinear_branch_requires_tee_definition(self):
        # 将三条边放在同一直线上，确保分叉检查不会仅被折角检查代替。
        self.assert_prepare_rejects([element(dy=1000), element(2, 20, 30, dy=1000), element(3, 20, 40, dy=-500)], message='分叉')

    def test_section_changes_require_reducer_definition(self):
        for change in ({'diameter': 114.3}, {'thickness': 3.5}):
            with self.subTest(change=change):
                self.assert_prepare_rejects([element(), element(2, 20, 30, **change)], message='截面突变')

    def test_effective_wall_after_mill_tolerance_and_corrosion_must_stay_positive(self):
        for corrosion in (3.5, 3.6, 4):
            with self.subTest(corrosion=corrosion):
                self.assert_prepare_rejects([element()], conditions(corrosion_mm=corrosion), message='壁厚')

    def test_zero_mill_tolerance_is_not_silently_defaulted(self):
        self.assert_prepare_rejects([element()], conditions(mill_tolerance_percent=0), message='公差')

    def test_near_zero_fahrenheit_temperature_is_not_treated_as_strain(self):
        for fahrenheit in (-0.04, 0, 0.04):
            with self.subTest(fahrenheit=fahrenheit):
                celsius = (fahrenheit - 32) / 1.8
                self.assert_prepare_rejects([element()], conditions(temperature_c=celsius, ambient_c=celsius), message='热应变')

    def test_non_isothermal_condition_requires_thermal_material_adapter(self):
        self.assert_prepare_rejects([element()], conditions(temperature_c=100), message='温度等于安装温度')

    def test_positive_insulation_thickness_needs_density(self):
        self.assert_prepare_rejects([element()], conditions(insulation_mm=50), message='保温密度')

    def test_anchor_must_exist_and_be_attached_to_first_element(self):
        for anchor in (999, 30):
            with self.subTest(anchor=anchor):
                self.assert_prepare_rejects([element(), element(2, 20, 30)], conditions(anchor_node=anchor), message='固定')

    def test_si_conditions_are_converted_to_native_english_units(self):
        model = adapter.read_matrix(self.write_matrix(element()))
        lines = adapter.cii_text(model, conditions()).splitlines()
        start = lines.index('#$ ELEMENTS') + 1
        basic = [float(value) for line in lines[start:start + 9] for value in line.split()]
        self.assertEqual(basic[:2], [10, 20])
        # 独立常用换算值可抓住把毫米原样填进英制卡片的回归。
        self.assertAlmostEqual(basic[3], 98.42519685, places=4)
        self.assertAlmostEqual(basic[5], 3.5, places=6)
        self.assertAlmostEqual(basic[6], 0.157480315, places=6)
        self.assertAlmostEqual(basic[9], 70, places=4)
        self.assertAlmostEqual(basic[18], 145.0377377, places=3)
        self.assertAlmostEqual(basic[27], 29007547.5, delta=5)

    def test_each_element_has_a_material_id_in_native_data(self):
        rows = [element(i + 1, 10 * (i + 1), 10 * (i + 2), dy=1000) for i in range(7)]
        model = adapter.read_matrix(self.write_matrix(*rows))
        lines = adapter.cii_text(model, conditions()).splitlines()
        start = lines.index('#$ MISCEL_1') + 1
        self.assertEqual([float(value) for line in lines[start:start + 2] for value in line.split()], [1] * 7)

    def test_valid_preparation_generates_traceable_separate_artifacts(self):
        source = self.write_matrix(element())
        result = adapter.prepare(str(source), conditions(), demo=True)
        job = Path(result['job'])
        self.assertTrue(job.is_relative_to(self.root / 'jobs'))
        self.assertTrue((job / 'model.cii').is_file())
        self.assertEqual((job / 'e3d-source.txt').read_bytes(), source.read_bytes())
        payload = json.loads((job / 'cards.json').read_text(encoding='utf-8'))
        self.assertEqual(payload['cards'], conditions())
        self.assertFalse(payload['ready_for_engineering_use'])
        self.assertFalse(payload['native_import_verified'])
        self.assertTrue(Path(result['report']).is_relative_to(Path(result['task_job']) / 'report'))
        self.assertTrue(Path(result['report']).with_name('drawing.svg').is_file())

    def test_static_error_prevents_native_converter_launch(self):
        source = self.write_matrix(element())
        prepared = adapter.prepare(str(source), conditions(), demo=True)
        job = Path(prepared['job'])
        payload = json.loads((job / 'cards.json').read_text(encoding='utf-8'))
        payload['static_check'] = {'summary': {'static_valid': False}}
        (job / 'cards.json').write_text(json.dumps(payload), encoding='utf-8')
        with patch.object(adapter.subprocess, 'Popen') as launch:
            result = adapter.launch_neutral(str(job))
        self.assertEqual(result['status'], 'static_validation_failed')
        launch.assert_not_called()
        self.assertFalse((job / 'model.C2').exists())

    def test_legacy_demonstration_reuses_one_task_and_preserves_prior_versions(self):
        source = self.write_matrix(element())
        first = adapter.prepare(str(source), conditions(), demo=True)
        old = Path(first['job'])
        before = (old/'cards.json').read_bytes()
        second = adapter.prepare(str(old/'e3d-source.txt'), conditions(pressure_mpa=1.2), demo=True)
        self.assertEqual(first['task_job'], second['task_job'])
        self.assertEqual(Path(first['task_job']).name, 'dn80-demo')
        self.assertEqual((old/'cards.json').read_bytes(), before)
        self.assertEqual([p.name for p in (self.root/'jobs').iterdir()], ['dn80-demo'])
        self.assertEqual(adapter.job_path(first['task_job']), Path(second['job']))


if __name__ == '__main__':
    unittest.main()
