"""Standard stdio MCP interface; all STAR work is executed by the local job runner."""
from __future__ import annotations

import json
import os
import atexit
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal

from . import __version__
from .config import Config
from .jobs import JobManager
from .monitors import analyze

mcp = FastMCP(
    "STAR-CCM+",
    instructions=(
        "Operate local STAR-CCM+ through structured background jobs. Inspect object names before "
        "repairing input bindings. Read-only tools never run the solver or save the source SIM. "
        "Use job_status until a terminal state, then read_job_result. A submitted job is not a "
        "completed export. Repair is previewed by default and saves only a new copy. Never infer "
        "flow mechanisms from a reference illustration; use actual native field data."
    ),
)


class InputBinding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["report", "part", "mesh_operation"]
    target: str
    inputs: list[str]


class HistoryScalarScene(BaseModel):
    """Keep the saved native scene camera, parts, units and scalar field."""
    model_config = ConfigDict(extra="forbid")
    name: str
    scalar_displayer: str | None = None
    color_range: tuple[float, float] | None = None


class HistorySceneExport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    history_path: str
    scenes: list[HistoryScalarScene] = Field(min_length=1, max_length=10)
    state_names: list[str] = Field(min_length=1, max_length=500)
    width: int = Field(default=1800, ge=200, le=8192)
    height: int = Field(default=1200, ge=200, le=8192)


class RecordedSectionsExport(BaseModel):
    """Saved derived sections with fixed temperature and speed fields."""
    model_config = ConfigDict(extra="forbid")
    history_path: str
    times_s: list[Annotated[float, Field(strict=True)]] = Field(min_length=1, max_length=16)
    sections: list[str] = Field(min_length=1, max_length=8)
    region: str = "Starccm"


class SectionScene(BaseModel):
    """All coordinates in SI metres; vector directions are normalized by the adapter."""
    model_config = ConfigDict(extra="forbid")
    regions: list[str]
    origin_m: tuple[float, float, float] = (0, 0, 0)
    normal: tuple[float, float, float] = (0, 1, 0)
    flow_direction: tuple[float, float, float] = (0, 0, 1)
    camera_up: tuple[float, float, float] | None = None
    camera_center_m: tuple[float, float, float] | None = None
    camera_width_m: float = Field(default=.054, gt=0)
    primary_range: tuple[float, float] = (0, 100)
    secondary_range: tuple[float, float] = (0, 25)
    width: int = Field(default=1600, ge=200, le=8192)
    height: int = Field(default=1000, ge=200, le=8192)
    vectors: bool = True
    vector_grid: int = Field(default=35, ge=5, le=150)
    vector_mode: Literal["in_plane", "transverse"] = "in_plane"
    vector_sampling: Literal["uniform", "mesh"] = "uniform"
    vector_density: Literal["uniform", "transverse_speed"] = "uniform"
    density_edges_m_s: list[float] = Field(default_factory=lambda: [0, 5, 15, 30, 60, 200])
    density_grids: list[int] = Field(default_factory=lambda: [24, 36, 54, 80, 110])
    vector_wall_clearance_m: float = Field(default=0, ge=0, le=100)
    vector_wall_clearance_factor: float = Field(default=0, ge=0, le=10)
    vector_wall_padding_m: float = Field(default=0, ge=0, le=100)
    vector_length_mode: Literal["constant", "magnitude"] = "constant"
    vector_length_scale_s: float = Field(default=.000002, ge=1e-12, le=.1)
    vector_constant_tip_size: bool = False
    vector_glyph_style: Literal["filled_2d", "wireframe_2d", "head_3d_tail_2d"] = "filled_2d"
    vector_length_fraction: float = Field(default=.008, ge=.001, le=.05)
    vector_line_width: float = Field(default=.65, ge=.1, le=3)
    vector_tip_scale: float = Field(default=.5, ge=.1, le=.8)
    show_legend: bool = True
    export_legend_images: bool = False
    export_vector_samples: bool = Field(default=False, strict=True)
    sample_columns: int = Field(default=85, ge=5, le=300)
    sample_rows: int = Field(default=43, ge=5, le=300)


