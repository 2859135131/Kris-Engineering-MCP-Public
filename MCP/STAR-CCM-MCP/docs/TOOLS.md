# 工具与任务

| MCP 工具 | 用途 | 是否保存 SIM |
|---|---|---|
| `starccm_doctor` | 检查本机配置 | 否 |
| `starccm_analyze_monitor_csv` | 读取已导出的监测量 CSV，检查末段波动和绝对值上限 | 否，不启动 STAR |
| `starccm_inspect` | 区域、边界、报告、截面与当前解的对象清单 | 否 |
| `starccm_inspect_solution_history` | 指定 SIMH 的帧名、记录字段和 SIM 中已有标量场景 | 否 |
| `starccm_export_history_scenes` | 按已保存帧名批量导出已有原生标量场景 | 否 |
| `starccm_export_recorded_sections` | 按真实物理时间直接读取 SIMH 已保存的派生截面并出图 | 否，不启动 STAR |
| `starccm_export_reports` | 读取所有已有报告，包括字段、单位、输入对象与错误 | 否 |
| `starccm_repair_report_inputs` | 按明确对象名修复报告/截面/网格操作的输入绑定 | 默认预览；执行时另存新副本 |
| `starccm_export_section_scene` | 平滑填充主流/横向速度云图与可选投影矢量 | 否 |
| `starccm_export_streamline_scene` | 原始三维Velocity局部流线、可选壁面h/剪切云图及原生表 | 否 |
| `starccm_job_status` | 查询进度、终态与日志尾部 | 否 |
| `starccm_read_job_result` | 读取结构化结果和输出路径 | 否 |
| `starccm_cancel_job` | 取消本服务启动的任务 | 否 |
| `starccm_tool_contract` | 查看固定操作的参数约定 | 否 |

一次调用 `inspect/export/repair` 只代表任务提交。客户端应继续查询 `starccm_job_status`，成功后读取结果。原生宏运行错误、报告不存在、输入对象不存在、结果不完整或源文件变化，都应作为错误报告，不能宣称任务完成。

## 监测量趋势

`starccm_analyze_monitor_csv` 直接返回结果，不用轮询。只需设置 `STARCCM_ALLOWED_ROOTS`，输入为其中不超过 32 MiB 的 UTF-8 CSV。第一行是唯一列名，逗号或分号分隔，使用小数点。默认第一列为横轴，其余为监测量，也可显式选择 1–16 列。

```json
{"csv_path":"D:/demo/monitors.csv","axis":"Iteration","monitors":["Continuity"],"window":50,"max_abs":0.0001}
```

横轴须严格递增；重新开始迭代的记录请分开分析。`window` 取末尾 2–10000 个样本，默认 50。按原始样本等权计算均值、总体标准差、极值、末值减首值和绝对峰值。仅在窗口完整且指定 `max_abs` 时，`within_max_abs` 才表示该列所有窗口样本是否在上限内，否则为 `null`。不同量纲宜分开设限。不自动归一化，也不据此断言求解收敛。

## 历史帧出图

先调用 `starccm_inspect_solution_history`，同时提供 `sim_path` 和明确的 `history_path`。
SIM 与 SIMH 均须处于 `STARCCM_ALLOWED_ROOTS` 内。根据返回的实际帧名、场景名和显示器名称选择出图。

```json
{
  "sim_path": "D:/CFD/cases/transient.sim",
  "parameters": {
    "history_path": "D:/CFD/cases/transient.simh",
    "scenes": [
      {"name": "Fluid Temperature", "scalar_displayer": "Scalar 1", "color_range": [300, 600]},
      {"name": "Fluid Velocity", "scalar_displayer": "Scalar 1", "color_range": [0, 10]}
    ],
    "state_names": ["State 42", "State 90", "State 150"],
    "width": 1800,
    "height": 1200
  }
}
```

`state_names` 必须使用清单中的确切帧名。原生 `RecordedSolutionView` 的时间、迭代和时间步 selector 数值独立于帧名选择，工具不会把它们标成实际帧元数据。
`history_images.json` 记录实际帧名、字段、显示单位及色阶，物理时间留空。每个任务最多 200 张图，历史清单最多 5000 帧。按秒选图并读取真实保存时间，可使用下面的 `starccm_export_recorded_sections`。

