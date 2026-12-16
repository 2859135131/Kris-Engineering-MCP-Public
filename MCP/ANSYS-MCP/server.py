"""Bounded Ansys Workbench and exported-results adapter."""
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Annotated

from mcp.server.fastmcp import FastMCP
from pydantic import Field, FiniteFloat

from verification import Equation, equations, refinement

mcp = FastMCP("Ansys Workbench", instructions=(
    "Use exported tables for offline checks. Only inspect trusted disposable project copies. "
    "Workbench may create lock files, use licenses and access project dependencies."
))
PROGRAMS = {
    "RUNWB2": "Framework/bin/Win64/RunWB2.exe",
    "MECHANICAL": "aisol/bin/winx64/AnsysWBU.exe",
    "MAPDL": "ansys/bin/winx64/ANSYS{release}.exe",
    "FLUENT": "fluent/ntbin/win64/fluent.exe",
    "SPACECLAIM": "scdm/SpaceClaim.exe",
    "CFX_SOLVE": "CFX/bin/cfx5solve.exe",
    "CFX_PRE": "CFX/bin/cfx5pre.exe",
    "CFX_POST": "CFX/bin/cfx5post.exe",
    "ICEM_CFD": "icemcfd/win64_amd/bin/icemcfd.bat",
    "SYSTEM_COUPLING": "SystemCoupling/bin/systemcoupling.bat",
}


def installation():
    root = Path(os.getenv("ANSYS_ROOT", ""))
    match = re.fullmatch(r"v(\d{3})", root.name, re.I)
    release = match[1] if match else ""
    paths = {}
    if root.is_absolute() and root.is_dir():
        for key, suffix in PROGRAMS.items():
            if key == "MAPDL" and not release:
                continue
            candidate = root / suffix.format(release=release)
            if candidate.is_file():
                paths[key] = candidate
    return release, paths


def source(filename: str, extension: str) -> Path:
    root = Path(os.getenv("ANSYS_INPUT_ROOT", ""))
    if not root.is_absolute() or not root.is_dir():
        raise ValueError("Set ANSYS_INPUT_ROOT to a trusted directory")
    if not filename or ":" in filename or Path(filename).anchor:
        raise ValueError("Use a relative file name")
    root = root.resolve()
    path = (root / filename).resolve()
    if not path.is_relative_to(root) or path.suffix.lower() != extension or not path.is_file():
        raise ValueError("Expected an authorized " + extension + " file")
    if extension == ".csv" and path.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("CSV exceeds 8 MiB")
    return path


@mcp.tool()
def ansys_doctor() -> dict:
    """List detected Ansys components under ANSYS_ROOT without launching them."""
    release, paths = installation()
    root = Path(os.getenv("ANSYS_INPUT_ROOT", ""))
    return {"release": release, "installed": sorted(paths),
            "input_ready": root.is_absolute() and root.is_dir(),
            "workbench_enabled": os.getenv("ANSYS_ENABLE_WORKBENCH") == "1"}


@mcp.tool()
def ansys_inspect_workbench(filename: str) -> dict:
    """Run a fixed batch journal on a trusted .wbpj copy. No update, edit, solve or save command."""
    if os.getenv("ANSYS_ENABLE_WORKBENCH") != "1":
        raise ValueError("Set ANSYS_ENABLE_WORKBENCH=1 locally to enable native inspection")
    project = source(filename, ".wbpj")
    launcher = installation()[1].get("RUNWB2")
    if not launcher:
        raise ValueError("Set ANSYS_ROOT to the installed Ansys release directory")
    journal = Path(__file__).resolve().with_name("inspect.wbjn")
    with tempfile.TemporaryDirectory(prefix="ansys-mcp-") as directory:
        report = Path(directory) / "report.json"
        environment = {**os.environ, "XJTU_WB_PROJECT": str(project), "XJTU_WB_REPORT": str(report)}
        try:
            result = subprocess.run(
                [str(launcher), "-B", "-R", str(journal)], env=environment, cwd=directory,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=600,
            )
        except subprocess.TimeoutExpired:
            raise ValueError("Workbench timed out; check local processes before retrying") from None
        if result.returncode or not report.is_file() or report.stat().st_size > 4 * 1024 * 1024:
            raise ValueError("No usable Workbench report; check local license and project dependencies")
        return json.loads(report.read_text(encoding="utf-8-sig"))


@mcp.tool()
def ansys_verify_equations(filename: str, rules: Annotated[list[Equation], Field(min_length=1, max_length=50)]) -> dict:
    """Check signed linear balances in a metric,unit,value CSV. All terms must use the exact requested unit."""
    return equations(source(filename, ".csv"), rules)


@mcp.tool()
def ansys_check_refinement(filename: str, quantity: str, unit: str, tolerance: FiniteFloat,
                           atol: FiniteFloat = 0) -> dict:
    """Compare the last two changes over at least three mesh spacings. This is not a convergence proof."""
    return refinement(source(filename, ".csv"), quantity, unit, tolerance, atol)


if __name__ == "__main__":
    mcp.run(transport="stdio")
