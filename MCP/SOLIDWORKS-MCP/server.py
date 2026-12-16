"""Local STEP and SOLIDWORKS tools served through MCP over standard I/O.

Run with the project's virtual environment. Standard output is reserved for MCP.
"""

from __future__ import annotations

import ctypes
import importlib
import json
import logging
import os
import sys
from pathlib import Path
from typing import Any, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

BASE_DIR = Path(__file__).resolve().parent
LOGGER = logging.getLogger("solidwork-mcp")
STEP_EXTENSIONS = {".step", ".stp"}
READ_ONLY = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)
LOCAL_WRITE = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=False,
)

server = MCPServer(
    name="solidwork-mcp",
    title="Local SOLIDWORKS and STEP tools",
    version="0.4.0",
    description="Inspect and compare STEP geometry. Create native models and export SOLIDWORKS views.",
    instructions=(
        "Use local filesystem paths. Inspect STEP solids and surface models before choosing extraction IDs. "
        "Extraction creates a new STEP file and never overwrites an existing path. "
        "Native import saves into a new or empty output directory. "
        "Status never launches SOLIDWORKS. Opening and native import may launch it. "
        "New parts and assemblies require an empty output folder and use millimeters. "
        "View export requires the active saved model's expected_path and never saves the document."
    ),
    log_level="WARNING",
)


def _local_path(value: str) -> Path:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ToolError("A nonempty local filesystem path is required.")
    if "://" in value or value.startswith(("\\\\", "//")):
        raise ToolError(
            "Use a local filesystem path. URLs and network shares are unsupported."
        )
    try:
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = BASE_DIR / path
        path = path.resolve(strict=False)
        if str(path).startswith(("\\\\", "//")):
            raise ToolError("Network shares are unsupported.")
        if os.name == "nt" and path.drive:
            get_drive_type = ctypes.windll.kernel32.GetDriveTypeW
            get_drive_type.argtypes = [ctypes.c_wchar_p]
            get_drive_type.restype = ctypes.c_uint
            if get_drive_type(path.anchor) == 4:  # DRIVE_REMOTE
                raise ToolError(
                    "Mapped network drives are unsupported. Use a local drive."
                )
        return path
    except (OSError, ValueError) as exc:
        raise ToolError(f"Invalid local path. {exc}") from exc


def _step_input(value: str) -> Path:
    path = _local_path(value)
    if path.suffix.lower() not in STEP_EXTENSIONS:
        raise ToolError("The source must be a .stp or .step file.")
    if not path.is_file():
        raise ToolError(f"STEP source file does not exist. {path}")
    return path


def _step_output(value: str) -> Path:
    path = _local_path(value)
    if path.suffix.lower() not in STEP_EXTENSIONS:
        raise ToolError("The output must use a .stp or .step extension.")
    if path.exists() or path.is_symlink():
        raise ToolError(f"The output already exists. Choose a new filename. {path}")
    return path


def _native_output(value: str) -> Path:
    path = _local_path(value)
    if path.exists() and (not path.is_dir() or any(path.iterdir())):
        raise ToolError(f"Native output must be a new or empty directory. {path}")
    return path


def _invoke(
    module_name: str, function_name: str, *args: Any, **kwargs: Any
) -> dict[str, Any]:
    try:
        module = importlib.import_module(module_name)
        result = getattr(module, function_name)(*args, **kwargs)
        if not isinstance(result, dict):
            raise TypeError(
                f"{module_name}.{function_name} did not return a dictionary"
            )
        return result
    except ToolError:
        raise
    except Exception as exc:
        as_dict = getattr(exc, "as_dict", None)
        if callable(as_dict):
            raise ToolError(
                json.dumps(as_dict(), ensure_ascii=False, default=str)
            ) from exc
        if isinstance(
            exc, (ValueError, FileNotFoundError, FileExistsError, PermissionError)
        ):
            raise ToolError(str(exc)) from exc
        LOGGER.exception("%s.%s failed", module_name, function_name)
        raise ToolError(f"{function_name} failed. {type(exc).__name__}. {exc}") from exc


@server.tool(annotations=READ_ONLY)
def step_inspect(
    path: str,
    start: int = 0,
    limit: int = 50,
    kind: Literal["all", "solid", "surface"] = "all",
) -> dict[str, Any]:
    """List STEP layers and geometry IDs in a local .stp or .step file.

    start is the zero-based page offset. limit must be between 1 and 500.
    kind filters geometry. Use returned IDs when calling step_extract.
    """
    source = _step_input(path)
    if start < 0 or not 1 <= limit <= 500:
        raise ToolError(
            "start must be nonnegative and limit must be between 1 and 500."
        )
    return _invoke(
        "step_tools", "inspect_step", str(source), start=start, limit=limit, kind=kind
    )


