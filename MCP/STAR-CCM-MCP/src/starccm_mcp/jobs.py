"""Bounded, auditable background execution of a fixed set of native macros."""

from __future__ import annotations

import json
import math
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import Config, PathPolicyError, checked_path, is_within


OPERATIONS = frozenset({"inspect", "reports", "repair_bindings", "section_scene", "streamline_scene", "history_inspect", "history_scene", "recorded_sections"})
ACTIVE_STATES = frozenset({"queued", "running", "cancelling"})
_JOB_ID_LENGTH = 32
_LOG_TAIL_BYTES = 128 * 1024
_LOG_LINE_CHARACTERS = 2000


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _fingerprint(path: Path) -> dict[str, int]:
    stat = path.stat()
    return {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns}


def _write_json(path: Path, value: Any) -> None:
    data = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(data + "\n", encoding="utf-8")
    temp.replace(path)


def _tail(path: Path, count: int) -> list[str]:
    if not path.exists() or count == 0:
        return []
    # Seeking keeps polling a large STAR log cheap. Bound both byte count and
    # individual lines: a giant line must not defeat the public response limit.
    with path.open("rb") as stream:
        size = stream.seek(0, os.SEEK_END)
        start = max(0, size - _LOG_TAIL_BYTES)
        stream.seek(start)
        lines = stream.read(_LOG_TAIL_BYTES).decode("utf-8", errors="replace").splitlines()
    if start and len(lines) > 1:
        lines = lines[1:]  # The first line may begin halfway through a message.
    return [line[-_LOG_LINE_CHARACTERS:] for line in lines[-count:]]


def _result_summary(result: dict[str, Any]) -> dict[str, Any]:
    """Only fixed, small scalar metadata belongs in the status response."""
    keys = ("ok", "complete", "iteration_unchanged", "source_file_unchanged", "iteration_before",
            "iteration_after", "reports_read", "report_errors", "no_solver_run", "no_mesh_generation", "dry_run",
            "history_file_unchanged", "image_count")
    return {key: result[key] for key in keys if key in result and type(result[key]) in (bool, int, float)}


def _check_sections_metadata(metadata: Any, request: dict[str, Any]) -> list[str]:
    """Require provenance for each requested pair before reporting success."""
    if not isinstance(metadata, dict) or metadata.get("sections") != request["sections"] or metadata.get("region") != request["region"]:
        raise RuntimeError("sections.json does not match the requested recorded sections and region")
    frames = metadata.get("frames")
    if not isinstance(frames, list) or len(frames) != len(request["times_s"]):
        raise RuntimeError("sections.json must describe every requested time")
    names = []
    for index, (frame, wanted) in enumerate(zip(frames, request["times_s"]), 1):
        if not isinstance(frame, dict) or frame.get("requested_time_s") != wanted or not isinstance(frame.get("state"), str):
            raise RuntimeError("sections.json contains invalid saved-state provenance")
        actual = frame.get("time_s")
        if type(actual) not in (int, float) or not math.isfinite(actual) or actual < 0:
            raise RuntimeError("sections.json contains an invalid actual physical time")
        expected = [f"T{index}.png", f"V{index}.png"]
        if frame.get("files") != expected:
            raise RuntimeError("sections.json image names do not match the fixed output names")
        for key in ("temperature_K", "velocity_m_s"):
            bounds = frame.get(key)
            if (not isinstance(bounds, list) or len(bounds) != 2 or
                any(type(v) not in (int, float) or not math.isfinite(v) for v in bounds) or bounds[1] < bounds[0]):
                raise RuntimeError("sections.json contains an invalid saved face-value range")
        names.extend(expected)
    return names


@dataclass
class _Job:
    record: dict[str, Any]
    process: subprocess.Popen[bytes] | None = None
    cancellation: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None


