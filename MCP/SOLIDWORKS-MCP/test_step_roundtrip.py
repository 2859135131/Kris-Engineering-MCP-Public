"""Synthetic STEP round-trip tests. Run beside step_tools.py with unittest."""

import tempfile
import unittest
from pathlib import Path

from OCP.BRep import BRep_Builder
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.gp import gp_Pnt
from OCP.IFSelect import IFSelect_RetDone
from OCP.Interface import Interface_Static
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
from OCP.TopoDS import TopoDS_Compound

from step_tools import (
    FlatStep,
    extract_assembly,
    extract_step,
    inspect_step,
    validate_step,
)


class StepRoundTripTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="solidwork-mcp-test-")
        cls.addClassCleanup(cls.temp.cleanup)
        cls.folder = Path(cls.temp.name)
        cls.source = cls.folder / "two_boxes.step"
        builder = BRep_Builder()
        compound = TopoDS_Compound()
        builder.MakeCompound(compound)
        builder.Add(compound, BRepPrimAPI_MakeBox(10, 20, 30).Shape())
        builder.Add(compound, BRepPrimAPI_MakeBox(gp_Pnt(25, 0, 0), 5, 6, 7).Shape())
        writer = STEPControl_Writer()
        assembly_mode = Interface_Static.IVal_s("write.step.assembly")
        try:
            Interface_Static.SetIVal_s("write.step.assembly", 0)
            if writer.Transfer(compound, STEPControl_AsIs) != IFSelect_RetDone:
                raise RuntimeError("Synthetic STEP transfer failed")
        finally:
            Interface_Static.SetIVal_s("write.step.assembly", assembly_mode)
        if writer.Write(str(cls.source)) != IFSelect_RetDone:
            raise RuntimeError("Synthetic STEP write failed")
        cls.original = cls.source.read_bytes()
        cls.parts = sorted(
            inspect_step(str(cls.source))["items"],
            key=lambda item: item["bounds_hint"][0],
        )

    def assert_geometry(self, path, solids, bounds):
        result = validate_step(str(path))
        self.assertTrue(result["valid"])
        self.assertEqual(result["invalid_faces"], 0)
        self.assertEqual(result["solids"], solids)
        self.assertEqual(result["bounds_mm"], bounds)

    def test_inspection_and_id_extraction(self):
        self.assertTrue(FlatStep(self.source).supported)
        self.assertEqual(len(self.parts), 2)
        self.assertEqual(self.parts[0]["bounds_hint"], [0, 0, 0, 10, 20, 30])
        output = self.folder / "first_box.step"
        result = extract_step(str(self.source), [self.parts[0]["id"]], str(output))
        self.assertEqual(result["counts"], {"solid": 1})
        self.assert_geometry(output, 1, [0, 0, 0, 10, 20, 30])
        self.assertEqual(self.source.read_bytes(), self.original)

    def test_assembly_groups_preserve_geometry(self):
        output = self.folder / "boxes_assembly.step"
        groups = {"box_a": [self.parts[0]["id"]], "box_b": [self.parts[1]["id"]]}
        result = extract_assembly(str(self.source), groups, str(output))
        self.assertEqual(result["counts"], {"solid": 2})
        assembled = FlatStep(output)
        self.assertTrue(assembled.assembly)
        self.assertEqual(assembled.product_count, 3)
        self.assertEqual(
            sum(
                r.startswith(b"NEXT_ASSEMBLY_USAGE_OCCURRENCE")
                for r in assembled.records.values()
            ),
            2,
        )
        self.assert_geometry(output, 2, [0, 0, 0, 30, 20, 30])

    def test_overwrite_rejected(self):
        output = self.folder / "existing.step"
        output.write_bytes(b"keep this file")
        selected = [self.parts[0]["id"]]
        for destination in (self.source, output):
            with self.assertRaises(FileExistsError):
                extract_step(str(self.source), selected, str(destination))
            with self.assertRaises(FileExistsError):
                extract_assembly(str(self.source), {"box": selected}, str(destination))
        self.assertEqual(output.read_bytes(), b"keep this file")
        self.assertEqual(self.source.read_bytes(), self.original)


if __name__ == "__main__":
    unittest.main()
