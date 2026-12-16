"""任务目录、内部修订与当前版本解析；所有文件均位于临时目录。"""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import job_store


class JobStoreTests(unittest.TestCase):
    def setUp(self):
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop('CAESAR_JOBS_DIR', None)
        self.temp = tempfile.TemporaryDirectory(prefix='caesar-task-layout-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def ready(self, task_name='练习8', parent_job=None):
        task = job_store.allocate_revision(self.root, task_name, parent_job)
        (Path(task['job']) / 'cards.json').write_text('{}', encoding='utf-8')
        return task

    def directory_symlink(self, path, target):
        try:
            path.symlink_to(target, target_is_directory=True)
        except (NotImplementedError, OSError) as exc:
            self.skipTest(f'当前系统无法创建目录符号链接：{exc}')

    def test_jobs_root_defaults_to_repository_jobs_without_creating_it(self):
        self.assertEqual(job_store.jobs_root(self.root), self.root / 'jobs')
        self.assertFalse((self.root / 'jobs').exists())

    def test_absolute_jobs_root_keeps_cases_and_revisions_outside_software_root(self):
        software = self.root / 'software'
        projects = self.root / 'caesar_project'
        with patch.dict(os.environ, {'CAESAR_JOBS_DIR': str(projects)}):
            self.assertEqual(job_store.jobs_root(software), projects)
            self.assertFalse(projects.exists())
            first = job_store.allocate_revision(software, 'case-one')
            second = job_store.allocate_revision(software, 'case-one', first['job'])
            another = job_store.allocate_revision(software, 'case-two')
            self.assertEqual(Path(first['job']), projects / 'case-one' / 'revisions' / 'r0001')
            self.assertEqual(Path(second['job']), projects / 'case-one' / 'revisions' / 'r0002')
            self.assertEqual(Path(another['job']), projects / 'case-two' / 'revisions' / 'r0001')
            (Path(second['job']) / 'cards.json').write_text('{}', encoding='utf-8')
            job_store.activate_revision(second['job'])
            for value in ('case-one', 'jobs/case-one', first['task_job'], second['job']):
                with self.subTest(value=value):
                    self.assertEqual(job_store.resolve_job(software, value), Path(second['job']))
            self.assertFalse(software.exists())

    def test_external_jobs_require_explicit_environment_and_do_not_fall_back(self):
        default = self.ready('default-case')
        projects = self.root / 'caesar_project'
        with patch.dict(os.environ, {'CAESAR_JOBS_DIR': str(projects)}):
            external = self.ready('external-case')
            with self.assertRaises(ValueError):
                job_store.resolve_job(self.root, default['job'])
        with self.assertRaises(ValueError):
            job_store.resolve_job(self.root, external['job'])
        self.assertEqual(job_store.resolve_job(self.root, default['job']), Path(default['job']))

    def test_relative_jobs_root_is_rejected_before_allocation_or_resolution(self):
        for value in ('', '.', '..', 'jobs', '../caesar_project', 'relative/jobs'):
            with self.subTest(value=value), patch.dict(os.environ, {'CAESAR_JOBS_DIR': value}):
                with self.assertRaisesRegex(ValueError, 'CAESAR_JOBS_DIR.*绝对'):
                    job_store.jobs_root(self.root)
                with self.assertRaisesRegex(ValueError, 'CAESAR_JOBS_DIR.*绝对'):
                    job_store.allocate_revision(self.root, 'case')
                with self.assertRaisesRegex(ValueError, 'CAESAR_JOBS_DIR.*绝对'):
                    job_store.resolve_job(self.root, 'case')
        self.assertFalse((self.root / 'jobs').exists())

    def test_configured_jobs_root_preserves_path_and_task_name_boundaries(self):
        projects = self.root / 'caesar_project'
        outside = self.root / 'outside'
        outside.mkdir()
        (outside / 'cards.json').write_text('{}', encoding='utf-8')
        with patch.dict(os.environ, {'CAESAR_JOBS_DIR': str(projects)}):
            task = self.ready('../outside')
            self.assertEqual(Path(task['task_job']).parent, projects)
            self.assertTrue(Path(task['task_job']).name.startswith('task-'))
            for value in ('../outside', 'jobs/../outside', outside):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    job_store.resolve_job(self.root, value)
            for bad in ('', ' ', '.', '..', None):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    job_store.allocate_revision(self.root, bad)

    def test_configured_jobs_root_rejects_task_and_revision_directory_symlink_escapes(self):
        projects = self.root / 'caesar_project'
        outside = self.root / 'outside'
        projects.mkdir()
        outside.mkdir()
        (outside / 'cards.json').write_text('{}', encoding='utf-8')
        self.directory_symlink(projects / 'linked-task', outside)
        task = projects / 'linked-revisions'
        task.mkdir()
        # 目标虽在jobs根内，也不能作为另一个任务的修订目录。
        sibling = projects / 'sibling'
        sibling.mkdir()
        self.directory_symlink(task / 'revisions', sibling)
        with patch.dict(os.environ, {'CAESAR_JOBS_DIR': str(projects)}):
            with self.assertRaises(ValueError):
                job_store.allocate_revision(self.root, 'linked-task')
            with self.assertRaises(ValueError):
                job_store.allocate_revision(self.root, 'linked-revisions')
            with self.assertRaises(ValueError):
                job_store.resolve_job(self.root, 'linked-task')
        self.assertEqual(list(sibling.iterdir()), [])

    def test_configured_jobs_root_rejects_active_revision_symlink_to_another_task(self):
        projects = self.root / 'caesar_project'
        with patch.dict(os.environ, {'CAESAR_JOBS_DIR': str(projects)}):
            first, other = self.ready('case-one'), self.ready('case-two')
            job_store.activate_revision(first['job'])
            task = Path(first['task_job'])
            self.directory_symlink(task / 'revisions' / 'r0002', Path(other['job']))
            (task / 'active.json').write_text(json.dumps({
                'schema': job_store.SCHEMA, 'revision_path': 'revisions/r0002',
            }), encoding='utf-8')
            with self.assertRaises(ValueError):
                job_store.resolve_job(self.root, task)

    def test_same_task_has_one_top_directory_and_separate_revisions(self):
        first = self.ready()
        marker = Path(first['job']) / 'model.C2'
        marker.write_bytes(b'original-native-model')
        second = self.ready(parent_job=first['job'])
        self.assertEqual(first['task_job'], second['task_job'])
        self.assertEqual(first['revision'], 'r0001')
        self.assertEqual(second['revision'], 'r0002')
        self.assertEqual([p.name for p in (self.root/'jobs').iterdir()], ['exercise8'])
        self.assertEqual(marker.read_bytes(), b'original-native-model')
        context = json.loads((Path(second['job'])/'task-context.json').read_text(encoding='utf-8'))
        self.assertEqual(context['parent_job'], first['job'])

    def test_active_changes_only_after_successful_preparation(self):
        first = self.ready()
        job_store.activate_revision(first['job'], report='report-1.html')
        second = job_store.allocate_revision(self.root, '练习8')
        self.assertEqual(job_store.resolve_job(self.root, first['task_job']), Path(first['job']))
        with self.assertRaises(ValueError):
            job_store.activate_revision(second['job'])
        (Path(second['job'])/'cards.json').write_text('{}', encoding='utf-8')
        job_store.activate_revision(second['job'], report='report-2.html')
        self.assertEqual(job_store.resolve_job(self.root, first['task_job']), Path(second['job']))

    def test_resolver_accepts_task_name_explicit_revision_and_legacy_job(self):
        current = self.ready()
        job_store.activate_revision(current['job'])
        for value in ('练习8', 'jobs/练习8', 'exercise8', 'jobs/exercise8', current['task_job'], current['job']):
            with self.subTest(value=value):
                self.assertEqual(job_store.resolve_job(self.root, value), Path(current['job']))
        old = self.root/'jobs'/'20261113-legacy'
        old.mkdir()
        (old/'cards.json').write_text('{}', encoding='utf-8')
        self.assertEqual(job_store.resolve_job(self.root, str(old)), old)

    def test_history_report_does_not_reselect_an_old_revision(self):
        first, second = self.ready(), self.ready()
        job_store.activate_revision(second['job'], report='current.html')
        self.assertFalse(job_store.record_report(first['job'], 'old-recheck.html'))
        self.assertTrue(job_store.record_report(second['job'], 'current-new.html'))
        active = json.loads((Path(first['task_job'])/'active.json').read_text(encoding='utf-8'))
        self.assertEqual(active['revision'], 'r0002')
        self.assertEqual(active['report'], 'current-new.html')

    def test_migration_can_activate_existing_revision_without_context(self):
        path = self.root/'jobs'/'exercise8'/'revisions'/'r0009'
        path.mkdir(parents=True)
        (path/'cards.json').write_text('{}', encoding='utf-8')
        (path.parent.parent/'task.json').write_text(json.dumps({'schema':job_store.SCHEMA,'task_name':'练习8'}),encoding='utf-8')
        state = job_store.activate_revision(path)
        self.assertEqual(state['task_name'], '练习8')
        self.assertEqual(state['revision_path'], 'revisions/r0009')
        self.assertEqual(job_store.resolve_job(self.root, self.root/'jobs'/'exercise8'), path)
        self.assertEqual(job_store.allocate_revision(self.root, '练习8')['revision'], 'r0010')

    def test_path_escape_and_external_job_are_rejected(self):
        task = self.ready()
        task_root = Path(task['task_job'])
        outside = self.root/'outside'
        outside.mkdir()
        (outside/'cards.json').write_text('{}', encoding='utf-8')
        with self.assertRaises(ValueError):
            job_store.resolve_job(self.root, outside)
        for relative in ('../../outside', str(outside), 'revisions/../r0001', ''):
            (task_root/'active.json').write_text(json.dumps({'schema':job_store.SCHEMA, 'revision_path':relative}), encoding='utf-8')
            with self.subTest(relative=relative), self.assertRaises(ValueError):
                job_store.resolve_job(self.root, task_root)

    def test_invalid_active_index_or_missing_revision_is_rejected(self):
        task = self.ready()
        root = Path(task['task_job'])
        for content in ('[]', '{not-json}', '{"schema":"unknown","revision_path":"revisions/r0001"}'):
            (root/'active.json').write_text(content, encoding='utf-8')
            with self.subTest(content=content), self.assertRaises(ValueError):
                job_store.resolve_job(self.root, root)
        (root/'active.json').write_text(json.dumps({'schema':job_store.SCHEMA,'revision_path':'revisions/r9999'}), encoding='utf-8')
        with self.assertRaises(FileNotFoundError):
            job_store.resolve_job(self.root, root)

    def test_physical_names_are_ascii_stable_and_do_not_collapse_distinct_tasks(self):
        self.assertEqual(job_store.task_slug('练习8'), 'exercise8')
        self.assertEqual(job_store.task_slug('DN80演示'), 'dn80-demo')
        self.assertEqual(job_store.task_slug('Project-01'), 'Project-01')
        self.assertTrue(job_store.task_slug('CON.txt').startswith('task-'))
        self.assertTrue(job_store.task_slug('管道对照任务').isascii())
        self.assertEqual(job_store.task_slug('管道对照任务'), job_store.task_slug('管道对照任务'))
        for bad in ('', ' ', '.', '..', None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                job_store.allocate_revision(self.root, bad)
        self.assertNotEqual(self.ready('A/B')['task_job'], self.ready('A:B')['task_job'])

    def test_revision_reservation_is_unique_under_concurrent_calls(self):
        # 预先初始化任务，测试重点是版本目录的原子预留，不依赖全局进程锁。
        self.ready()
        with ThreadPoolExecutor(max_workers=4) as pool:
            values = list(pool.map(lambda _: job_store.allocate_revision(self.root, '练习8'), range(8)))
        self.assertEqual(len({v['revision'] for v in values}), 8)
        self.assertTrue(all(v['task_job']==str(self.root/'jobs'/'exercise8') for v in values))


if __name__ == '__main__':
    unittest.main()
