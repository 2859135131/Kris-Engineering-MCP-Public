"""通过本地 MCP stdio 服务提供 AVEVA E3D 管道建模工具。"""

from functools import partial
from threading import Lock
from typing import Annotated, Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

import e3d
import piping
import model_report
import caesar_export
import tutorial_exercise8
import tutorial_repair

mcp = FastMCP("AVEVA E3D APS", instructions=(
    "仅操作 APS 示例项目。先确认端点、流向、管径与设计条件，缺少时向用户确认。"
    "选管件时查询等级库和实际 P-point，注意变径前后通径、法兰配对和侧口方向。"
    "按需要指定最小直管长度并预演。保存后阅读原生检查与人工复核项。"
    "详细说明可读取 e3d://piping/modeling-guide。"
))
session_lock = Lock()
Coordinate = Annotated[float, Field(ge=-1_000_000, le=1_000_000, allow_inf_nan=False)]
Position = Annotated[list[Coordinate], Field(min_length=3, max_length=3, description="按 [东, 北, 上] 排列的绝对坐标，单位为毫米；向西、南、下使用负值。")]
MinStraight = Annotated[float, Field(ge=0.01, le=1_000_000, allow_inf_nan=False,
                                    description="项目额外要求的最小直管段长度（mm）。用 E3D 实际端口间管长检查，配对端面不算直管。")]


@mcp.resource("e3d://piping/modeling-guide", mime_type="text/markdown")
def e3d_piping_modeling_guide() -> str:
    """读取三份 E3D 培训资料提炼出的建模、选型、布管和检查规则。"""
    return (e3d.ROOT / "docs" / "PIPING_MODELING_GUIDE.md").read_text(encoding="utf-8")


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
def e3d_capabilities() -> dict[str, Any]:
    """返回本机 E3D 安装路径及当前原型支持的建模范围。"""
    return {
        "adapter": "Everything3D 2.10 APS example", "mon_found": (e3d.INSTALL / "mon.exe").is_file(),
        "install": str(e3d.INSTALL), "project": "APS", "mdb": "/ALL", "zone": e3d.ZONE,
        "spec": e3d.SPEC, "nominal_sizes": [50, 100], "units": "mm", "coordinate_order": ["E", "N", "U"],
        "straight_pipe_size_rule": "直管接受 1–600 的整数 DN，由 E3D /A3B 实际目录选材；DN80、DN150 也已验证。其他专用模板仍按各工具描述限制尺寸。",
        "scope": "Native piping in APS /A3B: straight, elbow routes, bends, junctions, inline and terminal assemblies. All coordinates in mm.",
        "inline_templates": list(piping.INLINE), "terminal_templates": list(piping.TAIL),
        "modeling_guide": "e3d://piping/modeling-guide",
        "other_disciplines": "Equipment, structural, HVAC, cable trays and full support assemblies are not implemented.",
    }


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
def e3d_read_pipe(name: str) -> dict[str, Any]:
    """启动新的 E3D MODEL 会话，读取已保存管线的数据库引用和几何数据。"""
    with session_lock:
        return piping.read(name)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=False))
@model_report.after_save
def e3d_create_straight_pipe(name: str, start_mm: Position, end_mm: Position, dn: Annotated[int, Field(ge=1, le=600, strict=True)], dry_run: bool = False, min_straight_mm: MinStraight | None = None) -> dict[str, Any]:
    """在 APS 的 /MCP-SANDBOX 中创建原生 PIPE、BRANCH 及目录管材。

    名称必须唯一且以 MCP- 开头，例如 MCP-DEMO-001；起终点只能有一个坐标轴不同。
    dry_run=true 时在临时 E3D 会话中完成建模与查询，随后丢弃修改。
    否则保存模型并在新会话中读回校验；不覆盖已有对象。
    dn 可传 1–600 的整数；只有 /A3B 目录实际存在且通径匹配时才会成功，不会将 DN 当作实际外径。
    """
    with session_lock:
        return e3d.create(name, start_mm, end_mm, dn, dry_run, min_straight_mm)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
