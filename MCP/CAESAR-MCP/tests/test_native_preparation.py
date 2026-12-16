"""执行修订、受控C2展开和初始CONTROLU；不调用厂商模块或修改真实案例。"""

from copy import deepcopy
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import struct
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import adapter
import job_store
import native_preparation as preparation
from tests.test_native_geometry import native_bytes, container, model
from tests.test_native_names import db_bytes


def zip_bytes(entries, compression=zipfile.ZIP_DEFLATED):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, 'w', compression=compression) as archive:
        for name, raw in entries:
            archive.writestr(name, raw)
    return stream.getvalue()


class PreparationFixture(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='caesar-file-preparation-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for change in (patch.object(adapter, 'ROOT', self.root), patch.dict(os.environ, {}, clear=False)):
            change.start(); self.addCleanup(change.stop)
        os.environ.pop('CAESAR_JOBS_DIR', None)
        self.context = job_store.allocate_revision(self.root, 'trial')
        self.job = Path(self.context['job'])
        self.payload = {'schema': 'caesar-network/2', **self.context, 'source_model': model(),
                        'conditions': {'/PIPE': {'pressure_mpa': 1.}}, 'restraints': [{'node': 10, 'type': 'ANC'}],
                        'native_import_verified': True, 'native_geometry_verified': True,
                        'analysis_complete': True, 'ready_for_engineering_use': True}
        (self.job / 'cards.json').write_text(json.dumps(self.payload), encoding='utf-8')
        (self.job / 'model.cii').write_bytes(b'prepared neutral input; not executed by these tests')
        job_store.activate_revision(self.job)
        self.a = native_bytes(); self.db = db_bytes()

    def snapshot(self, directory=None):
        return {path.name: path.read_bytes() for path in (directory or self.job).iterdir() if path.is_file()}

    def symlink(self, link, target):
        try:
            link.symlink_to(target)
        except OSError as exc:
            self.skipTest('当前系统不能创建测试符号链接：' + str(exc))


class ExecutionRevisionTests(PreparationFixture):
    def test_same_task_revision_copies_only_inputs_and_preserves_source_and_active(self):
        for name in preparation._PREPARED_NAMES:
            if name not in ('cards.json', 'model.cii'):
                (self.job / name).write_bytes((name + ' frozen input').encode('ascii'))
        (self.job / 'MODEL._A').write_bytes(self.a)
        (self.job / 'MODEL.c2db').write_bytes(self.db)
        # 同时存在的旧C2不参与选择，不得替换当前展开_A。
        (self.job / 'model.C2').write_bytes(b'old packed model must not be copied or parsed')
        forbidden = ['MODEL._B', 'MODEL._C', 'MODEL._E', 'MODEL._J', 'MODEL._P', 'MODEL._L',
                     'MODEL._1', 'MODEL._2', 'MODEL.NTXT', 'MODEL.WRN', 'MODEL.OUT', 'CONTROLU',
                     'analysis-process.json', 'analysis-proof.json', 'results.json', 'native-import.json',
                     'document-card-check.json', 'execution-preparation.json']
        for name in forbidden:
            (self.job / name).write_bytes(b'old execution artifact must stay in source')
        before = self.snapshot()
        active = self.job.parent.parent / 'active.json'; active_before = active.read_bytes()
        result = preparation.create_execution_revision(str(self.job))
        target = Path(result['job']); copied = self.snapshot(target)
        self.assertEqual(target, self.job.parent / 'r0002')
        self.assertEqual(result['task_job'], self.context['task_job'])
        self.assertTrue(result['prepared'])
        self.assertTrue(result['source_input_unchanged'])
        self.assertTrue(result['physical_input_unchanged'])
        self.assertFalse(result['active_revision_changed'])
        self.assertEqual(active.read_bytes(), active_before)
        self.assertEqual(self.snapshot(), before)
        self.assertTrue(all(name not in copied for name in forbidden + ['model.C2']))
        self.assertEqual(copied['MODEL._A'], self.a)
        self.assertEqual(copied['MODEL.c2db'], self.db)
        new_cards = json.loads(copied['cards.json'])
        self.assertEqual(new_cards['revision'], 'r0002')
        self.assertEqual(new_cards['job'], str(target))
        for key in ('source_model', 'conditions', 'restraints'):
            self.assertEqual(new_cards[key], self.payload[key])
        for key in ('native_import_verified', 'native_geometry_verified', 'analysis_complete', 'ready_for_engineering_use'):
            self.assertFalse(new_cards[key])
        self.assertEqual(Path(result['preparation_file']).name, 'native-preparation.json')
        self.assertEqual(json.loads(copied['native-preparation.json'])['schema'], preparation.SCHEMA)
        self.assertEqual(len(list((self.root / 'jobs').iterdir())), 1)

    def test_input_only_c2_can_be_retained_and_unpacked_without_other_files(self):
        packed = container(self.a) + container(self.db, b'MODEL.c2db')
        (self.job / 'model.C2').write_bytes(packed)
        result = preparation.create_execution_revision(str(self.job))
        target = Path(result['job'])
        self.assertEqual((target / 'model.C2').read_bytes(), packed)
        self.assertFalse((target / 'MODEL._A').exists())
        unpacked = preparation.unpack_native_model(str(target))
        self.assertEqual(unpacked['status'], 'native_inputs_unpacked')
        self.assertEqual((target / 'MODEL._A').read_bytes(), self.a)
        self.assertEqual((target / 'MODEL.c2db').read_bytes(), self.db)

    def test_packed_old_results_are_filtered_instead_of_copied_inside_c2(self):
        packed = container(self.a) + container(self.db, b'MODEL.c2db') + container(b'old case definition', b'MODEL._J')
        (self.job / 'model.C2').write_bytes(packed)
        result = preparation.create_execution_revision(str(self.job)); target = Path(result['job'])
        self.assertFalse((target / 'model.C2').exists())
        self.assertFalse((target / 'MODEL._J').exists())
        self.assertEqual((target / 'MODEL._A').read_bytes(), self.a)
        self.assertEqual(result['native_container']['excluded_members'], ['MODEL._J'])
        self.assertEqual(preparation.unpack_native_model(str(target))['status'], 'already_unpacked')

    def test_missing_native_input_fails_before_allocating_another_revision(self):
        with self.assertRaises(ValueError):
            preparation.create_execution_revision(str(self.job))
        self.assertEqual([path.name for path in self.job.parent.iterdir()], ['r0001'])

    def test_linked_prepared_input_is_rejected_before_allocation(self):
        outside = self.root / 'outside.txt'; outside.write_text('do not copy linked source', encoding='ascii')
        self.symlink(self.job / 'source.txt', outside)
        (self.job / 'MODEL._A').write_bytes(self.a)
        with self.assertRaises(ValueError):
            preparation.create_execution_revision(str(self.job))
        self.assertEqual([path.name for path in self.job.parent.iterdir()], ['r0001'])

    def test_source_change_during_copy_is_reported_and_never_activated(self):
        (self.job / 'MODEL._A').write_bytes(self.a)
        real = preparation._write_new
        def changed(path, raw):
            real(path, raw)
            if path.name == 'cards.json':
                (self.job / 'model.cii').write_bytes(b'external edit during preparation')
        with patch.object(preparation, '_write_new', side_effect=changed):
            result = preparation.create_execution_revision(str(self.job))
        self.assertEqual(result['status'], 'source_changed_during_preparation')
        self.assertFalse(result['prepared'])
        self.assertFalse(result['source_input_unchanged'])
        active = json.loads((self.job.parent.parent / 'active.json').read_text(encoding='utf-8'))
        self.assertEqual(active['revision'], 'r0001')

    def test_external_jobs_root_keeps_execution_revision_in_the_same_task(self):
        projects = self.root / 'external-projects'
        with patch.dict(os.environ, {'CAESAR_JOBS_DIR': str(projects)}):
            task = job_store.allocate_revision(self.root, 'case'); source = Path(task['job'])
            (source / 'cards.json').write_text(json.dumps(self.payload), encoding='utf-8')
            (source / 'model.cii').write_bytes(b'neutral input')
            (source / 'MODEL._A').write_bytes(self.a)
            result = preparation.create_execution_revision(str(source))
        self.assertEqual(Path(result['job']), projects / 'case' / 'revisions' / 'r0002')

    def test_legacy_job_is_not_silently_migrated_to_a_new_top_level_task(self):
        legacy = self.root / 'jobs' / 'legacy'; legacy.mkdir()
        (legacy / 'cards.json').write_text('{}', encoding='utf-8')
        with self.assertRaises(ValueError):
            preparation.create_execution_revision(str(legacy))


class NativeUnpackTests(PreparationFixture):
    def unpack(self, packed):
        (self.job / 'model.C2').write_bytes(packed)
        return preparation.unpack_native_model(str(self.job))

    def assert_rejected_without_output(self, packed):
        with self.assertRaises(ValueError):
            self.unpack(packed)
        self.assertFalse((self.job / 'MODEL._A').exists())
        self.assertFalse((self.job / 'MODEL.c2db').exists())

    def test_zip_crc_checked_members_are_filtered_without_extracting_old_outputs(self):
        packed = zip_bytes([('MODEL._A', self.a), ('MODEL.c2db', self.db), ('MODEL._B', b'old processing'),
                            ('MODEL.OUT', b'old results'), ('CONTROLU', b'old prefix')])
        result = self.unpack(packed)
        self.assertEqual(result['container'], 'zip')
        self.assertEqual((self.job / 'MODEL._A').read_bytes(), self.a)
        self.assertEqual((self.job / 'MODEL.c2db').read_bytes(), self.db)
        for name in ('MODEL._B', 'MODEL.OUT', 'CONTROLU'):
            self.assertFalse((self.job / name).exists())
        self.assertEqual((self.job / 'model.C2').read_bytes(), packed)

    def test_single_a_member_is_supported_without_inventing_a_database(self):
        result = self.unpack(container(self.a))
        self.assertIsNone(result['c2db'])
        self.assertFalse((self.job / 'MODEL.c2db').exists())

    def test_paths_devices_duplicate_names_and_foreign_native_prefix_are_rejected(self):
        for name in ('../MODEL._A', 'nested/MODEL._A', r'C:\MODEL._A', 'MODEL._A:stream', 'NUL', 'OTHER._A'):
            with self.subTest(name=name):
                self.assert_rejected_without_output(zip_bytes([('MODEL._A', self.a), (name, b'unsafe member')]))
        self.assert_rejected_without_output(zip_bytes([('MODEL._A', self.a), ('model._a', self.a)]))

    def test_zip_symlink_and_directory_entries_are_rejected(self):
        link = zipfile.ZipInfo('link'); link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        self.assert_rejected_without_output(zip_bytes([('MODEL._A', self.a), (link, b'outside')]))
        self.assert_rejected_without_output(zip_bytes([('MODEL._A', self.a), ('directory/', b'')]))

    def test_corrupt_zip_crc_and_custom_zlib_checksum_are_rejected(self):
        packed = bytearray(zip_bytes([('MODEL._A', self.a)], compression=zipfile.ZIP_STORED))
        name_length, extra_length = struct.unpack_from('<HH', packed, 26)
        packed[30 + name_length + extra_length + 100] ^= 1
        self.assert_rejected_without_output(bytes(packed))
        packed = bytearray(container(self.a)); packed[-1] ^= 1
        self.assert_rejected_without_output(bytes(packed))

    def test_oversize_members_and_total_volume_are_rejected_before_writes(self):
        packed = zip_bytes([('MODEL._A', self.a), ('MODEL.c2db', self.db)])
        with patch.object(preparation, 'MAX_MEMBER_BYTES', len(self.a) - 1):
            self.assert_rejected_without_output(packed)
        with patch.object(preparation, 'MAX_CONTAINER_BYTES', len(packed) + 1):
            self.assert_rejected_without_output(packed)

    def test_custom_duplicate_members_foreign_first_member_and_trailing_bytes_are_rejected(self):
        for packed in (container(self.a) + container(self.a, b'MODEL._A'),
                       container(self.a, b'OTHER._A'), container(self.a) + b'truncated header'):
            with self.subTest(size=len(packed)):
                self.assert_rejected_without_output(packed)

    def test_existing_a_only_returns_explicit_already_unpacked_without_writes(self):
        (self.job / 'MODEL._A').write_bytes(self.a)
        (self.job / 'MODEL.c2db').write_bytes(self.db)
        before = self.snapshot()
        result = preparation.unpack_native_model(str(self.job))
        self.assertEqual(result['status'], 'already_unpacked')
        self.assertEqual(result['extracted_members'], [])
        self.assertEqual(before, self.snapshot())

    def test_existing_a_and_c2_or_isolated_database_are_conflicts_not_overwrites(self):
        (self.job / 'MODEL._A').write_bytes(self.a)
        (self.job / 'model.C2').write_bytes(container(self.a))
        before = self.snapshot()
        with self.assertRaises(ValueError):
            preparation.unpack_native_model(str(self.job))
        self.assertEqual(before, self.snapshot())
        (self.job / 'MODEL._A').unlink()
        (self.job / 'MODEL.c2db').write_bytes(self.db)
        before = self.snapshot()
        with self.assertRaises(ValueError):
            preparation.unpack_native_model(str(self.job))
        self.assertEqual(before, self.snapshot())

    def test_changed_container_between_validation_and_writes_is_rejected(self):
        real = preparation._container_members
        def changed(raw):
            result = real(raw)
            (self.job / 'model.C2').write_bytes(container(self.a) + b'external change')
            return result
        with patch.object(preparation, '_container_members', side_effect=changed):
            self.assert_rejected_without_output(container(self.a))


class InitialControluTests(PreparationFixture):
    def test_exact_656_byte_header_uses_uppercase_model_and_zero_initial_fields(self):
        result = preparation.write_initial_controlu(str(self.job))
        raw = Path(result['path']).read_bytes()
        prefix = str(self.job / 'MODEL').upper()
        self.assertEqual(len(raw), 656)
        self.assertEqual(raw[:520].decode('utf-16-le').split('\x00', 1)[0], prefix)
        self.assertEqual(struct.unpack_from('<i', raw, 520)[0], len(prefix.encode('utf-16-le')) // 2)
        self.assertEqual(raw[524:], b'\0' * 132)
        self.assertEqual(result['sha256'], hashlib.sha256(raw).hexdigest())
        self.assertFalse(result['native_program_invoked'])

    def test_same_controlu_is_idempotent_and_other_content_cannot_be_overwritten(self):
        result = preparation.write_initial_controlu(str(self.job))
        path = Path(result['path']); before = path.read_bytes(); stamp = path.stat().st_mtime_ns
        self.assertEqual(preparation.write_initial_controlu(str(self.job))['status'], 'initial_controlu_already_present')
        self.assertEqual(path.stat().st_mtime_ns, stamp)
        self.assertEqual(path.read_bytes(), before)
        path.write_bytes(b'different original CONTROLU')
        with self.assertRaises(ValueError):
            preparation.write_initial_controlu(str(self.job))
        self.assertEqual(path.read_bytes(), b'different original CONTROLU')

    def test_non_bmp_path_uses_utf16_code_units_instead_of_python_character_count(self):
        child = self.job / 'brain-\U0001f9e0'; child.mkdir()
        (child / 'cards.json').write_text('{}', encoding='utf-8')
        result = preparation.write_initial_controlu(str(child))
        self.assertEqual(result['utf16_code_units'], len(result['prefix']) + 1)
        self.assertEqual(struct.unpack_from('<i', Path(result['path']).read_bytes(), 520)[0], result['utf16_code_units'])

    def test_utf16_prefix_at_or_over_260_units_is_rejected_before_any_file_access(self):
        base_units = len(str(self.job / 'MODEL').encode('utf-16-le')) // 2
        long_path = self.job / ('\U0001f9e0' * ((260 - base_units) // 2 + 1))
        self.assertLess(len(str(long_path / 'MODEL')), 260)
        with patch.object(adapter, 'job_path', return_value=long_path):
            with self.assertRaises(ValueError):
                preparation.write_initial_controlu(str(self.job))
        self.assertFalse((self.job / 'CONTROLU').exists())

    def test_controlu_symlink_is_rejected_without_touching_its_target(self):
        outside = self.root / 'outside-control'; outside.write_bytes(b'preserve original target')
        self.symlink(self.job / 'CONTROLU', outside)
        with self.assertRaises(ValueError):
            preparation.write_initial_controlu(str(self.job))
        self.assertEqual(outside.read_bytes(), b'preserve original target')


if __name__ == '__main__':
    unittest.main()