class JobManager:
    """A local manager; cancellation never targets processes not launched by it."""

    def __init__(self, config: Config):
        self.config = config
        self._lock = threading.RLock()
        self._jobs: dict[str, _Job] = {}
        self._shutting_down = False

    def submit(self, operation: str, sim_path: str, parameters: dict[str, Any] | None = None) -> dict[str, Any]:
        if operation not in OPERATIONS:
            raise ValueError(f"Unsupported operation: {operation}")
        local_sections = operation == "recorded_sections"
        source = self.config.validate_history(sim_path, require_star=False) if local_sections else self.config.validate_sim(sim_path)
        if parameters is None:
            parameters = {}
        if not isinstance(parameters, dict):
            raise ValueError("parameters must be an object")
        # Detach caller-owned mutable objects and reject NaN/non-JSON values.
        parameters = json.loads(json.dumps(parameters, ensure_ascii=False, allow_nan=False))
        history = source if local_sections else None
        if operation in {"history_inspect", "history_scene"}:
            history = self.config.validate_history(parameters.get("history_path", ""))
            parameters["history_path"] = str(history)
        with self._lock:
            if self._shutting_down:
                raise RuntimeError("The STAR-CCM+ job manager is shutting down")
            if any(job.record["status"] in ACTIVE_STATES for job in self._jobs.values()):
                raise RuntimeError("A STAR-CCM+ job is already active; poll it or cancel it before submitting another")
            assert self.config.output_root is not None
            job_id = uuid.uuid4().hex
            job_dir = self.config.validate_output(self.config.output_root / "jobs" / job_id)
            job_dir.mkdir(parents=True, exist_ok=False)
            # Resolve again after creation to catch a changed parent junction.
            if self.config.validate_output(job_dir) != job_dir:
                raise PathPolicyError("Job directory changed during creation")
            request = {"operation": operation, "source": str(source), "output_dir": str(job_dir), "parameters": parameters}
            _write_json(job_dir / "inputs.json", request)
            try:
                if local_sections:
                    from .macros import validate_parameters
                    parameters = validate_parameters(operation, parameters)
                    macro = Path(__file__).with_name("recorded_sections.py").resolve(strict=True)
                    _write_json(job_dir / "request.json", {"history_path": str(source), "output_dir": str(job_dir), **parameters})
                else:
                    from .macros import prepare_macro
                    macro = checked_path(prepare_macro(operation, job_dir, parameters), label="bundled macro")
                    if not is_within(macro, job_dir) or not macro.is_file() or macro.suffix.lower() != ".java":
                        raise PathPolicyError("Macro preparation must produce one bundled .java file inside its job directory")
                    if not (job_dir / "request.properties").is_file():
                        raise RuntimeError("Macro preparation did not create request.properties")
            except Exception:
                _write_json(job_dir / "job.json", {
                    "id": job_id, "job_id": job_id, "status": "failed", "operation": operation,
                    "source": str(source), "job_dir": str(job_dir), "created_at": _now(),
                    "error": "Request validation or macro preparation failed; no STAR-CCM+ process was launched",
                })
                raise
            record = {
                "id": job_id, "job_id": job_id, "status": "queued", "operation": operation,
                "source": str(source), "job_dir": str(job_dir), "macro": str(macro),
                "created_at": _now(), "source_before": _fingerprint(source),
                "source_file_unchanged": None, "solver_started": False,
                "log_file": str(job_dir / "starccm.log"), "result_file": str(job_dir / "result.json"),
            }
            if operation == "repair_bindings":
                record["dry_run"] = parameters.get("dry_run", True)
            if history is not None:
                record.update(history=str(history), history_before=_fingerprint(history), history_file_unchanged=None)
            job = _Job(record)
            self._jobs[job_id] = job
            self._persist(job)
            job.thread = threading.Thread(target=self._run, args=(job,), name=f"starccm-{job_id[:8]}", daemon=True)
            job.thread.start()
            return dict(record)

    def status(self, job_id: str, tail_lines: int = 100) -> dict[str, Any]:
        self._validate_id(job_id)
        if not isinstance(tail_lines, int) or not 0 <= tail_lines <= 200:
            raise ValueError("tail_lines must be an integer from 0 to 200")
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                record = dict(job.record)
            else:
                record = self._read_record(job_id)
                if record.get("status") in ACTIVE_STATES:
                    # An old PID is not proof of ownership after a server restart.
                    record["status"] = "interrupted"
                    record["error"] = "This job belongs to an earlier server instance; no process was adopted or terminated"
            # Older job files may embed a complete report inventory. Never
            # return it through status; read_job_result enforces its own limit.
            record.pop("result", None)
        log_path = self.config.validate_output(Path(record["job_dir"]) / "starccm.log")
        record["log_tail"] = _tail(log_path, tail_lines)
        return record

    def cancel(self, job_id: str) -> dict[str, Any]:
        self._validate_id(job_id)
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                record = self._read_record(job_id)
                if record.get("status") in ACTIVE_STATES:
                    raise RuntimeError("Cannot cancel a job from another server instance; process ownership is unknown")
                return self.status(job_id)
            if job.record["status"] not in ACTIVE_STATES:
                return self.status(job_id)
            job.cancellation.set()
            job.record["status"] = "cancelling"
            self._persist(job)
            process = job.process
        if process is not None:
            self._terminate_owned(process)
        return self.status(job_id)

    def shutdown(self) -> None:
        """Cancel active owned jobs and wait for their child processes to exit.

        The MCP host calls this from its main finally/atexit handler. It never
        loads persisted PIDs or attempts to adopt a job from another process.
        Repeated calls are safe, and no new work can start after the first call.
        """
        with self._lock:
            self._shutting_down = True
            jobs = list(self._jobs.values())
            active = [job for job in jobs if job.record["status"] in ACTIVE_STATES]
            for job in active:
                job.cancellation.set()
                job.record["status"] = "cancelling"
                self._persist(job)
        for job in active:
            process = job.process
            if process is not None:
                try:
                    self._terminate_owned(process)
                except (OSError, subprocess.SubprocessError):
                    # The worker observes cancellation too. Its own termination
                    # attempt and final source check still need to finish.
                    pass
        for job in jobs:
            thread = job.thread
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=35)
                if thread.is_alive():
                    raise RuntimeError("An owned STAR-CCM+ worker did not terminate during shutdown")

    def _persist(self, job: _Job) -> None:
        _write_json(Path(job.record["job_dir"]) / "job.json", job.record)

    @staticmethod
    def _validate_id(job_id: str) -> None:
        if not isinstance(job_id, str) or len(job_id) != _JOB_ID_LENGTH or any(c not in "0123456789abcdef" for c in job_id):
            raise ValueError("Invalid job id")

    def _read_record(self, job_id: str) -> dict[str, Any]:
        if self.config.output_root is None:
            raise ValueError("Unknown job")
        path = self.config.validate_output(self.config.output_root / "jobs" / job_id / "job.json")
        if not path.is_file():
            raise ValueError("Unknown job")
        record = json.loads(path.read_text(encoding="utf-8"))
        if record.get("job_id") != job_id or Path(record.get("job_dir", "")).resolve() != path.parent:
            raise ValueError("Invalid persisted job record")
        return record

    def _launch(self, macro: Path, source: Path, job_dir: Path, env: dict[str, str], log: Any) -> subprocess.Popen[bytes]:
        """Use a fixed command; no tool accepts command lines or arbitrary macros."""
        if env.get("STARCCM_MCP_OPERATION") == "recorded_sections":
            options: dict[str, Any] = dict(cwd=str(job_dir), env=env, stdout=log, stderr=subprocess.STDOUT,
                                           stdin=subprocess.DEVNULL, shell=False)
            if os.name == "nt":
                options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            else:
                options["start_new_session"] = True
            return subprocess.Popen([sys.executable, str(macro), str(job_dir / "request.json")], **options)
        assert self.config.executable is not None
        launcher = self.config.executable
        args = [str(launcher), "-batch", str(macro), str(source)]
        common: dict[str, Any] = dict(cwd=str(job_dir), env=env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, shell=False)
        if os.name == "nt":
            common["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
            if launcher.suffix.lower() in (".bat", ".cmd"):
                comspec = checked_path(os.environ.get("COMSPEC", r"C:\Windows\System32\cmd.exe"), label="COMSPEC")
                if not comspec.is_file():
                    raise RuntimeError("Windows command processor is unavailable")
                # All interpolated paths were checked for quotes, expansion and
                # operator characters. /D disables AutoRun; /V:OFF disables !.
                body = " ".join('"' + arg + '"' for arg in args)
                command = f'"{comspec}" /D /V:OFF /S /C "{body}"'
                return subprocess.Popen(command, executable=str(comspec), **common)
        else:
            common["start_new_session"] = True
        return subprocess.Popen(args, **common)

    @staticmethod
    def _terminate_owned(process: subprocess.Popen[bytes]) -> None:
        if process.poll() is not None:
            return
        if os.name == "nt":
            subprocess.run([str(Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "taskkill.exe"), "/PID", str(process.pid), "/T", "/F"],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           shell=False, creationflags=subprocess.CREATE_NO_WINDOW, timeout=15, check=False)
        else:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)

    def _run(self, job: _Job) -> None:
        record = job.record
        job_dir, source, macro = (Path(record[k]) for k in ("job_dir", "source", "macro"))
        timed_out = False
        try:
            if job.cancellation.is_set():
                return
            env = os.environ.copy()
            env.update(STARCCM_MCP_REQUEST=str(job_dir / "request.properties"), STARCCM_MCP_SOURCE=str(source),
                       STARCCM_MCP_OUTPUT=str(job_dir), STARCCM_MCP_OPERATION=record["operation"])
            with (job_dir / "starccm.log").open("wb") as log:
                with self._lock:
                    if job.cancellation.is_set():
                        return
                    job.process = self._launch(macro, source, job_dir, env, log)
                    record.update(status="running", started_at=_now(), pid=job.process.pid)
                    self._persist(job)
                start = time.monotonic()
                while job.process.poll() is None:
                    if job.cancellation.wait(0.2):
                        self._terminate_owned(job.process)
                        break
                    if time.monotonic() - start > self.config.timeout_seconds:
                        timed_out = True
                        self._terminate_owned(job.process)
                        break
                code = job.process.wait()
            with self._lock:
                record["returncode"] = code
                if job.cancellation.is_set():
                    record["status"] = "cancelled"
                    return
                if timed_out:
                    raise RuntimeError(f"STAR-CCM+ exceeded the configured timeout ({self.config.timeout_seconds} seconds)")
                if code != 0:
                    raise RuntimeError(f"STAR-CCM+ exited with code {code}; inspect log_tail")
                if record["operation"] == "recorded_sections":
                    metadata = job_dir / "sections.json"
                    if not metadata.is_file() or not 0 < metadata.stat().st_size <= 16 * 1024 * 1024:
                        raise RuntimeError("The recorded-section backend did not produce a bounded sections.json")
                    sections = json.loads(metadata.read_text(encoding="utf-8-sig"))
                    request = json.loads((job_dir / "request.json").read_text(encoding="utf-8"))
                    expected_images = _check_sections_metadata(sections, request)
                    images = []
                    for path in sorted(job_dir.glob("*.png")):
                        if not is_within(path.resolve(), job_dir) or path.stat().st_size == 0:
                            raise RuntimeError("A recorded-section image is empty or outside its job directory")
                        with path.open("rb") as stream:
                            if stream.read(8) != b"\x89PNG\r\n\x1a\n":
                                raise RuntimeError("A recorded-section output is not a PNG")
                        images.append(path.name)
                    if set(images) != set(expected_images):
                        raise RuntimeError("The recorded-section backend must produce exactly the requested temperature/speed PNG pairs")
                    _write_json(job_dir / "result.json", {
                        "ok": True, "complete": True, "operation": "recorded_sections",
                        "source_file_unchanged": _fingerprint(source) == record["source_before"],
                        "history_file_unchanged": _fingerprint(source) == record["history_before"],
                        "iteration_unchanged": True, "no_solver_run": True, "no_mesh_generation": True,
                        "images": images, "metadata": "sections.json", "image_count": len(images),
                        "reader": "recorded SIMH section data, independent Python subprocess",
                    })
                result_file = job_dir / "result.json"
                if not result_file.is_file() or result_file.stat().st_size > 16 * 1024 * 1024:
                    raise RuntimeError("The macro did not produce a bounded result.json completion record")
                result = json.loads(result_file.read_text(encoding="utf-8-sig"))
                if not isinstance(result, dict) or result.get("ok") is not True or result.get("complete") is not True:
                    raise RuntimeError("The macro did not report ok=true and complete=true")
                if any(result.get(key) is not True for key in ("source_file_unchanged", "iteration_unchanged")):
                    raise RuntimeError("The macro must confirm source_file_unchanged=true and iteration_unchanged=true")
                if "history" in record and result.get("history_file_unchanged") is not True:
                    raise RuntimeError("The macro must confirm history_file_unchanged=true")
                if record["operation"] == "repair_bindings" and record.get("dry_run") is False:
                    repaired = job_dir / "repaired.sim"
                    if not repaired.is_file() or repaired.stat().st_size == 0 or repaired.resolve() == source:
                        raise RuntimeError("Repair did not produce the required fresh repaired.sim copy")
                record.update(status="completed", result_summary=_result_summary(result), result_bytes=result_file.stat().st_size)
        except Exception as exc:
            with self._lock:
                record.update(status="cancelled" if job.cancellation.is_set() else "failed", error=f"{type(exc).__name__}: {exc}")
        finally:
            with self._lock:
                if job.cancellation.is_set() and record["status"] in ACTIVE_STATES:
                    record["status"] = "cancelled"
                try:
                    after = _fingerprint(source)
                except OSError:
                    after = None
                record["source_after"] = after
                record["source_file_unchanged"] = after == record["source_before"]
                if not record["source_file_unchanged"]:
                    record.update(status="failed", error="Input SIM metadata changed during execution; the source preservation check failed")
                if "history" in record:
                    try:
                        history_after = _fingerprint(Path(record["history"]))
                    except OSError:
                        history_after = None
                    record["history_after"] = history_after
                    record["history_file_unchanged"] = history_after == record["history_before"]
                    if not record["history_file_unchanged"]:
                        record.update(status="failed", error="Input SIMH metadata changed during execution; history preservation check failed")
                record["finished_at"] = _now()
                record["artifacts"] = [str(p) for p in sorted(job_dir.iterdir()) if p.is_file() and p.name != "job.json"]
                self._persist(job)
