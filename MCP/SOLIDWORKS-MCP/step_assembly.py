"""Assemble local STEP parts into a verified, millimetre STEP AP242 file."""

from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from OCP.Bnd import Bnd_Box
from OCP.BRep import BRep_Builder
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.collections import Sequence_TDF_Label
from OCP.gp import gp_Ax1, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.Interface import Interface_Static
from OCP.Quantity import Quantity_Color, Quantity_TOC_RGB
from OCP.STEPCAFControl import STEPCAFControl_Reader, STEPCAFControl_Writer
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Reader
from OCP.TCollection import TCollection_AsciiString, TCollection_ExtendedString
from OCP.TDataStd import TDataStd_Name
from OCP.TDF import TDF_Label, TDF_Tool
from OCP.TDocStd import TDocStd_Document
from OCP.TopAbs import TopAbs_FACE, TopAbs_SHELL, TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS_Compound
from OCP.XCAFDoc import XCAFDoc_ColorGen, XCAFDoc_ColorSurf, XCAFDoc_DocumentTool


def _require(condition, message):
    if not condition:
        raise RuntimeError(message)


def _path(value, *, new=False):
    path = Path(value).expanduser()
    if not path.is_absolute() or str(path).startswith(("\\\\", "//")):
        raise ValueError("Expected an absolute local STEP path")
    if path.suffix.lower() not in {".step", ".stp"}:
        raise ValueError("Expected a .step or .stp filename")
    if new and (path.exists() or path.is_symlink()):
        raise FileExistsError(path)
    path = path.resolve(strict=not new)
    if new:
        if not path.parent.is_dir():
            raise FileNotFoundError(path.parent)
    elif not path.is_file():
        raise ValueError("STEP input must be a file")
    return path


def _vector(value, label):
    if not isinstance(value, (list, tuple)) or any(isinstance(x, bool) for x in value):
        raise ValueError(f"{label} requires three finite numbers")
    try:
        result = tuple(float(item) for item in value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} requires three finite numbers") from exc
    if len(result) != 3 or not all(math.isfinite(item) for item in result):
        raise ValueError(f"{label} requires three finite numbers")
    return result


def _hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _shapes(shape, kind, avoid=None):
    explorer = (
        TopExp_Explorer(shape, kind)
        if avoid is None
        else TopExp_Explorer(shape, kind, avoid)
    )
    while explorer.More():
        yield explorer.Current()
        explorer.Next()


def _stats(shape):
    box = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, box, False, False)
    _require(not box.IsVoid(), "STEP contains no bounded geometry")
    properties = GProp_GProps()
    BRepGProp.SurfaceProperties_s(shape, properties, 1e-9)
    volume = 0.0
    for solid in _shapes(shape, TopAbs_SOLID):
        solid_properties = GProp_GProps()
        BRepGProp.VolumeProperties_s(solid, solid_properties, 1e-9)
        volume += solid_properties.Mass()
    return {
        "valid": BRepCheck_Analyzer(shape).IsValid(),
        "solids": sum(1 for _ in _shapes(shape, TopAbs_SOLID)),
        "free_shells": sum(1 for _ in _shapes(shape, TopAbs_SHELL, TopAbs_SOLID)),
        "faces": sum(1 for _ in _shapes(shape, TopAbs_FACE)),
        "free_faces": sum(1 for _ in _shapes(shape, TopAbs_FACE, TopAbs_SHELL)),
        "bounds_mm": [*box.CornerMin().Coord(), *box.CornerMax().Coord()],
        "surface_centroid_mm": list(properties.CentreOfMass().Coord()),
        "surface_area_mm2": properties.Mass(),
        "solid_volume_mm3": volume,
    }


def _compare(actual, expected):
    for key in ("valid", "solids", "free_shells", "faces", "free_faces"):
        _require(actual[key] == expected[key], f"Round-trip changed {key}")
    for key, tolerance in (("bounds_mm", 1e-5), ("surface_centroid_mm", 1e-4)):
        _require(
            max(abs(a - b) for a, b in zip(actual[key], expected[key])) < tolerance,
            f"Round-trip changed {key}",
        )
    for key in ("surface_area_mm2", "solid_volume_mm3"):
        _require(
            math.isclose(actual[key], expected[key], rel_tol=1e-7, abs_tol=1e-5),
            f"Round-trip changed {key}",
        )


def _read(path):
    reader = STEPControl_Reader()
    _require(reader.ReadFile(str(path)) == IFSelect_RetDone, "Cannot read STEP")
    _require(reader.TransferRoots() > 0, "STEP has no transferable roots")
    shape = reader.OneShape()
    _require(not shape.IsNull(), "STEP has no geometry")
    return shape


def _document():
    document = TDocStd_Document(TCollection_ExtendedString("MDTV-XCAF"))
    return (
        document,
        XCAFDoc_DocumentTool.ShapeTool_s(document.Main()),
        XCAFDoc_DocumentTool.ColorTool_s(document.Main()),
    )


