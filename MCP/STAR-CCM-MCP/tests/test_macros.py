"""Typed boundary tests: malformed inputs cannot become macro source or paths."""
import tempfile
import unittest
from pathlib import Path

from starccm_mcp.macros import prepare_macro, validate_parameters, tool_contract


class MacroBoundaryTests(unittest.TestCase):
    def test_no_arbitrary_operation_or_parameters(self):
        for operation, values in [("run_java", {}), ("reports", {"java": "evil"}),
                                  ("inspect", {"sim_path": "elsewhere.sim"})]:
            with self.assertRaises(ValueError):
                validate_parameters(operation, values)

    def test_repair_is_dry_run_and_empty_only_by_default(self):
        values = validate_parameters("repair_bindings", {
            "bindings": [{"kind": "report", "target": "Mass Flow 1", "inputs": ["Fluid/inlet"]}]})
        self.assertTrue(values["dry_run"])
        self.assertTrue(values["only_empty"])

    def test_mutation_cannot_set_output_path_or_solver_settings(self):
        for item in [
            {"kind": "report", "target": "x", "inputs": ["Fluid"], "save": "../original.sim"},
            {"kind": "solver", "target": "iterations", "inputs": ["Fluid"]},
        ]:
            with self.assertRaises(ValueError):
                validate_parameters("repair_bindings", {"bindings": [item]})
        with self.assertRaises(ValueError):
            validate_parameters("repair_bindings", {"bindings": [{"kind": "report", "target": "x", "inputs": ["Fluid"]}], "output_sim": "source.sim"})

    def test_conflicting_binding_targets_fail_before_native_execution(self):
        binding = {"kind": "report", "target": "Mass Flow 1", "inputs": ["Fluid/inlet"]}
        with self.assertRaises(ValueError):
            validate_parameters("repair_bindings", {"bindings": [binding, binding]})

    def test_properties_are_data_and_java_source_stays_fixed(self):
        name = '报告 = ": throw new RuntimeException("not code"); //'
        with tempfile.TemporaryDirectory() as directory:
            path = prepare_macro("reports", Path(directory), {"names": [name]})
            java = path.read_text(encoding="utf-8")
            self.assertNotIn(name, java)
            self.assertIn('get("operation")', java)
            properties = (Path(directory)/"request.properties").read_text(encoding="ascii")
            self.assertIn(r"\u62a5\u544a", properties)
            self.assertIn(r"\=", properties)
            self.assertEqual(len(properties.splitlines()), 4)

    def test_newline_cannot_add_a_properties_operation(self):
        with self.assertRaises(ValueError):
            validate_parameters("reports", {"names": ["Mass Flow 1\noperation=repair_bindings"]})

    def test_scene_vectors_are_normalized_and_camera_up_must_be_in_plane(self):
        values = validate_parameters("section_scene", {"regions": ["Fluid"], "normal": [0, 0, 3], "flow_direction": [0, 0, 5], "camera_up": [0, 2, 0]})
        self.assertEqual(values["normal"], [0, 0, 1])
        self.assertEqual(values["flow_direction"], [0, 0, 1])
        self.assertEqual(values["camera_up"], [0, 1, 0])
        with self.assertRaises(ValueError):
            validate_parameters("section_scene", {"regions": ["Fluid"], "normal": [0, 0, 1], "camera_up": [0, 0, 1]})

    def test_invalid_physics_or_images_fail(self):
        for invalid in ({"normal": [0, 0, 0]}, {"flow_direction": [0, 0, 0]},
                        {"origin_m": [0, 0, float("nan")]}, {"primary_range": [5, 0]},
                        {"secondary_range": [0, 0]}, {"width": 8192, "height": 8192},
                        {"camera_width_m": 0}, {"width": 200.5}, {"vector_grid": 10.1},
                        {"vectors": "false"}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_parameters("section_scene", {"regions": ["Fluid"], **invalid})

    def test_contract_distinguishes_primary_crossflow_and_planar_vectors(self):
        contract = tool_contract()["operations"]["section_scene"]["definitions"]
        self.assertIn("dot", contract["primary"])
        self.assertIn("perpendicular", contract["transverse_vectors"])
        self.assertNotEqual(contract["in_plane_vectors"], contract["transverse_vectors"])

    def test_separate_legend_images_are_opt_in_boolean(self):
        base = {"regions": ["Fluid"]}
        self.assertFalse(validate_parameters("section_scene", base)["export_legend_images"])
        self.assertTrue(validate_parameters("section_scene", {**base, "export_legend_images": True})["export_legend_images"])
        with self.assertRaises(ValueError):
            validate_parameters("section_scene", {**base, "export_legend_images": "yes"})

    def test_uniform_thin_arrow_profile_has_bounded_display_parameters(self):
        base = {"regions": ["Fluid"]}
        params = validate_parameters("section_scene", base)
        self.assertEqual(params["vector_sampling"], "uniform")
        self.assertEqual(params["vector_length_fraction"], .008)
        for bad in ({"vector_sampling": "shell"}, {"vector_length_fraction": 0},
                    {"vector_line_width": float("nan")}, {"vector_tip_scale": 5}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_parameters("section_scene", {**base, **bad})

    def test_speed_density_bins_use_common_increasing_rules(self):
        base = {"regions": ["Fluid"], "vector_density": "transverse_speed"}
        params = validate_parameters("section_scene", base)
        self.assertEqual(params["density_edges_m_s"], [0, 5, 15, 30, 60, 200])
        self.assertEqual(params["density_grids"], [24, 36, 54, 80, 110])
        for bad in ({"density_edges_m_s": [0, 10, 5]}, {"density_grids": [20, 10, 50, 80, 110]},
                    {"density_grids": [20]}, {"vector_sampling": "mesh"},
                    {"vector_density": "grid_size"}, {"vector_wall_clearance_m": -1}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_parameters("section_scene", {**base, **bad})
        self.assertEqual(validate_parameters("section_scene", {**base, "vector_wall_clearance_m": .00054})["vector_wall_clearance_m"], .00054)
        self.assertEqual(validate_parameters("section_scene", {
            "regions": ["Fluid"], "vector_wall_clearance_m": .00054})["vector_wall_clearance_m"], .00054)

    def test_uniform_magnitude_vectors_use_one_physical_scale_and_adaptive_clearance(self):
        params = validate_parameters("section_scene", {"regions": ["Fluid"],
            "vector_length_mode": "magnitude", "vector_length_scale_s": 3e-6,
            "vector_wall_clearance_m": 5e-5, "vector_wall_clearance_factor": 1.25,
            "vector_wall_padding_m": 5e-5,
            "vector_constant_tip_size": False, "vector_glyph_style": "head_3d_tail_2d"})
        self.assertEqual(params["vector_density"], "uniform")
        self.assertEqual(params["vector_length_scale_s"], 3e-6)
        self.assertEqual(params["vector_wall_clearance_factor"], 1.25)
        self.assertEqual(params["vector_wall_padding_m"], 5e-5)
        self.assertEqual(params["vector_glyph_style"], "head_3d_tail_2d")
        self.assertFalse(params["vector_constant_tip_size"])
        defaults = validate_parameters("section_scene", {"regions": ["Fluid"]})
        self.assertEqual(defaults["vector_length_mode"], "constant")
        self.assertEqual(defaults["vector_wall_clearance_factor"], 0)
        self.assertEqual(defaults["vector_wall_padding_m"], 0)

    def test_magnitude_display_cannot_change_data_meaning_or_execute_user_code(self):
        base = {"regions": ["Fluid"]}
        for bad in ({"vector_length_mode": "magnitude", "vector_density": "transverse_speed"},
                    {"vector_length_mode": "auto"}, {"vector_length_scale_s": 0},
                    {"vector_length_scale_s": float("inf")}, {"vector_length_scale_s": True},
                    {"vector_wall_clearance_factor": .5}, {"vector_wall_clearance_factor": 11},
                    {"vector_wall_clearance_factor": float("nan")},
                    {"vector_wall_padding_m": -1}, {"vector_wall_padding_m": float("nan")},
                    {"vector_constant_tip_size": "false"},
                    {"vector_glyph_style": "VectorStyle.FILLED_2D; runSolver();"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_parameters("section_scene", {**base, **bad})

    def test_constant_uniform_vectors_can_opt_in_to_scalar_clearance(self):
        values = validate_parameters("section_scene", {
            "regions": ["Fluid"], "camera_width_m": .054,
            "vector_length_mode": "constant", "vector_length_fraction": .3/54,
            "vector_wall_clearance_m": .0001, "vector_wall_clearance_factor": 1.25,
            "vector_wall_padding_m": .00005})
        self.assertEqual(values["vector_density"], "uniform")
        self.assertEqual(values["vector_sampling"], "uniform")
        self.assertEqual(values["vector_length_mode"], "constant")
        self.assertEqual(values["vector_wall_padding_m"], .00005)
        self.assertAlmostEqual(values["camera_width_m"]*values["vector_length_fraction"], .0003)

    def test_constant_scalar_clearance_does_not_enable_legacy_density_or_mesh_modes(self):
        base = {"regions": ["Fluid"], "vector_length_mode": "constant"}
        for mode in ({"vector_density": "transverse_speed"}, {"vector_sampling": "mesh"}):
            with self.subTest(mode=mode):
                legacy = validate_parameters("section_scene", {**base, **mode})
                self.assertEqual(legacy["vector_wall_padding_m"], 0)
                with self.assertRaises(ValueError):
                    validate_parameters("section_scene", {**base, **mode, "vector_wall_padding_m": .00005})

    def test_native_vector_samples_are_opt_in_and_can_be_exported_without_native_glyphs(self):
        base = {"regions": ["Fluid"]}
        defaults = validate_parameters("section_scene", base)
        self.assertFalse(defaults["export_vector_samples"])
        self.assertEqual((defaults["sample_columns"], defaults["sample_rows"]), (85, 43))
        requested = {**base, "vectors": False, "export_vector_samples": True,
                     "sample_columns": 120, "sample_rows": 60}
        with tempfile.TemporaryDirectory() as directory:
            prepare_macro("section_scene", Path(directory), requested)
            properties = (Path(directory)/"request.properties").read_text(encoding="ascii")
            self.assertIn("export_vector_samples=true\n", properties)
            self.assertIn("sample_columns=120\n", properties)
            self.assertIn("sample_rows=60\n", properties)
            self.assertIn("vectors=false\n", properties)

    def test_native_sample_counts_are_bounded_integers_with_a_total_work_limit(self):
        from starccm_mcp.server import SectionScene
        base = {"regions": ["Fluid"], "export_vector_samples": True}
        with self.assertRaises(ValueError):
            SectionScene(regions=["Fluid"], export_vector_samples="true")
        for invalid in ({"export_vector_samples": "true"}, {"sample_columns": True},
                        {"sample_rows": float("nan")}, {"sample_columns": 4},
                        {"sample_rows": 301}, {"sample_columns": 85.5},
                        {"sample_columns": 300, "sample_rows": 201}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_parameters("section_scene", {**base, **invalid})
        edge = validate_parameters("section_scene", {**base, "sample_columns": 300, "sample_rows": 200})
        self.assertEqual(edge["sample_columns"]*edge["sample_rows"], 60_000)

    def test_vector_sampling_cannot_select_arbitrary_fields_or_write_paths(self):
        base = {"regions": ["Fluid"], "export_vector_samples": True}
        for invalid in ({"sample_fields": ["synthetic_velocity"]},
                        {"vector_samples_path": "../source.csv"},
                        {"sample_expression": "runSolver()"}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_parameters("section_scene", {**base, **invalid})


class StreamlineBoundaryTests(unittest.TestCase):
    base = {"fluid_regions":["Fluid"], "display_bounds_m":[-.01,.01,-.01,.01,-.02,.02]}

    def test_streamline_defaults_are_original_3d_and_preserve_distinct_regions(self):
        p = validate_parameters("streamline_scene", self.base)
        self.assertEqual(p["seed_grid"], [14,14])
        self.assertEqual(p["direction"], "both")
        self.assertEqual(p["stream_mode"], "lines")
        self.assertTrue(p["pure_lines"])
        self.assertFalse(p["export_trajectory_samples"])
        self.assertGreater(p["max_propagation_m"], 0)
        definition = tool_contract()["operations"]["streamline_scene"]["definitions"]
        self.assertIn("unprojected original Velocity", definition["trajectory"])
        self.assertIn("outside", definition["display"])

    def test_seed_box_default_preserves_original_display_box_behavior(self):
        implicit = validate_parameters("streamline_scene", self.base)
        explicit = validate_parameters("streamline_scene", {**self.base,"seed_bounds_m":self.base["display_bounds_m"]})
        self.assertEqual(implicit, explicit)
        self.assertEqual(implicit["seed_bounds_m"], self.base["display_bounds_m"])
        self.assertIsNot(implicit["seed_bounds_m"], implicit["display_bounds_m"])

    def test_local_seed_patch_does_not_change_display_camera_or_propagation(self):
        original = validate_parameters("streamline_scene", self.base)
        patch = [-.0074,-.0056,-.0055,-.0037,-.0135,.0135]
        local = validate_parameters("streamline_scene", {**self.base,"seed_bounds_m":patch,"seed_origin_m":[0,0,-.013]})
        self.assertEqual(local["seed_bounds_m"], patch)
        for key in ("display_bounds_m","camera_position_m","camera_center_m","parallel_scale_m","max_propagation_m"):
            self.assertEqual(local[key], original[key])
        # The origin identifies an infinite plane: its XY coordinates need not lie in the patch.
        self.assertEqual(local["seed_origin_m"], [0,0,-.013])

    def test_seed_box_rejects_nonfinite_empty_or_outside_extents(self):
        for bounds in ([0,1], [0,0,-.001,.001,-.001,.001],
                       [float("nan"),.001,-.001,.001,-.001,.001],
                       [-.011,.001,-.001,.001,-.001,.001],
                       [-.001,.001,-.001,.011,-.001,.001],
                       [-.001,.001,-.001,.001,-.001,.021]):
            with self.subTest(bounds=bounds), self.assertRaises(ValueError):
                validate_parameters("streamline_scene", {**self.base,"seed_bounds_m":bounds})

    def test_seed_plane_must_cross_seed_box_even_when_inside_display_box(self):
        for z in (.005,.006,.01):
            with self.subTest(z=z), self.assertRaisesRegex(ValueError, "seed box"):
                validate_parameters("streamline_scene", {**self.base,"seed_bounds_m":[-.001,.001,-.001,.001,.005,.006],"seed_origin_m":[0,0,z]})
        # An oblique plane crossing the patch is valid, including when its origin is outside it.
        valid = validate_parameters("streamline_scene", {**self.base,"seed_bounds_m":[-.001,.001,-.001,.001,.005,.006],"seed_origin_m":[.0055,0,0],"seed_normal":[1,0,1]})
        self.assertEqual(valid["seed_bounds_m"][-2:], [.005,.006])

    def test_seed_plane_must_intersect_box_and_camera_cannot_collapse(self):
        for invalid in ({"display_bounds_m":[0,0,0,1,0,1]}, {"display_bounds_m":[0,1]},
                        {"display_bounds_m":[0,float("inf"),0,1,0,1]},
                        {"seed_normal":[0,0,0]}, {"seed_origin_m":[0,0,.02]},
                        {"seed_origin_m":[0,0,.1]}, {"camera_position_m":[0,0,0]},
                        {"camera_position_m":[0,1,0],"camera_up":[0,1,0]},
                        {"parallel_scale_m":0}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_parameters("streamline_scene", {**self.base,**invalid})

    def test_strict_bounded_work_and_no_executable_parameters(self):
        for invalid in ({"seed_grid":[1,14]}, {"seed_grid":[81,14]}, {"seed_grid":[14.1,14]},
                        {"seed_grid":[True,14]}, {"direction":"sideways"}, {"stream_mode":"macro"},
                        {"color_range":[-1,300]}, {"geometry_opacity":1.1},
                        {"width":8192,"height":8192}, {"width":True}, {"pure_lines":"true"},
                        {"export_trajectory_samples":"false"}, {"max_propagation_m":0},
                        {"field_function":"fakeVelocity"}, {"roi_expression":"runSolver()"},
                        {"output_path":"../original.sim"}, {"maximum_steps":1000000}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_parameters("streamline_scene", {**self.base,**invalid})

    def test_region_aliases_cannot_select_same_region_twice_or_both_sides(self):
        for invalid in ({"fluid_regions":["Fluid","region:Fluid"]},
                        {"solid_regions":["region:Fluid"]}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate_parameters("streamline_scene", {**self.base,**invalid})

    def test_streamline_properties_preserve_region_lists_as_data(self):
        params = {**self.base,"fluid_regions":["region:Fluid A"],"solid_regions":["Fuel"],
                  "stream_mode":"tubes","direction":"backward","export_trajectory_samples":True}
        with tempfile.TemporaryDirectory() as directory:
            macro=prepare_macro("streamline_scene",Path(directory),params)
            properties=(Path(directory)/"request.properties").read_text(encoding="ascii")
            self.assertIn("fluid_regions.count=1\n",properties)
            self.assertIn("solid_regions.0=Fuel\n",properties)
            self.assertIn("seed_grid=14,14\n",properties)
            self.assertIn("stream_mode=tubes\n",properties)
            self.assertIn("export_trajectory_samples=true\n",properties)
            self.assertNotIn("region:Fluid A",macro.read_text(encoding="utf-8"))

    def test_local_seed_bounds_are_serialized_separately_from_display_bounds(self):
        from starccm_mcp.server import StreamlineScene
        patch = [-.0074,-.0056,-.0055,-.0037,-.0135,.0135]
        params = StreamlineScene(**{**self.base,"seed_bounds_m":patch,"seed_origin_m":[0,0,-.013]}).model_dump(mode="json",exclude_none=True)
        with tempfile.TemporaryDirectory() as directory:
            prepare_macro("streamline_scene",Path(directory),params)
            properties=(Path(directory)/"request.properties").read_text(encoding="ascii")
            for name,expected in (("seed_bounds_m",patch),("display_bounds_m",self.base["display_bounds_m"])):
                raw = next(line.split("=",1)[1] for line in properties.splitlines() if line.startswith(name+"="))
                self.assertEqual([float(x) for x in raw.split(",")],expected)

    def test_streamline_mcp_model_does_not_coerce_string_flags_or_grid_counts(self):
        from starccm_mcp.server import StreamlineScene
        for invalid in ({"pure_lines":"false"},{"export_trajectory_samples":1},{"seed_grid":[14.0,14]},
                        {"width":True},{"other_field":"Velocity"},{"seed_bounds_m":[0,1]}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                StreamlineScene(**{**self.base,**invalid})
        parameters=StreamlineScene(**self.base).model_dump(mode="json",exclude_none=True)
        self.assertEqual(validate_parameters("streamline_scene",parameters)["seed_grid"],[14,14])


class ExplicitStreamlineSeedTests(unittest.TestCase):
    base = {"fluid_regions":["Fluid"],"display_bounds_m":[-.01,.01,-.01,.01,-.02,.02]}

    def test_explicit_coordinates_keep_order_and_can_seed_upstream_of_display(self):
        points=[[-.0067,-.0046,-.065],[-.0065,-.0046,-.065],[-.0067,-.0044,-.065]]
        value=validate_parameters("streamline_scene",{**self.base,"seed_points_m":points})
        self.assertEqual(value["seed_points_m"],points)
        self.assertEqual(value["display_bounds_m"],self.base["display_bounds_m"])
        self.assertIsNot(value["seed_points_m"],points)
        self.assertTrue(all(a is not b for a,b in zip(value["seed_points_m"],points)))

    def test_explicit_seed_work_and_coordinate_shape_are_bounded(self):
        for points in ([],[[0,0]],[[0,0,0,0]],[[float("inf"),0,0]],[[float("nan"),0,0]],
                       [[True,0,0]],[["0",0,0]],[[0,0,0],[0,0,0]],
                       [[i*1e-6,0,0] for i in range(4097)],
                       "arbitrary()",["not an XYZ point"]):
            with self.subTest(points=points),self.assertRaises(ValueError):
                validate_parameters("streamline_scene",{**self.base,"seed_points_m":points})
        maximum=[[i*1e-6,0,0] for i in range(4096)]
        self.assertEqual(validate_parameters("streamline_scene",{**self.base,"seed_points_m":maximum})["seed_points_m"],maximum)

    def test_dense_explicit_seed_ids_round_trip_through_strict_model_and_properties(self):
        from starccm_mcp.server import StreamlineScene
        points=[[i*1e-6,-i*1e-7,-.065] for i in range(4096)]
        model=StreamlineScene(**{**self.base,"seed_points_m":points})
        with tempfile.TemporaryDirectory() as directory:
            prepare_macro("streamline_scene",Path(directory),model.model_dump(mode="json",exclude_none=True))
            properties=dict(line.split("=",1) for line in
                (Path(directory)/"request.properties").read_text(encoding="ascii").splitlines() if "=" in line)
            count=int(properties["seed_points_m.count"])
            restored=[[float(v) for v in properties[f"seed_points_m.{i}"].split(",")] for i in range(count)]
            self.assertEqual(restored,points)
        with self.assertRaises(ValueError):
            StreamlineScene(**{**self.base,"seed_points_m":points+[[1.,1.,1.]]})

    def test_exact_point_properties_preserve_ids_and_si_values(self):
        from starccm_mcp.server import StreamlineScene
        points=[[-.0067,-.0046,-.013],[-.0065,-.0044,-.065]]
        params=StreamlineScene(**{**self.base,"seed_points_m":points}).model_dump(mode="json",exclude_none=True)
        with tempfile.TemporaryDirectory() as directory:
            macro=prepare_macro("streamline_scene",Path(directory),params)
            properties=(Path(directory)/"request.properties").read_text(encoding="ascii")
            self.assertIn("seed_points_m.count=2\n",properties)
            for i,expected in enumerate(points):
                raw=next(line.split("=",1)[1] for line in properties.splitlines() if line.startswith(f"seed_points_m.{i}="))
                self.assertEqual([float(x) for x in raw.split(",")],expected)
            # Requested coordinates remain data, never interpolated into executable Java.
            self.assertNotIn("-0.0067",macro.read_text(encoding="utf-8"))

    def test_explicit_mcp_model_forbids_coercions_and_extra_seed_controls(self):
        from starccm_mcp.server import StreamlineScene
        for points in ([["0",0,0]],[[False,0,0]],[]):
            with self.subTest(points=points),self.assertRaises(ValueError):
                StreamlineScene(**{**self.base,"seed_points_m":points})
        for values in ({"seed_point_ids":["runSolver()"]},{"seed_probe_field":"anything"},
                       {"seed_probe_path":"../original.csv"}):
            with self.subTest(values=values),self.assertRaises(ValueError):
                validate_parameters("streamline_scene",{**self.base,"seed_points_m":[[0,0,0]],**values})


class StreamlineDisplayClipTests(unittest.TestCase):
    base={"fluid_regions":["Fluid"],"display_bounds_m":[-.01,.01,-.01,.01,-.02,.02]}
    clip={"normal":[3,4,0],"minimum_m":-.003,"maximum_m":.008}

    def test_optional_clip_normalizes_distance_axis_and_preserves_integration_inputs(self):
        original=validate_parameters("streamline_scene",self.base)
        self.assertNotIn("streamline_display_clip",original)
        clipped=validate_parameters("streamline_scene",{**self.base,"streamline_display_clip":self.clip})
        definition=clipped.pop("streamline_display_clip")
        self.assertEqual(clipped,original)
        self.assertEqual(definition["normal"],[.6,.8,0])
        self.assertEqual(definition["origin_m"],original["camera_center_m"])
        self.assertEqual((definition["minimum_m"],definition["maximum_m"]),(-.003,.008))

    def test_clip_rejects_unusable_geometry_and_arbitrary_native_controls(self):
        for invalid in ({"normal":[0,0,0]}, {"normal":[float("nan"),1,0]},
                        {"origin_m":[0,float("inf"),0]}, {"minimum_m":.009,"maximum_m":.009},
                        {"minimum_m":.01,"maximum_m":0}, {"minimum_m":float("nan")},
                        {"minimum_m":True}, {"maximum_m":"1"},
                        {"minimum_m":.1,"maximum_m":.2},
                        {"minimum_m":-.2,"maximum_m":-.1},
                        {"field_function":"fakeVelocity"}, {"definition":"runSolver()"},
                        {"output_path":"../source.sim"}):
            with self.subTest(invalid=invalid),self.assertRaises(ValueError):
                validate_parameters("streamline_scene",{**self.base,"streamline_display_clip":{**self.clip,**invalid}})
        for incomplete in ({}, {"normal":[1,0,0],"minimum_m":0},
                           {"normal":[1,0,0],"maximum_m":.001}):
            with self.subTest(incomplete=incomplete),self.assertRaises(ValueError):
                validate_parameters("streamline_scene",{**self.base,"streamline_display_clip":incomplete})
        with self.assertRaisesRegex(ValueError,"lines"):
            validate_parameters("streamline_scene",{**self.base,"stream_mode":"tubes","streamline_display_clip":self.clip})

    def test_strict_clip_schema_and_numeric_si_properties(self):
        from starccm_mcp.server import StreamlineScene
        for invalid in ({"normal":[1,0]}, {"minimum_m":"0"},
                        {"definition":"arbitrary()"}, {"origin_m":[0,0,0,0]}):
            with self.subTest(invalid=invalid),self.assertRaises(ValueError):
                StreamlineScene(**{**self.base,"streamline_display_clip":{**self.clip,**invalid}})
        params=StreamlineScene(**{**self.base,"streamline_display_clip":self.clip}).model_dump(mode="json",exclude_none=True)
        with tempfile.TemporaryDirectory() as directory:
            prepare_macro("streamline_scene",Path(directory),params)
            properties=dict(line.split("=",1) for line in
                (Path(directory)/"request.properties").read_text(encoding="ascii").splitlines() if "=" in line)
            self.assertEqual([float(v) for v in properties["streamline_display_clip.normal"].split(",")],[.6,.8,0])
            self.assertEqual([float(v) for v in properties["streamline_display_clip.origin_m"].split(",")],[0,0,0])
            self.assertEqual(float(properties["streamline_display_clip.minimum_m"]),-.003)
            self.assertEqual(float(properties["streamline_display_clip.maximum_m"]),.008)
            self.assertNotIn("streamline_display_clip",properties)


class GeometryContextTests(unittest.TestCase):
    base={"fluid_regions":["Fluid"],"solid_regions":["Solid"],
          "display_bounds_m":[-.01,.01,-.01,.01,-.02,.02]}

    def test_geometry_context_is_opt_in_and_preserves_render_and_integrator_inputs(self):
        original=validate_parameters("streamline_scene",self.base)
        explicit_false=validate_parameters("streamline_scene",{**self.base,"export_geometry_context":False})
        self.assertEqual(original,explicit_false)
        self.assertFalse(original["export_geometry_context"])
        requested=validate_parameters("streamline_scene",{**self.base,"export_geometry_context":True})
        self.assertTrue(requested.pop("export_geometry_context"))
        original.pop("export_geometry_context")
        self.assertEqual(requested,original)

    def test_geometry_context_requires_solid_inputs_and_boolean_only(self):
        from starccm_mcp.server import StreamlineScene
        for value in (1,"true",[],None):
            with self.subTest(value=value),self.assertRaises(ValueError):
                validate_parameters("streamline_scene",{**self.base,"export_geometry_context":value})
            with self.subTest(model_value=value),self.assertRaises(ValueError):
                StreamlineScene(**{**self.base,"export_geometry_context":value})
        with self.assertRaisesRegex(ValueError,"solid_regions"):
            validate_parameters("streamline_scene",{**self.base,"solid_regions":[],"export_geometry_context":True})
        with self.assertRaises(ValueError):
            validate_parameters("streamline_scene",{**self.base,"export_geometry_context":True,
                "geometry_context_path":"../original.sim"})

    def test_geometry_context_flag_round_trips_as_typed_properties(self):
        from starccm_mcp.server import StreamlineScene
        params=StreamlineScene(**{**self.base,"export_geometry_context":True}).model_dump(mode="json",exclude_none=True)
        with tempfile.TemporaryDirectory() as directory:
            prepare_macro("streamline_scene",Path(directory),params)
            properties=(Path(directory)/"request.properties").read_text(encoding="ascii")
            self.assertIn("export_geometry_context=true\n",properties)
            validated=validate_parameters("streamline_scene",params)
            self.assertEqual(validated["geometry_opacity"],.55)
            self.assertEqual(validated["seed_grid"],[14,14])


class WallHeatTransferBoundaryTests(unittest.TestCase):
    base = {"fluid_regions":["Fluid"],"solid_regions":["Fuel"],
            "display_bounds_m":[-.01,.01,-.01,.01,-.0135,.0135]}
    wall = {"bulk_section_z_m":[-.014,0,.014]}

    def test_optional_thermal_work_leaves_original_streamline_request_unchanged(self):
        absent = validate_parameters("streamline_scene", self.base)
        explicit_null = validate_parameters("streamline_scene", {**self.base,"wall_heat_transfer":None})
        self.assertEqual(absent, explicit_null)
        self.assertNotIn("wall_heat_transfer", absent)

    def test_thermal_request_covers_display_and_preserves_signed_h_range(self):
        p=validate_parameters("streamline_scene", {**self.base,"wall_heat_transfer":{**self.wall,"h_range":[-5000,60000]}})
        self.assertEqual(p["wall_heat_transfer"]["h_range"],[-5000,60000])
        self.assertEqual(p["wall_heat_transfer"]["shear_range"],[0,200])
        self.assertEqual(p["wall_heat_transfer"]["bulk_section_z_m"],[-.014,0,.014])

    def test_bulk_reference_cannot_be_undefined_or_extrapolated_in_display_roi(self):
        for z in ([-.014],[-.014,0,.014,0],[-.014,0,0,.014],[-.014,0,.0134],
                  [-.0134,0,.014],[-.014,float("nan"),.014],[-.014,True,.014],
                  [-.014]+[.014]*129,[-.014,0,1e-10,.014]):
            with self.subTest(z=z),self.assertRaises(ValueError):
                validate_parameters("streamline_scene", {**self.base,"wall_heat_transfer":{"bulk_section_z_m":z}})

    def test_only_typed_fixed_thermal_inputs_are_accepted(self):
        for wall in (True,"enabled",{}, {**self.wall,"h_range":[1,1]},
                     {**self.wall,"h_range":[0,float("inf")]},{**self.wall,"shear_range":[-1,200]},
                     {**self.wall,"Tb_expression":"runSolver()"},{**self.wall,"q_sign":1},
                     {**self.wall,"wall_field":"LocalHeatTransferCoefficient"},
                     {**self.wall,"output_path":"../original.sim"}):
            with self.subTest(wall=wall),self.assertRaises(ValueError):
                validate_parameters("streamline_scene", {**self.base,"wall_heat_transfer":wall})
        with self.assertRaises(ValueError):
            validate_parameters("streamline_scene", {**self.base,"solid_regions":[],"wall_heat_transfer":self.wall})

    def test_nested_model_is_strict_and_serializes_numeric_data_without_expressions(self):
        from starccm_mcp.server import StreamlineScene
        for wall in ({**self.wall,"bulk_section_z_m":[-.014,"0",.014]},
                     {**self.wall,"h_range":[False,60000]}, {**self.wall,"definition":"arbitrary()"}):
            with self.subTest(wall=wall),self.assertRaises(ValueError):
                StreamlineScene(**{**self.base,"wall_heat_transfer":wall})
        p=StreamlineScene(**{**self.base,"wall_heat_transfer":{**self.wall,"h_range":[0,60000],"shear_range":[0,1500]}}).model_dump(mode="json",exclude_none=True)
        with tempfile.TemporaryDirectory() as directory:
            prepare_macro("streamline_scene",Path(directory),p)
            lines=(Path(directory)/"request.properties").read_text(encoding="ascii").splitlines()
            for key,expected in (("bulk_section_z_m",[-.014,0,.014]),("h_range",[0,60000]),("shear_range",[0,1500])):
                raw=next(line.split("=",1)[1] for line in lines if line.startswith("wall_heat_transfer."+key+"="))
                self.assertEqual([float(v) for v in raw.split(",")],expected)
            self.assertFalse(any(line.startswith("wall_heat_transfer=") for line in lines))


if __name__ == "__main__":
    unittest.main()
