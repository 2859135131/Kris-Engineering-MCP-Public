# solidwork-mcp

在 Windows 本机通过 MCP stdio 检查与提取 STEP 几何、计算质量属性、测量间隙和实体干涉，或在 SOLIDWORKS 中建零件、布置组件、导出装配和视图。0.4.0 提供 15 个工具。STEP 工具可独立运行。桌面操作需要已安装并获得授权的 SOLIDWORKS。

## 安装和验证

在[总仓库根目录](../../README.md)使用 Python 3.11+ 和 uv。安装器会为本服务创建 Python 3.13 虚拟环境。

```powershell
python install.py solidworks
cd MCP\SOLIDWORKS-MCP
.\.venv\Scripts\python.exe -X utf8 smoke_test.py
.\.venv\Scripts\python.exe -X utf8 -m unittest discover -v
```

第一项测试通过 stdio 核对 15 个工具并检查非法输入。第二项用临时几何和模拟对象验证提取、回读、干涉、质量属性、单位换算、组件变换、视角恢复及文件保护。两项测试默认都不连接 SOLIDWORKS。可选的 `smoke_test.py --desktop` 会读取运行状态和活动模型，输出可能包含本机文档路径。使用 `--step "D:\demo\sample.step" --validate` 可检查自己的测试文件。

按[配置指南](../../docs/setup.md)合并生成的 `solidworks` 条目。若客户端已注册同一服务，请只保留一个入口。也可在本目录运行 `uv sync --locked --python 3.13 --no-dev`，将 `run.cmd` 用作本地 stdio 启动脚本。服务自报名称为 `solidwork-mcp`。

## 从检查到提取

1. 用 `step_inspect` 列出测试文件的图层、几何编号和坐标范围。检查 `flat_extraction_supported`，确认文件支持按编号提取。
2. 根据图层和几何范围选定对象。用 `step_extract` 导出单件，或将互不重叠的编号列表交给 `step_extract_assembly`。每组使用唯一的英文名称，可含数字、下划线和短横线。编号仅对当前文件版本有效。
3. 用 `step_validate` 回读新文件，核对实体数、几何有效性及毫米包围盒。需要原生文件时，再指定一个新的空目录调用 `solidworks_import_step_native`，核对输出中的外部引用和缺失引用。

| 工具 | 操作 |
| --- | --- |
| `step_inspect` | 分页读取实体、曲面模型、图层和近似范围 |
| `step_layer_members` | 按完整图层名列出几何编号 |
| `step_extract` | 将所选几何及其依赖写入新 STEP |
| `step_extract_assembly` | 按组写入独立组件，保留原坐标和尺寸 |
| `step_export_assembly` | 将多个 STEP 按坐标、转角和颜色组装为 AP242 并回读验证 |
| `step_validate` | 通过 Open CASCADE 回读并统计实体、壳、面和包围盒 |
| `step_mass_properties` | 读取封闭实体的体积、表面积和形心；提供均匀密度后计算质量 |
| `step_clearance` | 比较两个 STEP，返回最近点、距离、相交体积和计算状态 |
| `solidworks_create_part` | 用封闭草图轮廓和拉伸特征新建可编辑的 SLDPRT，可同时导出 STEP |
| `solidworks_create_assembly` | 复制独立零件并按坐标固定到新 SLDASM，检查文件引用，可同时导出 STEP |
| `solidworks_export_view` | 核对活动模型路径后导出新 BMP，默认恢复方向、缩放和平移 |
| `solidworks_status` | 查看注册信息、进程和打开的文档，不启动程序 |
| `solidworks_inspect_active` | 查看活动文档和已加载组件的实体、面及固定状态 |
| `solidworks_open_step` | 在桌面程序中打开本地 STEP，默认允许启动程序 |
| `solidworks_import_step_native` | 复制 STEP、导入并保存原生文件，检查引用，默认允许启动程序 |

## STEP 质量属性

