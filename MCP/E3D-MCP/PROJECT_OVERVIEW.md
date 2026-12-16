# E3D MCP 项目总说明

本项目将 AVEVA Everything3D 2.10 的管道建模操作封装成可被 AI 应用调用的 MCP 工具。工程师给出建模参数后，MCP 服务通过 E3D 自带的 PML 命令和批处理入口建立原生模型，运行数据一致性检查，并从新的 E3D 会话读回保存结果。

当前交付的是 **36 个 MCP 工具及其 E3D 适配层**。DeepSeek 推理服务、Deep Agents 宿主、自然语言任务规划和 CAESAR II 应力计算不包含在本代码库中；它们可以作为上下游系统接入。原生 ISODRAFT 出图已通过本机实际 MCP 调用生成练习8的10份PDF、12张A2图纸及10份ASCII IDF TXT；只读IDF身份增强可为完整交换包的275元件严格补充SKEY与显示语义。

## 整体架构

实线表示已实现链路，虚线表示待接入的 AI 应用层。MCP 服务接收的是结构化工具调用，不直接接收并理解自然语言。

```mermaid
flowchart TB
    user[工程师：任务、坐标、管径]
    model[DeepSeek 推理服务：待接入]
    agent[Agent 宿主与 MCP 客户端：待接入]
    client[已实现的 MCP 验收客户端]
    server[server.py：36 个工具、参数校验、串行调用]
    builder[piping.py：管件模板、目录匹配、分支连接]
    bridge[e3d.py：会话与进程管理、PML 宏、日志]
    monitor[E3D mon.exe：TTY 批处理入口]
    engine[E3D MODEL：执行原生建模及 CHECK]
    catalogue[APS /A3B：规格与管件目录]
    database[APS /ALL：MCP-SANDBOX 模型区]
    result[返回：数据库引用、几何数据、检查消息]

    user -.-> agent
    agent -.-> model
    model -.-> agent
    agent -. MCP stdio .-> server
    client -- MCP stdio --> server
    server --> builder
    server --> guide[建模指南 MCP 资源：选型、定位、布管和校验]
    server --> tutorial[tutorial_exercise8.py：样例复制、边界修复、原生检查]
    tutorial --> bridge
    builder --> bridge
    server -- 基础直管 --> bridge
    bridge --> monitor
    monitor --> engine
    catalogue --> engine
    engine --> database
    database -- 新会话读回 --> engine
    engine -- 日志与查询输出 --> bridge
    bridge --> result
    result --> server
    server --> reports[model_report.py：独立回读、工程图、检验报告]
    reports --> bridge
    reports --> archive[report/：按模型和版本归档]
    server --> iso[native_isodraft.py：原生ISODRAFT出图与文件验证]
    iso --> bridge
    monitor --> isodraft[E3D ISODRAFT：BASIC.MET-PDF 与 DETAIL]
    database --> isodraft
    isodraft --> isofiles[原生PDF / ASCII IDF TXT / 消息文件]
    isofiles --> isodir[exports/exercise8/native/current：每管目录与来源清单]
    server --> identity[idf_identity.py：管号与ref严格关联、SKEY显示语义]
    isofiles --> identity
    identity --> enriched[内容寻址派生交换包：保留原type与重量缺项]
    enriched --> cmcp
    iso --> nav[MCP生成中文导航：链接原生文件]
    nav --> isodir
    server --> exporter[caesar_export.py：TXT 几何交换]
    exporter --> txt[Data Matrix TXT、参数清单与导入说明]
    txt --> cmcp[独立CAESAR MCP]
    server --> bundle[stress_bundle.py：完整JSON / 结构化TXT]
    bundle --> cmcp
    cmcp --> native[CII与Iecho原生导入：已验证]
    native --> solver[原生输入检查 / 求解与job报告]
    cmcp --> conditions[工况来源、默认缺项、工程图报告]
```

独立的架构图源码：[docs/architecture.mmd](docs/architecture.mmd)。GitHub 可以直接渲染本节的 Mermaid 图。

练习8采用独立的参考复建路径：允许保存带诊断的样例副本；修复入口要求全部通过原生检查。教程逐尺寸复现和工程验收仍需对照图纸完成。详见 [练习8说明](docs/TUTORIAL_EXERCISE8.md)。

