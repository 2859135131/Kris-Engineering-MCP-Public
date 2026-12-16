"""基于 Everything3D 2.10 和 APS /A3B 目录构建并校验原生管道组件。"""

from __future__ import annotations

import math
import re
from functools import lru_cache
from pathlib import Path

import e3d

Point = list[float]
BASE_SIZES = (50, 100)

# 每项依次记录：原生 GTYPE、各管径对应的 A3B 规格项、放置方式。
# 法兰和垫片按完整连接组件创建，使两侧端面都具有兼容的配对件。
INLINE = {
    "flanged_joint": (None, {50: None, 100: None}, "flanged"),
    "valve": ("VALV", {50: "AD50", 100: "VG100"}, "flanged"),
    "filter": ("FILT", {50: "FY50", 100: "FY100"}, "flanged"),
    "instrument": ("INST", {50: "OP50", 100: "OP100"}, "flanged"),
    "piping_component": ("PCOM", {50: "A0MSBDC:50", 100: "A0MSBDC:100"}, "flanged"),
    "weld": ("WELD", {50: "50WELFFWW", 100: "100WELFFWW"}, "direct"),
    "coupling": ("COUP", {50: "CF50"}, "direct"),
    "fixed_tube": ("FTUB", {50: "NPA50"}, "direct"),
    "support_attachment": ("ATTA", {50: "ATT50", 100: "ATT100"}, "attachment"),
}

TAIL = {
    "cap": ("CAP", {50: "KD50", 100: "KC100"}, False),
    "blind_flange": ("FBLI", {50: "BFRF:50", 100: "BFRF:100"}, True),
    "closure": ("CLOS", {15: "KM15", 20: "KM20"}, False),
}

CATALOGUE_PML = """VAR !spcos COLL ALL SPCO FOR /A3B
do !ref values !spcos
  !sp = !ref.dbref()
  !cat = !sp.catref
  if (not !cat.badref()) then
    !gtype = !cat.gtype
    !name = !sp.name
    $p MCP_CAT $!gtype $!name
  endif
enddo
"""


@lru_cache(maxsize=1)
def catalogue() -> dict[str, str]:
    content, _ = e3d.run(CATALOGUE_PML)
    return {name: kind for kind, name in re.findall(r"^MCP_CAT ([A-Z]+) (/A3B/[A-Z0-9_.:/-]+)$", content, re.M)}


def list_catalogue(element_type: str | None, offset: int, limit: int) -> dict:
    entries = catalogue()
    counts = {k: sum(v == k for v in entries.values()) for k in sorted(set(entries.values()))}
    if element_type is None:
        return {"spec": e3d.SPEC, "counts_by_native_type": counts}
    kind = element_type.upper()
    if kind not in counts:
        raise e3d.E3DError(f"Unknown catalogue type {kind}; available types: {', '.join(counts)}")
    matches = sorted(name for name, typ in entries.items() if typ == kind)
    return {"spec": e3d.SPEC, "native_type": kind, "total": len(matches), "offset": offset, "items": matches[offset:offset + limit]}


def catalogue_item_details(item: str) -> dict:
    """从 SPCO 的 CATREF 读取点集，按实有编号解析 P-point。"""
    item = item.upper()
    if not re.fullmatch(r"/A3B/[A-Z0-9_.:/-]+", item) or item not in catalogue():
        raise e3d.E3DError("请从 e3d_list_catalogue 中选择实际存在的 /A3B 规格项。")
    raw, log = e3d.run(f"""{item}
Q CATREF
Q GTYPE OF CATREF
Q DETREF
Q MATXT
Q RTEX OF DETREF
HANDLE ANY
ENDHANDLE
Q BLTREF
!mcpPoints = !!CE.catref.ptref.mem
do !mcpPoint values !mcpPoints
  !mcpNumber = !mcpPoint.number
  $p MCP_PPOINT $!mcpNumber
  Q P$!mcpNumber BORE
  HANDLE ANY
  ENDHANDLE
  Q P$!mcpNumber CONN
  HANDLE ANY
  ENDHANDLE
  Q P$!mcpNumber POS
  HANDLE ANY
  ENDHANDLE
  Q P$!mcpNumber DIR
  HANDLE ANY
  ENDHANDLE
  Q P$!mcpNumber WALL
  HANDLE ANY
  ENDHANDLE
enddo
""")
    header, *points = raw.split("\nMCP_PPOINT ")
    ports = []
    for point in points:
        number, block = point.split("\n", 1)
        index = int(number)
        port = {"number": index}
        for native, key in {
            "Ppbore": "nominal_bore", "Ppconnect": "connection_type", "Pposition": "catalogue_position",
            "Pdirection": "catalogue_direction", "PWallthickness": "catalogue_wall_thickness",
        }.items():
            match = re.search(rf"^{native} (.+)$", block, re.M | re.I)
            port[key] = match[1] if match else None
        conn = port["connection_type"]
        port["role"] = "connection" if 1 <= index <= 10 and conn and conn.upper() not in {"NULL", "ATT", "UNSET"} else "reference"
        ports.append(port)
    data = {k.lower(): v for k, v in re.findall(r"^(Catref|Gtype|Detref|Matxt|Rtext|Bltref) (.+)$", header, re.M)}
    return {"item": item, "spec": e3d.SPEC, **data, "p_points": ports, "log": str(log),
            "usage": "位置和方向采用目录坐标。设计中的 Arrive/Leave 取决于管件朝向及 FLIP。连接兼容性由项目 COCO 与原生 CHECK 判断。"}


