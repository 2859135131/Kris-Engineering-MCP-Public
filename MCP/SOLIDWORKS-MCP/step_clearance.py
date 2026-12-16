"""Read-only STEP clearance checks, isolated from an MCP server's stdout.

Only ``check_clearance`` is intended as a public API. Open CASCADE is imported
and run in a child process. Inputs remain unchanged and no CAD file is written.
All distances, translations, and volumes are reported in mm and mm^3.
"""

from __future__ import annotations

import json
import math
import numbers
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

_MARKER = "__STEP_CLEARANCE_RESULT__"
_TIMEOUT_SECONDS = 600
_VOLUME_THRESHOLD_MM3 = 1e-9


def _input_path(value: str | os.PathLike[str]) -> Path:
    if not isinstance(value, (str, os.PathLike)):
        raise TypeError("STEP inputs must be local filesystem paths.")
    raw = os.fspath(value)
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
        raise ValueError("A nonempty local STEP path is required.")
    if "://" in raw or raw.startswith(("\\\\", "//")):
        raise ValueError("URLs and network shares are unsupported.")
    path = Path(raw).expanduser().resolve(strict=True)
    if str(path).startswith(("\\\\", "//")):
        raise ValueError("Network shares are unsupported.")
    if path.suffix.lower() not in {".stp", ".step"}:
        raise ValueError("Each input must have a .stp or .step extension.")
    if not path.is_file():
        raise ValueError(f"STEP source is not a regular file. {path}")
    if os.name == "nt" and path.drive:
        import ctypes

        get_drive_type = ctypes.windll.kernel32.GetDriveTypeW
        get_drive_type.argtypes = [ctypes.c_wchar_p]
        get_drive_type.restype = ctypes.c_uint
        if get_drive_type(path.anchor) == 4:
            raise ValueError("Mapped network drives are unsupported.")
    return path


def _number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise TypeError(f"{name} must be a finite real number.")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{name} must be a finite real number.")
    return result


def _offset(value: Any, name: str) -> list[float]:
    if value is None:
        return [0.0, 0.0, 0.0]
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError(f"{name} must contain exactly three numbers in mm.")
    return [_number(item, f"{name}[{index}]") for index, item in enumerate(value)]


def check_clearance(
    path_a: str | os.PathLike[str],
    path_b: str | os.PathLike[str],
    offset_a_mm: list[float] | tuple[float, float, float] | None = None,
    offset_b_mm: list[float] | tuple[float, float, float] | None = None,
    tolerance_mm: float = 0.001,
) -> dict[str, Any]:
    """Check the minimum distance and solid intersection of two local STEP files.

    Offsets are translations in the imported global XYZ coordinate frame, in mm.
    ``tolerance_mm`` defines contact as a minimum distance no greater than that
    value. It is not passed as an additional fuzzy Boolean tolerance. Surfaces,
    shells, wires and edges contribute to distance only. Only valid solids are
    used in Boolean intersection volume calculations.

    A successful call returns JSON-serializable data. ``classification`` is
    ``gap``, ``contact``, ``interference``, or ``indeterminate``. Read
    ``distance_status``, ``intersection_volume_status`` and ``limitations`` before
    interpreting a surface-only or incomplete result. Component IDs are local
    scan indices and are unrelated to original STEP entity IDs.

    Invalid arguments raise TypeError/ValueError/FileNotFoundError. Native import and
    subprocess failures raise RuntimeError. The child is limited to 600 seconds.
    The source files are never opened for writing and there is no output path.
    """
    a, b = _input_path(path_a), _input_path(path_b)
    tolerance = _number(tolerance_mm, "tolerance_mm")
    if tolerance <= 0:
        raise ValueError("tolerance_mm must be greater than zero.")
    request = {
        "path_a": str(a),
        "path_b": str(b),
        "offset_a_mm": _offset(offset_a_mm, "offset_a_mm"),
        "offset_b_mm": _offset(offset_b_mm, "offset_b_mm"),
        "tolerance_mm": tolerance,
    }
    try:
        process = subprocess.run(
            [sys.executable, "-X", "utf8", str(Path(__file__).resolve()), "--worker"],
            input=json.dumps(request, ensure_ascii=True).encode("utf8"),
            capture_output=True,
            check=False,
            timeout=_TIMEOUT_SECONDS,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"STEP clearance exceeded {_TIMEOUT_SECONDS} seconds."
        ) from exc
    for line in reversed(process.stdout.decode("utf8", "replace").splitlines()):
        if line.startswith(_MARKER):
            payload = json.loads(line[len(_MARKER) :])
            if process.returncode or "error" in payload:
                raise RuntimeError(payload.get("error", "STEP clearance failed."))
            return payload
    diagnostic = process.stderr.decode("utf8", "replace")[-1200:].strip()
    raise RuntimeError(
        diagnostic
        or f"Open CASCADE worker exited {process.returncode} without a result."
    )


