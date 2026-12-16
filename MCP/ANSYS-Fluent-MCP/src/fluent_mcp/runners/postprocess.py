"""Generalized CFD post-processing, plotting, and diagnostics runner."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.tri as mtri
from matplotlib import font_manager as fm
from matplotlib.path import Path as MplPath
import numpy as np

from fluent_mcp.case_store import CaseStore, atomic_write_json
from fluent_mcp.config import resolve_material
from fluent_mcp.diagnostics import diagnose_case
from fluent_mcp.parsers import (
    load_fluent_csv,
    parse_fluent_transcript,
    parse_flux_report,
    parse_force_report,
    parse_history_file,
    parse_mesh_log,
    parse_thermal_stats,
    parse_yplus_stats,
)
from fluent_mcp.schemas import PostProcessConfig, ProblemType


def _configure_matplotlib() -> None:
    avail_fonts = {f.name for f in fm.fontManager.ttflist}
    cjk_font = next(
        (f for f in ["Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "Arial Unicode MS"] if f in avail_fonts),
        "DejaVu Sans",
    )
    plt.rcParams.update(
        {
            "font.family": cjk_font,
            "font.size": 10.5,
            "axes.unicode_minus": False,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "figure.facecolor": "white",
        }
    )


def _find_first(base_dirs: List[Path], patterns: List[str]) -> Optional[Path]:
    for d in base_dirs:
        if not d.exists():
            continue
        for pat in patterns:
            matches = sorted(d.glob(pat))
            if matches:
                return matches[0]
    return None


def _build_airship_polygon(wx: np.ndarray, wy: np.ndarray, wz: np.ndarray, z_sign: float) -> Optional[MplPath]:
    sym_mask = np.abs(wy) < 0.05
    if np.sum(sym_mask) < 6:
        return None
    px = wx[sym_mask]
    pz = z_sign * wz[sym_mask]
    cx, cz = float(px.mean()), float(pz.mean())
    ang = np.arctan2(pz - cz, px - cx)
    order = np.argsort(ang)
    poly_pts = np.column_stack([px[order], pz[order]])
    return MplPath(poly_pts)


def _make_masked_tri(
    x_arr: np.ndarray,
    z_arr: np.ndarray,
    xlim: tuple[float, float],
    zlim: tuple[float, float],
    body_path: Optional[MplPath],
) -> tuple[mtri.Triangulation, np.ndarray]:
    in_box = (x_arr >= xlim[0] - 5) & (x_arr <= xlim[1] + 5) & (z_arr >= zlim[0] - 5) & (z_arr <= zlim[1] + 5)
    idx_map = np.where(in_box)[0]
    xv = x_arr[idx_map]
    zv = z_arr[idx_map]
    tri = mtri.Triangulation(xv, zv)
    if body_path is not None:
        tris = tri.triangles
        xc = xv[tris].mean(axis=1)
        zc = zv[tris].mean(axis=1)
        inside = body_path.contains_points(np.column_stack([xc, zc]))
        tri.set_mask(inside)
    return tri, idx_map


def postprocess_case(
    store: CaseStore,
    case_id: str,
    config: Optional[PostProcessConfig] = None,
    solver_dir_override: Optional[Path] = None,
    post_dir_override: Optional[Path] = None,
    logs_dir_override: Optional[Path] = None,
    solver_params_override: Optional[Dict[str, Any]] = None,
    update_manifest: bool = True,
) -> Dict[str, Any]:
    """Parse simulation outputs, generate plots, and run quality diagnostics."""
    manifest = store.load_manifest(case_id)
    cdir = store.case_dir(case_id)
    cfg = config or manifest.postprocess_config or PostProcessConfig(problem_type=manifest.problem_type)

    solver_dir = solver_dir_override or (cdir / "solver")
    post_dir = post_dir_override or (cdir / "post")
    logs_dir = logs_dir_override or (cdir / "logs")
    geom_dir = cdir / "geometry"
    post_dir.mkdir(parents=True, exist_ok=True)

    # Resolve fluid & operating condition parameters
    sc = manifest.solver_config
    if solver_params_override:
        rho = float(solver_params_override.get("density", 5.1453))
        mu = float(solver_params_override.get("viscosity", 6.14e-6))
        v_inf = float(solver_params_override.get("velocity_ms", 6.0))
        p_op = float(solver_params_override.get("operating_pressure_pa", 139700.0))
        aoa_deg = float(solver_params_override.get("aoa_deg", 0.0))
        half_model = bool(solver_params_override.get("half_model", cfg.half_model))
    elif sc is not None:
        fmat = resolve_material(sc.fluid_preset, sc.fluid_material, kind="fluid")
        rho = float(fmat.density)
        mu = float(fmat.viscosity or 1.7894e-5)
        v_inf = float(sc.inlet.velocity_ms)
        p_op = float(sc.operating_pressure_pa or fmat.operating_pressure or 101325.0)
        aoa_deg = float(sc.inlet.aoa_deg)
        half_model = bool(sc.half_model)
    else:
        fmat = resolve_material("titan_n2_1km", None, kind="fluid")
        rho = float(fmat.density)
        mu = float(fmat.viscosity or 6.14e-6)
        v_inf = 6.0
        p_op = float(fmat.operating_pressure or 139700.0)
        aoa_deg = 0.0
        half_model = cfg.half_model

    scale_sym = 2.0 if half_model else 1.0
    q_inf = 0.5 * rho * (v_inf ** 2)

    # 1. Geometry metadata (optional)
    geom_path = _find_first([geom_dir, cdir], ["geom_info.json"])
    geom: Dict[str, Any] = json.loads(geom_path.read_text(encoding="utf-8")) if geom_path else {}
    L_ref = float(geom.get("bbox", {}).get("Lx", sc.reference_values.length_m if sc and sc.reference_values.length_m else 28.4))
    V_actual = float(geom["void_full_volume_m3"]) if geom.get("void_full_volume_m3") else None
    S_actual = float(geom["surface_area_m2"]) if geom.get("surface_area_m2") else None
    Re_L = rho * v_inf * L_ref / mu if mu > 0 else 0.0

    # 2. Mesh & Transcript stats (dynamic, never hardcoded)
    mesh_log_p = _find_first([logs_dir, cdir], ["mesh_py.log"])
    mesh_info = parse_mesh_log(mesh_log_p) if mesh_log_p else {}
    trn_p = _find_first([logs_dir, solver_dir, cdir], ["*.trn"])
    trn_info = parse_fluent_transcript(trn_p) if trn_p else {}
    cell_count = mesh_info.get("cell_count") or trn_info.get("cell_count")
    min_ortho = mesh_info.get("min_orthogonal_quality") or trn_info.get("min_orthogonal_quality")

    # 3. Forces & History files
    drag_rep_p = _find_first([solver_dir, cdir], ["forces_drag.txt", "forces_drag_*.txt"])
    lift_rep_p = _find_first([solver_dir, cdir], ["forces_lift.txt", "forces_lift_*.txt"])
    drag_rep = parse_force_report(drag_rep_p) if drag_rep_p else None
    lift_rep = parse_force_report(lift_rep_p) if lift_rep_p else None

    cd_hist_p = _find_first([solver_dir, cdir], ["cd_history.out"])
    fd_hist_p = _find_first([solver_dir, cdir], ["drag_history.out"])
    fl_hist_p = _find_first([solver_dir, cdir], ["lift_history.out"])
    cd_hist = parse_history_file(cd_hist_p, cfg.tail_window) if cd_hist_p else None
    fd_hist = parse_history_file(fd_hist_p, cfg.tail_window) if fd_hist_p else None
    fl_hist = parse_history_file(fl_hist_p, cfg.tail_window) if fl_hist_p else None

    # 4. Wall y+
    yp_p = _find_first([solver_dir, cdir], ["yplus_stats.txt"])
    yp_stats = parse_yplus_stats(yp_p) if yp_p else None

    # 5. Internal flow / CHT reports
    flux_p = _find_first([solver_dir, cdir], ["flux_report.txt"])
    flux_stats = parse_flux_report(flux_p) if flux_p else None
    thermal_p = _find_first([solver_dir, cdir], ["thermal_stats.txt"])
    thermal_stats = parse_thermal_stats(thermal_p) if thermal_p else None

    # Build structured summary
    summary: Dict[str, Any] = {
        "case_id": case_id,
        "problem_type": cfg.problem_type.value,
        "half_model": half_model,
        "operating_conditions": {
            "velocity_ms": v_inf,
            "aoa_deg": aoa_deg,
            "density_kg_m3": rho,
            "viscosity_pa_s": mu,
            "operating_pressure_pa": p_op,
            "dynamic_pressure_pa": round(q_inf, 4),
            "reynolds_number": Re_L,
            "L_ref_m": L_ref,
        },
        "geometry": {
            "void_full_volume_m3": V_actual,
            "surface_area_m2": S_actual,
            "bbox": geom.get("bbox"),
        },
        "mesh": {
            "cell_count": cell_count,
            "min_orthogonal_quality": min_ortho,
            "face_zones": mesh_info.get("face_zones"),
            "cell_zones": mesh_info.get("cell_zones"),
        },
        "solver": {
            "latest_iter": trn_info.get("latest_iter"),
            "latest_residuals": trn_info.get("latest_residuals"),
        },
    }

    if drag_rep:
        fd_p = scale_sym * drag_rep["pressure_n"]
        fd_v = scale_sym * drag_rep["viscous_n"]
        fd_tot = scale_sym * drag_rep["total_n"]
        aero: Dict[str, Any] = {
            "drag_pressure_n": round(fd_p, 4),
            "drag_viscous_n": round(fd_v, 4),
            "drag_total_n": round(fd_tot, 4),
            "cd_ref_total": drag_rep["ctot"],
            "cd_ref_pressure": drag_rep["cp"],
            "cd_ref_viscous": drag_rep["cv"],
            "aero_power_w": round(fd_tot * v_inf, 3),
            "propulsion_elec_power_est_w": round(fd_tot * v_inf / cfg.propulsion_efficiency, 3),
        }
        if V_actual and q_inf > 0:
            a_actual = V_actual ** (2.0 / 3.0)
            aero["A_ref_actual_m2"] = round(a_actual, 4)
            aero["cd_actual_vol"] = fd_tot / (q_inf * a_actual)
        if fd_hist:
            fd_mean = scale_sym * fd_hist["mean_tail"]
            aero["drag_tail_mean_n"] = round(fd_mean, 4)
            aero["aero_power_tail_mean_w"] = round(fd_mean * v_inf, 3)
            if V_actual and q_inf > 0:
                aero["cd_actual_vol_tail_mean"] = fd_mean / (q_inf * (V_actual ** (2.0 / 3.0)))
        if cd_hist:
            aero["cd_ref_tail_mean"] = cd_hist["mean_tail"]
        if lift_rep:
            aero["lift_total_n"] = round(scale_sym * lift_rep["total_n"], 4)
            aero["cl_ref_total"] = lift_rep["ctot"]
        summary["aerodynamics"] = aero

    if yp_stats:
        summary["yplus"] = {
            "area_weighted_avg": yp_stats.get("area_weighted_avg_yplus"),
            "facet_min": yp_stats.get("facet_min_yplus"),
            "facet_max": yp_stats.get("facet_max_yplus"),
            "wall_area_full_m2": (
                scale_sym * yp_stats["wall_area_m2"] if yp_stats.get("wall_area_m2") is not None else None
            ),
        }

    if flux_stats:
        summary["flux"] = flux_stats
    if thermal_stats:
        summary["thermal"] = thermal_stats

    # Internal flow & CHT tail monitors
    for mname, key in [
        ("pin_history.out", "inlet_total_pressure"),
        ("pout_history.out", "outlet_total_pressure"),
        ("mflow_history.out", "outlet_mass_flow"),
        ("tmax_history.out", "wall_max_temperature"),
        ("tavg_history.out", "wall_avg_temperature"),
    ]:
        mp = _find_first([solver_dir, cdir], [mname])
        if mp:
            mh = parse_history_file(mp, cfg.tail_window)
            summary.setdefault("monitors", {})[key] = {
                "last": mh["last_value"],
                "tail_mean": mh["mean_tail"],
                "drift_pct": mh["drift_pct"],
            }
    if "monitors" in summary and "inlet_total_pressure" in summary["monitors"] and "outlet_total_pressure" in summary["monitors"]:
        summary["internal_pressure_drop_pa"] = (
            summary["monitors"]["inlet_total_pressure"]["tail_mean"]
            - summary["monitors"]["outlet_total_pressure"]["tail_mean"]
        )

    # 6. Load CSV fields (if present) and generate figures
    generated_plots: List[str] = []
    sym_csv = _find_first([solver_dir, post_dir, cdir], ["sym_field.csv"])
    wall_csv = _find_first([solver_dir, post_dir, cdir], ["wall_field.csv"])

    wall_data = load_fluent_csv(wall_csv) if wall_csv else None
    if wall_data and "y-plus" in wall_data and "yplus" in summary:
        wyp = wall_data["y-plus"]
        summary["yplus"]["node_median"] = float(np.median(wyp))
        summary["yplus"]["node_p95"] = float(np.percentile(wyp, 95))

    if cfg.generate_plots:
        _configure_matplotlib()
        z_sign = cfg.z_up_sign if cfg.flip_z_up else 1.0

        # Symmetry plane velocity & pressure contours
        if sym_csv and "x-coordinate" in load_fluent_csv(sym_csv):
            sym = load_fluent_csv(sym_csv)
            sx = sym["x-coordinate"]
            sz = z_sign * sym["z-coordinate"]
            body_path = None
            poly_pts = None
            if wall_data and "x-coordinate" in wall_data and "y-coordinate" in wall_data and "z-coordinate" in wall_data:
                body_path = _build_airship_polygon(
                    wall_data["x-coordinate"], wall_data["y-coordinate"], wall_data["z-coordinate"], z_sign
                )
                if body_path is not None:
                    poly_pts = body_path.vertices

            bx = geom.get("bbox", {})
            lx = float(bx.get("Lx", L_ref))
            lz = float(bx.get("Lz", lx * 0.5))
            x_min_b = float(bx.get("xmin", -0.5 * lx))
            x_max_b = float(bx.get("xmax", 0.5 * lx))
            xlim_v = (x_min_b - 0.3 * lx, x_max_b + 1.2 * lx)
            zlim_v = (-0.85 * max(lz, 6.0), 0.85 * max(lz, 6.0))

            if "velocity-magnitude" in sym:
                tri_v, idx_v = _make_masked_tri(sx, sz, xlim_v, zlim_v, body_path)
                fig, ax = plt.subplots(figsize=(9.5, 4.4), layout="constrained")
                vmax = max(v_inf * 1.25, float(np.percentile(sym["velocity-magnitude"][idx_v], 99)))
                levels_v = np.linspace(0.0, vmax, 37)
                cf = ax.tricontourf(tri_v, sym["velocity-magnitude"][idx_v], levels=levels_v, cmap="RdYlBu_r", extend="both")
                cbar = fig.colorbar(cf, ax=ax, pad=0.02, aspect=26)
                cbar.set_label("Velocity Magnitude |V| (m/s)")
                if poly_pts is not None:
                    ax.fill(poly_pts[:, 0], poly_pts[:, 1], facecolor="#dce3e8", edgecolor="#16222c", linewidth=1.3, zorder=5)
                ax.set_xlim(*xlim_v)
                ax.set_ylim(*zlim_v)
                ax.set_aspect("equal")
                ax.set_xlabel("x (m)")
                ax.set_ylabel("z (m)")
                ax.set_title(f"Symmetry Velocity Contours (v = {v_inf:.2f} m/s, Re_L = {Re_L:.2e})", fontweight="bold")
                p_vel = post_dir / "fig_cfd_velocity_sym.png"
                fig.savefig(p_vel, dpi=300)
                plt.close(fig)
                generated_plots.append(str(p_vel))

            if "pressure-coefficient" in sym:
                xlim_p = (x_min_b - 0.25 * lx, x_max_b + 0.55 * lx)
                zlim_p = (-0.7 * max(lz, 6.0), 0.7 * max(lz, 6.0))
                tri_p, idx_p = _make_masked_tri(sx, sz, xlim_p, zlim_p, body_path)
                fig, ax = plt.subplots(figsize=(9.0, 4.4), layout="constrained")
                levels_p = np.linspace(-0.35, 1.00, 35)
                cfp = ax.tricontourf(tri_p, sym["pressure-coefficient"][idx_p], levels=levels_p, cmap="coolwarm", extend="both")
                cbar_p = fig.colorbar(cfp, ax=ax, pad=0.02, aspect=26)
                cbar_p.set_label("Pressure Coefficient C_p")
                if poly_pts is not None:
                    ax.fill(poly_pts[:, 0], poly_pts[:, 1], facecolor="#dce3e8", edgecolor="#16222c", linewidth=1.3, zorder=5)
                ax.set_xlim(*xlim_p)
                ax.set_ylim(*zlim_p)
                ax.set_aspect("equal")
                ax.set_xlabel("x (m)")
                ax.set_ylabel("z (m)")
                ax.set_title("Symmetry Plane Pressure Coefficient C_p", fontweight="bold")
                p_cp = post_dir / "fig_cfd_pressure_sym.png"
                fig.savefig(p_cp, dpi=300)
                plt.close(fig)
                generated_plots.append(str(p_cp))

        # Wall Cp and y+ plot
        if wall_data and ("y-plus" in wall_data or "pressure-coefficient" in wall_data):
            fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10.5, 4.1), layout="constrained")
            wx = wall_data.get("x-coordinate")
            wy = wall_data.get("y-coordinate")
            wz = z_sign * wall_data["z-coordinate"] if "z-coordinate" in wall_data else None
            wcp = wall_data.get("pressure-coefficient")
            if wx is not None and wy is not None and wz is not None and wcp is not None:
                sym_wall = np.abs(wy) < 0.05
                if np.sum(sym_wall) > 4:
                    sym_up = sym_wall & (wz >= -0.05)
                    sym_lo = sym_wall & (wz < -0.05)
                    if np.any(sym_up):
                        ox = np.argsort(wx[sym_up])
                        ax1.plot(wx[sym_up][ox], wcp[sym_up][ox], color="#145e67", lw=2.0, label="Upper Meridian")
                    if np.any(sym_lo):
                        ox = np.argsort(wx[sym_lo])
                        ax1.plot(wx[sym_lo][ox], wcp[sym_lo][ox], color="#c2592e", lw=1.8, ls="--", label="Lower Meridian")
                    ax1.legend(frameon=False, fontsize=8.5)
            elif wcp is not None and wx is not None:
                ax1.scatter(wx, wcp, s=4, alpha=0.5, color="#145e67")
            ax1.axhline(0.0, color="#90a4ae", lw=0.8, ls=":")
            ax1.set_xlabel("x (m)")
            ax1.set_ylabel("Wall C_p")
            ax1.set_title("(a) Wall Pressure Coefficient Distribution")
            ax1.grid(alpha=0.3, linestyle=":")

            if "y-plus" in wall_data:
                wyp = wall_data["y-plus"]
                ax2.hist(wyp, bins=36, color="#2b7a78", alpha=0.85, edgecolor="white", linewidth=0.5)
                if cfg.target_yplus_regime == "wall_function":
                    ax2.axvspan(30, 150, color="#f4d58d", alpha=0.35, label="Wall-function band (30-150)")
                if yp_stats and yp_stats.get("area_weighted_avg_yplus") is not None:
                    yp_avg = yp_stats["area_weighted_avg_yplus"]
                    ax2.axvline(yp_avg, color="#b23a48", lw=1.8, ls="--", label=f"Area-weighted avg y+ = {yp_avg:.1f}")
                ax2.legend(frameon=False, fontsize=8.5)
            ax2.set_xlabel("Wall y+")
            ax2.set_ylabel("Node Count")
            ax2.set_title("(b) Wall y+ Histogram")
            ax2.grid(alpha=0.3, linestyle=":")

            p_wy = post_dir / "fig_cfd_wall_cp_yplus.png"
            fig.savefig(p_wy, dpi=300)
            plt.close(fig)
            generated_plots.append(str(p_wy))

        # Convergence & breakdown plot
        if cd_hist and drag_rep:
            fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10.5, 4.1), layout="constrained")
            it_cd, vals_cd = cd_hist["iterations"], cd_hist["values"]
            ax1.plot(it_cd, vals_cd, color="#145e67", lw=1.7, label="CFD C_D,V History")
            ax1.axhline(cd_hist["mean_tail"], color="#2e7d32", lw=1.2, ls="-.", label=f"Tail mean = {cd_hist['mean_tail']:.4f}")
            if cfg.analytic_cd_baseline is not None:
                ax1.axhline(cfg.analytic_cd_baseline, color="#c2592e", lw=1.4, ls="--", label=f"Baseline = {cfg.analytic_cd_baseline:.4f}")
            ax1.set_xlabel("Iteration")
            ax1.set_ylabel("Drag Coefficient")
            ax1.set_title("(a) Drag Coefficient Convergence")
            ax1.grid(alpha=0.3, linestyle=":")
            ax1.legend(frameon=False, fontsize=8.0)

            fd_tot = scale_sym * drag_rep["total_n"]
            fd_p = scale_sym * drag_rep["pressure_n"]
            fd_v = scale_sym * drag_rep["viscous_n"]
            cats = ["Total F_D", "Pressure F_D,p", "Viscous F_D,v"]
            vals = [fd_tot, fd_p, fd_v]
            cols = ["#145e67", "#c2592e", "#4a5e91"]
            bars = ax2.bar(cats, vals, color=cols, width=0.52)
            for b, val in zip(bars, vals):
                pct = (val / fd_tot * 100.0) if abs(fd_tot) > 1e-12 else 0.0
                ax2.text(b.get_x() + b.get_width() / 2.0, val + max(abs(fd_tot) * 0.02, 0.5), f"{val:.2f} N\n({pct:.1f}%)", ha="center", va="bottom", fontsize=9)
            ax2.set_ylim(0, max(vals) * 1.25 if max(vals) > 0 else 1.0)
            ax2.set_ylabel("Drag Force (N)")
            ax2.set_title(f"(b) Drag Breakdown (P_aero = {fd_tot * v_inf:.1f} W)")
            ax2.grid(axis="y", alpha=0.3, linestyle=":")

            p_conv = post_dir / "fig_cfd_convergence.png"
            fig.savefig(p_conv, dpi=300)
            plt.close(fig)
            generated_plots.append(str(p_conv))

    # 7. Diagnostics
    diag = diagnose_case(
        cdir,
        manifest=manifest,
        target_yplus_regime=cfg.target_yplus_regime,
        custom_yplus_range=cfg.custom_yplus_range,
        tail_window=cfg.tail_window,
        solver_dir_override=solver_dir,
        logs_dir_override=logs_dir,
    )
    summary["generated_plots"] = generated_plots
    summary["diagnostics"] = diag.model_dump(mode="json")

    atomic_write_json(post_dir / "cfd_summary.json", summary)

    txt_lines = [
        f"=== CFD Summary: {case_id} ({cfg.problem_type.value}) ===",
        f"Operating: v={v_inf} m/s, AoA={aoa_deg} deg, rho={rho} kg/m^3, mu={mu:.3e} Pa*s, Re_L={Re_L:.3e}",
        f"Mesh: cells={cell_count}, min_orthogonal_quality={min_ortho}",
    ]
    if "aerodynamics" in summary:
        a = summary["aerodynamics"]
        txt_lines.append(
            f"Aerodynamics: F_D={a['drag_total_n']:.2f} N (p={a['drag_pressure_n']:.2f} N, v={a['drag_viscous_n']:.2f} N), "
            f"C_D,ref={a['cd_ref_total']:.5f}, P_aero={a['aero_power_w']:.1f} W"
        )
    if "yplus" in summary:
        y = summary["yplus"]
        txt_lines.append(
            f"Wall y+: area_avg={y.get('area_weighted_avg')}, range=[{y.get('facet_min')}, {y.get('facet_max')}]"
        )
    txt_lines.append(f"Diagnostics: {diag.overall_status.upper()}")
    txt_lines.extend(diag.summary_lines)
    (post_dir / "cfd_summary.txt").write_text("\n".join(txt_lines) + "\n", encoding="utf-8")

    if update_manifest:
        store.update_stage(
            case_id,
            "postprocess",
            "done",
            postprocess_config=cfg,
            latest_summary=summary,
            latest_diagnostics=diag,
        )

    return summary
