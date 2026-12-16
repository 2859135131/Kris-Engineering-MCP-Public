"""Read an exported numeric monitor table without opening a SIM or launching STAR."""
from __future__ import annotations

import csv
import math
from collections import deque
from statistics import fmean, pstdev

from .config import Config


def analyze(config: Config, csv_path: str, axis: str | None, monitors: list[str] | None,
            window: int, max_abs: float | None) -> dict:
    path = config.validate_monitor_csv(csv_path)
    before = path.stat()
    if before.st_size > 32 * 1024 * 1024:
        raise ValueError("Monitor CSV exceeds 32 MiB")
    if not 2 <= window <= 10000 or (max_abs is not None and (not math.isfinite(max_abs) or max_abs < 0)):
        raise ValueError("Use a window of 2–10000 samples and a finite nonnegative max_abs")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        first = stream.readline(16385)
        if not first.strip() or len(first) > 16384:
            raise ValueError("Expected one CSV header line up to 16384 characters")
        delimiter = ";" if first.count(";") > first.count(",") else ","
        headers = [name.strip() for name in next(csv.reader([first], delimiter=delimiter, strict=True))]
        if not 2 <= len(headers) <= 256 or len(set(headers)) != len(headers) or not all(headers):
            raise ValueError("Expected 2–256 distinct, nonempty column names")
        axis = headers[0] if axis is None else axis
        if axis not in headers:
            raise ValueError("Axis column not found")
        selected = [name for name in headers if name != axis] if monitors is None else monitors
        if (not 1 <= len(selected) <= 16 or len(set(selected)) != len(selected)
                or any(name not in headers or name == axis for name in selected)):
            raise ValueError("Select 1–16 distinct monitor columns, excluding the axis")
        indices = [headers.index(name) for name in [axis, *selected]]
        tail = deque(maxlen=window)
        samples = 0
        for line, row in enumerate(csv.reader(stream, delimiter=delimiter, strict=True), 2):
            if not row:
                continue
            if len(row) != len(headers):
                raise ValueError(f"Wrong number of fields at record {line}")
            try:
                values = [float(row[index]) for index in indices]
            except ValueError:
                raise ValueError(f"Missing or invalid number at record {line}") from None
            if not all(math.isfinite(number) for number in values):
                raise ValueError(f"Non-finite number at record {line}")
            if tail and values[0] <= tail[-1][0]:
                raise ValueError(f"Axis must increase strictly; split restarts before record {line}")
            tail.append(values)
            samples += 1
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError("Monitor file changed during reading; use a stable copy")
    if samples < 2:
        raise ValueError("At least two samples are required")
    results = []
    for index, name in enumerate(selected, 1):
        values = [row[index] for row in tail]
        peak = max(map(abs, values))
        delta = values[-1] - values[0]
        if not math.isfinite(delta):
            raise ValueError("Monitor change exceeds numeric range")
        results.append({"name": name, "first": values[0], "last": values[-1], "delta": delta,
                        "min": min(values), "max": max(values), "mean": fmean(values),
                        "population_stddev": pstdev(values), "peak_abs": peak,
                        "within_max_abs": peak <= max_abs if max_abs is not None and samples >= window else None})
    return {"axis": axis, "samples": samples, "window_requested": window, "window_used": len(tail),
            "window_complete": samples >= window, "axis_start": tail[0][0], "axis_end": tail[-1][0],
            "max_abs": max_abs, "monitors": results, "read_only": True,
            "scope": "Tail samples only, as exported. No normalization or solver convergence verdict."}
