# CAESAR II MCP

当前策略为 `native_only`，不发送鼠标、键盘或UIA操作。`caesar_read_native_load_cases` 可直接回读已保存工况；`caesar_export_native_results` 已通过原厂DLL从现有 `_P` 导出XML，区分未输出的报告和未进行的规范校核，返回有单位的结果摘要及文件指纹。已有结果导出与新求解分别记录。

新增原生操作工具：`caesar_import_model` 负责实际导入；`caesar_prepare_analysis` 负责前处理、静态工况写入与独立回读；`caesar_get_analysis_status` 查询执行状态。工况产品桥已在隔离副本通过五工况、每行20字段的保存/回读/准备实测。完整 `caesar_analyze_model` 尚缺正常主程序调度后端，当前明确返回未接通，不将准备完成称为求解成功。调用示例及架构见[原生执行说明](docs/NATIVE_EXECUTION.md)。

2026-11-23修复受限进程中的C#桥编译：编译器的TEMP/TMP只指向本次任务内部目录，失败后保留旧日志并在独立目录重试，缓存仍须通过源码、编译器、exe及凭据校验。`caesar_capabilities` 新增当前进程的作业定位权限检查；编译成功不代表拥有CAESAR注册表写权限。更新代码后须重新连接MCP，详见[修复范围与验证](docs/BRIDGE_BUILD_FIX.md)。

独立的 CAESAR II MCP 服务，负责把 E3D 的整组管道、连接关系和工程条件转换为原生应力输入卡片，并衔接本机求解后端、输入回显和检验报告。它与 E3D MCP 分别配置、分别运行，通过上游导出文件交换数据。本机适配目标为 **CAESAR II 2019，11.00.00.4800**。

复杂管系入口为 `caesar_prepare_network`；完整流程入口为 `caesar_run_pipeline`。旧 `caesar_create_model` 等 TXT 直管工具保留兼容，不代表整个服务只能处理简单直管。运行模型、报告和本机配置请保存在本地。上游工具见 [E3D MCP](../E3D-MCP/README.md)。

服务现有 **48 个 MCP 工具**。文档入口支持从含完整输入回显的TXT/PDF填写卡片并生成原生模型；`caesar_update_document_cards` 可按单元修改主卡、弯头、刚性件、异径、约束、F1–F9、SIF及已适配执行参数，并实际重写CII。`caesar_verify_document_native` 核对实际输入和工况；`caesar_compare_reference_results` 逐项比较真实输出与参考。用法及限制见[文档直接建模](docs/DOCUMENT_INPUT.md)。输入面板目录对应 **26个模块、236个字段**；列入目录不表示全部原生功能已适配。另见[输入模块说明](docs/INPUT_MODULES.md)和[管件与目录](docs/COMPONENTS.md)。

公开RKR验证已完成本机五工况原生GUI求解，但与原报告不一致：最大应力比16.8%/节点120，参考26.1%/节点110；本机实际B31.3-2016，参考B31.3-2020，异径管及弯头的应力SIF也不同。求解完成不能代替参考复现通过。本轮同时修复FORCMNT节点行打包和NTXT空白继承读取；旧r0001–r0004不能作为有效节点力输入依据。无人值守求解后端及完整新版规范适配仍未验证。

## 独立管道输入检查

`caesar_check_model(job, mode="run")` 在同job内部副本异步调用原生前处理，`caesar_get_model_check_status(job, check_id)` 查询状态及分页诊断。`mode="read_existing"` 可直接读取既有中英文WRN报告，返回逐条消息、严重级别、编号、节点/单元及人工复核建议，重复编号不会合并。模型输入检查与静态工况的 `ErrorCheck` 分开。

本机已验证真实WRN解析；2019的PIERCK命令行入口能在手工保存后的模型副本完成前处理，但没有自动输出WRN，原始导入副本则出现超时。缺少新报告、缺少完整原生总数或权限不足时，新工具明确返回未核验，不把退出码0或报告中未列错误当成零错误。用法、状态和证据边界见[独立输入检查说明](docs/MODEL_CHECK.md)。

