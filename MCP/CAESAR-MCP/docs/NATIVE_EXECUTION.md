# 原生导入与静力分析准备

这组工具把模型导入、工况写入和原生准备放进 MCP。当前已实测 CAESAR II 2019（11.0.0.4800）；其他安装版本会拒绝，不按相同界面猜测兼容。

当前执行策略为 `native_only`：不发送鼠标或键盘输入，不调用 UI Automation，也不自动回退到界面步骤。文件导入、原生工况读写与前处理可按已验证范围运行；完整求解、后处理或导出缺少已验证接口时，必须返回实际阻断原因。

首次调用可先执行 `caesar_capabilities()`：`native_job_context_access` 只检查当前进程能否取得作业定位注册表的写入句柄，不写入注册表。受限进程的C#编译已改用任务内部TEMP/TMP；此修复不能授予注册表写权限。更新、重试及验证范围见[桥接编译修复](BRIDGE_BUILD_FIX.md)。

| 工具 | 作用 | 当前验证范围 |
| --- | --- | --- |
| `caesar_import_model(job)` | 把当前修订的 CII 交给厂商 Iecho 转换，再独立回读模型 | 已实测生成 C2，并核对几何、刚性件及名称；保护已有结果和编辑中模型 |
| `caesar_check_model(job, mode)` | 独立运行管道输入前处理或只读采集WRN | 运行与报告解析分开；无新报告或完整原生总数时不宣称零错误，见[检查说明](MODEL_CHECK.md) |
| `caesar_get_model_check_status(job, check_id)` | 查询独立输入检查及分页诊断 | 只读状态和原文消息，不重试、不抢锁 |
| `caesar_prepare_analysis(job, load_cases, timeout_seconds)` | 在同一任务的新修订中完成原生前处理、工况保存、独立进程回读和分析准备 | 已实测五工况、每行 20 字段保存与回读一致；不代表已求解 |
| `caesar_analyze_model(job, load_cases, timeout_seconds)` | 完整分析入口 | 当前完整后端尚未接通，返回 `native_analysis_backend_incomplete`；不会用错误启动参数强行运行 |
| `caesar_get_analysis_status(job)` | 查询以上工具返回的具体修订 | 只读状态、日志与指纹；不重启、不抢锁 |
| `caesar_read_native_load_cases(job)` | 直接读取已有原生 `_J` 工况 | 返回每行20字段和输入绑定证据；不操作界面、不改模型 |
| `caesar_export_native_results(job)` | 用已验证的厂商DLL导出现有 `_P` | 生成XML及SI结果摘要；无鼠标、键盘或UIA，已有结果导出不代表新求解 |

`job` 使用模型工具返回的路径。查询时使用准备工具新返回的 `job`，不要把稳定任务入口误当成新修订；新修订准备成功前不会改动 `active.json`。

```text
caesar_import_model(job="…/revisions/r0002")
caesar_prepare_analysis(job="…/revisions/r0002")
caesar_get_analysis_status(job="准备工具返回的具体路径")
```

首次导入需要当前修订已有 `cards.json`、`model.cii` 及可核验的源模型。TXT/PDF 应先通过文档或管系准备工具转成这组输入；不支持从缺失几何的任意图纸猜测卡片。已有结果或原生编辑记录的修订不会被重导覆盖。

## 数据如何进入卡片

```mermaid
flowchart LR
  A[TXT / PDF] --> B[来源与结构化卡片]
  B --> C[CII 独立检查]
  C --> D[Iecho 原生导入]
  D --> E[原生 A / C2]
  E --> F[同任务新修订与 PIERCK 前处理]
  F --> G[原生工况 DTO 写入 J]
  G --> H[独立进程回读 20 字段]
  H --> I[ErrorCheck / Save / Analyze 准备]
  I -. 完整后端待接通 .-> J[CAESAR 主程序调度计算]
  J --> K[新结果与参考对比]
```

默认从当前 `load_cases_to_run` 读取工况身份，保留编号、应力类型、Alt 标志和荷载表达式。`load_cases` 可按完整行数组提供高级选项；不能借分析工具改变源工况身份。字段名、枚举和来源规则见 [原生桥协议](../native_bridge/README.md)。

主卡温度、压力、材质、尺寸等仍由模型卡片更新工具写入 CII；静态工况工具负责组合这些已输入的荷载，不把 `T1` 当作温度数值，也不把 `P1` 当作压力数值。

缺少高级选项时，保留原生建议或明确的试算默认，并记录 `field_provenance` 和未适配原文选项。默认值不能成为“原 PDF 已提供”的证据。

## 为什么准备成功还不等于求解完成

已核实的 `DataFunctions.Analyze()` 只准备分析文件并写出下一阶段程序；它本身不完成求解。原生 INCORE 可以运行，但 OUTP01 后处理还需要正常 CAESAR 主程序提供启动上下文。此前将链文件中的程序路径直接当成无参数命令，会造成后处理退出，不能据此报告应力成功。

当前保留完整分析入口的明确阻断。完整自动求解需进一步接入主程序正常流程；界面自动化与纯文件/API 操作应在能力说明中区分。不会构造或替换厂商内部启动校验值。

前处理退出码 0 也不等于零错误。本轮状态分别记录前处理文件是否新生成、工况原生错误检查是否通过、完整物理输入是否回读以及结果是否存在。`native_output_ready`、`analysis_complete` 和 `ready_for_engineering_use` 不由“生成了文件”统一置真。

## 文件与异常处理

同一个任务继续使用 `revisions/r000N`，不增加顶层 job。执行副本只复制准备输入及原生输入，不复制旧结果、旧前处理文件或旧 NTXT；原修订保留。

`native-analysis.json` 保存阶段状态，`native-job-context.json` 保存普通作业定位事务，`native-preparation.json` 保存复制来源和指纹，原生阶段日志及 worker 请求/结果留在相同修订中。

原生导入和分析共用全局/任务双锁。程序先挂起创建，再加入自有 Windows Job，防止超时后残留子进程继续写文件。只有确认整棵自有进程树退出后才恢复作业定位并释放锁。

若出现 `indeterminate` 或 `manual_recovery_required`，保留锁、句柄及恢复凭证；不要直接删锁重新执行。先核对实际进程、事务原值与当前值，避免把另一项工作覆盖。报告仍按每个模型修订的用户选择生成，后台轮询不重复创建报告。

## 现有结果的纯接口导出

`caesar_export_native_results` 使用正常加载的原厂 `StressIsoProject.dll` 的导出入口 `DRVOUT`。它只支持已实测的2019构建，校验原DLL指纹；不修改厂商文件，不调用私有地址。原 `_P`、输入、CFG和单位文件保持拒写保护，工作副本放在当前修订的 `native-results/<操作编号>/`，不会增加顶层job。

工作目录原样复制当前有效CFG及其明确指定的单位文件。XML中的应力、位移、力和力矩按各自显式单位换算成MPa、mm、N和N·m；XML的 `CNVCON` 不重复乘入。工况若只要求应力，未输出的位移、反力和内力保持缺失，不填0。OPE的 `NO CODE STRESS CHECK` 保留为未校核，不能解释为通过。

成功后 `native-results.json` 绑定原 `_P`、当前输入、XML及解析结果指纹，并记录进程树退出、原件未变、作业定位恢复。完整明细在该记录指向的 `parsed-results.json`。这条路径只导出已有计算结果，不能把新模型或 `_2` 转成 `_P`；无结果的模型仍需真实完整求解入口。
