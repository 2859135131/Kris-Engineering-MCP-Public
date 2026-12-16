"""End-to-end postprocess & diagnostics test using self-contained synthetic fixtures."""

import json
from pathlib import Path
import numpy as np
import pytest

from fluent_mcp.case_store import CaseStore
from fluent_mcp.runners.postprocess import postprocess_case
from fluent_mcp.schemas import PostProcessConfig, ProblemType


def _write_synthetic_case_outputs(cdir: Path) -> None:
    (cdir / "geometry" / "geom_info.json").write_text(
        json.dumps(
            {
                "body_count": 1,
                "face_count": 5,
                "raw_step_volume_m3": 100.0,
                "void_full_volume_m3": 100.0,
                "surface_area_m2": 120.0,
                "bbox": {"xmin": -5.0, "xmax": 5.0, "ymin": -1.5, "ymax": 1.5, "zmin": -1.5, "zmax": 1.5, "Lx": 10.0, "Ly": 3.0, "Lz": 3.0},
            }
        ),
        encoding="utf-8",
    )
    (cdir / "logs" / "mesh_py.log").write_text(
        "Final FaceZones: ['wall_body', 'outlet', 'inlet', 'farfield', 'symmetry']\n"
        "Final CellZones: ['fluid_domain']\n"
        "Minimum Orthogonal Quality = 0.25\n"
        "MESH_DONE_OK\n",
        encoding="utf-8",
    )
    (cdir / "logs" / "solve.trn").write_text(
        "  iter  continuity  x-velocity  y-velocity  z-velocity           k       omega     time/iter\n"
        "   250  1.0000e-05  1.0000e-07  1.0000e-07  1.0000e-07  1.0000e-06  1.0000e-06  0:00:00    0\n"
        "  Done.      125000 cells,     1 zone  ...\n",
        encoding="utf-8",
    )

    solver_dir = cdir / "solver"
    (solver_dir / "forces_drag.txt").write_text(
        "Forces - Direction Vector (1 0 0)\n"
        "Zone                      Pressure        Viscous         Total           Pressure        Viscous         Total\n"
        "wall_body                 10.5            14.5            25.0            0.0105          0.0145          0.0250\n"
        "------------------------- --------------- --------------- --------------- --------------- --------------- ---------------\n"
        "Net                       10.5            14.5            25.0            0.0105          0.0145          0.0250\n",
        encoding="utf-8",
    )
    (solver_dir / "forces_lift.txt").write_text(
        "Forces - Direction Vector (0 0 -1)\n"
        "Zone                      Pressure        Viscous         Total           Pressure        Viscous         Total\n"
        "wall_body                 -0.5            0.0             -0.5            -0.0005         0.0             -0.0005\n"
        "------------------------- --------------- --------------- --------------- --------------- --------------- ---------------\n"
        "Net                       -0.5            0.0             -0.5            -0.0005         0.0             -0.0005\n",
        encoding="utf-8",
    )
    (solver_dir / "yplus_stats.txt").write_text(
        "Area-Weighted Average\nWall Yplus\n-------------------------------- --------------------\nwall_body               45.20\n\n"
        "Minimum of Facet Values\nWall Yplus\n-------------------------------- --------------------\nwall_body               3.10\n\n"
        "Maximum of Facet Values\nWall Yplus\n-------------------------------- --------------------\nwall_body               98.40\n\n"
        "Area [m^2]\n-------------------------------- --------------------\nwall_body               60.0\n",
        encoding="utf-8",
    )

    cd_lines = ['"Iteration" "cd-vol"'] + [f"{i} {0.025:.6f}" for i in range(1, 251)]
    (solver_dir / "cd_history.out").write_text("\n".join(cd_lines) + "\n", encoding="utf-8")
    fd_lines = ['"Iteration" "drag-force"'] + [f"{i} {25.0:.6f}" for i in range(1, 251)]
    (solver_dir / "drag_history.out").write_text("\n".join(fd_lines) + "\n", encoding="utf-8")

    sym_lines = ["x-coordinate,y-coordinate,z-coordinate,velocity-magnitude,x-velocity,z-velocity,pressure-coefficient,pressure"]
    rng = np.random.default_rng(7)
    for x in np.linspace(-10, 20, 20):
        for z in np.linspace(-5, 5, 12):
            if abs(x) < 4.5 and abs(z) < 1.2:
                continue
            vm = 6.0 + 0.2 * rng.standard_normal()
            cp = 1.0 - (vm / 6.0) ** 2
            sym_lines.append(f"{x:.3f},0.0,{z:.3f},{vm:.3f},{vm:.3f},0.0,{cp:.3f},{cp*92.6:.3f}")
    (solver_dir / "sym_field.csv").write_text("\n".join(sym_lines) + "\n", encoding="utf-8")

    wall_lines = ["x-coordinate,y-coordinate,z-coordinate,pressure-coefficient,wall-shear,y-plus"]
    for ang in np.linspace(0, 2 * np.pi, 32, endpoint=False):
        x = 5.0 * np.cos(ang)
        z = 1.5 * np.sin(ang)
        wall_lines.append(f"{x:.3f},0.01,{z:.3f},{np.cos(ang):.3f},0.2,{45.0 + 8.0 * np.cos(ang):.2f}")
    (solver_dir / "wall_field.csv").write_text("\n".join(wall_lines) + "\n", encoding="utf-8")


def test_postprocess_synthetic_case(tmp_path: Path):
    store = CaseStore(tmp_path / "runs")
    store.create_case(case_id="synthetic_aero", problem_type=ProblemType.EXTERNAL_AERO)
    cdir = store.case_dir("synthetic_aero")
    _write_synthetic_case_outputs(cdir)

    summary = postprocess_case(
        store,
        "synthetic_aero",
        config=PostProcessConfig(problem_type=ProblemType.EXTERNAL_AERO, analytic_cd_baseline=0.05),
    )

    assert summary["mesh"]["cell_count"] == 125000
    assert pytest.approx(summary["aerodynamics"]["drag_total_n"], abs=0.02) == 50.0
    assert pytest.approx(summary["aerodynamics"]["cd_ref_total"], abs=1e-5) == 0.0250
    assert pytest.approx(summary["yplus"]["area_weighted_avg"], abs=0.02) == 45.20
    assert summary["diagnostics"]["overall_status"] == "pass"
    assert len(summary["generated_plots"]) == 4
    for plot_file in summary["generated_plots"]:
        assert Path(plot_file).exists()
