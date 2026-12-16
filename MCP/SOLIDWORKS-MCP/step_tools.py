"""Flat STEP part index and graph-preserving extraction. No SOLIDWORKS launch."""

from __future__ import annotations

import collections
import datetime
import functools
import json
import math
import re
import subprocess
import sys
from pathlib import Path

_BODY = {
    b"MANIFOLD_SOLID_BREP": "solid",
    b"BREP_WITH_VOIDS": "solid",
    b"SHELL_BASED_SURFACE_MODEL": "surface",
}
_QUOTE = re.compile(rb"'(?:[^']|'')*'|/\*.*?\*/", re.DOTALL)
_REF = re.compile(rb"#(\d+)")
_NAME = re.compile(rb"\(\s*'((?:[^']|'')*)'")
_X = re.compile(r"\\X([24])\\([A-Fa-f0-9]+)\\X0\\")


def _unescape(b):
    s = (
        b.replace(b"''", b"'")
        .replace(b"\r", b"")
        .replace(b"\n", b"")
        .decode("utf-8", "replace")
    )
    return _X.sub(
        lambda m: (
            bytes.fromhex(m[2]).decode(
                "utf-16-be" if m[1] == "2" else "utf-32-be", "replace"
            )
            if len(m[2]) % 2 == 0
            else m[0]
        ),
        s,
    )


def _label(r):
    m = _NAME.search(r)
    return _unescape(m[1]) if m else ""


def _refs(r):
    if b"'" in r or b"/*" in r:
        r = _QUOTE.sub(b"", r)
    return [int(v) for v in _REF.findall(r)]


def _list(ns):
    return b",\n".join(
        b",".join(b"#%d" % n for n in ns[i : i + 8]) for i in range(0, len(ns), 8)
    )


def _path(path):
    p = Path(path).expanduser().resolve()
    if p.suffix.lower() not in {".step", ".stp"}:
        raise ValueError("Expected a .step or .stp file")
    return p


def _records(raw):
    # Tokenize delimiters separately so a quoted semicolon or comment never cuts a record.
    start = 0
    prefix = re.compile(rb"\s*#(\d+)\s*=\s*")
    for m in re.finditer(rb"'(?:[^']|'')*'|/\*.*?\*/|;", raw, re.DOTALL):
        if m[0] == b";":
            first = prefix.match(raw, start)
            if first:
                yield int(first[1]), raw[first.end() : m.start()].strip()
            start = m.end()
        elif raw[m.start()] == 47 and not raw[start : m.start()].strip():
            start = m.end()


