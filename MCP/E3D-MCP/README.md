# AVEVA E3D 管道建模 MCP

项目入口：[项目总说明与整体架构图](PROJECT_OVERVIEW.md) · [验收摘要](docs/VALIDATION.md) · [36 个工具的参数结构](tools.json)

这是一个可直接调用的 Windows MCP Server。它通过 Everything3D 2.10 的 `mon.exe` 批处理启动 MODEL，并在 AVEVA 自带的示例项目 **APS /ALL** 中创建原生 `PIPE` 和 `BRAN`。管材由 E3D 从 `/A3B` 规格中选择，保存后由一个新的 E3D 会话读回模型。练习8的原生出图工具另启动 ISODRAFT，直接生成 PDF 轴测图和 ASCII IDF TXT。

本版只写入 `/SITE-PIPING-AREA01` 下的 `/MCP-SANDBOX`。单位为毫米，坐标顺序为 `[东, 北, 上]`，向西、南、下用负坐标。基础模板以 DN50、DN100 为主，异径管、堵头等使用下表列出的尺寸。当前覆盖的是**管道建模**，不是整个 E3D 的所有专业模块。

直管工具已支持按目录选材：`dn` 接受 1–600 的整数，只有 E3D `/A3B` 目录中实际存在且匹配的规格才能创建。除 DN50/DN100 外，已验证 DN80、DN150 的创建、保存、读回和 TXT 导出；DN123 等不存在的规格会报错且不保存。其余专用管件模板仍按下表限制尺寸。长度、坐标、BEND 半径可通过相应参数修改；现有工具创建新模型，不修改已保存管线。

通过专用工具可生成连接好的多段管道及其配件。另有一个底层目录组件工具，对实际 `/A3B` 目录的 19 类显式管件提供参数化入口；管材 `TUBE` 在 E3D 中通过 `HSTU/LSTU` 自动生成，不作为独立元素插入。目录入口会检查 GTYPE 和规格项是否真实存在，但不代表所有规格变体都已逐个认证。

本仓库未实现设备与设备接管、结构、暖通、电缆桥架、完整支吊架及碰撞检查；CAESAR II 的卡片映射与应力计算由独立 CAESAR MCP 承担。支架附着点 `ATTA` 是管道上的连接标记，不是完整实体支架。

## 直接试跑

在此目录打开 PowerShell：

```powershell
uv sync --locked
uv run --locked python smoke.py
```

这个命令使用实际的 MCP 客户端调用服务器，验证预演不落库、斜线输入被拒绝、保存后可以读回、重名无法覆盖；每次会在示例项目中保留一条随机命名的演示管道，名称和 E3D 数据库引用会打印出来。

完整工具验收：`uv run --locked python verify_tools.py`。它会创建一组带随机前缀的示例模型，读回并核对管件类型、三通/四通的支路引用，验证预演和出错回滚。结果在 `verification.json`，其中保留实际日志路径。该验收会保存示例模型；不需要反复运行。

历史实机验收：主验收 **40 项通过，0 项失败**；`verify_catalogue.py` 另有 **7 组场景通过**，覆盖目录入口、规格类型校验、预演回滚、反向变径、DN15 堵头、垂直及负方向转弯。更新后的直管回归也通过。协议层实际注册 **36 个工具**，完整名称和输入 schema 见 `tools.json`。练习8原生导出实测生成 **10 份 PDF、12 页 A2 图纸和 10 份 ASCII IDF TXT**；已有IDF还能按管号/ref为完整交换包补充原生显示身份，275/275元件匹配。其他规格、其他项目和其他专业模块仍需各自适配验证。

## 接入 Agent

将 `mcp.example.json` 中的 `aveva-e3d` 配置加入支持本地 `stdio` MCP Server 的宿主。将示例路径换成解压目录中的 Python 和 `server.py` 实际路径。MCP 客户端负责启动 `server.py`；本服务不需要先启动 HTTP 端口，也不需要 DeepSeek 的密钥。用 Deep Agents 时，在 harness 内加载这个 stdio 服务的工具，再把它们交给配置了工具调用的 DeepSeek 推理端。