def allowed_size(dn: int, sizes=BASE_SIZES) -> None:
    if dn not in sizes:
        raise e3d.E3DError(f"Supported nominal sizes for this operation: {', '.join(map(str, sizes))} mm.")


def segment(start: Point, end: Point):
    return e3d.route(start, end)


def station(start: Point, middle: Point, end: Point):
    a, b, head, tail, _ = segment(start, end)
    _, m, head1, _, _ = segment(start, middle)
    _, _, head2, _, _ = segment(middle, end)
    if head != head1 or head != head2:
        raise e3d.E3DError("Fitting position must be between the pipe endpoints and on the same centreline.")
    return a, m, b, head, tail


def ortho(first: str, second: str) -> bool:
    return not any(first in pair and second in pair for pair in ("EW", "NS", "UD"))


def start_pipe(name: str, start: Point, end: Point, head: str, tail: str, dn: int, tail_dn: int | None = None) -> str:
    return e3d.create_pipe_commands(name) + e3d.create_branch_commands(name + "-B1", start, end, head, tail, dn, tail_dn or dn)


def placed(kind: str, item: str | None, at: Point | None, *, orient: str = "ORI", setup: str = "", label: str = "", select_tube: bool = False) -> str:
    # 此命令生成器只接收可信常量、受限的目录标识或已校验的 ENU 坐标。
    select = f"SPREF /A3B/{item}" if item else "SEL WITH ANGLE 90"
    place = f"POS {e3d.position(at)} WRT /*" if at is not None else "CONN"
    return "\n".join(filter(None, [f"NEW {kind} {label}".rstrip(), select, setup, orient, place, "SEL TUBE" if select_tube else ""])) + "\n"


def flange_start(dn: int, at: Point) -> str:
    return placed("FLAN", f"FWD{dn}", at, setup="FLIP") + placed("GASK", f"GC{dn}", None, orient="")


def read_commands(pipe: str) -> str:
    return f"""{pipe}
if (!!CE.type neq 'PIPE' or !!CE.owner.name neq '{e3d.ZONE}' or !!CE.owner.owner.name neq '{e3d.SITE}' or !!CE.dbname neq '{e3d.DATABASE}') then
  return error 1 'Pipe is outside the APS MCP sandbox'
endif
!pipe = !!CE
$p MCP_ASSEMBLY
Q REF
do !branch values !pipe.mem
  !!CE = !branch
  $p MCP_BRANCH_DATA
  Q NAME
  Q REF
  Q HPOS WRT /*
  Q TPOS WRT /*
  Q HDIR
  Q TDIR
  Q HBOR
  Q TBOR
  Q HREF
  Q TREF
  Q PSPE
  Q HSTU
  Q TULE
  do !part values !branch.mem
    !!CE = !part
    $p MCP_PART_DATA
    Q NAME
    Q REF
    Q TYPE
    Q SPREF
    Q POS WRT /*
    if (!!CE.type neq 'ATTA') then
      Q APOS WRT /*
      Q LPOS WRT /*
    endif
    if (!!CE.type eq 'BEND') then
      Q RADI
      Q NCUTS
    endif
  enddo
enddo
{pipe}
$p MCP_DATACON
CHECK CE
"""


