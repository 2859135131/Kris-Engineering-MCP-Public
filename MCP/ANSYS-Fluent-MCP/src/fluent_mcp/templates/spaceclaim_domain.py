"""IronPython 2.7 SpaceClaim V252 script template generator."""

from __future__ import annotations

import json
from pathlib import Path

# IMPORTANT: The rendered script is executed by SpaceClaim's IronPython 2.7 runtime.
# Do NOT use Python 3-only syntax (no f-strings, no type hints, no pathlib, no open(encoding=...)).
_SPACECLAIM_TEMPLATE = r'''# Python Script, API Version = V252
import codecs
import json
import traceback

PARAMS_PATH = __PARAMS_PATH__

with codecs.open(PARAMS_PATH, "r", "utf-8") as _pf:
    P = json.load(_pf)

LOG_PATH = P["log_path"]
INPUT_PATH = P["input_path"]
OUT_PATH = P["output_path"]
GEOM_JSON = P["geom_json_path"]

log_lines = []
def log(msg):
    s = unicode(msg) if isinstance(msg, basestring) else unicode(str(msg), "utf-8", "replace")
    log_lines.append(s)
    with codecs.open(LOG_PATH, "w", "utf-8") as f:
        f.write(u"\n".join(log_lines) + u"\n")

try:
    log("Starting SpaceClaim V252 domain script...")
    DocumentOpen.Execute(INPUT_PATH, ImportOptions.Create())

    root = GetRootPart()
    bodies = list(root.GetAllBodies())
    log("Imported bodies count: " + str(len(bodies)))
    if len(bodies) == 0:
        raise RuntimeError("No bodies imported from geometry!")

    total_vol = 0.0
    total_area = 0.0
    total_faces = 0
    g_xmin, g_ymin, g_zmin = 1e12, 1e12, 1e12
    g_xmax, g_ymax, g_zmax = -1e12, -1e12, -1e12
    for b in bodies:
        v = float(b.Shape.Volume)
        a = sum(float(fc.Area) for fc in b.Faces)
        bb = b.Shape.GetBoundingBox(Matrix.Identity)
        total_vol += v
        total_area += a
        total_faces += len(list(b.Faces))
        g_xmin = min(g_xmin, float(bb.MinCorner.X))
        g_ymin = min(g_ymin, float(bb.MinCorner.Y))
        g_zmin = min(g_zmin, float(bb.MinCorner.Z))
        g_xmax = max(g_xmax, float(bb.MaxCorner.X))
        g_ymax = max(g_ymax, float(bb.MaxCorner.Y))
        g_zmax = max(g_zmax, float(bb.MaxCorner.Z))

    Lx = g_xmax - g_xmin
    Ly = g_ymax - g_ymin
    Lz = g_zmax - g_zmin
    D_ref = max(Ly, Lz)
    half_model = bool(P.get("half_model", True))
    mode = P.get("mode", "auto_bbox")

    if mode == "inspect_only":
        if P.get("share_topology", False):
            try:
                ShareTopology.FindAndFix(FixMethod.Share)
                log("Applied ShareTopology.FindAndFix(Share).")
            except Exception as st_exc:
                log("ShareTopology note: " + repr(st_exc))

        geom_info = {
            "body_count": len(bodies),
            "face_count": total_faces,
            "raw_step_volume_m3": total_vol,
            "void_full_volume_m3": total_vol,
            "surface_area_m2": total_area,
            "mode": mode,
            "bbox": {
                "xmin": g_xmin, "xmax": g_xmax,
                "ymin": g_ymin, "ymax": g_ymax,
                "zmin": g_zmin, "zmax": g_zmax,
                "Lx": Lx, "Ly": Ly, "Lz": Lz,
            },
        }
        with codecs.open(GEOM_JSON, "w", "utf-8") as jf:
            jf.write(json.dumps(geom_info, indent=2))

        DocumentSave.Execute(OUT_PATH)
        log("Saved SCDOC to " + OUT_PATH)
        log("SC_DONE_OK")
    else:
        for b in bodies:
            b.SetName("model_solid")

        if mode == "explicit" and P.get("explicit_domain_box"):
            eb = P["explicit_domain_box"]
            dom_xmin = float(eb["xmin"])
            dom_ymin = float(eb["ymin"])
            dom_zmin = float(eb["zmin"])
            dom_xmax = float(eb["xmax"])
            dom_ymax = float(eb["ymax"])
            dom_zmax = float(eb["zmax"])
        else:
            mult = P.get("bbox_multipliers", {})
            up_L = float(mult.get("upstream_L", 3.0))
            dn_L = float(mult.get("downstream_L", 6.0))
            lat_D = float(mult.get("lateral_D", 12.0))
            vert_D = float(mult.get("vertical_D", 6.0))
            dom_xmin = round(g_xmin - up_L * Lx, 4)
            dom_xmax = round(g_xmax + dn_L * Lx, 4)
            dom_ymin = 0.0 if half_model else round(-lat_D * D_ref, 4)
            dom_ymax = round(lat_D * D_ref, 4)
            dom_zmin = round(g_zmin - vert_D * D_ref, 4)
            dom_zmax = round(g_zmax + vert_D * D_ref, 4)

        log("Fluid domain box: [%.3f, %.3f] x [%.3f, %.3f] x [%.3f, %.3f]" % (
            dom_xmin, dom_xmax, dom_ymin, dom_ymax, dom_zmin, dom_zmax
        ))

        before_ids = set(id(b) for b in root.GetAllBodies())
        p1 = Point.Create(dom_xmin, dom_ymin, dom_zmin)
        p2 = Point.Create(dom_xmax, dom_ymax, dom_zmax)
        res_fluid = BlockBody.Create(p1, p2, ExtrudeType.ForceIndependent)
        after_bodies = [b for b in root.GetAllBodies() if id(b) not in before_ids]
        if hasattr(res_fluid, "CreatedBodies") and res_fluid.CreatedBodies and len(list(res_fluid.CreatedBodies)) > 0:
            fluid_body = list(res_fluid.CreatedBodies)[0]
        elif len(after_bodies) == 1:
            fluid_body = after_bodies[0]
        else:
            raise RuntimeError("Could not identify created fluid_domain body")

        fluid_name = P.get("fluid_body_name", "fluid_domain")
        fluid_body.SetName(fluid_name)
        box_vol = float(fluid_body.Shape.Volume)
        log("Created %s box: vol=%.4f" % (fluid_name, box_vol))

        cutter_faces = []
        for ab in bodies:
            cutter_faces.extend(list(ab.Faces))

        log("Splitting %s by %d cutter faces..." % (fluid_name, len(cutter_faces)))
        SplitBody.ByCutter(
            BodySelection.Create(fluid_body),
            FaceSelection.Create(cutter_faces),
            False
        )

        all_now = list(root.GetAllBodies())
        log("Bodies after SplitBody.ByCutter: %d" % len(all_now))
        # Pick the largest-volume body as the kept outer fluid domain
        kept_fluid = max(all_now, key=lambda b: float(b.Shape.Volume))
        to_delete = [b for b in all_now if id(b) != id(kept_fluid)]

        if len(to_delete) > 0:
            Delete.Execute(BodySelection.Create(to_delete))
        kept_fluid.SetName(fluid_name)
        fluid_vol_after = float(kept_fluid.Shape.Volume)
        void_vol = box_vol - fluid_vol_after
        full_void_vol = (2.0 * void_vol) if half_model else void_vol
        log("Fluid volume after cut: %.4f (removed void=%.4f, full_equiv=%.4f m3)" % (
            fluid_vol_after, void_vol, full_void_vol
        ))

        geom_info = {
            "body_count": len(bodies),
            "face_count": total_faces,
            "raw_step_volume_m3": total_vol,
            "void_full_volume_m3": full_void_vol,
            "surface_area_m2": total_area,
            "half_model": half_model,
            "domain_box": {
                "xmin": dom_xmin, "xmax": dom_xmax,
                "ymin": dom_ymin, "ymax": dom_ymax,
                "zmin": dom_zmin, "zmax": dom_zmax,
            },
            "bbox": {
                "xmin": g_xmin, "xmax": g_xmax,
                "ymin": g_ymin, "ymax": g_ymax,
                "zmin": g_zmin, "zmax": g_zmax,
                "Lx": Lx, "Ly": Ly, "Lz": Lz,
            },
        }
        with codecs.open(GEOM_JSON, "w", "utf-8") as jf:
            jf.write(json.dumps(geom_info, indent=2))

        # Wake refinement BOI body
        if mode == "explicit" and P.get("explicit_boi_box"):
            bb_boi = P["explicit_boi_box"]
            bx1, by1, bz1 = float(bb_boi["xmin"]), float(bb_boi["ymin"]), float(bb_boi["zmin"])
            bx2, by2, bz2 = float(bb_boi["xmax"]), float(bb_boi["ymax"]), float(bb_boi["zmax"])
        else:
            mult = P.get("bbox_multipliers", {})
            w_up = float(mult.get("wake_upstream_L", 0.28))
            w_dn = float(mult.get("wake_downstream_L", 1.9))
            w_lat = float(mult.get("wake_lateral_D", 1.4))
            w_vert = float(mult.get("wake_vertical_D", 0.7))
            bx1 = round(g_xmin - w_up * Lx, 4)
            bx2 = round(g_xmax + w_dn * Lx, 4)
            by1 = -0.5 if half_model else round(-w_lat * D_ref, 4)
            by2 = round(w_lat * D_ref, 4)
            bz1 = round(g_zmin - w_vert * D_ref, 4)
            bz2 = round(g_zmax + w_vert * D_ref, 4)

        before_ids2 = set(id(b) for b in root.GetAllBodies())
        bp1 = Point.Create(bx1, by1, bz1)
        bp2 = Point.Create(bx2, by2, bz2)
        res_boi = BlockBody.Create(bp1, bp2, ExtrudeType.ForceIndependent)
        after_boi = [b for b in root.GetAllBodies() if id(b) not in before_ids2]
        if hasattr(res_boi, "CreatedBodies") and res_boi.CreatedBodies and len(list(res_boi.CreatedBodies)) > 0:
            boi_body = list(res_boi.CreatedBodies)[0]
        elif len(after_boi) == 1:
            boi_body = after_boi[0]
        else:
            raise RuntimeError("Could not identify boi_wake body")
        boi_name = P.get("boi_name", "boi_wake")
        boi_body.SetName(boi_name)
        log("Created %s: vol=%.4f" % (boi_name, float(boi_body.Shape.Volume)))

        # Classify kept_fluid faces into Named Selections
        tol = float(P.get("symmetry_plane_tol", 0.05))
        wall_name = P.get("wall_name", "airship_wall")
        groups = {
            "inlet": [],
            "outlet": [],
            "farfield": [],
            wall_name: [],
        }
        if half_model:
            groups["symmetry"] = []

        for fc in kept_fluid.Faces:
            bb = fc.Shape.GetBoundingBox(Matrix.Identity)
            xmin, xmax = float(bb.MinCorner.X), float(bb.MaxCorner.X)
            ymin, ymax = float(bb.MinCorner.Y), float(bb.MaxCorner.Y)
            zmin, zmax = float(bb.MinCorner.Z), float(bb.MaxCorner.Z)
            if abs(xmin - dom_xmin) < tol and abs(xmax - dom_xmin) < tol:
                groups["inlet"].append(fc)
            elif abs(xmin - dom_xmax) < tol and abs(xmax - dom_xmax) < tol:
                groups["outlet"].append(fc)
            elif half_model and abs(ymin - dom_ymin) < tol and abs(ymax - dom_ymin) < tol:
                groups["symmetry"].append(fc)
            elif (abs(ymax - dom_ymax) < tol and abs(ymin - dom_ymax) < tol) or \
                 ((not half_model) and abs(ymin - dom_ymin) < tol and abs(ymax - dom_ymin) < tol) or \
                 (abs(zmin - dom_zmin) < tol and abs(zmax - dom_zmin) < tol) or \
                 (abs(zmin - dom_zmax) < tol and abs(zmax - dom_zmax) < tol):
                groups["farfield"].append(fc)
            else:
                groups[wall_name].append(fc)

        counts = {k: len(v) for k, v in groups.items()}
        log("Face classification counts: " + json.dumps(counts))

        assert counts["inlet"] == 1, "Expected 1 inlet face, got " + str(counts["inlet"])
        assert counts["outlet"] == 1, "Expected 1 outlet face, got " + str(counts["outlet"])
        if half_model:
            assert counts["symmetry"] == 1, "Expected 1 symmetry face, got " + str(counts["symmetry"])
            assert counts["farfield"] == 3, "Expected 3 farfield faces, got " + str(counts["farfield"])
        else:
            assert counts["farfield"] == 4, "Expected 4 farfield faces, got " + str(counts["farfield"])
        assert counts[wall_name] >= 1, "Expected >=1 wall faces, got " + str(counts[wall_name])

        for name, fcs in groups.items():
            if len(fcs) == 0:
                continue
            sel = FaceSelection.Create(fcs)
            res_ns = NamedSelection.Create(sel, Selection.Empty())
            res_ns.CreatedNamedSelection.SetName(name)
            log("Created NamedSelection: %s (%d faces)" % (name, len(fcs)))

        DocumentSave.Execute(OUT_PATH)
        log("Saved SCDOC to " + OUT_PATH)
        log("SC_DONE_OK")

except Exception as exc:
    log("ERROR: " + repr(exc))
    log(traceback.format_exc())
'''


def render_spaceclaim_script(params_path: Path) -> str:
    """Render SpaceClaim IronPython 2.7 script referencing params_path."""
    return _SPACECLAIM_TEMPLATE.replace("__PARAMS_PATH__", json.dumps(str(params_path)))