def e3d_list_catalogue(element_type: str | None = None, offset: Annotated[int, Field(ge=0)] = 0, limit: Annotated[int, Field(ge=1, le=100)] = 30) -> dict[str, Any]:
    """查询 /A3B 中真实存在的管件类型，再分页读取 ELBO、VALV、TEE 等规格项；不修改模型。"""
    with session_lock:
        return piping.list_catalogue(element_type, offset, limit)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
def e3d_catalogue_item_details(catalogue_item: str) -> dict[str, Any]:
    """查询一个 /A3B 规格项的目录说明、引用及真实 P-point 通径、连接码、位置、方向和壁厚。

    先用 e3d_list_catalogue 筛选。端口值用于选型，装配时的连接由 E3D 原生 CHECK 判断。
    """
    with session_lock:
        return piping.catalogue_item_details(catalogue_item)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
def e3d_list_models() -> dict[str, Any]:
    """列出 APS MCP 测试区中已保存的管线。"""
    with session_lock:
        raw, log = e3d.run(f"{e3d.ZONE}\nQ MEM\n")
        import re
        return {"pipes": re.findall(r"PIPE\s+\d+\s*(/MCP-[A-Z0-9_-]+)", raw), "log": str(log)}


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
def e3d_check_model(name: str) -> dict[str, Any]:
    """执行 E3D 原生数据一致性检查，返回检查消息和模型数据；不包含碰撞检查或应力计算。"""
    with session_lock:
        return piping.read(name)


@mcp.tool()
@model_report.after_save
def e3d_create_elbow_route(name: str, points_mm: Annotated[list[Position], Field(min_length=3, max_length=12)], dn: Literal[50, 100], dry_run: bool = False, min_straight_mm: MinStraight | None = None) -> dict[str, Any]:
    """按 3–12 个中心线路径点创建连通管路，在拐点插入目录中的 90° 弯头。"""
    with session_lock:
        return piping.polyline(name, points_mm, dn, dry_run, min_straight_mm=min_straight_mm)


@mcp.tool()
@model_report.after_save
def e3d_create_bend_route(name: str, points_mm: Annotated[list[Position], Field(min_length=3, max_length=12)], dn: Literal[50, 100], radius_mm: Annotated[float, Field(gt=0)], dry_run: bool = False, min_straight_mm: MinStraight | None = None) -> dict[str, Any]:
    """使用 /A3B/MBEND 多节斜接弯管目录创建 BEND，采用 90° 转角和指定半径。核对制造形式。"""
    with session_lock:
        return piping.polyline(name, points_mm, dn, dry_run, radius_mm, min_straight_mm)


@mcp.tool()
@model_report.after_save
def e3d_create_tee(name: str, start_mm: Position, center_mm: Position, end_mm: Position, outlet_end_mm: Position, dn: Literal[50, 100], dry_run: bool = False) -> dict[str, Any]:
    """创建等径三通、主管分支及实际连接到三通端口的垂直出口支路。"""
    with session_lock:
        return piping.junction(name, start_mm, center_mm, end_mm, [outlet_end_mm], dn, "tee", dry_run)


@mcp.tool()
@model_report.after_save
def e3d_create_olet(name: str, start_mm: Position, center_mm: Position, end_mm: Position, outlet_end_mm: Position, dry_run: bool = False) -> dict[str, Any]:
    """创建 DN100 主管和原生 OLET 支管座，并连接 DN50 垂直支路。"""
    with session_lock:
        return piping.junction(name, start_mm, center_mm, end_mm, [outlet_end_mm], 100, "olet", dry_run)


