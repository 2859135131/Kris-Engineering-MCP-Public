"""Fluent Meshing Watertight Geometry script template generator (V252)."""

from __future__ import annotations

import json
from pathlib import Path

_FLUENT_MESH_TEMPLATE = r'''import json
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
    log("Starting Fluent Meshing Watertight script...")
    workflow.InitializeWorkflow(WorkflowType=r"Watertight Geometry")
    log("Initialized Watertight Geometry workflow.")

    # 1. Import Geometry
    t_imp = workflow.TaskObject["Import Geometry"]
    t_imp.Arguments.set_state({
        "FileName": P["geometry_file"],
        "LengthUnit": P.get("length_unit", "m"),
        "ImportCadPreferences": {"MaxFacetLength": 0},
    })
    t_imp.Execute()
    log("Imported Geometry: " + str(P["geometry_file"]))

    # Query actual objects, face zones, and labels via meshing_utilities
    mu = meshing.meshing_utilities
    objs = list(mu.get_all_objects() or [])
    zone_ids = list(mu.get_face_zones(filter="*") or [])
    zones = list(mu.convert_zone_ids_to_name_strings(zone_id_list=zone_ids) or []) if zone_ids else []
    labels = list(mu.get_labels(filter="*") or [])
    log("Objects: " + repr(objs))
    log("FaceZones: " + repr(zones))
    log("Labels: " + repr(labels))

    # 2. Add Local Sizing (BOIs and Face Sizes)
    t_ls = workflow.TaskObject["Add Local Sizing"]
    for boi in P.get("boi_controls", []):
        pat = boi["target_pattern"].lower()
        boi_lbl = [x for x in labels if pat in x.lower()]
        boi_zn = [x for x in zones if pat in x.lower()]
        if boi_lbl:
            log("Adding BOI '%s' by label: %r" % (boi["name"], boi_lbl))
            t_ls.Arguments.set_state({
                "AddChild": "yes",
                "BOIControlName": boi["name"],
                "BOIExecution": "Body Of Influence",
                "BOIZoneorLabel": "label",
                "BOIFaceLabelList": boi_lbl,
                "BOIFaceZoneList": [],
                "BOISize": float(boi["size_m"]),
            })
            t_ls.AddChildAndUpdate()
        elif boi_zn:
            log("Adding BOI '%s' by zone: %r" % (boi["name"], boi_zn))
            t_ls.Arguments.set_state({
                "AddChild": "yes",
                "BOIControlName": boi["name"],
                "BOIExecution": "Body Of Influence",
                "BOIZoneorLabel": "zone",
                "BOIFaceLabelList": [],
                "BOIFaceZoneList": boi_zn,
                "BOISize": float(boi["size_m"]),
            })
            t_ls.AddChildAndUpdate()
        else:
            log("Warning: BOI target '%s' not found in labels or zones; skipping." % pat)

    for fsc in P.get("face_size_controls", []):
        pat = fsc["target_pattern"].lower()
        w_lbl = [x for x in labels if pat in x.lower()]
        w_zn = [x for x in zones if pat in x.lower()]
        if w_lbl:
            log("Adding Face Size '%s' by label: %r" % (fsc["name"], w_lbl))
            t_ls.Arguments.set_state({
                "AddChild": "yes",
                "BOIControlName": fsc["name"],
                "BOIExecution": "Face Size",
                "BOIZoneorLabel": "label",
                "BOIFaceLabelList": w_lbl,
                "BOIFaceZoneList": [],
                "BOISize": float(fsc["size_m"]),
            })
            t_ls.AddChildAndUpdate()
        elif w_zn:
            log("Adding Face Size '%s' by zone: %r" % (fsc["name"], w_zn))
            t_ls.Arguments.set_state({
                "AddChild": "yes",
                "BOIControlName": fsc["name"],
                "BOIExecution": "Face Size",
                "BOIZoneorLabel": "zone",
                "BOIFaceLabelList": [],
                "BOIFaceZoneList": w_zn,
                "BOISize": float(fsc["size_m"]),
            })
            t_ls.AddChildAndUpdate()
        else:
            log("Warning: Face Size target '%s' not found in labels or zones; skipping." % pat)

    # 3. Generate the Surface Mesh
    t_sm = workflow.TaskObject["Generate the Surface Mesh"]
    t_sm.Arguments.set_state({
        "CFDSurfaceMeshControls": {
            "MinSize": float(P.get("surface_min_size_m", 0.04)),
            "MaxSize": float(P.get("surface_max_size_m", 8.0)),
            "GrowthRate": float(P.get("surface_growth_rate", 1.2)),
            "CurvatureNormalAngle": float(P.get("curvature_normal_angle_deg", 15.0)),
        }
    })
    t_sm.Execute()
    log("Generated Surface Mesh.")

    # 4. Describe Geometry
    t_dg = workflow.TaskObject["Describe Geometry"]
    problem_type = P.get("problem_type", "external_aero")
    setup_type = P.get("setup_type")
    if not setup_type:
        if problem_type == "heat_transfer_cht":
            setup_type = r"The geometry consists of both fluid and solid regions and/or voids"
        else:
            setup_type = r"The geometry consists of only fluid regions with no voids"

    dg_args = {"SetupType": setup_type}
    if P.get("share_topology", False):
        dg_args["ShareTopology"] = "yes"
    t_dg.Arguments.set_state(dg_args)
    t_dg.Execute()
    log("Described Geometry: " + setup_type)

    # 5. Update Boundaries
    t_ub = workflow.TaskObject["Update Boundaries"]
    ub_state = t_ub.Arguments.get_state()
    log("Update Boundaries initial state: " + repr(ub_state))
    type_map = P.get("boundary_type_map", {})
    b_labels = list(ub_state.get("BoundaryLabelList", []) or [])
    b_types = list(ub_state.get("BoundaryLabelTypeList", []) or [])
    if b_labels and len(b_labels) == len(b_types):
        for i, lbl in enumerate(b_labels):
            low = lbl.lower()
            for k, v in type_map.items():
                if k.lower() in low:
                    b_types[i] = v
                    break
        log("Setting Boundaries: " + repr(list(zip(b_labels, b_types))))
        t_ub.Arguments.set_state({
            "SelectionType": "label",
            "BoundaryLabelList": b_labels,
            "BoundaryLabelTypeList": b_types,
        })
    else:
        b_zones = list(ub_state.get("BoundaryZoneList", []) or [])
        bz_types = list(ub_state.get("BoundaryZoneTypeList", []) or [])
        for i, zn in enumerate(b_zones):
            low = zn.lower()
            for k, v in type_map.items():
                if k.lower() in low:
                    bz_types[i] = v
                    break
        if b_zones:
            t_ub.Arguments.set_state({
                "SelectionType": "zone",
                "BoundaryZoneList": b_zones,
                "BoundaryZoneTypeList": bz_types,
            })
    t_ub.Execute()
    log("Updated Boundaries.")

    # 6. Update Regions
    t_ur = workflow.TaskObject["Update Regions"]
    ur_state = t_ur.Arguments.get_state()
    log("Update Regions initial state: " + repr(ur_state))
    r_names = list(ur_state.get("RegionNameList", []) or [])
    r_types = list(ur_state.get("RegionTypeList", []) or [])
    region_map = P.get("region_type_map", {"boi_wake": "dead", "fluid": "fluid", "solid": "solid"})
    if r_names and len(r_names) == len(r_types):
        changed = False
        for i, rn in enumerate(r_names):
            low = rn.lower()
            for rk, rv in region_map.items():
                if rk.lower() in low:
                    r_types[i] = rv
                    changed = True
                    break
        if changed:
            log("Setting Regions: " + repr(list(zip(r_names, r_types))))
            t_ur.Arguments.set_state({
                "RegionNameList": r_names,
                "RegionTypeList": r_types,
            })
    t_ur.Execute()
    log("Updated Regions.")

    # 7. Add Boundary Layers
    bl = P.get("boundary_layer", {})
    if bl.get("enabled", True):
        t_bl = workflow.TaskObject["Add Boundary Layers"]
        t_bl.Arguments.set_state({
            "AddChild": "yes",
            "BLControlName": bl.get("name", "bl_airship"),
            "OffsetMethodType": bl.get("offset_method", "uniform"),
            "FirstHeight": float(bl.get("first_height_m", 0.0006)),
            "NumberOfLayers": int(bl.get("num_layers", 12)),
            "Rate": float(bl.get("growth_rate", 1.2)),
            "LocalPrismPreferences": {"Continuous": bl.get("continuous_mode", "Stair Step")},
        })
        t_bl.AddChildAndUpdate()
        log("Added Boundary Layers (FirstHeight=%s, layers=%s, rate=%s)." % (
            bl.get("first_height_m"), bl.get("num_layers"), bl.get("growth_rate")
        ))

    # 8. Generate the Volume Mesh
    t_vm = workflow.TaskObject["Generate the Volume Mesh"]
    t_vm.Arguments.set_state({
        "VolumeFill": P.get("volume_fill", "poly-hexcore"),
        "VolumeFillControls": {"HexMaxCellLength": float(P.get("hex_max_cell_length_m", 8.0))},
    })
    t_vm.Execute()
    log("Generated Volume Mesh.")

    fids = list(mu.get_face_zones(filter="*") or [])
    cids = list(mu.get_cell_zones(filter="*") or [])
    log("Final FaceZones: " + repr(list(mu.convert_zone_ids_to_name_strings(zone_id_list=fids) or []) if fids else []))
    log("Final CellZones: " + repr(list(mu.convert_zone_ids_to_name_strings(zone_id_list=cids) or []) if cids else []))
    try:
        meshing.tui.mesh.check_mesh()
    except Exception as e_chk:
        log("check_mesh warning: " + repr(e_chk))
    try:
        meshing.tui.mesh.check_quality()
    except Exception as e_q:
        log("check_quality note: " + repr(e_q))

    out_mesh = P["output_mesh_path"]
    meshing.tui.file.write_mesh(out_mesh)
    log("Wrote mesh: " + out_mesh)
    log("MESH_DONE_OK")
except Exception as exc:
    log("MESH_ERROR: " + repr(exc))
    log(traceback.format_exc())
finally:
    for fn in [
        lambda: meshing.tui.exit(),
        lambda: meshing.scheme.eval("(exit)"),
        lambda: exit(),
    ]:
        try:
            fn()
            break
        except Exception:
            pass
'''


def render_fluent_mesh_script(params_path: Path) -> str:
    """Render Fluent Meshing Watertight Geometry script referencing params_path."""
    return _FLUENT_MESH_TEMPLATE.replace("__PARAMS_PATH__", json.dumps(str(params_path)))
