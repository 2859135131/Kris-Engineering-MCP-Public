"""Tests for async JobManager concurrency lock, log tailing, and cancellation."""

import sys
import time
from pathlib import Path

from fluent_mcp.job_manager import BusyJobError, JobManager


def test_job_manager_lock_and_completion(tmp_path: Path):
    jm = JobManager(tmp_path / "runs")
    wd = tmp_path / "work"
    wd.mkdir()
    log_p = tmp_path / "job.log"

    cmd = [sys.executable, "-c", "import time; print('hello'); time.sleep(0.6); print('done')"]
    rec = jm.submit_subprocess_job("c1", "solve", cmd, wd, log_p)
    assert rec.status == "running"

    # Second concurrent job must fail immediately with BusyJobError
    try:
        jm.submit_subprocess_job("c2", "mesh", cmd, wd, log_p)
        assert False, "Expected BusyJobError"
    except BusyJobError as exc:
        assert exc.active_job_id == rec.job_id

    for _ in range(30):
        st = jm.get_job_status(rec.job_id)
        if st["status"] == "completed":
            break
        time.sleep(0.1)
    assert st["status"] == "completed"
    assert any("done" in ln for ln in st["log_tail"])


def test_job_manager_cancellation(tmp_path: Path):
    jm = JobManager(tmp_path / "runs")
    wd = tmp_path / "work2"
    wd.mkdir()
    log_p = tmp_path / "job2.log"

    cmd = [sys.executable, "-c", "import time; time.sleep(30)"]
    rec = jm.submit_subprocess_job("c1", "solve", cmd, wd, log_p)
    res = jm.cancel_job(rec.job_id)
    assert res["status"] == "cancelled"
