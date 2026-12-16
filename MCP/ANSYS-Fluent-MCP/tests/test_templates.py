"""Dry-run template rendering and syntax validation tests."""

import ast
import json
import re
from pathlib import Path

from fluent_mcp.case_store import CaseStore
from fluent_mcp.job_manager import JobManager
from fluent_mcp.runners.meshing import launch_mesh_job
from fluent_mcp.runners.solver import launch_export_job, launch_solve_job
from fluent_mcp.runners.spaceclaim import launch_domain_job
from fluent_mcp.schemas import (
    DomainConfig,
    MeshConfig,
    ProblemType,
    SolverConfig,
    ThermalWallBC,
    VolumetricHeatSource,
)


def _make_dummy_inputs(tmp_path: Path):
    step = tmp_path / "model.step"
    step.write_text("ISO-10303-21;\nEND-ISO-10303-21;\n", encoding="utf-8")
    mesh = tmp_path / "dummy.msh.h5"
    mesh.write_bytes(b"HDF")
    cas = tmp_path / "dummy.cas.h5"
    cas.write_bytes(b"HDF")
    return step, mesh, cas


def test_external_aero_dry_run_templates(tmp_path: Path):
    step, mesh, cas = _make_dummy_inputs(tmp_path)
    store = CaseStore(tmp_path / "runs")
    jm = JobManager(tmp_path / "runs")

    store.create_case(
        case_id="aero_test",
        problem_type=ProblemType.EXTERNAL_AERO,
        input_step_file=str(step),
        mesh_file=str(mesh),
        case_data_file=str(cas),
    )

    dom_res = launch_domain_job(store, jm, "aero_test", DomainConfig(mode="auto_bbox"), dry_run=True)
    sc_code = Path(dom_res["script_path"]).read_text(encoding="utf-8")
    assert "# Python Script, API Version = V252" in sc_code
    # IronPython 2.7 safety checks: no f-strings or pathlib
    assert "pathlib" not in sc_code
    assert not re.search(r'(?<![A-Za-z0-9_.%])f["\']', sc_code)

    mesh_res = launch_mesh_job(store, jm, "aero_test", MeshConfig(), dry_run=True)
    ast.parse(Path(mesh_res["script_path"]).read_text(encoding="utf-8"))

    solve_res = launch_solve_job(
        store,
        jm,
        "aero_test",
        SolverConfig(problem_type=ProblemType.EXTERNAL_AERO),
        dry_run=True,
    )
    ast.parse(Path(solve_res["script_path"]).read_text(encoding="utf-8"))

    exp_res = launch_export_job(store, jm, "aero_test", dry_run=True)
    exp_code = Path(exp_res["script_path"]).read_text(encoding="utf-8")
    ast.parse(exp_code)
    assert 'option="forces"' in exp_code
    assert "solver.settings.file.export" in exp_code


def test_internal_and_cht_dry_run_templates(tmp_path: Path):
    step, mesh, _ = _make_dummy_inputs(tmp_path)
    store = CaseStore(tmp_path / "runs")
    jm = JobManager(tmp_path / "runs")

    store.create_case(
        case_id="internal_test",
        problem_type=ProblemType.INTERNAL_FLOW,
        input_step_file=str(step),
        mesh_file=str(mesh),
    )
    s_int = SolverConfig(problem_type=ProblemType.INTERNAL_FLOW, fluid_preset="water_20c", half_model=False)
    s_int.inlet.bc_type = "mass-flow-inlet"
    s_int.inlet.mass_flow_kgs = 2.5
    res_int = launch_solve_job(store, jm, "internal_test", s_int, dry_run=True)
    ast.parse(Path(res_int["script_path"]).read_text(encoding="utf-8"))
    p_int = json.loads(Path(res_int["params_path"]).read_text(encoding="utf-8"))
    assert p_int["inlet"]["bc_type"] == "mass-flow-inlet"

    store.create_case(
        case_id="cht_test",
        problem_type=ProblemType.HEAT_TRANSFER_CHT,
        input_step_file=str(step),
        mesh_file=str(mesh),
    )
    s_cht = SolverConfig(
        problem_type=ProblemType.HEAT_TRANSFER_CHT,
        fluid_preset="earth_air_sea_level",
        solid_preset="aluminum_6061",
        solid_zone_names=["heatsink_solid"],
        thermal_walls=[ThermalWallBC(zone_name="wall_heated", thermal_type="heat-flux", heat_flux_w_m2=5000.0)],
        heat_sources=[VolumetricHeatSource(zone_name="heatsink_solid", power_density_w_m3=1e5)],
        half_model=False,
    )
    res_cht = launch_solve_job(store, jm, "cht_test", s_cht, dry_run=True)
    ast.parse(Path(res_cht["script_path"]).read_text(encoding="utf-8"))
    p_cht = json.loads(Path(res_cht["params_path"]).read_text(encoding="utf-8"))
    assert p_cht["energy_enabled"] is True
    assert p_cht["solid_material"]["name"] == "aluminum-6061"