@mcp.tool()
@model_report.after_save
def e3d_create_cross(name: str, start_mm: Position, center_mm: Position, end_mm: Position, outlet1_end_mm: Position, outlet2_end_mm: Position, dry_run: bool = False) -> dict[str, Any]:
    """创建 DN100 原生四通，将两个反向垂直支路连接到 P3、P4 端口。"""
    with session_lock:
        return piping.junction(name, start_mm, center_mm, end_mm, [outlet1_end_mm, outlet2_end_mm], 100, "cross", dry_run)


@mcp.tool()
@model_report.after_save
def e3d_create_reducer(name: str, start_mm: Position, fitting_mm: Position, end_mm: Position, start_dn: int, end_dn: int, dry_run: bool = False) -> dict[str, Any]:
    """创建同心异径管，支持 100/80、150/100 两组管径双向变径；出口管径随异径管改变。"""
    with session_lock:
        return piping.reducer(name, start_mm, fitting_mm, end_mm, start_dn, end_dn, dry_run)


def register_inline(kind: str, title: str) -> None:
    def create(name: str, start_mm: Position, fitting_mm: Position, end_mm: Position, dn: Literal[50, 100], dry_run: bool = False) -> dict[str, Any]:
        with session_lock:
            return piping.inline(name, start_mm, fitting_mm, end_mm, dn, kind, dry_run)
    sizes = list(piping.INLINE[kind][1])
    mcp.add_tool(model_report.after_save(create, tool=f"e3d_create_{kind}"),
                 name=f"e3d_create_{kind}", title=title,
                 description=f"在新建原生直管中放置{title}，支持 DN {sizes}。管件位置必须在起终点之间。法兰连接设备包含匹配的法兰和垫片。保存前通过 E3D 数据一致性检查；dry_run 时丢弃修改。",
                 annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False))


for _kind, _title in {
    "flanged_joint": "法兰垫片连接组件", "valve": "阀门组件", "filter": "过滤器组件",
    "instrument": "仪表组件", "piping_component": "管道特殊组件", "weld": "焊缝",
    "coupling": "管接头", "fixed_tube": "固定长度短管", "support_attachment": "支架附着点（非完整支架）",
}.items():
    register_inline(_kind, _title)


def register_terminal(kind: str, title: str) -> None:
    def create(name: str, start_mm: Position, fitting_face_mm: Position, dn: int, dry_run: bool = False) -> dict[str, Any]:
        with session_lock:
            return piping.terminal(name, start_mm, fitting_face_mm, dn, kind, dry_run)
    mcp.add_tool(model_report.after_save(create, tool=f"e3d_create_{kind}"),
                 name=f"e3d_create_{kind}", title=title,
                 description=f"在管线末端创建{title}，支持 DN {list(piping.TAIL[kind][1])}。fitting_face_mm 是管件定位基准，不一定是末端最外侧的位置。自动封闭管端并设置原生尾端连接；dry_run 时丢弃修改。")


for _kind, _title in {"cap": "管帽", "blind_flange": "盲法兰组件", "closure": "螺纹堵头及过渡接头"}.items():
    register_terminal(_kind, _title)


class InlineFitting(BaseModel):
    model_config = ConfigDict(extra="forbid")
    leg_index: Annotated[int, Field(ge=0)]
    kind: Literal["flanged_joint", "valve", "filter", "instrument", "piping_component", "weld", "coupling", "fixed_tube", "support_attachment"]
    position_mm: Position


Direction = Literal["E", "W", "N", "S", "U", "D"]


class CatalogueComponent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    element_type: Literal["ELBO", "BEND", "TEE", "CROS", "OLET", "VALV", "REDU", "FLAN", "GASK", "WELD", "CAP", "FBLI", "CLOS", "FILT", "INST", "COUP", "FTUB", "PCOM", "ATTA"]
    catalogue_item: Annotated[str, Field(pattern=r"^/A3B/[A-Za-z0-9_.:/-]+$")]
    position_mm: Position | None = None
    flip: bool = False
    off_axis_direction: Direction | None = None
    radius_mm: Annotated[float, Field(gt=0, allow_inf_nan=False)] | None = None