@server.tool(annotations=READ_ONLY)
def step_layer_members(path: str, layer: str) -> dict[str, Any]:
    """Return all solid and surface IDs assigned to an exact STEP layer name."""
    return _invoke("step_tools", "layer_members", str(_step_input(path)), layer)


@server.tool(annotations=LOCAL_WRITE)
def step_export_assembly(
    components: list[dict[str, Any]], output: str
) -> dict[str, Any]:
    """Combine local STEP files into a new coloured STEP AP242 assembly.

    Each component requires path. Optional name, offset_mm [x,y,z], angle_deg
    around +Z, and color [r,g,b] in [0,1]. Rotation precedes translation.
    Verifies geometry, placement, colours and shared definitions by re-reading.
    Runs offline. The output folder must exist and the file must be new.
    """
    destination = _step_output(output)
    rows = []
    for item in components:
        if not isinstance(item.get("path"), str):
            raise ToolError("Each component requires a local STEP path.")
        rows.append({**item, "path": str(_step_input(item["path"]))})
    if not rows:
        raise ToolError("Supply at least one component.")
    return _invoke("step_assembly", "export_isolated", rows, str(destination))


@server.tool(annotations=LOCAL_WRITE)
def step_extract_assembly(
    path: str, groups: dict[str, list[int]], output: str
) -> dict[str, Any]:
    """Turn disjoint ID lists from a flat STEP into named assembly components.

    Use distinct ASCII component names with letters, digits, underscores or hyphens.
    All components retain the source coordinates. Existing files are never replaced.
    """
    return _invoke(
        "step_tools",
        "extract_assembly",
        str(_step_input(path)),
        groups,
        str(_step_output(output)),
    )


@server.tool(annotations=LOCAL_WRITE)
def step_extract(path: str, ids: list[int], output: str) -> dict[str, Any]:
    """Copy selected STEP geometry IDs and their dependencies into a new local STEP file.

    ids must contain positive integer IDs reported by step_inspect. The source is
    read-only. An existing output is rejected, including an output equal to source.
    """
    source = _step_input(path)
    destination = _step_output(output)
    if not ids or any(entity_id <= 0 for entity_id in ids):
        raise ToolError("ids must contain one or more positive STEP entity IDs.")
    return _invoke("step_tools", "extract_step", str(source), ids, str(destination))


@server.tool(annotations=READ_ONLY)
def step_validate(path: str) -> dict[str, Any]:
    """Validate a local STEP file with Open CASCADE and report solid geometry metrics.

    Validation is isolated by step_tools so native diagnostics cannot corrupt MCP
    standard output. The source file is unchanged.
    """
    return _invoke("step_tools", "validate_step", str(_step_input(path)))


@server.tool(annotations=READ_ONLY)
def step_mass_properties(
    path: str, density_kg_m3: float | None = None
) -> dict[str, Any]:
    """Measure closed STEP solids: summed volume (mm³), area (mm²), and centroid (mm).

    Mass (kg) requires a supplied uniform density (kg/m³). No material is guessed.
    Separate solids are not fused; overlapping volumes and shared faces count per solid.
    """
    return _invoke(
        "step_tools", "mass_properties", str(_step_input(path)), density_kg_m3
    )


@server.tool(annotations=READ_ONLY)
def step_clearance(
    path_a: str,
    path_b: str,
    offset_a_mm: list[float] | None = None,
    offset_b_mm: list[float] | None = None,
    tolerance_mm: float = 0.001,
) -> dict[str, Any]:
    """Check two STEP files after optional XYZ translations in mm. Report minimum
    distance and solid overlap volume. Sheet geometry contributes to distance only.
    """
    return _invoke(
        "step_clearance",
        "check_clearance",
        str(_step_input(path_a)),
        str(_step_input(path_b)),
        offset_a_mm,
        offset_b_mm,
        tolerance_mm,
    )


@server.tool(annotations=LOCAL_WRITE)
def solidworks_create_part(
    output_dir: str,
    name: str,
    features: list[dict[str, Any]],
    color: list[float] | None = None,
    template: str | None = None,
    export_step: bool = True,
    launch: bool = False,
    close_after_save: bool = False,
) -> dict[str, Any]:
    """Create an editable SLDPRT in a new or empty folder. XY sketches extrude along +Z.

    Each feature takes depth_mm, profiles, optional name, z_mm and merge. A profile is
    {"rect":[cx,cy,width,height]}, {"circle":[cx,cy,radius]} or {"polygon":[[x,y],...]}.
    Nested loops make openings. Use mm, RGB 0..1 and a name without extension. An optional
    local .prtdot overrides the installed template. Only newly saved parts may be closed.
    """
    return _invoke(
        "native_build",
        "create_part",
        str(_native_output(output_dir)),
        name,
        features,
        color=color if color is not None else [0.55, 0.63, 0.7],
        template=str(_local_path(template)) if template else None,
        export_step=export_step,
        launch=launch,
        close_after_save=close_after_save,
    )


