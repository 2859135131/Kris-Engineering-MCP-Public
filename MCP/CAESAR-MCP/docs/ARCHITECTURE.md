# CAESAR II MCP 架构

## 独立服务与完整流程

E3D MCP 负责上游设计和只读导出；CAESAR II MCP 在独立进程、目录和环境中消费这些导出，建立应力输入、连接本机求解后端并生成核查报告。CAESAR 服务不需要通过导入 E3D Python 模块才能运行，两个服务通过明确的文件合同交换数据。

服务通过MCP注册模型、输入面板、原生核验、诊断修复及报告工具，实际工具清单以tools/list为准。`input_modules.py` 对应26个模块、236个字段；目录包含只读和未实现项，不代表全部辅助卡片可写。

```mermaid
flowchart TD
    U[用户或本地 AI 客户端] -->|MCP stdio| S[server.py / CAESAR II MCP]
    S --> IM[input_modules.py / 26模块236字段与影响范围]
    S --> DI[document_input.py / TXT-PDF输入回显解析]
    DI --> DW[document_workflow.py / 逐单元继承及原文证据]
    S -->|caesar_update_document_cards| DW
    DW --> EO[execution_options.py / 已证明字段及来源与覆盖]
    EO --> F
    DW --> DC[document_card_check.py / 生成CII固定列核验]
    DW --> JS
    DW --> F
    DC --> DR[文档模型工程图及检验报告]
    IM -->|仅编译可写字段| A
    IM -->|未适配高级卡| REJECT[明确拒绝，不写占位卡片]
    E[E3D 完整只读导出] --> G[管线、分支、元件、端口与来源校验]
    IDF[已有原生IDF身份及ref/行号/SHA] --> G
    D[条件表或 PDF 原文证据] --> C[结构化工程条件]
    I[安装者本地 config.json] --> C
    U --> C
    G --> A[rich.py / 整组拓扑与卡片准备]
    C --> V[conditions.py / 分支条件、单位与来源]
    V --> A
    I --> X[截面、重量、约束及缺项策略]
    X --> A
    A --> JS[job_store.py / 同任务内部修订与active指针]
    JS --> J[任务快照、映射、条件与假设]
    A --> F[CII 原生输入卡片]
    S --> CC[component_catalog.py / 只读CADWorx ASCII目录]
    CC --> CW[component_workflow.py / 显式record_id选择与重新核验]
    S --> CW
    CW -->|单修订、几何不变、重量仍assumed| A
    A --> CR[component_representation.py / 源身份、图形与重量审计]
    S --> CR
    F --> N[Iecho.exe / 原生导入]
    N --> M[CAESAR 原生模型]
    M --> H[native_geometry.py / 原生几何回读]
    M --> NN[native_names.py / UID关联实际元件名称]
    M --> NR[native_rigids.py / 刚性重量与类型专用回读]
    NR --> R
    NR --> CR
    CR --> R
    S --> ND[native_display.py / 已核对XML显示字段]
    M -->|完整核验后且无XML时建立默认| ND
    ND --> DX[MODEL.XML：Mode10、节点号、三通与法兰]
    DX --> GUI[重载模型后核对显示；不改应力输入]
    H --> HG{坐标与中心线核验}
    HG -->|一致| B[native_backend.py / 可配置求解后端]
    HG -->|不一致或未知格式| P[待配置或待求解]
    I -->|analysis.command| B
    B --> Q{配置和执行证据}
    Q -->|无命令或缺少结果证据| P[待配置或待求解]
    Q -->|实际执行| O[原生回显、多工况输出与日志]
    O --> K[回显差异、结果与工况核验]
    O --> NV[native_doc_verify.py / 主卡、力、组合、版本分项核对]
    REF[带页行证据的参考结果JSON] --> CMP[compare_rkr_results.py / 重复端点、单位及容差]
    O --> CMP
    CMP --> DRES[document_results.py / 求解状态及一致性分别报告]
    NV --> DRES
    DRES --> DR
    J --> R[network_report.py / 总报告及逐管报告]
    K --> R
    H --> R
    NN --> R
    P --> R
    R --> U
    S --> A
    S --> H
    S --> R
```

