"""普通作业定位事务：只用临时双锁与假winreg，绝不读取或修改当前注册表。"""

from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import adapter
import native_job_context as context
import native_operations


class FakeKey:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeRegistry:
    HKEY_CURRENT_USER = 'fake-hkcu'
    KEY_QUERY_VALUE, KEY_SET_VALUE = 1, 2
    REG_SZ, REG_EXPAND_SZ, REG_DWORD = 1, 2, 4

    def __init__(self):
        self.values = {'Default Data Path': ('C:\\previous\\data\\', self.REG_EXPAND_SZ),
                       'JobName': ('PREVIOUS', self.REG_SZ),
                       'Unrelated CFG value': ('do not touch', self.REG_SZ)}
        self.calls = []
        self.before_set = None
        self.after_set = None
        self.key_exists = True
        self.CreateKey = Mock(side_effect=AssertionError('不能创建注册表key'))

    def OpenKey(self, hive, key, reserved, access):
        self.calls.append(('open', hive, key, reserved, access))
        if not self.key_exists:
            raise FileNotFoundError('fake existing key missing')
        return FakeKey()

    def QueryValueEx(self, key, name):
        self.calls.append(('query', name))
        if name not in self.values:
            raise FileNotFoundError('fake existing value missing: ' + name)
        return self.values[name]

    def SetValueEx(self, key, name, reserved, kind, value):
        self.calls.append(('set', name, kind, value))
        if self.before_set:
            self.before_set(name, kind, value)
        self.values[name] = (value, kind)
        if self.after_set:
            self.after_set(name, kind, value)


class NativeJobContextTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='caesar-job-context-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.job = self.root / 'jobs' / 'case' / 'revisions' / 'r0001'
        self.job.mkdir(parents=True)
        (self.job / 'cards.json').write_text('{}', encoding='utf-8')
        for change in (patch.object(adapter, 'ROOT', self.root), patch.dict('os.environ', {}, clear=False)):
            change.start()
            self.addCleanup(change.stop)
        import os
        os.environ.pop('CAESAR_JOBS_DIR', None)
        self.lease = native_operations.acquire(self.job, 'native_analysis')
        self.addCleanup(native_operations.release, self.lease)
        self.registry = FakeRegistry()
        change = patch.object(context, 'winreg', self.registry)
        change.start()
        self.addCleanup(change.stop)
        self.original = deepcopy(self.registry.values)

    def activate(self, directory=None, **kwargs):
        return context.activate(self.job if directory is None else directory, self.lease, **kwargs)

    def sets(self):
        return [row for row in self.registry.calls if row[0] == 'set']

    def assert_lease_held(self):
        for key in ('root_lock', 'job_lock'):
            self.assertEqual(json.loads(Path(self.lease[key]).read_text(encoding='utf-8'))['token'], self.lease['token'])

    def test_activate_is_explicit_and_serializable_and_restore_preserves_types(self):
        transaction = self.activate()
        self.assertEqual(transaction['status'], 'active')
        self.assertFalse(transaction['manual_recovery_required'])
        self.assertEqual(self.registry.values['Default Data Path'], (str(self.job) + '\\', self.registry.REG_EXPAND_SZ))
        self.assertEqual(self.registry.values['JobName'], ('MODEL', self.registry.REG_SZ))
        self.assertEqual(self.registry.values['Unrelated CFG value'], self.original['Unrelated CFG value'])
        self.assertEqual({row[1] for row in self.sets()}, set(context.VALUE_NAMES))
        self.assertEqual(self.registry.calls[0], ('open', self.registry.HKEY_CURRENT_USER, context.REGISTRY_KEY, 0, 3))
        self.registry.CreateKey.assert_not_called()
        self.assert_lease_held()
        # 可跨poll持久化，退出前不会因with作用域结束自动恢复。
        transaction = json.loads(json.dumps(transaction))
        restored = context.restore(transaction)
        self.assertEqual(restored['status'], 'restored')
        self.assertFalse(restored['manual_recovery_required'])
        self.assertEqual(restored['original_values'], transaction['original_values'])
        self.assertEqual(self.registry.values, self.original)
        self.assert_lease_held()
        before = len(self.registry.calls)
        self.assertEqual(context.restore(restored), restored)
        self.assertEqual(len(self.registry.calls), before)

    def test_denied_registry_handle_is_distinguished_from_compiler_failure(self):
        with patch.object(self.registry, 'OpenKey', side_effect=PermissionError('access denied')):
            with self.assertRaises(context.NativeJobContextError) as raised:
                self.activate()
        transaction = raised.exception.transaction
        self.assertEqual(transaction['failure_kind'], 'job_context_access_denied')
        self.assertEqual(transaction['status'], 'activation_failed')
        self.assertIn('不是桥接编译失败', str(raised.exception))
        self.assertFalse(transaction['manual_recovery_required'])
        self.assertEqual(self.sets(), [])
        self.assertEqual(self.registry.values, self.original)
        self.assertEqual(context.restore(transaction), transaction)
        self.assert_lease_held()

    def test_access_check_only_opens_existing_key_and_never_sets_or_creates_values(self):
        result = context.check_access()
        self.assertTrue(result['available'])
        self.assertFalse(result['registry_write_attempted'])
        self.assertEqual(self.registry.values, self.original)
        self.assertEqual(len(self.registry.calls), 1)
        self.assertEqual(self.sets(), [])
        self.registry.CreateKey.assert_not_called()

    def test_access_check_reports_denied_missing_and_non_windows_separately(self):
        with patch.object(self.registry, 'OpenKey', side_effect=PermissionError('denied')):
            self.assertEqual(context.check_access()['status'], 'job_context_access_denied')
        self.registry.key_exists = False
        self.assertEqual(context.check_access()['status'], 'job_context_access_unavailable')
        with patch.object(context, 'winreg', None):
            self.assertEqual(context.check_access()['status'], 'unsupported')
        self.assertEqual(self.sets(), [])

    def test_internal_execution_directory_is_allowed_but_external_runs_is_not(self):
        internal = self.job / 'runs' / 'isolated'
        internal.mkdir(parents=True)
        transaction = self.activate(internal)
        self.assertEqual(transaction['job_directory'], str(internal))
        self.assertEqual(context.restore(transaction)['status'], 'restored')
        external = self.root / 'runs' / 'isolated'
        external.mkdir(parents=True)
        before = len(self.registry.calls)
        with self.assertRaises(context.NativeJobContextError) as raised:
            self.activate(external)
        self.assertEqual(raised.exception.transaction['status'], 'unsupported')
        self.assertEqual(len(self.registry.calls), before)

    def test_invalid_directories_and_stems_never_open_the_registry(self):
        file = self.job / 'not-a-directory'
        file.write_text('fixture', encoding='utf-8')
        for directory in ('relative', self.job / 'missing', file, self.job / '..' / self.job.name):
            with self.subTest(directory=directory), self.assertRaises(context.NativeJobContextError):
                self.activate(directory)
        for stem in ('model', 'MODEL.C2', '..', '', None):
            with self.subTest(stem=stem), self.assertRaises(context.NativeJobContextError):
                self.activate(stem=stem)
        self.assertEqual(self.registry.calls, [])

    def test_directory_links_are_rejected_even_when_the_target_is_inside_the_job(self):
        real = self.job / 'real'
        real.mkdir()
        linked = self.job / 'linked'
        try:
            linked.symlink_to(real, target_is_directory=True)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f'当前环境不能建立目录符号链接：{exc}')
        for directory in (linked, linked / 'child'):
            (real / 'child').mkdir(exist_ok=True)
            with self.subTest(directory=directory), self.assertRaises(context.NativeJobContextError):
                self.activate(directory)
        self.assertEqual(self.registry.calls, [])

    def test_missing_forged_or_changed_dual_lease_is_rejected_before_registry_access(self):
        for change in ({}, {**self.lease, 'token': 'wrong-owner'},
                       {**self.lease, 'root_lock': str(self.job / 'fake-root-lock')}):
            with self.subTest(lease=change), self.assertRaises(context.NativeJobContextError):
                context.activate(self.job, change)
        owner = Path(self.lease['job_lock'])
        owner.write_text('{"token":"another-owner"}', encoding='utf-8')
        with self.assertRaises(context.NativeJobContextError):
            self.activate()
        self.assertEqual(self.registry.calls, [])

    def test_symbolic_link_cannot_impersonate_an_owned_lock_file(self):
        lock = Path(self.lease['root_lock'])
        copy = self.root / 'lock-copy.json'
        copy.write_bytes(lock.read_bytes())
        lock.unlink()
        try:
            lock.symlink_to(copy)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(f'当前环境不能建立文件符号链接：{exc}')
        with self.assertRaises(context.NativeJobContextError):
            self.activate()
        self.assertEqual(self.registry.calls, [])

    def test_missing_key_or_either_value_is_unsupported_without_creating_anything(self):
        for missing in ('key', *context.VALUE_NAMES):
            with self.subTest(missing=missing):
                self.registry.values = deepcopy(self.original)
                self.registry.key_exists = missing != 'key'
                if missing != 'key':
                    self.registry.values.pop(missing)
                with self.assertRaises(context.NativeJobContextError) as raised:
                    self.activate()
                self.assertEqual(raised.exception.transaction['status'], 'unsupported')
                self.assertFalse(raised.exception.manual_recovery_required)
                json.dumps(raised.exception.transaction)
        self.assertEqual(self.sets(), [])
        self.registry.CreateKey.assert_not_called()

    def test_nonstring_registry_values_and_unknown_types_are_unsupported(self):
        for value in ((2, self.registry.REG_DWORD), (b'bytes', 3), ('string', self.registry.REG_DWORD)):
            with self.subTest(value=value):
                self.registry.values['JobName'] = value
                with self.assertRaises(context.NativeJobContextError) as raised:
                    self.activate()
                self.assertEqual(raised.exception.transaction['status'], 'unsupported')
                json.dumps(raised.exception.transaction)
        self.assertEqual(self.sets(), [])

    def test_absent_winreg_is_explicitly_unsupported(self):
        with patch.object(context, 'winreg', None):
            with self.assertRaises(context.NativeJobContextError) as raised:
                self.activate()
        self.assertEqual(raised.exception.transaction['status'], 'unsupported')
        self.assertFalse(raised.exception.manual_recovery_required)

    def test_second_write_failure_rolls_back_only_our_first_write_and_keeps_lease(self):
        def fail_jobname(name, kind, value):
            if name == 'JobName':
                raise OSError('fake JobName write failed')

        self.registry.before_set = fail_jobname
        with self.assertRaises(context.NativeJobContextError) as raised:
            self.activate()
        transaction = raised.exception.transaction
        self.assertEqual(transaction['status'], 'activation_failed')
        self.assertEqual(transaction['restoration_status'], 'restored')
        self.assertFalse(raised.exception.manual_recovery_required)
        self.assertEqual(self.registry.values, self.original)
        self.assertEqual(transaction['written_values'], ['Default Data Path'])
        self.assertEqual(set(transaction['original_values']), set(context.VALUE_NAMES))
        self.assert_lease_held()

    def test_write_that_raises_after_modifying_a_value_can_be_owned_and_rolled_back(self):
        def fail_after_write(name, kind, value):
            if name == 'JobName' and value == 'MODEL':
                raise OSError('fake write returned an error after modification')

        self.registry.after_set = fail_after_write
        with self.assertRaises(context.NativeJobContextError) as raised:
            self.activate()
        self.assertFalse(raised.exception.manual_recovery_required)
        self.assertEqual(self.registry.values, self.original)

    def test_readback_conflict_never_overwrites_the_external_value(self):
        def replace_after_write(name, kind, value):
            if name == 'Default Data Path':
                self.registry.values[name] = ('external-user-path', kind)

        self.registry.after_set = replace_after_write
        with self.assertRaises(context.NativeJobContextError) as raised:
            self.activate()
        self.assertTrue(raised.exception.manual_recovery_required)
        self.assertEqual(raised.exception.transaction['status'], 'manual_recovery_required')
        self.assertEqual(self.registry.values['Default Data Path'][0], 'external-user-path')
        self.assertEqual(self.registry.values['JobName'], self.original['JobName'])
        self.assertEqual(len(self.sets()), 1)
        json.dumps(raised.exception.transaction)

    def test_activation_rollback_failure_preserves_complete_recovery_credentials(self):
        def fail(name, kind, value):
            if name == 'JobName' or (name == 'Default Data Path' and value == self.original[name][0]):
                raise OSError('fake cannot write or roll back')

        self.registry.before_set = fail
        with self.assertRaises(context.NativeJobContextError) as raised:
            self.activate()
        transaction = raised.exception.transaction
        self.assertTrue(raised.exception.manual_recovery_required)
        self.assertEqual(transaction['original_values']['Default Data Path']['value'], self.original['Default Data Path'][0])
        self.assertEqual(transaction['conflicting_values'], ['Default Data Path'])
        self.assert_lease_held()

    def test_lost_lease_during_activation_does_not_roll_back_under_a_new_owner(self):
        lock = Path(self.lease['root_lock'])

        def replace_owner(name, kind, value):
            if name == 'Default Data Path':
                lock.write_text('{"token":"external-operation"}', encoding='utf-8')

        self.registry.after_set = replace_owner
        with self.assertRaises(context.NativeJobContextError) as raised:
            self.activate()
        self.assertTrue(raised.exception.manual_recovery_required)
        self.assertEqual(len(self.sets()), 1)
        self.assertEqual(self.registry.values['Default Data Path'][0], str(self.job) + '\\')
        self.assertEqual(self.registry.values['JobName'], self.original['JobName'])
        self.assertEqual(lock.read_text(encoding='utf-8'), '{"token":"external-operation"}')

    def test_restore_compares_both_values_before_any_write(self):
        for changed in context.VALUE_NAMES:
            with self.subTest(changed=changed):
                self.registry.values = deepcopy(self.original)
                transaction = self.activate()
                self.registry.values[changed] = ('external-user-change', self.registry.REG_SZ)
                before = len(self.sets())
                restored = context.restore(transaction)
                self.assertEqual(restored['status'], 'manual_recovery_required')
                self.assertTrue(restored['manual_recovery_required'])
                self.assertEqual(len(self.sets()), before)
                self.assertEqual(restored['original_values'], transaction['original_values'])
                self.assertEqual(restored['installed_values'], transaction['installed_values'])

    def test_restore_rejects_lost_lease_and_does_not_touch_registry_or_foreign_lock(self):
        transaction = self.activate()
        lock = Path(self.lease['root_lock'])
        lock.write_text('{"token":"foreign-operation"}', encoding='utf-8')
        before = len(self.registry.calls)
        result = context.restore(transaction)
        self.assertEqual(result['status'], 'manual_recovery_required')
        self.assertEqual(len(self.registry.calls), before)
        self.assertEqual(lock.read_text(encoding='utf-8'), '{"token":"foreign-operation"}')

    def test_restore_failure_is_manual_recovery_without_claiming_clean(self):
        transaction = self.activate()
        self.registry.before_set = lambda *args: (_ for _ in ()).throw(OSError('fake restore denied'))
        restored = context.restore(transaction)
        self.assertEqual(restored['status'], 'manual_recovery_required')
        self.assertTrue(restored['manual_recovery_required'])
        self.assertEqual(restored['original_values'], transaction['original_values'])
        self.assert_lease_held()

    def test_external_edit_during_restore_is_preserved_and_partial_restore_is_reported(self):
        transaction = self.activate()

        def external_edit(name, kind, value):
            if name == 'JobName' and value == self.original[name][0]:
                self.registry.values['Default Data Path'] = ('external-path-during-restore', self.registry.REG_SZ)

        self.registry.after_set = external_edit
        result = context.restore(transaction)
        self.assertEqual(result['status'], 'manual_recovery_required')
        self.assertEqual(result['restored_values'], ['JobName'])
        self.assertEqual(self.registry.values['JobName'], self.original['JobName'])
        self.assertEqual(self.registry.values['Default Data Path'][0], 'external-path-during-restore')
        self.assertEqual(result['conflicting_values'], ['Default Data Path'])

    def test_restore_value_type_change_is_a_conflict_even_if_text_still_matches(self):
        transaction = self.activate()
        self.registry.values['JobName'] = ('MODEL', self.registry.REG_DWORD)
        before = len(self.sets())
        result = context.restore(transaction)
        self.assertEqual(result['status'], 'manual_recovery_required')
        self.assertEqual(len(self.sets()), before)

    def test_tampered_registry_scope_or_targets_do_not_write(self):
        transaction = self.activate()
        for field, value in (('registry_key', 'Software\\Other'), ('stem', 'OTHER')):
            forged = {**transaction, field: value}
            before = len(self.sets())
            result = context.restore(forged)
            self.assertEqual(result['status'], 'manual_recovery_required')
            self.assertEqual(len(self.sets()), before)
        forged = deepcopy(transaction)
        forged['installed_values']['JobName']['value'] = 'OTHER'
        before = len(self.sets())
        self.assertEqual(context.restore(forged)['status'], 'manual_recovery_required')
        self.assertEqual(len(self.sets()), before)


if __name__ == '__main__':
    unittest.main()