例如 `step_mass_properties(path="D:/demo/box.step", density_kg_m3=7850)`。仅在已知均匀密度时提供该参数；省略时 `mass_kg` 为空，仍返回体积（mm³）、表面积（mm²）和体积形心（mm）。不自动猜材质。边长 10 mm 的立方体在此示例密度下为 0.00785 kg。

每个实体实例分别计入，未做布尔并集：重叠体积和贴合面会重复计算。含独立曲面的文件请先提取封闭实体。不会启动 SOLIDWORKS。

## 原生建模示例

在运行中的 SOLIDWORKS 会话中，依次将以下参数交给两个工具。示例在本地写入新文件，每次运行需选择新的空目录。默认使用已安装的零件和装配模板，也可用 `template` 指定本机的 `.prtdot` 或 `.asmdot` 文件。两个创建工具默认 `launch=false`、`export_step=true`。

**第一步**　调用 `solidworks_create_part` 建一个带孔的矩形底板。外轮廓和内圆在同一草图上。第二次拉伸从底板顶面开始，形成同轴凸台。保存后关闭本次创建的零件，避免装配时与副本同名。

```json
{
  "output_dir": "D:/demo/part",
  "name": "RingPlate",
  "features": [
    {"name": "Plate", "depth_mm": 10, "profiles": [{"rect": [0,0,80,50]}, {"circle": [0,0,12]}]},
    {"name": "Collar", "z_mm": 10, "depth_mm": 5, "profiles": [{"circle": [0,0,18]}, {"circle": [0,0,12]}]}
  ],
  "close_after_save": true
}
```

长度单位为 mm。草图在 XY 平面，拉伸沿 +Z。矩形参数为中心 X、中心 Y、宽、高，圆参数为中心 X、中心 Y、半径。多边形使用 `{"polygon":[[0,0],[40,0],[0,20]]}`，首点无需重复。每个零件支持 1 至 64 个拉伸，每次拉伸支持 1 至 128 个闭合轮廓。`merge` 默认为 true。轮廓要避免自交和相切。草图保留可编辑几何，未自动添加全约束尺寸。

**第二步**　调用 `solidworks_create_assembly` 放置两件底板。第二件先绕自身 Z 轴旋转 90°，再沿全局 X 轴平移 105 mm。

```json
{
  "output_dir": "D:/demo/assembly",
  "name": "PlatePair",
  "components": [
    {"path": "D:/demo/part/RingPlate.SLDPRT"},
    {"path": "D:/demo/part/RingPlate.SLDPRT", "offset_mm": [105,0,0], "angle_deg": 90, "color": [0.2,0.5,0.7]}
  ]
}
```

支持 1 至 256 个组件，RGB 取值为 0 至 1。仅使用独立的本地 SLDPRT。请先关闭同名零件，避免从不同目录输入同名文件。实例按坐标固定，未建立配合或求解运动。核对返回的 `references.self_contained`、`outside` 和 `missing`，移动时保留整个装配目录。可用 `step_validate` 回读装配 STEP，示例应得到 2 个实体，外包尺寸为 170 × 80 × 15 mm。对含曲面的导入件，还要比较导出前后的实体数。

## 多文件 STEP 装配

调用 `step_export_assembly` 将多个本地 STEP 零件写到一个新的 AP242 文件。下面的例子复用同一个带孔底板，第二件绕全局 Z 轴旋转 90° 后沿 X 轴移动 160 mm。两件共享一个零件定义。输出目录须已存在。

```json
{
  "components": [
    {"path": "D:/demo/part/RingPlate.STEP", "name": "Plate_A", "color": [0.2, 0.5, 0.8]},
    {"path": "D:/demo/part/RingPlate.STEP", "name": "Plate_B", "angle_deg": 90, "offset_mm": [160, 0, 0], "color": [0.2, 0.5, 0.8]}
  ],
  "output": "D:/demo/Pair_AP242.step"
}
```

每行必填 `path`。可选的 `name` 表示实例名，`offset_mm` 表示三轴平移量，`angle_deg` 表示绕 Z 轴转角，`color` 采用 0 到 1 的 RGB 值。默认不移动、不旋转，使用灰色。同一文件的不同颜色会生成单独定义。输入文件各作为一个零件处理，保留实体和独立曲面，不保留输入文件内部的子装配层级。

