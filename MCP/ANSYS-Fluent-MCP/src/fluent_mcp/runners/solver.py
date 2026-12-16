"""Fluent Solver and Export runners."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from fluent_mcp.case_store import CaseStore, atomic_write_json
from fluent_mcp.config import detect_ansys_installations, resolve_material
from fluent_mcp.job_manager import JobManager
from fluent_mcp.schemas import AsciiExportSpec, ExportConfig, ProblemType, SolverConfig
from fluent_mcp.templates.fluent_export import render_fluent_export_script
from fluent_mcp.templates.fluent_solve import render_fluent_solve_script


def _default_ascii_exports(
    problem_type: ProblemType,
    wall_zones: List[str],
    symmetry_zones: List[str],
    energy_enabled: bool,
) -> List[Dict[str, Any]]:
    exports: List[Dict[str, Any]] = []
    if problem_type == ProblemType.EXTERNAL_AERO:
        if symmetry_zones:
            exports.append(
                AsciiExportSpec(
                    file_name="sym_field.csv",
                    surface_names=symmetry_zones,
                    fields=["velocity-magnitude", "x-velocity", "z-velocity", "pressure-coefficient", "pressure"],
                ).model_dump(mode="json")
            )
        wall_fields = ["pressure-coefficient", "wall-shear", "y-plus"]
        if energy_enabled:
            wall_fields.extend(["temperature", "heat-flux"])
        exports.append(
            AsciiExportSpec(
                file_name="wall_field.csv",
                surface_names=wall_zones,
                fields=wall_fields,
            ).model_dump(mode="json")
        )
    elif problem_type == ProblemType.INTERNAL_FLOW:
        exports.append(
            AsciiExportSpec(
                file_name="wall_field.csv",
                surface_names=wall_zones,
                fields=["pressure", "wall-shear", "y-plus"],
            ).model_dump(mode="json")
        )
    elif problem_type == ProblemType.HEAT_TRANSFER_CHT:
        exports.append(
            AsciiExportSpec(
                file_name="wall_field.csv",
                surface_names=wall_zones,
                fields=["temperature", "heat-flux", "wall-shear", "y-plus"],
            ).model_dump(mode="json")
        )
    return exports


def _infer_reference_values(cdir: Path, cfg: SolverConfig, fmat_dict: Dict[str, Any]) -> Dict[str, Any]:
    rv = cfg.reference_values.model_dump(mode="json")
    geom_json = cdir / "geometry" / "geom_info.json"
    geom = None
    if geom_json.exists():
        try:
            geom = json.loads(geom_json.read_text(encoding="utf-8"))
        except Exception:
            geom = None

    if rv.get("area_m2") is None:
        if geom and geom.get("void_full_volume_m3"):
            v_full = float(geom["void_full_volume_m3"])
            a_full = v_full ** (2.0 / 3.0)
            rv["area_m2"] = round(0.5 * a_full if cfg.half_model else a_full, 4)
        else:
            a_nom = cfg.reference_values.nominal_volume_m3 ** (2.0 / 3.0)
            rv["area_m2"] = round(0.5 * a_nom if cfg.half_model else a_nom, 4)

    if rv.get("length_m") is None:
        if geom and geom.get("bbox", {}).get("Lx"):
            rv["length_m"] = round(float(geom["bbox"]["Lx"]), 4)
        else:
            rv["length_m"] = 28.4

    if rv.get("density_kg_m3") is None:
        rv["density_kg_m3"] = fmat_dict["density"]
    if rv.get("velocity_ms") is None:
        rv["velocity_ms"] = cfg.inlet.velocity_ms
    if rv.get("viscosity_pa_s") is None:
        rv["viscosity_pa_s"] = fmat_dict["viscosity"]
    return rv


def prepare_solve_job(
    store: CaseStore,
    case_id: str,
    config: Optional[SolverConfig] = None,
    workdir_override: Optional[Path] = None,
    log_path_override: Optional[Path] = None,
    script_suffix: str = "",
) -> Dict[str, Any]:
    """Render Fluent Solver script and params.json without executing."""
    manifest = store.load_manifest(case_id)
    cdir = store.case_dir(case_id)
    cfg = config or manifest.solver_config or SolverConfig(problem_type=manifest.problem_type)

    mesh_file = cfg.mesh_file or manifest.mesh_file
    if not mesh_file:
        raise ValueError(f"Case '{case_id}' has no mesh_file. Run generate_mesh or attach a .msh.h5 first.")

    fmat = resolve_material(cfg.fluid_preset, cfg.fluid_material, kind="fluid")
    fmat_dict = fmat.model_dump(mode="json")
    smat_dict = None
    if cfg.solid_material or cfg.solid_preset or cfg.solid_zone_names:
        smat = resolve_material(cfg.solid_preset, cfg.solid_material, kind="solid")
        smat_dict = smat.model_dump(mode="json")

    op_pressure = cfg.operating_pressure_pa
    if op_pressure is None:
        op_pressure = fmat.operating_pressure if fmat.operating_pressure is not None else 101325.0

    energy_on = cfg.energy_enabled or (cfg.problem_type == ProblemType.HEAT_TRANSFER_CHT)
    workdir = workdir_override or (cdir / "solver")
    workdir.mkdir(parents=True, exist_ok=True)
    log_path = log_path_override or (cdir / "logs" / f"solve{script_suffix}_py.log")
    params_path = cdir / "scripts" / f"02_solve{script_suffix}_params.json"
    script_path = cdir / "scripts" / f"02_solve{script_suffix}.py"
    cas_output = workdir / f"{cfg.case_data_prefix}.cas.h5"

    sym_zones = ["symmetry"] if cfg.half_model else []
    ascii_exports = _default_ascii_exports(cfg.problem_type, cfg.wall_zones, sym_zones, energy_on)
    ref_vals = _infer_reference_values(cdir, cfg, fmat_dict)

    params = {
        "problem_type": cfg.problem_type.value,
        "mesh_file": str(Path(mesh_file).resolve()),
        "half_model": cfg.half_model,
        "wall_zones": cfg.wall_zones,
        "farfield_zones": cfg.farfield_zones,
        "fluid_material": fmat_dict,
        "solid_material": smat_dict,
        "solid_zone_names": cfg.solid_zone_names,
        "operating_pressure_pa": op_pressure,
        "energy_enabled": energy_on,
        "turbulence_model": cfg.turbulence_model,
        "curvature_correction": cfg.curvature_correction,
        "gravity": cfg.gravity.model_dump(mode="json"),
        "inlet": cfg.inlet.model_dump(mode="json"),
        "outlet": cfg.outlet.model_dump(mode="json"),
        "thermal_walls": [tw.model_dump(mode="json") for tw in cfg.thermal_walls],
        "heat_sources": [hs.model_dump(mode="json") for hs in cfg.heat_sources],
        "reference_values": ref_vals,
        "pv_coupling": cfg.pv_coupling,
        "pseudo_time_method": cfg.pseudo_time_method,
        "residual_criteria": cfg.residual_criteria,
        "iterations": cfg.iterations,
        "drag_direction": cfg.drag_direction,
        "lift_direction": cfg.lift_direction,
        "case_data_output_path": str(cas_output.resolve()),
        "run_export_after_solve": cfg.run_export_after_solve,
        "export_inline": {
            "drag_report_file": "forces_drag.txt",
            "lift_report_file": "forces_lift.txt",
            "yplus_report_file": "yplus_stats.txt",
            "flux_report_file": "flux_report.txt",
            "thermal_report_file": "thermal_stats.txt",
        },
        "ascii_exports": ascii_exports,
        "log_path": str(log_path.resolve()),
        "workdir": str(workdir.resolve()),
    }
    atomic_write_json(params_path, params)
    script_path.write_text(render_fluent_solve_script(params_path), encoding="utf-8")

    if workdir_override is None:
        manifest.solver_config = cfg
        store.save_manifest(manifest)

    return {
        "script_path": str(script_path),
        "params_path": str(params_path),
        "case_data_output_path": str(cas_output),
        "log_path": str(log_path),
        "workdir": str(workdir),
        "cores": cfg.cores,
        "iterations": cfg.iterations,
    }


def prepare_export_job(
    store: CaseStore,
    case_id: str,
    config: Optional[ExportConfig] = None,
    workdir_override: Optional[Path] = None,
    case_data_override: Optional[str] = None,
    log_path_override: Optional[Path] = None,
    script_suffix: str = "",
) -> Dict[str, Any]:
    """Render Fluent Export script and params.json without executing."""
    manifest = store.load_manifest(case_id)
    cdir = store.case_dir(case_id)
    cfg = config or manifest.export_config or ExportConfig(problem_type=manifest.problem_type)

    cas_file = case_data_override or cfg.case_data_file or manifest.case_data_file
    if not cas_file:
        raise ValueError(f"Case '{case_id}' has no case_data_file (.cas.h5).")

    workdir = workdir_override or (cdir / "solver")
    workdir.mkdir(parents=True, exist_ok=True)
    log_path = log_path_override or (cdir / "logs" / f"export{script_suffix}_py.log")
    params_path = cdir / "scripts" / f"03_export{script_suffix}_params.json"
    script_path = cdir / "scripts" / f"03_export{script_suffix}.py"

    energy_on = (
        manifest.solver_config.energy_enabled
        if manifest.solver_config
        else (cfg.problem_type == ProblemType.HEAT_TRANSFER_CHT)
    )
    ascii_exports = (
        [a.model_dump(mode="json") for a in cfg.ascii_exports]
        if cfg.ascii_exports is not None
        else _default_ascii_exports(cfg.problem_type, cfg.wall_zones, cfg.symmetry_zones, energy_on)
    )

    params = {
        "problem_type": cfg.problem_type.value,
        "case_data_file": str(Path(cas_file).resolve()),
        "wall_zones": cfg.wall_zones,
        "inlet_zones": cfg.inlet_zones,
        "outlet_zones": cfg.outlet_zones,
        "symmetry_zones": cfg.symmetry_zones,
        "drag_direction": cfg.drag_direction,
        "lift_direction": cfg.lift_direction,
        "drag_report_file": cfg.drag_report_file,
        "lift_report_file": cfg.lift_report_file,
        "yplus_report_file": cfg.yplus_report_file,
        "flux_report_file": cfg.flux_report_file,
        "thermal_report_file": cfg.thermal_report_file,
        "ascii_exports": ascii_exports,
        "log_path": str(log_path.resolve()),
        "workdir": str(workdir.resolve()),
    }
    atomic_write_json(params_path, params)
    script_path.write_text(render_fluent_export_script(params_path), encoding="utf-8")

    if workdir_override is None:
        manifest.export_config = cfg
        store.save_manifest(manifest)

    return {
        "script_path": str(script_path),
        "params_path": str(params_path),
        "log_path": str(log_path),
        "workdir": str(workdir),
        "cores": cfg.cores,
    }


def build_solver_command(script_path: str, fluent_exe: str, cores: int) -> list[str]:
    return [fluent_exe, "3ddp", "-g", f"-t{cores}", "-py", "-i", script_path]


def run_solve_step_blocking(
    store: CaseStore,
    jm: JobManager,
    job_id: str,
    case_id: str,
    config: Optional[SolverConfig] = None,
    workdir_override: Optional[Path] = None,
    log_path_override: Optional[Path] = None,
    script_suffix: str = "",
) -> Dict[str, Any]:
    """Execute Fluent Solver inside an already-locked pipeline/sweep job."""
    env = detect_ansys_installations(store.runs_dir)
    if not env.fluent_available or not env.fluent_exe:
        raise RuntimeError("fluent.exe not found on this machine.")

    prep = prepare_solve_job(
        store,
        case_id,
        config,
        workdir_override=workdir_override,
        log_path_override=log_path_override,
        script_suffix=script_suffix,
    )
    cmd = build_solver_command(prep["script_path"], env.fluent_exe, prep["cores"])
    if workdir_override is None:
        store.update_stage(case_id, "solve", "running")
    rc = jm.run_subprocess_tracked(job_id, cmd, Path(prep["workdir"]), Path(prep["log_path"]))
    if rc != 0 or not Path(prep["case_data_output_path"]).exists():
        if workdir_override is None:
            store.update_stage(case_id, "solve", "failed")
        raise RuntimeError(f"Fluent Solver failed (rc={rc}). See {prep['log_path']}")

    if workdir_override is None:
        store.update_stage(case_id, "solve", "done", case_data_file=prep["case_data_output_path"])
    return prep


def launch_solve_job(
    store: CaseStore,
    jm: JobManager,
    case_id: str,
    config: Optional[SolverConfig] = None,
    dry_run: bool = False,
    wait_seconds: float = 0.0,
) -> Dict[str, Any]:
    """Prepare and optionally submit async Fluent Solver job."""
    prep = prepare_solve_job(store, case_id, config)
    env = detect_ansys_installations(store.runs_dir)
    fluent_exe = env.fluent_exe or "fluent.exe"
    cmd = build_solver_command(prep["script_path"], fluent_exe, prep["cores"])
    if dry_run:
        return {"dry_run": True, "command": cmd, **prep}

    if not env.fluent_available:
        raise RuntimeError("fluent.exe not found on this machine.")

    store.update_stage(case_id, "solve", "running")

    def _on_ok() -> Dict[str, Any]:
        if not Path(prep["case_data_output_path"]).exists():
            store.update_stage(case_id, "solve", "failed")
            raise RuntimeError(f"Expected .cas.h5 not written: {prep['case_data_output_path']}")
        store.update_stage(case_id, "solve", "done", case_data_file=prep["case_data_output_path"])
        return prep

    def _on_fail(_err: str) -> None:
        store.update_stage(case_id, "solve", "failed")

    rec = jm.submit_subprocess_job(
        case_id=case_id,
        stage="solve",
        cmd=cmd,
        workdir=Path(prep["workdir"]),
        log_file=Path(prep["log_path"]),
        target_iterations=prep["iterations"],
        on_success=_on_ok,
        on_failure=_on_fail,
        wait_seconds=wait_seconds,
    )
    return rec.model_dump(mode="json")


def launch_export_job(
    store: CaseStore,
    jm: JobManager,
    case_id: str,
    config: Optional[ExportConfig] = None,
    dry_run: bool = False,
    wait_seconds: float = 0.0,
) -> Dict[str, Any]:
    """Prepare and optionally submit async Fluent Export job."""
    prep = prepare_export_job(store, case_id, config)
    env = detect_ansys_installations(store.runs_dir)
    fluent_exe = env.fluent_exe or "fluent.exe"
    cmd = build_solver_command(prep["script_path"], fluent_exe, prep["cores"])
    if dry_run:
        return {"dry_run": True, "command": cmd, **prep}

    if not env.fluent_available:
        raise RuntimeError("fluent.exe not found on this machine.")

    store.update_stage(case_id, "export", "running")

    def _on_ok() -> Dict[str, Any]:
        store.update_stage(case_id, "export", "done")
        return prep

    def _on_fail(_err: str) -> None:
        store.update_stage(case_id, "export", "failed")

    rec = jm.submit_subprocess_job(
        case_id=case_id,
        stage="export",
        cmd=cmd,
        workdir=Path(prep["workdir"]),
        log_file=Path(prep["log_path"]),
        on_success=_on_ok,
        on_failure=_on_fail,
        wait_seconds=wait_seconds,
    )
    return rec.model_dump(mode="json")
