"""Create editable XY extrusions and independent fixed assemblies in SOLIDWORKS."""

from __future__ import annotations

import math
import os
import re
import shutil
from pathlib import Path

import sw_bridge as sw
from sw_bridge import _call as call
from sw_bridge import _value as value


def _number(x, limit=100000):
    if (
        isinstance(x, bool)
        or not isinstance(x, (float, int))
        or not math.isfinite(x)
        or abs(x) > limit
    ):
        raise ValueError("Expected a finite numeric value within the supported range")
    return float(x)


def _vector(a, n=3):
    if not isinstance(a, (tuple, list)) or len(a) != n:
        raise ValueError(f"Expected {n} numeric values")
    return [_number(x) for x in a]


def _name(s):
    if (
        not isinstance(s, str)
        or not re.fullmatch(r"[\w-]{1,64}", s)
        or re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM\d|LPT\d)", s)
    ):
        raise ValueError(
            "Use 1 to 64 letters, digits, underscores or hyphens for names"
        )
    return s


def _color(v):
    rgb = _vector(v)
    if not all(0 <= x <= 1 for x in rgb):
        raise ValueError("Colors use RGB in [0,1]")
    return rgb


def _array(data, strings=False):
    com, _, variant, _ = sw._modules()
    return variant(com.VT_ARRAY | (com.VT_BSTR if strings else com.VT_R8), list(data))


def _profile(p):
    if not isinstance(p, dict) or len(p) != 1:
        raise ValueError("Each profile needs exactly one of circle, rect or polygon")
    kind, data = next(iter(p.items()))
    if kind == "circle":
        x, y, r = _vector(data)
        if r <= 0:
            raise ValueError("Circle radius must be positive")
        return kind, (x, y, r)
    if kind == "rect":
        x, y, w, h = _vector(data, 4)
        if w <= 0 or h <= 0:
            raise ValueError("Rectangle size must be positive")
        return kind, (x, y, w, h)
    if kind == "polygon" and isinstance(data, list) and 3 <= len(data) <= 128:
        pts = [_vector(q, 2) for q in data]
        if any(math.dist(a, b) < 1e-5 for a, b in zip(pts, pts[1:] + pts[:1])):
            raise ValueError(
                "Polygon vertices must be distinct. Omit the closing vertex."
            )
        return kind, pts
    raise ValueError("Invalid profile")


def _features(features):
    if not isinstance(features, list) or not 1 <= len(features) <= 64:
        raise ValueError("Provide 1 to 64 extrusion features")
    result = []
    for index, f in enumerate(features, 1):
        if not isinstance(f, dict) or set(f) - {
            "name",
            "z_mm",
            "depth_mm",
            "profiles",
            "merge",
        }:
            raise ValueError("Unexpected feature fields")
        z = _number(f.get("z_mm", 0))
        depth = _number(f.get("depth_mm"))
        if depth <= 0 or not isinstance(f.get("merge", True), bool):
            raise ValueError("Positive depth_mm and boolean merge required")
        ps = f.get("profiles")
        if not isinstance(ps, list) or not 1 <= len(ps) <= 128:
            raise ValueError("Provide 1 to 128 closed profiles per feature")
        result.append(
            (
                _name(f.get("name", f"Boss_{index}")),
                z,
                depth,
                [_profile(p) for p in ps],
                f.get("merge", True),
            )
        )
    return result


def _template(app, assembly, explicit=None):
    suffix = ".asmdot" if assembly else ".prtdot"
    if explicit:
        p = Path(explicit).resolve(strict=True)
        if not p.is_file() or p.suffix.lower() != suffix:
            raise ValueError("Invalid template type")
        return str(p)
    path = Path(call(app, "GetUserPreferenceStringValue", 9 if assembly else 8))
    if path.suffix.lower() == suffix and path.is_file():
        return str(path)
    year = 1992 + int(str(value(app, "RevisionNumber")).split(".")[0])
    root = (
        Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData"))
        / "SOLIDWORKS"
        / f"SOLIDWORKS {year}"
        / "templates"
    )
    found = list(root.glob("*" + suffix))
    if len(found) == 1:
        return str(found[0])
    raise ValueError(f"Specify an installed {suffix} template")


def _ensure_free(app, stems):
    wanted = {s.casefold() for s in stems}
    for m in sw._documents(app):
        for attr in ("GetPathName", "GetTitle"):
            s = str(sw._optional(m, attr, ""))
            if s and Path(s).stem.casefold() in wanted:
                raise ValueError(
                    f"Document with matching name already open: {Path(s).name}"
                )


