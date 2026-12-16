"""Isolated background postprocessing processes. This module never submits an analysis."""
from __future__ import annotations

import json
import os
import re
import struct
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .config import Config, is_within


def fingerprint(path: Path) -> dict:
    value = path.stat()
    return {"size": value.st_size, "mtime_ns": value.st_mtime_ns}


def launcher_arguments(executable: Path, operation: str, adapter: Path, request: Path) -> list[str] | str:
    if operation in {"inspect", "list_history", "export_history", "field_summary", "mesh_modal_summary"}:
        arguments = [str(executable), "python", str(adapter), str(request)]
    elif operation == "export":
        arguments = [str(executable), "viewer", "noGUI=" + str(adapter), "--", str(request)]
    else:
        raise ValueError("Unknown operation")
    if os.name == "nt" and executable.suffix.lower() in {".bat", ".cmd"}:
        # cmd expands percent variables even inside quotes. Reject those and other
        # shell syntax in local launcher/output paths, then quote every argument.
        if any(any(char in arg for char in '%!\r\n"&|<>^') for arg in arguments):
            raise ValueError("Batch launcher and output paths cannot contain cmd shell metacharacters")
        command = " ".join('"' + arg + '"' for arg in arguments)
        # Pass a complete Windows command line. A list would cause Python's C
        # runtime quoting to backslash-escape the quotes required by cmd /s /c.
        return '"' + os.environ.get("COMSPEC", "cmd.exe") + '" /d /s /c "' + command + '"'
    return arguments