class CatalogueBranch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start_mm: Position
    end_mm: Position
    head_direction: Direction
    tail_direction: Direction
    head_dn: Annotated[int, Field(ge=15, le=600)]
    tail_dn: Annotated[int, Field(ge=15, le=600)]
    components: Annotated[list[CatalogueComponent], Field(max_length=30)]
    close_tail_to_last_component: bool = False


@mcp.tool()
@model_report.after_save
def e3d_create_catalogue_assembly(name: str, branches: Annotated[list[CatalogueBranch], Field(min_length=1, max_length=12)], dry_run: bool = False, min_straight_mm: MinStraight | None = None) -> dict[str, Any]:
    """提供 19 类显式管件的底层目录建模入口，TUBE 管材由系统隐式生成。

    先用 e3d_list_catalogue 和 e3d_catalogue_item_details 核对类型、P-point、管径和连接形式。
    position_mm 为空时连接前一个组件，否则按给定坐标设置管件原点。
    此工具中的分支相互独立；需要连通分支时使用 tee、olet 或 cross 专用工具。
    这是高级接口，尚未逐项认证所有规格和尺寸；原生检查失败会终止整次写入。
    已有专用工具时优先使用经过验证的专用工具。
    """
    with session_lock:
        return piping.catalogue_assembly(name, [b.model_dump() for b in branches], dry_run, min_straight_mm)


@mcp.tool()
@model_report.after_save
def e3d_create_pipe_assembly(name: str, points_mm: Annotated[list[Position], Field(min_length=2, max_length=12)], fittings: Annotated[list[InlineFitting], Field(max_length=30)], dn: Literal[50, 100], dry_run: bool = False, min_straight_mm: MinStraight | None = None) -> dict[str, Any]:
    """组合直管段、目录弯头和管内设备，创建同一条连通分支。

    每个管件通过从 0 开始的 leg_index 指定所在管段，并使用绝对 ENU 坐标定位。
    只有通过 E3D 原生数据一致性检查才会保存。
    """
    with session_lock:
        return piping.assembly(name, points_mm, [(f.leg_index, f.kind, f.position_mm) for f in fittings], dn, dry_run, min_straight_mm)


class PipeSection(BaseModel):
    """调用方确认的实际外径与壁厚；公称通径仅用于匹配源模型。"""
    model_config = ConfigDict(extra="forbid")
    nominal_bore_mm: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    outside_diameter_mm: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    wall_thickness_mm: Annotated[float, Field(gt=0, allow_inf_nan=False)]


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False))
def e3d_export_caesar_txt(name: str, sections: Annotated[list[PipeSection], Field(min_length=1, max_length=30)]) -> dict[str, Any]:
    """将已保存管线导出为 CAESAR II Data Matrix 的 ASCII .txt，以及补充参数清单和中文导入说明。

    每种公称通径都必须显式提供实际外径和壁厚，不能将 DN 当作实际外径。
    映射为 X=东、Y=上、Z=负北；保留分支连接、90° 弯头半径及刚性段标志。
    此格式仅建立应力分析几何基础，不传递完整工况、材料、支吊架、重量或 SIF。
    此工具只负责导出；原生导入及检查证据由独立CAESAR MCP任务保存，返回结果仍标记分析输入不完整。
    文件写入项目的 exports/ 子目录，不修改 E3D 项目数据库。
    """
    with session_lock:
        return caesar_export.export(name, [s.model_dump() for s in sections])


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False))
@partial(model_report.after_save, exercise=True)
def e3d_build_tutorial_exercise8(dry_run: bool = True) -> dict[str, Any]:
    """根据本机 APS 参考模型复建教程第183–198页练习8的整组管线。

    固定复建8条主线及100-B-1的两条泵口依赖管到 MCP 测试区；使用原生 COPY，
    不是仅凭图片从零推测尺寸。APS 参考模型与 PDF 存在已知差异，返回检查消息。
    组内连接重新映射；指向原设备和组外管线的连接不会占用原对象。
    这是参考复建工具，不声称所有数据一致性检查通过；dry_run 默认不保存。
    """
    with session_lock:
        return tutorial_exercise8.build(dry_run)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
