"""原生导入/分析共享互斥；未知锁与另一调用的锁都不能被抢占。"""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import adapter
import native_operations as operations


class NativeOperationsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.job = self.root / 'jobs' / 'trial'
        self.job.mkdir(parents=True)
        (self.job / 'cards.json').write_text('{}', encoding='utf-8')
        change = patch.object(adapter, 'ROOT', self.root)
        change.start(); self.addCleanup(change.stop)
        env = patch.dict('os.environ', {}, clear=False)
        env.start(); self.addCleanup(env.stop)
        import os
        os.environ.pop('CAESAR_JOBS_DIR', None)

    def test_owner_token_releases_both_locks(self):
        lease = operations.acquire(str(self.job), 'model_import')
        for key in ('root_lock', 'job_lock'):
            self.assertEqual(json.loads(Path(lease[key]).read_text(encoding='utf-8'))['token'], lease['token'])
        operations.release(lease)
        self.assertFalse(Path(lease['root_lock']).exists())
        self.assertFalse(Path(lease['job_lock']).exists())

    def test_unknown_global_and_legacy_analysis_locks_are_not_removed(self):
        for name in ('native-operation.lock', 'analysis-backend.lock'):
            with self.subTest(name=name):
                lock = self.root / name
                lock.write_text('unknown prior owner', encoding='utf-8')
                with self.assertRaises(operations.NativeOperationBusy):
                    operations.acquire(str(self.job), 'model_import')
                self.assertEqual(lock.read_text(encoding='utf-8'), 'unknown prior owner')
                lock.unlink()

    def test_existing_job_lock_is_preserved_and_own_global_lock_released(self):
        lock = self.job / 'native-operation.lock'
        lock.write_text('unknown owner', encoding='utf-8')
        with self.assertRaises(operations.NativeOperationBusy):
            operations.acquire(str(self.job), 'model_import')
        self.assertEqual(lock.read_text(encoding='utf-8'), 'unknown owner')
        self.assertFalse((self.root / 'native-operation.lock').exists())

    def test_replaced_lock_is_never_released_with_old_token(self):
        lease = operations.acquire(str(self.job), 'model_import')
        replacement = {'token': 'another-operation'}
        Path(lease['root_lock']).write_text(json.dumps(replacement), encoding='utf-8')
        operations.release(lease)
        self.assertEqual(json.loads(Path(lease['root_lock']).read_text(encoding='utf-8')), replacement)
        self.assertFalse(Path(lease['job_lock']).exists())

    def test_concurrent_calls_have_exactly_one_owner(self):
        def attempt(_):
            try:
                return operations.acquire(str(self.job), 'model_import')
            except operations.NativeOperationBusy:
                return None
        with ThreadPoolExecutor(max_workers=8) as pool:
            owners = [lease for lease in pool.map(attempt, range(8)) if lease]
        self.assertEqual(len(owners), 1)
        operations.release(owners[0])

    def test_external_jobs_root_uses_same_global_lock_and_actual_job(self):
        external = self.root / 'projects'
        job = external / 'case' / 'revisions' / 'r0001'
        job.mkdir(parents=True)
        (job / 'cards.json').write_text('{}', encoding='utf-8')
        with patch.dict('os.environ', {'CAESAR_JOBS_DIR': str(external)}):
            lease = operations.acquire(str(job), 'model_import')
        self.assertEqual(lease['job'], str(job))
        self.assertEqual(Path(lease['root_lock']).parent, self.root)
        operations.release(lease)


if __name__ == '__main__':
    unittest.main()