def _name(label, value=None):
    if value is not None:
        TDataStd_Name.Set_s(label, TCollection_ExtendedString(value, True))
        return value
    attribute = TDataStd_Name()
    return (
        attribute.Get().ToExtString()
        if label.FindAttribute(TDataStd_Name.GetID_s(), attribute)
        else ""
    )


def _children(shape_tool, label):
    sequence = Sequence_TDF_Label()
    shape_tool.GetComponents_s(label, sequence, False)
    return [sequence.Value(index) for index in range(1, sequence.Length() + 1)]


def _matrix(transform):
    return [[transform.Value(r, c) for c in range(1, 5)] for r in range(1, 4)]


def _colour(shape_tool, color_tool, label, rgb):
    color = Quantity_Color()
    referred = TDF_Label()
    _require(shape_tool.GetReferredShape_s(label, referred), "Missing part definition")
    inherited = None
    for target in (label, referred):
        if color_tool.GetColor_s(target, XCAFDoc_ColorGen, color):
            inherited = (color.Red(), color.Green(), color.Blue())
            break
    for face in _shapes(shape_tool.GetShape_s(referred), TopAbs_FACE):
        face_label = TDF_Label()
        found = shape_tool.FindSubShape(referred, face, face_label)
        found = found and color_tool.GetColor_s(face_label, XCAFDoc_ColorSurf, color)
        actual = (color.Red(), color.Green(), color.Blue()) if found else inherited
        _require(
            actual is not None and max(abs(a - b) for a, b in zip(actual, rgb)) < 1e-6,
            "Round-trip changed part colour",
        )


