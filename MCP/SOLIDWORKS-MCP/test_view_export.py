"""Synthetic BMP and mocked COM tests. Never connect to a desktop session."""

import math
import struct
import tempfile
import unittest
from contextlib import contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import server
import view_export as views


def bitmap(width, height):
    pixels = b"\xff" * (((width * 3 + 3) // 4) * 4 * height)
    header = struct.pack("<2sIHHI", b"BM", 54 + len(pixels), 0, 0, 54)
    info = struct.pack(
        "<IiiHHIIiiII", 40, width, height, 1, 24, 0, len(pixels), 0, 0, 0, 0
    )
    return header + info + pixels


class ViewExportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="synthetic-view-test-")
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.part = self.folder / "Sample.SLDPRT"
        self.part.write_bytes(b"synthetic placeholder, never opened by CAD")
        self.output = self.folder / "images" / "front.bmp"
        self.guards = {}
        for name in ("_modules", "_apartment", "_connect"):
            guard = patch.object(
                views.sw, name, side_effect=AssertionError("Desktop access forbidden")
            )
            self.guards[name] = guard.start()
            self.addCleanup(guard.stop)

    def tearDown(self):
        for name, guard in self.guards.items():
            with self.subTest(desktop_boundary=name):
                guard.assert_not_called()

    @contextmanager
    def session(self, type_id=1):
        original = (
            [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0, 0, 0, 1, 0, 0, 0],
            0.6,
            [0.12, -0.03, 0.01],
        )
        view = SimpleNamespace(
            Orientation3=SimpleNamespace(ArrayData=original[0].copy()),
            Scale2=original[1],
            Translation3=SimpleNamespace(ArrayData=original[2].copy()),
        )
        utility = SimpleNamespace(
            CreateTransform=Mock(
                side_effect=lambda data: SimpleNamespace(ArrayData=list(data))
            ),
            CreateVector=Mock(
                side_effect=lambda data: SimpleNamespace(ArrayData=list(data))
            ),
            _FlagAsMethod=Mock(),
        )

        def zoom():
            view.Scale2 = 2.5
            view.Translation3 = SimpleNamespace(ArrayData=[-0.1, 0.2, 0.3])

        def save(path, width, height):
            Path(path).write_bytes(bitmap(width, height))
            return True

        doc = SimpleNamespace(
            GetPathName=str(self.part),
            GetTitle=self.part.name,
            GetType=type_id,
            GetSaveFlag=True,
            ActiveView=view,
            ViewZoomtofit2=Mock(side_effect=zoom),
            GraphicsRedraw2=Mock(),
            SaveBMP=Mock(side_effect=save),
            _FlagAsMethod=Mock(),
        )
        app = SimpleNamespace(ActiveDoc=doc, GetMathUtility=utility)
        with (
            patch.object(views.sw, "_apartment", return_value=nullcontext()),
            patch.object(views.sw, "_connect", return_value=(app, False)) as connect,
            patch.object(views, "_array", side_effect=list),
        ):
            yield SimpleNamespace(
                app=app,
                doc=doc,
                view=view,
                utility=utility,
                connect=connect,
                original=original,
            )

    def assert_restored(self, session):
        self.assertEqual(views._snapshot(session.view), session.original)
        self.assertTrue(session.doc.GetSaveFlag)
        self.assertIs(session.app.ActiveDoc, session.doc)

    def test_front_matrix_and_arbitrary_directions_are_right_handed(self):
        direction, matrix = views._orientation()
        self.assertEqual(direction, [0.0, -1.0, 0.0])
        self.assertEqual(matrix, [1, 0, 0, 0, 0, -1, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0])
        for vector in (
            [1, 2, 3],
            [0, 0, 1],
            [0, 0, -1],
            [1e-12, 0, 1],
            [1e308] * 3,
            [1e-320, 0, 0],
        ):
            with self.subTest(vector=vector):
                _, matrix = views._orientation(vector)
                r, u, w = (matrix[i:9:3] for i in range(3))
                for axis in (r, u, w):
                    self.assertAlmostEqual(math.hypot(*axis), 1)
                for a, b in ((r, u), (r, w), (u, w)):
                    self.assertAlmostEqual(
                        sum(x * y for x, y in zip(a, b, strict=True)), 0
                    )
                cross = [
                    r[1] * u[2] - r[2] * u[1],
                    r[2] * u[0] - r[0] * u[2],
                    r[0] * u[1] - r[1] * u[0],
                ]
                self.assertAlmostEqual(
                    sum(x * y for x, y in zip(cross, w, strict=True)), 1
                )
                if math.hypot(w[0], w[1]) >= 1e-8:
                    self.assertGreater(u[2], 0)

    def test_invalid_inputs_precede_desktop_and_directory_creation(self):
        rows = [
            {"direction": [0, 0, 0]},
            {"direction": [True, 0, 0]},
            {"direction": [1, 2]},
            {"direction": [math.nan, 0, 0]},
            {"direction": [math.inf, 0, 0]},
            {"width": True},
            {"width": 1.5},
            {"height": 0},
            {"fit_view": 1},
            {"restore_view": "yes"},
        ]
        for row in rows:
            with self.subTest(row=row), self.assertRaises(ValueError):
                views.export_view(self.part, self.output, **row)
        with self.assertRaises(ValueError):
            views.export_view(self.part, self.output.with_suffix(".png"))
        with self.assertRaises(FileNotFoundError):
            views.export_view(self.folder / "Missing.SLDPRT", self.output)
        with self.assertRaises(ValueError):
            views.export_view(Path(__file__), self.output)
        self.assertFalse(self.output.parent.exists())

    def test_existing_output_is_unchanged(self):
        self.output.parent.mkdir()
        self.output.write_bytes(b"keep unchanged")
        with self.assertRaises(FileExistsError):
            views.export_view(self.part, self.output)
        self.assertEqual(self.output.read_bytes(), b"keep unchanged")

    def test_export_restores_orientation_zoom_translation_without_saving(self):
        before = self.part.read_bytes()
        for type_id in (1, 2):
            with self.subTest(type_id=type_id), self.session(type_id) as s:
                output = self.output.with_stem(f"view-{type_id}")
                result = views.export_view(self.part, output, width=64, height=48)
                s.connect.assert_called_once_with(False)
                self.assertEqual(result["path"], str(output))
                self.assertEqual((result["width"], result["height"]), (64, 48))
                self.assertEqual(result["direction"], [0, -1, 0])
                self.assertEqual(result["document"]["type_id"], type_id)
                self.assertTrue(result["view_restored"])
                self.assertFalse(result["document_saved"])
                self.assertTrue(result["document_modified_after"])
                self.assertEqual(output.read_bytes(), bitmap(64, 48))
                self.assert_restored(s)
                s.doc.ViewZoomtofit2.assert_called_once_with()
                self.assertEqual(s.doc.GraphicsRedraw2.call_count, 2)
        self.assertEqual(self.part.read_bytes(), before)
        self.assertEqual(
            sorted(p.name for p in self.output.parent.iterdir()),
            ["view-1.bmp", "view-2.bmp"],
        )

    def test_requested_view_can_remain_without_fit(self):
        with self.session() as s:
            result = views.export_view(
                self.part,
                self.output,
                direction=[1, 0, 0],
                width=64,
                height=48,
                fit_view=False,
                restore_view=False,
            )
            self.assertFalse(result["view_restored"])
            self.assertEqual(
                s.view.Orientation3.ArrayData, views._orientation([1, 0, 0])[1]
            )
            self.assertEqual(s.view.Scale2, s.original[1])
            self.assertEqual(s.view.Translation3.ArrayData, s.original[2])
            s.doc.ViewZoomtofit2.assert_not_called()
            s.utility.CreateVector.assert_not_called()

    def test_active_path_and_document_type_are_checked_before_view_changes(self):
        other = self.folder / "Other.SLDASM"
        other.write_bytes(b"synthetic")
        for active, type_id, code in (
            (None, 1, "NO_ACTIVE_DOCUMENT"),
            (str(other), 1, "ACTIVE_DOCUMENT_MISMATCH"),
            (str(self.part), 3, "UNEXPECTED_DOCUMENT_TYPE"),
        ):
            with self.subTest(code=code), self.session(type_id) as s:
                if active is None:
                    s.app.ActiveDoc = None
                else:
                    s.doc.GetPathName = active
                with self.assertRaises(views.sw.BridgeError) as failure:
                    views.export_view(self.part, self.output, width=64, height=48)
                self.assertEqual(failure.exception.code, code)
                s.utility.CreateTransform.assert_not_called()
                s.doc.SaveBMP.assert_not_called()
                self.assertFalse(self.output.parent.exists())

    def test_export_failure_restores_original_view(self):
        for outcome in (False, RuntimeError("Synthetic BMP failure")):
            with self.subTest(outcome=outcome), self.session() as s:
                if outcome is False:
                    s.doc.SaveBMP.side_effect = None
                    s.doc.SaveBMP.return_value = False
                else:
                    s.doc.SaveBMP.side_effect = outcome
                with self.assertRaises(RuntimeError):
                    views.export_view(self.part, self.output, width=64, height=48)
                self.assert_restored(s)
                self.assertFalse(self.output.exists())
                self.assertEqual(list(self.output.parent.iterdir()), [])

    def test_invalid_or_wrong_size_bitmap_is_refused_and_view_restored(self):
        for data, code in (
            (b"invalid BMP", "INVALID_BITMAP"),
            (bitmap(32, 48), "BITMAP_SIZE_MISMATCH"),
        ):
            with self.subTest(code=code), self.session() as s:

                def save(path, width, height, data=data):
                    Path(path).write_bytes(data)
                    return True

                s.doc.SaveBMP.side_effect = save
                with self.assertRaises(views.sw.BridgeError) as failure:
                    views.export_view(self.part, self.output, width=64, height=48)
                self.assertEqual(failure.exception.code, code)
                self.assert_restored(s)
                self.assertFalse(self.output.exists())

    def test_output_created_during_capture_is_never_overwritten(self):
        with self.session() as s:

            def save(path, width, height):
                Path(path).write_bytes(bitmap(width, height))
                self.output.write_bytes(b"created by another caller")
                return True

            s.doc.SaveBMP.side_effect = save
            with self.assertRaises(FileExistsError):
                views.export_view(self.part, self.output, width=64, height=48)
            self.assertEqual(self.output.read_bytes(), b"created by another caller")
            self.assert_restored(s)

    def test_document_switch_during_capture_aborts_before_savebmp(self):
        with self.session() as s:
            other = SimpleNamespace(GetPathName=str(self.folder / "Other.SLDASM"))
            s.doc.GraphicsRedraw2.side_effect = lambda: setattr(
                s.app, "ActiveDoc", other
            )
            with self.assertRaises(views.sw.BridgeError) as failure:
                views.export_view(self.part, self.output, width=64, height=48)
            self.assertEqual(failure.exception.code, "ACTIVE_DOCUMENT_MISMATCH")
            s.doc.SaveBMP.assert_not_called()
            self.assertEqual(views._snapshot(s.view), s.original)
            self.assertFalse(self.output.exists())

    def test_restore_failure_reports_error_and_attempts_remaining_properties(self):
        with self.session() as s:
            new_transform = SimpleNamespace(ArrayData=views._orientation()[1])
            s.utility.CreateTransform.side_effect = [
                new_transform,
                RuntimeError("Synthetic restore failure"),
            ]
            with self.assertRaises(views.sw.BridgeError) as failure:
                views.export_view(self.part, self.output, width=64, height=48)
            self.assertEqual(failure.exception.code, "VIEW_RESTORE_FAILED")
            self.assertEqual(
                failure.exception.details["failures"][0]["property"], "Orientation3"
            )
            self.assertEqual(s.view.Scale2, s.original[1])
            self.assertEqual(s.view.Translation3.ArrayData, s.original[2])
            self.assertFalse(self.output.exists())

    def test_server_dispatch_and_local_path_boundary(self):
        with patch.object(server, "_invoke", return_value={"ok": True}) as invoke:
            self.assertEqual(
                server.solidworks_export_view(str(self.part), str(self.output)),
                {"ok": True},
            )
            invoke.assert_called_once_with(
                "view_export",
                "export_view",
                str(self.part),
                str(self.output),
                direction=None,
                width=1900,
                height=1760,
                fit_view=True,
                restore_view=True,
            )
        with patch.object(server, "_invoke") as invoke:
            with self.assertRaises(server.ToolError):
                server.solidworks_export_view(
                    "https://example.invalid/model.SLDASM", str(self.output)
                )
            invoke.assert_not_called()


if __name__ == "__main__":
    unittest.main()