工具离线运行，回读检查实例数、复用关系、颜色、位姿与几何后才生成目标文件。已有文件不会被覆盖。返回对象包括 `verified`、`components`、`unique_definitions`、`geometry` 和 `sha256`。几何回读不检查组件间干涉。若要从同一份 STEP 提取若干组原坐标几何，使用 `step_extract_assembly`。

## 导出模型视图

将目标零件或装配设为活动文档，然后调用 `solidworks_export_view`。`expected_path` 必填，必须与活动文档完整路径一致。工具连接运行中的 SOLIDWORKS，将视图导出为新的 BMP，不保存模型文档。

```json
{
  "expected_path": "D:/demo/assembly/PlatePair.SLDASM",
  "output_path": "D:/demo/views/PlatePair-front.bmp",
  "direction": [0,-1,0],
  "width": 1900,
  "height": 1760,
  "fit_view": true,
  "restore_view": true
}
```

`direction` 表示从模型指向观察者，默认 `[0,-1,0]` 为正视图，Z 轴朝上。支持任意非零有限三维向量，正上方和正下方视角使用稳定的正交方向。宽、高为正整数像素。`fit_view` 默认缩放到模型全貌。

`restore_view` 默认在成功或失败后恢复原方向、缩放和平移，设为 false 时保留导出视角。工具保留当前显示模式和选择，拒绝覆盖已有输出，并校验生成 BMP 的尺寸。返回 `view_restored`、文档修改状态和 `document_saved=false`。恢复失败会返回 `VIEW_RESTORE_FAILED` 及失败属性。

## 检查间隙和干涉

调用 `step_clearance`，将 `path_a` 和 `path_b` 都设为 `D:/demo/part/RingPlate.STEP`。设置 `offset_b_mm` 为 `[0,0,16]` 可得到 1 mm 间隙。改为 `[0,0,15]` 时两者接触，改为 `[0,0,14]` 时出现实体干涉。两个偏移参数只支持 XYZ 平移，均使用 mm，原文件保持不变。

- `classification` 的结果包括 `gap`、`contact`、`interference` 和 `indeterminate`。默认接触容差为 0.001 mm。距离为零也可能表示包含或穿插，请同时核对体积和状态。
- `minimum_distance_mm` 计入曲面，`intersection_volume_mm3` 仅统计有效实体的相交区域并集。单对相交体积的报告阈值为 1e-9 mm³。仅有曲面时体积为 null。检查 `distance_status`、`intersection_volume_status` 和 `failures` 以识别未完成的计算。

## 读写范围与限制

- 仅接受本地文件路径。建议使用绝对路径，相对路径按服务所在目录解析。服务没有目录白名单，以当前用户权限运行。请仅连接受信任的客户端，先用工程副本测试。不要将模型、配置、报告或文档路径提交到仓库。
- 提取操作拒绝覆盖已有文件。原生导入只使用新目录或空目录，默认对新导入模型断开支持的 3D Interconnect 链接。打开和导入会改变桌面会话，操作前请保存手上的工作。
- 创建工具会切换活动文档。若草图、导出或保存失败，可能保留新建文档和部分输出供检查。重试时请指定新的空目录。创建工具不会自动关闭预先打开的文件。
- 按编号提取适用于单个产品、单个三维上下文且无实例变换的平铺 STEP。支持 `MANIFOLD_SOLID_BREP`、`BREP_WITH_VOIDS` 和 `SHELL_BASED_SURFACE_MODEL`。带实例变换的装配可用桌面工具打开和检查。
- `bounds_hint` 是以文件原单位表示的粗略范围。几何复核请使用 `step_validate` 的 `bounds_mm`。几何有效性检查不包含干涉、强度或有限元适用性分析。提取保留几何和直接关联的图层，无法恢复原始草图、特征历史、装配配合及全部外观。
