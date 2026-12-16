"""COMSOL tools. Native calls run in a fresh process, never in the stdio server."""
import csv
import json
import math
import os
import subprocess
import sys
import tempfile
from importlib.metadata import version
from pathlib import Path
from typing import Annotated, Literal

from mcp.server.fastmcp import FastMCP
from pydantic import Field

mcp = FastMCP("COMSOL Multiphysics", instructions=(
    "Only use trusted copies. Native requests start COMSOL and may consume a license. "
    "Inspect first. Never request a solve without explicit user approval."
))
Offset = Annotated[int, Field(ge=0)]
Limit = Annotated[int, Field(ge=1, le=200)]


def source(filename: str, extension: str) -> Path:
    root = Path(os.getenv("COMSOL_INPUT_ROOT", ""))
    if not root.is_absolute() or not root.is_dir():
        raise ValueError("Set COMSOL_INPUT_ROOT to a trusted directory")
    if not filename or ":" in filename or Path(filename).anchor:
        raise ValueError("Use a relative file name")
    root = root.resolve()
    path = (root / filename).resolve()
    if not path.is_relative_to(root) or path.suffix.lower() != extension or not path.is_file():
        raise ValueError("Expected an authorized " + extension + " file")
    return path


def native(filename: str, action: str, **options) -> dict:
    model = source(filename, ".mph")
    if os.getenv("COMSOL_ENABLE_NATIVE") != "1":
        raise ValueError("Native access is disabled; set COMSOL_ENABLE_NATIVE=1 locally")
    request = json.dumps({"model": str(model), "action": action, **options})
    worker = Path(__file__).resolve().with_name("worker.py")
    with tempfile.TemporaryDirectory(prefix="comsol-mcp-") as directory:
        result_file = Path(directory) / "response.json"
        try:
            result = subprocess.run(
                [sys.executable, "-I", str(worker)], cwd=directory, input=request.encode(),
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=900,
            )
        except subprocess.TimeoutExpired:
            raise ValueError("COMSOL worker timed out; check local processes before retrying") from None
        if result.returncode or not result_file.is_file():
            raise ValueError("COMSOL failed; check installation, license, model and selection locally")
        response = json.loads(result_file.read_text(encoding="utf-8"))
    if "error" in response:
        raise ValueError(response["error"])
    return response


@mcp.tool()
def comsol_doctor() -> dict:
    """Check adapter settings without starting COMSOL or probing a license."""
    root = Path(os.getenv("COMSOL_INPUT_ROOT", ""))
    enabled = os.getenv("COMSOL_ENABLE_NATIVE") == "1"
    return {"mph": version("mph"), "input_ready": root.is_absolute() and root.is_dir(),
            "native_enabled": enabled, "solve_enabled": enabled and os.getenv("COMSOL_ENABLE_SOLVE") == "1"}


@mcp.tool()
def comsol_inspect_model(filename: str) -> dict:
    """Open a trusted relative .mph file; list components, physics, studies and stored datasets."""
    return native(filename, "inspect")


@mcp.tool()
def comsol_list_parameters(filename: str, offset: Offset = 0, limit: Limit = 50) -> dict:
    """Page through original parameter expressions and descriptions without evaluating them."""
    return native(filename, "parameters", offset=offset, limit=limit)


@mcp.tool()
def comsol_solution_values(filename: str, dataset: str, axis: Literal["inner", "outer"] = "inner",
                           offset: Offset = 0, limit: Limit = 50) -> dict:
    """Return saved inner (e.g. time) or outer (sweep) solution indices and values, not field data."""
    return native(filename, "values", dataset=dataset, axis=axis, offset=offset, limit=limit)


@mcp.tool()
def comsol_solve_study(filename: str, study: str, confirm: bool = False) -> dict:
    """Run one named study in memory with explicit approval. No save; returns solution and dataset names."""
    if not confirm or os.getenv("COMSOL_ENABLE_SOLVE") != "1" or not study.strip():
        raise ValueError("Requires a named study, local COMSOL_ENABLE_SOLVE=1 and confirm=true")
    return native(filename, "solve", study=study)


@mcp.tool()
def comsol_summarize_table(filename: str, column: Annotated[int, Field(ge=0)]) -> dict:
    """Summarize a zero-based numeric column in a comma-separated COMSOL table, skipping % comments."""
    path = source(filename, ".csv")
    if path.stat().st_size > 16 * 1024 * 1024:
        raise ValueError("Table exceeds 16 MiB")
    count = 0
    minimum, maximum = math.inf, -math.inf
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.reader(stream):
            if not row or row[0].lstrip().startswith("%"):
                continue
            try:
                value = float(row[column])
            except (ValueError, IndexError):
                raise ValueError("Missing or nonnumeric table value") from None
            if not math.isfinite(value):
                raise ValueError("Nonfinite table value")
            count += 1
            minimum, maximum = min(minimum, value), max(maximum, value)
    if not count:
        raise ValueError("No data rows")
    return {"count": count, "column": column, "minimum": minimum, "maximum": maximum}


if __name__ == "__main__":
    mcp.run(transport="stdio")