def _new(app, assembly, template):
    m = call(app, "NewDocument", _template(app, assembly, template), 0, 0.0, 0.0)
    if (
        m is None
        or value(m, "GetType") != (2 if assembly else 1)
        or value(m, "GetPathName")
    ):
        raise RuntimeError("Could not create a new document from the template")
    return m


def _plane(m):
    f = value(m, "FirstFeature")
    while f is not None and value(f, "GetTypeName2") != "RefPlane":
        f = value(f, "GetNextFeature")
    if f is None:
        raise RuntimeError("Missing front plane")
    return f


def _extrude(m, plane, feature):
    name, z, depth, profiles, merge = feature
    sm = value(m, "SketchManager")
    call(m, "ClearSelection2", True)
    if not call(plane, "Select2", False, -1):
        raise RuntimeError("Cannot select sketch plane")
    call(sm, "InsertSketch", True)
    if value(sm, "ActiveSketch") is None:
        raise RuntimeError("Cannot start sketch")
    old = value(sm, "AddToDB")
    try:
        sm.AddToDB = True
        for kind, data in profiles:
            if kind == "circle":
                x, y, r = data
                call(sm, "CreateCircleByRadius", x / 1000, y / 1000, 0.0, r / 1000)
            else:
                if kind == "rect":
                    x, y, w, h = data
                    # Explicit AddToDB lines avoid rectangle inference snapping
                    # the supplied corners to nearby projected geometry.
                    data = [
                        (x - w / 2, y - h / 2),
                        (x + w / 2, y - h / 2),
                        (x + w / 2, y + h / 2),
                        (x - w / 2, y + h / 2),
                    ]
                for (x, y), (u, v) in zip(data, data[1:] + data[:1]):
                    call(
                        sm,
                        "CreateLine",
                        x / 1000,
                        y / 1000,
                        0.0,
                        u / 1000,
                        v / 1000,
                        0.0,
                    )
    finally:
        sm.AddToDB = old
        call(sm, "InsertSketch", True)
    f = call(
        value(m, "FeatureManager"),
        "FeatureExtrusion3",
        True,
        False,
        False,
        0,
        0,
        depth / 1000,
        0.0,
        False,
        False,
        False,
        False,
        0.0,
        0.0,
        False,
        False,
        False,
        False,
        merge,
        True,
        True,
        3 if z else 0,
        abs(z) / 1000,
        z < 0,
    )
    if f is None:
        raise RuntimeError(
            f"Extrusion failed: {name}. Check intersections and profile nesting"
        )
    f.Name = name
    return value(f, "Name")


def _step(m, path):
    if path.exists() or path.is_symlink():
        raise FileExistsError(str(path))
    com, _, variant, _ = sw._modules()
    err = variant(com.VT_BYREF | com.VT_I4, 0)
    warn = variant(com.VT_BYREF | com.VT_I4, 0)
    null = variant(com.VT_DISPATCH, None)
    call(m, "ClearSelection2", True)
    ok = call(m.Extension, "SaveAs", str(path), 0, 1, null, err, warn)
    if not sw._first_result(ok) or err.value or not path.is_file():
        raise RuntimeError(f"STEP export failed: {err.value}")
    return {"path": str(path), "warnings": warn.value}


def _save_new(m, path):
    if path.exists() or path.is_symlink():
        raise FileExistsError(str(path))
    # Components have already been copied. Never resave a source dependency.
    return sw._save_as(m, path, save_referenced=False)


def _view(app, m):
    view = value(m, "ActiveView")
    util = value(app, "GetMathUtility")
    # Z up. The rows store the screen coordinates of each model axis.
    a = math.radians(32)
    h = math.radians(23)
    s, c = math.sin(a), math.cos(a)
    u, v = math.sin(h), math.cos(h)
    matrix = [
        c,
        -s * u,
        s * v,
        s,
        c * u,
        -c * v,
        0.0,
        v,
        u,
        0.0,
        0.0,
        0.0,
        1.0,
        0.0,
        0.0,
        0.0,
    ]
    view.Orientation3 = call(util, "CreateTransform", _array(matrix))
    call(m, "ClearSelection2", True)
    call(m, "ViewZoomtofit2")
    call(m, "GraphicsRedraw2")


def _rgb(rgb):
    return _array([*rgb, 0.38, 0.8, 0.25, 0.38, 0.0, 0.0])