@server.tool(annotations=LOCAL_WRITE)
def solidworks_create_assembly(
    output_dir: str,
    name: str,
    components: list[dict[str, Any]],
    template: str | None = None,
    export_step: bool = True,
    launch: bool = False,
) -> dict[str, Any]:
    """Copy standalone SLDPRTs to a new or empty folder and save a fixed SLDASM.

    Each component takes a local path and optional offset_mm [x,y,z], angle_deg about
    local Z before translation, and color [r,g,b] in 0..1. Reuse paths for instances.
    Close source parts first. Uses an optional .asmdot. Returns reference checks.
    """
    rows = []
    for item in components:
        if not isinstance(item.get("path"), str):
            raise ToolError("Every component requires a local SLDPRT path.")
        rows.append({**item, "path": str(_local_path(item["path"]))})
    return _invoke(
        "native_build",
        "create_assembly",
        str(_native_output(output_dir)),
        name,
        rows,
        template=str(_local_path(template)) if template else None,
        export_step=export_step,
        launch=launch,
    )


@server.tool(annotations=LOCAL_WRITE)
def solidworks_export_view(
    expected_path: str,
    output_path: str,
    direction: list[float] | None = None,
    width: int = 1900,
    height: int = 1760,
    fit_view: bool = True,
    restore_view: bool = True,
) -> dict[str, Any]:
    """Export the active saved SLDPRT or SLDASM to a new BMP without saving the model.

    expected_path must match ActiveDoc. No documents are opened or activated and the
    application is never launched. direction points from model to viewer, default
    [0,-1,0], with Z upward. Dimensions use positive integer pixels. By default the
    original orientation, zoom and translation are restored, including after failure.
    Current display settings and selections are retained. Existing outputs are refused.
    """
    return _invoke(
        "view_export",
        "export_view",
        str(_local_path(expected_path)),
        str(_local_path(output_path)),
        direction=direction,
        width=width,
        height=height,
        fit_view=fit_view,
        restore_view=restore_view,
    )


@server.tool(annotations=READ_ONLY)
def solidworks_status() -> dict[str, Any]:
    """Report local SOLIDWORKS availability, running state, and open documents.

    This read-only operation never launches SOLIDWORKS.
    """
    return _invoke("sw_bridge", "status")


@server.tool(annotations=READ_ONLY)
def solidworks_inspect_active(start: int = 0, limit: int = 50) -> dict[str, Any]:
    """Inspect active document components, embedded flags, body and face counts.

    Returns counts for loaded parts only. Does not start SOLIDWORKS or resolve components.
    start is zero-based, limit is 1 to 500.
    """
    return _invoke("sw_bridge", "inspect_active", start=start, limit=limit)


@server.tool(annotations=LOCAL_WRITE)
def solidworks_open_step(
    path: str,
    launch: bool = True,
    visible: bool = True,
    fit_view: bool = True,
) -> dict[str, Any]:
    """Open a local STEP file in SOLIDWORKS without overwriting or saving the source.

    launch controls whether a missing SOLIDWORKS process may be started. visible
    controls its window visibility. fit_view zooms the imported model to fit.
    """
    return _invoke(
        "sw_bridge",
        "open_step",
        str(_step_input(path)),
        launch=launch,
        visible=visible,
        fit_view=fit_view,
    )


@server.tool(annotations=LOCAL_WRITE)
def solidworks_import_step_native(
    path: str,
    output_dir: str,
    native_name: str | None = None,
    launch: bool = True,
    visible: bool = True,
    break_links: bool = True,
) -> dict[str, Any]:
    """Import a local STEP file and save native SOLIDWORKS files in a new or empty directory.

    The bridge copies the STEP into output_dir, imports it, saves the native root
    and component files, and verifies dependencies. native_name optionally names
    the native root. break_links removes supported 3D Interconnect links.
    """
    source = _step_input(path)
    destination = _native_output(output_dir)
    return _invoke(
        "sw_bridge",
        "open_step",
        str(source),
        launch=launch,
        visible=visible,
        fit_view=True,
        save_native_dir=str(destination),
        native_name=native_name,
        break_links=break_links,
    )


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
