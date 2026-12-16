"""Exercise job lifecycle with a real child process, without a STAR license."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from starccm_mcp.config import Config, ConfigurationError, PathPolicyError, checked_path
from starccm_mcp.jobs import JobManager


WORKER = r'''
import json,os,sys,time
from pathlib import Path
job=Path(os.environ['STARCCM_MCP_OUTPUT'])
request=json.loads((job/'inputs.json').read_text(encoding='utf-8'))
p=request['parameters']; mode=p.get('test_mode','success')
print('child started',flush=True)
if mode=='delay': time.sleep(60)
if mode=='exit': sys.exit(7)
if mode=='no_result': sys.exit(0)
if mode=='modify_source': Path(request['source']).write_bytes(b'changed by test worker')
if mode=='logs':
 for n in range(250): print('line '+str(n))
if request['operation']=='repair_bindings' and p.get('dry_run',True) is False and not p.get('omit_copy'):
 (job/'repaired.sim').write_bytes(b'new test simulation copy')
result={'ok':mode!='bad_ok','complete':mode!='incomplete','iteration_unchanged':mode!='iteration_changed','source_file_unchanged':True}
if mode=='missing_preservation': del result['source_file_unchanged']
if request['operation'] in ('history_inspect','history_scene'):
 result['history_file_unchanged']=True
 if mode=='modify_history': Path(p['history_path']).write_bytes(b'changed history')
 if mode=='missing_history_preservation': del result['history_file_unchanged']
if request['operation']=='recorded_sections':
 import base64
 frames=[]
 image=base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=')
 for i,t in enumerate(p['times_s'],1):
  files=[f'T{i}.png',f'V{i}.png']
  for name in files: (job/name).write_bytes(image)
  frames.append({'requested_time_s':t,'time_s':t+.5,'state':f'State {i}','files':files,'temperature_K':[300,360],'velocity_m_s':[0,14]})
 (job/'sections.json').write_text(json.dumps({'frames':frames,'sections':p['sections'],'region':p.get('region','Starccm')}),encoding='utf-8')
if mode=='large_result': result['reports']=[{'private_value':'x'*1024} for _ in range(3072)]
if mode=='giant_log': print('z'*300000)
(job/'result.json').write_text(json.dumps(result),encoding='utf-8')
'''


def prepare_fake(operation: str, job_dir: Path, parameters: dict) -> Path:
    if parameters.get("invalid"):
        raise ValueError("Bad typed request")
    macro = job_dir / "BundledMacro.java"
    macro.write_text("// fake macro for runner lifecycle test\n", encoding="utf-8")
    (job_dir / "request.properties").write_text("operation=" + operation + "\n", encoding="ascii")
    return macro


class FakeJobManager(JobManager):
    def _launch(self, macro, source, job_dir, env, log):
        kwargs = {}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        else:
            kwargs["start_new_session"] = True
        return subprocess.Popen([sys.executable, "-u", "-c", WORKER], env=env, cwd=job_dir,
                                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, shell=False, **kwargs)


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="starccm config ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.inputs = self.root / "inputs"
        self.inputs.mkdir()
        self.sim = self.inputs / "example.sim"
        self.sim.write_bytes(b"fake sim")
        self.config = Config(Path(sys.executable), (self.inputs,), self.root / "outputs")

    def test_missing_configuration_can_be_inspected_but_cannot_execute(self):
        c = Config.from_env({})
        self.assertFalse(c.describe()["configured"])
        with self.assertRaises(ConfigurationError):
            c.validate_sim(str(self.sim))

    def test_env_configuration_and_strict_json(self):
        config = Config.from_env({"STARCCM_EXECUTABLE": sys.executable,
                                  "STARCCM_ALLOWED_ROOTS": json.dumps([str(self.inputs)]),
                                  "STARCCM_OUTPUT_ROOT": str(self.root / "outputs")})
        self.assertTrue(config.describe()["configured"])
        self.assertEqual(config.validate_sim(self.sim), self.sim)
        for invalid in ('"not a list"', '{"a":1}', '[123]', 'invalid json'):
            with self.subTest(invalid=invalid), self.assertRaises(ConfigurationError):
                Config.from_env({"STARCCM_ALLOWED_ROOTS": invalid})

    def test_directory_containment_not_string_prefix(self):
        sibling = self.root / "inputs-outside"
        sibling.mkdir()
        outside = sibling / "outside.sim"
        outside.write_bytes(b"outside")
        with self.assertRaises(PathPolicyError):
            self.config.validate_sim(outside)
        with self.assertRaises(PathPolicyError):
            self.config.validate_output(self.root / "elsewhere")
        self.assertEqual(self.config.validate_output(self.root / "outputs" / "new.sim"), self.root / "outputs" / "new.sim")

    def test_extension_existing_file_and_absolute_paths(self):
        wrong = self.inputs / "not-sim.java"
        wrong.write_text("x")
        for candidate in (str(wrong), str(self.inputs / "missing.sim"), "relative.sim"):
            with self.subTest(candidate=candidate), self.assertRaises(PathPolicyError):
                self.config.validate_sim(candidate)

    def test_shell_expansion_and_operators_rejected(self):
        for char in '%!&|<>^"\r\n()':
            with self.subTest(char=char), self.assertRaises(PathPolicyError):
                checked_path(str(self.inputs / ("bad" + char + ".sim")), label="test")

    def test_symlink_escape(self):
        outside = self.root / "outside"
        outside.mkdir()
        sim = outside / "outside.sim"
        sim.write_bytes(b"outside")
        link = self.inputs / "link"
        try:
            link.symlink_to(outside, target_is_directory=True)
        except OSError as exc:
            self.skipTest(f"Symlinks unavailable: {exc}")
        with self.assertRaises(PathPolicyError):
            self.config.validate_sim(link / "outside.sim")

    def test_timeouts_bounded(self):
        for timeout in (0, -1, 86401, "x"):
            with self.subTest(timeout=timeout), self.assertRaises(ConfigurationError):
                Config(timeout_seconds=timeout)


class JobTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="starccm jobs 测试 ")
        self.root = Path(self.temp.name).resolve()
        self.inputs = self.root / "input files"
        self.inputs.mkdir()
        self.sim = self.inputs / "model with spaces.sim"
        self.sim.write_bytes(b"test simulation")
        self.config = Config(Path(sys.executable), (self.inputs,), self.root / "results")
        self.manager = FakeJobManager(self.config)
        from starccm_mcp.macros import validate_parameters
        self.fake_module = types.ModuleType("starccm_mcp.macros")
        self.fake_module.prepare_macro = prepare_fake
        self.fake_module.validate_parameters = validate_parameters
        self.patch = patch.dict(sys.modules, {"starccm_mcp.macros": self.fake_module})
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.manager.shutdown()
        self.temp.cleanup()

    def finish(self, job, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            status = self.manager.status(job["job_id"])
            if status["status"] not in {"queued", "running", "cancelling"}:
                return status
            time.sleep(0.05)
        self.fail("Fixture job did not finish")

    def test_success_persists_request_result_and_source_evidence(self):
        before = self.sim.read_bytes()
        result = self.finish(self.manager.submit("reports", str(self.sim), {}))
        self.assertEqual(result["status"], "completed", result)
        self.assertTrue(result["source_file_unchanged"])
        self.assertEqual(before, self.sim.read_bytes())
        directory = Path(result["job_dir"])
        self.assertEqual(json.loads((directory / "inputs.json").read_text(encoding="utf-8"))["source"], str(self.sim))
        self.assertTrue((directory / "job.json").is_file())
        restored = JobManager(self.config).status(result["job_id"])
        self.assertNotIn("result", restored)
        self.assertEqual(restored["result_summary"], result["result_summary"])
        self.assertEqual(restored["status"], "completed")

    def test_failures_never_become_completed(self):
        for mode in ("exit", "no_result", "bad_ok", "incomplete", "iteration_changed", "missing_preservation"):
            with self.subTest(mode=mode):
                result = self.finish(self.manager.submit("inspect", str(self.sim), {"test_mode": mode}))
                self.assertEqual(result["status"], "failed", result)
                self.assertIn("error", result)

    def test_unsupported_or_invalid_requests_do_not_launch_process(self):
        for operation, params in (("arbitrary_java", {}), ("reports", {"invalid": True}), ("inspect", {"bad": float("nan")})):
            with self.subTest(operation=operation), self.assertRaises(ValueError):
                self.manager.submit(operation, str(self.sim), params)
        self.assertFalse(self.manager._jobs)

    def test_source_changes_fail_even_if_macro_says_ok(self):
        result = self.finish(self.manager.submit("reports", str(self.sim), {"test_mode": "modify_source"}))
        self.assertEqual(result["status"], "failed")
        self.assertFalse(result["source_file_unchanged"])

    def test_history_path_must_be_an_existing_permitted_simh(self):
        history = self.inputs / "states.simh"
        history.write_bytes(b"history fixture")
        self.assertEqual(self.config.validate_history(history), history)
        outside = self.root / "outside.simh"
        outside.write_bytes(b"outside")
        for path in (outside, self.sim, self.inputs / "missing.simh"):
            with self.subTest(path=path), self.assertRaises(PathPolicyError):
                self.manager.submit("history_inspect", str(self.sim), {"history_path": str(path)})
        self.assertFalse(self.manager._jobs)

    def test_recorded_reader_path_policy_does_not_require_star_executable(self):
        history = self.inputs / "states.simh"
        history.write_bytes(b"history fixture")
        config = Config(None, (self.inputs,), self.root / "standalone results")
        self.assertEqual(config.validate_history(history, require_star=False), history)
        with self.assertRaises(ConfigurationError):
            config.validate_history(history)

    def test_recorded_reader_runs_a_separate_job_without_a_star_launcher(self):
        history = self.inputs / "states.simh"
        history.write_bytes(b"history fixture")
        manager = FakeJobManager(Config(None, (self.inputs,), self.root / "recorded results"))
        self.addCleanup(manager.shutdown)
        submitted = manager.submit("recorded_sections", str(history), {"times_s": [2, 15], "sections": ["Plane 1"]})
        owned = manager._jobs[submitted["job_id"]]
        owned.thread.join(timeout=10)
        state = manager.status(submitted["job_id"])
        self.assertEqual(state["status"], "completed", state)
        self.assertTrue(state["history_file_unchanged"])
        self.assertFalse(state["solver_started"])
        directory = Path(state["job_dir"])
        self.assertEqual(json.loads((directory/"request.json").read_text(encoding="utf-8"))["history_path"], str(history))
        self.assertEqual(json.loads((directory/"result.json").read_text(encoding="utf-8"))["image_count"], 4)

    def test_history_source_is_verified_independently_of_macro_claim(self):
        history = self.inputs / "states.simh"
        history.write_bytes(b"history fixture")
        parameters = {"history_path": str(history)}
        success = self.finish(self.manager.submit("history_inspect", str(self.sim), parameters))
        self.assertEqual(success["status"], "completed", success)
        self.assertTrue(success["history_file_unchanged"])
        missing = self.finish(self.manager.submit("history_inspect", str(self.sim),
            {**parameters, "test_mode": "missing_history_preservation"}))
        self.assertEqual(missing["status"], "failed", missing)
        changed = self.finish(self.manager.submit("history_inspect", str(self.sim),
            {**parameters, "test_mode": "modify_history"}))
        self.assertEqual(changed["status"], "failed", changed)
        self.assertFalse(changed["history_file_unchanged"])

    def test_one_job_and_cancellation_only_for_owned_process(self):
        job = self.manager.submit("reports", str(self.sim), {"test_mode": "delay"})
        deadline = time.monotonic() + 5
        while self.manager.status(job["job_id"])["status"] == "queued" and time.monotonic() < deadline:
            time.sleep(0.02)
        with self.assertRaises(RuntimeError):
            self.manager.submit("reports", str(self.sim), {})
        other = JobManager(self.config)
        self.assertEqual(other.status(job["job_id"])["status"], "interrupted")
        with self.assertRaises(RuntimeError):
            other.cancel(job["job_id"])
        self.manager.cancel(job["job_id"])
        result = self.finish(job)
        self.assertEqual(result["status"], "cancelled", result)
        self.assertTrue(result["source_file_unchanged"])

    def test_timeout_kills_worker(self):
        self.manager.config = Config(Path(sys.executable), (self.inputs,), self.root / "results", timeout_seconds=1)
        result = self.finish(self.manager.submit("reports", str(self.sim), {"test_mode": "delay"}))
        self.assertEqual(result["status"], "failed")
        self.assertIn("timeout", result["error"])

    def test_repair_requires_a_fresh_saved_copy(self):
        before = self.sim.read_bytes()
        result = self.finish(self.manager.submit("repair_bindings", str(self.sim), {"dry_run": False}))
        self.assertEqual(result["status"], "completed", result)
        self.assertTrue((Path(result["job_dir"]) / "repaired.sim").is_file())
        result = self.finish(self.manager.submit("repair_bindings", str(self.sim), {"dry_run": False, "omit_copy": True}))
        self.assertEqual(result["status"], "failed", result)
        self.assertEqual(before, self.sim.read_bytes())

    def test_repair_preview_does_not_require_or_create_sim_copy(self):
        result = self.finish(self.manager.submit("repair_bindings", str(self.sim), {}))
        self.assertEqual(result["status"], "completed", result)
        self.assertTrue(result["dry_run"])
        self.assertFalse((Path(result["job_dir"]) / "repaired.sim").exists())

    def test_status_tail_and_ids_are_bounded(self):
        result = self.finish(self.manager.submit("reports", str(self.sim), {"test_mode": "logs"}))
        status = self.manager.status(result["job_id"], tail_lines=200)
        self.assertEqual(len(status["log_tail"]), 200)
        self.assertEqual(status["log_tail"][-1], "line 249")
        self.assertEqual(self.manager.status(result["job_id"], 0)["log_tail"], [])
        for tail in (-1, 201):
            with self.assertRaises(ValueError):
                self.manager.status(result["job_id"], tail)
        for invalid in ("../abc", "../../", "unknown", "a" * 31):
            with self.assertRaises(ValueError):
                self.manager.status(invalid)

    def test_large_results_are_not_in_status_or_job_record(self):
        result = self.finish(self.manager.submit("reports", str(self.sim), {"test_mode": "large_result"}))
        self.assertEqual(result["status"], "completed", result)
        self.assertGreater(Path(result["result_file"]).stat().st_size, 2_000_000)
        self.assertNotIn("result", result)
        self.assertLess(len(json.dumps(result)), 20_000)
        persisted = Path(result["job_dir"]) / "job.json"
        self.assertLess(persisted.stat().st_size, 20_000)
        self.assertNotIn("private_value", persisted.read_text(encoding="utf-8"))
        restored = JobManager(self.config).status(result["job_id"])
        self.assertLess(len(json.dumps(restored)), 20_000)
        # Legacy records also cannot bypass the explicit result reader's limit.
        old = json.loads(persisted.read_text(encoding="utf-8"))
        old["result"] = {"private_value": "x" * 3_000_000}
        persisted.write_text(json.dumps(old), encoding="utf-8")
        legacy = JobManager(self.config).status(result["job_id"])
        self.assertNotIn("result", legacy)
        self.assertLess(len(json.dumps(legacy)), 20_000)

    def test_giant_log_line_is_bounded(self):
        result = self.finish(self.manager.submit("reports", str(self.sim), {"test_mode": "giant_log"}))
        self.assertEqual(result["status"], "completed", result)
        self.assertLessEqual(max(map(len, result["log_tail"])), 2000)

    def test_shutdown_stops_owned_worker_and_rejects_new_jobs(self):
        job = self.manager.submit("reports", str(self.sim), {"test_mode": "delay"})
        deadline = time.monotonic() + 5
        while self.manager.status(job["job_id"])["status"] == "queued" and time.monotonic() < deadline:
            time.sleep(0.02)
        owned = self.manager._jobs[job["job_id"]]
        self.assertIsNotNone(owned.process)
        # A separate fixture process must survive manager shutdown; it is not
        # adopted merely because it is another Python/STAR-like child process.
        flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        unrelated = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, shell=False, **flags)
        try:
            self.manager.shutdown()
            self.assertIsNotNone(owned.process.poll())
            self.assertIsNone(unrelated.poll())
            self.assertFalse(owned.thread.is_alive())
            self.assertEqual(self.manager.status(job["job_id"])["status"], "cancelled")
            self.assertTrue(self.manager.status(job["job_id"])["source_file_unchanged"])
            self.manager.shutdown()  # Idempotent.
            with self.assertRaises(RuntimeError):
                self.manager.submit("reports", str(self.sim), {})
        finally:
            unrelated.terminate()
            unrelated.wait(timeout=5)

    @unittest.skipUnless(os.name == "nt", "Windows batch quoting integration test")
    def test_native_batch_launcher_handles_spaces_and_chinese_paths(self):
        launcher = self.root / "launcher with spaces.bat"
        worker = self.root / "fixture worker.py"
        worker.write_text(WORKER, encoding="utf-8")
        launcher.write_text('@echo off\r\n"%STARCCM_TEST_PYTHON%" "%STARCCM_TEST_WORKER%"\r\nexit /b %errorlevel%\r\n', encoding="ascii")
        manager = JobManager(Config(launcher, (self.inputs,), self.root / "batch results"))
        with patch.dict(os.environ, {"STARCCM_TEST_PYTHON": sys.executable, "STARCCM_TEST_WORKER": str(worker)}):
            job = manager.submit("reports", str(self.sim), {})
            thread = manager._jobs[job["job_id"]].thread
            thread.join(timeout=15)
        result = manager.status(job["job_id"])
        if result["status"] in {"queued", "running", "cancelling"}:
            manager.cancel(job["job_id"])
        manager.shutdown()
        self.assertEqual(result["status"], "completed", result)


if __name__ == "__main__":
    unittest.main()
