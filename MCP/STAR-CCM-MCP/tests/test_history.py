"""Recorded export inputs remain data, with explicit saved-time selection."""
import tempfile
import unittest
from pathlib import Path

from starccm_mcp.macros import prepare_macro, validate_parameters, tool_contract


class HistoryParametersTests(unittest.TestCase):
    def base(self):
        return {"history_path": "D:/CFD/example.simh", "scenes": [{"name": "Temperature"}],
                "state_names": ["State 1"]}

    def test_exact_state_names_are_required_for_native_scene_export(self):
        values = self.base()
        self.assertEqual(validate_parameters("history_scene", values)["state_names"], ["State 1"])
        for invalid in ({**values, "physical_times_s": [1]},
                        {key: value for key, value in values.items() if key != "state_names"}):
            with self.assertRaises(ValueError):
                validate_parameters("history_scene", invalid)

    def test_saved_time_and_range_inputs_are_finite_and_bounded(self):
        base = self.base()
        for invalid in ({"state_names": []}, {"physical_times_s": [True]},
                        {"physical_times_s": [float("nan")]}, {"physical_times_s": [-1]},
                        {"physical_times_s": [1, 1]}, {"time_tolerance_s": -1},
                        {"time_tolerance_s": 86401}, {"width": 8192, "height": 8192},
                        {"scenes": [{"name": "Temperature", "color_range": [600, 300]}]},
                        {"scenes": [{"name": "Temperature", "field_expression": "run();"}]}):
            values = dict(base)
            if "physical_times_s" in invalid:
                values.pop("state_names")
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_parameters("history_scene", {**values, **invalid})

    def test_export_work_is_bounded(self):
        values = self.base()
        values["scenes"] = [{"name": "Scene " + str(i)} for i in range(10)]
        values["state_names"] = ["State " + str(i) for i in range(21)]
        with self.assertRaises(ValueError):
            validate_parameters("history_scene", values)

    def test_names_stay_in_properties_and_source_is_fixed(self):
        values = self.base()
        values["state_names"] = ['帧 = "sample"']
        values["scenes"] = [{"name": "流体温度", "scalar_displayer": "Scalar 1", "color_range": [300, 600]}]
        with tempfile.TemporaryDirectory() as temporary:
            path = prepare_macro("history_scene", Path(temporary), values)
            source = path.read_text(encoding="utf-8")
            properties = (Path(temporary) / "request.properties").read_text(encoding="ascii")
            self.assertNotIn("流体温度", source)
            self.assertIn("scenes.0.color_range=300,600", properties)
            self.assertIn("state_names.count=1", properties)
            self.assertIn("history_path=", properties)
            self.assertIn("d.setRepresentation(view.getRepresentation())", source)
            self.assertIn("manager.createForFile(historySource.getAbsolutePath(),true,false)", source)
            self.assertIn("history_file_unchanged", source)

    def test_unknown_parameters_and_property_injection_fail(self):
        for invalid in ({**self.base(), "run_solver": True},
                        {**self.base(), "state_names": ["x\noperation=repair_bindings"]},
                        {"history_path": "D:/x.simh\noperation=reports"}):
            operation = "history_scene" if "scenes" in invalid else "history_inspect"
            with self.assertRaises(ValueError):
                validate_parameters(operation, invalid)

    def test_contract_declares_recorded_representation_and_distinguishes_time_reader(self):
        operation = tool_contract()["operations"]["history_scene"]
        self.assertIn("recorded solution representation", operation["definitions"]["display"])
        self.assertIn("recorded_sections", operation["parameters"]["state_names"])
        self.assertIn("selectors are independent", operation["result"])


class RecordedSectionsTests(unittest.TestCase):
    def base(self):
        return {"times_s": [172800, 2505600], "sections": ["Plane 1", "Plane 2"]}

    def test_defaults_and_work_limits(self):
        values = validate_parameters("recorded_sections", self.base())
        self.assertEqual(values["region"], "Starccm")
        for invalid in ({"times_s": []}, {"times_s": list(range(17))},
                        {"sections": []}, {"sections": [str(i) for i in range(9)]},
                        {"times_s": [True]}, {"times_s": [float("nan")]},
                        {"times_s": [-1]}, {"times_s": [1, 1]},
                        {"sections": ["Plane 1", "Plane 1"]},
                        {"region": "Starccm\noutput_dir=../outside"},
                        {"output_dir": "D:/outside"}, {"field": "user expression"}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_parameters("recorded_sections", {**self.base(), **invalid})

    def test_schema_rejects_boolean_time_and_extra_fields(self):
        from starccm_mcp.server import RecordedSectionsExport
        with self.assertRaises(ValueError):
            RecordedSectionsExport(history_path="D:/example.simh", times_s=[True], sections=["Plane"])
        with self.assertRaises(ValueError):
            RecordedSectionsExport(history_path="D:/example.simh", times_s=[1], sections=["Plane"], python="run()")

    def test_completion_requires_saved_state_metadata_and_exact_image_pairs(self):
        from starccm_mcp.jobs import _check_sections_metadata
        request = {"times_s": [172800], "sections": ["Plane 1"], "region": "Starccm"}
        frame = {"requested_time_s": 172800, "time_s": 173283.2, "state": "State 42",
                 "temperature_K": [300, 360], "velocity_m_s": [0, 14], "files": ["T1.png", "V1.png"]}
        metadata = {"frames": [frame], "sections": request["sections"], "region": request["region"]}
        self.assertEqual(_check_sections_metadata(metadata, request), ["T1.png", "V1.png"])
        for invalid in ({"frames": []}, {"sections": ["Different"]},
                        {"frames": [{**frame, "time_s": float("nan")}]},
                        {"frames": [{**frame, "files": ["../T1.png", "V1.png"]}]},
                        {"frames": [{**frame, "temperature_K": [360, 300]}]}):
            with self.subTest(invalid=invalid), self.assertRaises(RuntimeError):
                _check_sections_metadata({**metadata, **invalid}, request)


if __name__ == "__main__":
    unittest.main()