`e3d_export_exercise8_native` 使用已保存模型的原生 ISODRAFT 出图链路，与 `model_report.py` 根据回读数据生成的核对图分开。打开 `exports/exercise8/native/current/index.html` 查看每管PDF、原生IDF TXT及消息；MCP只生成导航和来源清单。原生IDF不是CAESAR CII，格式与警告复核见[原生出图说明](docs/NATIVE_ISODRAFT.md)。

## 从调用到模型的过程

下图描述常规组件创建工具。练习8参考复建工具的保存行为见上述说明。

```mermaid
sequenceDiagram
    participant C as MCP 客户端
    participant S as server.py
    participant B as piping.py / e3d.py
    participant E as E3D MODEL
    participant D as APS 项目数据库
    C->>S: 调用工具并传入结构化参数
    S->>S: 校验类型、坐标范围，取得调用锁
    S->>B: 生成受限的建模命令
    B->>E: mon.exe 启动临时会话，运行 PML 宏
    E->>E: 创建管线、选择目录管件、建立连接
    E->>E: 执行 CHECK 数据一致性检查
    alt 检查失败
        E-->>B: 返回错误和检查日志
        B->>E: QUIT FINISH，丢弃未保存修改
        B-->>C: 返回工具错误及本地日志路径
    else dry_run 为 true
        E-->>B: 返回预演模型的几何数据
        B->>E: QUIT FINISH，丢弃修改
        B-->>C: 返回 preview_not_saved
    else 检查通过并要求保存
        E->>D: SAVEWORK
        B->>E: 另启新会话，读取已保存模型
        D-->>E: 管线、分支及管件数据
        E-->>B: 数据库引用、尺寸及检查报告
        B-->>C: 返回 created_and_read_back
    end
```

基础直管沿用 `e3d.py` 的简单数据解析；复杂管路由 `piping.py` 解析多个分支和组件。调用结束会关闭该次任务的进程组；超时会终止该次启动的 E3D 子进程，不操作用户已有的 E3D 界面进程。

## 功能分层

| 层次 | 文件 | 主要职责 |
| --- | --- | --- |
| MCP 接口 | `server.py` | 注册工具，生成输入 schema，校验参数，通过锁串行执行会话 |
| 教程参考复建 | `tutorial_exercise8.py` | 固定样例复制、组内引用映射、保留诊断、只读回查 |
| 管道建模 | `piping.py` | 管件选型模板、正交路径、三通/四通/OLET 连接、目录查询与复杂模型解析 |
| 图纸与检验 | `model_report.py` | 保存后独立回读，输出四视图、实际条件与检验报告 |
| 原生出图 | `native_isodraft.py` | 启动 ISODRAFT，加载厂商选项并调用 DETAIL，保留原生 PDF、ASCII IDF、消息和来源指纹；只生成辅助导航 |
| IDF身份增强 | `idf_identity.py` | 读取已有IDF，按管号/ref匹配元件并记录SKEY、短码、描述及行号/指纹，生成新派生包；不猜重量 |
| CAESAR 交换 | caesar_export.py | 导出 Data Matrix TXT、坐标与分支映射、补充参数清单；不运行应力计算 |
| 完整管系交换 | `stress_bundle.py` | 传递全部管件、端口、连接与温压来源，由独立 CAESAR MCP 转成 CII 并补充计算条件 |
| E3D 适配 | `e3d.py` | 查找安装位置、启动 `mon.exe`、写入 PML 宏、限制测试区、保存及读回 |
| 基础验证 | `smoke.py` | MCP 握手、直管预演、保存、读回及重名拦截 |
| 综合验收 | `verify_tools.py` | 专用工具逐项创建、保存、读回及错误回滚 |
| 补充验证 | `verify_catalogue.py` | 目录工具、管径方向、负坐标与垂直路径验证 |
| 工具索引 | `tools.json` | 从实际 MCP 服务导出的工具描述与输入 schema |

## 工具的使用方式