宏将场景的显示器显式绑定至 `RecordedSolutionView` 的 representation，再更新场景和导图。
仅切换视图中的帧名并不能保证原场景随之改变。相机、部件、字段、单位和图例沿用已有场景。
`color_range` 使用该显示器保存的单位，且需要唯一标量显示器，存在多个时应指定 `scalar_displayer`。
若原场景还包含其他标量显示器，它们也会跟随记录解，字段与色阶保持原设置。

此操作不运行求解器，不创建快照，不清除历史，不保存 SIM。
服务和宏都会核对输入 SIM、SIMH 的大小和修改时间。结果需要有对应的兼容 SIM 和所需字段的 SIMH。

## 不启动 STAR 的已记录截面出图

安装 `uv sync --extra sections`，或 `pip install "starccm-mcp[sections]"`。
此工具只需 `STARCCM_ALLOWED_ROOTS` 和 `STARCCM_OUTPUT_ROOT`，不要求 `STARCCM_EXECUTABLE` 或 STAR 许可证。

```json
{
  "parameters": {
    "history_path": "D:/CFD/cases/transient.simh",
    "times_s": [172800, 1296000, 2505600],
    "sections": ["Plane Section 1", "Plane Section 2"],
    "region": "Fluid"
  }
}
```

`times_s` 接受 1–16 个不同的非负秒数，`sections` 接受 1–8 个不同的、已经记录的派生部件名称。
`region` 默认 `Starccm`。每个请求时刻选取最近的真实保存帧，不做时间插值。
温度和速度字段固定为保存的 `TemperatureFieldFunction` 与 `VelocityMagnitudeFieldFunction`。

独立 Python 进程读取本地普通 HDF5 数据集，只输出 `T1.png`、`V1.png` 等温度/速度配对图及 `sections.json`。
元数据包括实际状态名、请求秒数、真实保存秒数、原始面值域、面数、图片文件名和横向显示比例。
服务核对每个请求的完整配对图片和元数据，成功后才能将任务标为 completed。输入 SIMH 的大小和修改时间在运行前后均会核对。

图片采用 Y 长向、Z 向上、X 法向并稍微偏转多切面的固定视角，横向尺寸可能为展示而放大，实际比例记录在 `transverse_scale`。
图中顶点标量为相邻保存面值的平均，再在同一面内插值。每张图的色阶独立取其原始保存面值的最小值和最大值，温度用 K、速度用 m/s。
此工具读取已有派生截面，不能生成新的切面或恢复未记录的三维体场。只支持本地普通 HDF5 对象，不读取外部链接、外部存储、虚拟数据集或用户表达式。

## 截面示例

下面使用示例路径与示例物理范围，不包含计算数据。所有空间尺寸以米为单位。

```json
{
  "sim_path": "D:/CFD/cases/gyroid.sim",
  "parameters": {
    "regions": ["Fluid"],
    "origin_m": [0, 0, 0],
    "normal": [0, 1, 0],
    "flow_direction": [0, 0, 1],
    "camera_up": [0, 0, 1],
    "camera_width_m": 0.04,
    "primary_range": [0, 100],
    "secondary_range": [0, 30],
    "width": 1600,
    "height": 1000,
    "vectors": true,
    "vector_mode": "in_plane",
    "export_legend_images": false
  }
}
```

`normal` 是切面法向，`flow_direction` 是实际主流方向，不能照搬参考论文中的字母轴。主流速度 `u_parallel = V·e`，横向速度 `u_perp = sqrt(|V|² - (V·e)²)`；矢量投影到切面。色标表示有量纲的实际速度。若需要归一化速度，必须明确参考速度和定义，不把有量纲结果直接改标签。

纵切面可使用上例的Y法向、Z流向，此时`in_plane`箭头是 `(Ux,0,Uz)`；它展示切面内流动，不能等同于横截面的二次流涡旋。要直接比较横向涡旋，可取法向与流向都为Z、camera_up为Y，并用`vector_mode="transverse"`得到`(Ux,Uy,0)`。`transverse`先去掉流向分量，再投影到切面；长度及统计量均以最终切向向量的模为准。默认箭头长度相同以表示方向，也可明确启用下述幅值长度模式。`export_legend_images=true`可额外导出原生色条图，供统一排版。

## 原始速度点阵采样

