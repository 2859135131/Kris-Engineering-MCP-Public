"""Tests for Ansys 2025 R2 report, history, log, and transcript parsers using synthetic fixtures."""

from pathlib import Path
import pytest

from fluent_mcp.parsers import (
    parse_fluent_transcript,
    parse_force_report,
    parse_history_file,
    parse_mesh_log,
    parse_yplus_stats,
)


def test_parse_synthetic_force_reports(tmp_path: Path):
    drag_p = tmp_path / "forces_drag.txt"
    drag_p.write_text(
        '"Force Report"\n\n'
        "Forces\n"
        "Zone                      Pressure                                      Viscous                                       Total                                         Pressure                                      Viscous                                       Total\n"
        "wall_body                 (10.5 0.0 0.0)                                (14.5 0.0 0.0)                                (25.0 0.0 0.0)                                (0.0105 0.0 0.0)                              (0.0145 0.0 0.0)                              (0.0250 0.0 0.0)\n"
        "Net                       (10.5 0.0 0.0)                                (14.5 0.0 0.0)                                (25.0 0.0 0.0)                                (0.0105 0.0 0.0)                              (0.0145 0.0 0.0)                              (0.0250 0.0 0.0)\n\n"
        "Forces - Direction Vector (1 0 0)\n"
        "Zone                      Pressure        Viscous         Total           Pressure        Viscous         Total\n"
        "wall_body                 10.5            14.5            25.0            0.0105          0.0145          0.0250\n"
        "------------------------- --------------- --------------- --------------- --------------- --------------- ---------------\n"
        "Net                       10.5            14.5            25.0            0.0105          0.0145          0.0250\n",
        encoding="utf-8",
    )

    drag = parse_force_report(drag_p)
    assert pytest.approx(drag["pressure_n"], rel=1e-4) == 10.5
    assert pytest.approx(drag["viscous_n"], rel=1e-4) == 14.5
    assert pytest.approx(drag["total_n"], rel=1e-4) == 25.0
    assert pytest.approx(drag["ctot"], abs=1e-5) == 0.0250


def test_parse_synthetic_yplus_stats(tmp_path: Path):
    yp_p = tmp_path / "yplus_stats.txt"
    yp_p.write_text(
        '"Surface Integral Report"\n\n'
        "Area-Weighted Average\n"
        "Wall Yplus\n"
        "-------------------------------- --------------------\n"
        "wall_body               45.20\n\n"
        "Minimum of Facet Values\n"
        "Wall Yplus\n"
        "-------------------------------- --------------------\n"
        "wall_body               3.10\n\n"
        "Maximum of Facet Values\n"
        "Wall Yplus\n"
        "-------------------------------- --------------------\n"
        "wall_body               98.40\n\n"
        "Area [m^2]\n"
        "-------------------------------- --------------------\n"
        "wall_body               120.0\n",
        encoding="utf-8",
    )
    yp = parse_yplus_stats(yp_p)
    assert pytest.approx(yp["area_weighted_avg_yplus"], abs=0.01) == 45.20
    assert pytest.approx(yp["facet_min_yplus"], abs=0.01) == 3.10
    assert pytest.approx(yp["facet_max_yplus"], abs=0.01) == 98.40
    assert pytest.approx(yp["wall_area_m2"], abs=0.05) == 120.0


def test_parse_synthetic_history_files(tmp_path: Path):
    hist_p = tmp_path / "cd_history.out"
    lines = ['"cd-history-file"', '"Iteration" "cd-vol"', '("Iteration" "cd-vol")']
    for i in range(1, 251):
        val = 0.025 + (0.01 if i <= 50 else 0.0001 * ((i % 5) - 2))
        lines.append(f"{i} {val:.6f}")
    hist_p.write_text("\n".join(lines) + "\n", encoding="utf-8")

    cd_h = parse_history_file(hist_p, tail_window=200)
    assert cd_h["count"] == 250
    assert cd_h["last_iter"] == 250
    assert pytest.approx(cd_h["mean_tail"], abs=1e-4) == 0.025


def test_parse_synthetic_mesh_log_and_transcript(tmp_path: Path):
    mlog_p = tmp_path / "mesh_py.log"
    mlog_p.write_text(
        "Objects: ['fluid_domain', 'boi_wake']\n"
        "Final FaceZones: ['wall_body', 'outlet', 'inlet', 'farfield', 'symmetry']\n"
        "Final CellZones: ['fluid_domain']\n"
        "MESH_DONE_OK\n",
        encoding="utf-8",
    )
    mlog = parse_mesh_log(mlog_p)
    assert mlog["done_ok"] is True
    assert "wall_body" in mlog["face_zones"]
    assert mlog["cell_zones"] == ["fluid_domain"]

    trn_p = tmp_path / "solve.trn"
    trn_p.write_text(
        "Cleanup script file is C:\\\\tmp\\\\cleanup-fluent-host-1234.bat\n"
        "  iter  continuity  x-velocity  y-velocity  z-velocity           k       omega     time/iter\n"
        "   250  1.2300e-03  4.5000e-07  1.2000e-07  2.3000e-07  3.4000e-05  1.1000e-06  0:00:00    0\n"
        "  Done.      125000 cells,     1 zone  ...\n",
        encoding="utf-8",
    )
    trn = parse_fluent_transcript(trn_p)
    assert trn["cell_count"] == 125000
    assert trn["latest_iter"] == 250
    assert "continuity" in trn["latest_residuals"]
    assert trn["cleanup_script"] is not None
