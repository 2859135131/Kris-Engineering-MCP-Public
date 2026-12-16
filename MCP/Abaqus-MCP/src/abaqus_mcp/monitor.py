"""Bounded analysis-file evidence, independent of the hub's postprocessing jobs."""
import re
from pathlib import Path

from .config import Config, is_within

TERMINAL = {
    "failed": re.compile(r"ABAQUS JOB .* (?:ABORTED|FAILED)|THE ANALYSIS HAS NOT BEEN COMPLETED|"
                         r"\bA N A L Y S I S\s+T E R M I N A T E D\b", re.I),
    "terminated": re.compile(r"ABAQUS JOB .* TERMINATED|USER REQUESTED TERMINATION", re.I),
    "completed": re.compile(r"ABAQUS JOB .* COMPLETED|THE ANALYSIS HAS COMPLETED SUCCESSFULLY", re.I),
}
DIAGNOSTIC = re.compile(r"^\s*(?:\*{2,}\s*|ABAQUS\s+)(ERROR|WARNING)\b", re.I | re.M)
TAIL_BYTES = 262144


def monitor(config: Config, filename: str, since: float | None) -> dict:
    candidate = Path(filename)
    if not candidate.is_absolute() or candidate.suffix.lower() not in {".sta", ".log", ".dat", ".msg"}:
        raise ValueError("Supply an absolute path to an analysis .sta, .log, .dat or .msg file")
    sources = {}
    for extension in ("log", "sta", "dat", "msg", "lck"):
        path = candidate.with_suffix("." + extension).resolve()
        if not any(is_within(path, root) for root in config.allowed_roots) or is_within(path, config.output_root):
            raise ValueError("Analysis files must be under authorized inputs, outside the output directory")
        if path.is_file() and (since is None or path.stat().st_mtime >= since):
            sources[extension] = path
    if not sources:
        raise ValueError("No matching analysis files in the requested time range")
    evidence = set()
    counts = {"error": 0, "warning": 0}
    for extension, path in sources.items():
        if extension == "lck":
            continue
        with path.open("rb") as stream:
            stream.seek(0, 2)
            stream.seek(max(0, stream.tell() - TAIL_BYTES))
            tail = stream.read(TAIL_BYTES).decode("utf-8", "replace")
        for diagnostic in DIAGNOSTIC.findall(tail):
            counts[diagnostic.lower()] += 1
        if extension in {"log", "sta"}:
            evidence.update(state for state, pattern in TERMINAL.items() if pattern.search(tail))
    state = "unknown"
    if len(evidence) == 1 and "lck" not in sources:
        state = next(iter(evidence))
        if state == "completed" and counts["error"]:
            state = "unknown"
    return {"file_state": state, "markers": sorted(evidence), "files": sorted(sources),
            "tail_counts": counts, "tail_bytes_per_file": TAIL_BYTES, "lock_present": "lck" in sources}
