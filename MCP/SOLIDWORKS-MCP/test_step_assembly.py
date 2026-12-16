"""STEP assembly tests use only synthetic local geometry and temporary files."""

import itertools
import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from OCP.BRep import BRep_Builder
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.collections import Sequence_TDF_Label
from OCP.gp import gp_Dir, gp_Pln, gp_Pnt
from OCP.IFSelect import IFSelect_RetDone
from OCP.Quantity import Quantity_Color
from OCP.STEPCAFControl import STEPCAFControl_Reader
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
from OCP.TCollection import TCollection_AsciiString, TCollection_ExtendedString
from OCP.TDataStd import TDataStd_Name
from OCP.TDF import TDF_Label, TDF_Tool
from OCP.TDocStd import TDocStd_Document
from OCP.TopAbs import TopAbs_FACE
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS_Compound
from OCP.XCAFDoc import XCAFDoc_ColorGen, XCAFDoc_ColorSurf, XCAFDoc_DocumentTool

import step_assembly as assembly


class StepAssemblyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="step-assembly-test-")
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.box = self._save(
            BRepPrimAPI_MakeBox(gp_Pnt(-12, -7, 2), 24, 14, 6).Shape(), "box.step"
        )
        compound = TopoDS_Compound()
        builder = BRep_Builder()
        builder.MakeCompound(compound)
        builder.Add(compound, BRepPrimAPI_MakeBox(gp_Pnt(-8, -3, 1), 11, 17, 9).Shape())
        face = BRepBuilderAPI_MakeFace(
            gp_Pln(gp_Pnt(3, 5, 40), gp_Dir(0, 0, 1)), 0, 13, 0, 19
        ).Face()
        builder.Add(compound, face)
        self.mixed = self._save(compound, "mixed.step")
        self.output = self.folder / "assembly.step"

    def _save(self, shape, filename):
        path = self.folder / filename
        writer = STEPControl_Writer()
        writer.Transfer(shape, STEPControl_AsIs)
        self.assertEqual(writer.Write(str(path)), IFSelect_RetDone)
        return str(path)

    def _children(self):
        document = TDocStd_Document(TCollection_ExtendedString("MDTV-XCAF"))
        reader = STEPCAFControl_Reader()
        reader.SetColorMode(True)
        reader.SetNameMode(True)
        self.assertEqual(reader.ReadFile(str(self.output)), IFSelect_RetDone)
        self.assertTrue(reader.Transfer(document))
        shape_tool = XCAFDoc_DocumentTool.ShapeTool_s(document.Main())
        color_tool = XCAFDoc_DocumentTool.ColorTool_s(document.Main())
        roots, children = Sequence_TDF_Label(), Sequence_TDF_Label()
        shape_tool.GetFreeShapes(roots)
        self.assertEqual(roots.Length(), 1)
        shape_tool.GetComponents_s(roots.Value(1), children, False)
        return document, shape_tool, color_tool, children

    def test_mixed_geometry_colours_shared_definitions_and_rotations(self):
        components = [
            {
                "path": self.box,
                "name": "Plate",
                "offset_mm": [30, -80, 4],
                "angle_deg": 17.25,
                "color": [0.2, 0.4, 0.6],
            },
            {
                "path": self.mixed,
                "name": "Mixed",
                "offset_mm": [80, 40, 20],
                "angle_deg": 90,
                "color": [0.8, 0.2, 0.1],
            },
            {
                "path": self.mixed,
                "name": "Mixed",
                "offset_mm": [-70, 30, 10],
                "angle_deg": -23.5,
                "color": [0.8, 0.2, 0.1],
            },
            {
                "path": self.mixed,
                "name": "Mixed_02",
                "offset_mm": [200, 200, 0],
                "color": [0.1, 0.2, 0.8],
            },
        ]
        originals = {path: Path(path).read_bytes() for path in (self.box, self.mixed)}
        report = assembly.export_assembly(components, str(self.output))
        self.assertTrue(report["verified"])
        self.assertEqual(report["components"], 4)
        self.assertEqual(report["unique_definitions"], 3)
        self.assertEqual(report["geometry"]["solids"], 4)
        self.assertEqual(report["geometry"]["free_shells"], 3)
        self.assertEqual(report["geometry"]["faces"], 27)
        self.assertIn(
            b"AP242_MANAGED_MODEL_BASED_3D_ENGINEERING", self.output.read_bytes()
        )
        _document, shape_tool, colors, children = self._children()
        names, references = [], []
        for index, component in enumerate(components, 1):
            child = children.Value(index)
            attribute = TDataStd_Name()
            self.assertTrue(child.FindAttribute(TDataStd_Name.GetID_s(), attribute))
            names.append(attribute.Get().ToExtString())
            transform = shape_tool.GetLocation_s(child).Transformation()
            point = gp_Pnt(2, 3, 5).Transformed(transform).Coord()
            radians = math.radians(component.get("angle_deg", 0))
            cosine, sine = math.cos(radians), math.sin(radians)
            offset = component["offset_mm"]
            expected = (
                2 * cosine - 3 * sine + offset[0],
                2 * sine + 3 * cosine + offset[1],
                5 + offset[2],
            )
            for actual, target in zip(point, expected):
                self.assertAlmostEqual(actual, target, places=7)
            definition = TDF_Label()
            self.assertTrue(shape_tool.GetReferredShape_s(child, definition))
            entry = TCollection_AsciiString()
            TDF_Tool.Entry_s(definition, entry)
            references.append(entry.ToCString())
            color = Quantity_Color()
            inherited = None
            if colors.GetColor_s(definition, XCAFDoc_ColorGen, color):
                inherited = (color.Red(), color.Green(), color.Blue())
            faces = TopExp_Explorer(shape_tool.GetShape_s(definition), TopAbs_FACE)
            while faces.More():
                label = TDF_Label()
                found = shape_tool.FindSubShape(definition, faces.Current(), label)
                found = found and colors.GetColor_s(label, XCAFDoc_ColorSurf, color)
                rgb = (color.Red(), color.Green(), color.Blue()) if found else inherited
                self.assertIsNotNone(rgb)
                for actual, target in zip(rgb, component["color"]):
                    self.assertAlmostEqual(actual, target, places=6)
                faces.Next()
        self.assertEqual(len(set(names)), 4)
        self.assertEqual(references[1], references[2])
        self.assertNotEqual(references[1], references[3])
        for path, content in originals.items():
            self.assertEqual(Path(path).read_bytes(), content)

    def test_defaults_and_rotated_bounds_in_millimetres(self):
        report = assembly.export_assembly([{"path": self.box}], str(self.output))
        self.assertEqual(report["components"], 1)
        self.assertEqual(report["geometry"]["bounds_mm"], [-12, -7, 2, 12, 7, 8])
        output = self.folder / "rotated.step"
        report = assembly.export_assembly(
            [{"path": self.box, "offset_mm": [100, 200, 300], "angle_deg": 90}],
            str(output),
        )
        corners = [
            (100 - y, 200 + x, 300 + z)
            for x, y, z in itertools.product((-12, 12), (-7, 7), (2, 8))
        ]
        expected = [min(p[axis] for p in corners) for axis in range(3)]
        expected += [max(p[axis] for p in corners) for axis in range(3)]
        for actual, target in zip(report["geometry"]["bounds_mm"], expected):
            self.assertAlmostEqual(actual, target, places=7)

    def test_existing_output_is_refused_before_reading_input(self):
        self.output.write_bytes(b"keep existing output")
        with (
            patch.object(assembly, "_read", side_effect=AssertionError("Input read")),
            self.assertRaises(FileExistsError),
        ):
            assembly.export_assembly([{"path": self.box}], str(self.output))
        self.assertEqual(self.output.read_bytes(), b"keep existing output")

    def test_isolated_writer_reuses_definitions_and_keeps_output_safe(self):
        rows = [
            {"path": self.box, "name": "底板"},
            {"path": self.box, "name": "底板", "offset_mm": [0, 0, 20]},
        ]
        result = assembly.export_isolated(rows, str(self.output))
        self.assertTrue(result["verified"])
        self.assertEqual(result["components"], 2)
        self.assertEqual(result["unique_definitions"], 1)
        contents = self.output.read_bytes()
        with self.assertRaisesRegex(ValueError, "FileExistsError"):
            assembly.export_isolated(rows, str(self.output))
        self.assertEqual(contents, self.output.read_bytes())

    def test_concurrent_target_creation_is_not_overwritten(self):
        compare = assembly._compare

        def create_target(actual, expected):
            if not self.output.exists():
                self.output.write_bytes(b"created by another caller")
            compare(actual, expected)

        with (
            patch.object(assembly, "_compare", side_effect=create_target),
            self.assertRaises(FileExistsError),
        ):
            assembly.export_assembly([{"path": self.box}], str(self.output))
        self.assertEqual(self.output.read_bytes(), b"created by another caller")

    def test_failed_verification_does_not_publish_output(self):
        with (
            patch.object(
                assembly, "_compare", side_effect=RuntimeError("Synthetic failure")
            ),
            self.assertRaisesRegex(RuntimeError, "Synthetic failure"),
        ):
            assembly.export_assembly([{"path": self.box}], str(self.output))
        self.assertFalse(self.output.exists())
        self.assertFalse(list(self.folder.glob("step-assembly-*")))

    def test_modified_source_is_detected(self):
        read = assembly._read

        def mutate_source(path):
            shape = read(path)
            if path == Path(self.box):
                path.write_bytes(path.read_bytes() + b"\n")
            return shape

        with (
            patch.object(assembly, "_read", side_effect=mutate_source),
            self.assertRaisesRegex(RuntimeError, "changed during export"),
        ):
            assembly.export_assembly([{"path": self.box}], str(self.output))
        self.assertFalse(self.output.exists())

    def test_invalid_arguments_do_not_publish_output(self):
        cases = [
            [],
            ["invalid"],
            [{"path": "relative.step"}],
            [{"path": self.box, "offset_mm": [1, 2]}],
            [{"path": self.box, "offset_mm": [0, float("nan"), 0]}],
            [{"path": self.box, "color": [1.1, 0, 0]}],
            [{"path": self.box, "angle_deg": float("inf")}],
            [{"path": self.box, "name": ""}],
            [{"path": self.box, "color": "123"}],
            [{"path": self.box, "offset": [5, 6, 7]}],
            [{"name": "AbsentSource"}],
        ]
        for components in cases:
            with self.subTest(components=components):
                with self.assertRaises((TypeError, ValueError)):
                    assembly.export_assembly(components, str(self.output))
                self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