class JobManager:
    def __init__(self, config: Config):
        self.config = config
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="abaqus-post")
        self.records: dict[str, dict] = {}
        self.lock = threading.RLock()

    def doctor(self) -> dict:
        exe = self.config.executable
        return {
            "executable": str(exe) if exe else None,
            "executable_exists": bool(exe and exe.is_file()),
            "allowed_roots": [str(p) for p in self.config.allowed_roots],
            "roots_configured": bool(self.config.allowed_roots),
            "output_root": str(self.config.output_root),
            "timeout_seconds": self.config.timeout_seconds,
            "native_rendering": "Abaqus/Viewer noGUI; requires a working local Viewer license and graphics backend",
            "source_access": "openOdb(readOnly=True); no solve or save command is exposed",
        }

    def _save(self, record: dict) -> None:
        target = Path(record["job_dir"]) / "job.json"
        temporary = target.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(target)

    def submit(self, operation: str, odb_path: str, figures: list[dict] | None = None,
               include_power: bool = True, *, history: dict | None = None, field: dict | None = None,
               mesh: dict | None = None) -> dict:
        if operation not in {"inspect", "export", "plate_report", "list_history", "export_history", "field_summary", "mesh_modal_summary"}:
            raise ValueError("Unknown operation")
        source = self.config.input_odb(odb_path)
        executable = self.config.require_executable()
        job_id = uuid.uuid4().hex
        directory = self.config.output_root / "jobs" / job_id
        directory.mkdir(parents=True, exist_ok=False)
        request = {"operation": operation, "odb_path": str(source), "output_dir": str(directory)}
        if history is not None:
            request["history"] = history
        if field is not None:
            request["field"] = field
        if mesh is not None:
            request["mesh"] = mesh
        if operation == "plate_report":
            request.update(abaqus_executable=str(executable), include_power=include_power,
                           timeout_seconds=self.config.timeout_seconds)
        if figures is not None:
            request["figures"] = figures
        request_file = directory / "request.json"
        request_file.write_text(json.dumps(request, ensure_ascii=False, indent=2), encoding="utf-8")
        adapter = Path(__file__).parent / "native" / "adapter.py"
        command = ([sys.executable, "-m", "abaqus_mcp.plate.runner", str(request_file)]
                   if operation == "plate_report" else
                   launcher_arguments(executable, operation, adapter, request_file))
        record = {
            "job_id": job_id, "operation": operation, "status": "queued",
            "source": str(source), "source_before": fingerprint(source),
            "job_dir": str(directory), "created_at": time.time(),
            "result_path": str(directory / "result.json"), "log_path": str(directory / "process.log"),
        }
        with self.lock:
            self.records[job_id] = record
            self._save(record)
        self.executor.submit(self._run, job_id, command)
        return dict(record)

    def _run(self, job_id: str, command: list[str] | str) -> None:
        record = self.records[job_id]
        with self.lock:
            record.update(status="running", started_at=time.time())
            self._save(record)
        process = None
        try:
            with Path(record["log_path"]).open("wb") as stream:
                process = subprocess.Popen(
                    command, cwd=record["job_dir"], stdout=stream, stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                try:
                    code = process.wait(timeout=self.config.timeout_seconds)
                except subprocess.TimeoutExpired:
                    if os.name == "nt":
                        subprocess.run(["taskkill", "/pid", str(process.pid), "/t", "/f"],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                    else:
                        process.kill()
                    process.wait(timeout=30)
                    raise TimeoutError("Abaqus postprocessing timed out")
            record["return_code"] = code
            result_path = Path(record["result_path"])
            if not result_path.exists():
                raise RuntimeError("Abaqus produced no result.json; inspect process.log")
            result = json.loads(result_path.read_text(encoding="utf-8"))
            if code or not result.get("success"):
                raise RuntimeError(result.get("error") or "Abaqus process exited with code %s" % code)
            if record["operation"] == "export_history":
                expected = Path(record["job_dir"]) / "history.csv"
                if (Path(result["csv_path"]) != expected or expected.resolve() != expected or
                        not expected.is_file() or not 1 <= result["samples"] <= 1_000_000):
                    raise RuntimeError("Invalid history artifact")
                with expected.open("rb") as stream:
                    header = stream.readline(64)
                    if header not in (b"frame_value,value\n", b"frame_value,real,imaginary\n"):
                        raise RuntimeError("Invalid history CSV header")
                    if sum(1 for row in stream if row.strip()) != result["samples"]:
                        raise RuntimeError("Incomplete history CSV")
            if record["operation"] in {"export", "plate_report"}:
                artifacts = result.get("figures", [])
                if not artifacts:
                    raise RuntimeError("Renderer returned no figure artifacts")
                for artifact in artifacts:
                    path = Path(artifact["path"])
                    if not is_within(path.resolve(), Path(record["job_dir"]).resolve()):
                        raise RuntimeError("Adapter returned an artifact outside its job directory")
                    data = path.read_bytes()
                    if (len(data) < 45 or data[:8] != b"\x89PNG\r\n\x1a\n" or
                            data[12:16] != b"IHDR" or b"IEND" not in data[-12:]):
                        raise RuntimeError("Native renderer produced no valid PNG")
                    width, height = struct.unpack(">II", data[16:24])
                    if not width or not height:
                        raise RuntimeError("Native renderer produced an empty PNG")
                    artifact["pixel_width"], artifact["pixel_height"] = width, height
                result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            record["status"] = "completed"
        except Exception as exc:
            record.update(status="failed", error=str(exc))
        finally:
            try:
                record["source_after"] = fingerprint(Path(record["source"]))
                record["source_unchanged"] = record["source_after"] == record["source_before"]
                if not record["source_unchanged"]:
                    record.update(status="failed", error="Source ODB size or modification time changed during processing")
            except OSError as exc:
                record.update(status="failed", error="Source verification failed: " + str(exc))
            with self.lock:
                record["finished_at"] = time.time()
                self._save(record)

    def status(self, job_id: str, tail_lines: int = 20) -> dict[str, Any]:
        if not re.fullmatch(r"[a-f0-9]{32}", job_id):
            raise ValueError("Invalid job_id")
        directory = self.config.output_root / "jobs" / job_id
        path = directory / "job.json"
        if not path.is_file():
            raise ValueError("Unknown job_id")
        with self.lock:
            record = json.loads(path.read_text(encoding="utf-8"))
        log = directory / "process.log"
        if log.exists():
            with log.open("rb") as stream:
                stream.seek(max(0, log.stat().st_size - 32768))
                text = stream.read().decode("utf-8", errors="replace")
            record["log_tail"] = "\n".join(text.splitlines()[-min(200, max(0, tail_lines)):]) if tail_lines else ""
        return record

    def result(self, job_id: str) -> dict:
        status = self.status(job_id, tail_lines=0)
        if status["status"] not in {"completed", "failed"}:
            raise ValueError("Job has not finished; poll abaqus_job_status")
        path = Path(status["result_path"])
        return {"job": status, "result": json.loads(path.read_text(encoding="utf-8")) if path.exists() else None}
