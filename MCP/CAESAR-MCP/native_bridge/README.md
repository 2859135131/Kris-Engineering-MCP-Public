# CAESAR II 原生桥

主程序 GUI 客户端见 `gui_worker.cs`，其独立请求/会话协议见 [GUI_PROTOCOL.md](GUI_PROTOCOL.md)。

`slce_worker.cs` 是 x86 .NET Framework 进程，封装已在隔离副本实测的 CAESAR II 2019 工况 DTO 读写及分析准备链。调用的是本机程序集公开成员；这不表示厂商发布或支持了 SDK。当前仅接受源码中列出的三个安装文件 SHA256 和程序集版本，其他版本拒绝。

工况读取、同值保存和修改后的独立进程回读已经实测。产品源码本轮只做编译及纯托管守卫测试；父进程仍须对产品集成链做实际回读验证。

## 编译和启动

使用本机 `.NET Framework v4.0.30319/csc.exe`，参数为 `/platform:x86 /target:exe`，引用 `System.Web.Extensions.dll`、`System.Xaml.dll` 及 Framework `WPF` 目录中的 `PresentationFramework.dll`、`PresentationCore.dll`、`WindowsBase.dll`。编译产物放在仓库 `tmp` 或父进程受控缓存目录；不提交厂商程序集或编译后的 exe。

进程参数为两个绝对路径：`slce_worker.exe request.json result.json`。请求、结果及结果旁的 `.stages.log` 都在本次 `job_directory` 内。结果和日志必须是新文件。退出码 0 才可能成功；父进程还须核对返回 schema、operation、job_directory、parent_root、lease_token、状态和最终输入指纹。异常或守卫拒绝退出 1，尽可能在 stdout 返回失败 JSON。原生退出或超时可能不产生完整结果，不能按已有日志推定成功。

## 请求协议

```json
{
  "schema": "caesar-native-load-cases-request/1",
  "operation": "apply_cases",
  "parent_root": "C:/example/MCP/CAESAR-MCP",
  "job_directory": "C:/example/MCP/CAESAR-MCP/tmp/native-job",
  "lease": {
    "token": "parent-created-token",
    "job": "C:/example/MCP/CAESAR-MCP/tmp/native-job",
    "operation": "parent-native-operation",
    "root_lock": "C:/example/MCP/CAESAR-MCP/native-operation.lock",
    "job_lock": "C:/example/MCP/CAESAR-MCP/tmp/native-job/native-operation.lock",
    "created_at": "2026-11-15T12:00:00+00:00"
  },
  "install_directory": "C:\\path\\to\\CAESAR II 2019",
  "model_a_sha256": "expected-current-MODEL._A-sha256",
  "model_j_sha256": null,
  "cases": [
    {"number": 1, "definition": "WW+HP", "stress_type": "HYD"},
    {"number": 2, "definition": "W+T1+P1", "stress_type": "OPE"},
    {"number": 3, "definition": "W+P1", "stress_type": "SUS", "alternate_sus_occ": true},
    {"number": 4, "definition": "W+P1", "stress_type": "SUS"},
    {"number": 5, "definition": "L2-L4", "stress_type": "EXP", "combination_method": "Algebraic"}
  ]
}
```

`parent_root` 和作业目录必须为绝对真实目录，路径链禁止 symlink/junction。`job_directory` 必须等于或位于 `lease.job` 下。根锁必须精确位于 `parent_root/native-operation.lock`；作业锁必须精确位于 `lease.job/native-operation.lock`。两锁必须不同，文件内六个字符串字段须与请求 lease 完全一致。worker 在原生调用前再次检查归属，不创建、不删除、不释放锁。父进程负责取得真实 `native_operations` 双锁，不能用复制的 JSON 代替互斥。

父进程还负责安装配置核验、超时、活动原件保护及普通作业定位事务。worker 只读核对 32 位 HKCU `Software\Intergraph CAS\CAESAR II\11.00\Settings` 的 `Default Data Path`（绝对作业目录，必须带末尾反斜线）和 `JobName=MODEL`，以及作业 `CONTROLU` 的 UTF-16 作业前缀必须为本目录 `MODEL`。worker 不修改注册表、全局 CFG、CONTROLU 或许可设置。父进程只在定位值仍属本次操作时恢复原值及类型。

