"""诊断与修复契约：缺条件不猜值，旧计划及未适配项在写卡前拒绝。"""

from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import todo_diagnostics as todos


class TodoDiagnosisTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='todo-diagnosis-')
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name)
        self.payload = {'document_input': True}
        (self.path / 'cards.json').write_text(json.dumps(self.payload), encoding='utf-8')
        self.items = [
            {'severity': 'error', 'location': '全模型执行参数 / liberal_allowable',
             'issue': '原文值1，原生回读0。', 'action': '重新写卡', 'evidence': {}},
            {'severity': 'warning', 'location': '单元1 / corrosion_mm',
             'issue': '均未提供，采用内置试算假设。', 'action': '补充条件', 'evidence': {'field': 'corrosion_mm'}},
            {'severity': 'warning', 'location': '单元1 / thermal_expansion_per_c',
             'issue': '采用trial_default：1.2e-5', 'action': '核对材料', 'evidence': {}},
            {'severity': 'error', 'location': '规范版本 / code_edition',
             'issue': '2020与2016不同', 'action': '核对版本', 'evidence': {}},
        ]
        self.rows = [{'location': '全模型执行参数', 'field': 'liberal_allowable',
                      'source_value': 1.0, 'actual_value': 0.0, 'status': 'native_mismatch'}]
        self.data = {'revision': 'r0005', 'source': {'verified': True},
                     'module1': {'rows': self.rows, 'counts': {'native_mismatch': 1}},
                     'module2': {'items': self.items}, 'fingerprints': {'cards.json': 'initial'}}
        self.path_patch = patch('adapter.job_path', return_value=self.path)
        self.read_patch = patch('report_data.collect_report_data', side_effect=lambda path: deepcopy(self.data))
        self.path_patch.start()
        self.read_patch.start()
        self.addCleanup(self.path_patch.stop)
        self.addCleanup(self.read_patch.stop)

    def test_every_item_preserved_with_real_routes_and_material_exception(self):
        original = deepcopy(self.items)
        output = todos.annotate_todos(self.items, self.rows, self.payload)
        self.assertEqual(self.items, original)
        self.assertEqual(len(output), 4)
        self.assertEqual([x['todo_id'] for x in output], ['M2-001', 'M2-002', 'M2-003', 'M2-004'])
        self.assertEqual(output[0]['write_arguments'], {'execution_overrides': {'liberal_allowable': 1.0}})
        self.assertEqual(output[1]['required_input']['argument_path'], 'element_overrides.1.conditions.corrosion_mm')
        self.assertIsNone(output[1]['write_arguments'])
        self.assertEqual(output[2]['repair_status'], 'material_library_review')
        self.assertIsNone(output[2]['write_tool'])
        self.assertEqual(output[3]['repair_status'], 'version_incompatible')

    def test_readonly_pagination_keeps_full_plan_and_counts(self):
        before = list(self.path.iterdir())
        first = todos.diagnose_todos('example', limit=1)
        second = todos.diagnose_todos('example', offset=1, limit=1)
        self.assertEqual(list(self.path.iterdir()), before)
        self.assertEqual(first['total'], 4)
        self.assertEqual(first['next_offset'], 1)
        self.assertEqual(first['diagnosis_id'], second['diagnosis_id'])
        self.assertEqual(first['source_restore_plan'], second['source_restore_plan'])
        self.assertEqual(sum(first['summary'].values()), 4)

    def test_unverified_source_or_network_never_produces_restore_plan(self):
        self.data['source']['verified'] = False
        self.assertEqual(todos.diagnose_todos('example')['source_restore_plan'], [])
        self.data['source']['verified'] = True
        (self.path / 'cards.json').write_text('{"document_input":false}', encoding='utf-8')
        self.assertEqual(todos.diagnose_todos('example')['source_restore_plan'], [])

    def test_ambient_cannot_be_restored_separately_from_condition(self):
        self.items[0]['location'] = '全模型执行参数 / ambient_f'
        self.rows[0].update(field='ambient_f', source_value=70.0, actual_value=86.0, status='prepared_mismatch')
        result = todos.diagnose_todos('example')
        self.assertEqual(result['source_restore_plan'], [])
        self.assertEqual(result['items'][0]['repair_status'], 'requires_user_data')
        self.assertIn('唯一来源', result['items'][0]['diagnosis'])

    def test_absent_native_version_is_unverified_instead_of_claimed_version_mismatch(self):
        row={'location':'规范版本','field':'code_edition','source_value':['B31.3-2016'],
             'actual_value':None,'status':'missing'}
        item={'location':'规范版本 / code_edition','issue':'尚无本次回显','action':'核对','evidence':{}}
        output=todos.annotate_todos([item],[row],self.payload)[0]
        self.assertEqual(output['repair_status'],'native_verification_required')
        self.assertFalse(output['automatic_repair'])

    def test_unspecified_execution_default_is_not_a_claimed_source_difference(self):
        row = {'location': '全模型执行参数', 'field': 'print_properties',
               'source_value': None, 'source_present': False,
               'actual_value': 0., 'status': 'unverified'}
        item = {'location': '全模型执行参数 / print_properties',
                'issue': '原文未明确提供，writer采用默认值0', 'action': '核对', 'evidence': {}}
        output = todos.annotate_todos([item], [row], self.payload)[0]
        self.assertIn('原文未给出', output['diagnosis'])
        self.assertNotIn('与原文不同', output['diagnosis'])
        self.assertFalse(output['automatic_repair'])
        self.assertIsNone(output['write_arguments'])

    def test_raw_execution_difference_uses_existing_mapping_without_duplicate_plan(self):
        self.items.append({'location': '源配置回显 / EXECUTION CONTROL PARAMETERS[99]',
                           'issue': '原文与原生不一致', 'action': '核对', 'evidence': {}})
        self.rows.append({'location': '源配置回显', 'field': 'EXECUTION CONTROL PARAMETERS[99]',
                          'source_value': '    Liberal Allowable Flag ..... 1.000 ',
                          'actual_value': '    Liberal Allowable Flag ..... .000 ', 'status': 'native_mismatch'})
        result = todos.diagnose_todos('example')
        self.assertEqual(len(result['source_restore_plan']), 1)
        item = result['items'][-1]
        self.assertEqual(item['repair_status'], 'source_restore_available')
        self.assertEqual(item['write_arguments'], {'execution_overrides': {'liberal_allowable': 1.0}})
        self.assertFalse(item['automatic_repair'])

    def test_selected_source_restore_calls_writer_once_with_bound_parent(self):
        plan = todos.diagnose_todos('example')
        issue_id = plan['source_restore_plan'][0]['issue_id']
        with patch('document_workflow.update_document_cards', return_value={'job': 'new_revision'}) as writer:
            result = todos.repair_document_todos('example', plan['diagnosis_id'], [issue_id], False)
        writer.assert_called_once_with(str(self.path), execution_overrides={'liberal_allowable': 1.0}, import_native=False)
        self.assertFalse(result['todo_repair']['analysis_complete'])
        self.assertEqual(result['todo_repair']['parent_job'], str(self.path))

    def test_stale_and_mixed_unsupported_requests_do_not_write(self):
        plan = todos.diagnose_todos('example')
        issue_id = plan['source_restore_plan'][0]['issue_id']
        with patch('document_workflow.update_document_cards') as writer:
            with self.assertRaisesRegex(ValueError, '没有已验证'):
                todos.repair_document_todos('example', plan['diagnosis_id'], [issue_id, plan['items'][1]['issue_id']])
            self.data['fingerprints']['MODEL.OUT'] = 'changed-evidence'
            with self.assertRaisesRegex(ValueError, '过期'):
                todos.repair_document_todos('example', plan['diagnosis_id'], [issue_id])
            writer.assert_not_called()

    def test_invalid_pagination_and_duplicate_ids_reject(self):
        for kwargs in ({'offset': True}, {'offset': -1}, {'limit': 0}, {'limit': 501}, {'limit': 2.5}):
            with self.assertRaises(ValueError):
                todos.diagnose_todos('example', **kwargs)
        plan = todos.diagnose_todos('example')
        issue_id = plan['source_restore_plan'][0]['issue_id']
        with self.assertRaises(ValueError):
            todos.repair_document_todos('example', plan['diagnosis_id'], [issue_id, issue_id])


