import json
import math
import sys
from pathlib import Path

from OCP.Bnd import Bnd_Box
from OCP.BRep import BRep_Tool
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp
from OCP.GProp import GProp_GProps
from OCP.IFSelect import IFSelect_RetDone
from OCP.STEPControl import STEPControl_Reader
from OCP.TopAbs import TopAbs_FACE, TopAbs_SHELL, TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer


def iter_shapes(shape, kind, avoid=None):
    ex = (
        TopExp_Explorer(shape, kind)
        if avoid is None
        else TopExp_Explorer(shape, kind, avoid)
    )
    while ex.More():
        yield ex.Current()
        ex.Next()


def read(path):
    reader = STEPControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_RetDone or reader.TransferRoots() < 1:
        raise ValueError("STEP import failed")
    shape = reader.OneShape()
    if shape.IsNull():
        raise ValueError("Empty STEP shape")
    return shape


def bbox(s):
    b = Bnd_Box()
    BRepBndLib.AddOptimal_s(s, b, False, False)
    return [round(n, 5) for n in (*b.CornerMin().Coord(), *b.CornerMax().Coord())]


def stats(s):
    c = BRepCheck_Analyzer(s)
    return {
        "valid": c.IsValid(),
        "solids": sum(1 for _ in iter_shapes(s, TopAbs_SOLID)),
        "shells_outside_solids": sum(
            1 for _ in iter_shapes(s, TopAbs_SHELL, TopAbs_SOLID)
        ),
        "faces": sum(1 for _ in iter_shapes(s, TopAbs_FACE)),
        "invalid_faces": sum(not c.IsValid(f) for f in iter_shapes(s, TopAbs_FACE)),
        "bounds_mm": bbox(s),
    }


def solid_properties(shape):
    if not BRepCheck_Analyzer(shape).IsValid():
        raise ValueError("Invalid STEP topology; validate or repair the model first.")
    if next(iter_shapes(shape, TopAbs_FACE, TopAbs_SOLID), None) is not None:
        raise ValueError("Free faces are not solids. Extract the closed solids first.")
    volumes = []
    areas = []
    moments = [[], [], []]
    for solid in iter_shapes(shape, TopAbs_SOLID):
        if not all(BRep_Tool.IsClosed_s(shell) for shell in iter_shapes(solid, TopAbs_SHELL)):
            raise ValueError("Cannot measure a solid with an open shell.")
        volume = GProp_GProps()
        surface = GProp_GProps()
        BRepGProp.VolumeProperties_s(solid, volume, 1e-9, True, False)
        BRepGProp.SurfaceProperties_s(solid, surface, 1e-9, False)
        size = volume.Mass()
        area = surface.Mass()
        center = volume.CentreOfMass().Coord()
        if size <= 0 or area <= 0 or not all(math.isfinite(number) for number in (size, area, *center)):
            raise ValueError("Invalid volume, area or centroid.")
        volumes.append(size)
        areas.append(area)
        for axis, position in zip(moments, center):
            axis.append(position * size)
    if not volumes:
        raise ValueError("No closed solids in this STEP file.")
    total = math.fsum(volumes)
    return {
        "solids": len(volumes),
        "volume_mm3": total,
        "surface_area_mm2": math.fsum(areas),
        "centroid_mm": [math.fsum(axis) / total for axis in moments],
        "basis": "Sum over solid occurrences, not a union. Overlaps and mating faces are counted per solid.",
    }


if __name__ == "__main__":
    path = Path(sys.argv[1]).resolve()
    operation = solid_properties if sys.argv[2:] == ["--properties"] else stats
    print(
        "__OCC_RESULT__" + json.dumps(dict(path=str(path), **operation(read(path))), allow_nan=False),
        flush=True,
    )
