# STAR-CCM+ MCP

将本机 STAR-CCM+ Java 宏封装成可调用的 MCP 工具：检查 SIM、读取原生报告、修复报告输入部件、导出截面云图与局部三维流线，并可在同一局部视图导出壁面换热系数和剪切应力。服务使用标准 stdio 传输，耗时任务后台执行，并提供进度、日志、结果和取消接口。

`starccm_analyze_monitor_csv` 可[离线检查监测量趋势](docs/TOOLS.md#监测量趋势)，只需授权 CSV 输入目录，不启动 STAR，不运行求解。

`starccm_inspect_solution_history` 可读取指定 `.simh` 的真实历史帧和已有场景。
`starccm_export_history_scenes` 可按帧名批量导出已有温度、速度等标量场景，保留原生视角和图例。
场景显示器会显式绑定到记录解的 representation。详细参数见[历史帧出图](docs/TOOLS.md#历史帧出图)。

安装可选依赖 `uv sync --extra sections` 后，`starccm_export_recorded_sections` 可直接读取 `.simh` 中已经保存的派生截面，按实际物理时刻导出温度和速度图，并记录真实保存时间。此工具使用独立 Python 进程，不需要 STAR 可执行文件或许可证。

本工具连接用户自行安装并获得许可的 Siemens STAR-CCM+。不包含 STAR-CCM+、许可证、求解文件、研究数据或论文图片。

## 安装

Windows 10/11、Python 3.11+、本机可用的 STAR-CCM+ 批处理入口。原生宏验证版本为 21.02.007-R8，其他版本需要重新验证 API。

```powershell
uv sync --frozen
uv run starccm-mcp
```

服务从环境变量读取配置。`STARCCM_ALLOWED_ROOTS` 是允许读取 SIM 的绝对路径 JSON 数组；`STARCCM_OUTPUT_ROOT` 是允许写入的结果根目录；`STARCCM_EXECUTABLE` 是本机 `starccm+.bat` 或可执行文件。示例见 `mcp.example.json`。本机配置和运行结果不提交到仓库。

## 操作原则

- 检查、读报告和导图不运行迭代、不生成网格、不保存源 SIM。运行前后核对源文件大小、保存时间和迭代数。
- 报告值来自当前解的原生报告接口，同时输出字段函数、单位、输入部件及错误信息。无法读取的报告保留错误，不以零补齐。
- 修复报告输入只接受明确对象名。先预览，再显式执行并保存新副本；源 SIM 不覆盖。
- 每个服务串行运行 STAR 任务，避免同时加载多个大模型。取消只停止该服务启动的任务。
- 不提供任意 Java、任意 shell 或任意文件执行工具。

## 参考图的正确制作方式

主流速度为速度矢量在指定流向上的投影；横向速度为与流向正交的速度模。云图采用平滑填充，矢量使用同一切片上的真实速度场。比较不同轴向拉伸结构时固定流量、切片位置、单胞相位、视角和相同物理量的色标，并标注真实的拉伸倍数。局部放大与说明文字在原生结果导出后排版，不从论文参考图片复制数据或涡旋结论。

三维流线可用独立种子盒集中播种。可选`wall_heat_transfer`从真实流体侧流固界面提取壁温和传导热流，以现场新求的截面bulk静温构造signed h；近零温差点单独排除，面积均值由原生表面积分计算。流线、h及剪切应力使用同一显示盒与相机，并提供保留完整图的无色条panel导出。

代码保存在独立 MCP 目录；具体图、配置与源数据保存在用户选择的 `starccm/data` 子目录。参见[工具参数](docs/TOOLS.md)、[图形显示约定](docs/FIGURE_STYLE.md)和[本机验证记录](docs/VALIDATION.md)。

## 开发与验证

```powershell
uv run python -m unittest discover -s tests -v
uv run python scripts/smoke_mcp.py
```

单元与协议测试不需要 STAR 许可证。真实 SIM 的检查与导出验证需要本机 STAR 及相应许可。软件/API 兼容性与真实模型结果质量是独立事项，测试结果不会替代网格、收敛或物理模型判断。

协议 SDK 使用官方维护的 1.x 分支并锁定 `<2`，与本机已有 MCP 服务保持一致；接口依据[官方 Python SDK 1.x 文档](https://py.sdk.modelcontextprotocol.io/v1/)。