class TodoCollectorIntegrationTests(unittest.TestCase):
    def test_actual_source_and_cii_fingerprints_invalidate_plan_before_writer(self):
        import adapter
        import document_workflow as workflow
        from tests.test_document_input import FIRST, listing
        with tempfile.TemporaryDirectory(prefix='todo-collector-') as directory:
            root = Path(directory)
            source = root / 'source.txt'
            source.write_text(listing(FIRST + 'RESTRAINTS\nNode 10 ANC\n')
                              + 'EXECUTION CONTROL PARAMETERS\nLiberal Allowable Flag ..... 1.000\n', encoding='utf-8')
            with patch.object(adapter, 'ROOT', root):
                first = workflow.create_from_document(str(source), import_native=False, task_name='one-task')
                second = workflow.update_document_cards(first['job'], execution_overrides={'liberal_allowable': 0}, import_native=False)
                job = Path(second['job'])
                snapshot = {str(p.relative_to(root)): p.read_bytes() for p in root.rglob('*') if p.is_file()}
                plan = todos.diagnose_todos(second['job'])
                self.assertEqual(len(plan['source_restore_plan']), 1)
                self.assertEqual(snapshot, {str(p.relative_to(root)): p.read_bytes() for p in root.rglob('*') if p.is_file()})
                issue_id = plan['source_restore_plan'][0]['issue_id']
                cii = job / 'model.cii'
                raw = cii.read_bytes()
                cii.write_bytes(raw + b'\n')
                with patch('document_workflow.update_document_cards') as writer:
                    with self.assertRaisesRegex(ValueError, '过期'):
                        todos.repair_document_todos(second['job'], plan['diagnosis_id'], [issue_id])
                    writer.assert_not_called()
                cii.write_bytes(raw)
                self.assertEqual(todos.diagnose_todos(second['job'])['diagnosis_id'], plan['diagnosis_id'])
                (job / 'source.txt').write_text('altered source', encoding='utf-8')
                changed = todos.diagnose_todos(second['job'])
                self.assertFalse(changed['source_verified'])
                self.assertEqual(changed['source_restore_plan'], [])


if __name__ == '__main__':
    unittest.main()
