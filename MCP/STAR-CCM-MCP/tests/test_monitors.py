import tempfile
import unittest
from pathlib import Path

from starccm_mcp.config import Config, PathPolicyError
from starccm_mcp.monitors import analyze


class MonitorTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.source = self.root / "monitor.csv"
        self.config = Config(allowed_roots=(self.root,))

    def test_tail_includes_oscillation_and_exact_limit(self):
        data = '"Iteration","Force, N",Residual\n1,90,3\n2,-1,0.5\n3,1,0.25\n4,-1,0.2\n'
        self.source.write_text(data, encoding="utf-8-sig")
        result = analyze(self.config, str(self.source), None, None, 3, 0.5)
        self.assertEqual((result["samples"], result["axis_start"], result["axis_end"]), (4, 2, 4))
        force, residual = result["monitors"]
        self.assertEqual(force["delta"], 0)
        self.assertGreater(force["population_stddev"], 0)
        self.assertFalse(force["within_max_abs"])
        self.assertTrue(residual["within_max_abs"])
        self.assertEqual(self.source.read_text(encoding="utf-8-sig"), data)

    def test_short_window_cannot_pass(self):
        self.source.write_text("Force;Time;Label\n1;0;A\n2;1;B\n", encoding="utf-8")
        result = analyze(self.config, str(self.source), "Time", ["Force"], 5, 20)
        self.assertFalse(result["window_complete"])
        self.assertEqual(result["monitors"][0]["mean"], 1.5)
        self.assertIsNone(result["monitors"][0]["within_max_abs"])

    def test_rejects_ambiguous_and_incomplete_samples(self):
        for data in ("Time,Time\n0,1\n1,2", "Time,Force\n0,1\n0,2", "Time,Force\n2,3\n1,4",
                     "Time,Force\n0,1\n1,nan", "Time,Force\n0,1\n1,", "Time,Force\n1,2"):
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.source.write_text(data, encoding="utf-8")
                analyze(self.config, str(self.source), None, None, 2, None)

    def test_boundary_and_selection(self):
        self.source.write_text("Iteration,Pressure\n0,1\n1,2", encoding="utf-8")
        with self.assertRaises(PathPolicyError):
            analyze(Config(), str(self.source), None, None, 2, None)
        with self.assertRaises(PathPolicyError):
            self.config.validate_monitor_csv(str(self.source.with_suffix(".sim")))
        for names in ([], ["Pressure", "Pressure"], ["Iteration"], ["Missing"]):
            with self.subTest(names=names), self.assertRaises(ValueError):
                analyze(self.config, str(self.source), None, names, 2, None)