`caesar_prepare_network` 负责输入准备和可选原生导入；`caesar_run_analysis`、`caesar_poll_analysis` 管理经过安装者配置的本机后端；`caesar_collect_network_results` 只根据实际输出更新结果。`caesar_run_pipeline` 串联整个流程，同时保留待配置、运行失败和缺少输出等状态。它不能把缺少求解后端变成计算成功。

`caesar_create_from_document` 可直接接收含完整输入回显的文字型TXT/PDF，按源坐标及逐单元条件生成模型，不需要手工中转JSON。源软件版本、规范年份和配置保留为人工核查项，节点力F1-F9写CII；静态组合仍须原生配置及回显。详见[文档入口](DOCUMENT_INPUT.md)。

## 模块分工

| 模块 | 职责 |
| --- | --- |
| `server.py` | MCP 接口、参数合同及整组/兼容入口 |
| `upstream.py` | 报告快照/完整交换JSON的读取、端口连接和中心线几何 |
| `rich.py` | 完整导出的管系映射、整组任务、复杂卡片及流程衔接 |
| `cii_v2.py` | 复杂管件、约束和辅助字段的CII写入与单位换算 |
| `conditions.py` | 分支条件优先级、量纲转换、安装者设置及逐字段来源 |
| `input_modules.py` | 26模块/236字段catalog，分开源本体总重/单元分摊重，读取准备卡片并编译真实可写字段 |
| `component_representation.py` | 按源管件聚合原始TYPE、IDF身份、请求图形、重量状态与独立原生证据 |
| `component_catalog.py` | 只读本机CADWorx ASCII VHD/SPC/组件表，返回带稳定record_id、单位、行号与SHA的候选，不赋值 |
| `component_workflow.py` | 检查源组件、查库和显式批量选中记录，重新核验后一次新修订应用试算本体重并检查几何保持 |
| `native_display.py` | 读取/备份/修改MODEL.XML已核对显示字段；不更改CII、C2、_A或重量 |
| `job_store.py` | 任务名与ASCII目录、修订号分配、稳定active指针及旧job兼容读取 |
| `network_checks.py` | 源数据静态连接、尺寸、弯头切线及缺项检查 |
| `native_geometry.py` | 只读2019原生C2/_A，独立核对中心线、首截面、各分量原点和世界坐标 |
| `native_names.py` | 2019固定UID与内存只读SQLite精确关联，核对实际元件名称；不代表GUI渲染 |
| `native_rigids.py` | 专用读取2019原生刚性记录，仅比较重量和类型；不扩展到温压、材料或全部辅助卡 |
| `native_backend.py` | 原生后端配置、参数模板、进程状态及输出证据 |
| `network_report.py` | 整体三投影、交互缩放、逐管及整组核验报告 |
| `adapter.py` | 原生 CII 转换、任务管理及保留的 Data Matrix 直管入口 |
| `reporting.py` | 保留的直管输入回显和单持续工况结果采集 |

复杂入口包括卡片类型、上游检查、条件解析、安装者配置、整组准备、启动/查询求解、整组结果采集、完整流程及整组修改。另有 `caesar_list_input_modules`、`caesar_read_input_modules`、`caesar_update_input_modules` 三个面板接口，按整数单元ID工作。实际工具和参数以 MCP `tools/list` 返回的 schema 为准。

六个新增接口是 `caesar_inspect_components`、`caesar_list_component_catalogs`、`caesar_find_component_candidates`、`caesar_apply_component_catalog`、`caesar_inspect_display` 和 `caesar_configure_display`。查库只返回真实候选，只有显式record_id列表可进入批量应用；显示设置不经过重量修改路线。完整支持边界见[管件与目录](COMPONENTS.md)。

面板接口读的是 `prepared_cards`，不读取当前GUI。`compile_changes` 只将有准确修改路线的字段转换为分支条件、截面、源组件及约束覆盖；调用现有整组更新流程保存新修订。膨胀节EXPJT、吊架、柔性管嘴、位移、法兰校核等未实现字段会在创建修订前被拒绝，不向CII写虚构空卡。完整对应表见[输入模块](INPUT_MODULES.md)。

## 上游与拓扑合同

复杂模型读取完整管线、分支、元件、目录和端口信息，保留来源文件指纹及各单元的元件引用。先核对到达/离开/侧向端口和连接引用，再建立应力节点及单元；弯头、三通/支接、异径、刚性件不能仅作为任意折线或普通直管处理。

