"""编译原生XML桥，验证JSON/锁/文件守卫和本进程内存ABI；不加载厂商代码。"""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
COMPILER = Path('C:/Windows/Microsoft.NET/Framework/v4.0.30319/csc.exe')
REGISTRY_KEY = r'Software\Intergraph CAS\CAESAR II\11.00\Settings'


@unittest.skipUnless(os.name == 'nt' and COMPILER.is_file(), '仅Windows本机.NET Framework托管编译测试。')
class NativeXmlManagedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        (ROOT/'tmp').mkdir(exist_ok=True)
        cls.temporary = tempfile.TemporaryDirectory(prefix='xml-managed-', dir=ROOT/'tmp')
        cls.root = Path(cls.temporary.name)
        cls.executable = cls.root/'xml-worker.exe'
        compiled = subprocess.run([str(COMPILER), '/nologo', '/platform:x86', '/target:exe',
                                   '/reference:System.Web.Extensions.dll', f'/out:{cls.executable}',
                                   str(ROOT/'native_bridge/xml_export_worker.cs')], capture_output=True, timeout=30)
        if compiled.returncode:
            raise AssertionError(compiled.stdout.decode(errors='replace')+compiled.stderr.decode(errors='replace'))
        # 只反射并运行自有buffer helper，核验确切槽数/数据/边界，绝不调用LoadLibrary/DRVOUT。
        host = cls.root/'abi-check.cs'
        host.write_text(r'''
using System;using System.IO;using System.Collections.Generic;using System.Reflection;using System.Runtime.InteropServices;
class BufferCheck {
 static void Need(bool value,string message){if(!value)throw new Exception(message);}
 static int Main(string[] args){var pointers=new List<IntPtr>();try{
  var type=Assembly.LoadFrom(args[0]).GetType("XmlExportWorker",true);var flags=BindingFlags.Static|BindingFlags.NonPublic;
  if(args.Length>1){
   string folder=args[1];Directory.CreateDirectory(folder);string originalDll=Path.Combine(folder,"StressIsoProject.dll");File.WriteAllText(originalDll,"managed-test-original-dll");
   type.GetField("dll",flags).SetValue(null,originalDll);string[] copies={Path.Combine(folder,"MODEL._P"),Path.Combine(folder,"Caesar.cfg"),Path.Combine(folder,"ENGLISH.FIL")};
   foreach(string copy in copies)File.WriteAllText(copy,"managed-test-isolated-copy");
   var guards=(List<FileStream>)type.GetMethod("FreezeOriginalDll",flags).Invoke(null,new object[0]);
   try{foreach(string copy in copies)using(var file=new FileStream(copy,FileMode.Open,FileAccess.ReadWrite,FileShare.ReadWrite))Need(file.CanRead&&file.CanWrite,"native RW open must remain possible for copies");
    bool blocked=false;try{using(var file=new FileStream(originalDll,FileMode.Open,FileAccess.ReadWrite,FileShare.ReadWrite)){} }catch(IOException){blocked=true;}Need(blocked,"original install DLL must remain protected");
   }finally{foreach(var guard in guards)guard.Dispose();}
   Console.WriteLine("verified: isolated-P-cfg-units-allow-RW; original-DLL-deny-write");return 0;
  }
  var delegateType=type.GetNestedType("Driver",BindingFlags.NonPublic);var invoke=delegateType.GetMethod("Invoke");
  Need(invoke.ReturnType==typeof(void)&&invoke.GetParameters().Length==10,"ten-pointer void ABI");
  foreach(var parameter in invoke.GetParameters())Need(parameter.ParameterType==typeof(IntPtr),"pointer ABI");
  var convention=(UnmanagedFunctionPointerAttribute)Attribute.GetCustomAttribute(delegateType,typeof(UnmanagedFunctionPointerAttribute));Need(convention.CallingConvention==CallingConvention.StdCall,"stdcall ABI");
  var method=type.GetMethod("Buffers",flags);var slots=(IntPtr[])method.Invoke(null,new object[]{"C:\\copy\\MODEL._P","C:\\copy\\MODEL_OUTPUT.xml",pointers});
  Need(slots.Length==10&&pointers.Count==10,"ten writable allocations");
  string[] paths={"C:\\copy\\MODEL._P","C:\\copy\\MODEL_OUTPUT.xml"};
  for(int index=0;index<2;index++){var chars=new char[260];Marshal.Copy(slots[index],chars,0,260);Need(new string(chars,0,paths[index].Length)==paths[index],"UTF16 path");for(int tail=paths[index].Length;tail<260;tail++)Need(chars[tail]=='\0',"zero-filled 260 WCHAR buffer");}
  Need(Marshal.ReadInt32(slots[2])==0&&Marshal.ReadInt32(slots[3])==0,"optional HWND slots");
  for(int index=0;index<1146;index++)Need(Marshal.ReadInt32(slots[4],index*4)==1,"1146 writable Int32 ones");
  for(int index=0;index<8;index++)Need(Marshal.ReadInt32(slots[5],index*4)==1,"8 writable Int32 ones");
  int[] scalars={2,1,0,0};for(int index=0;index<4;index++)Need(Marshal.ReadInt32(slots[index+6])==scalars[index],"exact native scalar values");
  var wide=type.GetMethod("Wide",flags);wide.Invoke(null,new object[]{new string('a',259),pointers});
  foreach(string invalid in new[]{new string('a',260),"a\0b"}){bool rejected=false;try{wide.Invoke(null,new object[]{invalid,pointers});}catch(TargetInvocationException){rejected=true;}Need(rejected,"260-WCHAR/NUL guard");}
  Console.WriteLine("verified: ten-pointer-stdcall; UTF16-260; 1146+8; 2,1,0,0");return 0;
 }catch(Exception error){Console.WriteLine(error);return 1;}finally{foreach(var pointer in pointers)Marshal.FreeHGlobal(pointer);}}
}''', encoding='utf-8')
        cls.abi_executable = cls.root/'abi-check.exe'
        compiled = subprocess.run([str(COMPILER), '/nologo', '/platform:x86', '/target:exe',
                                   f'/out:{cls.abi_executable}', str(host)], capture_output=True, timeout=30)
        if compiled.returncode:
            raise AssertionError(compiled.stdout.decode(errors='replace')+compiled.stderr.decode(errors='replace'))

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def setUp(self):
        self.source = self.root/uuid4().hex
        self.source.mkdir()
        self.view = self.source/'view'
        self.view.mkdir()
        self.install = self.source/'fake-install'
        self.install.mkdir()
        self.p = self.view/'MODEL._P'
        self.p.write_bytes(b'managed-guard-test-not-real-native-output')
        self.cfg = self.view/'Caesar.cfg'
        self.cfg.write_bytes(b' UNITS_FILE_NAME=                  ENGLISH.FIL      124       1.\r\n')
        self.units = self.view/'ENGLISH.FIL'
        self.units.write_bytes(b'managed-guard-test-not-real-units')
        self.lease = {'token': uuid4().hex, 'job': str(self.source), 'operation': 'xml_managed_guard',
                      'root_lock': str(self.root/'native-operation.lock'),
                      'job_lock': str(self.source/'native-operation.lock'),
                      'created_at': datetime.now(timezone.utc).isoformat()}
        for key in ('root_lock', 'job_lock'):
            Path(self.lease[key]).write_text(json.dumps(self.lease), encoding='utf-8')
        self.context_file = self.view/'context.json'
        self.context = {'schema': 'caesar-native-job-context/1', 'status': 'active',
                        'registry_hive': 'HKEY_CURRENT_USER', 'registry_key': REGISTRY_KEY,
                        'job_directory': str(self.view), 'stem': 'MODEL', 'manual_recovery_required': False,
                        'lease': deepcopy(self.lease), 'installed_values': {
                            'Default Data Path': {'value': str(self.view)+'\\', 'type': 1},
                            'JobName': {'value': 'MODEL', 'type': 1}}}
        self.request = {'schema': 'caesar-native-xml-export-request/1', 'parent_root': str(self.root),
                        'job_directory': str(self.view), 'source_job': str(self.source),
                        'lease': deepcopy(self.lease), 'context_file': str(self.context_file),
                        'install_directory': str(self.install), 'output_file': str(self.view/'MODEL_OUTPUT.xml'),
                        'result_file': str(self.view/'worker-result.json'), 'input_sha256': self.sha(self.p),
                        'cfg_sha256': self.sha(self.cfg), 'units_file': self.units.name,
                        'units_sha256': self.sha(self.units)}

    @staticmethod
    def sha(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    def invoke(self, *, keep_result=False):
        self.context_file.write_text(json.dumps(self.context), encoding='utf-8')
        path = self.view/(uuid4().hex+'.request.json')
        path.write_text(json.dumps(self.request), encoding='utf-8')
        before = {str(file): file.read_bytes() for file in (self.p, self.cfg, self.units) if file.is_file()}
        process = subprocess.run([str(self.executable), str(path)], capture_output=True, timeout=10)
        value = json.loads(process.stdout.decode('utf-8', errors='replace').strip())
        self.assertEqual(process.returncode, 1)
        self.assertFalse(value['success'])
        self.assertFalse(value['vendor_code_loaded'])
        self.assertFalse(value['native_export_invoked'])
        self.assertFalse(value['gui_input_used'])
        self.assertFalse(value['solver_invoked'])
        self.assertFalse(value['xml_semantics_verified'])
        self.assertEqual(value['bitness'], 32)
        for name, data in before.items():
            self.assertEqual(Path(name).read_bytes(), data)
        result = Path(self.request['result_file'])
        if not keep_result and result.is_file() and result.suffix == '.json' and result.name.startswith('worker-result'):
            result.unlink()
        return value

    def test_exact_native_buffer_contract_without_vendor_code(self):
        process = subprocess.run([str(self.abi_executable), str(self.executable)], capture_output=True, timeout=10)
        self.assertEqual(process.returncode, 0, process.stdout.decode(errors='replace'))
        self.assertIn(b'ten-pointer-stdcall', process.stdout)

    def test_vendor_rw_open_of_isolated_cfg_and_units_is_not_blocked(self):
        process = subprocess.run([str(self.abi_executable), str(self.executable), str(self.view/'sharing-test')],
                                 capture_output=True, timeout=10)
        self.assertEqual(process.returncode, 0, process.stdout.decode(errors='replace'))
        self.assertIn(b'isolated-P-cfg-units-allow-RW', process.stdout)
        self.assertIn(b'original-DLL-deny-write', process.stdout)

    def test_valid_static_request_stops_at_empty_profile_before_native_load(self):
        value = self.invoke()
        self.assertIn('Required real path', value['error'])
        self.assertIn('StressIsoProject.dll', value['error'])

    def test_dll_version_pin_is_required(self):
        (self.install/'StressIsoProject.dll').write_bytes(b'not-a-vendor-dll')
        value = self.invoke()
        self.assertIn('Unvalidated StressIsoProject.dll', value['error'])

    def test_parent_root_and_both_lock_owners_are_bound(self):
        self.request['parent_root'] = str(self.install)
        self.assertIn('parent_root', self.invoke()['error'])
        self.request['parent_root'] = str(self.root)
        for key in ('token', 'operation', 'created_at'):
            self.request['lease'] = deepcopy(self.lease)
            self.request['lease'][key] = 'different-owner'
            self.assertIn('ownership changed', self.invoke()['error'])

    def test_source_job_and_isolated_view_are_not_interchangeable(self):
        self.request['source_job'] = str(self.view)
        self.assertIn('source_job must equal lease.job', self.invoke()['error'])

    def test_output_and_result_must_not_overwrite_files(self):
        output = Path(self.request['output_file'])
        output.write_bytes(b'preserve-old-xml')
        self.assertIn('cannot be overwritten', self.invoke()['error'])
        self.assertEqual(output.read_bytes(), b'preserve-old-xml')
        output.unlink()
        result = Path(self.request['result_file'])
        result.write_text('preserve-old-json', encoding='utf-8')
        self.assertIn('cannot be overwritten', self.invoke(keep_result=True)['error'])
        self.assertEqual(result.read_text(encoding='utf-8'), 'preserve-old-json')

    def test_output_path_is_fixed_to_view_and_source_is_not_modified(self):
        self.request['output_file'] = str(self.source/'MODEL_OUTPUT.xml')
        self.assertIn('export-view/MODEL_OUTPUT.xml', self.invoke()['error'])
        self.assertFalse((self.source/'MODEL_OUTPUT.xml').exists())

    def test_units_name_is_a_basename_and_cannot_alias_native_inputs(self):
        for name in ('../ENGLISH.FIL', str(self.units), 'Caesar.cfg', 'MODEL._P', 'NUL.FIL'):
            self.request['units_file'] = name
            value = self.invoke()
            self.assertTrue(any(text in value['error'] for text in ('basename', 'Reserved', 'alias')))

    def test_each_local_input_sha_is_required(self):
        for key in ('input_sha256', 'cfg_sha256', 'units_sha256'):
            original = self.request[key]
            self.request[key] = '0'*64
            self.assertIn('SHA256 mismatch', self.invoke()['error'])
            self.request[key] = original

    def test_cfg_must_reference_the_supplied_local_units(self):
        self.cfg.write_bytes(b' UNITS_FILE_NAME= OTHER.FIL 124 1.\r\n')
        self.request['cfg_sha256'] = self.sha(self.cfg)
        self.assertIn('UNITS_FILE_NAME', self.invoke()['error'])

    def test_context_must_be_active_and_owned_by_the_same_lease(self):
        self.context['status'] = 'restored'
        self.assertIn('active native job context', self.invoke()['error'])
        self.context['status'] = 'active'
        self.context['lease']['token'] = 'wrong'
        self.assertIn('Context lease ownership differs', self.invoke()['error'])

    def test_context_cannot_point_to_source_or_unexpected_registry_scope(self):
        self.context['job_directory'] = str(self.source)
        self.assertIn('export view MODEL', self.invoke()['error'])
        self.context['job_directory'] = str(self.view)
        self.context['registry_key'] = r'Software\not-the-CAESAR-job-context'
        self.assertIn('registry scope', self.invoke()['error'])

    def test_context_types_and_trailing_separator_are_preserved(self):
        data = self.context['installed_values']['Default Data Path']
        data['value'] = str(self.view)
        self.assertIn('Installed context values', self.invoke()['error'])
        data['value'] += '\\'
        data['type'] = 4
        self.assertIn('string registry type', self.invoke()['error'])


if __name__ == '__main__':
    unittest.main()