专用创建工具会生成一条新的管线，并自动附带所需的分支、管材及配对组件。例如阀门工具会同时创建匹配的法兰和垫片；三通工具会同时建立并连接出口支路。这些工具不是“在当前界面里选中的管线上插入一个零件”。

需要在同一条管线上组合多个零件时，调用 `e3d_create_pipe_assembly`。`leg_index` 是从 0 开始的管段编号，`position_mm` 是管件的绝对定位坐标。更底层的 `e3d_create_catalogue_assembly` 可接受目录规格项，但各分支相互独立，连通的三通/四通应使用专用工具。

完整工具表和参数示例见 [README.md](README.md)，机器可读取的参数结构见 [tools.json](tools.json)。

## 环境与启动

1. Windows 本机安装 Everything3D 2.10，且能进入 APS 示例项目 `/ALL`。
2. 安装 Python 3.13 和 `uv`。
3. 克隆仓库到不含空格和中文的本地目录。
4. 在仓库中执行 `uv sync --locked`。
5. 按 [mcp.example.json](mcp.example.json) 配置宿主，修改本机路径后启动 MCP 服务。

默认安装位置为 `C:\Program Files (x86)\AVEVA\Everything3D2.10`。如位置不同，在宿主环境中设置 `E3D_MCP_INSTALL`。仅支持 APS 示例项目。请通过本地环境变量 `E3D_APS_USER` 和 `E3D_APS_PASSWORD` 提供示例账号信息，不要使用生产账号。

`uv run --locked python server.py` 启动 stdio 服务后会等待 MCP 客户端发送协议消息，因此命令行没有交互提示属于正常情况。

## 当前能力边界

- 操作范围固定为 APS 示例项目的 `/SITE-PIPING-AREA01` → `/MCP-SANDBOX`，新模型以 `MCP-` 命名。
- 专用模板以 DN50/DN100 为主，异径管、管接头及堵头另有明确的尺寸限制。
- 直管可按 `/A3B` 实际目录接受其他 DN，已验证 DN80/DN150；不会创造目录不存在的管材。长度、坐标和弯管半径按参数输入。
- 正交路线的相邻管段使用 90° 转角；不提供通用自动避障布管。
- 数据一致性检查验证几何及连接规则，不代替碰撞检查、强度校核、应力计算或工程审查。
- ATTA 是支架附着点；未实现完整支吊架、设备、结构、暖通或电缆桥架建模。
- 目录入口接受 19 类显式管件，但没有逐项认证所有目录规格及其组合。
- 通用建模入口未实现修改/删除任意已有管线及连接已有设备接管；练习8另有固定修复配方。已提供 Data Matrix 和完整管系交换包；材料、工况和约束需确认，目标软件输入检查与求解结论以独立 CAESAR MCP 对应 job 报告为准。
- 原生 ISODRAFT 出图当前限于固定10条练习8副本。出图文件完整不等于工程审核通过；字体替代、材料短码、多规格短码及部分螺栓提示仍需人工检查。

## 已完成的验收

主验收 40 项通过；补充验收 7 组场景通过；直管回归通过。摘要见 [docs/VALIDATION.md](docs/VALIDATION.md)。验收脚本通过实际 MCP stdio 协议调用本机 E3D，记录来自真实项目数据库的数据，不使用模拟模型替代原生建模。

原生出图另完成10管真实调用、10份PDF/12页A2及10份IDF的文件和来源校核。全12页渲染查看，原生文件指纹保持不变；22项mock测试覆盖适配器命令、文件验证、归档所有权、历史清单重定位和导航，不替代真实E3D出图。输出目录仅限本MCP的exports内部独立子目录，不能选exports根或current/history。

本地的 `runs/`、`exports/`、`report/`、虚拟环境、控制台输出和包含本地路径的原始验收 JSON 不上传仓库。这样仓库保存代码、说明和验收摘要，原生图纸、交换文件与运行记录留在执行它的电脑上。

## 后续接入路线

先在 Agent 宿主中加载本 MCP 的工具清单，再接入支持工具调用的 DeepSeek 推理端。模型提出函数名与参数，宿主通过 MCP 执行并回传结果。后续可分别增加真实工程项目配置、设备接管、更多规格验证，以及完整的 CAESAR II 工况与应力计算适配器。
