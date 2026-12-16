"""原生阶段链只能定位同一安装的两个已核程序，不能执行任意命令。"""

from pathlib import Path
import tempfile
import unittest

from native_chain import read_next_program


class NativeChainTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.job = self.root / 'job'; self.job.mkdir()
        self.install = self.root / 'install'; self.install.mkdir()
        for name in ('INCORE.EXE', 'OUTP01.EXE'):
            (self.install / name).write_bytes(b'file fixture only; never run')

    def test_maps_declared_host_location_to_installed_original(self):
        (self.job / 'C2CHAIN').write_bytes(b'C:\\MCP runtime\\INCORE.EXE')
        result = read_next_program(self.job, self.install, 'INCORE.EXE')
        self.assertEqual(result['argv'], [str(self.install / 'INCORE.EXE')])
        self.assertFalse(result['shell'])

    def test_quoted_single_path_is_allowed(self):
        (self.job / 'C2CHAIN').write_bytes(b'"C:\\Intergraph CAS\\OUTP01.EXE"')
        self.assertEqual(read_next_program(self.job, self.install, 'OUTP01.EXE')['stage'], 'OUTP01.EXE')

    def test_postprocessor_identity_is_not_a_runnable_no_argument_command(self):
        (self.job / 'C2CHAIN').write_bytes(b'C:\\Intergraph CAS\\OUTP01.EXE')
        result = read_next_program(self.job, self.install, 'OUTP01.EXE')
        self.assertIsNone(result['argv'])
        self.assertFalse(result['direct_execution_supported'])
        self.assertTrue(result['requires_caesar_parent_dispatcher'])

    def test_rejects_other_programs_arguments_lines_and_binary(self):
        for raw in (b'C:\\MCP\\OUTP02.EXE', b'INCORE.EXE', b'C:\\MCP\\INCORE.EXE 1',
                    b'C:\\MCP\\INCORE.EXE & anything', b'C:\\MCP\\INCORE.EXE\nC:\\another.exe',
                    b'C\x00:\x00\\\x00I\x00', b''):
            with self.subTest(raw=raw):
                (self.job / 'C2CHAIN').write_bytes(raw)
                with self.assertRaises(ValueError):
                    read_next_program(self.job, self.install, 'INCORE.EXE')

    def test_old_chain_and_wrong_order_rejected(self):
        chain = self.job / 'C2CHAIN'; chain.write_bytes(b'C:\\MCP\\INCORE.EXE')
        with self.assertRaises(ValueError):
            read_next_program(self.job, self.install, 'INCORE.EXE', not_before_ns=chain.stat().st_mtime_ns + 1)
        with self.assertRaises(ValueError):
            read_next_program(self.job, self.install, 'OUTP01.EXE')
        with self.assertRaises(ValueError):
            read_next_program(self.job, self.install, 'OUTP02.EXE')
