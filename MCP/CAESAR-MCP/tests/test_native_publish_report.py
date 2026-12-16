import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import adapter
import native_publish


class PublishReportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.job = self.root / 'jobs' / 'case' / 'revisions' / 'r0001'
        self.job.mkdir(parents=True)
        (self.job / 'cards.json').write_text('{}', encoding='utf-8')
        self.report_dir = self.root / 'jobs' / 'case' / 'report' / 'r0001' / 'ts'
        self.report_dir.mkdir(parents=True)
        self.docx = self.report_dir / '模块化检验报告.docx'
        self.docx.write_bytes(b'DOCX')
        self.html = self.report_dir / 'report.html'
        self.html.write_text('<html></html>', encoding='utf-8')
        self.data = self.report_dir / '模块化报告数据.json'
        self.data.write_text('{}', encoding='utf-8')
        (self.job / 'report-artifact.json').write_text(json.dumps({
            'schema': 'caesar-report-artifact/2', 'format': 'docx', 'job': str(self.job),
            'docx': str(self.docx), 'html': str(self.html), 'data': str(self.data),
            'status': 'complete',
        }, ensure_ascii=False), encoding='utf-8')
        self.target = self.root / 'delivery'
        self.target.mkdir()
        patcher = patch.object(adapter, 'ROOT', self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        sleep = patch.object(native_publish.time, 'sleep', return_value=None)
        sleep.start()
        self.addCleanup(sleep.stop)

    def test_publishes_docx_with_stable_name(self):
        result = native_publish.publish_report(self.job, self.target, name='PSV-1908_检验报告_r0001')
        self.assertTrue(result['published'], result)
        target = self.target / 'PSV-1908_检验报告_r0001.docx'
        self.assertEqual(target.read_bytes(), b'DOCX')
        self.assertTrue((self.target / 'PSV-1908_检验报告_r0001.html').is_file())
        names = {item['name'] for item in result['files']}
        self.assertEqual(names, {'PSV-1908_检验报告_r0001.docx', 'PSV-1908_检验报告_r0001.html'})
        self.assertIsNotNone(result['receipt'])
        self.assertTrue(Path(result['receipt']).is_file())

    def test_reports_missing_docx(self):
        self.docx.unlink()
        result = native_publish.publish_report(self.job, self.target)
        self.assertFalse(result['published'])
        self.assertEqual(result['status'], 'publish_report_missing')

    def test_rejects_target_inside_job(self):
        with self.assertRaises(ValueError):
            native_publish.publish_report(self.job, self.job)

    def test_rejects_missing_target(self):
        with self.assertRaises(ValueError):
            native_publish.publish_report(self.job, self.root / 'nope')

    def test_receipt_records_source_fingerprint(self):
        result = native_publish.publish_report(self.job, self.target, name='R')
        receipt = json.loads(Path(result['receipt']).read_text(encoding='utf-8'))
        self.assertEqual(receipt['schema'], native_publish.REPORT_SCHEMA)
        self.assertEqual(receipt['job'], str(self.job))
        self.assertEqual(receipt['target'], str(self.target.resolve()))
        self.assertTrue(all(len(item['sha256']) == 64 for item in receipt['files']))


if __name__ == '__main__':
    unittest.main()
