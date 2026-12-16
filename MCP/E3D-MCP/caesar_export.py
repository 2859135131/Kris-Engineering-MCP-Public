"""导出 CAESAR II Data Matrix 文本与补充参数清单；不替代应力分析输入。"""

from __future__ import annotations

import json
import math
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import e3d
import piping

SOURCE = "https://docs.hexagonppm.com/r/en-US/CAESAR-II-Users-Guide/Version-12/337062?contentId=IZaAji3DPqolkKG5yeLDkw"
FIELDS = ("ELMT", "N1", "N2", "DX", "DY", "DZ", "DIAM", "THK", "ANCH", "BEND", "BRAD", "RIGID")
JUNCTIONS = {"TEE", "CROS", "OLET"}
RIGIDS = {"VALV", "FLAN", "GASK", "FILT", "INST", "PCOM", "COUP", "CAP", "FBLI", "CLOS"}
SUPPORTED = JUNCTIONS | RIGIDS | {"ELBO", "BEND", "REDU", "FTUB", "WELD", "ATTA"}


def read_source(name: str) -> tuple[dict, dict]:
    """在同一会话读回模型及管件实际入口/出口公称通径，避免猜测异径信息。"""
    pipe = e3d.pipe_name(name)
    extra = f"""{pipe}
!pipe = !!CE
do !branch values !pipe.mem
  do !part values !branch.mem
    !!CE = !part
    if (!!CE.type neq 'ATTA') then
      $p MCP_EXPORT_BORE
      Q REF
      Q ABOR
      Q LBOR
    endif
  enddo
enddo
"""
    raw, log = e3d.run(piping.read_commands(pipe) + extra)
    model = piping.report(pipe, raw, log)
    if not model["datacon_passed"]:
        raise e3d.E3DError("源模型未通过 E3D 数据一致性检查，停止导出。")
    bores = {}
    for block in raw.split("\nMCP_EXPORT_BORE\n")[1:]:
        ref = e3d.read_field(block, r"^Ref\s+(=\d+/\d+)", log)
        a = float(e3d.read_field(block, rf"^Abore\s+({e3d.NUM})mm", log))
        b = float(e3d.read_field(block, rf"^Lbore\s+({e3d.NUM})mm", log))
        bores[ref] = (a, b)
    return model, bores