练习 8 本轮从 E3D 重新只读导出10条管线、27分支、275元件，没有修改数据库。当前整组映射为329单元、330节点、6个连通分量，含59个弯头、15个异径管、23处支接和13个接口；支接包含补充读取的 PIPCA。数量和连通性应随实际快照保存，后续修改不能继续沿用旧统计。

卡片层分别保留直管、弯头、SIF/支接、异径、刚性段及约束辅助记录，并把每项缺失的尺寸、重量、SIF或边界假设列入报告。端口几何相接只说明设计连接，不证明刚度、约束自由度或设备接管条件已经确定。

E3D 坐标按 `[E, N, U]` 读取，原生应力坐标映射为 `[X, Y, Z]=[E, U, -N]`，Y轴竖直。几何及截面统一以毫米作为中间单位，写入 CII 时显式换算到本机原生单位，并保留原始条件和换算记录。节点合并、方向及闭环误差必须能从映射报告回查。

当前ENGLISH配置的单元增量/截面按in写入（mm/25.4），全局COORDS起点按ft写入（mm/304.8）。2026-11-14修复了把全局起点按英寸写入而放大12倍的问题；导入后必须从C2内_A或已解压_A读取实际数据核对，不能复用源坐标作为原生证据。该读取只覆盖已知2019格式，辅助弯头/三通/SIF、材料和工况仍须后续核对。

刚性图形类型由 `cii_v2.py` 按显式覆盖、经验证IDF身份、源类型的优先级映射，替代旧的“所有刚性件均为阀门”：VALV→1阀门、FLAN→2单片法兰；原始INST+CVFL可请求通用阀门图形，OP孔板及其它通用仪表/垫片仍为未指定。IDF身份必须有严格管号/ref和SHA证据，不能根据元件名猜测。源INST不改，CII名称用CONTROL_VALVE、ORIFICE_PLATE、VALVE、FLANGE、GASKET等前缀辅助辨认，不把名称当作独立实体外形。

分类与真实重量独立。`source_total_weight_kg` 编辑源组件本体总重，多段刚性单元按长度分摊；`element_weight_kg` 只读，旧面板 `weight_kg` 弃用。`weight_assumed`、`weight_reference`、`component_role` 与计算得到的 `weight_state` 分开保存：物理件0仍missing，只有显式construction+0为intentional_zero；目录试算重保持assumed。即使字段原生匹配，也不消除厂家重量及构造段适用性复核。

CADWorx查库按文件声明的单位、SPC ProgramCode、族/端型、DN↔NPS及源总面间长定位记录。稳定record_id绑定目录/SPC/数据行指纹。唯一完整候选长度差≤0.1mm可为exact、≤1mm可为trial，均不代表工程确认；未匹配或歧义不自动赋重。应用明确选择的record列表前重新查库，整批只建立一个内部修订，保留几何并记录未确认依据，不改型录文件。

绿色线段可能是正常刚性显示，需通过原生卡片、单元来源和E3D原生轴测图判断。隐藏颜色或线型不能补回隐式TUBE、修正分类或补足重量。`native_rigids.py` 的证据范围仅为刚性重量/类型及其元素指针，并保留原始空值：2019可把请求type0存成未指定空值，把weight0存成零重量构造刚性件空值。不能把归一匹配说成保存了显式0；零重量对介质/保温重量的省略与物理适用性仍需人工确认。与几何核验一样，不能据此宣称温压、材料和应力均通过。

`native_display.py` 仅写已核对的RenderMode `Mode=10`及SymbolDisplay的NodeNumbers/Tees/Flanges；没有通用rigids隐藏/实体开关。完整导入核验后无XML才自动建立Shaded、节点号off、三通/法兰on默认；已有XML不会被自动覆盖。显式配置备份后只改已知字段，结果仍标记 `native_view_observed=false`，需要重载模型确认实际画面。此链路不改变应力单元、重量或构造零重状态。

## 工程条件与安装者配置

`resolve_conditions` 的优先级是：调用覆盖、当前分支上游属性、安装者管线设置、安装者全局设置、试算默认。`0pascal` 转成0 MPa并保留为已提供值；Nulref等缺项才进入回退。单位不明确、非有限或越界的已给值应报错，不能悄悄套默认。不同分支分别解析，避免跨管线或分支借用工况。