@lru_cache(maxsize=1)
def manager() -> JobManager:
    return JobManager(Config.from_env())


class WallHeatTransfer(BaseModel):
    """Fixed wall h relative to newly evaluated whole-cross-section bulk static temperature."""
    model_config = ConfigDict(extra="forbid", strict=True)
    bulk_section_z_m: list[float] = Field(min_length=2, max_length=129)
    h_range: list[float] = Field(default_factory=lambda:[0,20000], min_length=2, max_length=2)
    shear_range: list[float] = Field(default_factory=lambda:[0,200], min_length=2, max_length=2)


class StreamlineDisplayClip(BaseModel):
    """Native display-only signed laboratory distance threshold; never changes integration."""
    model_config = ConfigDict(extra="forbid", strict=True)
    normal: list[float] = Field(min_length=3, max_length=3)
    origin_m: list[float] | None = Field(default=None, min_length=3, max_length=3)
    minimum_m: float
    maximum_m: float


class StreamlineScene(BaseModel):
    """Original 3D Velocity trajectories; box order xmin,xmax,ymin,ymax,zmin,zmax, SI metres."""
    model_config = ConfigDict(extra="forbid", strict=True)
    fluid_regions: list[str]
    solid_regions: list[str] = Field(default_factory=list)
    display_bounds_m: list[float] = Field(min_length=6, max_length=6)
    seed_bounds_m: list[float] | None = Field(default=None, min_length=6, max_length=6)
    seed_points_m: list[list[float]] | None = Field(default=None, min_length=1, max_length=4096)
    seed_origin_m: list[float] | None = Field(default=None, min_length=3, max_length=3)
    seed_normal: list[float] = Field(default_factory=lambda:[0,0,1], min_length=3, max_length=3)
    seed_grid: list[int] = Field(default_factory=lambda:[14,14], min_length=2, max_length=2)
    color_range: list[float] = Field(default_factory=lambda:[0,300], min_length=2, max_length=2)
    direction: Literal["both","forward","backward"] = "both"
    max_propagation_m: float | None = None
    stream_mode: Literal["lines","tubes"] = "lines"
    geometry_opacity: float = .55
    camera_position_m: list[float] | None = Field(default=None, min_length=3, max_length=3)
    camera_center_m: list[float] | None = Field(default=None, min_length=3, max_length=3)
    camera_up: list[float] = Field(default_factory=lambda:[0,1,0], min_length=3, max_length=3)
    parallel_scale_m: float | None = None
    width: int = 2000
    height: int = 1375
    line_width: float = 1.8
    tube_diameter_m: float = .000045
    pure_lines: bool = True
    export_trajectory_samples: bool = False
    export_geometry_context: bool = False
    streamline_display_clip: StreamlineDisplayClip | None = None
    wall_heat_transfer: WallHeatTransfer | None = None


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": False})
def starccm_doctor() -> dict[str, Any]:
    """检查服务版本、STAR路径和本机配置；不启动STAR、不读取凭据。"""
    try:
        config = Config.from_env()
        return {"ok": True, "version": __version__, "config": config.describe()}
    except (ValueError, OSError) as exc:
        return {"ok": False, "version": __version__, "error": str(exc)}


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": False})
def starccm_analyze_monitor_csv(
    csv_path: str, axis: str | None = None, monitors: list[str] | None = None,
    window: Annotated[int, Field(ge=2, le=10000)] = 50,
    max_abs: Annotated[float, Field(ge=0, allow_inf_nan=False)] | None = None,
) -> dict[str, Any]:
    """离线分析已导出 CSV 的末段监测量。默认首列为递增横轴；可指定列名和绝对值上限。直接返回统计，不判定求解收敛。"""
    return analyze(Config.from_env(), csv_path, axis, monitors, window, max_abs)


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": False})
def starccm_inspect(sim_path: str) -> dict[str, Any]:
    """后台检查一个SIM中的区域、边界、报告、截面与解状态；不迭代、不保存。"""
    return manager().submit("inspect", sim_path, {})


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": False})
def starccm_inspect_solution_history(sim_path: str, history_path: str) -> dict[str, Any]:
    """读取指定SIMH的原生帧名和SIM已有标量场景；不计算、不保存SIM或SIMH。"""
    return manager().submit("history_inspect", sim_path, {"history_path": history_path})


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": False})
def starccm_export_history_scenes(sim_path: str, parameters: HistorySceneExport) -> dict[str, Any]:
    """按明确帧名批量导出已有标量场景PNG，显式切换显示器至记录解；按秒选图用recorded_sections。"""
    return manager().submit("history_scene", sim_path, parameters.model_dump(mode="json", exclude_none=True))


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": False})
def starccm_export_recorded_sections(parameters: RecordedSectionsExport) -> dict[str, Any]:
    """直接读取SIMH已有截面，按实际保存时刻输出温度/速度PNG；独立Python进程，无需STAR许可证。"""
    values = parameters.model_dump(mode="json")
    history_path = values.pop("history_path")
    return manager().submit("recorded_sections", history_path, values)


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": False})
def starccm_export_reports(sim_path: str) -> dict[str, Any]:
    """从当前保存解重新计算并导出全部已有报告值、单位、字段函数及input parts。"""
    return manager().submit("reports", sim_path, {})


@mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False})
def starccm_repair_report_inputs(
    sim_path: str,
    bindings: list[InputBinding],
    dry_run: bool = True,
    only_empty: bool = True,
) -> dict[str, Any]:
    """按报告名绑定明确部件名。默认只预览；dry_run=false才在任务目录保存新SIM副本。"""
    return manager().submit("repair_bindings", sim_path, {"bindings": [b.model_dump() for b in bindings], "dry_run": dry_run, "only_empty": only_empty})


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": False})
def starccm_export_section_scene(sim_path: str, parameters: SectionScene) -> dict[str, Any]:
    """导出平滑填充速度、可选矢量图和原始速度采样CSV；参数用tool_contract获取，不运行求解。"""
    return manager().submit("section_scene", sim_path, parameters.model_dump(mode="json", exclude_none=True))


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": False})
def starccm_export_streamline_scene(sim_path: str, parameters: StreamlineScene) -> dict[str, Any]:
    """原生三维Velocity流线、局部灰色几何与可选轨迹CSV；仅显示裁切，不求解、不保存SIM。"""
    return manager().submit("streamline_scene", sim_path, parameters.model_dump(mode="json", exclude_none=True))


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": False})
def starccm_job_status(
    job_id: str,
    tail_lines: Annotated[int, Field(ge=0, le=200)] = 50,
) -> dict[str, Any]:
    """查询后台任务状态与有限日志；只有原生结果成功且源SIM未改写才会标记成功。"""
    return manager().status(job_id, tail_lines=tail_lines)


@mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": False, "openWorldHint": False})
def starccm_cancel_job(job_id: str) -> dict[str, Any]:
    """取消本服务提交的任务；不结束其他STAR或用户应用进程。"""
    return manager().cancel(job_id)


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": False})
def starccm_read_job_result(job_id: str) -> dict[str, Any]:
    """读取任务结构化结果；大型报告保留本机文件路径，避免把整份数据塞入对话。"""
    status = manager().status(job_id, tail_lines=0)
    # Runner-owned paths are resolved by job ID, never supplied by the client.
    result_path = Path(status["job_dir"]) / "result.json"
    if not result_path.is_file():
        return {"status": status, "result": None}
    if result_path.stat().st_size > 2_000_000:
        return {"status": status, "result_path": str(result_path), "inline": False}
    return {"status": status, "result": json.loads(result_path.read_text(encoding="utf-8"))}


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": False})
def starccm_tool_contract() -> dict[str, Any]:
    """读取固定操作、参数与本机验证版本；不加载计算文件。"""
    from .macros import tool_contract
    return tool_contract()


def main() -> None:
    def shutdown() -> None:
        if manager.cache_info().currsize:
            manager().shutdown()
    atexit.register(shutdown)
    try:
        mcp.run(transport="stdio")
    finally:
        shutdown()


if __name__ == "__main__":
    main()