def e3d_read_tutorial_exercise8() -> dict[str, Any]:
    """从新会话读回练习8参考副本的分支端点、方向、通径、管件坐标、目录引用及检查消息。"""
    with session_lock:
        return tutorial_exercise8.read()


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=False))
@partial(model_report.after_save, exercise=True)
def e3d_repair_tutorial_exercise8(dry_run: bool = True) -> dict[str, Any]:
    """按已核对的固定配方修复本机练习8参考模型；默认预演，false才保存。

    删除教程图外的取压/排凝及备用三通，替换两只不兼容的异径短节，建立13只独立外部接口代理。
    两条泵口排凝支管尾端改为开放边界。代理不是原设备或应力约束。
    只允许修改指定 MCP-EX8 对象；原样例及共享目录不变。全部原生 CHECK 通过才保存。
    返回修复前后模型、删除清单、源模型指纹和日志；已修复模型拒绝重复覆盖。
    此工具解决一致性诊断，不代表PDF逐尺寸匹配或应力计算完成。
    """
    with session_lock:
        return tutorial_repair.repair(dry_run)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False))
def e3d_generate_model_report(name: str) -> dict[str, Any]:
    """为已保存的 MCP 管线补生成工程检查图和检验报告。历史调用参数以原报告为准。"""
    with session_lock:
        return model_report.publish([{"pipe": e3d.pipe_name(name)}],
                                    "e3d_generate_model_report", {"name": name})


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False))
def e3d_export_caesar_bundle(names: list[str] | None = None, report_dir: str | None = None, read_live: bool = True) -> dict[str, Any]:
    """导出完整应力交换JSON：几何、全部管件及端口、分支温压、连接参照和来源；read_live=false可用历史报告。"""
    import stress_bundle
    with session_lock:
        return stress_bundle.export(names, report_dir, read_live)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False))
def e3d_export_exercise8_native(output_dir: str | None = None, names: list[str] | None = None) -> dict[str, Any]:
    """调用E3D原生ISODRAFT为练习8生成PDF轴测图和ASCII IDF文本；MCP不重绘PDF或改写IDF。

    默认处理整组10条管线，按管线分类，保留原生图号、材料表及警告。
    不请求SAVEWORK，关闭MARK及REPEATABILITY；文件完整不等于工程审核通过。
    """
    import native_isodraft
    with session_lock:
        return native_isodraft.export_exercise8(output_dir, names)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False))
def e3d_enrich_stress_bundle_from_idf(bundle_path: str, idf_dir: str | None = None,
                                    output_dir: str | None = None) -> dict[str, Any]:
    """只读已有原生IDF，按管号和数据库ref补充SKEY/描述与显示分类，生成内容寻址派生交换包。

    不启动E3D，不改原始bundle、IDF或PDF；不推测重量。重复ref、跨管错配或缺匹配直接拒绝。
    INST中的CVFL可识别为控制阀，OP为孔板；原始元件type始终保留。
    """
    import idf_identity
    with session_lock:
        return idf_identity.enrich_bundle(bundle_path, idf_dir, output_dir)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
def e3d_component_takeoff(bundle_path: str, pipe: str | None = None,
                          offset: Annotated[int, Field(ge=0)] = 0,
                          limit: Annotated[int, Field(ge=1, le=200)] = 50) -> dict[str, Any]:
    """离线统计 exports 下完整交换包的显式元件，按类型、等级、目录项与端口通径分组。可传完整管号；不计隐式直管或推算重量。"""
    import takeoff
    return takeoff.summarize(bundle_path, pipe, offset, limit)


if __name__ == "__main__":
    mcp.run(transport="stdio")