在同一`section_scene`请求中设置`export_vector_samples=true`，可额外导出任务目录中的`vector_samples.csv`。默认关闭，不改变既有出图；即使`vectors=false`也可导出样本。`sample_columns`与`sample_rows`是节点数，默认85和43，各限5–300且乘积最多60000。原生PlaneProbePart的分辨率表示区间数，适配器使用`columns-1`与`rows-1`，避免多出一行、一列。

点阵覆盖当前相机的物理宽度及按图幅宽高比计算的高度，中心投影回原选定切面。屏幕右向为`camera_up × normal`，上向为切面内正交化后的`camera_up`；实际角点、中心、方向、全局坐标包围盒及节点间距都记录在`result.json`的`vector_samples`中。行列数分别控制两个方向的规则间距，不随原生箭头的显示网格或近壁省略规则改变。

采样通过原生`XyzInternalTable`、`Data on Vertices=true`完成；固定导出未经归一化或遮罩乘法处理的全局Velocity X/Y/Z三个分量、WallDistance以及Laboratory坐标X/Y/Z。速度列单位设为m/s，距离与坐标列设为m；原生表头与实际读回单位一同记录。`column_units`保留STAR原生单位后缀，因此可能带有空格和括号，例如` (m/s)`。CSV始终是固定的任务内文件，不接受用户指定表达式、任意字段或输出路径。`vector_mode`影响原生箭头显示，不改这份原始全局速度数据；例如XZ图应按原坐标投影使用相应速度分量，不能照搬参考图的坐标轴。

原生表可能只返回有流体支持的点，数量可少于请求节点总数；也可能含非有限值，元数据分别记录原生行数与有限行数。缺少的位置不补值，不用常数1宣称流体有效性。外部矢量绘图应过滤非有限值与方向未定义的零速点，并用原生流体轮廓检查整支箭头是否在域内；不能把箭头截短后仍声称完整保留。

下面三个字段可加入既有截面请求；物理窗口沿用该请求的相机与切面设置：

```json
{
  "export_vector_samples": true,
  "sample_columns": 85,
  "sample_rows": 43
}
```

## 绑定修复示例

```json
{
  "sim_path": "D:/CFD/cases/model.sim",
  "bindings": [
    {"kind": "report", "target": "Mass Flow Inlet", "inputs": ["Fluid/Inlet"]}
  ],
  "dry_run": true,
  "only_empty": true
}
```

对象名应来自当前 SIM 的检查结果。`only_empty=true` 防止无意替换已有绑定；`dry_run=false` 才执行并写入任务目录的新 `repaired.sim`。修复输入并不自动保证报告的物理定义正确，例如壁面温度、固体截面温度和固体体积温度应分别使用相应定义。

## 箭头样式

`vector_sampling="uniform"`在屏幕平面均匀抽样，`vector_grid`控制横向采样数；纵向数按图像宽高比设置，避免把全局法向分量当作屏幕纵向数而只显示一排箭头。`vector_sampling="mesh"`沿用原生网格节点抽样。默认细短箭头使用`vector_length_fraction=0.008`、`vector_line_width=0.65`、`vector_tip_scale=0.5`，具体数值须按最终图幅核对。

这些参数只影响显示，不改变速度值。默认`vector_length_mode="constant"`沿用固定长度以表达方向，速度大小由底图色标表示。连续RGB色表、平滑填充及清晰留白参见[作图约定](FIGURE_STYLE.md)。

常规矢量图使用`vector_density="uniform"`、`vector_sampling="uniform"`和`vector_length_mode="magnitude"`。`vector_length_scale_s`规定共同物理比例：`L[m] = |V_plane|[m/s] × scale[s]`，例如`3e-6`使100 m/s对应0.3 mm，不按各算例的最大速度重新归一化。底图仍表示横向速度，箭头则使用所选的真实切面投影矢量，两者含义分别记录在元数据中。均匀网格的间距不编码速度，没有分档密度图例。

原生实现使用`MAGNITUDE`与`DIRECT`。STAR21的DirectLength数量对象标为米，拒绝秒单位；适配器明确将矢量显示单位设为m/s，把上述比例数值写入原生DirectLength，并同时记录API单位及物理比例。不要直接把原生量的单位改为秒。比较多构型时保持共同的`vector_length_scale_s`、采样数、视角和图幅，实际最大箭头长度可随真实速度变化。

