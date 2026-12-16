"""Automated CFD quality diagnostics and parameter tuning recommendations."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from fluent_mcp.parsers import (
    parse_fluent_transcript,
    parse_flux_report,
    parse_history_file,
    parse_mesh_log,
    parse_yplus_stats,
)
from fluent_mcp.schemas import (
    CaseManifest,
    DiagnosticCheck,
    DiagnosticRecommendation,
    DiagnosticsReport,
    ProblemType,
)


def _find_latest_transcript(search_dirs: List[Path]) -> Optional[Path]:
    trns: List[Path] = []
    for d in search_dirs:
        if d.exists():
            trns.extend(d.glob("*.trn"))
    if not trns:
        return None
    return max(trns, key=lambda p: p.stat().st_mtime)


def diagnose_case(
    case_dir: Path,
    manifest: Optional[CaseManifest] = None,
    target_yplus_regime: str = "wall_function",
    custom_yplus_range: Optional[List[float]] = None,
    residual_target: Optional[float] = None,
    tail_window: int = 200,
    solver_dir_override: Optional[Path] = None,
    logs_dir_override: Optional[Path] = None,
) -> DiagnosticsReport:
    """Evaluate mesh quality, residuals, monitor stability, y+, and conservation laws."""
    logs_dir = logs_dir_override or (case_dir / "logs")
    solver_dir = solver_dir_override or (case_dir / "solver")
    mesh_dir = case_dir / "mesh"

    checks: List[DiagnosticCheck] = []
    recommendations: List[DiagnosticRecommendation] = []
    summary_lines: List[str] = []

    problem_type = manifest.problem_type if manifest else ProblemType.EXTERNAL_AERO
    res_crit = residual_target or (
        manifest.solver_config.residual_criteria if manifest and manifest.solver_config else 1e-5
    )
    current_first_height = (
        manifest.mesh_config.boundary_layer.first_height_m
        if manifest and manifest.mesh_config
        else 0.0006
    )

    # 1. Mesh quality check
    mesh_log_path = logs_dir / "mesh_py.log"
    mesh_info = parse_mesh_log(mesh_log_path) if mesh_log_path.exists() else {}
    trn_path = _find_latest_transcript([logs_dir, solver_dir, mesh_dir, case_dir])
    trn_info = parse_fluent_transcript(trn_path) if trn_path else {}

    min_ortho = mesh_info.get("min_orthogonal_quality")
    if min_ortho is None:
        min_ortho = trn_info.get("min_orthogonal_quality")

    if min_ortho is not None:
        if min_ortho < 0.05:
            status = "fail"
            msg = f"Minimum orthogonal quality {min_ortho:.4f} < 0.05; solver divergence likely."
            recommendations.append(
                DiagnosticRecommendation(
                    stage="mesh",
                    parameter="surface_min_size_m / curvature_normal_angle_deg",
                    current_value=min_ortho,
                    suggested_value="Reduce surface_min_size_m or switch boundary layer offset",
                    reason="Minimum orthogonal quality is below critical 0.05 threshold.",
                )
            )
        elif min_ortho < 0.15:
            status = "warn"
            msg = f"Minimum orthogonal quality {min_ortho:.4f} is marginal (0.05 - 0.15)."
        else:
            status = "pass"
            msg = f"Minimum orthogonal quality {min_ortho:.4f} >= 0.15."
        checks.append(
            DiagnosticCheck(
                name="mesh_orthogonal_quality",
                category="mesh",
                status=status,
                measured=min_ortho,
                target=">= 0.15 (critical >= 0.05)",
                message=msg,
            )
        )
    else:
        checks.append(
            DiagnosticCheck(
                name="mesh_orthogonal_quality",
                category="mesh",
                status="skipped",
                measured=None,
                target=">= 0.15",
                message="Minimum orthogonal quality metric not present in logs.",
            )
        )

    # 2. Residual convergence check
    latest_res: Dict[str, float] = trn_info.get("latest_residuals", {})
    if latest_res:
        cont = latest_res.get("continuity")
        vel_keys = [k for k in latest_res if "velocity" in k]
        max_vel = max((latest_res[k] for k in vel_keys), default=0.0)
        energy_res = latest_res.get("energy")

        if any(v > 1.0 for v in latest_res.values()):
            r_status = "fail"
            r_msg = f"Residuals exceeded 1.0 ({latest_res}); solution diverging."
            recommendations.append(
                DiagnosticRecommendation(
                    stage="solver",
                    parameter="pv_coupling / pseudo_time_method",
                    current_value=latest_res,
                    suggested_value="Lower Courant/pseudo-time scale or initialize with first-order upwind",
                    reason="Solution residuals exceeded 1.0.",
                )
            )
        elif (cont is not None and cont > max(1e-2, res_crit * 1000)) or max_vel > max(1e-4, res_crit * 10):
            r_status = "warn"
            r_msg = (
                f"Continuity ({cont:.2e}) or velocity ({max_vel:.2e}) residual above tight target ({res_crit:.1e}); "
                "verify force/quantity monitor stability."
            )
        elif energy_res is not None and energy_res > 1e-6:
            r_status = "warn"
            r_msg = f"Energy residual {energy_res:.2e} > 1e-6; consider more iterations."
        else:
            r_status = "pass"
            r_msg = f"Residuals well converged at iter {trn_info.get('latest_iter')}: {latest_res}"

        checks.append(
            DiagnosticCheck(
                name="residual_convergence",
                category="residuals",
                status=r_status,
                measured=latest_res,
                target=f"<= {res_crit:.1e} (continuity <= 1e-2 with stable monitors)",
                message=r_msg,
            )
        )
    else:
        checks.append(
            DiagnosticCheck(
                name="residual_convergence",
                category="residuals",
                status="skipped",
                measured=None,
                target=f"<= {res_crit:.1e}",
                message="No residual table parsed from transcript.",
            )
        )

    # 3. Monitor stability check (prefer cd_history.out or drag_history.out, else any *.out)
    monitor_candidates = [
        solver_dir / "cd_history.out",
        solver_dir / "drag_history.out",
        solver_dir / "dp_history.out",
        solver_dir / "tmax_history.out",
    ]
    monitor_path = next((p for p in monitor_candidates if p.exists()), None)
    if monitor_path is None and solver_dir.exists():
        outs = sorted(solver_dir.glob("*.out"))
        monitor_path = outs[0] if outs else None

    if monitor_path is not None:
        hist = parse_history_file(monitor_path, tail_window=tail_window)
        drift = hist["drift_pct"]
        rel_std = hist["rel_std_pct"]
        if drift > 8.0:
            s_status = "fail"
            s_msg = f"{monitor_path.name} tail drift is {drift:.2f}% (> 8.0%); solution has not converged."
            recommendations.append(
                DiagnosticRecommendation(
                    stage="solver",
                    parameter="iterations",
                    current_value=hist["last_iter"],
                    suggested_value=hist["last_iter"] + 300,
                    reason=f"Monitor {monitor_path.name} still drifting by {drift:.2f}% over tail window.",
                )
            )
        elif drift > 2.0 or rel_std > 3.0:
            s_status = "warn"
            s_msg = (
                f"{monitor_path.name} shows mild drift/oscillation (drift {drift:.2f}%, rel std {rel_std:.2f}%). "
                "Tail-averaged values are recommended; consider extra iterations if strict steady plateau is required."
            )
            if drift > 2.0:
                recommendations.append(
                    DiagnosticRecommendation(
                        stage="solver",
                        parameter="iterations",
                        current_value=hist["last_iter"],
                        suggested_value=hist["last_iter"] + 200,
                        reason=f"Monitor {monitor_path.name} drift is {drift:.2f}% (> 2.0%).",
                    )
                )
        else:
            s_status = "pass"
            s_msg = f"{monitor_path.name} stabilized (tail mean={hist['mean_tail']:.5g}, drift={drift:.2f}%, rel_std={rel_std:.2f}%)."

        checks.append(
            DiagnosticCheck(
                name="monitor_stability",
                category="stability",
                status=s_status,
                measured={
                    "file": monitor_path.name,
                    "mean_tail": hist["mean_tail"],
                    "drift_pct": round(drift, 3),
                    "rel_std_pct": round(rel_std, 3),
                },
                target="drift <= 2.0%, rel_std <= 5.0%",
                message=s_msg,
            )
        )
    else:
        checks.append(
            DiagnosticCheck(
                name="monitor_stability",
                category="stability",
                status="skipped",
                measured=None,
                target="drift <= 2.0%",
                message="No monitor history (.out) file found.",
            )
        )

    # 4. Wall y+ check
    yplus_path = solver_dir / "yplus_stats.txt"
    if yplus_path.exists():
        yp = parse_yplus_stats(yplus_path)
        yp_avg = float(yp.get("area_weighted_avg_yplus", 0.0))
        yp_max = float(yp.get("facet_max_yplus", 0.0))

        if target_yplus_regime == "wall_resolved":
            low, high, ideal = 0.0, 1.5, 0.8
            in_band = yp_avg <= high and yp_max <= 5.0
            target_str = "avg <= 1.5, max <= 5.0 (wall-resolved SST)"
        elif target_yplus_regime == "custom" and custom_yplus_range and len(custom_yplus_range) == 2:
            low, high = float(custom_yplus_range[0]), float(custom_yplus_range[1])
            ideal = 0.5 * (low + high)
            in_band = low <= yp_avg <= high
            target_str = f"avg in [{low:g}, {high:g}]"
        else:
            low, high, ideal = 30.0, 150.0, 50.0
            in_band = low <= yp_avg <= high
            target_str = "avg in [30, 150] (wall-function / y+ insensitive SST)"

        if in_band:
            y_status = "pass"
            y_msg = f"Area-weighted wall y+ = {yp_avg:.2f} (max {yp_max:.2f}) within target {target_str}."
        else:
            # Buffer layer warning vs clear miss
            y_status = "warn" if (target_yplus_regime == "wall_function" and 15.0 <= yp_avg <= 220.0) else "fail"
            suggested_h = round(current_first_height * (ideal / max(yp_avg, 1e-6)), 6)
            y_msg = (
                f"Area-weighted wall y+ = {yp_avg:.2f} (max {yp_max:.2f}) is outside target {target_str}. "
                f"Suggested first_height_m ≈ {suggested_h} m."
            )
            recommendations.append(
                DiagnosticRecommendation(
                    stage="mesh",
                    parameter="boundary_layer.first_height_m",
                    current_value=current_first_height,
                    suggested_value=suggested_h,
                    reason=f"Adjust first prism height from {current_first_height} m to {suggested_h} m to shift y+ from {yp_avg:.2f} toward {ideal:.1f}.",
                )
            )

        checks.append(
            DiagnosticCheck(
                name="wall_yplus",
                category="yplus",
                status=y_status,
                measured={"avg": yp_avg, "min": yp.get("facet_min_yplus"), "max": yp_max},
                target=target_str,
                message=y_msg,
            )
        )
    else:
        checks.append(
            DiagnosticCheck(
                name="wall_yplus",
                category="yplus",
                status="skipped",
                measured=None,
                target="y+ stats",
                message="yplus_stats.txt not found.",
            )
        )

    # 5. Mass / energy conservation check (internal flow & CHT)
    flux_path = solver_dir / "flux_report.txt"
    if flux_path.exists() and problem_type in (ProblemType.INTERNAL_FLOW, ProblemType.HEAT_TRANSFER_CHT):
        flux = parse_flux_report(flux_path)
        net = flux.get("net")
        zones = flux.get("zones", {})
        max_mag = max((abs(v) for v in zones.values()), default=0.0)
        if net is not None and max_mag > 1e-12:
            imbalance = abs(net) / max_mag
            tol = 1e-3 if problem_type == ProblemType.INTERNAL_FLOW else 1e-2
            c_status = "pass" if imbalance <= tol else "warn"
            checks.append(
                DiagnosticCheck(
                    name="conservation_balance",
                    category="conservation",
                    status=c_status,
                    measured={"net": net, "relative_imbalance": imbalance, "unit": flux.get("unit")},
                    target=f"relative imbalance <= {tol:.1e}",
                    message=f"Net flux imbalance = {net:.4e} ({imbalance*100:.4f}% of max boundary flux).",
                )
            )

    statuses = {c.status for c in checks}
    if "fail" in statuses:
        overall = "fail"
    elif "warn" in statuses:
        overall = "warn"
    else:
        overall = "pass"

    for chk in checks:
        if chk.status != "skipped":
            summary_lines.append(f"[{chk.status.upper()}] {chk.name}: {chk.message}")

    return DiagnosticsReport(
        overall_status=overall,
        checks=checks,
        recommendations=recommendations,
        summary_lines=summary_lines,
    )