`MODEL._A` 必须存在且 SHA256 与请求一致。非空 `MODEL._J` 必须提供其当前 SHA256；已核实的经典 2019 文件头为 `VER` 加 float32 `11.0`。文件头只是版本守卫，内容由原生 loader 读取，不能据文件头宣称已回读完整输入。缺失或空 `_J` 仅允许 `apply_cases` 和提供显式 cases 的 `prepare_analysis`；此时原生推荐工况只能标为未持久化。

| operation | 行为与成功 status |
| --- | --- |
| `read` | 原生读取非空已保存 `_J`，保持 `_A/_J` SHA 不变；`native_load_cases_read` |
| `save_roundtrip` | 原生读取已有 `_J`，调用 `DataHandler.SaveData`；`native_load_cases_saved_pending_new_process_readback` |
| `apply_cases` | 按完整请求数组重建工况集合，调用 `DataHandler.SaveData`；同上 |
| `prepare_analysis` | 可先应用 cases，再调用公开 `DataFunctions.ErrorCheck → Save → Analyze`；`native_analysis_prepared_pending_solver` |

`apply_cases` 必须提供非空 cases；`prepare_analysis` 有有效 `_J` 时可省略 cases，缺 `_J` 时必须提供。`read/save_roundtrip` 禁止传 cases。数组是整个目标工况集合，编号必须连续为 1..N，最多 999 项；不是局部 patch。

## 20 字段映射

每行输出始终包含下列完整 20 字段。应用请求每行至少提供 `number/definition/stress_type`，未知字段拒绝。枚举请求使用精确区分大小写的厂商成员名，或回读的 `{"name":"SUS","code":1}`；数字代替名称、名称编号冲突及未知成员均拒绝。数值只接受有限 JSON number，布尔值必须是 JSON boolean；nullable 字段保留 null。

| canonical 字段 | 原生公共 DTO 属性 | JSON 类型 |
| --- | --- | --- |
| `number` | `Number` | integer |
| `exclude` | `BypassLoadCase` | boolean |
| `name` | `Name` | string |
| `definition` | `Definition` | string |
| `stress_type` | `StressType` | enum |
| `alternate_sus_occ` | `AltSustained` | boolean |
| `load_cycles` | `Cycles` | nullable number |
| `output_status` | `OutputStatus` | enum |
| `output_type` | `OutputType` | enum |
| `combination_method` | `CombinationMethod` | enum |
| `snubbers_active` | `Snubbers` | boolean |
| `hanger_stiffness` | `HangerStiffness` | enum |
| `elastic_modulus` | `ElasticModulus` | enum |
| `elbow_stiffening_pressure` | `ElbowStiffeningPressure` | enum |
| `elbow_stiffening_elastic_modulus` | `ElbowStiffeningElasticModulus` | enum |
| `sus_occ_case_sh` | `SusOccCaseSh` | enum |
| `friction_multiplier` | `FrictionMultiplier` | number |
| `occ_load_factor` | `OccLoadFactor` | nullable number |
| `flange_analysis_temperature` | `FlangeAnalysisTemperature` | enum |
| `limit_state_load_type` | `LimitStateLoadType` | enum |

enum 输出始终为 `{name,code}`，不把成员编号转换成另一套假定编码。赋值使用已实测的公共 `Set<Property>` 方法逐项设置 20 字段，避免 UI property setter 因当前禁用状态丢弃 Alt-SUS、SH 或其他选项。

definition 仅规范化 ASCII 空格、转大写并移除与本行编号相符的 `L<N>=` 前缀。当前支持有符号十进制系数与荷载名称的线性表达式，例如 `WW+HP`、`W+T1+P1`、`L2-L4`、`2L2-L4`；不支持括号、星号或科学记数法。组合项只能引用已有较小编号的工况，并与原生 `Components` 解析结果逐项核对。Alt-SUS/OCC 当前支持的严格范围是 SUS/OCC 紧跟关联 OPE，不猜关联规则。

## 来源、保存与独立回读

`field_provenance` 按编号和字段给出：

- `request_explicit`：请求明确提供。
- `native_current`：有效已保存 `_J` 中同编号的当前值。
- `native_recommendation_unpersisted`：缺已保存 `_J` 时 loader 推荐集合中的值。
- `native_constructor_default`：新编号 DTO 的默认值。