class FlatStep:
    def __init__(self, path):
        self.path = _path(path)
        raw = self.path.read_bytes()
        if b"ISO-10303-21;" not in raw[:200] or b"END-ISO-10303-21;" not in raw[-2048:]:
            raise ValueError("Incomplete or unsupported STEP Part 21 file")
        self.records = dict(_records(raw))
        self.bodies = {}
        self.layers = collections.defaultdict(list)
        self.contexts = []
        self.assembly = False
        self.product_count = 0
        for i, r in self.records.items():
            if r.startswith(
                (
                    b"MANIFOLD_SOLID_BREP",
                    b"BREP_WITH_VOIDS",
                    b"SHELL_BASED_SURFACE_MODEL",
                )
            ):
                k = r.partition(b"(")[0].strip()
                if k in _BODY:
                    self.bodies[i] = _BODY[k]
            elif r.startswith(b"PRESENTATION_LAYER_ASSIGNMENT"):
                label = _label(r)
                for j in _refs(r):
                    self.layers[j].append(label)
            elif (
                r.startswith(b"(")
                and b"GEOMETRIC_REPRESENTATION_CONTEXT" in r
                and re.search(rb"GEOMETRIC_REPRESENTATION_CONTEXT\s*\(\s*3\s*\)", r)
            ):
                self.contexts.append(i)
            elif r.startswith(
                (
                    b"NEXT_ASSEMBLY_USAGE_OCCURRENCE",
                    b"MAPPED_ITEM",
                    b"CONTEXT_DEPENDENT_SHAPE_REPRESENTATION",
                )
            ) or (
                r.startswith(b"(")
                and b"REPRESENTATION_RELATIONSHIP_WITH_TRANSFORMATION" in r
            ):
                self.assembly = True
            elif r.startswith(b"PRODUCT("):
                self.product_count += 1
        if not self.records:
            raise ValueError("No STEP entities found")

    def bounds_hint(self, idx):
        """Envelope of edge vertices and spline control points, in original file units."""
        stack = [idx]
        seen = set()
        pts = []
        while stack:
            i = stack.pop()
            if i in seen:
                continue
            seen.add(i)
            r = self.records[i]
            if r.startswith(b"CARTESIAN_POINT"):
                coords = r[r.rfind(b"(") + 1 :].split(b")")[0].split(b",")
                if len(coords) == 3:
                    pts.append(tuple(map(float, coords)))
            elif r.startswith((b"ADVANCED_FACE", b"FACE_SURFACE")):
                stack.extend(_refs(r)[:-1])
            elif r.startswith(
                (
                    b"AXIS",
                    b"DIRECTION",
                    b"PCURVE",
                    b"PLANE",
                    b"VECTOR",
                    b"CYLINDRICAL_SURFACE",
                )
            ):
                continue
            elif r.startswith((b"SURFACE_CURVE", b"SEAM_CURVE")):
                stack.extend(_refs(r)[:1])
            else:
                stack.extend(_refs(r))
        if pts:
            return [round(v, 5) for v in (*map(min, zip(*pts)), *map(max, zip(*pts)))]

    def inspect(self, start, limit, kind):
        if (
            kind not in ("all", "solid", "surface")
            or start < 0
            or not 1 <= limit <= 500
        ):
            raise ValueError("Use all/solid/surface, start >= 0, limit 1..500")
        ids = [i for i, k in self.bodies.items() if kind == "all" or k == kind]
        layers = collections.Counter(
            n for i in self.bodies for n in self.layers.get(i, [])
        )
        return {
            "path": str(self.path),
            "counts": dict(collections.Counter(self.bodies.values())),
            "layers": dict(layers),
            "matched": len(ids),
            "start": start,
            "flat_extraction_supported": self.supported,
            "bounds_note": "Edge and spline control points only, approximate, in original file units. Assembly coordinates are local.",
            "items": [
                {
                    "id": i,
                    "kind": self.bodies[i],
                    "name": _label(self.records[i]),
                    "layers": self.layers.get(i, []),
                    "bounds_hint": self.bounds_hint(i),
                }
                for i in ids[start : start + limit]
            ],
        }

    @property
    def supported(self):
        return (
            bool(self.bodies)
            and not self.assembly
            and self.product_count == 1
            and len(self.contexts) == 1
        )

    def extract(self, ids, output, title="STEP subset", groups=None):
        out = _path(output)
        if not self.supported:
            raise ValueError(
                "Extraction requires one flat part with one 3D context and no instance transforms."
            )
        if not ids or any(type(i) is not int or i not in self.bodies for i in ids):
            raise ValueError("Select one or more existing solid or surface IDs")
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate IDs")
        if out == self.path or out.exists():
            raise FileExistsError(f"Refusing to overwrite {out}")
        ctx = self.contexts[0]
        todo = list(ids) + [ctx]
        keep = set()
        while todo:
            i = todo.pop()
            if i in keep:
                continue
            if i not in self.records:
                raise ValueError(f"Dangling reference #{i}")
            keep.add(i)
            todo.extend(_refs(self.records[i]))
        if keep.intersection(self.bodies) != set(ids):
            raise ValueError("Body references another unselected object")
        top = max(self.records) + 1
        extra = []

        def add(s):
            key = top + len(extra)
            extra.append(b"#%d=" % key + s + b";\n")
            return key

        title = title.encode("ascii").replace(b"'", b"''")
        ac = add(b"APPLICATION_CONTEXT('automotive design')")
        add(
            b"APPLICATION_PROTOCOL_DEFINITION('international standard','automotive_design',2000,#%d)"
            % ac
        )
        pc = add(b"PRODUCT_CONTEXT('',#%d,'mechanical')" % ac)
        p = add(b"PRODUCT('%s','%s','',(#%d))" % (title, title, pc))
        form = add(b"PRODUCT_DEFINITION_FORMATION('','',#%d)" % p)
        dc = add(b"PRODUCT_DEFINITION_CONTEXT('part definition',#%d,'design')" % ac)
        pd = add(b"PRODUCT_DEFINITION('design','',#%d,#%d)" % (form, dc))
        ps = add(b"PRODUCT_DEFINITION_SHAPE('','',#%d)" % pd)
        org = add(b"CARTESIAN_POINT('',(0.,0.,0.))")
        z = add(b"DIRECTION('',(0.,0.,1.))")
        x = add(b"DIRECTION('',(1.,0.,0.))")
        ax = add(b"AXIS2_PLACEMENT_3D('',#%d,#%d,#%d)" % (org, z, x))

        def shape_rep(label, items, axes):
            rep = add(
                b"SHAPE_REPRESENTATION('%s',(%s),#%d)" % (label, _list(axes), ctx)
            )
            for kind, typ in [
                ("solid", b"ADVANCED_BREP_SHAPE_REPRESENTATION"),
                ("surface", b"MANIFOLD_SURFACE_SHAPE_REPRESENTATION"),
            ]:
                subset = [i for i in items if self.bodies[i] == kind]
                if subset:
                    geom = add(typ + b"('',(%s),#%d)" % (_list([ax] + subset), ctx))
                    add(
                        b"SHAPE_REPRESENTATION_RELATIONSHIP('','',#%d,#%d)"
                        % (rep, geom)
                    )
            return rep

        if groups:
            if sorted(ids) != sorted(i for members in groups.values() for i in members):
                raise ValueError("Component IDs must partition the selection")
            axes = [
                add(b"AXIS2_PLACEMENT_3D('',#%d,#%d,#%d)" % (org, z, x)) for _ in groups
            ]
            root = shape_rep(title, [], [ax] + axes)
            for index, (name, members) in enumerate(groups.items()):
                if not members or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name):
                    raise ValueError(
                        "Use nonempty groups and simple ASCII names (letters, digits, _ or -)"
                    )
                label = name.encode("ascii")
                prod = add(b"PRODUCT('%s','%s','',(#%d))" % (label, label, pc))
                frm = add(b"PRODUCT_DEFINITION_FORMATION('','',#%d)" % prod)
                child = add(b"PRODUCT_DEFINITION('design','',#%d,#%d)" % (frm, dc))
                child_ps = add(b"PRODUCT_DEFINITION_SHAPE('','',#%d)" % child)
                child_rep = shape_rep(label, members, [ax])
                add(b"SHAPE_DEFINITION_REPRESENTATION(#%d,#%d)" % (child_ps, child_rep))
                usage = add(
                    b"NEXT_ASSEMBLY_USAGE_OCCURRENCE('%d','%s','',#%d,#%d,$)"
                    % (index + 1, label, pd, child)
                )
                usage_shape = add(
                    b"PRODUCT_DEFINITION_SHAPE('Placement','',#%d)" % usage
                )
                trans = add(
                    b"ITEM_DEFINED_TRANSFORMATION('','',#%d,#%d)" % (ax, axes[index])
                )
                link = add(
                    b"(REPRESENTATION_RELATIONSHIP('','',#%d,#%d) REPRESENTATION_RELATIONSHIP_WITH_TRANSFORMATION(#%d) SHAPE_REPRESENTATION_RELATIONSHIP())"
                    % (child_rep, root, trans)
                )
                add(
                    b"CONTEXT_DEPENDENT_SHAPE_REPRESENTATION(#%d,#%d)"
                    % (link, usage_shape)
                )
        else:
            root = shape_rep(title, ids, [ax])
        add(b"SHAPE_DEFINITION_REPRESENTATION(#%d,#%d)" % (ps, root))
        by_layer = collections.defaultdict(list)
        for i in ids:
            for name in self.layers.get(i, []):
                by_layer[name].append(i)
        for name, items in by_layer.items():
            tag = (
                b"\\X2\\" + name.encode("utf-16-be").hex().upper().encode() + b"\\X0\\"
            )
            add(b"PRESENTATION_LAYER_ASSIGNMENT('%s','',(%s))" % (tag, _list(items)))
        timestamp = datetime.datetime.now().isoformat(timespec="seconds").encode()
        head = (
            b"ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('Exact selected geometry'),'2;1');\n"
            b"FILE_NAME('%s','%s',(''),(''),'solidwork-mcp','STEP selection','');\n"
            b"FILE_SCHEMA(('AUTOMOTIVE_DESIGN'));\nENDSEC;\nDATA;\n"
            % (title, timestamp)
        )
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("xb") as f:
            f.write(head)
            f.writelines(extra)
            f.writelines(b"#%d=" % i + self.records[i] + b";\n" for i in sorted(keep))
            f.write(b"ENDSEC;\nEND-ISO-10303-21;\n")
        return {
            "output": str(out),
            "counts": dict(collections.Counter(self.bodies[i] for i in ids)),
            "entities": len(keep) + len(extra),
            "bytes": out.stat().st_size,
            "layers": {k: len(v) for k, v in by_layer.items()},
        }