`vector_constant_tip_size=false`使头部随箭头长度缩放。`vector_glyph_style`限定为原生`filled_2d`、`wireframe_2d`、`head_3d_tail_2d`；默认填充二维箭头。箭头头部大小由`vector_tip_scale`控制，杆宽由`vector_line_width`控制，须按最终排版尺寸检查。

`vector_wall_clearance_m`规定最低离壁距离，`vector_wall_clearance_factor`规定相对本地箭头长度的余量。后者0表示关闭，启用时须在1–10之间，通常用1.25。`vector_wall_padding_m`是另加的图形余量，默认0，可给杆宽、抗锯齿和场插值误差留出空间；它加在最大值之外，不改变最低离壁距离的含义。正值可用于幅值模式，也可显式开启固定长度模式的独立scalar clip；固定长度模式此时须同时使用均匀密度和均匀采样。

幅值模式及显式开启额外余量的均匀固定长度模式建立连续长度场`margin = WallDistance - max(minimum_clearance, factor × local_glyph_length) - padding`，将它绑定到独立的原生coloring scalar，并设置`ClipMode.MIN`、下限`1e-12 m`和恒定黑色色表。幅值模式的`local_glyph_length`为速度模乘共同物理比例，固定长度模式则为`camera_width_m × vector_length_fraction`。原生显示在采样处按margin隐藏不满足条件的整支glyph；不对箭头几何剪去头部或杆。VectorDisplayQuantity始终绑定未经遮罩缩放的真实切向速度；幅值模式按其模缩放箭头长度，固定长度模式用指定物理长度表达方向。不把0/1条件乘进速度。底图及矢量输入都使用完整原切面，完整场范围也保留在元数据中。

幅值模式按本地速度计算余量，避免用全域最大箭头长度挖出过宽的近壁空白带；不截断已画出的箭头。WallDistance针对壁面，开放入口/出口或人为放大框的边缘仍需按视图位置核查。被省略的近壁种子不表示速度为零。未开启额外余量的旧固定长度模式及分档密度模式保留原掩码实现以兼容旧任务，并以不同的`vector_seed_guard_method`标记，不能与独立scalar clip方式混用。

下面一组显示参数可加入截面请求。它按100 m/s对应0.3 mm的比例绘制，最低离壁0.1 mm并另加0.05 mm图形余量；视图不同应重新核对最终尺寸和边缘，不作为所有模型的通用最优值。

```json
{
  "vector_density": "uniform",
  "vector_sampling": "uniform",
  "vector_grid": 125,
  "vector_length_mode": "magnitude",
  "vector_length_scale_s": 0.000003,
  "vector_wall_clearance_m": 0.00010,
  "vector_wall_clearance_factor": 1.25,
  "vector_wall_padding_m": 0.00005,
  "vector_glyph_style": "filled_2d",
  "vector_constant_tip_size": false,
  "vector_line_width": 1.6,
  "vector_tip_scale": 0.65
}
```

启用这种防护时，`vector_seed_guard_method`为`native_coloring_scalar_clip`。`vector_display_field_function == vector_planar_field_function`且输入为原切面，证明显示仍使用真实矢量；独立的`vector_seed_coloring_field_function`等于margin字段。元数据记录实际coloring Clip、AutoRange、米单位、全黑色表控制点，以及`native_vector_spacing_mode`和原生读回的`vector_grid_actual`。`vector_seed_margin_definition/dimensions/units/statistics`记录完整切面的余量场；若其最大值不超过下限，则没有满足条件的区域。不能只按相同参数或文件名复用旧掩码或切面阈值实现的图。

若需要“数值越大，箭头越密”，使用`vector_density="transverse_speed"`。原生矢量显示幅值按横向速度分为五档（默认0–5、5–15、15–30、30–60、60–200 m/s），每档分别采用24、36、54、80、110的屏幕网格分辨率。方向仍由切面内真实速度决定，箭头长度固定；底图及密度同时编码横向速度。所有构型须使用相同档位、相机和图幅；这是分档视觉编码，不等同于线性比例或物理涡旋数量。原生数据超出档位时任务报错，要求显式扩大共同范围。

速度密度模式保留供旧任务使用，只允许固定箭头长度；与`vector_length_mode="magnitude"`同时使用会报错，因为密度模式的显示幅值已经换成横向速度，不能再把它称为真实面内速度的幅值。常规矢量图无需该模式。原生PNG应保留并与同视角标量图的流体轮廓核对；不通过裁掉越界箭头来制造完整箭头的外观。