def create_part(
    output_dir,
    name,
    features,
    color=(0.55, 0.63, 0.7),
    template=None,
    export_step=True,
    launch=False,
    close_after_save=False,
):
    name = _name(name)
    features = _features(features)
    rgb = _color(color)
    with sw._LOCK, sw._apartment():
        app, _ = sw._connect(launch)
        _ensure_free(app, [name])
        folder = sw._empty_output(output_dir)
        m = _new(app, False, template)
        plane = _plane(m)
        actual = [_extrude(m, plane, f) for f in features]
        m.MaterialPropertyValues = _rgb(rgb)
        call(m, "EditRebuild3")
        bodies = call(m, "GetBodies2", 0, False) or []
        if not bodies:
            raise RuntimeError("No solid bodies created")
        _view(app, m)
        result = {
            "features": actual,
            "solid_bodies": len(bodies),
            "native": _save_new(m, folder / (name + ".SLDPRT")),
        }
        if export_step:
            result["step"] = _step(m, folder / (name + ".STEP"))
        if close_after_save and not value(m, "GetSaveFlag"):
            call(app, "CloseDoc", value(m, "GetTitle"))
        return result


def _placement(row):
    if not isinstance(row, dict) or set(row) - {
        "path",
        "offset_mm",
        "color",
        "angle_deg",
    }:
        raise ValueError("Unexpected component fields")
    path = Path(row["path"]).resolve(strict=True)
    if path.suffix.lower() != ".sldprt" or not path.is_file():
        raise ValueError("Expected a standalone SLDPRT")
    xyz = _vector(row.get("offset_mm", [0, 0, 0]))
    angle = math.radians(_number(row.get("angle_deg", 0)))
    s, c = math.sin(angle), math.cos(angle)
    mat = [
        c,
        s,
        0.0,
        -s,
        c,
        0.0,
        0.0,
        0.0,
        1.0,
        *(v / 1000 for v in xyz),
        1.0,
        0.0,
        0.0,
        0.0,
    ]
    return path, mat, _color(row["color"]) if "color" in row else None


def create_assembly(
    output_dir, name, components, template=None, export_step=True, launch=False
):
    name = _name(name)
    if not 1 <= len(components) <= 256:
        raise ValueError("Provide 1 to 256 components")
    rows = [_placement(item) for item in components]
    unique = {}
    for p, _, _ in rows:
        if unique.setdefault(p.name.casefold(), p) != p:
            raise ValueError("Conflicting part filenames")
    if name.casefold() in {p.stem.casefold() for p in unique.values()}:
        raise ValueError("Assembly and parts require distinct names")
    with sw._LOCK, sw._apartment():
        app, _ = sw._connect(launch)
        _ensure_free(app, [name, *[p.stem for p in unique.values()]])
        folder = sw._empty_output(output_dir)
        for p in unique.values():
            with p.open("rb") as source, (folder / p.name).open("xb") as dest:
                shutil.copyfileobj(source, dest)
        doc = _new(app, True, template)
        com, _, variant, _ = sw._modules()
        null = variant(com.VT_DISPATCH, None)
        paths = [str(folder / p.name) for p, _, _ in rows]
        transforms = [n for _, mat, _ in rows for n in mat]
        added = (
            call(
                doc,
                "AddComponents3",
                _array(paths, True),
                _array(transforms),
                _array([""] * len(paths), True),
            )
            or []
        )
        if len(added) != len(rows):
            raise RuntimeError("Incomplete insertion")
        for comp, (part, tf, rgb) in zip(added, rows, strict=True):
            if comp is None or Path(value(comp, "GetPathName")) != folder / part.name:
                raise RuntimeError("Part path mismatch")
            actual = value(value(comp, "Transform2"), "ArrayData")
            if any(abs(x - y) > 1e-8 for x, y in zip(actual[:13], tf[:13])):
                raise RuntimeError(f"Placement mismatch: {part.name}")
            if rgb:
                comp.MaterialPropertyValues = _rgb(rgb)
            if not value(comp, "IsFixed"):
                if not call(comp, "Select4", False, null, False):
                    raise RuntimeError("Component selection failed")
                call(doc, "FixComponent")
            if not value(comp, "IsFixed"):
                raise RuntimeError("Component not fixed")
        call(doc, "ClearSelection2", True)
        call(doc, "EditRebuild3")
        _view(app, doc)
        result = {
            "components": len(added),
            "unique_parts": len(unique),
            "native": _save_new(doc, folder / (name + ".SLDASM")),
        }
        if export_step:
            result["step"] = _step(doc, folder / (name + ".STEP"))
        result["references"] = sw._dependency_report(doc, folder)
        return result
