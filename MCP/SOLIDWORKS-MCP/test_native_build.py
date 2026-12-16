"""Portable validation tests using synthetic files and mocked desktop boundaries."""

import math
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import native_build as native


class NativeBuildTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="native-build-test-")
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.part = self.folder / "part.SLDPRT"
        self.part.write_bytes(b"synthetic placeholder, never opened by CAD")
        self.features = [{"depth_mm": 10, "profiles": [{"circle": [0, 0, 5]}]}]
        self.guards = {}
        for name in ("_modules", "_apartment", "_connect"):
            guard = patch.object(
                native.sw, name, side_effect=AssertionError("Desktop access forbidden")
            )
            self.guards[name] = guard.start()
            self.addCleanup(guard.stop)

    def tearDown(self):
        for name, guard in self.guards.items():
            with self.subTest(desktop_boundary=name):
                guard.assert_not_called()

    def test_number_vector_and_color_validation(self):
        self.assertEqual(native._number(100000), 100000.0)
        self.assertEqual(native._vector((1, -2, 3)), [1.0, -2.0, 3.0])
        self.assertEqual(native._color([0, 0.5, 1]), [0, 0.5, 1])
        for value in (True, None, "1", math.nan, math.inf, -math.inf, 100001):
            with self.subTest(number=value), self.assertRaises(ValueError):
                native._number(value)
        for vector in ([1, 2], [1, 2, True], "123", None):
            with self.subTest(vector=vector), self.assertRaises(ValueError):
                native._vector(vector)
        for color in ([-0.01, 0, 0], [0, 0, 1.01]):
            with self.subTest(color=color), self.assertRaises(ValueError):
                native._color(color)

    def test_names_profiles_and_features(self):
        self.assertEqual(native._name("Part_01-a"), "Part_01-a")
        self.assertEqual(native._profile({"rect": [1, 2, 3, 4]})[0], "rect")
        self.assertEqual(
            native._profile({"polygon": [[0, 0], [2, 0], [1, 1]]})[0], "polygon"
        )
        self.assertEqual(
            native._features(self.features),
            [("Boss_1", 0.0, 10.0, [("circle", (0.0, 0.0, 5.0))], True)],
        )
        for name in ("", "../part", "a/b", "a\\b", "NUL", "com1", "a" * 65):
            with self.subTest(name=name), self.assertRaises(ValueError):
                native._name(name)
        invalid_profiles = [
            {},
            {"circle": [0, 0, 0]},
            {"rect": [0, 0, -1, 2]},
            {"polygon": [[0, 0], [1, 0], [0, 0]]},
            {"circle": [0, 0, 1], "rect": [0, 0, 1, 1]},
        ]
        for profile in invalid_profiles:
            with self.subTest(profile=profile), self.assertRaises(ValueError):
                native._profile(profile)
        for changes in ({"depth_mm": 0}, {"merge": 1}, {"profiles": []}, {"extra": 1}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                native._features([{**self.features[0], **changes}])

    def test_placement_rotation_and_millimeter_translation(self):
        for angle, expected in (
            (0, [1, 0, 0, 0, 1, 0, 0, 0, 1]),
            (90, [0, 1, 0, -1, 0, 0, 0, 0, 1]),
            (-90, [0, -1, 0, 1, 0, 0, 0, 0, 1]),
            (180, [-1, 0, 0, 0, -1, 0, 0, 0, 1]),
        ):
            with self.subTest(angle=angle):
                path, matrix, color = native._placement(
                    {
                        "path": str(self.part),
                        "angle_deg": angle,
                        "offset_mm": [1250, -250, 40],
                        "color": [0, 0.5, 1],
                    }
                )
                self.assertEqual(path, self.part.resolve())
                self.assertEqual(len(matrix), 16)
                for actual, wanted in zip(matrix[:9], expected, strict=True):
                    self.assertAlmostEqual(actual, wanted)
                self.assertEqual(matrix[9:], [1.25, -0.25, 0.04, 1, 0, 0, 0])
                self.assertEqual(color, [0, 0.5, 1])

    def test_invalid_parts_and_placements(self):
        wrong = self.folder / "wrong.STEP"
        wrong.write_bytes(b"synthetic")
        rows = [
            {"path": str(wrong)},
            {"path": str(self.part), "offset_mm": [0, 0]},
            {"path": str(self.part), "angle_deg": math.nan},
            {"path": str(self.part), "unexpected": True},
        ]
        for row in rows:
            with self.subTest(row=row), self.assertRaises(ValueError):
                native._placement(row)
        with self.assertRaises(FileNotFoundError):
            native._placement({"path": str(self.folder / "missing.SLDPRT")})

    def test_part_validation_precedes_desktop_and_output_creation(self):
        output = self.folder / "output"
        for changes in ({"name": "../bad"}, {"features": []}, {"color": [2, 0, 0]}):
            args = {"output_dir": output, "name": "valid", "features": self.features}
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                native.create_part(**{**args, **changes})
        self.assertFalse(output.exists())

    def test_assembly_filename_conflicts_precede_desktop(self):
        other = self.folder / "other"
        other.mkdir()
        duplicate = other / self.part.name
        duplicate.write_bytes(b"another synthetic part")
        output = self.folder / "output"
        for name, rows in (
            ("assembly", [{"path": str(self.part)}, {"path": str(duplicate)}]),
            ("PART", [{"path": str(self.part)}]),
            ("assembly", []),
        ):
            with self.subTest(name=name, rows=rows), self.assertRaises(ValueError):
                native.create_assembly(output, name, rows)
        self.assertFalse(output.exists())

    def test_open_document_name_conflicts(self):
        for document in (
            SimpleNamespace(GetPathName=str(self.part), GetTitle="another"),
            SimpleNamespace(GetPathName="", GetTitle="PART.SLDPRT"),
        ):
            with (
                self.subTest(document=document),
                patch.object(native.sw, "_documents", return_value=[document]),
            ):
                with self.assertRaisesRegex(ValueError, "already open"):
                    native._ensure_free(object(), ["part"])
                native._ensure_free(object(), ["unrelated"])

    def test_nonempty_output_preflight_precedes_document_creation(self):
        output = self.folder / "output"
        output.mkdir()
        existing = output / "keep.txt"
        existing.write_bytes(b"keep unchanged")
        with (
            patch.object(native.sw, "_apartment", return_value=nullcontext()),
            patch.object(native.sw, "_connect", return_value=(object(), False)),
            patch.object(native.sw, "_documents", return_value=[]),
            patch.object(native, "_new") as new_document,
        ):
            with self.assertRaises(native.sw.BridgeError) as failure:
                native.create_part(output, "new_part", self.features)
            self.assertEqual(failure.exception.code, "OUTPUT_NOT_EMPTY")
            with self.assertRaises(native.sw.BridgeError) as failure:
                native.create_assembly(output, "assembly", [{"path": str(self.part)}])
            self.assertEqual(failure.exception.code, "OUTPUT_NOT_EMPTY")
            new_document.assert_not_called()
        self.assertEqual(existing.read_bytes(), b"keep unchanged")
        self.assertEqual(list(output.iterdir()), [existing])

    def test_existing_step_is_rejected_before_desktop_access(self):
        existing = self.folder / "existing.STEP"
        existing.write_bytes(b"keep unchanged")
        with self.assertRaises(FileExistsError):
            native._step(object(), existing)
        with self.assertRaises(FileExistsError):
            native._save_new(object(), self.part)
        self.assertEqual(existing.read_bytes(), b"keep unchanged")


if __name__ == "__main__":
    unittest.main()
