"""Fluent Solver script template generator (V252) for external aero, internal flow, and CHT."""

from __future__ import annotations

import json
from pathlib import Path

_FLUENT_SOLVE_TEMPLATE = r'''import json
import math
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
    log("Starting Fluent Solver script...")
    problem_type = P.get("problem_type", "external_aero")
    solver.settings.file.read_case(file_name=P["mesh_file"])
    log("Loaded mesh: " + str(P["mesh_file"]))

    try:
        solver.tui.mesh.check()
    except Exception as e_chk:
        log("mesh.check warning: " + repr(e_chk))

    bc = solver.settings.setup.boundary_conditions
    log("Initial BC state keys: " + repr(list(bc.get_state().keys())))

    # Ensure external aero farfield zones are symmetry unless compressible far-field
    if problem_type == "external_aero":
        try:
            pf_zones = list(bc.pressure_far_field.keys())
            for ff in P.get("farfield_zones", ["farfield"]):
                if ff in pf_zones:
                    bc.set_zone_type(zone_list=[ff], new_type="symmetry")
                    log("Converted '%s' from pressure-far-field to symmetry." % ff)
        except Exception as e_zt:
            log("farfield type check note: " + repr(e_zt))

    # General & Models
    solver.settings.setup.general.solver.type = "pressure-based"
    solver.settings.setup.general.solver.time = "steady"

    energy_on = bool(P.get("energy_enabled", False)) or (problem_type == "heat_transfer_cht")
    try:
        solver.settings.setup.models.energy.enabled = energy_on
        log("Energy equation enabled = %s" % energy_on)
    except Exception as e_en:
        log("Energy setting note: " + repr(e_en))

    turb = P.get("turbulence_model", "sst_k_omega")
    visc = solver.settings.setup.models.viscous
    if turb == "laminar":
        visc.model = "laminar"
    elif turb == "realizable_k_epsilon":
        visc.model = "k-epsilon"
        try:
            visc.k_epsilon_model = "realizable"
        except Exception:
            pass
    elif turb == "spalart_allmaras":
        visc.model = "spalart-allmaras"
    else:
        visc.model = "k-omega"
        visc.k_omega_model = "sst"
        if P.get("curvature_correction", True):
            try:
                visc.options.curvature_correction = True
                log("Enabled SST k-omega with curvature correction.")
            except Exception as e_cc:
                log("Curvature correction note: " + repr(e_cc))

    # Gravity (optional, e.g., CHT buoyancy)
    grav = P.get("gravity", {})
    if grav.get("enabled", False):
        gv = grav.get("vector_m_s2", [0.0, 0.0, 9.81])
        try:
            op = solver.settings.setup.general.operating_conditions
            op.gravity.enable = True
            op.gravity.components = [float(gv[0]), float(gv[1]), float(gv[2])]
            log("Enabled gravity: " + repr(gv))
        except Exception as e_gr:
            log("Gravity note: " + repr(e_gr))

    # Fluid Material
    fmat = P["fluid_material"]
    mats = solver.settings.setup.materials.fluid
    fmat_name = fmat["name"]
    if fmat_name not in mats.keys():
        mats.create(fmat_name)
    tmat = mats[fmat_name]
    tmat.density.option = "constant"
    tmat.density.value = float(fmat["density"])
    tmat.viscosity.option = "constant"
    tmat.viscosity.value = float(fmat["viscosity"])
    if energy_on:
        try:
            tmat.specific_heat.option = "constant"
            tmat.specific_heat.value = float(fmat.get("specific_heat", 1006.43))
            tmat.thermal_conductivity.option = "constant"
            tmat.thermal_conductivity.value = float(fmat.get("thermal_conductivity", 0.0242))
        except Exception as e_th:
            log("Fluid thermal property note: " + repr(e_th))
    log("Fluid material '%s': rho=%s, mu=%s" % (fmat_name, tmat.density.value(), tmat.viscosity.value()))

    # Assign fluid material to fluid cell zones (exclude explicit solid zones)
    solid_zones = set(P.get("solid_zone_names", []))
    cz_fluid = solver.settings.setup.cell_zone_conditions.fluid
    fluid_zone_names = [zn for zn in cz_fluid.keys() if zn not in solid_zones]
    for fzn in fluid_zone_names:
        cz_fluid[fzn].material = fmat_name
        assigned = cz_fluid[fzn].material()
        log("Assigned fluid material '%s' to zone '%s' -> %s" % (fmat_name, fzn, assigned))
        assert assigned == fmat_name, "Fluid material assignment failed!"

    # Solid Material & Zones (for CHT)
    if P.get("solid_material") and solid_zones:
        smat = P["solid_material"]
        smats = solver.settings.setup.materials.solid
        smat_name = smat["name"]
        if smat_name not in smats.keys():
            smats.create(smat_name)
        sm = smats[smat_name]
        sm.density.option = "constant"
        sm.density.value = float(smat["density"])
        sm.specific_heat.option = "constant"
        sm.specific_heat.value = float(smat.get("specific_heat", 896.0))
        sm.thermal_conductivity.option = "constant"
        sm.thermal_conductivity.value = float(smat.get("thermal_conductivity", 167.0))
        cz_solid = solver.settings.setup.cell_zone_conditions.solid
        for szn in solid_zones:
            if szn in cz_solid.keys():
                cz_solid[szn].material = smat_name
                log("Assigned solid material '%s' to zone '%s'." % (smat_name, szn))

    # Volumetric heat sources (for CHT)
    for hs in P.get("heat_sources", []):
        zname = hs["zone_name"]
        pval = float(hs["power_density_w_m3"])
        try:
            target_cz = None
            if zname in solver.settings.setup.cell_zone_conditions.solid.keys():
                target_cz = solver.settings.setup.cell_zone_conditions.solid[zname]
            elif zname in cz_fluid.keys():
                target_cz = cz_fluid[zname]
            if target_cz is not None:
                target_cz.sources.enable = True
                target_cz.sources.terms["energy"] = [{"option": "value", "value": pval}]
                log("Applied volumetric heat source %.2f W/m3 on '%s'." % (pval, zname))
        except Exception as e_hs:
            log("Heat source note on '%s': %r" % (zname, e_hs))

    op_p = P.get("operating_pressure_pa")
    if op_p is not None:
        solver.settings.setup.general.operating_conditions.operating_pressure = float(op_p)
        log("Set operating pressure = %s Pa." % op_p)

    # Inlet BC
    inlet = P["inlet"]
    in_name = inlet.get("zone_name", "inlet")
    in_type = inlet.get("bc_type", "velocity-inlet")
    vmag = float(inlet.get("velocity_ms", 6.0))
    aoa_deg = float(inlet.get("aoa_deg", 0.0))
    beta_deg = float(inlet.get("sideslip_deg", 0.0))

    if in_type == "velocity-inlet":
        vin = bc.velocity_inlet[in_name]
        if abs(aoa_deg) < 1e-6 and abs(beta_deg) < 1e-6:
            vin.momentum.velocity_specification_method = "Magnitude, Normal to Boundary"
            vin.momentum.velocity_magnitude.value = vmag
        else:
            aoa = math.radians(aoa_deg)
            beta = math.radians(beta_deg)
            vx = vmag * math.cos(aoa) * math.cos(beta)
            vy = vmag * math.sin(beta)
            vz = -vmag * math.sin(aoa) * math.cos(beta)
            vin.momentum.velocity_specification_method = "Components"
            vin.momentum.velocity_components.x.value = vx
            vin.momentum.velocity_components.y.value = vy
            vin.momentum.velocity_components.z.value = vz
            log("Decomposed inlet velocity (aoa=%.2f, beta=%.2f): [%.4f, %.4f, %.4f]" % (aoa_deg, beta_deg, vx, vy, vz))
        if turb != "laminar":
            vin.turbulence.turbulence_specification = "Intensity and Viscosity Ratio"
            vin.turbulence.turbulent_intensity = float(inlet.get("turbulent_intensity", 0.01))
            vin.turbulence.turbulent_viscosity_ratio = float(inlet.get("turbulent_viscosity_ratio", 5.0))
        if energy_on:
            try:
                vin.thermal.temperature.value = float(inlet.get("temperature_k", 300.0))
            except Exception as e_it:
                log("Inlet temperature note: " + repr(e_it))
    elif in_type == "mass-flow-inlet":
        if in_name not in bc.mass_flow_inlet.keys():
            bc.set_zone_type(zone_list=[in_name], new_type="mass-flow-inlet")
        mfin = bc.mass_flow_inlet[in_name]
        mfin.momentum.mass_flow_rate.value = float(inlet.get("mass_flow_kgs", 1.0))
        if turb != "laminar":
            mfin.turbulence.turbulence_specification = "Intensity and Viscosity Ratio"
            mfin.turbulence.turbulent_intensity = float(inlet.get("turbulent_intensity", 0.05))
            mfin.turbulence.turbulent_viscosity_ratio = float(inlet.get("turbulent_viscosity_ratio", 10.0))
        if energy_on:
            try:
                mfin.thermal.total_temperature.value = float(inlet.get("temperature_k", 300.0))
            except Exception:
                pass
    elif in_type == "pressure-inlet":
        if in_name not in bc.pressure_inlet.keys():
            bc.set_zone_type(zone_list=[in_name], new_type="pressure-inlet")
        pin = bc.pressure_inlet[in_name]
        pin.momentum.gauge_total_pressure.value = float(inlet.get("gauge_total_pressure_pa", 0.0))
        if energy_on:
            try:
                pin.thermal.total_temperature.value = float(inlet.get("temperature_k", 300.0))
            except Exception:
                pass

    # Outlet BC
    outlet = P["outlet"]
    out_name = outlet.get("zone_name", "outlet")
    pout = bc.pressure_outlet[out_name]
    pout.momentum.gauge_pressure.value = float(outlet.get("gauge_pressure_pa", 0.0))
    if turb != "laminar":
        try:
            pout.turbulence.turbulence_specification = "Intensity and Viscosity Ratio"
            pout.turbulence.backflow_turbulent_intensity = float(outlet.get("backflow_turbulent_intensity", 0.01))
            pout.turbulence.backflow_turbulent_viscosity_ratio = float(outlet.get("backflow_turbulent_viscosity_ratio", 5.0))
        except Exception as e_pt:
            log("Outlet turbulence note: " + repr(e_pt))
    if energy_on:
        try:
            pout.thermal.backflow_total_temperature.value = float(outlet.get("backflow_temperature_k", 300.0))
        except Exception as e_ot:
            log("Outlet backflow temp note: " + repr(e_ot))

    # Thermal Wall BCs (CHT / heat transfer)
    for tw in P.get("thermal_walls", []):
        wzone = tw["zone_name"]
        if wzone in bc.wall.keys():
            wb = bc.wall[wzone]
            ttype = tw.get("thermal_type", "heat-flux")
            try:
                if ttype == "temperature" and tw.get("temperature_k") is not None:
                    wb.thermal.thermal_condition = "Temperature"
                    wb.thermal.temperature.value = float(tw["temperature_k"])
                elif ttype == "heat-flux" and tw.get("heat_flux_w_m2") is not None:
                    wb.thermal.thermal_condition = "Heat Flux"
                    wb.thermal.heat_flux.value = float(tw["heat_flux_w_m2"])
                elif ttype == "convection":
                    wb.thermal.thermal_condition = "Convection"
                    wb.thermal.heat_transfer_coeff.value = float(tw.get("heat_transfer_coeff_w_m2k", 10.0))
                    wb.thermal.free_stream_temp.value = float(tw.get("free_stream_temp_k", 300.0))
                log("Set thermal BC '%s' on wall '%s'." % (ttype, wzone))
            except Exception as e_tw:
                log("Thermal wall BC note on '%s': %r" % (wzone, e_tw))

    # Reference Values
    rv = solver.settings.setup.reference_values
    try:
        rv.compute(from_zone_type=in_type, from_zone_name=in_name)
    except Exception as e_rvc:
        log("rv.compute note: " + repr(e_rvc))
    rvc = P.get("reference_values", {})
    if rvc.get("area_m2") is not None:
        rv.area = float(rvc["area_m2"])
    if rvc.get("length_m") is not None:
        rv.length = float(rvc["length_m"])
    rv.density = float(rvc.get("density_kg_m3") or fmat["density"])
    rv.velocity = float(rvc.get("velocity_ms") or vmag)
    rv.viscosity = float(rvc.get("viscosity_pa_s") or fmat["viscosity"])
    rv.pressure = float(rvc.get("pressure_pa", 0.0))
    log("Reference values: " + repr(rv.get_state()))

    # Solution Methods & Residual Convergence Criteria
    meth = solver.settings.solution.methods
    meth.p_v_coupling.flow_scheme = P.get("pv_coupling", "Coupled")
    if P.get("pseudo_time_method", "global-time-step") != "off":
        try:
            meth.pseudo_time_method.formulation.coupled_solver = P.get("pseudo_time_method", "global-time-step")
        except Exception as e_ptm:
            log("Pseudo time note: " + repr(e_ptm))

    sd = meth.discretization_scheme
    try:
        disc_map = {"pressure": "second-order", "mom": "second-order-upwind"}
        if turb == "sst_k_omega":
            disc_map["k"] = "second-order-upwind"
            disc_map["omega"] = "second-order-upwind"
        elif turb == "realizable_k_epsilon":
            disc_map["k"] = "second-order-upwind"
            disc_map["epsilon"] = "second-order-upwind"
        if energy_on:
            disc_map["temperature"] = "second-order-upwind"
        sd.set_state(disc_map)
    except Exception as e_sd:
        log("Discretization set_state warning: " + repr(e_sd))

    res_crit = float(P.get("residual_criteria", 1e-5))
    res_eqs = solver.settings.solution.monitor.residual.equations
    for eq in res_eqs.keys():
        try:
            res_eqs[eq].absolute_criteria = 1e-6 if eq == "energy" else res_crit
        except Exception:
            pass
    log("Set residual criteria.")

    # Report Definitions & Report Files
    rdefs = solver.settings.solution.report_definitions
    rfiles = solver.settings.solution.monitor.report_files
    wall_zones = P.get("wall_zones", ["airship_wall"])
    drag_vec = P.get("drag_direction", [1.0, 0.0, 0.0])
    lift_vec = P.get("lift_direction", [0.0, 0.0, -1.0])

    monitors = []
    if problem_type == "external_aero":
        rdefs.drag.create("cd-vol")
        rdefs.drag["cd-vol"].set_state({
            "zones": wall_zones,
            "force_vector": drag_vec,
            "report_output_type": "Drag Coefficient",
        })
        rdefs.drag.create("drag-force")
        rdefs.drag["drag-force"].set_state({
            "zones": wall_zones,
            "force_vector": drag_vec,
            "report_output_type": "Drag Force",
        })
        rdefs.force.create("lift-force")
        rdefs.force["lift-force"].set_state({
            "zones": wall_zones,
            "force_vector": lift_vec,
        })
        monitors = [
            ("cd-history-file", "cd-vol", "cd_history.out"),
            ("drag-history-file", "drag-force", "drag_history.out"),
            ("lift-history-file", "lift-force", "lift_history.out"),
        ]
    elif problem_type == "internal_flow":
        rdefs.surface.create("inlet-total-p")
        rdefs.surface["inlet-total-p"].set_state({
            "surface_names": [in_name],
            "report_type": "surface-areaavg",
            "field": "total-pressure",
        })
        rdefs.surface.create("outlet-total-p")
        rdefs.surface["outlet-total-p"].set_state({
            "surface_names": [out_name],
            "report_type": "surface-areaavg",
            "field": "total-pressure",
        })
        rdefs.surface.create("mass-flow-out")
        rdefs.surface["mass-flow-out"].set_state({
            "surface_names": [out_name],
            "report_type": "surface-massflowrate",
        })
        monitors = [
            ("pin-history-file", "inlet-total-p", "pin_history.out"),
            ("pout-history-file", "outlet-total-p", "pout_history.out"),
            ("mflow-history-file", "mass-flow-out", "mflow_history.out"),
        ]
    elif problem_type == "heat_transfer_cht":
        rdefs.surface.create("wall-tmax")
        rdefs.surface["wall-tmax"].set_state({
            "surface_names": wall_zones,
            "report_type": "surface-facetmax",
            "field": "temperature",
        })
        rdefs.surface.create("wall-tavg")
        rdefs.surface["wall-tavg"].set_state({
            "surface_names": wall_zones,
            "report_type": "surface-areaavg",
            "field": "temperature",
        })
        monitors = [
            ("tmax-history-file", "wall-tmax", "tmax_history.out"),
            ("tavg-history-file", "wall-tavg", "tavg_history.out"),
        ]

    for rf_name, rd_name, fn in monitors:
        try:
            rfiles.create(rf_name)
            rfiles[rf_name].set_state({"report_defs": [rd_name], "file_name": fn})
        except Exception as e_rf:
            log("Monitor setup warning (%s): %r" % (rf_name, e_rf))

    # Initialize & Iterate
    solver.settings.solution.initialization.hybrid_initialize()
    iters = int(P.get("iterations", 400))
    log("Hybrid initialization complete. Running %d iterations..." % iters)
    solver.settings.solution.run_calculation.iterate(iter_count=iters)
    log("Completed %d iterations." % iters)

    # Save Case and Data FIRST before any reports/exports
    cas_path = P["case_data_output_path"]
    solver.settings.file.write_case_data(file_name=cas_path)
    log("Saved case/data: " + cas_path)

    # Optional inline export
    if P.get("run_export_after_solve", True):
        export_fn = P.get("export_inline", {})
        if problem_type == "external_aero":
            rep = solver.settings.results.report
            for lbl, vec, fname in [
                ("forces_drag", drag_vec, export_fn.get("drag_report_file", "forces_drag.txt")),
                ("forces_lift", lift_vec, export_fn.get("lift_report_file", "forces_lift.txt")),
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
        yp_file = export_fn.get("yplus_report_file", "yplus_stats.txt")
        for lbl, fn_call in [
            ("yplus_avg", lambda: si.area_weighted_avg(surface_names=wall_zones, report_of="y-plus", write_to_file=True, file_name=yp_file, append_data=False)),
            ("yplus_min", lambda: si.facet_min(surface_names=wall_zones, report_of="y-plus", write_to_file=True, file_name=yp_file, append_data=True)),
            ("yplus_max", lambda: si.facet_max(surface_names=wall_zones, report_of="y-plus", write_to_file=True, file_name=yp_file, append_data=True)),
            ("wall_area", lambda: si.area(surface_names=wall_zones, write_to_file=True, file_name=yp_file, append_data=True)),
        ]:
            try:
                fn_call()
            except Exception as e_si:
                log(lbl + " warning: " + repr(e_si))

        if problem_type in ("internal_flow", "heat_transfer_cht"):
            flux_file = export_fn.get("flux_report_file", "flux_report.txt")
            try:
                solver.tui.report.fluxes.mass_flow("yes", "yes", flux_file, "yes")
            except Exception as e_fl:
                log("Mass flux report note: " + repr(e_fl))
        if energy_on:
            th_file = export_fn.get("thermal_report_file", "thermal_stats.txt")
            for lbl, fn_call in [
                ("temp_avg", lambda: si.area_weighted_avg(surface_names=wall_zones, report_of="temperature", write_to_file=True, file_name=th_file, append_data=False)),
                ("temp_max", lambda: si.facet_max(surface_names=wall_zones, report_of="temperature", write_to_file=True, file_name=th_file, append_data=True)),
                ("temp_min", lambda: si.facet_min(surface_names=wall_zones, report_of="temperature", write_to_file=True, file_name=th_file, append_data=True)),
            ]:
                try:
                    fn_call()
                except Exception as e_th_rep:
                    log(lbl + " note: " + repr(e_th_rep))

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
            except Exception as e_exp:
                log("Export '%s' warning: %r" % (spec["file_name"], e_exp))

    log("SOLVE_DONE_OK")
except Exception as exc:
    log("SOLVE_ERROR: " + repr(exc))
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


def render_fluent_solve_script(params_path: Path) -> str:
    """Render Fluent Solver script referencing params_path."""
    return _FLUENT_SOLVE_TEMPLATE.replace("__PARAMS_PATH__", json.dumps(str(params_path)))
