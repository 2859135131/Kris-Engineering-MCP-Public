# 从 TXT/PDF 直接生成卡片和模型

`caesar_create_from_document` 接收文件路径，直接解析输入回显，填写逐单元卡片，生成 CII，并可调用本机转换器建立 C2。无需先手工整理 JSON。`caesar_inspect_document` 只读检查文件是否足够建模。

客户端若仍显示旧工具列表，请重启或重新连接该MCP服务，并在 `tools/list` 确认文档检查、建模和更新工具。无需更改原 `server.py` 启动路径。

当前适配**含完整 CAESAR Pipe Data / 输入回显的文字型 TXT 或 PDF**。支持差量继承、精确节点坐标表、单位换算、温压与冷热弹性模量、材料与许用、弯头中间节点、异径、刚性件与重量、约束、焊缝/SIF、节点力 F1–F9。未知非空辅助卡、缺少几何/截面或无法读取的扫描图会报告问题，不省略后继续声称完整模型。普通等轴测图、任意 IDF/PCF 尚未自动重建；结构化 E3D TXT 仍使用 `caesar_prepare_network`。

```mermaid
flowchart LR
    A[TXT或文字型PDF] --> B[输入回显解析及字段证据]
    B --> C{几何和有效卡片完整}
    C -->|否| D[缺项及不支持项]
    C -->|是| E[继承及单位换算]
    E --> F[CII输入卡片]
    F --> G[原生C2模型]
    G --> H[工程图与检验报告]
```

检查时调用 `caesar_inspect_document`，参数：

```json
{"path":"E:/path/public-case.pdf"}
```

建模时调用 `caesar_create_from_document`：

```json
{"path":"E:/path/public-case.pdf","task_name":"public-case","import_native":true}
```

同一模型始终使用同一 `task_name`；后续导入 TXT 或修改条件增加内部修订，不增加顶层时间戳 job。

PDF含多个模型或附录时，检查和建模工具均可传 `page_range`，例如：

```json
{"path":"E:/path/public-case.pdf","page_range":[94,111],"task_name":"public-case","import_native":false}
```

该例为 `caesar_create_from_document` 参数；只读检查时向 `caesar_inspect_document` 传相同的 `path` 和 `page_range`。范围是**从1开始的原PDF物理页闭区间**，不是印刷页号，也不重新编号；省略则解析全文。只把所选范围内的模型输入、配置和工况纳入本任务，范围仍须含完整、受支持的输入回显。TXT不接受 `page_range`，越界、倒序或非整数页码会拒绝。

