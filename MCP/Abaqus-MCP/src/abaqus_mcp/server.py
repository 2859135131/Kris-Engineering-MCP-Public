"""Standard MCP stdio entry point."""
from __future__ import annotations

from functools import lru_cache
from typing import Annotated

from mcp.server.fastmcp import FastMCP
from pydantic import Field, FiniteFloat

from .config import Config
from .jobs import JobManager
from .models import Contour
from .monitor import monitor

mcp = FastMCP("Abaqus Postprocessing", instructions=(
    "Inspect fields and frames before exporting contours. List history outputs before exporting a curve. "
    "Poll abaqus_job_status until completed or failed, then abaqus_read_job_result. "
    "A queued job is not an exported figure. Source ODBs are opened read-only. "
    "The tools never launch the analysis solver or save source ODBs. "
    "Use actual field names, set names and saved frame times returned by inspection."
))


@lru_cache(maxsize=1)
def manager() -> JobManager:
    return JobManager(Config.from_env())


@mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False})
def abaqus_doctor() -> dict:
    """Report installed launcher and configured input/output boundaries without starting Abaqus."""
    return manager().doctor()


@mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False})
def abaqus_inspect_odb(odb_path: str) -> dict:
    """Submit read-only native ODB metadata inspection. Returns steps, times, fields and sets."""
    return manager().submit("inspect", odb_path)


@mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False})
def abaqus_mesh_modal_summary(odb_path: str, step: str | None = None) -> dict:
    """Queue saved instance mesh counts/types and real frequency-extraction modes.

    Omit step to select the first FREQUENCY extraction step. Existing nonmodal
    steps produce an empty modes list with a selection reason. Poll the job and
    read its result. Near-zero thresholds are explicit numerical screening.
    """
    if step is not None and not step.strip():
        raise ValueError("Supply the exact step name returned by abaqus_inspect_odb")
    return manager().submit("mesh_modal_summary", odb_path, mesh={"step": step})


@mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False})
def abaqus_monitor_analysis(filename: str, since: Annotated[FiniteFloat, Field(ge=0)] | None = None) -> dict:
    """Check bounded log tails by absolute .sta/.log path, optionally filtering by Unix mtime. Not live CAE status."""
    return monitor(manager().config, filename, since)


@mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False})
def abaqus_field_summary(odb_path: str, step: str, variable: str, frame: int = -1,
                         component: str | None = None) -> dict:
    """Queue min/max/count for a real scalar field or an exact saved component (e.g. U2). No averaging."""
    if not step.strip() or not variable.strip() or (component is not None and not component.strip()):
        raise ValueError("Use exact names returned by abaqus_inspect_odb")
    return manager().submit("field_summary", odb_path, field={
        "step": step, "variable": variable, "frame": frame, "component": component,
    })


@mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False})
def abaqus_list_history_outputs(
    odb_path: str, step: str | None = None, offset: Annotated[int, Field(ge=0)] = 0,
    limit: Annotated[int, Field(ge=1, le=200)] = 50,
) -> dict:
    """Queue a page of exact region/variable pairs for one step (default: last). Follow next_offset."""
    return manager().submit("list_history", odb_path, history={"step": step, "offset": offset, "limit": limit})


@mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False})
def abaqus_export_history(odb_path: str, step: str, region: str, variable: str) -> dict:
    """Queue one exact saved history curve as CSV, preserving step time, frequency or mode and complex values."""
    if not all(name.strip() for name in (step, region, variable)):
        raise ValueError("Supply the exact step, history region and variable returned by abaqus_list_history_outputs")
    return manager().submit("export_history", odb_path, history={"step": step, "region": region, "variable": variable})


@mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False})
def abaqus_export_contours(odb_path: str, figures: list[Contour]) -> dict:
    """Export 1-100 native Viewer PNGs in one isolated job. No analysis is run.

    Scalar examples use variable=NT11. Stress uses variable=S and invariant=Mises.
    frame uses the zero-based saved frame index and supports negative indices.
    step=None selects the last analysis step. Set names use assembly NAME or INSTANCE.NAME.
    Fixed minimum/maximum values allow figures to share a color scale.
    """
    if not 1 <= len(figures) <= 100:
        raise ValueError("Supply between 1 and 100 figures")
    names = [item.name for item in figures]
    if len(set(names)) != len(names):
        raise ValueError("Figure names must be unique within one job")
    return manager().submit("export", odb_path, [item.model_dump() for item in figures])


@mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False})
def abaqus_export_plate_report(odb_path: str, include_power: bool = True) -> dict:
    """Export the MEAT/CLAD C3D8RT single-instance plate bundle report template.

    Requires the plate optional dependencies. Interprets SDV8/11/14 and SDV2-5
    according to this template's user material definitions. Use native contours
    for other models or state variable definitions. Returns eight Abaqus panels,
    optional four power panels, temperature_peaks.csv and meta.json.
    """
    return manager().submit("plate_report", odb_path, include_power=include_power)


@mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False})
def abaqus_job_status(job_id: str, tail_lines: int = 20) -> dict:
    """Read a submitted job's state and bounded process log. Terminal states are completed/failed."""
    return manager().status(job_id, tail_lines)


@mcp.tool(annotations={"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False})
def abaqus_read_job_result(job_id: str) -> dict:
    """Read metadata, saved history information or verified export artifacts and source checks."""
    return manager().result(job_id)


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