def _compute(request: dict[str, Any]) -> dict[str, Any]:
    # These imports intentionally stay in the child process. OCP can print native
    # diagnostics directly to the OS stdout handle, bypassing redirect_stdout.
    from OCP.Bnd import Bnd_Box
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common, BRepAlgoAPI_Fuse
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.BRepGProp import BRepGProp
    from OCP.gp import gp_Trsf, gp_Vec
    from OCP.GProp import GProp_GProps
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_Reader
    from OCP.TopAbs import (
        TopAbs_EDGE,
        TopAbs_FACE,
        TopAbs_SHAPE,
        TopAbs_SHELL,
        TopAbs_SOLID,
        TopAbs_VERTEX,
        TopAbs_WIRE,
    )
    from OCP.TopExp import TopExp_Explorer

    try:
        from OCP.TopTools import TopTools_IndexedMapOfShape, TopTools_ListOfShape
    except ImportError:  # OCCT 8 exposes instantiated collections by their type names.
        from OCP.collections import (
            IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher as TopTools_IndexedMapOfShape,
        )
        from OCP.collections import List_TopoDS_Shape as TopTools_ListOfShape

    tolerance = request["tolerance_mm"]
    numerical_margin = 1e-7
    warnings: list[str] = []
    failures: list[dict[str, Any]] = []

    def bounds(shape: Any) -> list[float]:
        box = Bnd_Box()
        # Shape tolerances enlarge the box, making its distance a conservative
        # lower bound. No triangulation or visual mesh is involved.
        BRepBndLib.AddOptimal_s(shape, box, False, True)
        if box.IsVoid() or box.IsWhole() or box.IsOpen():
            raise ValueError("Only nonempty, bounded STEP geometry is supported.")
        result = [
            float(item) for item in (*box.CornerMin().Coord(), *box.CornerMax().Coord())
        ]
        if not all(math.isfinite(item) for item in result):
            raise ValueError("STEP geometry has nonfinite bounds.")
        return result

    def lower_distance(a: list[float], b: list[float]) -> float:
        return math.sqrt(
            sum(max(a[i] - b[i + 3], b[i] - a[i + 3], 0.0) ** 2 for i in range(3))
        )

    def components(shape: Any) -> list[dict[str, Any]]:
        output: list[dict[str, Any]] = []
        # Keep only top-level geometric bodies, including orphan faces/edges.
        # Faces inside a shell and shells inside a solid must not be counted twice.
        specs = (
            ("solid", TopAbs_SOLID, TopAbs_SHAPE),
            ("shell", TopAbs_SHELL, TopAbs_SOLID),
            ("face", TopAbs_FACE, TopAbs_SHELL),
            ("wire", TopAbs_WIRE, TopAbs_FACE),
            ("edge", TopAbs_EDGE, TopAbs_WIRE),
            ("vertex", TopAbs_VERTEX, TopAbs_EDGE),
        )
        for name, kind, avoid in specs:
            seen = TopTools_IndexedMapOfShape()
            explorer = TopExp_Explorer(shape, kind, avoid)
            while explorer.More():
                body = explorer.Current()
                if not seen.Contains(body):
                    seen.Add(body)
                    valid = bool(BRepCheck_Analyzer(body).IsValid())
                    output.append(
                        {
                            "id": f"{name}_{seen.Extent()}",
                            "kind": name,
                            "shape": body,
                            "bounds_mm": bounds(body),
                            "valid": valid,
                        }
                    )
                explorer.Next()
        if not output:
            raise ValueError("The STEP file contains no measurable geometry.")
        return output

    def read(path: str, offset: list[float]) -> tuple[Any, list[dict[str, Any]]]:
        reader = STEPControl_Reader()
        if reader.ReadFile(path) != IFSelect_RetDone:
            raise ValueError(f"STEP import failed. {path}")
        # OCCT's unit scale is expressed relative to mm. Set this after ReadFile,
        # since SetSystemLengthUnit requires an existing STEP model.
        reader.SetSystemLengthUnit(1.0)
        if reader.TransferRoots() < 1:
            raise ValueError(f"STEP root transfer failed. {path}")
        shape = reader.OneShape()
        if shape.IsNull():
            raise ValueError(f"The STEP shape is empty. {path}")
        if any(offset):
            transform = gp_Trsf()
            transform.SetTranslation(gp_Vec(*offset))
            shape = BRepBuilderAPI_Transform(shape, transform, True).Shape()
        return shape, components(shape)

    def boolean(left: Any, right: Any, fuse: bool = False) -> Any:
        operation = BRepAlgoAPI_Fuse() if fuse else BRepAlgoAPI_Common()
        arguments, tools = TopTools_ListOfShape(), TopTools_ListOfShape()
        arguments.Append(left)
        tools.Append(right)
        operation.SetArguments(arguments)
        operation.SetTools(tools)
        operation.SetNonDestructive(True)
        # Keep default model tolerances. The requested contact tolerance must not
        # turn a real gap into an artificial Boolean intersection.
        operation.Build()
        if not operation.IsDone():
            raise RuntimeError("Open CASCADE Boolean operation did not complete.")
        result = operation.Shape()
        if result.IsNull() or not BRepCheck_Analyzer(result).IsValid():
            raise RuntimeError("Open CASCADE Boolean result is null or invalid.")
        return result

    def volume(shape: Any) -> float:
        properties = GProp_GProps()
        BRepGProp.VolumeProperties_s(shape, properties, 1e-9, True, True)
        value = abs(float(properties.Mass()))
        if not math.isfinite(value):
            raise RuntimeError("Open CASCADE produced a nonfinite volume.")
        return value

    shape_a, bodies_a = read(request["path_a"], request["offset_a_mm"])
    shape_b, bodies_b = read(request["path_b"], request["offset_b_mm"])
    candidates = sorted(
        (
            (lower_distance(a["bounds_mm"], b["bounds_mm"]), i, j)
            for i, a in enumerate(bodies_a)
            for j, b in enumerate(bodies_b)
        )
    )
    best = math.inf
    nearest = None
    distance_evaluated = 0
    distance_failed_bounds: list[float] = []
    for lower, i, j in candidates:
        if lower > best + numerical_margin:
            break
        a, b = bodies_a[i], bodies_b[j]
        distance_evaluated += 1
        try:
            distance = BRepExtrema_DistShapeShape()
            distance.LoadS1(a["shape"])
            distance.LoadS2(b["shape"])
            distance.Perform()
            if not distance.IsDone() or distance.NbSolution() < 1:
                raise RuntimeError("Open CASCADE distance did not complete.")
            value = float(distance.Value())
            if not math.isfinite(value) or value < 0:
                raise RuntimeError("Open CASCADE produced an invalid distance.")
            if value < best:
                best = value
                nearest = {
                    "component_a": a["id"],
                    "component_b": b["id"],
                    "kind_a": a["kind"],
                    "kind_b": b["kind"],
                    "point_a_mm": list(distance.PointOnShape1(1).Coord()),
                    "point_b_mm": list(distance.PointOnShape2(1).Coord()),
                    "one_shape_contains_points_of_other": bool(
                        distance.InnerSolution()
                    ),
                    "solution_count": distance.NbSolution(),
                }
        except Exception as exc:  # noqa: BLE001 - Native CAD failures become explicit results.
            distance_failed_bounds.append(lower)
            failures.append(
                {
                    "operation": "distance",
                    "component_a": a["id"],
                    "component_b": b["id"],
                    "error": f"{type(exc).__name__}. {exc}",
                }
            )
    distance_complete = math.isfinite(best) and (
        best <= numerical_margin
        or all(lower > best + numerical_margin for lower in distance_failed_bounds)
    )

    solids_a = [body for body in bodies_a if body["kind"] == "solid"]
    solids_b = [body for body in bodies_b if body["kind"] == "solid"]
    solid_pairs = len(solids_a) * len(solids_b)
    volume_candidates = 0
    volume_evaluated = 0
    volume_incomplete = False
    intersections: list[dict[str, Any]] = []
    intersection_shapes = []
    for a in solids_a:
        for b in solids_b:
            if lower_distance(a["bounds_mm"], b["bounds_mm"]) > numerical_margin:
                continue
            volume_candidates += 1
            if not a["valid"] or not b["valid"]:
                volume_incomplete = True
                failures.append(
                    {
                        "operation": "intersection_volume",
                        "component_a": a["id"],
                        "component_b": b["id"],
                        "error": "Invalid solid. Intersection volume was skipped.",
                    }
                )
                continue
            try:
                volume_evaluated += 1
                common = boolean(a["shape"], b["shape"])
                value = volume(common)
                if value > _VOLUME_THRESHOLD_MM3:
                    intersection_shapes.append(common)
                    intersections.append(
                        {
                            "component_a": a["id"],
                            "component_b": b["id"],
                            "volume_mm3": value,
                        }
                    )
            except Exception as exc:  # noqa: BLE001 - Preserve successful pairs after native failures.
                volume_incomplete = True
                failures.append(
                    {
                        "operation": "intersection_volume",
                        "component_a": a["id"],
                        "component_b": b["id"],
                        "error": f"{type(exc).__name__}. {exc}",
                    }
                )
    total_volume = 0.0
    # Union the nonempty pair intersections. Summing pair volumes alone could
    # double-count regions when an input contains overlapping solids.
    if intersection_shapes:
        try:
            combined = intersection_shapes[0]
            for other in intersection_shapes[1:]:
                combined = boolean(combined, other, fuse=True)
            total_volume = volume(combined)
        except Exception as exc:  # noqa: BLE001 - A failed union must not yield a false total.
            volume_incomplete = True
            failures.append(
                {
                    "operation": "union_intersection_volumes",
                    "error": f"{type(exc).__name__}. {exc}",
                }
            )
    if not solid_pairs:
        volume_status = "not_applicable"
        reported_volume = None
    elif volume_incomplete:
        volume_status = "incomplete"
        reported_volume = None
    else:
        volume_status = "complete"
        reported_volume = total_volume

    if intersections:
        classification = "interference"
    elif not distance_complete:
        classification = "indeterminate"
    elif best > tolerance:
        classification = "gap"
    elif volume_incomplete:
        classification = "indeterminate"
    else:
        classification = "contact"

    surface_count = sum(body["kind"] != "solid" for body in bodies_a + bodies_b)
    if surface_count:
        warnings.append(
            "Non-solid geometry contributes to minimum distance only. Surface "
            "crossings and zero distance do not establish a physical overlap "
            "volume or the absence of volume interference. No shell was promoted "
            "to a solid. Intersection volume covers imported solids only."
        )
    if any(not body["valid"] for body in bodies_a + bodies_b):
        warnings.append(
            "The input contains invalid topology. Distance is a best available "
            "geometric result. Invalid solids are excluded from volume checks."
        )
    warnings.extend(
        [
            (
                "Contact means minimum distance <= tolerance_mm. This includes "
                "small positive gaps within tolerance and does not confirm a mate, "
                "fastener, load path, or mechanical connection."
            ),
            (
                "Distance is unsigned minimum set distance. A zero distance can "
                "also mean penetration or containment. It is not a penetration depth."
            ),
            (
                "Boolean volumes use the imported solids and their model tolerances. "
                "Pair intersection volumes <= 1e-9 mm^3 are below the reporting "
                "threshold. Geometry, material, and manufacturing tolerances require "
                "separate engineering review."
            ),
            (
                "Only translation is supported. Input placement and units are "
                "imported by OCCT, then normalized to mm. Component indices belong "
                "to this import and are not source STEP entity IDs."
            ),
        ]
    )

    def summary(
        path: str, offset: list[float], shape: Any, bodies: list[dict[str, Any]]
    ) -> dict[str, Any]:
        return {
            "path": path,
            "offset_mm": offset,
            "bounds_mm": bounds(shape),
            "component_counts": {
                kind: sum(body["kind"] == kind for body in bodies)
                for kind in ("solid", "shell", "face", "wire", "edge", "vertex")
            },
            "components": [
                {key: value for key, value in body.items() if key != "shape"}
                for body in bodies
            ],
        }

    return {
        "units": {"length": "mm", "volume": "mm^3"},
        "tolerance_mm": tolerance,
        "classification": classification,
        "minimum_distance_mm": best if math.isfinite(best) else None,
        "distance_status": "complete" if distance_complete else "incomplete",
        "nearest_pair": nearest,
        "intersection_volume_mm3": reported_volume,
        "intersection_volume_status": volume_status,
        "intersection_volume_method": "union_of_solid_pair_intersections",
        "interference_volume_threshold_mm3": _VOLUME_THRESHOLD_MM3,
        "solid_pair_intersections": intersections,
        "a": summary(request["path_a"], request["offset_a_mm"], shape_a, bodies_a),
        "b": summary(request["path_b"], request["offset_b_mm"], shape_b, bodies_b),
        "screening": {
            "body_pair_count": len(candidates),
            "distance_evaluated": distance_evaluated,
            "distance_skipped_by_bounds": len(candidates) - distance_evaluated,
            "solid_pair_count": solid_pairs,
            "volume_candidates": volume_candidates,
            "volume_evaluated": volume_evaluated,
            "volume_skipped_by_bounds": solid_pairs - volume_candidates,
            "bounds_include_shape_tolerances": True,
        },
        "failures": failures,
        "limitations": warnings,
    }


def _worker() -> int:
    try:
        request = json.loads(sys.stdin.buffer.read().decode("utf8"))
        result = _compute(request)
    except Exception as exc:  # noqa: BLE001 - Serialize errors at the isolated worker boundary.
        print(
            _MARKER
            + json.dumps({"error": f"{type(exc).__name__}. {exc}"}, ensure_ascii=True),
            flush=True,
        )
        return 1
    print(_MARKER + json.dumps(result, ensure_ascii=True, allow_nan=False), flush=True)
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--worker"]:
        raise SystemExit(_worker())
    raise SystemExit(
        "Import check_clearance(path_a, path_b, offset_a_mm=None, "
        "offset_b_mm=None, tolerance_mm=0.001)."
    )