def report(pipe: str, raw: str, log: Path) -> dict:
    def field(block: str, key: str) -> str:
        return e3d.read_field(block, rf"^{key}[^\S\n]+([^\n]+)$", log).strip()

    def distance(block: str, key: str) -> float:
        return float(e3d.read_field(block, rf"^{key}\s+({e3d.NUM})\s*mm", log))

    header, check = raw.split("\nMCP_DATACON\n", 1)
    _, _, header = header.partition("\nMCP_ASSEMBLY\n")
    main, *branches = header.split("\nMCP_BRANCH_DATA\n")
    result = {"project": "APS", "zone": e3d.ZONE, "pipe": pipe, "pipe_ref": field(main, "Ref"), "branches": [], "log": str(log)}
    for data in branches:
        branch, *parts = data.split("\nMCP_PART_DATA\n")
        entry = {
            "name": field(branch, "Name"), "ref": field(branch, "Ref"), "spec": field(branch, "Pspec"),
            "start_mm": e3d.read_position(branch, "Hposition", log), "end_mm": e3d.read_position(branch, "Tposition", log),
            "head_direction": field(branch, "Hdirection"), "tail_direction": field(branch, "Tdirection"),
            "head_dn": distance(branch, "Hbore"), "tail_dn": distance(branch, "Tbore"), "tube_length_mm": distance(branch, "Tulength"),
            "head_connection": field(branch, "Href"), "tail_connection": field(branch, "Tref"),
            "head_tube_catalogue_item": field(branch, "Hstube"), "components": [],
        }
        for block in parts:
            part = {"name": field(block, "Name"), "ref": field(block, "Ref"), "type": field(block, "Type"),
                    "catalogue_item": field(block, "Spref"), "position_mm": e3d.read_position(block, "Position", log)}
            if part["type"] != "ATTA":
                part |= {"arrive_mm": e3d.read_position(block, "Aposition", log), "leave_mm": e3d.read_position(block, "Lposition", log)}
            if part["type"] == "BEND":
                part["radius_mm"] = distance(block, "Radius")
            entry["components"].append(part)
        result["branches"].append(entry)
    result["branches"].sort(key=lambda branch: branch["name"])
    result["datacon_passed"] = "NO DATA INCONSISTENCIES" in check
    result["datacon_messages"] = [line.strip() for line in check.splitlines() if re.match(r"\s*[A-Z]\d{3}\s", line)]
    return result


def read(name: str) -> dict:
    pipe = e3d.pipe_name(name)
    return report(pipe, *e3d.run(read_commands(pipe))) | {"status": "persisted"}


def complete(pipe: str, body: str, dry_run: bool, min_straight_mm: float | None = None) -> dict:
    query = read_commands(pipe)
    # 不带数组的 CHECK 输出可读报告；带数组时将诊断代码返回给 PML。
    # C540（代码 103）仅提示直管分支没有显式管件，可以保留该提示。
    guard = """CHECK CE !mcpBad !mcpCodes
do !mcpCode values !mcpCodes
  if (!mcpCode.trim() neq '103') then
    return error 1 'E3D Data Consistency Check failed; inspect the report above. Changes not saved.'
  endif
enddo
"""
    raw, log = e3d.run(body + query + guard + e3d.minimum_straight_guard(pipe, min_straight_mm), save=not dry_run)
    model = report(pipe, raw, log) if dry_run else read(pipe)
    if not model["datacon_passed"]:
        raise e3d.E3DError(f"E3D did not confirm data consistency; see {model['log']}.")
    return model | {"status": "preview_not_saved" if dry_run else "created_and_read_back", "creation_log": str(log)}


def polyline(name: str, points: list[Point], dn: int, dry_run: bool, radius_mm: float | None = None,
             min_straight_mm: float | None = None) -> dict:
    allowed_size(dn)
    pipe = e3d.pipe_name(name)
    if not 3 <= len(points) <= 12:
        raise e3d.E3DError("Supply 3 to 12 route points.")
    legs = [segment(a, b) for a, b in zip(points, points[1:])]
    if any(not ortho(a[2], b[2]) for a, b in zip(legs, legs[1:])):
        raise e3d.E3DError("Adjacent legs must form 90-degree turns.")
    body = start_pipe(pipe, legs[0][0], legs[-1][1], legs[0][2], legs[-1][3], dn)
    for prev, following in zip(legs, legs[1:]):
        if radius_mm is None:
            body += placed("ELBO", None, prev[1], orient=f"ORI AND P2 IS {following[2]}")
        else:
            if not math.isfinite(radius_mm) or not dn <= radius_mm < min(prev[4], following[4]):
                raise e3d.E3DError("Bend radius must be at least the nominal bore and less than both legs.")
            body += placed("BEND", f"MBEND:{dn}", prev[1], setup=f"RADI {radius_mm:.2f}mm\nANGL 90", orient=f"ORI AND P2 IS {following[2]}", select_tube=True)
    return complete(pipe, body, dry_run, min_straight_mm)


