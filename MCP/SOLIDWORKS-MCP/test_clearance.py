"""Synthetic, read-only STEP clearance tests. No SOLIDWORKS session is needed.

Run with .venv/Scripts/python.exe test_clearance.py -v.
All synthetic geometry is stored in a temporary directory.
"""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from OCP.BRep import BRep_Builder
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.gp import gp_Ax3, gp_Cylinder, gp_Dir, gp_Pln, gp_Pnt
from OCP.IFSelect import IFSelect_RetDone
from OCP.Interface import Interface_Static
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
from OCP.TopoDS import TopoDS_Compound

from step_clearance import check_clearance
from step_tools import mass_properties


class ClearanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix="synthetic-clearance-")
        cls.addClassCleanup(cls.temporary.cleanup)
        cls.folder = Path(cls.temporary.name)

        def box(x, y=0, z=0, size=10):
            return BRepPrimAPI_MakeBox(gp_Pnt(x, y, z), size, size, size).Shape()

        def compound(*shapes):
            builder = BRep_Builder()
            output = TopoDS_Compound()
            builder.MakeCompound(output)
            for shape in shapes:
                builder.Add(output, shape)
            return output

        def write(name, shape, unit="MM"):
            path = cls.folder / f"{name}.step"
            writer = STEPControl_Writer()
            original_assembly = Interface_Static.IVal_s("write.step.assembly")
            original_unit = Interface_Static.CVal_s("write.step.unit")
            try:
                Interface_Static.SetIVal_s("write.step.assembly", 0)
                Interface_Static.SetCVal_s("write.step.unit", unit)
                if writer.Transfer(shape, STEPControl_AsIs) != IFSelect_RetDone:
                    raise RuntimeError("Synthetic STEP transfer failed.")
                if writer.Write(str(path)) != IFSelect_RetDone:
                    raise RuntimeError("Synthetic STEP write failed.")
            finally:
                Interface_Static.SetIVal_s("write.step.assembly", original_assembly)
                Interface_Static.SetCVal_s("write.step.unit", original_unit)
            return path

        cls.box = write("box", box(0))
        cls.far = write("far", box(15))
        cls.inner = write("inner", box(2, 2, 2, 2))
        cls.multiple = write("multiple", compound(box(0), box(100)))
        cls.overlapping = write("overlapping", compound(box(0), box(5)))
        cls.unit_metres = write("unit_metres", box(0), "M")
        face = BRepBuilderAPI_MakeFace(
            gp_Pln(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1)), 0, 10, 0, 10
        ).Shape()
        cls.face = write("face", face)
        cylinder = BRepBuilderAPI_MakeFace(
            gp_Cylinder(gp_Ax3(), 5), 0, math.tau, 0, 10
        ).Shape()
        cls.cylinder_surface = write("cylinder_surface", cylinder)
        cls.mixed = write("mixed", compound(box(0), face))
        cls.hashes = {
            path: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in cls.folder.glob("*.step")
        }

    def assert_close(self, result, key, expected):
        self.assertAlmostEqual(result[key], expected, places=6)

    def test_mass_properties_and_unit_conversion(self):
        for source in (self.box, self.unit_metres):
            result = mass_properties(str(source), density_kg_m3=7850)
            self.assert_close(result, "volume_mm3", 1000)
            self.assert_close(result, "surface_area_mm2", 600)
            self.assert_close(result, "mass_kg", 0.00785)
            for value in result["centroid_mm"]:
                self.assertAlmostEqual(value, 5)
            self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), self.hashes[source])

    def test_per_occurrence_not_union_and_no_default_density(self):
        result = mass_properties(str(self.overlapping))
        self.assertIsNone(result["mass_kg"])
        self.assert_close(result, "volume_mm3", 2000)
        self.assertAlmostEqual(result["centroid_mm"][0], 7.5)

    def test_mass_rejects_free_faces_and_invalid_density(self):
        for source in (self.face, self.mixed):
            with self.assertRaisesRegex(RuntimeError, "Free faces"):
                mass_properties(str(source))
        for density in (0, -1, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                mass_properties(str(self.box), density)

    def test_gap_and_source_unchanged(self):
        result = check_clearance(self.box, self.far)
        self.assertEqual(result["classification"], "gap")
        self.assert_close(result, "minimum_distance_mm", 5)
        self.assert_close(result, "intersection_volume_mm3", 0)
        self.assertEqual(result["distance_status"], "complete")
        self.assertEqual(result["intersection_volume_status"], "complete")
        self.assertEqual(result["screening"]["volume_candidates"], 0)
        for path, digest in self.hashes.items():
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest)

    def test_contact_and_representative_points(self):
        result = check_clearance(self.box, self.box, offset_b_mm=[10, 0, 0])
        self.assertEqual(result["classification"], "contact")
        self.assert_close(result, "minimum_distance_mm", 0)
        self.assert_close(result, "intersection_volume_mm3", 0)
        nearest = result["nearest_pair"]
        self.assertEqual(nearest["kind_a"], "solid")
        self.assertEqual(nearest["kind_b"], "solid")
        self.assertEqual(len(nearest["point_a_mm"]), 3)
        self.assertEqual(len(nearest["point_b_mm"]), 3)
        for first, second in zip(nearest["point_a_mm"], nearest["point_b_mm"]):
            self.assertAlmostEqual(first, second, places=6)

    def test_positive_gap_within_contact_tolerance(self):
        result = check_clearance(self.box, self.box, offset_b_mm=[10.0005, 0, 0])
        self.assertEqual(result["classification"], "contact")
        self.assert_close(result, "minimum_distance_mm", 0.0005)
        self.assert_close(result, "intersection_volume_mm3", 0)
        self.assertTrue(any("small positive gaps" in x for x in result["limitations"]))

    def test_overlap_volume(self):
        result = check_clearance(self.box, self.box, offset_b_mm=[5, 0, 0])
        self.assertEqual(result["classification"], "interference")
        self.assert_close(result, "minimum_distance_mm", 0)
        self.assert_close(result, "intersection_volume_mm3", 500)
        self.assertEqual(len(result["solid_pair_intersections"]), 1)
        self.assertEqual(result["failures"], [])

    def test_containment_volume(self):
        result = check_clearance(self.box, self.inner)
        self.assertEqual(result["classification"], "interference")
        self.assert_close(result, "minimum_distance_mm", 0)
        self.assert_close(result, "intersection_volume_mm3", 8)
        self.assertTrue(result["nearest_pair"]["one_shape_contains_points_of_other"])

    def test_both_offsets_and_symmetry(self):
        first = check_clearance(
            self.box, self.box, offset_a_mm=[100, 2, 3], offset_b_mm=[115, 2, 3]
        )
        second = check_clearance(
            self.box, self.box, offset_a_mm=[115, 2, 3], offset_b_mm=[100, 2, 3]
        )
        self.assert_close(first, "minimum_distance_mm", 5)
        self.assert_close(second, "minimum_distance_mm", 5)
        self.assertAlmostEqual(first["a"]["bounds_mm"][0], 100, places=5)
        self.assertAlmostEqual(first["b"]["bounds_mm"][0], 115, places=5)

    def test_multiple_solids_prune_using_bounds(self):
        result = check_clearance(self.multiple, self.far)
        self.assert_close(result, "minimum_distance_mm", 5)
        self.assertEqual(result["a"]["component_counts"]["solid"], 2)
        screening = result["screening"]
        self.assertEqual(screening["body_pair_count"], 2)
        self.assertEqual(screening["distance_evaluated"], 1)
        self.assertEqual(screening["distance_skipped_by_bounds"], 1)
        self.assertEqual(screening["volume_skipped_by_bounds"], 2)

    def test_internal_overlaps_are_not_double_counted(self):
        result = check_clearance(self.overlapping, self.box, offset_b_mm=[7, 0, 0])
        self.assertEqual(result["classification"], "interference")
        self.assert_close(result, "intersection_volume_mm3", 800)
        summed = sum(item["volume_mm3"] for item in result["solid_pair_intersections"])
        self.assertAlmostEqual(summed, 1100, places=6)
        self.assertEqual(result["intersection_volume_status"], "complete")

    def test_surface_only_has_distance_without_volume_claim(self):
        result = check_clearance(self.face, self.face, offset_b_mm=[0, 0, 5])
        self.assertEqual(result["classification"], "gap")
        self.assert_close(result, "minimum_distance_mm", 5)
        self.assertIsNone(result["intersection_volume_mm3"])
        self.assertEqual(result["intersection_volume_status"], "not_applicable")
        self.assertEqual(result["screening"]["solid_pair_count"], 0)
        self.assertTrue(any("Surface crossings" in x for x in result["limitations"]))

    def test_mixed_surfaces_and_solids_are_kept_once(self):
        result = check_clearance(self.mixed, self.far)
        counts = result["a"]["component_counts"]
        self.assertEqual(counts["solid"], 1)
        self.assertEqual(sum(counts.values()), 2)
        self.assert_close(result, "minimum_distance_mm", 5)
        self.assert_close(result, "intersection_volume_mm3", 0)

    def test_curved_surfaces_are_distance_only(self):
        result = check_clearance(
            self.cylinder_surface, self.cylinder_surface, offset_b_mm=[20, 0, 0]
        )
        self.assertEqual(result["classification"], "gap")
        self.assert_close(result, "minimum_distance_mm", 10)
        self.assertIsNone(result["intersection_volume_mm3"])
        self.assertEqual(result["intersection_volume_status"], "not_applicable")

    def test_file_units_normalized_to_mm(self):
        self.assertIn("SI_UNIT($,.METRE.)", self.unit_metres.read_text())
        result = check_clearance(self.unit_metres, self.far)
        self.assert_close(result, "minimum_distance_mm", 5)
        self.assertAlmostEqual(result["a"]["bounds_mm"][3], 10, places=5)

    def test_public_api_keeps_stdout_clean_and_returns_json(self):
        # Capture the OS pipe, so native diagnostics bypassing Python's stdout
        # would also be detected. The caller imports no OCP modules itself.
        process = subprocess.run(
            [
                sys.executable,
                "-X",
                "utf8",
                "-c",
                (
                    "import json\nimport sys\n"
                    "from step_clearance import check_clearance\n"
                    "print(json.dumps(check_clearance(sys.argv[1], sys.argv[2])))"
                ),
                str(self.box),
                str(self.far),
            ],
            cwd=Path(__file__).resolve().parent,
            capture_output=True,
            check=True,
            timeout=30,
        )
        result = json.loads(process.stdout)
        self.assertEqual(result["classification"], "gap")
        self.assertEqual(process.stderr, b"")

    def test_reject_invalid_arguments(self):
        for offset in ([1, 2], [1, 2, float("nan")], [1, True, 2], "0,0,0"):
            with (
                self.subTest(offset=offset),
                self.assertRaises((TypeError, ValueError)),
            ):
                check_clearance(self.box, self.far, offset_a_mm=offset)
        for tolerance in (0, -0.1, float("inf"), float("nan"), True, "1"):
            with (
                self.subTest(tolerance=tolerance),
                self.assertRaises((TypeError, ValueError)),
            ):
                check_clearance(self.box, self.far, tolerance_mm=tolerance)
        with self.assertRaises(ValueError):
            check_clearance("https://example.com/a.step", self.far)
        with self.assertRaises(FileNotFoundError):
            check_clearance(self.folder / "missing.step", self.far)

    def test_bad_step_returns_controlled_error(self):
        path = self.folder / "invalid.step"
        path.write_text("Not a STEP file", encoding="utf8")
        with self.assertRaisesRegex(RuntimeError, "STEP import failed"):
            check_clearance(path, self.box)


if __name__ == "__main__":
    unittest.main()
