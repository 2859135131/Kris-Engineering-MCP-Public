"""发布到外部交付目录：只用临时目录与假的进程探测，不读写真实注册表或 CAESAR 作业。"""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import adapter
import native_publish

_REAL_REPLACE = os.replace


class PublishTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.job = self.root / 'jobs' / 'case' / 'revisions' / 'r0001'
        self.job.mkdir(parents=True)
        (self.job / 'cards.json').write_text('{}', encoding='utf-8')
        (self.job / 'model.C2').write_bytes(b'C2-CONTENT')
        (self.job / 'MODEL._A').write_bytes(b'A' * 32)
        (self.job / 'MODEL._J').write_bytes(b'J' * 64)
        self.target = self.root / 'delivery'
        self.target.mkdir()
        patcher = patch.object(adapter, 'ROOT', self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        sleep = patch.object(native_publish.time, 'sleep', return_value=None)
        sleep.start()
        self.addCleanup(sleep.stop)

    def publish(self, **kwargs):
        return native_publish.publish(self.job, kwargs.pop('target', self.target), **kwargs)

    def test_refuses_while_caesar_runs(self):
        with patch.object(native_publish, 'caesar_processes', return_value=[4242]):
            result = self.publish()
        self.assertEqual(result['status'], 'publish_caesar_running')
        self.assertFalse(result['published'])
        self.assertEqual(result['caesar_pids'], [4242])
        self.assertIn('关闭', result['message'])
        self.assertFalse((self.target / 'MODEL.C2').exists())

    def test_refuses_when_process_state_unknown(self):
        with patch.object(native_publish, 'caesar_processes', return_value=None):
            result = self.publish()
        self.assertEqual(result['status'], 'publish_caesar_state_unknown')
        self.assertFalse((self.target / 'MODEL.C2').exists())

    def test_reports_missing_c2_with_save_hint(self):
        (self.job / 'model.C2').unlink()
        with patch.object(native_publish, 'caesar_processes', return_value=[]):
            result = self.publish()
        self.assertEqual(result['status'], 'publish_model_missing')
        self.assertIn('保存', result['message'])
        self.assertFalse((self.target / 'MODEL.C2').exists())

    def test_rejects_empty_j(self):
        (self.job / 'MODEL._J').write_bytes(b'')
        with patch.object(native_publish, 'caesar_processes', return_value=[]):
            with self.assertRaises(ValueError):
                self.publish()

    def test_publishes_and_verifies(self):
        (self.target / 'MODEL.C2').write_bytes(b'OLD')
        with patch.object(native_publish, 'caesar_processes', return_value=[]):
            result = self.publish()
        self.assertTrue(result['published'], result)
        self.assertEqual(result['status'], 'published')
        self.assertEqual((self.target / 'MODEL.C2').read_bytes(), b'C2-CONTENT')
        self.assertEqual((self.target / 'MODEL._J').read_bytes(), b'J' * 64)
        control = (self.target / 'CONTROLU').read_bytes()
        self.assertEqual(len(control), 656)
        prefix = str(self.target / 'MODEL').upper()
        self.assertTrue(control.startswith(prefix.encode('utf-16-le')))
        replaced = {item['name']: item['replaced'] for item in result['files']}
        self.assertTrue(replaced['MODEL.C2'])
        self.assertFalse(replaced['MODEL._J'])
        receipt = json.loads(Path(result['receipt']).read_text(encoding='utf-8'))
        self.assertEqual(receipt['schema'], native_publish.SCHEMA)
        self.assertEqual(receipt['target'], str(self.target.resolve()))
        self.assertEqual([item['name'] for item in receipt['files']],
                         ['MODEL.C2', 'MODEL._J', 'CONTROLU'])
        latest = json.loads((self.job / 'native-publish.json').read_text(encoding='utf-8'))
        self.assertEqual(latest['status'], 'published')

    def test_refuses_replace_when_not_allowed(self):
        (self.target / 'MODEL.C2').write_bytes(b'KEEP')
        with patch.object(native_publish, 'caesar_processes', return_value=[]):
            with self.assertRaises(ValueError):
                self.publish(replace_existing=False)
        self.assertEqual((self.target / 'MODEL.C2').read_bytes(), b'KEEP')

    def test_rejects_target_equal_to_job(self):
        with patch.object(native_publish, 'caesar_processes', return_value=[]):
            with self.assertRaises(ValueError):
                self.publish(target=self.job)

    def test_detects_overwrite_after_publish(self):
        with patch.object(native_publish, 'caesar_processes', return_value=[]):
            with patch.object(native_publish.os, 'replace', side_effect=self._replace_then_delete):
                result = self.publish()
        self.assertEqual(result['status'], 'publish_overwritten_by_caesar')
        self.assertFalse(result['published'])
        self.assertIn('MODEL.C2', result['affected'])

    @staticmethod
    def _replace_then_delete(source, destination):
        _REAL_REPLACE(source, destination)
        Path(destination).unlink()


if __name__ == '__main__':
    unittest.main()
