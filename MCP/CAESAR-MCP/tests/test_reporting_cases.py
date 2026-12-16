"""多工况输出解析与外部输出定位：只用临时文件，不读写真实作业或 CAESAR。"""

from pathlib import Path
import tempfile
import unittest

import reporting

HEADER = ('CAESAR II 2019 输出   lb./sq.in.  DX in.  DY in.\n'
          'STRESSES REPORT: SLP Ratio % 允许应力\n')


def stress_case(number, kind, expression, rows):
    lines = [f'CASE {number} ({kind}) {expression}']
    for node, stress, allowable, ratio in rows:
        lines.append('\t'.join(str(v) for v in (node, 0, 0, 0, 0, 0, 0, 0, 0, stress, allowable, ratio)))
    return '\n'.join(lines)


class ParseOutputTests(unittest.TestCase):
    def parse(self, text):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / 'MODEL.OUT'
        path.write_text(text, encoding='utf-8')
        return reporting.parse_output(path)

    def test_parses_sus_and_occ_cases(self):
        text = HEADER + stress_case(1, 'SUS', 'W+P1', [(10, 8000, 20000, 40.0)]) + '\n' + \
               stress_case(2, 'OCC', 'W+P1+F1', [(20, 12000, 30000, 40.0)])
        result = self.parse(text)
        self.assertEqual([item['number'] for item in result['cases']], [1, 2])
        self.assertEqual([item['type'] for item in result['cases']], ['SUS', 'OCC'])
        self.assertEqual(result['cases'][1]['expression'], 'W+P1+F1')
        self.assertEqual(result['case_types'], ['OCC', 'SUS'])
        types = [row['case_type'] for row in result['stresses']]
        self.assertEqual(types, ['SUS', 'OCC'])
        self.assertAlmostEqual(result['max_ratio_percent'], 40.0)

    def test_keeps_case_identity_on_each_row(self):
        text = HEADER + stress_case(5, 'SUS', 'W+P1+F4', [(170, 6000, 20000, 30.0)])
        row = self.parse(text)['stresses'][0]
        self.assertEqual(row['case_number'], 5)
        self.assertEqual(row['case_type'], 'SUS')
        self.assertEqual(row['case_expression'], 'W+P1+F4')

    def test_rejects_output_without_stress_table(self):
        with self.assertRaises(ValueError):
            self.parse(HEADER + 'CASE 1 (SUS) W+P1\n')


class ResolveOutputTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.job = self.root / 'job'
        self.job.mkdir()
        self.external = self.root / 'report'
        self.external.mkdir()

    def test_prefers_job_output(self):
        (self.job / 'MODEL.OUT').write_bytes(b'JOB')
        (self.external / 'MODEL.OUT').write_bytes(b'EXT')
        path, source, evidence = reporting.resolve_output(self.job, self.external / 'MODEL.OUT')
        self.assertEqual(source, 'job')
        self.assertEqual(path.read_bytes(), b'JOB')
        self.assertIsNone(evidence)

    def test_falls_back_to_external_with_fingerprint(self):
        (self.external / 'MODEL.OUT').write_bytes(b'EXTERNAL')
        path, source, evidence = reporting.resolve_output(self.job, self.external / 'MODEL.OUT')
        self.assertEqual(source, 'external')
        self.assertEqual(path.read_bytes(), b'EXTERNAL')
        self.assertEqual(evidence['bytes'], 8)
        self.assertEqual(len(evidence['sha256']), 64)
        self.assertIn('不能证明', evidence['note'])

    def test_missing_without_external(self):
        self.assertEqual(reporting.resolve_output(self.job), (None, 'missing', None))

    def test_rejects_external_directory(self):
        with self.assertRaises(ValueError):
            reporting.resolve_output(self.job, self.external)


if __name__ == '__main__':
    unittest.main()