def build(model: dict, bores: dict, sections: list[dict]) -> dict:
    """将实际几何转换为节点和单元；只按明确连接关系共享跨分支节点。"""
    section_map = {}
    for section in sections:
        dn, od, thk = (float(section[k]) for k in ("nominal_bore_mm", "outside_diameter_mm", "wall_thickness_mm"))
        if not all(math.isfinite(v) and v > 0 for v in (dn, od, thk)) or thk >= od / 2 or dn in section_map:
            raise e3d.E3DError("截面必须唯一且为正数，壁厚必须小于外径的一半。")
        section_map[dn] = {"nominal_bore_mm": dn, "outside_diameter_mm": od, "wall_thickness_mm": thk}
    parts = {p["name"]: p for b in model["branches"] for p in b["components"]}
    junction_locations = {(b["name"], *(round(x,6) for x in p["position_mm"])):p["name"] for b in model["branches"] for p in b["components"] if p["type"] in JUNCTIONS}
    # 某些四通目录的出口就在管件原点；仅当存在明确连接引用时合并该端点。
    for branch in model["branches"]:
        for end, ref in (("start_mm", "head_connection"), ("end_mm", "tail_connection")):
            target = parts.get(branch[ref])
            if target and target["type"] in JUNCTIONS and math.dist(branch[end], target["position_mm"]) < 1e-6:
                junction_locations[(branch["name"], *(round(x,6) for x in branch[end]))] = target["name"]
    nodes, lookup, elements, notes = [], {}, [], []

    def node(point, branch, junction=None):
        junction = junction or junction_locations.get((branch, *(round(x,6) for x in point)))
        identity = ("junction", junction) if junction else (branch, *(round(x, 6) for x in point))
        if identity not in lookup:
            number = (len(nodes) + 1) * 10
            lookup[identity] = number
            nodes.append({"node": number, "e3d_enu_mm": list(point), "caesar_xyz_mm": [point[0], point[2], -point[1]]})
        number = lookup[identity]
        if math.dist(nodes[number // 10 - 1]["e3d_enu_mm"], point) > 1e-5:
            raise e3d.E3DError("相同连接引用的坐标不一致。")
        return number

    def edge(n1, n2, dn, source, rigid=False, bend=False, radius=0):
        if n1 == n2:
            if bend:
                raise e3d.E3DError("弯头被压缩为零长度单元，停止导出。")
            return
        if dn not in section_map:
            raise e3d.E3DError(f"缺少 DN{dn:g} 的实际外径和壁厚，不能用公称通径代替实际外径。")
        a, b = (nodes[n // 10 - 1]["caesar_xyz_mm"] for n in (n1, n2))
        if math.dist(a, b) < 1e-6:
            raise e3d.E3DError(f"{source} 出现不同连接节点之间的零长度单元：{n1}/{n2}，坐标 {a}。")
        section = section_map[dn]
        values = [len(elements)+1, n1, n2, *(y-x for x,y in zip(a,b)), section["outside_diameter_mm"], section["wall_thickness_mm"], 0, int(bend), radius, int(rigid)]
        elements.append({"values": values, "source": source, "nominal_bore_mm": dn})

    def connection(ref):
        if ref == "Nulref":
            return None
        p = parts.get(ref)
        if p is None or p["type"] not in JUNCTIONS:
            raise e3d.E3DError(f"暂不支持连接到 {ref} 的端点；不能丢弃此连接。")
        return p

    for branch in model["branches"]:
        namespace = branch["name"]
        current_dn = branch["head_dn"]
        current = node(branch["start_mm"], namespace)
        head = connection(branch["head_connection"])
        if head:
            root = node(head["position_mm"], namespace, head["name"])
            edge(root, current, current_dn, head["name"] + " 出口连接")
        for part in branch["components"]:
            kind = part["type"]
            if kind not in SUPPORTED:
                raise e3d.E3DError(f"未定义 {kind} 的应力几何映射，停止导出。")
            if kind == "ATTA":
                notes.append({"source": part["name"], "note": "仅为支架附着点，未自动转换为约束或支吊架。"})
                continue
            arrive_dn, leave_dn = bores[part["ref"]]
            if abs(arrive_dn - current_dn) > 1e-6:
                raise e3d.E3DError("相邻管材与管件通径不一致。")
            if kind in ("ELBO", "BEND"):
                center = part["position_mm"]
                u = [a-c for a,c in zip(part["arrive_mm"],center)]
                v = [a-c for a,c in zip(part["leave_mm"],center)]
                radius = math.sqrt(sum(x*x for x in u))
                other = math.sqrt(sum(x*x for x in v))
                if radius <= 0 or abs(radius-other) > 0.2 or abs(sum(a*b for a,b in zip(u,v))) > 0.001 * radius * other:
                    raise e3d.E3DError("当前 Data Matrix 导出仅验证了具有明确切点的 90° 弯头。")
                target = node(center, namespace)
                edge(current, target, current_dn, part["name"], bend=True, radius=radius)
                current = target
                if kind == "BEND":
                    notes.append({"source":part["name"],"note":"已传递几何弯曲半径；弯管制造类型、柔性系数须在 CAESAR II 确认。"})
            else:
                a = node(part["arrive_mm"], namespace)
                edge(current, a, current_dn, namespace + " 管材")
                center = node(part["position_mm"], namespace, part["name"]) if kind in JUNCTIONS else None
                b = node(part["leave_mm"], namespace)
                if kind in JUNCTIONS:
                    edge(a, center, arrive_dn, part["name"])
                    edge(center, b, leave_dn, part["name"])
                    notes.append({"source":part["name"],"note":"已保持分支连通；三通/支管座类型、SIF、柔性及局部应力参数必须另行设置。"})
                elif kind == "REDU":
                    # 部分目录将原点放在入口，使用实际两端的中点分配两侧截面。
                    midpoint = [(x+y)/2 for x,y in zip(part["arrive_mm"],part["leave_mm"])]
                    center = node(midpoint, namespace)
                    edge(a, center, arrive_dn, part["name"])
                    edge(center, b, leave_dn, part["name"])
                    notes.append({"source":part["name"],"note":"用两侧截面的中心线段表示变径；Data Matrix 不携带专用异径管及其柔性参数，须在目标软件重新设置。"})
                else:
                    edge(a, b, arrive_dn, part["name"], rigid=kind in RIGIDS)
                    if kind in RIGIDS:
                        notes.append({"source":part["name"],"note":"已标为刚性段；重量、重心、附加载荷未传递，必须补全。"})
                current = b
            current_dn = leave_dn
        tail = node(branch["end_mm"], namespace)
        edge(current, tail, current_dn, namespace + " 管材")
        target = connection(branch["tail_connection"])
        if target:
            edge(tail, node(target["position_mm"], namespace, target["name"]), current_dn, target["name"] + " 入口连接")
        if abs(current_dn-branch["tail_dn"]) > 1e-6:
            raise e3d.E3DError("尾部截面与实际分支尾端通径不一致。")
    if not elements:
        raise e3d.E3DError("没有可导出的非零长度单元。")
    return {"nodes":nodes,"elements":elements,"sections":list(section_map.values()),"mapping_notes":notes}


def matrix_text(elements: list[dict]) -> str:
    """按官方 12E13.6 固定列宽输出，无标题和注释行。"""
    lines = []
    for element in elements:
        values = element["values"]
        if len(values) != 12 or not all(math.isfinite(v) for v in values):
            raise e3d.E3DError("Data Matrix 行必须包含 12 个有限数值。")
        fields = [f"{float(v):13.6E}" for v in values]
        if any(len(value) != 13 for value in fields):
            raise e3d.E3DError("数值超出 E13.6 列宽。")
        lines.append("".join(fields))
    return "\r\n".join(lines) + "\r\n"


def export(name: str, sections: list[dict]) -> dict:
    model, bores = read_source(name)
    mapped = build(model, bores, sections)
    data = matrix_text(mapped["elements"])
    directory = e3d.ROOT / "exports" / (datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid4().hex[:8])
    directory.mkdir(parents=True)
    stem = model["pipe"].lstrip("/")
    matrix = directory / (stem + ".txt")
    manifest = directory / (stem + ".manifest.json")
    guide = directory / (stem + "-导入说明.txt")
    matrix.write_bytes(data.encode("ascii"))
    missing = ["材料及材料库编号", "温度、压力及计算工况", "应力规范与适用版本", "支吊架、锚固、间隙、摩擦及边界条件", "阀门等刚性段重量及重心", "三通/支管座 SIF 和柔性、异径管专用定义", "保温、介质密度、腐蚀裕量及设备接管载荷"]
    payload = {"format":"CAESAR II Data Matrix 12E13.6","source_document":SOURCE,"source_pipe":model["pipe"],"source_log":model["log"],"units":"mm","axis_mapping":"X=E, Y=U, Z=-N（右手坐标系，Y 轴竖直）","fields":FIELDS,"ready_for_stress_analysis":False,"caesar_import_verified":False,"required_before_analysis":missing,"section_input_source":"调用方显式提供；未从公称通径推测外径或壁厚","absolute_origin_note":"Data Matrix 只传递增量；原始绝对节点坐标保存在此清单中。","model":mapped}
    manifest.write_text(json.dumps(payload,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    instructions = "\n".join(["CAESAR II 文本交换文件导入说明", "", "本文件包只建立几何交换基础，尚未在 CAESAR II 实机导入验证。", "1. 保留纯数字 .txt，不要把这份说明文件当作模型文件。", "2. 在 CAESAR II 主窗口选择 Interfaces → Generic → CAESAR II Data Matrix。", "3. 选择同目录下的 " + matrix.name + "。", "4. 长度、外径、壁厚均为 mm：若目标单位也是 mm，转换系数为 1；目标为英寸时为 1/25.4。请核对软件单位设置。", "5. 使用 Y 轴竖直；映射为 X=东、Y=上、Z=负北，不能直接把北作为 Z。", "6. 检查节点连接、弯头半径、变径与刚性段，然后补全下面的工程输入。", *["- "+item for item in missing], "", "所有 ANCH 标志为 0：源数据中的 ATTA 没有被擅自解释为锚固。", "刚性段标志只表示几何抽象，没有附带重量；未设置应力计算工况。", "分支节点与原始绝对坐标详见 manifest.json。该清单也记录需要手动完善的管件映射。", "", "官方接口说明："+SOURCE, ""])
    guide.write_text(instructions,encoding="utf-8")
    return {"pipe":model["pipe"],"format":"CAESAR II Data Matrix 12E13.6","matrix_txt":str(matrix),"manifest_json":str(manifest),"instructions_txt":str(guide),"element_count":len(mapped["elements"]),"node_count":len(mapped["nodes"]),"ready_for_stress_analysis":False,"caesar_import_verified":False,"required_before_analysis":missing}
