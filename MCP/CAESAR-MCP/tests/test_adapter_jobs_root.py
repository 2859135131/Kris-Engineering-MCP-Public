"""外部任务根的适配层回归；只写临时文件，不调用原生软件。"""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import adapter


class AdapterJobsRootTests(unittest.TestCase):
    def test_preparing_an_external_revision_reuses_its_task_and_preserves_history(self):
        with tempfile.TemporaryDirectory(prefix='caesar-external-jobs-') as temporary:
            workspace = Path(temporary)
            software = workspace / 'software'
            projects = workspace / 'caesar_project'
            source = workspace / 'public-case.txt'
            row = [1, 10, 20, 0, 2500, 0, 88.9, 4, 0, 0, 0, 0]
            source.write_bytes((''.join(f'{value:13.6E}' for value in row) + '\r\n').encode('ascii'))
            cards = {
                'elastic_modulus_mpa': 200000, 'poisson_ratio': 0.3,
                'pipe_density_kg_m3': 7850, 'fluid_density_kg_m3': 1000,
                'temperature_c': 21.11111111111111, 'ambient_c': 21.11111111111111,
                'pressure_mpa': 1, 'allowable_mpa': 138, 'yield_mpa': 240,
                'insulation_mm': 0, 'insulation_density_kg_m3': 0,
                'corrosion_mm': 0, 'mill_tolerance_percent': 12.5, 'anchor_node': 10,
            }
            # 报告模板仍属于软件根，本测试只隔离报告生成，不改变资源根语义。
            with patch.object(adapter, 'ROOT', software), \
                    patch.dict(os.environ, {'CAESAR_JOBS_DIR': str(projects)}), \
                    patch('reporting.write_report', return_value='report-test.html'):
                first = adapter.prepare(source, cards)
                old = Path(first['job'])
                before = (old / 'cards.json').read_bytes()
                second = adapter.prepare(old / 'e3d-source.txt', {**cards, 'pressure_mpa': 1.2})
                self.assertEqual(first['task_job'], str(projects / 'public-case'))
                self.assertEqual(second['task_job'], first['task_job'])
                self.assertEqual(second['revision'], 'r0002')
                self.assertEqual(adapter.job_path(first['task_job']), Path(second['job']))
                self.assertEqual(adapter.ROOT, software)
                self.assertEqual((old / 'cards.json').read_bytes(), before)
                context = json.loads((Path(second['job']) / 'task-context.json').read_text(encoding='utf-8'))
                self.assertEqual(context['parent_job'], first['job'])
                self.assertEqual(sorted(path.name for path in projects.iterdir()), ['public-case'])
                self.assertFalse(software.exists())


if __name__ == '__main__':
    unittest.main()