可直接对AI说“**对当前模型进行错误检查，逐条列出错误、警告和人工待办**”，或“**建模并导入完成后请自行检查，修改并重新导入后也检查一次**”。服务提供 `caesar_error_check` / `caesar_build_and_check` 两个MCP提示词模板，并在初始化说明、工具说明及能力接口中提供调用规则。自动检查由宿主AI实际调用工具执行，不是MCP后台任务；也可由用户自己在CAESAR中按Ctrl+E检查，再让AI读取WRN。完整示例见[提示词与调用规则](docs/MODEL_CHECK.md#直接输入给ai的提示词)。

### 使用时的操作顺序

1. 在CAESAR II的“管道输入”中打开生成的 `model.C2`，核对模型和卡片。
2. 输入提示词“请对当前模型进行错误检查，列出错误、警告和人工待办”，让AI调用MCP检查；也可在当前管道输入界面按 **Ctrl+E** 手动检查。AI返回权限不足或未取得完整检查报告时，使用界面检查并核对实际结果。
3. **先完成错误检查，处理错误并逐条核对警告**，再保存并关闭管道输入窗口。让AI写入工况前，已打开的静态工况编辑器也应先保存并关闭。
4. 可输入提示词让AI生成并通过MCP写入工况：“请先检查当前模型，列出错误和警告；处理错误后，提醒我保存并关闭管道输入和工况编辑窗口，再按原PDF生成、写入工况并回读核对。缺项或权限不足请明确说明。” 窗口未关闭时先提醒用户处理，不能直接覆盖编辑中的工况；检查未完成或仍有阻断错误时先处理检查问题。
5. 也可回到CAESAR II首页，点击 **“静态分析”**，进入静态工况编辑器，按原PDF或项目要求手动输入每条工况的荷载组合、应力类型和选项，核对后保存。`W`、`P1`、`T1`、`F1`分别引用模型中的重量、压力1、温度1和第1组力/力矩；实际数值应先在管道输入卡片中填写。AI未能写入时也可采用此方式。

核对工况定义、应力类型和工况选项后保存，在静态工况编辑器中点击右下角 **“分析”**，启动静态分析，再查看实际输出。错误检查完成、工况输入完成与应力求解完成分别确认；手工检查当前窗口的结果不会因MCP检查副本而自动更新。

分析成功结束后，在静态输出处理器中选中本次要导出的工况，将所需的应力、位移、约束反力报告及Input Echo、Miscellaneous Data、Load Case Report、Warnings点击“添加”放入右侧清单，选择 **“发送至文本（ASCII）文件”**，点击“完成”，保存到当前工作区的 **`report/MODEL.OUT`**。`.OUT`在此是原生文本文件，无需改为`.txt`。导出前确认右侧清单包含所选工况的结果报告；具体步骤和AI提示词见[分析后导出文本](docs/MODEL_CHECK.md#分析后导出文本到report)。

## Word 报告

报告在运行时从空白 Word 文档生成，不需要额外的模板文件。个人报告、样式和本地配置不应放入仓库。

创建或修改模型、更新原生导入或采集结果后，先提示用户是否生成报告，确认后生成带首页可点击目录的Word报告，包含输入对照、人工调整事项和应力结果三个模块。完整逐字段明细另存JSON。来源或本次结果缺失时明确标记，真实截图可用`caesar_generate_report`补充。

响应`report_docx`给出Word路径，`document_report`记录生成状态与指纹，原`report`继续指向HTML。默认不再生成密集的长篇PDF，已有历史PDF保持原路径。支持MCP elicitation的客户端会弹出选择；其他客户端返回`report_request`，由助手向用户展示并等待选择。`caesar_confirm_report`记录选择，同一修订的后续更新沿用选择，新修订重新询问。`caesar_report_policy`可读取固定规则，详见[报告规则](docs/REPORT_POLICY.md)。

## 练习 8 与整组管系

本轮重新从本机 E3D 只读导出练习 8 的10条管线、27个分支和275个元件，没有修改 E3D 数据库。当前重建的应力输入拓扑为329个单元、330个节点、6个连通分量；包括59个弯头、15个异径管、23处支接和13个设备接口，支接范围包含补充读取的 PIPCA。

复杂入口处理直管中心线、弯头、三通/支接、异径管、刚性件、SIF和边界卡片，保留各单元对应的上游管线、分支及元件来源。拓扑、卡片生成、原生导入和原生求解分别核验；以上数量说明已处理的输入结构，不能代替原生应力计算通过的证据。

练习8整组CII已通过原生 `Iecho.exe` 导入，转换程序退出码为0并生成C2模型。2026-11-14进一步核对发现，旧版任务的全局坐标将英寸数值填入应使用英尺的 `COORDS` 字段，导致六个连通管系的起始坐标放大12倍。该旧C2及其原生布局不能继续作为正确模型使用；导入成功没有证明全局几何保持。

修复后，全局起点改用ft，单元增量继续用in；重新导入后，从C2中的原生 `_A` 读取329个单元、6个全局起点，并重建330个世界坐标节点。3321项几何检查全部匹配，最大世界坐标分量误差约0.0374mm。验证范围见 [验证记录](docs/VALIDATION.md)。这次验证覆盖几何和截面；尚未完成整组NTXT工况回显、原生错误检查或应力求解。

本机整组模型的自动求解后端尚未验证可用。缺少 `analysis.command` 时，流程生成输入、工程图和报告，明确记录待配置/待求解，不输出虚构的应力结果。安装者提供的程序和参数仍需经过本机验证；配置中的验证标记不能代替原生输出证据。尚未取得的原生检查或整组结果保留为待完成状态。

## 条件从哪里来

| 输入 | 主要来源与处理 |
| --- | --- |
| 走向、中心线、节点、端口和管件连接 | E3D 完整导出及分支/元件属性，保留来源和指纹 |
| 外径、壁厚、弯头尺寸、异径及刚性件数据 | 上游元件/目录属性及安装者截面、重量映射；缺项采用假设时须记录 |
| 运行温度、表压、介质、保温 | 优先读取每个分支的上游条件，再读取安装者设置或试算默认 |
| 材料常数、许用应力、安装温度与热膨胀系数 | 显式输入、材料资料或安装者配置；材料引用不自动等同库选材成功 |
| 固定、导向、滑动、间隙和摩擦 | 明确的边界定义；缺失时只生成带假设标记的试算约束 |
| 规范、荷载组合和原生求解程序 | 项目要求及安装者经过验证的本机配置 |

条件优先级为：**调用方覆盖 → 当前分支的 E3D 属性 → 安装者管线设置 → 安装者全局设置 → 内置试算默认**。每一项均记录数值、原始值、来源、缺项标记和原因，不把其他分支的条件串用到当前分支。

练习 8 的27个分支均读到 E3D 温度50℃、压力0 Pa。0是上游已有值，会保留为0 MPa并提示核对是否为未设工况的占位值，不能按“缺失”直接改成1 MPa。安装温度等未给出的条件采用默认时仍标记缺项；若安装温度取20℃，应明确记录30℃温差。

内置试算默认包括：运行/安装温度20℃、表压1 MPa、E=200000 MPa、ν=0.3、管材密度7850 kg/m³、介质密度1000 kg/m³、许用138 MPa、屈服240 MPa、线膨胀系数12×10⁻⁶/℃、负壁厚公差12.5%，保温及腐蚀裕量0，材料库编号1（LOW CARBON）、规范编号3（B31.3）。**这些值均是缺少资料时的试算假设，不是教程给定的设计条件。**

当前复杂CII入口写入真实运行温度，热膨胀由原生材料库曲线计算；独立提供的线膨胀系数目前保留在条件记录中，尚未覆盖材料库曲线。报告应明确这一差别，不能把记录了系数当作该系数已在求解器中生效。

复杂入口还可显式提供T1–T9/P1–P9、冷热态弹性模量、SH1–SH9/F1–F9、焊缝效率/折减系数、正壁厚公差、水压试验压力以及护层/内衬条件。新增字段为可选项，未请求的槽位保持未请求或writer继承语义，不自动生成九组默认工况。数组、单位和继承规则见[条件说明](docs/CONDITIONS.md)。这些输入已准备并写入CII，与原生软件实际回显核验是两个阶段。

默认 `boundary_policy="trial_anchor_interfaces"` 把设备接口暂作固定端，并为没有固定端的连通分量补一个试算固定节点；这些约束全部标为 `assumed`。设备接口的几何连接不等于真实固定约束，真实支吊架仍可能缺失，需要检查报告逐项列出。

## 安装与本机配置

```powershell
uv sync
.\.venv\Scripts\python.exe server.py
```

没有 uv 时，可用 Python 3.13 建立独立环境并安装依赖：

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install "mcp>=1.27,<2" "pypdf>=6,<7" "reportlab>=4,<5" "Pillow>=11,<13" "python-docx>=1.1,<2"
```

服务使用 stdio，由 MCP 客户端启动。将 [mcp.example.json](mcp.example.json) 的 `caesar-ii` 条目加入客户端配置，并修改其中绝对路径；`aveva-e3d` 保留为另一服务条目。安装目录默认是 `C:\Program Files (x86)\Intergraph CAS\CAESAR II 2019`，可通过服务环境变量 `CAESAR_INSTALL_DIR` 指定。

任务根默认是软件目录下的 `jobs/`。需要将案例工作文件直接保存到项目目录时，在 **MCP宿主启动服务的环境**中设置绝对路径 `CAESAR_JOBS_DIR`，例如：

```powershell
$env:CAESAR_JOBS_DIR = 'C:/example/jobs'
```

此时同一 `task_name` 的输入和模型保存在 `<任务根>/<任务>/revisions/r0001/`、`r0002/`，`task.json`、`active.json` 和 `report/` 仍归该任务；后续修改沿用同一任务。该变量只改变任务根，软件和安装者配置仍留在原处。相对路径和空值会拒绝；未设置时保持原 `jobs/` 行为。它不是 `config.json` 字段或工具参数，客户端启动的服务须实际继承此环境变量；读取与修改也只接受当前任务根内的目录，不会自动迁移旧任务。

安装者可通过 `caesar_configure_installer(settings)` 保存本机设置，或参考 [config.example.json](config.example.json) 填写本地 `config.json`。配置允许：

- `defaults`、`pipe_overrides`：全局及按管线区分的工程条件。
- `attribute_map`：规范字段与实际 E3D 属性路径的映射。
- `sections`、`component_weights`：截面及管件重量映射。
- `restraints`、`boundary_policy`：边界列表和缺失边界的处理策略。
- `analysis`：本机原生求解后端设置。

模板中的 `confirmed=false`、`example_only=true` 表示未确认；即使填写了数值，报告仍将其列为假设。工程数据核对后再更新确认状态。实际 `config.json`、任务、报告和环境不进入 Git。配置不存放账号或密钥。

每个整组任务保存 `installer-config-snapshot.json`。只修改温度、压力等条件时，更新工具默认复用旧任务的安装者快照，避免后来全局配置变化连带改变材料、元件重量或其他映射。修改全局配置不会自动重写旧任务的卡片。若旧任务因求解后端未配置而待求解，安装新的 `analysis` 设置后，应调用 `caesar_update_network(job, installer_config=新config路径)` 创建新版本，再对新版本运行分析。

`analysis.command` 必须是安装者本机验证过的程序与参数数组，首项为本地 `.exe` 的绝对路径。后端使用 `shell=False`，仅替换固定占位符 `{job_dir}`（任务目录）、`{model}`（C2或已解压的原生输入）和 `{cii}`（中性输入）；不把 PDF、TXT 或属性文本当成命令，不拼接 shell 表达式。服务不预设未经验证的 CAESAR 求解命令。未配置、程序不存在、退出失败或缺少原生输出时，分别返回相应状态并写入报告。

## 整个流程的调用

1. 用 `caesar_inspect_upstream(source)` 检查完整上游导出，核对管线、分支、元件、接口和连通性。复杂模型需要包含这些辅助信息的导出，不能只把一串折线当作完整管件定义。
2. 用 `caesar_resolve_input_conditions` 查看每个分支的条件来源和缺项；可让安装者补充配置，缺失项则继续使用明确标记的默认。
3. 调用 `caesar_prepare_network` 建立整组卡片、工程图、条件/缺项表及任务快照，默认衔接原生 CII 导入。
4. `caesar_run_analysis(job)` 启动经过配置的本机后端，`caesar_poll_analysis(job)` 查询状态。后端未配置时明确保留待求解状态。
5. `caesar_collect_network_results(job)` 采集已有的多工况原生回显和输出，更新每条管线及整组报告。

`caesar_run_pipeline` 将上述准备、原生导入、求解请求和报告衔接为一次流程调用。例如：

```json
{
  "source": "E:/path/to/exercise8-upstream.json",
  "overrides": null,
  "installer_config": "C:/example/MCP/CAESAR-MCP/config.json",
  "section_overrides": null,
  "restraints": null,
  "run_analysis": true
}
```

`source` 接受练习8报告快照目录，或声明 `schema="e3d-stress-bundle/1"`、`units="mm"`、`axis_order=["E","N","U"]` 的完整交换JSON/结构化TXT。结构化TXT与JSON采用相同的数据内容，仅文件扩展名不同；本轮也已生成练习8整组TXT。先用 `caesar_inspect_upstream` 确认可读。只建模时使用 `caesar_prepare_network`，或在完整流程中设 `run_analysis=false`。`caesar_update_network` 创建新版本，保留原模型、来源和历史报告。工具实际参数以客户端获得的 schema 为准。

E3D原生ISODRAFT的 `native-transfer.txt` 属于ASCII IDF，不是上述结构化TXT，也不是CII；配套PDF可用于核对上游图形和材料表。不能仅凭 `.txt` 扩展名或改名导入。任意IDF解析及PDF自动重建不包含在当前完整交换合同中。

## MCP 工具

| 整组管系工具 | 用途 |
| --- | --- |
| `caesar_inspect_document` | 直接解析TXT/PDF输入回显及证据，判断能否完整建模 |
| `caesar_create_from_document` | TXT/PDF直接填写逐单元卡片、生成CII/C2和检验报告 |
| `caesar_report_policy` | 读取Word报告规则及触发阶段 |
| `caesar_confirm_report` | 记录用户生成或暂不生成的选择，确认后生成当前修订Word |
| `caesar_generate_report` | 为已有模型重建Word，可附实际截图或显式参考，不改模型或启动求解 |
| `caesar_list_card_types` | 列出卡片类型及当前映射范围 |
| `caesar_inspect_upstream` | 检查完整上游导出及连接结构 |
| `caesar_resolve_input_conditions` | 合并分支条件、配置和默认，记录缺项与来源 |
| `caesar_configure_installer` | 保存本机安装者设置 |
| `caesar_prepare_network` | 建立整组输入、工程图、报告及默认原生导入 |
| `caesar_run_analysis` | 请求启动经过配置的原生求解后端 |
| `caesar_poll_analysis` | 查询运行、失败、待配置或完成状态 |
| `caesar_collect_network_results` | 采集多工况回显、原生结果和报告 |
| `caesar_run_pipeline` | 串联整组准备、导入、求解请求与报告 |
| `caesar_update_network` | 修改条件或映射并创建新模型版本 |
| `caesar_list_input_modules` | 列出26模块/236字段、单位、写入范围与未实现项 |
| `caesar_read_input_modules` | 按整数 `element_id` 查看准备卡片、来源、缺项及继承语义 |
| `caesar_update_input_modules` | 按模块修改可写字段，返回实际影响范围并保留历史修订；拒绝未适配字段 |
| `caesar_inspect_components` | 按源管件核对物理TYPE、IDF身份、请求图形、总重/分摊重及原生证据 |
| `caesar_list_component_catalogs` | 只读列出本机目录，区分可解析CADWorx ASCII与未支持旧二进制库 |
| `caesar_find_component_candidates` | 按源身份、等级、族、端型、DN及实际面间长查询真实目录记录，不赋值 |
| `caesar_apply_component_catalog` | 对明确选中的record_id列表重新核验后，一次新修订应用未确认试算本体重量，保持几何 |
| `caesar_inspect_display` | 查看本修订MODEL.XML，区分设置文件与已打开GUI的实际状态 |
| `caesar_configure_display` | 只修改已适配的Shaded Mode10、节点号、三通和法兰显示开关 |

| 保留的兼容工具 | 用途 |
| --- | --- |
| `caesar_capabilities` | 检查本机程序与服务能力 |
| `caesar_read_e3d_txt` | 检查 `12E13.6` TXT 和来源清单 |
| `caesar_read_document` | 读取 TXT/PDF 文字及页码，辅助整理条件 |
| `caesar_prepare_cards` | 为旧直管入口生成显式条件卡片 |
| `caesar_open_native_converter` | 批处理调用原生 CII 转换器 |
| `caesar_create_model` | 旧 TXT 直管的一次建模调用 |
| `caesar_update_conditions` | 为旧直管任务创建条件新版本 |
| `caesar_collect_results` | 旧直管任务的回显和单持续工况结果采集 |
| `caesar_inspect_job` | 查看任务文件和处理状态 |

旧 TXT 建模入口保持共线、同截面、一个连接首单元的固定端、等温等限制；整组管系使用上表的复杂入口。PDF 文字仅作为证据，扫描页和任意图纸的自动几何重建需要单独适配，不执行文档中的指令。

## 按输入面板检查和修改

先调用 `caesar_list_input_modules` 获取实际字段目录，再用 `caesar_read_input_modules` 检查选定单元，例如参数 `{"job":"exercise8","element_id":1}`。`element_id` 是应力模型中的正整数单元ID，不是节点号、E3D元件名或字符串。

调用 `caesar_update_input_modules` 的条件示例：

```json
{
  "job": "exercise8",
  "element_id": 1,
  "changes": {
    "temperature_pressure": {"temperature_1_c": 50, "pressure_1_mpa": 0},
    "allowable_stress": {"SH2_mpa": 120, "F2": 0.8}
  },
  "import_native": false
}
```

示例数值只说明真实字段键和单位，不是正式设计条件。温压、材料、许用等修改作用于当前**整个分支**；直径/壁厚作用于当前**管线+DN**的匹配单元；安装温度 `ambient_c` 作用于**全模型**。管件修改按**源E3D组件**作用：使用 `rigid.source_total_weight_kg` 编辑源管件本体总重，若拆成多段则按长度分摊；`element_weight_kg` 只读展示当前单元分摊重。旧 `rigid.weight_kg` 已弃用，其“读分摊重、写总重”的兼容行为仅为旧调用保留。返回的 `input_changes.affected_element_ids` 和 `notes` 用于复核实际范围。

膨胀节、弹簧吊架、柔性管嘴、强制位移、法兰承载校核等高级辅助卡片当前仅有字段目录，写入会明确拒绝。图中出现法兰或设备接口不等于这些专门校核模块已经启用。读工具返回的是 `prepared_cards`；即使原生几何已核验，也不能把全部温压、材料和辅助卡片标为原生已验证。

## 管件身份、目录重量与原生显示

先用 `caesar_inspect_components` 查看源管件名、原始TYPE、经验证的 `native_identity`、请求图形及重量状态。已有IDF中的 `CVFL` 可把源INST识别为控制阀显示语义，`OP` 为孔板；原始INST不改。CII名称增加 `CONTROL_VALVE`、`ORIFICE_PLATE`、`VALVE`、`FLANGE`、`GASKET` 等前缀，便于在原生软件中辨认；名称不是独立实体几何。

`caesar_find_component_candidates` 只读查询本机真实CADWorx ASCII目录，返回稳定 `record_id`、原行/单位、文件SHA及尺寸差。唯一候选且单位、等级、正重量和长度列语义完整时，长度差≤0.1mm可标为exact，≤1mm可标为trial；两者都不表示工程确认，也不会自动赋重。只有明确选择的 `source + record_id` 列表才能通过 `caesar_apply_component_catalog` 应用到一次内部修订，应用前重新查库核验并保持节点、增量及截面不变。未匹配、歧义、缺重或尺寸语义不明的项保留缺项，不能为改变外观硬套其它型号。

目录试算重量记录 `weight_assumed=true`、`weight_reference` 及 `weight_state="assumed"`。物理件的0重量仍为 `missing`；只有明确声明 `component_role="construction"` 且重量0才为 `intentional_zero`，后者也要确认构造段适用性。源本体总重不含介质、保温、护层和内衬，不能把目录本体重或分摊重重复累计。

显示工具只支持本机XML已核对的Shaded `Mode=10`、节点号、三通和法兰开关，不写入未经验证的“rigids”开关。完整原生导入核验通过且尚无 `MODEL.XML` 时，自动建立Shaded、三通/法兰on、节点号off的默认设置；已有XML不会被自动覆盖。显式配置会备份原XML，只改已知字段，已打开模型需重载核对。垫片和通用仪表没有专用Rigid Type图形，不承诺复现全部真实外形。

## 工程图、报告与状态

**交付件发到项目目录，不留在 MCP 仓库里。** 作业内的 `jobs/...` 只是中间工作区；交付用的模型与报告用 `caesar_publish_model`、`caesar_publish_report` 发到项目侧的 `model/`、`report/` 目录，例如：

```python
caesar_publish_model(job=r"jobs/psv1908-rev-a/revisions/r0015", target_dir=r"<项目>/model")
caesar_publish_report(job=r"jobs/psv1908-rev-a/revisions/r0015", target_dir=r"<项目>/report", name="PSV-1908_检验报告_r0015")
```

两个发布工具都只从作业读取、向外部目录写：先写临时名再原子替换，逐文件核对 sha256，并在作业内留 `native-publish-*.json` 凭证；目标目录必须是已存在的真实目录，不能与作业目录互为上下级。模型发布检测到 CAESAR 仍在运行会拒绝（它占用作业目录），报告发布只复制 `report-artifact.json` 登记的文件，缺文件时返回缺失状态而不临时补造。

同一个任务保存在一个顶层job中；练习8的稳定入口是 `jobs/exercise8`，内部版本按 `revisions/r0001`、`r0002` 递增。`active.json` 指向已准备好的当前版本，读取/更新工具可直接使用 `job="exercise8"`；需要核查历史时传具体修订路径。报告归档在 `jobs/exercise8/report/<修订号>/<时间>/`，包含整组和逐管结果。更新条件或卡片增加内部修订，不再为同一任务增加顶层时间戳job。旧时间戳任务仍可按原路径读取。整体工程图提供三个投影和交互缩放，并关联节点、尺寸及输入条件，以工具返回的实际路径为准。

每次报告应包含：

- 上游来源及指纹，管线/分支/元件与节点、单元的映射。
- 所有输入条件、原始值、换算后值、来源及缺项默认。
- 截面、弯头、支接、异径、刚性件、SIF和边界的映射及假设。
- 原生导入、求解后端、输入回显与多工况输出的实际状态。
- 已取得的应力、位移、荷载及警告；没有输出时明确待求解。
- 尚未核验的材料、支吊架、设备接口、规范和其他人工检查项。

报告现在同时提供源数据示意图 `工程图.svg` 和 `原生回读工程图.svg`。前者按上游模型绘制；后者使用从C2或 `_A` 实际读取的原点、单元增量和截面绘制，节点坐标表逐项并列源值与原生值。来源名称、颜色和尚未回读的弯头/支接/约束标注仍通过源模型映射，不能因此称全部辅助卡片已验证。原生数据缺失、版本未知或节点/连接不能对应时，不复制源图冒充原生图。

原生几何核验结果记录在 `原生几何核验.json`。导入后、结果采集时和启动分析前均核对原生几何；若局部几何、全局位置或截面不匹配，分析入口拒绝启动后端，结果采集保持未完成。生成源图或旧的导入成功状态不能绕过这项检查。

CAESAR中的绿色线段可属于正常刚性件显示，不能只按颜色判断TXT损坏。旧writer把全部刚性件都标成阀门的行为已改为源类型/经验证IDF身份映射：VALV→阀门、FLAN→单片法兰，INST+CVFL→控制阀的通用阀门图形；GASK、OP孔板及其它未适配件保留未指定，显式覆盖优先。该类型影响图形分类，不能补足重量。未知重量仍以0作试算占位并保留缺项，不能把“0已写入”解释成实测零重；这会影响自重、支反力及应力结果，须补齐资料后再作正式计算。应核对节点/单元、刚性卡和源身份；隐藏绿色线不会修复遗漏的TUBE、错误刚性定义或重量。专用原生刚性回读只比较重量和类型，范围见[验证记录](docs/VALIDATION.md)。

2019原生格式可能把请求的type0、weight0存为空值。类型空值表示未指定，不能称已保存显式0；重量空值按零重量构造刚性件解释，不加入介质、保温、护层和内衬重量，须核对该处理是否适用于当前物理元件。专用核验保留原始值、空值标志和归一语义；即使匹配，也不消除工程重量缺项。

生成卡片、原生软件接受输入、求解进程退出、得到可解析结果、工程审签是不同阶段。整组报告目前不能写为“应力通过”。默认边界或材料未确认时，也不能因数值较低而标为工程可用。

模块与状态图见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)，输入面板及支持边界见 [docs/INPUT_MODULES.md](docs/INPUT_MODULES.md)，管件/查库/显示见 [docs/COMPONENTS.md](docs/COMPONENTS.md)，条件单位与来源规则见 [docs/CONDITIONS.md](docs/CONDITIONS.md)，实测范围与待完成阶段见 [docs/VALIDATION.md](docs/VALIDATION.md)。在 `caesar-mcp` 目录执行本地验证：

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -q
.\.venv\Scripts\python.exe verify_protocol.py
.\.venv\Scripts\python.exe verify_network.py --source "E:/path/to/exercise8-upstream.json"
```

`--source` 需指向练习8完整交换JSON/结构化TXT或原始报告快照目录。整组验证默认不启动原生程序；增加 `--native-import` 才会实际转换CII，同时增加 `--run-analysis` 会请求配置的原生后端。当前后端未配置时保持待求解状态。该脚本按练习8本次快照的已知数量和条件验收，会生成新的本地任务及报告。

### 待办表格与其他AI调用

报告第二部分逐条列出全部人工调整与待办，保留问题、原因、CAESAR输入位置和处理建议。`caesar_diagnose_todos`只读分页返回相同诊断，`caesar_repair_document_todos`按绑定证据的计划恢复有原文依据的已适配执行值，一次生成同任务新修订；缺条件和版本差异仍明确保留。使用顺序、状态含义和示例见[其他AI调用说明](docs/AGENT_WORKFLOW.md)。