任务保存完整原PDF快照、SHA-256和选页范围，页/行证据继续对应原文件；后续卡片修改重用该范围，不串入其他附录。自动参考应力读取也遵循同一范围，详见[报告规则](REPORT_POLICY.md)。模型与修订可直接保存在外置项目目录，配置见[README中的任务根说明](../README.md#安装与本机配置)。

修改条件或某段尺寸的参数示例：

```json
{
  "path":"E:/path/public-case.pdf",
  "task_name":"public-case",
  "condition_overrides":{"ambient_c":21.111111},
  "element_overrides":{
    "10-20":{"diameter_mm":273.05,"thickness_mm":9.271,"conditions":{"pressure_mpa":1.6}}
  },
  "import_native":true
}
```

以上数值只说明格式，不是工程建议。单元可按 ID 字符串或 `From-To` 选择；未知字段、未匹配覆盖和重复选择会拒绝。全局条件覆盖作用于全部单元；单元 `conditions` 只作用于所选单元。修改管径不会缩放几何坐标。

报告按 `report/<修订>/<时间>/` 保存工程图、逐单元条件、原文页/行、继承来源、缺项和人工检查问题。导入后另画原生几何回读图，核对几何、刚性件和名称；生成卡片与原生全部输入回显仍须区分。

`document_card_check.py` 独立按固定列读回生成的CII，核对逐单元温压、材料、许用、管件、约束和节点力。检查失败时不启动原生导入。建卡、原生输入核验和求解状态分别保留：

| 状态 | 含义 |
| --- | --- |
| `analysis_complete=false` | 当前修订尚无已核实的完整本次求解及结果证据；显示待求解或待核验 |
| `native_input_readback_verified=false` | 全套原生输入尚未核验；生成CII的固定列检查或局部原生匹配不代替全面回显 |
| `ready_for_engineering_use=false` | 当前证据尚不构成工程可用或审签通过 |

`import_native=false` 只准备与检查卡片，不启动原生程序；`true` 请求原生导入，也不自动完成应力求解。用户暂缓计算时保留上述状态和人工待办，不继续打开GUI或调用求解入口。

公开 RKR 案例使用 CAESAR 13 / B31.3-2020；本机2019原生回显已确认采用B31.3-2016。源规范年份保留，不能把同为规范族编号3视为版本等价。节点力CII、静态组合和已求解结果分别验收，原报告应力不会复制成新求解结果。

## 修改现有文档任务的实际卡片

`caesar_update_document_cards` 以现有任务或修订为起点，使用已保存的原文快照创建同一任务的新修订。它累计保留之前的覆盖，重新写入CII并执行固定列卡片核验；默认继续原生导入。原始TXT/PDF、旧修订及原始证据不会修改。设置 `import_native=false` 时只准备和检查卡片，不启动原生程序。

参数为 `job`、`element_overrides`、`auxiliary_overrides`、`execution_overrides` 和 `import_native`。Python函数为 `document_workflow.update_document_cards`。文档任务的通用 `caesar_update_input_modules` / `caesar_update_network` 保持明确拒绝；读取面板时返回 `document_update_route`，指向这个文档专用入口。

```json
{
  "job":"public-rkr-document",
  "element_overrides":{
    "6":{"conditions":{"pressure_mpa":1.6}}
  },
  "auxiliary_overrides":{
    "7":{"bend":{"bend_radius_mm":381,"bend_intermediate_nodes":[{"node":55,"angle_deg":22.5,"slot":1}]}},
    "6":{"rigid":{"weight_kg":24.04039561,"rigid_type":2}},
    "4":{"reducer":{"second_diameter_mm":114.3,"second_thickness_mm":6.0198}}
  },
  "execution_overrides":{"liberal_allowable":1},
  "import_native":true
}
```

示例说明格式，数值须按工程资料确认。单元可用ID字符串或原文 `From-To`；同一请求中两种选择指向同一单元会拒绝。`element_overrides` 接受 `diameter_mm`、`thickness_mm`、`weight_kg` 和 `conditions`。其中 `conditions` 使用既有条件模块的规范字段及单位；只影响选定单元。安装温度是全模型条件，不能给不同单元设置互相矛盾的安装温度。

| 辅助模块 | 可提供的字段 | 实际目标 |
| --- | --- | --- |
| `bend` | `bend_radius_mm`、`bend_flange_count`、`bend_intermediate_nodes` | BEND半径、法兰数量和3组角度/节点槽位 |
| `rigid` | `weight_kg`、`rigid_type` | RIGID本体重量及图形类型 |
| `rigid_weight_kg` | 数值简写，等同 `rigid.weight_kg` | RIGID重量 |
| `reducer` | `second_diameter_mm`、`second_thickness_mm`、`reducer_alpha_deg` | REDUCERS第二截面及锥角 |
| `restraints` | 约束对象列表 | RESTRANT |
| `forces` | `{node,cases}` 对象列表 | FORCMNT，F1–F9各槽 |
| `tees` | 焊缝/SIF对象列表 | SIF&TEES |

弯头中间点为 `{node,angle_deg,slot}`，最多3个；slot取1–3。节点不能与主节点或其他弯头节点冲突，角度须位于已有总角范围内。总角由相邻中心线决定，本入口不通过修改辅助卡强行改变管道几何。修改半径和尺寸也不会自动移动主节点。

刚性件、弯头及异径覆盖只接受原来相同类型的单元，不把直管暗中转换成别的物理元件。同一请求不能同时通过 `element_overrides.weight_kg` 和刚性辅助覆盖设置同一个重量；后续修订切换重量入口时，以新请求取代之前的旧入口。

`restraints` 对象必须有 `node`、`type`。可选字段为 `stiffness_n_per_mm`、`stiffness_nm_per_deg`、`stiffness_native`、`gap_mm`、`gap_deg`、`friction`、`connecting_node`、`direction_cosines`、`tag`。刚度单位不能同时提供多种；平移/转动间隙单位必须匹配。Guide的自动方向不会被擅自写成固定X方向。

`tees` 对象必须有 `node` 和已适配的 `type`（1–17）。当前可写字段为 `sif_in_plane`、`sif_out_plane`、`pad_thickness_mm`、`fitting_outer_radius_mm`、`crotch_radius_mm`。Type7表示环向对接焊缝；不能把它当成三通。未实现的轴向、扭转或其他B31J专用字段会拒绝，不能仅写入JSON后声称已进原生卡片。

辅助列表按选定单元**整组替换**，不是向旧列表追加；`[]` 显式清空。节点须属于该单元的端点或显式弯头附加点。未列出的模块和其他单元保持原值。替换节点力时，需完整保留仍要使用的各F槽，例如：

```json
{
  "job":"public-rkr-document",
  "auxiliary_overrides":{
    "13":{"forces":[{"node":140,"cases":[
      {"fx_n":4225.8105345,"fy_n":4225.8105345,"fz_n":0,"mx_nm":0,"my_nm":0,"mz_nm":0},
      {"fx_n":2112.90526725,"fy_n":2112.90526725,"fz_n":0,"mx_nm":0,"my_nm":0,"mz_nm":0},
      {"fx_n":2112.90526725,"fy_n":2112.90526725,"fz_n":0,"mx_nm":0,"my_nm":0,"mz_nm":0}
    ]}]}
  },
  "import_native":false
}
```

`cases[0]` 为F1，最多9槽。未请求的整槽用 `null`；非空槽必须明确给出 `fx_n/fy_n/fz_n/mx_nm/my_nm/mz_nm` 六个有限SI数值，力为N，力矩为N·m。此向量不是荷载组合定义；例如 `W+P1+F2` 仍须通过静态组合路径单独写入并核对。RKR原输入950/475lb已经包含其反力工况处理，不能在此再次自动乘DLF。

## 执行参数与默认值

`execution_overrides` 只接受 `execution_options.py` 已验证的MISCEL_1字段：

`print_rigid_forces`、`print_properties`、`bourdon_option`、`branch_prompts`、`thermal_bowing_delta_f`、`liberal_allowable`、`uniform_load_g`、`pressure_stiffening`、`ambient_f`、`frp_alpha`、`optimizer`、`node_selection`、`final_ordering`、`collins_ordering`、`degree_determination`、`user_control`、`frp_shear_ratio`、`laminate_type`、`north_arrow`。

明确同名同义的源执行项先从PDF/TXT读取，调用方覆盖优先；其余采用已列明的writer默认。每项在 `model.execution_options_provenance` 中注明 `document`、`call_override`、`writer_default` 或安装温度的 `resolved_model_ambient`，并保持 `native_verified=false`，直到取得相应原生回显。`ambient_f` 必须与条件中的全模型 `ambient_c` 换算一致，不能形成两个不同的安装温度来源。

源 `Loop Closure Flag=2` 与厂商CII中的0/1提示开关尚未证实等价，不能直接映射。上述执行项也不等于全部72项CFG设置，更不等于Load Case Editor的8项工况选项。FRP字段虽有卡片位置，本例A106碳钢模型不因此变成FRP分析。规范年份、B31J规则及实际生效配置仍须分别验收。

每个新修订保存 `document-card-changes.json`：请求、累计覆盖、受影响单元、实际写卡值的修改前后、执行卡修改前后及原文页行证据。源快照SHA异常、未知或未匹配字段、错误节点/槽位及不能落到已适配卡片的参数，会在分配新修订前拒绝。新修订不沿用旧修订的应力结果，`analysis_complete` 保持false。