@functools.lru_cache(maxsize=1)
def _get(path, mtime_ns, size):
    return FlatStep(path)


def _load(path):
    p = _path(path)
    st = p.stat()
    return _get(str(p), st.st_mtime_ns, st.st_size)


def inspect_step(path: str, start: int = 0, limit: int = 50, kind: str = "all") -> dict:
    return _load(path).inspect(start, limit, kind)


def extract_step(path: str, ids: list[int], output: str) -> dict:
    return _load(path).extract(ids, output)


def validate_step(path: str) -> dict:
    return _run_occ(path)


def mass_properties(path: str, density_kg_m3: float | None = None) -> dict:
    if density_kg_m3 is not None and (
        not math.isfinite(density_kg_m3) or density_kg_m3 <= 0
    ):
        raise ValueError("Supply a finite positive uniform density in kg/m³.")
    result = _run_occ(path, "--properties")
    result["density_kg_m3"] = density_kg_m3
    result["mass_kg"] = None
    if density_kg_m3 is not None:
        mass = result["volume_mm3"] * 1e-9 * density_kg_m3
        if not math.isfinite(mass) or mass <= 0:
            raise ValueError("Computed mass outside numeric range.")
        result["mass_kg"] = mass
    return result


def _run_occ(path: str, *options: str) -> dict:
    p = _path(path)
    result = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            str(Path(__file__).with_name("occ_check.py")),
            str(p),
            *options,
        ],
        check=False,
        capture_output=True,
        timeout=600,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode:
        raise RuntimeError(
            result.stderr.decode("utf8", "replace")[-1200:]
            or f"Open Cascade exited {result.returncode}"
        )
    return json.loads(result.stdout.split(b"__OCC_RESULT__")[-1])


def layer_members(path: str, layer: str) -> dict:
    part = _load(path)
    ids = [i for i in part.bodies if layer in part.layers.get(i, [])]
    return {
        "layer": layer,
        "counts": dict(collections.Counter(part.bodies[i] for i in ids)),
        "ids": ids,
    }


def extract_assembly(path: str, groups: dict[str, list[int]], output: str) -> dict:
    if not groups or len({k.casefold() for k in groups}) != len(groups):
        raise ValueError("Use distinct component names")
    ids = [i for members in groups.values() for i in members]
    title = (
        re.sub("[^a-zA-Z0-9_-]+", "_", Path(output).stem)[:64].strip("_") or "Selection"
    )
    return _load(path).extract(ids, output, title, groups)