## 局部三维流线

`starccm_export_streamline_scene`使用独立的`streamline_scene`操作，沿完整流体区域内原始三维`Velocity`积分。它不使用二维投影矢量，不把切面内流线称为三维轨迹。默认种子位于指定平面与种子盒的交集，固定位置距离场与原生ThresholdPart限制种子；可选固定坐标点模式见下文。六个原生ClipPlane限制显示范围。裁切不修改流体区域或求解网格，流线可先离开显示盒后再次进入。

### 固定坐标点播种

需要逐点对应不同算例时，可传`seed_points_m: [[x,y,z], ...]`，为1–4096个互不重复的有限Laboratory坐标，单位米，列表顺序就是稳定的种子ID。适配器为每个坐标创建一个原生`PointPart`，指定所选流体区域并关闭随动，使用这些部件作为`StreamPart`的源；不会改用各算例切面网格顶点。种子可位于显示盒外，后续积分仍在完整流体区域进行。此模式下原有平面、法向和播种盒参数仍保留在请求与元数据中，但标记为未用于播种，不能把它们误认为实际种子位置。

渲染前，`explicit_seed_probe.csv`和对应JSON读取每点的原始速度模、`WallDistance`与实验室XYZ。必须逐点有流体数据、速度为正、距壁大于1 μm，且返回坐标距请求坐标不超过1 nm；缺失、非有限、重复、坐标偏移或靠墙点会让任务失败，保留诊断，不能按算例分别静默删点。

固定点模式将原生SourceSeed的u/v采样上限设为80×80并关闭随机化。`On Ratio`是STAR自动重算的可用顶点数与最大采样点数之比，不以“必须为1”作为完整性判据。适配器另外导出`explicit_seed_trajectories.csv`中的真实原生`StreamPart`顶点；每个请求种子须在该实际轨迹数据中有10 nm以内的顶点匹配，全部命中、有限值和行数核验通过才完成。`explicit_seed_trajectory_check.json`保留每个ID的最近距离、缺失ID以及实际OnRatio。轨迹顶点没有独立路径ID，顶点行数不能称作流线条数或流量。

相同构型不同尺度的对应点，应由调用方依据真实几何定义和检查，再把各算例的坐标列表交给工具。固定坐标并不自动证明孔道相位相同，也不保证真实流线形状相同；不得为得到相似线形而移动曲线或替换速度场。

所有空间尺寸为米。`display_bounds_m`顺序固定为`[xmin,xmax,ymin,ymax,zmin,zmax]`；`seed_normal`为非零法向，适配器归一化。平面须穿过种子盒内部。`seed_grid`默认14×14，每轴2–80，对应原生SourceSeed的u/v最大采样点数控制。本工具固定Randomize=false，按原生部件顶点播种，实际点数由可用顶点和自动On Ratio抽样决定；它不保证新建14×14或其他尺寸的均匀点阵。`direction`可选`both`、`forward`、`backward`。积分器固定使用`SRK_ADAPTIVE`，初始步长0.2个网格单元、自适应范围0.01–0.5、误差1e-6、最多4000步；`max_propagation_m`控制传播距离。

`seed_bounds_m`可单独指定同顺序的六个种子盒边界，省略时等于显示盒，保留原有行为。种子盒须有正尺寸且完全位于显示盒内，种子平面须穿过种子盒内部；平面原点本身可在盒外。较小的种子盒用于从局部孔道播种密集轨迹，显示盒与相机仍保持原范围。种子盒只限制初始点，不限制后续三维积分。元数据分别记录`streamline.seed_bounds_m`、实际`seed_roi_definition`及`scene.display_bounds_m`，不能把两种盒子混为流动域。

`stream_mode="lines"`默认绘制连续线，`line_width`默认1.8；可改为`"tubes"`并用`tube_diameter_m`设置显示直径，默认45 μm。该直径只是图形显示宽度，不表示流管的真实截面积或质量流量。`geometry_opacity`默认0.55，灰色几何来自`solid_regions`的边界。`pure_lines=true`另外导出隐藏几何后的原生线图，不改变速度、种子或积分参数。