升级后请重启该 MCP 服务或客户端，让宿主重新获取工具清单。仅编辑 Python 文件不会让已经运行的旧服务自动拥有新工具。

| 工具 | 行为 |
| --- | --- |
| `e3d_capabilities` | 查看范围、支持的规格和本地安装路径 |
| `e3d_create_straight_pipe` | 建立并读回一条原生管线；`dry_run: true` 时在临时会话中建模并丢弃 |
| `e3d_read_pipe` | 从 E3D 项目数据库读取已保存的管线与分支 |
| `e3d_export_caesar_bundle` | 导出完整JSON/结构化TXT，连接独立CAESAR MCP并保留全部管件、原始温压与来源 |
| `e3d_component_takeoff` | 离线按管号、元件类型、规格和各端口通径核对[显式元件数量](docs/STRESS_BUNDLE.md#显式元件统计) |
| `e3d_export_caesar_txt` | 按显式提供的截面参数导出 CAESAR II Data Matrix TXT、参数清单和中文导入说明 |
| `e3d_export_exercise8_native` | 调用 E3D 原生 ISODRAFT，为练习8整组或选定管线生成 PDF 轴测图、ASCII IDF TXT 与原生日志 |
| `e3d_enrich_stress_bundle_from_idf` | 只读已有IDF，按管号/ref补充SKEY、描述及显示分类，生成新的内容寻址交换包；不启动E3D、不猜重量 |

新增：[完整管系与条件交换](docs/STRESS_BUNDLE.md) · [TXT 导出到 CAESAR II 的格式与导入步骤](docs/CAESAR_EXPORT.md) · [E3D 原生 TXT/PDF 出图](docs/NATIVE_ISODRAFT.md)。调用 e3d_export_caesar_txt 时，按每种实际公称通径分别提供外径和壁厚；输出纯数字 TXT、参数清单与中文说明。ISODRAFT 的 IDF TXT 与 Data Matrix、完整交换包是不同格式，不能改扩展名冒充 CAESAR CII。

完整入口及建模范围：

| 工具 | 建模行为与尺寸 |
| --- | --- |
| `e3d_create_elbow_route` | 输入 3–12 个正交路径点，拐点自动放置 90° 弯头；DN50/100 |
| `e3d_create_bend_route` | 指定半径，创建 90° 原生 BEND；DN50/100，使用 MBEND 目录项 |
| `e3d_create_tee` | 等径三通和实际连接的垂直支路；DN50/100 |
| `e3d_create_olet` | DN100 主线与 DN50 支管座，实际接出支路 |
| `e3d_create_cross` | DN100 四通及两个反向出口支路 |
| `e3d_create_reducer` | 同心异径管，100/80 或 150/100，支持双向变径 |
| `e3d_create_flanged_joint` | 两片法兰加垫片，形成完整连接；DN50/100 |
| `e3d_create_valve` | 阀门及两端法兰、垫片；DN50/100 |
| `e3d_create_filter` | 过滤器及法兰垫片；DN50/100 |
| `e3d_create_instrument` | 孔板仪表及法兰垫片；DN50/100 |
| `e3d_create_piping_component` | PCOM 特殊管道组件及法兰垫片；DN50/100 |
| `e3d_create_weld` | 原生焊缝；DN50/100 |
| `e3d_create_coupling` | 管接头；DN50 |
| `e3d_create_fixed_tube` | 目录中的定长短管；DN50，长度来自目录而非任意输入 |
| `e3d_create_support_attachment` | 有目录引用的支架附着点；DN50/100 |
| `e3d_create_cap` | 管帽并自动终止管线；DN50/100 |
| `e3d_create_blind_flange` | 法兰、垫片、盲板并自动终止管线；DN50/100 |
| `e3d_create_closure` | 螺纹堵头和过渡接头；DN15/20 |
| `e3d_create_pipe_assembly` | 在同一条管路组合弯头、阀门、焊缝等；DN50/100 |
| `e3d_create_catalogue_assembly` | 底层类型化目录建模入口，支持 19 类管件；先查询目录，试运行确认，变体非全部认证 |
| `e3d_list_catalogue` | 实时读取 `/A3B` 目录种类及分页规格项 |
| `e3d_catalogue_item_details` | 读取具体规格项的 P-point、通径、连接形式和目录引用 |
| `e3d_list_models` | 列出已保存的测试区管线 |
| `e3d_check_model` | 运行 E3D 原生数据一致性检查，返回报告；不等于碰撞或应力校核 |

所有新建工具都有 `dry_run`。专用工具的每次调用创建一条新管线，输入配件位置及管线端点；要将多个组件放在同一条管线上，用 `e3d_create_pipe_assembly`。它的 `fittings` 参数接受 `kind`、从 0 开始的 `leg_index`、`position_mm`。三通、四通及 OLET 专用工具同时创建实际的支路，并设置端口连接引用。

新建组件保存前运行 `CHECK`。除直管分支“没有显式配件”的 C540 提示外，任何数据一致性诊断均终止保存。E3D 将真实尺寸从目录取出，返回实际端口位置；这些位置不一定等于用户输入的管件原点。`dry_run` 在原生 MODEL 会话内完整建模和检查，然后使用 `QUIT FINISH` 丢弃。失败时保留日志和宏以便诊断。

完整组合示例（新管线名字不能重复）：

```json
{
  "name": "MCP-ASSEMBLY-EXAMPLE",
  "points_mm": [[3000,3000,3000], [6000,3000,3000], [6000,6000,3000]],
  "dn": 100,
  "fittings": [
    {"kind": "valve", "leg_index": 0, "position_mm": [4500,3000,3000]},
    {"kind": "weld", "leg_index": 1, "position_mm": [6000,4500,3000]}
  ],
  "dry_run": true
}
```

代码按职责分为：`server.py` 注册 MCP 工具、输入 schema 与调用锁；`piping.py` 生成组件/连接/校核命令并解析复杂模型；`e3d.py` 负责原生 E3D 进程、临时宏和日志；`native_isodraft.py` 负责练习8原生出图、文件来源验证和中文导航。

示例 `e3d_create_straight_pipe` 参数（请使用新名字）：

```json
{
  "name": "MCP-DEMO-002",
  "start_mm": [1000, 2000, 3000],
  "end_mm": [4000, 2000, 3000],
  "dn": 100,
  "dry_run": false
}
```

## 在 E3D 界面看结果

进入 **APS → /ALL → MODEL**。如果早已打开该项目，先在命令窗口运行 `GETWORK` 刷新数据。在 Model Explorer 找到 `/SITE-PIPING-AREA01` → `/MCP-SANDBOX`，将相应管线添加到 3D 视图；也可以输入 `ADD /MCP-DEMO-001` 来显示本次演示管线。

如果换了安装位置，可在 MCP 宿主的环境中设置 `E3D_MCP_INSTALL`。启动原生程序前，在 MCP 服务进程的本地环境中设置 `E3D_APS_USER` 和 `E3D_APS_PASSWORD`。只使用厂商 APS 示例项目的测试账号，启动参数可能对本机进程查看工具可见，不要使用生产凭据。旧版 PML 宏路径要求把整个项目放在无空格的本地 ASCII 路径下。每次调用的宏和 E3D 日志在 `runs/` 下，运行出错时可按返回的日志路径查看。

相关文档：[AVEVA 批处理入口](https://help.aveva.com/AVEVA_Administration/2.0/content/en/1232042.html) · [E3D 选择管材](https://help.aveva.com/AVEVA_Everything3D/2.1/DRMPGC/DRMPCM24.09.17.html) · [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)

## 教程练习8参考复建

调用 `e3d_build_tutorial_exercise8` 可将 APS 样例复制到测试区。调用 `e3d_repair_tutorial_exercise8` 可预演并修复这组参考模型，全部通过 E3D 原生检查后才保存。用 `e3d_read_tutorial_exercise8` 读回分支、管件及接口。见 [练习8说明](docs/TUTORIAL_EXERCISE8.md)。

调用 `e3d_export_exercise8_native`（参数 `{}`）可直接从已保存的 E3D 模型导出整组原生 TXT/PDF。入口为 `exports/exercise8/native/current/index.html`，每条管线目录保留原始 PDF 文件名、`native-transfer.txt` 和 `isodraft-messages.txt`。下次出图将旧 `current` 移入同一任务的 `history/`。本机已有 10 份 PDF、12 张 A2 图纸；导航页由 MCP 生成，PDF 和 IDF 内容由 E3D 原生生成。出图仍保留字体替代、材料短码及部分螺栓提示，详见[原生出图与复核说明](docs/NATIVE_ISODRAFT.md)。

调用 `e3d_enrich_stress_bundle_from_idf` 并提供完整 `bundle_path`，可从已有IDF严格关联275个元件，新增 `native_identity`。实测8只INST中，5只 `CVFL` 为控制阀显示语义，3只 `OP` 为孔板；原始 `type="INST"` 不改变。输出为 `exports/exercise8/enriched/` 下按内容SHA-256命名的新JSON/结构化TXT及清单，同内容重复调用复用原文件。重量缺项仍保留，SKEY不能代表厂家质量或精确实体形状，见[IDF身份增强](docs/IDF_IDENTITY.md)。

## 管件选型和布管规则

[建模、目录与布管指南](docs/PIPING_MODELING_GUIDE.md) 汇总本机三份 E3D 中文教程，MCP 资源 `e3d://piping/modeling-guide` 也可读取。选件前可查询 `e3d_catalogue_item_details`。直管、弯头/弯管路径、管路组装和目录组装可传 `min_straight_mm`，以实际隐式直管长度追加保存前校验。未传该参数时使用原有 E3D 检查。

## 工程图与检验报告

每次 MCP 建模或修复成功保存后，工具使用独立 E3D 会话回读，复跑原生检查，并把图纸和检验记录写入 `report/<模型名>/<日期时间>/`。练习8在 `report/练习8/<日期时间>/` 下按管线分目录，入口为 `总览.md`。调用结果的 `report` 字段提供绝对路径及生成状态。

- `工程图.html` 可在浏览器打开并按 A3 横向打印。包含平面、立面、侧视、轴测、尺寸、构造参数和管件端口表。
- `工程图.svg` 为矢量中心线图。弯头用端口和原点连线表示，图纸状态为审核。
- `检验报告.md` 列出原生检查、独立回读、最短实测直管及按管件类型生成的复核项。
- `布管规则检查.json` 保留逐段实测长度、项目限值和复核条目。
- `构造条件.json`、`模型回读.json` 和 `原生检查.txt` 保留输入、E3D 实际属性与原始报告。

`dry_run=true` 仅预演建模。已保存的旧模型可用 `e3d_generate_model_report(name)` 补出图。历史调用参数和保存时的对照快照以对应的原报告为准。模型保存后若报告生成失败，返回 `report_status=incomplete` 及具体原因，使用补报工具重试。

上述 HTML/SVG 是 MCP 根据回读数据生成的核对图。需要 E3D 软件本身输出的轴测 PDF 和 IDF 时，使用 `e3d_export_exercise8_native`。CAESAR 中出现绿色线段时，应对照原生轴测图、实际节点与刚性卡片检查；隐藏线型只改变显示，不修复缺失管段或错误刚性定义，见[交换格式与绿色线段复核](docs/CAESAR_EXPORT.md#绿色线段与输入复核)。