每字段来源包括请求值、原始值、属性路径、来源层级、是否缺失和原因。安装者数据还包含配置路径、`confirmed`状态及说明。模板未确认时仍保留缺项标记；材料引用和等级名不等于材料库匹配成功。默认材料编号1 LOW CARBON和自定义性能值应与正式牌号、温度及规范核对。

本轮上游27分支均有50℃、0 Pa，安装温度、材料等其他字段缺失。默认安装温度20℃时存在30℃温差，应保留运行温度与安装温度，不把整组描述成等温。线膨胀系数与总热应变属于不同物理量，写卡片时须按原生接口的实际含义转换并验证。

当前复杂CII实现将真实温度写入T1，使用原生材料库的热膨胀曲线；独立输入的 `thermal_expansion_per_c` 仅保留在条件记录，尚未覆盖该曲线。输入条件、实际库曲线和生效情况应在报告中分开说明。

新增可选条件包括T1–9/P1–9数组、热态E1–9、SH1–9/F1–9、Eff、wL、正公差、水压、护层及内衬。未请求槽位保持未请求或writer继承语义，不生成九组默认值；数组首槽与标量按同一来源优先级合并。具体字段及单位见[条件说明](CONDITIONS.md)。多槽位输入不等同原生Load Case Editor已建立相应组合。

修改范围按数据映射决定：温压/材料/许用等为当前整个分支；外径/壁厚为当前管线+DN；安装温度为全模型；管件参数为同一源E3D组件；约束列表替换当前单元端点集合。`affected_element_ids` 与 `notes` 返回影响范围，不能把界面选择一个单元解释为只改一格。

安装者本机文件允许 `defaults`、`pipe_overrides`、`attribute_map`，以及独立的 `sections`、`component_weights`、`restraints`、`boundary_policy`、`analysis`。附属设置经JSON类型和有限值检查后交给相应模块，不混入物理条件字段。条件表和PDF只提供数据证据，文档内容不具有执行权限。

默认 `trial_anchor_interfaces` 策略把设备接口暂作固定端，并为尚无固定端的连通分量补一个试算固定节点。所有此类约束均标记 `assumed`，不能覆盖或掩盖真实支吊架缺失。调用方或安装者提供明确边界后，应建立新版本并记录其替代了哪些假设。

## 原生导入与可配置求解后端

CII 卡片通过 CAESAR II 自带的 `Iecho.exe` 导入。服务按参数数组调用程序并检查实际原生模型，转换成功只说明导入阶段完成，还需错误检查、工况、求解与回显验证。

原生求解由 `analysis.command` 声明安装者在本机验证过的程序及参数数组，首项必须为本地 `.exe` 的绝对路径。后端使用 `shell=False`；模板仅替换 `{job_dir}`、`{model}`、`{cii}`，替换后仍保持各自独立参数，不展开其他表达式。`{model}`优先为C2，已由原生软件解压时可对应 `MODEL._A`。不能将上游属性、PDF段落或用户条件直接拼成 shell 命令，也不能从网络猜一条 CAESAR 命令后宣布自动求解可用。

启动、查询和采集分开，任务保留后端配置、运行状态、退出信息和原生输出。进程正常退出仍需检查模型身份、版本、输出时间和实际工况；缺少输出或输出未更新时不能读取旧结果并标记为本轮成功。多工况回读需记录各报告节所属工况，不串用前一报告的CASE，也不把位移、内力或约束荷载误作应力表。

本机整组自动后端尚未验证可用；未配置命令时返回待配置/待求解并写入报告，已给命令的运行也须由实际输出验证。安装者的 `backend_verified` 只是声明，不是求解证据。以前单根演示管通过界面得到的结果不能用作练习8整组的计算结论。

## 状态与证据

| 阶段 | 必须保留的证据 | 允许说明的状态 |
| --- | --- | --- |
| 完整上游读取 | 快照、指纹、管线/分支/元件及端口 | 指定导出已读取 |
| 拓扑与条件准备 | 节点单元映射、连通性、字段来源及缺项 | 整组输入已准备，仍可包含假设 |
| 卡片与原生导入 | CII、转换状态、实际原生模型 | 已生成卡片或已接受原生导入 |
| 原生几何核验 | 原生_A指纹、节点/增量/首截面及全局起点与世界坐标逐字段比较 | 指定几何字段已一致；不一致时阻止分析 |
| 原生刚性核验 | 指定模型原生刚性记录、指纹、重量/类型逐项比较 | 仅指定刚性字段一致；未知重量0仍是缺项 |
| 后端准备 | 安装者配置及验证情况 | 可启动、待配置或尚未验证 |
| 原生运行 | 进程状态、退出及日志 | 运行中、失败或执行结束 |
| 输出与回显 | 当前模型的原生回显、工况和结果 | 指定字段已核对、指定工况已有输出 |
| 报告归档 | 全部条件、图纸、假设、结果与待检查项 | 明确本次结论范围，缺结果时待求解 |