def inline_commands(at: Point, dn: int, kind: str) -> str:
    code, items, mode = INLINE[kind]
    allowed_size(dn, tuple(items))
    if mode == "flanged":
        body = flange_start(dn, at)
        if code:
            body += placed(code, items[dn], None, orient="") + placed("GASK", f"GC{dn}", None, orient="")
        return body + placed("FLAN", f"FWD{dn}", None, orient="", select_tube=True)
    return placed(code, items[dn], at, orient="" if mode == "attachment" else "ORI", select_tube=True)


def inline(name: str, start: Point, fitting: Point, end: Point, dn: int, kind: str, dry_run: bool) -> dict:
    pipe = e3d.pipe_name(name)
    start, at, end, head, tail = station(start, fitting, end)
    body = start_pipe(pipe, start, end, head, tail, dn) + inline_commands(at, dn, kind)
    return complete(pipe, body, dry_run)


def terminal(name: str, start: Point, fitting_face: Point, dn: int, kind: str, dry_run: bool) -> dict:
    code, items, flanged = TAIL[kind]
    allowed_size(dn, tuple(items))
    pipe = e3d.pipe_name(name)
    start, face, head, tail, _ = segment(start, fitting_face)
    body = start_pipe(pipe, start, face, head, tail, dn)
    if flanged:
        body += flange_start(dn, face) + placed(code, items[dn], None, orient="")
    elif kind == "closure":
        body += placed("COUP", f"HC5:{dn}", face) + placed(code, items[dn], None, orient="")
    else:
        body += placed(code, items[dn], face)
    return complete(pipe, body + f"{pipe}-B1\nCONN PT TO LAST MEM\n", dry_run)


def reducer(name: str, start: Point, fitting: Point, end: Point, start_dn: int, end_dn: int, dry_run: bool) -> dict:
    catalogue_items = {(100, 80): "RC100X80", (150, 100): "RC150X100"}
    pair = (max(start_dn, end_dn), min(start_dn, end_dn))
    if pair not in catalogue_items:
        raise e3d.E3DError("Supported concentric reducer pairs: DN100/DN80 and DN150/DN100, either direction.")
    pipe = e3d.pipe_name(name)
    start, at, end, head, tail = station(start, fitting, end)
    body = start_pipe(pipe, start, end, head, tail, start_dn, end_dn)
    body += placed("REDU", catalogue_items[pair], at, setup="FLIP" if start_dn < end_dn else "", select_tube=True)
    return complete(pipe, body, dry_run)


def assembly(name: str, points: list[Point], fittings: list[tuple[int, str, Point]], dn: int, dry_run: bool,
             min_straight_mm: float | None = None) -> dict:
    """组合弯头与管内组件，构建连续的正交管道分支。"""
    allowed_size(dn)
    pipe = e3d.pipe_name(name)
    if not 2 <= len(points) <= 12:
        raise e3d.E3DError("Supply 2 to 12 route points.")
    legs = [segment(a, b) for a, b in zip(points, points[1:])]
    if any(not ortho(a[2], b[2]) for a, b in zip(legs, legs[1:])):
        raise e3d.E3DError("Adjacent legs must form 90-degree turns.")
    by_leg: list[list[tuple[float, str, Point]]] = [[] for _ in legs]
    for i, kind, point in fittings:
        if not 0 <= i < len(legs):
            raise e3d.E3DError(f"Invalid zero-based leg_index {i}.")
        a, b, _, _, _ = legs[i]
        _, p, _, _ , _ = station(a, point, b)
        by_leg[i].append((math.dist(a, p), kind, p))
    body = start_pipe(pipe, legs[0][0], legs[-1][1], legs[0][2], legs[-1][3], dn)
    for i, parts in enumerate(by_leg):
        parts.sort(key=lambda p: p[0])
        if any(a[0] == b[0] for a, b in zip(parts, parts[1:])):
            raise e3d.E3DError("Two inline fittings cannot have the same position.")
        for _, kind, point in parts:
            body += inline_commands(point, dn, kind)
        if i + 1 < len(legs):
            body += placed("ELBO", None, legs[i][1], orient=f"ORI AND P2 IS {legs[i+1][2]}")
    return complete(pipe, body, dry_run, min_straight_mm)


