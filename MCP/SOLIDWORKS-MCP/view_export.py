"""Export a guarded view of an already-open model without saving its document."""

from __future__ import annotations

import math
import shutil
import struct
import tempfile
from pathlib import Path

import sw_bridge as sw
from native_build import _array
from sw_bridge import _call as call
from sw_bridge import _value as value


def _orientation(direction=None):
    direction = [0, -1, 0] if direction is None else direction
    if not isinstance(direction, (list, tuple)) or len(direction) != 3:
        raise ValueError("direction requires three finite numbers")
    if any(
        isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x)
        for x in direction
    ):
        raise ValueError("direction requires three finite numbers")
    largest = max(abs(x) for x in direction)
    if largest == 0:
        raise ValueError("direction must be nonzero")
    scaled = [x / largest for x in direction]
    length = math.hypot(*scaled)
    w = [x / length for x in scaled]
    # Screen right is Z cross the direction from model to viewer.
    r = [-w[1], w[0], 0.0]
    if math.hypot(*r) < 1e-8:
        r = [w[2], 0.0, -w[0]]
    length = math.hypot(*r)
    r = [x / length for x in r]
    u = [
        w[1] * r[2] - w[2] * r[1],
        w[2] * r[0] - w[0] * r[2],
        w[0] * r[1] - w[1] * r[0],
    ]
    matrix = [x for row in zip(r, u, w, strict=True) for x in row]
    return w, matrix + [0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0]


def _paths(expected_path, output_path):
    expected = Path(expected_path).expanduser().resolve(strict=True)
    if not expected.is_file() or expected.suffix.lower() not in {".sldprt", ".sldasm"}:
        raise ValueError("expected_path must be an existing SLDPRT or SLDASM")
    output = Path(output_path).expanduser().absolute()
    if output.suffix.lower() != ".bmp":
        raise ValueError("output_path must use the .bmp extension")
    if output.exists() or output.is_symlink():
        raise FileExistsError(str(output))
    return expected, output.resolve()


def _active(app, expected):
    doc = sw._optional(app, "ActiveDoc")
    if doc is None:
        raise sw.BridgeError("NO_ACTIVE_DOCUMENT", "Open the target model first.")
    actual = str(value(doc, "GetPathName"))
    if not actual or Path(actual).resolve() != expected:
        raise sw.BridgeError(
            "ACTIVE_DOCUMENT_MISMATCH",
            "The active document does not match expected_path.",
            {"expected_path": str(expected), "active_path": actual},
        )
    if int(value(doc, "GetType")) not in (1, 2):
        raise sw.BridgeError(
            "UNEXPECTED_DOCUMENT_TYPE", "View export requires a part or assembly."
        )
    return doc


def _snapshot(view):
    return (
        list(value(value(view, "Orientation3"), "ArrayData")),
        float(value(view, "Scale2")),
        list(value(value(view, "Translation3"), "ArrayData")),
    )


def _restore(doc, view, utility, state):
    orientation, scale, translation = state
    failures = []
    for name, factory in (
        ("Orientation3", lambda: call(utility, "CreateTransform", _array(orientation))),
        ("Scale2", lambda: scale),
        ("Translation3", lambda: call(utility, "CreateVector", _array(translation))),
    ):
        try:
            setattr(view, name, factory())
        except Exception as exc:  # noqa: BLE001 - attempt every remaining view property
            failures.append({"property": name, **sw._com_details(exc)})
    try:
        call(doc, "GraphicsRedraw2")
    except Exception as exc:  # noqa: BLE001 - include redraw failure in restoration report
        failures.append({"property": "GraphicsRedraw2", **sw._com_details(exc)})
    if failures:
        raise sw.BridgeError(
            "VIEW_RESTORE_FAILED",
            "Could not fully restore the original view.",
            {"failures": failures},
        )


def _bitmap_size(path):
    with path.open("rb") as stream:
        header = stream.read(54)
    if len(header) < 54 or header[:2] != b"BM":
        raise sw.BridgeError(
            "INVALID_BITMAP", "SOLIDWORKS did not produce a BMP image."
        )
    size, offset = struct.unpack_from("<IxxxxI", header, 2)
    width, height = struct.unpack_from("<ii", header, 18)
    if (
        size != path.stat().st_size
        or not 54 <= offset < size
        or width <= 0
        or height == 0
    ):
        raise sw.BridgeError("INVALID_BITMAP", "The exported BMP header is invalid.")
    return width, abs(height)


def export_view(
    expected_path,
    output_path,
    *,
    direction=None,
    width=1900,
    height=1760,
    fit_view=True,
    restore_view=True,
):
    """Capture an active saved part or assembly to a new BMP, with optional view restoration.

    direction points from the model toward the viewer. Z stays upward except at
    the top/bottom singularity, where a stable orthogonal basis is used. No model
    is opened, activated, resolved, closed or saved. Current display settings and
    selection are retained. Dimensions are positive integer pixels.
    """
    expected, output = _paths(expected_path, output_path)
    normalized, orientation = _orientation(direction)
    if any(
        isinstance(n, bool) or not isinstance(n, int) or n <= 0 for n in (width, height)
    ):
        raise ValueError("width and height must be positive integer pixels")
    if not isinstance(fit_view, bool) or not isinstance(restore_view, bool):
        raise ValueError("fit_view and restore_view must be booleans")  # noqa: TRY004 - report invalid input consistently
    with sw._LOCK, sw._apartment():
        app, _ = sw._connect(False)
        doc = _active(app, expected)
        info = sw._document_info(doc)
        view = value(doc, "ActiveView")
        if view is None:
            raise sw.BridgeError(
                "NO_ACTIVE_VIEW", "The target has no active model view."
            )
        utility = value(app, "GetMathUtility")
        state = _snapshot(view) if restore_view else None
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            prefix=".solidworks-view-", dir=output.parent
        ) as folder:
            bitmap = Path(folder) / "capture.bmp"
            try:
                view.Orientation3 = call(
                    utility, "CreateTransform", _array(orientation)
                )
                if fit_view:
                    call(doc, "ViewZoomtofit2")
                call(doc, "GraphicsRedraw2")
                _active(app, expected)
                if not sw._first_result(
                    call(doc, "SaveBMP", str(bitmap), width, height)
                ):
                    raise sw.BridgeError(
                        "VIEW_EXPORT_FAILED", "SOLIDWORKS rejected the BMP export."
                    )
                actual_width, actual_height = _bitmap_size(bitmap)
                if (actual_width, actual_height) != (width, height):
                    raise sw.BridgeError(
                        "BITMAP_SIZE_MISMATCH",
                        "The BMP dimensions differ from the requested dimensions.",
                        {
                            "requested": [width, height],
                            "actual": [actual_width, actual_height],
                        },
                    )
            finally:
                if restore_view:
                    _restore(doc, view, utility, state)
            # Exclusive creation also rejects a target created during capture.
            with bitmap.open("rb") as source, output.open("xb") as destination:
                shutil.copyfileobj(source, destination)
        return {
            "path": str(output),
            "format": "BMP",
            "width": actual_width,
            "height": actual_height,
            "direction": normalized,
            "fit_view": fit_view,
            "view_restored": restore_view,
            "document": info,
            "document_modified_after": bool(sw._optional(doc, "GetSaveFlag", False)),
            "document_saved": False,
        }