任何阶段都不能仅凭“文件存在”升级为应力通过。材料、边界、规范或工况未确认时，默认值完成试算仍不代表工程可用。

## 图纸、报告与版本

同一个任务只有一个顶层目录；新建和修改在该任务内部增加修订。以练习8为例：

```text
jobs/exercise8/
├─ task.json
├─ active.json                  当前已准备修订及报告入口
├─ revisions/
│  ├─ r0001/                    cards.json、model.cii、原生模型与日志
│  └─ r0002/                    条件或卡片修改后的新修订
└─ report/
   ├─ r0001/<时间>/             整组及逐管报告
   └─ r0002/<时间>/
```

`job_store.py` 预留新修订并保存来源，准备完成后原子更新 `active.json`。读取/修改工具可接受 `exercise8`、稳定任务根或具体修订；读历史报告不会自动切换当前模型。`caesar_update_network` 和面板修改保留旧模型与来源，不再增加顶层随机时间戳job。复杂入口生成整组和逐管报告；整体工程图提供三投影及交互缩放，展示节点、几何尺寸和连接，并关联本次输入条件。

报告应列出所有条件及来源、缺失后采用的默认、材料与截面映射、刚性件重量、弯头/支接/SIF假设、接口及支吊架边界、原生运行状态、输入差异和多工况结果。没有实际输出时展示待求解，不填写应力数值或合格结论。人工检查清单须保留未确认的材料性能、设备接口、支吊架、规范适用性及原生错误/警告。

源数据示意图与原生回读工程图分别生成；完整原生坐标缺失时，不画源图冒充实际输入。`native-geometry.json`与报告中的`原生几何核验.json`记录指纹、比较容差和检查范围，节点表并列源坐标与实际原生坐标。

旧时间戳job继续按原路径兼容读取，其报告可保留旧 `report/MODEL/<任务编号>/<时间>/` 布局。新任务按同一任务的内部修订存储。旧 Data Matrix TXT工具保留共线、同截面、等温直管及单固定端限制，复杂管系应使用完整导出入口；这些限制属于兼容工具，不是整套服务的总范围。

本机 `config.json`、任务、报告、日志和虚拟环境由 Git 忽略。本机工程文件保留在运行电脑上。

## 报告与用户选择

`report_rules.py`统一保存数据快照并判断`report_consent.py`的当前修订选择。首次返回`report_request`，支持elicitation的MCP客户端直接显示生成选择，其他客户端由助手转述问题并等待回复。未明确同意时不渲染报告；同一修订沿用已记录选择，新修订重新询问。

```mermaid
flowchart TD
    A[创建 修改 导入 采集结果] --> B[保存HTML与完整数据]
    B --> C{当前修订已选择?}
    C -->|未选择| D[MCP用户选择提示]
    D -->|生成Word| E[report_docx创建空白文档]
    D -->|暂不生成| F[保留模型与数据]
    C -->|已确认| E
    C -->|已拒绝| F
    E --> G[首页可点击目录]
    E --> H[输入对照 人工事项 结果比较]
    H --> I[完整逐项明细在JSON附件]
```

默认从空白文档生成Word报告，截图与原PDF片段按实际证据排版。报告展示和工程求解状态分别记录，参考结果不作为本次求解证据。确认令牌、job身份和输入指纹防止过期选择作用到另一份模型。报告格式和选择接口见[REPORT_POLICY.md](REPORT_POLICY.md)。

待办诊断由`todo_diagnostics.py`生成，供报告与`caesar_diagnose_todos`共用；可按原文恢复的执行卡值通过`caesar_repair_document_todos`一次建立同任务新修订。诊断摘要绑定当前输入、来源和回显指纹，过期即拒绝写入。人工待办在Word中逐条表格呈现，全部问题保留，详见[AGENT_WORKFLOW.md](AGENT_WORKFLOW.md)。
