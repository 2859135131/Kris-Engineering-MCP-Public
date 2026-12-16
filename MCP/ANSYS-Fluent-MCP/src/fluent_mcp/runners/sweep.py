"""Parametric sweep orchestrator reusing an existing mesh across multiple operating points."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any, Dict, List

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

from fluent_mcp.case_store import CaseStore, atomic_write_json, sanitize_case_id
from fluent_mcp.config import resolve_material
from fluent_mcp.job_manager import JobManager
from fluent_mcp.runners.postprocess import postprocess_case
from fluent_mcp.runners.solver import run_solve_step_blocking
from fluent_mcp.schemas import SolverConfig, SweepConfig


def run_sweep_blocking(
    store: CaseStore,
    jm: JobManager,
    job_id: str,
    case_id: str,
    sweep_cfg: SweepConfig,
) -> Dict[str, Any]:
    """Run each SweepPoint sequentially under an already-locked JobManager job."""
    manifest = store.load_manifest(case_id)
    cdir = store.case_dir(case_id)
    mesh_file = sweep_cfg.mesh_file or manifest.mesh_file
    if not mesh_file:
        raise ValueError(f"Case '{case_id}' has no mesh_file for parametric sweep.")

    sweep_slug = sanitize_case_id(sweep_cfg.sweep_name)
    sweep_root = cdir / "sweeps" / sweep_slug
    sweep_root.mkdir(parents=True, exist_ok=True)

    rows: List[Dict[str, Any]] = []
    completed_labels: List[str] = []

    for idx, pt in enumerate(sweep_cfg.points, start=1):
        if jm.is_cancelled(job_id):
            raise InterruptedError("Sweep cancelled.")

        pt_slug = sanitize_case_id(pt.label)
        pt_dir = sweep_root / pt_slug
        pt_solver = pt_dir / "solver"
        pt_post = pt_dir / "post"
        pt_logs = pt_dir / "logs"
        pt_solver.mkdir(parents=True, exist_ok=True)
        pt_post.mkdir(parents=True, exist_ok=True)
        pt_logs.mkdir(parents=True, exist_ok=True)

        jm.update_record(
            job_id,
            current_substage=f"point {idx}/{len(sweep_cfg.points)}: {pt.label}",
            workdir=str(pt_solver),
            log_file=str(pt_logs / "solve_py.log"),
        )

        # Clone base SolverConfig and apply point overrides
        sc = SolverConfig.model_validate(sweep_cfg.base_solver_config.model_dump(mode="json"))
        sc.mesh_file = mesh_file
        if pt.velocity_ms is not None:
            sc.inlet.velocity_ms = pt.velocity_ms
        if pt.aoa_deg is not None:
            sc.inlet.aoa_deg = pt.aoa_deg
        if pt.sideslip_deg is not None:
            sc.inlet.sideslip_deg = pt.sideslip_deg
        if pt.mass_flow_kgs is not None:
            sc.inlet.mass_flow_kgs = pt.mass_flow_kgs
        if pt.inlet_temperature_k is not None:
            sc.inlet.temperature_k = pt.inlet_temperature_k
        if pt.fluid_preset is not None:
            sc.fluid_preset = pt.fluid_preset
            sc.fluid_material = None
        if pt.iterations is not None:
            sc.iterations = pt.iterations
        if pt.heat_flux_overrides:
            for tw in sc.thermal_walls:
                if tw.zone_name in pt.heat_flux_overrides:
                    tw.heat_flux_w_m2 = pt.heat_flux_overrides[tw.zone_name]

        run_solve_step_blocking(
            store,
            jm,
            job_id,
            case_id,
            config=sc,
            workdir_override=pt_solver,
            log_path_override=pt_logs / "solve_py.log",
            script_suffix=f"_sweep_{sweep_slug}_{pt_slug}",
        )

        fmat = resolve_material(sc.fluid_preset, sc.fluid_material, kind="fluid")
        summary = postprocess_case(
            store,
            case_id,
            config=sweep_cfg.postprocess_config,
            solver_dir_override=pt_solver,
            post_dir_override=pt_post,
            logs_dir_override=pt_logs,
            solver_params_override={
                "density": fmat.density,
                "viscosity": fmat.viscosity,
                "velocity_ms": sc.inlet.velocity_ms,
                "operating_pressure_pa": sc.operating_pressure_pa or fmat.operating_pressure or 101325.0,
                "aoa_deg": sc.inlet.aoa_deg,
                "half_model": sc.half_model,
            },
            update_manifest=False,
        )

        aero = summary.get("aerodynamics", {})
        yp = summary.get("yplus", {})
        row = {
            "label": pt.label,
            "velocity_ms": sc.inlet.velocity_ms,
            "aoa_deg": sc.inlet.aoa_deg,
            "drag_total_n": aero.get("drag_total_n"),
            "lift_total_n": aero.get("lift_total_n"),
            "cd_ref_total": aero.get("cd_ref_total"),
            "cd_actual_vol": aero.get("cd_actual_vol"),
            "aero_power_w": aero.get("aero_power_w"),
            "yplus_avg": yp.get("area_weighted_avg"),
            "diagnostics_status": summary.get("diagnostics", {}).get("overall_status"),
            "pressure_drop_pa": summary.get("internal_pressure_drop_pa"),
        }
        rows.append(row)
        completed_labels.append(pt.label)
        jm.update_record(job_id, completed_substages=list(completed_labels))

    # Write CSV & JSON aggregate
    csv_path = sweep_root / "sweep_summary.csv"
    if rows:
        fieldnames = list(rows[0].keys())
        with csv_path.open("w", newline="", encoding="utf-8") as cf:
            writer = csv.DictWriter(cf, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)

    plot_path = _plot_sweep_comparison(sweep_root, sweep_cfg.sweep_name, rows)
    aggregate = {
        "case_id": case_id,
        "sweep_name": sweep_cfg.sweep_name,
        "mesh_file": mesh_file,
        "points_count": len(rows),
        "rows": rows,
        "csv_path": str(csv_path),
        "comparison_plot": str(plot_path) if plot_path else None,
    }
    atomic_write_json(sweep_root / "sweep_summary.json", aggregate)
    return aggregate


def _plot_sweep_comparison(sweep_root: Path, sweep_name: str, rows: List[Dict[str, Any]]) -> Path | None:
    if not rows:
        return None
    aero_rows = [r for r in rows if r.get("drag_total_n") is not None]
    if not aero_rows:
        return None

    labels = [r["label"] for r in aero_rows]
    x = list(range(len(labels)))
    drags = [float(r["drag_total_n"]) for r in aero_rows]
    powers = [float(r.get("aero_power_w") or 0.0) for r in aero_rows]
    cds = [float(r.get("cd_ref_total") or 0.0) for r in aero_rows]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10.5, 4.2), layout="constrained")
    ax1.plot(x, drags, marker="o", color="#145e67", lw=2.0, label="Total Drag F_D (N)")
    ax1.set_xticks(x)
    ax1.set_xticklabels(labels, rotation=15)
    ax1.set_ylabel("Drag Force (N)")
    ax1.set_title(f"Sweep '{sweep_name}': Drag Force")
    ax1.grid(alpha=0.3, linestyle=":")
    ax1.legend(frameon=False)

    ax2.plot(x, powers, marker="s", color="#c2592e", lw=2.0, label="Aero Power (W)")
    ax2_r = ax2.twinx()
    ax2_r.plot(x, cds, marker="^", color="#4a5e91", lw=1.6, ls="--", label="C_D,ref")
    ax2.set_xticks(x)
    ax2.set_xticklabels(labels, rotation=15)
    ax2.set_ylabel("Aero Power (W)", color="#c2592e")
    ax2_r.set_ylabel("C_D,ref", color="#4a5e91")
    ax2.set_title(f"Sweep '{sweep_name}': Power & C_D")
    ax2.grid(alpha=0.3, linestyle=":")

    out_png = sweep_root / "fig_sweep_comparison.png"
    fig.savefig(out_png, dpi=300)
    plt.close(fig)
    return out_png