`export_geometry_context=true`可额外导出`geometry_only.png`，默认关闭，开启时须指定`solid_regions`。该图使用同一原生实体边界、灰色、相机、尺寸和六个场景裁切面；仅在本次附加导出期间将实体不透明度设为1、流线显示器不透明度设为0，并隐藏色条与坐标轴。随后在`finally`中恢复原实体/流线不透明度、色条、坐标轴以及原平行相机，原有流线PNG在附加图之前已经导出。`result.geometry_context`记录附加图的部件、原生颜色、不透明度、相机和裁切面，以及实际恢复状态。此图用于辨认真实孔道几何，不含速度、温度等标量；不重建轨迹、不更改源数据，也不保存SIM。

以下为通用示例，无研究数据或本机路径：

```json
{
  "sim_path": "D:/CFD/cases/model.sim",
  "parameters": {
    "fluid_regions": ["Fluid"],
    "solid_regions": ["Solid"],
    "display_bounds_m": [-0.005,0.005,-0.005,0.005,-0.015,0.015],
    "seed_origin_m": [0,0,-0.014],
    "seed_normal": [0,0,1],
    "seed_grid": [14,14],
    "color_range": [0,300],
    "direction": "both",
    "max_propagation_m": 0.06,
    "stream_mode": "lines",
    "geometry_opacity": 0.55,
    "camera_position_m": [-0.06,0.04,-0.05],
    "camera_center_m": [0,0,0],
    "camera_up": [0,1,0],
    "parallel_scale_m": 0.018,
    "pure_lines": true,
    "export_trajectory_samples": true
  }
}
```

色标为`mag(Velocity)`，单位m/s，默认共同范围0–300。相机为平行投影，`parallel_scale_m`是竖向半高；比较多构型时固定同一物理窗口、色标、视角与图幅。输出`streamlines.png`、可选`streamlines_only.png`与`trajectory_samples.csv`，实际字段、积分器、方向、种子、Volume Mesh表示、六个裁切面和相机读回值写入`streamline_metadata.json`。相机请求值单独以`requested_camera_*`保留，STAR可能沿相同观察方向自动调整相机距离；平行缩放从原生ScalarPhysicalQuantity读取SI数值，线宽和流管显示直径也从原生getter读回。源文件与迭代保护仍由`result.json`记录。

轨迹CSV使用原生XyzInternalTable的顶点数据，固定输出原始速度模与Laboratory坐标X/Y/Z，列单位明确设为m/s与m。样本包含整条积分轨迹，可能位于显示盒外；不能把全部行数当作可见点数、独立种子数或流线条数。表不提供连通轨迹标识，单凭行序不应自行连接不同流线。裁切视图中的转向或旋涡判断须结合实际三维轨迹及坐标，不从参考图复制结论。

### 仅裁切流线显示

`streamline_display_clip`可进一步限制流线的显示段，同时保持灰色实体、六个场景裁切面和相机不变。它只支持`stream_mode="lines"`。定义为实验室坐标下的有符号距离：`s = (Position-origin_m)·normalize(normal)`，只显示`minimum_m <= s <= maximum_m`的原生线段。例如：

```json
"streamline_display_clip": {
  "normal": [0.6, 0.8, 0],
  "origin_m": [0, 0, 0],
  "minimum_m": -0.003,
  "maximum_m": 0.010
}
```

`normal`须非零，`origin_m`省略时等于`camera_center_m`，距离上下限须有限、严格递增并与显示盒内部相交。参数是固定的数值与坐标，不接受任意字段或表达式。适配器在完整的原生`StreamPart`之后创建`ThresholdPart`，再由原生`ScalarDisplayer`绘制一维线数据；没有压缩或重定位曲线，也没有对速度场加遮罩后重新积分。灰色几何仍直接来自原始实体边界，仅使用原来的场景裁切盒。

`explicit_seed_probe`、`explicit_seed_trajectories.csv`和完整的可选`trajectory_samples.csv`始终检查或导出未过滤的原始`StreamPart`，不会因显示裁切而静默丢失起点。开启此选项会额外导出`display_streamline_samples.csv`，包含显示`ThresholdPart`的原始速度模与实验室XYZ，单位m/s、m；它已通过距离阈值，但仍可能超出六个场景裁切面的图像范围。实际显示部件、输入部件、字段定义、法向、原点、原生读回距离范围和类型记录在`scene.streamline_display_clip`中。图片应标注为局部显示，不能据裁切后的宽度或线数推断真实流量变化。