def export_assembly(components, output):
    """Export a new AP242 file and return its round-trip verification summary.

    Each component provides an absolute local STEP ``path``. Optional fields are
    ``name``, ``offset_mm`` (three numbers), ``angle_deg`` (about global +Z), and
    ``color`` (three RGB numbers in [0, 1], default neutral grey). Rotation precedes
    translation. Repeated source/colour pairs share a definition. Existing output
    files are refused. Original solids and independent surfaces are preserved.
    """
    output = _path(output, new=True)
    if not isinstance(components, list) or not components:
        raise ValueError("components must be a nonempty list")
    entries, used_names = [], set()
    for index, item in enumerate(components, 1):
        if not isinstance(item, dict):
            raise TypeError("Each component must be a dictionary")
        if set(item) - {"path", "name", "offset_mm", "angle_deg", "color"}:
            raise ValueError("Unexpected component fields")
        if not isinstance(item.get("path"), (str, Path)):
            raise TypeError("Missing STEP path")
        source = _path(item["path"])
        offset = _vector(item.get("offset_mm", (0, 0, 0)), "offset_mm")
        rgb = _vector(item.get("color", (0.7, 0.7, 0.7)), "color")
        if not all(0 <= value <= 1 for value in rgb):
            raise ValueError("color must contain RGB values in [0, 1]")
        angle = float(item.get("angle_deg", 0))
        if not math.isfinite(angle):
            raise ValueError("angle_deg must be finite")
        requested = item.get("name", f"Component_{index:04d}")
        if (
            not isinstance(requested, str)
            or not requested.strip()
            or "\x00" in requested
        ):
            raise ValueError("name must be a nonempty string without null characters")
        name, suffix = requested, 2
        while name in used_names:
            name = f"{requested}_{suffix:02d}"
            suffix += 1
        used_names.add(name)
        entries.append((source, name, offset, angle, rgb))

    document, shape_tool, color_tool = _document()
    compound = TopoDS_Compound()
    BRep_Builder().MakeCompound(compound)
    root = shape_tool.AddShape(compound, True)
    _name(root, "STEP_Assembly")
    sources, definitions, expected = {}, {}, {}
    for source, name, offset, angle, rgb in entries:
        if source not in sources:
            fingerprint = _hash(source)
            shape = _read(source)
            sources[source] = (shape, fingerprint)
        shape, fingerprint = sources[source]
        key = (source, rgb)
        if key not in definitions:
            definition_shape = BRepBuilderAPI_Copy(shape).Shape()
            definition = shape_tool.AddShape(definition_shape, False)
            _name(definition, f"Part_{len(definitions) + 1:04d}")
            color = Quantity_Color(*rgb, Quantity_TOC_RGB)
            color_tool.SetColor(definition, color, XCAFDoc_ColorGen)
            for face in _shapes(definition_shape, TopAbs_FACE):
                subshape = shape_tool.AddSubShape(definition, face)
                _require(not subshape.IsNull(), "Cannot assign surface colour")
                color_tool.SetColor(subshape, color, XCAFDoc_ColorSurf)
            definitions[key] = definition
        transform = gp_Trsf()
        transform.SetRotation(
            gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1)), math.radians(angle)
        )
        transform.SetTranslationPart(gp_Vec(*offset))
        location = TopLoc_Location(transform)
        instance = shape_tool.AddComponent(root, definitions[key], location)
        _name(instance, name)
        expected[name] = (key, _matrix(transform), _stats(shape.Moved(location)), rgb)
    shape_tool.UpdateAssemblies()
    original = _stats(shape_tool.GetShape_s(root))

    with tempfile.TemporaryDirectory(
        prefix="step-assembly-", dir=output.parent
    ) as temp:
        staged = Path(temp) / "assembly.step"
        writer = STEPCAFControl_Writer()
        writer.SetColorMode(True)
        writer.SetNameMode(True)
        previous = {
            key: Interface_Static.CVal_s(key)
            for key in ("write.step.schema", "write.step.unit")
        }
        try:
            _require(
                Interface_Static.SetCVal_s("write.step.schema", "AP242DIS"),
                "Cannot select AP242",
            )
            _require(
                Interface_Static.SetCVal_s("write.step.unit", "MM"),
                "Cannot select millimetres",
            )
            _require(
                writer.Transfer(document, STEPControl_AsIs), "Cannot transfer assembly"
            )
            _require(
                writer.Write(str(staged)) == IFSelect_RetDone, "Cannot write AP242"
            )
        finally:
            for key, value in previous.items():
                Interface_Static.SetCVal_s(key, value)
        restored, restored_tool, restored_colors = _document()
        reader = STEPCAFControl_Reader()
        reader.SetColorMode(True)
        reader.SetNameMode(True)
        _require(
            reader.ReadFile(str(staged)) == IFSelect_RetDone, "Cannot read assembly"
        )
        _require(reader.Transfer(restored), "Cannot transfer assembly on read-back")
        roots = Sequence_TDF_Label()
        restored_tool.GetFreeShapes(roots)
        _require(roots.Length() == 1, "Round-trip changed assembly roots")
        root = roots.Value(1)
        children = _children(restored_tool, root)
        _require(len(children) == len(entries), "Round-trip changed component count")
        found, reused = set(), {}
        for child in children:
            name = _name(child)
            _require(
                name in expected and name not in found,
                "Round-trip changed component names",
            )
            found.add(name)
            key, placement, geometry, rgb = expected[name]
            actual = _matrix(restored_tool.GetLocation_s(child).Transformation())
            _require(
                max(
                    abs(a - b)
                    for row, target in zip(actual, placement)
                    for a, b in zip(row, target)
                )
                < 1e-9,
                "Round-trip changed component placement",
            )
            _compare(_stats(restored_tool.GetShape_s(child)), geometry)
            _colour(restored_tool, restored_colors, child, rgb)
            definition = TDF_Label()
            _require(
                restored_tool.GetReferredShape_s(child, definition),
                "Missing definition",
            )
            entry = TCollection_AsciiString()
            TDF_Tool.Entry_s(definition, entry)
            value = entry.ToCString()
            _require(
                key not in reused or reused[key] == value,
                "Round-trip split a shared definition",
            )
            reused[key] = value
        _require(
            len(set(reused.values())) == len(definitions),
            "Round-trip merged definitions",
        )
        _compare(_stats(restored_tool.GetShape_s(root)), original)
        _compare(_stats(_read(staged)), original)
        for source, (_, fingerprint) in sources.items():
            _require(_hash(source) == fingerprint, "Input STEP changed during export")
        # Publish a complete file without replacing a concurrent caller's target.
        if os.name == "nt":
            staged.rename(output)
        else:
            os.link(staged, output)
    return {
        "output": str(output),
        "format": "STEP AP242",
        "length_unit": "millimetre",
        "sha256": _hash(output),
        "verified": True,
        "components": len(entries),
        "unique_definitions": len(definitions),
        "geometry": original,
    }


def export_isolated(components, output):
    """Separate OCCT's native stdout and process-global writer settings from MCP."""
    with tempfile.TemporaryDirectory(prefix="step-result-") as folder:
        report = Path(folder) / "result.json"
        process = subprocess.run(
            [sys.executable, "-I", str(Path(__file__).resolve()), "--worker"],
            input=json.dumps(
                [components, output, str(report)], allow_nan=False
            ).encode(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            check=False,
        )
        if process.returncode or not report.is_file():
            raise RuntimeError(f"STEP export worker failed ({process.returncode})")
        result = json.loads(report.read_text(encoding="utf-8"))
        if "error" in result:
            raise ValueError(result["error"])
        return result


if __name__ == "__main__" and sys.argv[1:] == ["--worker"]:
    rows, target, report_path = json.load(sys.stdin.buffer)
    try:
        result = export_assembly(rows, target)
    except (TypeError, ValueError, RuntimeError, OSError, OverflowError) as exc:
        result = {"error": f"{type(exc).__name__}: {exc}"}
    with Path(report_path).open("x", encoding="utf-8") as stream:
        json.dump(result, stream, allow_nan=False)
