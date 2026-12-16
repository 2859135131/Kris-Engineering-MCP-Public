"""原生ISODRAFT命令和文件来源回归；全部mock，不启动E3D或自制PDF。"""

import importlib.util
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile
from types import ModuleType
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]


class NativeIsodraftTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='e3d-native-isodraft-')
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.e3d = ModuleType('e3d')
        self.e3d.ROOT = self.work / 'e3d-mcp'
        self.e3d.ROOT.mkdir()
        self.e3d.ZONE = '/MCP-SANDBOX'
        self.e3d.SITE = '/SITE-PIPING-AREA01'
        self.e3d.DATABASE = 'PIPING/DESIGN-AREA01-A'
        self.e3d.RUNS = self.work/'runs'
        self.e3d.RUNS.mkdir()
        self.e3d.run = Mock(side_effect=self.native_run)
        dependency_patch = patch.dict(sys.modules, {'e3d': self.e3d})
        dependency_patch.start()
        self.addCleanup(dependency_patch.stop)
        spec = importlib.util.spec_from_file_location('native_isodraft_test_subject', ROOT/'native_isodraft.py')
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.options = self.work/'BASIC.MET-PDF'
        self.options.write_text('TEST ONLY - not loaded by a real application', encoding='ascii')
        self.module.OPTIONS_FILE = self.options
        self.native_mode = 'ok'

    def native_run(self, commands, **kwargs):
        """构造仅供格式回归的假产物；这些字节不会被交付为原生输出。"""
        self.assertEqual(kwargs['module'],'ISODRAFT')
        self.assertTrue(callable(kwargs['completion_check']))
        prefix = Path(re.search(r'^FILE PDF "([^"]+)" SINGLE$', commands, re.M)[1])
        transfer = Path(re.search(r'^TRANSFERFILE "([^"]+)"$', commands, re.M)[1])
        pipe = re.search(r'^DETAIL (\S+)$', commands, re.M)[1]
        if self.native_mode == 'exception':
            raise RuntimeError('fake native module error')
        if self.native_mode != 'missing_pdf':
            (prefix.parent/(prefix.name+'001.pdf')).write_bytes(b'%PDF-1.4\n'+b'X'*128+b'\n%%EOF\n')
        if self.native_mode != 'missing_txt':
            chunks=[pipe.lstrip('/')[i:i+13] for i in range(0,len(pipe.lstrip('/')),13)]
            text='   -6 '+chunks[0]+'\n'+''.join('   -1 '+chunk+'\n' for chunk in chunks[1:])
            data = text.encode('ascii')
            if self.native_mode == 'bom_txt':data=b'\xef\xbb\xbf'+data
            if self.native_mode == 'json_txt':data=b'{"not":"native"}'
            if self.native_mode == 'binary_txt':data=b'\x00NATIVE'
            if self.native_mode == 'other_pipe':data=b'-1 NATIVE TEST FIXTURE\nPIPE /OTHER\n'
            transfer.write_bytes(data)
        (prefix.parent/'isodraft-messages.txt').write_text('TEST ONLY '+pipe+'\nPlotted\n',encoding='ascii')
        self.assertEqual(kwargs['completion_check'](),self.native_mode not in ('missing_pdf','missing_txt','json_txt','binary_txt','other_pipe'))
        if self.native_mode.startswith('timeout'):
            log=self.e3d.RUNS/'fake-e3d.log'
            log.write_text('MCP_MODEL_OK\n' if self.native_mode!='timeout_no_marker' else 'incomplete\n',encoding='ascii')
            error=RuntimeError('fake session cleanup timed out')
            error.timed_out=True;error.log=log
            if self.native_mode=='timeout_no_plotted':(prefix.parent/'isodraft-messages.txt').write_text(pipe+'\nnot complete',encoding='ascii')
            raise error
        return 'MCP_NATIVE_ISODRAFT_DONE\n', self.work/'fake-session.log'

    def manifest(self, result):
        return json.loads(Path(result['manifest']).read_text(encoding='utf-8'))

    def test_builder_loads_vendor_options_and_overrides_output_after_it(self):
        folder=self.work/'export'
        body=self.module.build_commands('/MCP-EX8-100-B-1',folder)
        self.assertIn('!!setGlobalFormats()',body)
        self.assertLess(body.index('!!setGlobalFormats()'),body.index('$m "'))
        self.assertLess(body.index('$m "'),body.index('FILE PDF'))
        self.assertIn('FILE SET PDF NOVIEW NOCOMP BW BINDPAGES',body)
        self.assertIn('MARK DETAIL OFF\nMARK REVISION OFF\nMARK IGNORE ON\nREPEATABILITY OFF',body)
        self.assertNotIn('SAVEWORK',body)
        self.assertNotIn('ISODRAFTMODE',body)
        self.assertNotIn('\nEXIT',body)

    def test_names_are_fixed_exercise8_subset_and_cannot_inject_pml(self):
        for names in ([],['/MCP-OTHER'],['/MCP-EX8-100-B-1\nQUIT'],
                      ['/MCP-EX8-100-B-1','MCP-EX8-100-B-1'],['100-B-1'],[None], 'MCP-EX8-100-B-1'):
            with self.subTest(names=names),self.assertRaises(ValueError):
                self.module.export_exercise8(names=names)
        self.e3d.run.assert_not_called()

    def test_paths_with_space_unicode_or_pml_metacharacters_are_rejected(self):
        for suffix in ('has space','中文','x"\nQUIT','x%TEMP%','x|y','x$y'):
            with self.subTest(suffix=suffix),self.assertRaises(ValueError):
                self.module.export_exercise8(output_dir=self.work/suffix)
        self.e3d.run.assert_not_called()

    def test_missing_vendor_options_does_not_archive_prior_current(self):
        self.options.unlink()
        root=self.e3d.ROOT/'exports'/'exercise8'/'native'
        (root/'current').mkdir(parents=True)
        marker=root/'current'/'previous.txt'
        marker.write_text('preserve',encoding='ascii')
        with self.assertRaises(FileNotFoundError):self.module.export_exercise8()
        self.assertTrue(marker.exists())
        self.e3d.run.assert_not_called()

    def test_default_export_uses_ten_independent_native_sessions(self):
        result=self.module.export_exercise8()
        self.assertEqual(result['status'],'native_outputs_created')
        self.assertEqual(result['requested_pipes'],10)
        self.assertEqual(result['successful_pipes'],10)
        self.assertEqual(self.e3d.run.call_count,10)
        self.assertTrue(Path(result['folder']).is_relative_to(self.e3d.ROOT/'exports'/'exercise8'/'native'))
        manifest=self.manifest(result)
        self.assertTrue(manifest['native_export'])
        self.assertFalse(manifest['mcp_authored_pdf'])
        self.assertFalse(manifest['database_save_requested'])
        self.assertFalse(manifest['engineering_ready'])
        self.assertEqual(len(manifest['outputs']),10)
        self.assertEqual(len({x['txt']['path'] for x in manifest['outputs']}),10)

    def test_subset_is_normalized_and_preserves_native_pdf_filename(self):
        result=self.module.export_exercise8(names=['mcp-ex8-100-b-1'])
        item=result['outputs'][0]
        self.assertEqual(item['pipe'],'/MCP-EX8-100-B-1')
        self.assertEqual(item['pdf_files'][0]['name'],'MCP-EX8-100-B-1001.pdf')
        self.assertEqual(item['txt']['encoding'],'ASCII')
        self.assertEqual(item['txt']['format'],'E3D ISODRAFT native ASCII transfer / IDF')
        self.assertEqual(len(item['pdf_files'][0]['sha256']),64)
        self.assertFalse(item['warnings_reviewed'])

    def test_real_native_utf8_bom_and_continuation_shape_are_accepted(self):
        self.native_mode='bom_txt'
        result=self.module.export_exercise8(names=['MCP-EX8-100-B-1'])
        self.assertEqual(result['successful_pipes'],1)
        self.assertEqual(result['outputs'][0]['txt']['encoding'],'UTF-8 BOM + ASCII')

    def test_completed_native_timeout_requires_log_marker_and_plotted_message(self):
        self.native_mode='timeout_complete'
        result=self.module.export_exercise8(names=['MCP-EX8-100-B-1'])
        self.assertEqual(result['successful_pipes'],1)
        self.assertEqual(result['outputs'][0]['status'],'native_outputs_created_with_cleanup_warning')
        self.assertIn('cleanup_warning',result['outputs'][0])
        for mode in ('timeout_no_marker','timeout_no_plotted'):
            with self.subTest(mode=mode):
                self.native_mode=mode
                failed=self.module.export_exercise8(names=['MCP-EX8-100-B-1'])
                self.assertEqual(failed['successful_pipes'],0)

    def test_completion_callback_rejects_incomplete_pdf_footer_and_missing_messages(self):
        self.module.export_exercise8(names=['MCP-EX8-100-B-1'])
        commands=self.e3d.run.call_args[0][0]
        folder=Path(re.search(r'^TRANSFERFILE "([^"]+)"$',commands,re.M)[1]).parent
        pdf=next(folder.glob('*.pdf'))
        raw=pdf.read_bytes()
        pdf.write_bytes(raw.replace(b'%%EOF',b'BROKEN'))
        self.assertFalse(self.module._native_complete(folder,'/MCP-EX8-100-B-1'))
        pdf.write_bytes(raw)
        (folder/'isodraft-messages.txt').unlink()
        self.assertFalse(self.module._native_complete(folder,'/MCP-EX8-100-B-1'))

    def test_second_export_archives_inside_same_task_instead_of_new_top_level_job(self):
        first=self.module.export_exercise8(names=['MCP-EX8-100-B-1'])
        old_pdf=Path(first['outputs'][0]['pdf_files'][0]['path'])
        old_raw=old_pdf.read_bytes()
        second=self.module.export_exercise8(names=['MCP-EX8-100-B-1'])
        self.assertEqual(first['folder'],second['folder'])
        archived=Path(self.manifest(second)['previous_current_archived'])
        self.assertTrue(archived.is_relative_to(Path(second['folder']).parent/'history'))
        self.assertEqual((archived/'MCP-EX8-100-B-1'/old_pdf.name).read_bytes(),old_raw)
        self.assertTrue(Path(second['outputs'][0]['pdf_files'][0]['path']).exists())

    def test_natural_exit_without_plotted_or_message_is_not_success(self):
        for missing_message in (False, True):
            with self.subTest(missing_message=missing_message):
                def returned_without_plot(commands, **kwargs):
                    result=self.native_run(commands,**kwargs)
                    message=Path(re.search(r'^TRANSFERFILE "([^"]+)"$',commands,re.M)[1]).parent/'isodraft-messages.txt'
                    if missing_message:message.unlink()
                    else:message.write_text('/MCP-EX8-100-B-1\nERROR: drawing not plotted\n',encoding='ascii')
                    return result
                self.e3d.run.side_effect=returned_without_plot
                result=self.module.export_exercise8(names=['MCP-EX8-100-B-1'])
                self.assertEqual(result['successful_pipes'],0)
                self.assertEqual(result['status'],'native_output_needs_attention')
                self.assertIn('Plotted',result['outputs'][0]['error'])

    def test_history_manifest_relocates_only_tool_paths_and_keeps_native_bytes_and_hashes(self):
        first=self.module.export_exercise8(names=['MCP-EX8-100-B-1'])
        original=Path(first['manifest']).read_bytes()
        old=json.loads(original)
        records=old['outputs'][0]['pdf_files']+[old['outputs'][0]['txt'],old['outputs'][0]['native_message_file']]
        raw={record['name']:Path(record['path']).read_bytes() for record in records}
        second=self.module.export_exercise8(names=['MCP-EX8-80-A-11'])
        archived=Path(self.manifest(second)['previous_current_archived'])
        manifest=json.loads((archived/'manifest.json').read_text(encoding='utf-8'))
        self.assertEqual(manifest['archive_from']['folder'],first['folder'])
        self.assertEqual(manifest['archive_from']['original_manifest_sha256'],hashlib.sha256(original).hexdigest())
        item=manifest['outputs'][0]
        self.assertEqual(Path(item['folder']),archived/'MCP-EX8-100-B-1')
        for record in item['pdf_files']+[item['txt'],item['native_message_file']]:
            path=Path(record['path'])
            self.assertTrue(path.is_relative_to(archived))
            self.assertEqual(path.read_bytes(),raw[record['name']])
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(),record['sha256'])
        self.assertEqual(item['session_log'],old['outputs'][0]['session_log'])
        self.assertEqual(self.module.write_index(archived/'manifest.json'),str(archived/'index.html'))

    def test_nonempty_foreign_current_is_not_moved_or_overwritten(self):
        root=self.e3d.ROOT/'exports'/'foreign'
        current=root/'current';current.mkdir(parents=True)
        marker=current/'user-data.txt';marker.write_bytes(b'preserve user data')
        manifest=current/'manifest.json'
        for content in (None,b'not json',b'[]',b'{"schema":"other","native_export":true}',
                        b'{"schema":"e3d-native-isodraft/1","native_export":false}'):
            with self.subTest(content=content):
                if content is None:
                    if manifest.exists():manifest.unlink()
                else:manifest.write_bytes(content)
                with self.assertRaises(ValueError):self.module.export_exercise8(output_dir=root)
                self.assertEqual(marker.read_bytes(),b'preserve user data')
                self.assertFalse((root/'history').exists())
        self.e3d.run.assert_not_called()

    def test_export_root_requires_exports_subdirectory_and_rejects_current_history_or_workspace(self):
        exports=self.e3d.ROOT/'exports'
        invalid=(exports,self.e3d.ROOT,self.work/'other',
                 exports/'other-task'/'current',exports/'other-task'/'current'/'nested',
                 exports/'other-task'/'history'/'previous')
        for root in invalid:
            with self.subTest(root=root),self.assertRaises(ValueError):
                self.module.export_exercise8(output_dir=root)
        self.e3d.run.assert_not_called()
        valid=self.module.export_exercise8(output_dir=exports/'custom'/'native',names=['MCP-EX8-100-B-1'])
        self.assertEqual(valid['successful_pipes'],1)

    def test_exports_symlink_outside_mcp_is_rejected(self):
        external=self.work/'external-exports';external.mkdir()
        try:(self.e3d.ROOT/'exports').symlink_to(external,target_is_directory=True)
        except OSError:self.skipTest('当前Windows账户不能创建符号链接')
        with self.assertRaises(ValueError):self.module.export_exercise8()
        self.assertEqual(list(external.iterdir()),[])
        self.e3d.run.assert_not_called()

    def test_missing_pdf_or_txt_is_not_success_even_if_session_returns(self):
        for mode in ('missing_pdf','missing_txt'):
            with self.subTest(mode=mode):
                self.native_mode=mode
                result=self.module.export_exercise8(names=['MCP-EX8-100-B-1'])
                self.assertEqual(result['successful_pipes'],0)
                self.assertEqual(result['status'],'native_output_needs_attention')
                self.assertFalse(self.manifest(result)['complete'])

    def test_json_binary_or_unrelated_transfer_is_not_accepted_as_native_idf(self):
        for mode in ('json_txt','binary_txt','other_pipe'):
            with self.subTest(mode=mode):
                self.native_mode=mode
                result=self.module.export_exercise8(names=['MCP-EX8-100-B-1'])
                self.assertEqual(result['successful_pipes'],0)
                self.assertIn('error',result['outputs'][0])
                self.assertTrue(result['outputs'][0]['files_preserved'])

    def test_native_error_is_recorded_and_does_not_generate_fallback_pdf(self):
        self.native_mode='exception'
        result=self.module.export_exercise8(names=['MCP-EX8-100-B-1'])
        self.assertEqual(result['status'],'native_output_needs_attention')
        self.assertIn('fake native module error',result['outputs'][0]['error'])
        self.assertEqual(list(Path(result['folder']).rglob('*.pdf')),[])

    def test_navigation_links_native_artifacts_without_changing_their_bytes(self):
        result=self.module.export_exercise8(names=['MCP-EX8-100-B-1'])
        item=result['outputs'][0]
        records=item['pdf_files']+[item['txt'],item['native_message_file']]
        before={record['path']:Path(record['path']).read_bytes() for record in records}
        page=Path(result['navigation'])
        self.assertEqual(page,Path(result['folder'])/'index.html')
        html=page.read_text(encoding='utf-8')
        self.assertIn('本导航页由MCP生成',html)
        self.assertIn('不是CAESAR II已经完成校核的输入卡片',html)
        for record in records:
            self.assertIn('MCP-EX8-100-B-1/'+record['name'],html)
        self.module.write_index(result['manifest'])
        for record in records:
            raw=Path(record['path']).read_bytes()
            self.assertEqual(raw,before[record['path']])
            self.assertEqual(hashlib.sha256(raw).hexdigest(),record['sha256'])

    def test_navigation_shows_native_warnings_and_escapes_messages(self):
        result=self.module.export_exercise8(names=['MCP-EX8-100-B-1'])
        path=Path(result['manifest'])
        manifest=self.manifest(result)
        message=Path(manifest['outputs'][0]['native_message_file']['path'])
        message.write_text('(33:235) Warning: mixed specs\n(33:123) code\n(61:392) Cannot calculate bolts\nSubstituted Arial TrueType font\n<script>alert(1)</script>',encoding='ascii')
        manifest['outputs'][0]['native_message_file']=self.module._file_record(message)
        path.write_text(json.dumps(manifest),encoding='utf-8')
        html=Path(self.module.write_index(path)).read_text(encoding='utf-8')
        for text in ('多个管道等级','8字符','螺栓需求','替换为Arial','&lt;script&gt;'):
            self.assertIn(text,html)
        self.assertNotIn('<script>',html)

    def test_navigation_rejects_external_link_or_changed_native_artifact(self):
        result=self.module.export_exercise8(names=['MCP-EX8-100-B-1'])
        path=Path(result['manifest'])
        manifest=self.manifest(result)
        external=self.work/'outside.txt'
        external.write_text('outside',encoding='ascii')
        original=manifest['outputs'][0]['txt']
        manifest['outputs'][0]['txt']=self.module._file_record(external)
        path.write_text(json.dumps(manifest),encoding='utf-8')
        with self.assertRaises(ValueError):self.module.write_index(path)
        manifest['outputs'][0]['txt']=original
        path.write_text(json.dumps(manifest),encoding='utf-8')
        Path(original['path']).write_text('changed bytes',encoding='ascii')
        with self.assertRaises(ValueError):self.module.write_index(path)

    def test_current_symlink_outside_task_is_rejected_before_moving(self):
        root=self.e3d.ROOT/'exports'/'exercise8'/'native'
        root.mkdir(parents=True)
        external=self.work/'external';external.mkdir()
        try:(root/'current').symlink_to(external,target_is_directory=True)
        except OSError:self.skipTest('当前Windows账户不能创建符号链接')
        with self.assertRaises(ValueError):self.module.export_exercise8()
        self.assertTrue(external.is_dir())
        self.e3d.run.assert_not_called()


if __name__=='__main__':
    unittest.main()