## 同位局部壁面换热与剪切应力

`streamline_scene`可增加`wall_heat_transfer`对象，在同一次只读加载中导出流线、局部壁面h和壁面剪切应力。例：

```json
"wall_heat_transfer": {
  "bulk_section_z_m": [-0.014, -0.007, 0, 0.007, 0.014],
  "h_range": [0, 60000],
  "shear_range": [0, 1500]
}
```

z位置必须为2–129个严格递增的有限数，单位m，完整覆盖显示盒的z区间。每个位置新建原生PlaneSection，输入完整的所选流体区域，再以原生MassFlowAverageReport求静温`Temperature`。Signed Mass Flow固定为false，即以绝对法向质量通量加权，延续常规截面报告口径；不等同于存在回流时的净焓混合温度。现场求得的Tb逐段线性插值，未引用旧报告值或用户任意表达式。显示范围内禁止外推。当前定义固定使用实验室坐标z为轴向。

真实壁面由BoundaryInterface的两侧Region归属解析，只选所列fluid_regions与solid_regions之间的流体侧InterfaceBoundary。不会依据中文/英文边界名称猜测，不加入普通外壁，也不将流固两侧重复相加。壁温为该流体侧边界的静温；入流体热流密度为`-BoundaryConductionHeatFlux`，单位W/m²，负号来自原生向域外为正的约定。固定定义：

`h_b(x) = -BoundaryConductionHeatFlux(x) / [Temperature_wall(x) - Tb(z)]`。

仅当`abs(Tw-Tb)>1 K`时h有效。近零温差点从h图、h表和h统计中排除，保留原始温度、热流、ΔT与有效标志。负温差、反向热流和负h均保留，不取绝对值。原生`LocalHeatTransferCoefficient`是近壁单元到壁面的网格相关系数，不能代替这里基于bulk温度的h。剪切应力采用原生向量`WallShearStress`的模，单位Pa。

局部壁面用与display_bounds_m相同范围的原生ThresholdPart裁选；图像再使用同一组六个ClipPlane与同一平行相机。`wall_h.png`和`wall_shear.png`为NODE_SMOOTH平滑填充云图；`streamlines_panel.png`、`wall_h_panel.png`和`wall_shear_panel.png`保留相机与尺寸但隐藏原生色条、坐标轴，供共享色条拼图。完整原生图同时保留。h使用紫—橙—黄的连续RGB控制点，剪切应力使用蓝绿—黄；原生实际颜色点与范围写入元数据。跨算例范围应统一；真实最小/最大值及h低于/高于色标的有效面积率另行记录，不能以截断颜色隐藏数据范围。

`bulk_temperature.csv`记录每个新建切面的Tb、原生带符号质量流量及加权设置。`wall_native_samples.csv`记录局部全部壁面的Tw、入流体q、Tb、ΔT、tau、有效标志及实验室XYZ；`wall_h_samples.csv`记录有效子集的Tw、q、Tb、ΔT、signed h、tau及XYZ。两者由原生XyzInternalTable以`Data on Vertices=false`提取，明确设置SI单位，检查行数、有限性与h恒等式；所有原生表头、单位和输入部件均记录。face样本不是等面积样本，表的h p99为非加权样本分位数，不能称面积分位数。

面积均值来自原生SurfaceIntegralReport积分除以相同选面面积；记录h有效/无效面积率、负h、负ΔT、反向热流、局部热量及原生极值。全界面只读取总面积和净入流体热量作为选面与符号核对，不导出全域数百万行。若当前模型具有`UserSpecifiedEnergySource`，额外读取实际固体总热源和源密度极值；不强制假定固定体积热源。元数据保存于`wall_heat_transfer_metadata.json`和最终result的同名对象。

## 版本与限制

- 独立本机批处理进程，不连接正在打开的 GUI 会话，因此 GUI 未保存的变更不会进入结果。
- 不提供自动求解、自动网格生成、任意材料改写或任意宏执行；这些工作需要独立的明确工具接口和验证。
- 多服务实例同时加载大文件仍可能争用内存/许可；运行期间避免另行批量启动相同任务。
- Linux/其他 STAR 版本的原生调用未经本机验证，不作为已支持平台交付。
