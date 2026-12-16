"""Async background job manager with single-machine ANSYS concurrency lock and MPI cleanup."""

from __future__ import annotations

import os
import subprocess
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from pydantic import BaseModel, Field

from fluent_mcp.case_store import atomic_write_json
from fluent_mcp.config import get_runs_dir
from fluent_mcp.parsers import parse_fluent_transcript, parse_history_file


class BusyJobError(RuntimeError):
    """Raised when a heavy ANSYS job is already running."""

    def __init__(self, active_job_id: str, active_stage: str) -> None:
        self.active_job_id = active_job_id
        self.active_stage = active_stage
        super().__init__(
            f"Another heavy ANSYS job '{active_job_id}' ({active_stage}) is already running. "
            "Poll it with get_job_status or cancel it with cancel_job before starting a new one."
        )


class JobRecord(BaseModel):
    """Persistent job status record."""

    job_id: str
    case_id: str
    stage: str
    status: str  # queued | running | completed | failed | cancelled
    created_at: str
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    command: Optional[List[str]] = None
    workdir: Optional[str] = None
    log_file: Optional[str] = None
    active_pid: Optional[int] = None
    return_code: Optional[int] = None
    current_substage: Optional[str] = None
    completed_substages: List[str] = Field(default_factory=list)
    target_iterations: Optional[int] = None
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class JobManager:
    """Manages async ANSYS subprocesses and multi-stage pipelines."""

    def __init__(self, runs_dir: Optional[Path] = None) -> None:
        self.runs_dir = Path(runs_dir) if runs_dir else get_runs_dir()
        self.jobs_dir = self.runs_dir / "_jobs"
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self._ansys_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._active_job_id: Optional[str] = None
        self._active_stage: Optional[str] = None
        self._cancel_events: Dict[str, threading.Event] = {}
        self._processes: Dict[str, subprocess.Popen[str]] = {}
        self._threads: Dict[str, threading.Thread] = {}

    def _job_path(self, job_id: str) -> Path:
        return self.jobs_dir / f"{job_id}.json"

    def _save_record(self, rec: JobRecord) -> None:
        atomic_write_json(self._job_path(rec.job_id), rec.model_dump(mode="json"))

    def load_record(self, job_id: str) -> JobRecord:
        p = self._job_path(job_id)
        if not p.exists():
            raise FileNotFoundError(f"Job '{job_id}' not found")
        return JobRecord.model_validate_json(p.read_text(encoding="utf-8"))

    def update_record(self, job_id: str, **updates: Any) -> JobRecord:
        with self._state_lock:
            rec = self.load_record(job_id)
            for k, v in updates.items():
                if hasattr(rec, k):
                    setattr(rec, k, v)
            self._save_record(rec)
            return rec

    def _acquire_heavy_lock(self, job_id: str, stage: str) -> None:
        acquired = self._ansys_lock.acquire(blocking=False)
        if not acquired:
            raise BusyJobError(self._active_job_id or "unknown", self._active_stage or "unknown")
        self._active_job_id = job_id
        self._active_stage = stage

    def _release_heavy_lock(self) -> None:
        self._active_job_id = None
        self._active_stage = None
        if self._ansys_lock.locked():
            self._ansys_lock.release()

    def is_cancelled(self, job_id: str) -> bool:
        ev = self._cancel_events.get(job_id)
        return ev.is_set() if ev else False

    def register_process(self, job_id: str, proc: subprocess.Popen[str]) -> None:
        with self._state_lock:
            self._processes[job_id] = proc
        self.update_record(job_id, active_pid=proc.pid)

    def clear_process(self, job_id: str) -> None:
        with self._state_lock:
            self._processes.pop(job_id, None)
        self.update_record(job_id, active_pid=None)

    def run_subprocess_tracked(
        self,
        job_id: str,
        cmd: List[str],
        workdir: Path,
        log_file: Path,
        env: Optional[Dict[str, str]] = None,
    ) -> int:
        """Run a subprocess while attaching it to job_id for live cancellation."""
        log_file.parent.mkdir(parents=True, exist_ok=True)
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        merged_env = os.environ.copy()
        if env:
            merged_env.update(env)

        with log_file.open("a", encoding="utf-8", errors="replace") as lf:
            lf.write(f"\n[JobManager] Executing: {' '.join(cmd)}\n")
            lf.flush()
            proc = subprocess.Popen(
                cmd,
                cwd=str(workdir),
                stdout=lf,
                stderr=subprocess.STDOUT,
                text=True,
                env=merged_env,
                creationflags=creationflags,
            )
            self.register_process(job_id, proc)
            try:
                while proc.poll() is None:
                    if self.is_cancelled(job_id):
                        self._kill_pid_tree(proc.pid)
                        self._run_cleanup_bats(workdir)
                        raise InterruptedError(f"Job '{job_id}' cancelled by user.")
                    time.sleep(0.3)
                rc = proc.returncode
            finally:
                self.clear_process(job_id)
        return rc

    def submit_subprocess_job(
        self,
        case_id: str,
        stage: str,
        cmd: List[str],
        workdir: Path,
        log_file: Path,
        target_iterations: Optional[int] = None,
        on_success: Optional[Callable[[], Dict[str, Any]]] = None,
        on_failure: Optional[Callable[[str], None]] = None,
        wait_seconds: float = 0.0,
    ) -> JobRecord:
        """Submit an async subprocess job guarded by the single-machine lock."""
        job_id = f"{stage}_{uuid.uuid4().hex[:8]}"
        self._acquire_heavy_lock(job_id, stage)
        cancel_ev = threading.Event()
        self._cancel_events[job_id] = cancel_ev

        rec = JobRecord(
            job_id=job_id,
            case_id=case_id,
            stage=stage,
            status="running",
            created_at=_utc_now_iso(),
            started_at=_utc_now_iso(),
            command=cmd,
            workdir=str(workdir),
            log_file=str(log_file),
            target_iterations=target_iterations,
        )
        self._save_record(rec)

        def _worker() -> None:
            try:
                rc = self.run_subprocess_tracked(job_id, cmd, workdir, log_file)
                if rc != 0:
                    err = f"Process exited with return code {rc}. Check log: {log_file}"
                    if on_failure:
                        on_failure(err)
                    self.update_record(
                        job_id,
                        status="failed",
                        return_code=rc,
                        finished_at=_utc_now_iso(),
                        error=err,
                    )
                else:
                    res = on_success() if on_success else {}
                    self.update_record(
                        job_id,
                        status="completed",
                        return_code=0,
                        finished_at=_utc_now_iso(),
                        result=res,
                    )
            except InterruptedError as exc:
                if on_failure:
                    on_failure(str(exc))
                self.update_record(
                    job_id,
                    status="cancelled",
                    finished_at=_utc_now_iso(),
                    error=str(exc),
                )
            except Exception as exc:
                err = repr(exc)
                if on_failure:
                    on_failure(err)
                self.update_record(
                    job_id,
                    status="failed",
                    finished_at=_utc_now_iso(),
                    error=err,
                )
            finally:
                self._release_heavy_lock()

        t = threading.Thread(target=_worker, name=f"job-{job_id}", daemon=True)
        self._threads[job_id] = t
        t.start()
        if wait_seconds > 0:
            t.join(timeout=wait_seconds)
        return self.load_record(job_id)

    def submit_callable_job(
        self,
        case_id: str,
        stage: str,
        fn: Callable[[str], Dict[str, Any]],
        workdir: Path,
        log_file: Path,
        target_iterations: Optional[int] = None,
        wait_seconds: float = 0.0,
    ) -> JobRecord:
        """Submit a multi-stage orchestrator or sweep callable guarded by the single-machine lock."""
        job_id = f"{stage}_{uuid.uuid4().hex[:8]}"
        self._acquire_heavy_lock(job_id, stage)
        cancel_ev = threading.Event()
        self._cancel_events[job_id] = cancel_ev

        rec = JobRecord(
            job_id=job_id,
            case_id=case_id,
            stage=stage,
            status="running",
            created_at=_utc_now_iso(),
            started_at=_utc_now_iso(),
            workdir=str(workdir),
            log_file=str(log_file),
            target_iterations=target_iterations,
        )
        self._save_record(rec)

        def _worker() -> None:
            try:
                result = fn(job_id)
                if self.is_cancelled(job_id):
                    self.update_record(
                        job_id,
                        status="cancelled",
                        finished_at=_utc_now_iso(),
                        error="Cancelled by user.",
                    )
                else:
                    self.update_record(
                        job_id,
                        status="completed",
                        return_code=0,
                        finished_at=_utc_now_iso(),
                        result=result,
                    )
            except InterruptedError as exc:
                self.update_record(
                    job_id,
                    status="cancelled",
                    finished_at=_utc_now_iso(),
                    error=str(exc),
                )
            except Exception as exc:
                self.update_record(
                    job_id,
                    status="failed",
                    finished_at=_utc_now_iso(),
                    error=repr(exc),
                )
            finally:
                self._release_heavy_lock()

        t = threading.Thread(target=_worker, name=f"job-{job_id}", daemon=True)
        self._threads[job_id] = t
        t.start()
        if wait_seconds > 0:
            t.join(timeout=wait_seconds)
        return self.load_record(job_id)

    def get_job_status(self, job_id: str, tail_lines: int = 40) -> Dict[str, Any]:
        """Return job state, log tail, and live Fluent transcript/monitor progress."""
        rec = self.load_record(job_id)
        payload = rec.model_dump(mode="json")

        if rec.log_file and Path(rec.log_file).exists():
            lines = Path(rec.log_file).read_text(encoding="utf-8", errors="replace").splitlines()
            payload["log_tail"] = lines[-tail_lines:] if tail_lines > 0 else []
        else:
            payload["log_tail"] = []

        # Live solver telemetry if transcript / monitor files exist in workdir
        if rec.workdir:
            wd = Path(rec.workdir)
            live: Dict[str, Any] = {}
            trns = list(wd.glob("*.trn"))
            if not trns and (wd.parent / "logs").exists():
                trns = list((wd.parent / "logs").glob("*.trn"))
            if trns:
                latest_trn = max(trns, key=lambda p: p.stat().st_mtime)
                trn_data = parse_fluent_transcript(latest_trn)
                live["transcript"] = latest_trn.name
                live["latest_iter"] = trn_data.get("latest_iter")
                live["latest_residuals"] = trn_data.get("latest_residuals")
                if rec.target_iterations and trn_data.get("latest_iter"):
                    live["progress_pct"] = round(
                        min(100.0, trn_data["latest_iter"] / rec.target_iterations * 100.0), 1
                    )
            for out_name in ("cd_history.out", "drag_history.out", "dp_history.out", "tmax_history.out"):
                out_p = wd / out_name
                if out_p.exists():
                    try:
                        h = parse_history_file(out_p, tail_window=20)
                        live[out_name] = {"last_iter": h["last_iter"], "last_value": h["last_value"]}
                    except Exception:
                        pass
            if live:
                payload["live_progress"] = live

        return payload

    def cancel_job(self, job_id: str) -> Dict[str, Any]:
        """Request cancellation, kill active process tree, and invoke Fluent cleanup scripts."""
        rec = self.load_record(job_id)
        if rec.status not in ("running", "queued"):
            return {
                "job_id": job_id,
                "status": rec.status,
                "message": f"Job '{job_id}' is already in terminal state '{rec.status}'.",
            }

        ev = self._cancel_events.get(job_id)
        if ev is not None:
            ev.set()

        pid = rec.active_pid
        with self._state_lock:
            proc = self._processes.get(job_id)
            if proc is not None and pid is None:
                pid = proc.pid

        if pid is not None:
            self._kill_pid_tree(pid)
        if rec.workdir:
            self._run_cleanup_bats(Path(rec.workdir))

        updated = self.update_record(
            job_id,
            status="cancelled",
            active_pid=None,
            finished_at=_utc_now_iso(),
            error="Cancelled via cancel_job.",
        )
        return {
            "job_id": job_id,
            "status": updated.status,
            "killed_pid": pid,
            "message": f"Cancellation triggered for job '{job_id}'.",
        }

    def _kill_pid_tree(self, pid: int) -> None:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        else:
            try:
                os.kill(pid, 9)
            except OSError:
                pass

    def _run_cleanup_bats(self, workdir: Path) -> None:
        if not workdir.exists():
            return
        for bat in workdir.glob("cleanup-fluent-*.bat"):
            try:
                subprocess.run(
                    ["cmd", "/c", str(bat)],
                    cwd=str(workdir),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=10,
                    check=False,
                )
            except Exception:
                pass


_GLOBAL_JOB_MANAGER: Optional[JobManager] = None


def get_job_manager(runs_dir: Optional[Path] = None) -> JobManager:
    """Return process-wide singleton JobManager (or recreate if runs_dir changed)."""
    global _GLOBAL_JOB_MANAGER
    target_dir = Path(runs_dir) if runs_dir else get_runs_dir()
    if _GLOBAL_JOB_MANAGER is None or _GLOBAL_JOB_MANAGER.runs_dir.resolve() != target_dir.resolve():
        _GLOBAL_JOB_MANAGER = JobManager(target_dir)
    return _GLOBAL_JOB_MANAGER