这些标签只描述桥内数据来源。PDF 原文缺失的工程条件仍然缺失；任何原生当前值、推荐值或默认值均不能补成原文证据。

worker 返回 `cases_before`、`cases_requested_effective`，保存操作另返回 `cases_after_save`，分析准备另返回 `cases_after_prepare`，每行都是完整 20 字段。`cases_before_source` 区分 `native_persisted_J` 与 `native_recommendations_unpersisted`。顶层 `cases` 是最后阶段实际 DTO 快照。

只有独立 `read` 成功且读前后 `_J` 摘要完全不变，才设置 `format_verified=true/persisted_readback_verified=true`。保存/准备始终保留这两个标志为 false，并返回 `requires_new_process_readback=true`。父进程必须启动新的 `read` 进程，以保存后的实际 `_J` SHA 绑定完整 20 字段后再比较。

比较时枚举同时核对 name/code；null 与数值零不同；definition 只使用上述规范化；其他字符串/布尔/整数字段保持原值。显式请求和 `native_current` 字段须逐项保留。未请求的新默认字段可能由原生持久化规范化，例如 `UNDEFINED` 变为 `PMax/EC`；保留前后原值和逐字段 `native_normalizations`，不能将规范化变成原文已提供。若源字段不能严格保留或变化无法解释，父进程必须拒绝标记完整工况已核验。

## 分析准备返回值

`prepare_analysis` 依次要求 `error_check_result="NoErrors"`、`error_check_numeric=0`、`save_return=true`、`analyze_return=true`。另返回 `error_check_enum={name,code}`、`save_invoked`、`analyze_invoked`，及准备起止 UTC。任一条件不满足则失败，不执行后续步骤。

准备还必须生成或刷新非空、最大 2048 字节的 `C2CHAIN`，返回 `chain_before`、`chain`、`chain_text`、`chain_changed_since_prepare`。指纹包含 `exists/source/bytes/mtime_utc/mtime_utc_ticks/sha256`。worker 不执行链、不运行 INCORE/OUTP01、不生成或复制 NTXT，也不把 `Analyze=true` 作为求解完成。

整个 worker 的 `solver_invoked/native_output_ready/stress_analysis_verified` 恒为 false。`analysis_prepared=true` 仅表示公开准备链及 C2CHAIN 已核验。`input_j/output_j/final_j/final_model_a` 用实际文件指纹绑定输入；`file_sha256` 对应输出 `_J`，清理后再次核对摘要。父进程必须独立验证 C2CHAIN 指向已允许的安装程序及完整后续求解/输出证据。

## 原生XML结果导出桥

`xml_export_worker.cs` 正常加载本机 `StressIsoProject.dll` 的导出入口 `_DRVOUT@40`（或等价命名 `DRVOUT`），只适配SHA固定的2019构建。这是本机已验证的DLL导出入口，不构成厂商提供或保证兼容的通用SDK。父模块为 `native_xml_export.py`，MCP入口为 `caesar_export_native_results`。

调用采用x86、stdcall、void、10个指针。路径缓冲为260个UTF-16字符；两个窗口指针槽为0；报告选择数组为1146和8个Int32、全部1；末四个标量为2/1/0/0。第7参数选择XML，第8参数启用单位读取，第9参数不得解释为单位开关，第10返回值仅记录，不凭它判断成功。

worker先核对双锁6字段、父事务、实际Registry32定位、原DLL及副本_P/CFG/单位SHA。父进程全程保护原件，运行副本留在本job内部。厂商Fortran会以读写方式打开单位副本，副本不能拒绝其写权限；导出前后必须核对内容未变。只允许输出全新XML，不覆盖原模型或既有结果。父进程还要解析XML、确认原件未变、整棵进程树退出及定位恢复，之后才发布成功凭证。

## 托管测试

`tests/test_native_bridge_worker.py` 在仓库 `tmp` 下临时编译 x86 产品源码，使用假输入/空安装目录验证请求、路径、指纹、双锁、parent_root 与缺失 `_J` 的拒绝边界。测试不加载厂商程序集、不改注册表、不运行引擎。已有真实 API 研究证据位于 `review/runtimebridge`，不应替代产品集成后的当前作业证据。
