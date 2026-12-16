"""Fluent post-solve report and ASCII CSV export script template (V252)."""

from __future__ import annotations

import json
from pathlib import Path

_FLUENT_EXPORT_TEMPLATE = r'''import json
import os
import traceback

PARAMS_PATH = __PARAMS_PATH__

with open(PARAMS_PATH, "r", encoding="utf-8") as _pf:
    P = json.load(_pf)

LOG_PATH = P["log_path"]
WORKDIR = P["workdir"]
os.makedirs(WORKDIR, exist_ok=True)
os.chdir(WORKDIR)

def log(msg):
    s = str(msg)
    print(s)
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(s + "\n")
        f.flush()

try:
    log("Starting Fluent Export script...")
    solver.settings.file.read_case_data(file_name=P["case_data_file"])
    log("Loaded case/data: " + str(P["case_data_file"]))

    problem_type = P.get("problem_type", "external_aero")
    wall_zones = P.get("wall_zones", ["airship_wall"])

    if problem_type == "external_aero":
        rep = solver.settings.results.report
        for lbl, vec, fname in [
            ("forces_drag", P.get("drag_direction", [1.0, 0.0, 0.0]), P.get("drag_report_file", "forces_drag.txt")),
            ("forces_lift", P.get("lift_direction", [0.0, 0.0, -1.0]), P.get("lift_report_file", "forces_lift.txt")),
        ]:
            try:
                rep.forces(
                    option="forces",
                    wall_zones=wall_zones,
                    direction_vector=vec,
                    write_to_file=True,
                    file_name=fname,
                    append_data=False,
                )
                log("Wrote " + fname)
            except Exception as e_rep:
                log(lbl + " error: " + repr(e_rep))

    si = solver.settings.results.report.surface_integrals
    yp_file = P.get("yplus_report_file", "yplus_stats.txt")
    for lbl, fn_call in [
        ("yplus_avg", lambda: si.area_weighted_avg(surface_names=wall_zones, report_of="y-plus", write_to_file=True, file_name=yp_file, append_data=False)),
        ("yplus_min", lambda: si.facet_min(surface_names=wall_zones, report_of="y-plus", write_to_file=True, file_name=yp_file, append_data=True)),
        ("yplus_max", lambda: si.facet_max(surface_names=wall_zones, report_of="y-plus", write_to_file=True, file_name=yp_file, append_data=True)),
        ("wall_area", lambda: si.area(surface_names=wall_zones, write_to_file=True, file_name=yp_file, append_data=True)),
    ]:
        try:
            fn_call()
            log("Wrote " + lbl)
        except Exception as e_si:
            log(lbl + " warning: " + repr(e_si))

    if problem_type in ("internal_flow", "heat_transfer_cht"):
        flux_file = P.get("flux_report_file", "flux_report.txt")
        try:
            solver.tui.report.fluxes.mass_flow("yes", "yes", flux_file, "yes")
            log("Wrote " + flux_file)
        except Exception as e_fl:
            log("Flux report note: " + repr(e_fl))

    if problem_type == "heat_transfer_cht":
        th_file = P.get("thermal_report_file", "thermal_stats.txt")
        for lbl, fn_call in [
            ("temp_avg", lambda: si.area_weighted_avg(surface_names=wall_zones, report_of="temperature", write_to_file=True, file_name=th_file, append_data=False)),
            ("temp_max", lambda: si.facet_max(surface_names=wall_zones, report_of="temperature", write_to_file=True, file_name=th_file, append_data=True)),
            ("temp_min", lambda: si.facet_min(surface_names=wall_zones, report_of="temperature", write_to_file=True, file_name=th_file, append_data=True)),
        ]:
            try:
                fn_call()
            except Exception as e_th:
                log(lbl + " note: " + repr(e_th))

    exp = solver.settings.file.export
    for spec in P.get("ascii_exports", []):
        try:
            exp.ascii(
                file_name=spec["file_name"],
                surface_name_list=spec["surface_names"],
                delimiter="comma",
                cell_func_domain=spec["fields"],
                location=spec.get("location", "node"),
            )
            log("Exported " + spec["file_name"])
        except Exception as e_es:
            log(spec["file_name"] + " error: " + repr(e_es))

    log("EXPORT_DONE_OK")
except Exception as exc:
    log("EXPORT_ERROR: " + repr(exc))
    log(traceback.format_exc())
finally:
    for fn in [
        lambda: solver.tui.exit(),
        lambda: solver.scheme.eval("(exit)"),
        lambda: exit(),
    ]:
        try:
            fn()
            break
        except Exception:
            pass
'''


def render_fluent_export_script(params_path: Path) -> str:
    """Render Fluent export script referencing params_path."""
    return _FLUENT_EXPORT_TEMPLATE.replace("__PARAMS_PATH__", json.dumps(str(params_path)))