def junction(name: str, start: Point, center: Point, end: Point, outlets: list[Point], dn: int, kind: str, dry_run: bool) -> dict:
    if kind != "tee" and dn != 100:
        raise e3d.E3DError("This outlet/cross template has a DN100 main.")
    allowed_size(dn)
    code, item, side_dn = {
        "tee": ("TEE", f"TA{dn}", dn),
        "olet": ("OLET", "TOL:100_50", 50),
        "cross": ("CROS", "LKBSGAATA200NN:100_100", 100),
    }[kind]
    pipe = e3d.pipe_name(name)
    start, at, end, head, tail = station(start, center, end)
    side_legs = [segment(at, point) for point in outlets]
    if any(not ortho(head, leg[2]) for leg in side_legs) or (len(side_legs) == 2 and side_legs[0][2] != side_legs[1][3]):
        raise e3d.E3DError("Outlets must be perpendicular to the main; cross outlets must face opposite directions.")
    fitting = pipe + "-C01"
    body = start_pipe(pipe, start, end, head, tail, dn)
    body += placed(code, item, at, orient=f"ORI AND P3 IS {side_legs[0][2]}", label=fitting, select_tube=True)
    for i, (_, b, _, rev, _) in enumerate(side_legs, start=2):
        body += f"""{pipe}
NEW BRAN {pipe}-B{i}
PSPE /A3B
CONN PH TO P{i + 1} OF {fitting}
TPOS {e3d.position(b)} WRT /*
TDIR {rev}
LTAI TRUE
TBOR {side_dn}mm
TCON OPEN
SEL TUBE
if (!!CE.hbor neq {side_dn} or !!CE.tule le 0) then
  return error 1 'Side branch has wrong bore or no implied tube'
endif
"""
    return complete(pipe, body, dry_run)


def catalogue_assembly(name: str, branches: list[dict], dry_run: bool,
                       min_straight_mm: float | None = None) -> dict:
    """底层类型化建模器：实时验证目录引用，不允许执行任意 PML 命令。"""
    pipe = e3d.pipe_name(name)
    items = catalogue()
    body = e3d.create_pipe_commands(pipe)
    for index, branch in enumerate(branches, 1):
        start = branch["start_mm"]
        end = branch["end_mm"]
        # 分别校验起终点的绝对 ENU 坐标；包含转弯的分支不要求起终点处于同一直线上。
        for point in (start, end):
            if len(point) != 3 or any(not math.isfinite(v) or abs(v) > 1_000_000 for v in point):
                raise e3d.E3DError("Invalid ENU coordinates.")
        body += f"{pipe}\n" + e3d.create_branch_commands(f"{pipe}-B{index}", start, end, branch["head_direction"], branch["tail_direction"], branch["head_dn"], branch["tail_dn"])
        body += """if (!!CE.hstu.badref()) then
  return error 1 'No head tube selected in /A3B'
endif
!mcpTube = !!CE.hstu
!mcpBore = !mcpTube.ppbor[1]
if (!mcpBore neq !!CE.hbor) then
  return error 1 'Head tube catalogue bore does not match the requested branch bore'
endif
"""
        for n, component in enumerate(branch["components"], 1):
            kind = component["element_type"]
            item = component["catalogue_item"].upper()
            if items.get(item) != kind:
                raise e3d.E3DError(f"Catalogue item {item} is not a real /A3B {kind}.")
            if kind != "BEND" and component["radius_mm"] is not None:
                raise e3d.E3DError(f"{item} 的半径由目录定义。radius_mm 仅用于 BEND。")
            if kind == "ATTA" and component["off_axis_direction"] is not None:
                raise e3d.E3DError("ATTA 不使用 P2/P3 支口朝向参数。")
            setup = "FLIP\n" if component["flip"] else ""
            if kind == "BEND":
                radius = component["radius_mm"]
                if radius is None or not math.isfinite(radius) or radius <= 0:
                    raise e3d.E3DError("BEND requires a positive finite radius_mm.")
                setup += f"RADI {radius:.2f}mm\nANGL 90\n"
            if kind == "ATTA":
                orient = ""
            else:
                orient = "ORI"
                if component["off_axis_direction"]:
                    port = 2 if kind in ("ELBO", "BEND") else 3
                    orient += f" AND P{port} IS {component['off_axis_direction']}"
            body += placed(kind, item.removeprefix("/A3B/"), component["position_mm"], setup=setup, orient=orient,
                           label=f"{pipe}-B{index}-C{n}", select_tube=True)
        if branch["close_tail_to_last_component"]:
            body += f"{pipe}-B{index}\nCONN PT TO LAST MEM\n"
    return complete(pipe, body, dry_run, min_straight_mm)
