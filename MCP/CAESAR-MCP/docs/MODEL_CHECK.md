# 独立管道输入检查

`Ctrl+E` 是管道输入错误检查，`Ctrl+R` 是检查并计算的批运行。本组工具检查管道模型，不调用静态工况编辑器的 `ErrorCheck`，不启动INCORE/OUTP01，不发送鼠标、键盘或UIA操作。

## 调用流程

### 直接输入给AI的提示词

检查当前模型：

> 对当前模型进行错误检查，逐条列出错误、警告、对应节点或单元及需要人工核对的地方。

让AI在建模后自行检查：

> 建模并导入完成后，请自行进行输入错误检查；每次修改并重新导入后也检查一次，再汇报结果和待办。

读取已有人工作业结果：

> 读取我提供的MODEL.WRN，逐条解释已有检查结果，标明报告是否与当前模型对应。

由自己手工检查：

> 这次由我自己在CAESAR中按Ctrl+E检查，请告诉我入口，暂不运行MCP检查。

手工入口为管道输入窗口的“文件→错误检查”或 `Ctrl+E`。检查结束后，AI可用 `read_existing` 读取实际保存的WRN。`Ctrl+R`还会进行计算，不能与错误检查混用。

### 检查后设置静态工况

**先进行错误检查，再设置工况。** 在管道输入界面按 **Ctrl+E**，或让AI调用检查工具，处理错误并逐条核对警告。AI因权限不足或缺少完整报告而未核验时，先在界面检查；检查未完成或仍有阻断错误时，不继续写入。

让AI生成工况前，**先保存并关闭管道输入窗口，以及已打开的静态工况编辑器**。AI应先提醒用户关闭这些窗口，再用当前模型的真实任务路径操作，避免覆盖界面中未保存的编辑。

可直接输入以下提示词：

> 请先检查当前模型，列出错误和警告；处理错误后，提醒我保存并关闭管道输入和工况编辑窗口，再按原PDF生成、写入工况并回读核对。缺项或权限不足请明确说明。

AI根据原文整理工况，使用 `caesar_prepare_analysis` 写入，并用 `caesar_get_analysis_status` 和 `caesar_read_native_load_cases` 核对实际保存结果。以工具返回的新修订路径为准，不能把工况表已生成当成已写入；权限不足时说明具体状态，改用手动输入。

手动输入时，回到CAESAR II首页，点击 **“静态分析”**，进入静态工况编辑器，按原PDF或项目要求逐条输入荷载组合、应力类型及各工况选项，核对后保存。工况中的 `W` 为重量，`P1`、`T1`、`F1`分别引用管道输入卡片中定义的压力1、温度1和第1组力/力矩。工况编辑器负责组合荷载，具体数值在对应输入卡片中核对。

工况确认并保存后，点击静态工况编辑器右下角 **“分析”**，启动静态分析，再查看应力、位移和约束反力等实际输出。保存工况不表示已经求解完成。

若“静态分析”仍为灰色，先确认当前模型已保存，并在CAESAR的管道输入窗口完成错误检查、处理阻断错误。MCP在副本上的检查不会改变当前CAESAR窗口的检查状态。

### 分析后导出文本到report

1. 确认静态分析成功结束，进入“静态输出处理器”；也可从首页“静态”报告入口打开。先核对当前模型和本次工况，避免导出其他任务的旧结果。
2. 在左侧“已分析的荷载工况”中选中本次要导出的全部工况；本例为1–5，可用Shift连续多选或Ctrl逐个多选。
3. 从“标准报告”选择所需的应力、规范校核、节点位移和约束反力等报告，点击 **“添加”**，确认它们已进入右侧“按此顺序显示报告”清单。再将 **Input Echo、Miscellaneous Data、Load Case Report、Warnings** 一并添加。
4. 选择 **“发送至文本（ASCII）文件”**，按需要保留“生成目录（TOC）”，点击 **“完成”**。
5. 在另存为窗口选择当前工作区的 **`report`** 文件夹，文件名填写 **`MODEL.OUT`**，保留CAESAR II Out Files（*.Out）类型，点击“保存”。该OUT为ASCII文本，无需改名为TXT。
6. 打开实际保存的 `report/MODEL.OUT`，核对工况编号、报告标题、应力、位移、反力及单位。按更新后的示图选中本例五个工况，并确认右侧清单已加入各工况所需的结果报告；左侧选中后还需点击“添加”，再核对右侧清单。

可输入给AI：

> 分析完成后，请将本次全部工况的原生应力、位移和约束反力报告，以及输入回显、工况清单和警告，以ASCII文本保存到当前工作区的report/MODEL.OUT。若当前工具不能导出该原生文本，请提示我按上述界面步骤操作；文件实际保存后，再读取并核对工况、结果和单位。

当前 `caesar_export_native_results` 导出的是已有原生结果的XML，不会执行上述界面ASCII导出。宿主AI应按实际工具能力操作；需要用户手动导出时明确说明，取得真实文件后再读取，不能将自编摘要当作原生OUT。

### MCP给其他AI的调用规则

服务初始化的 `instructions`、`caesar_check_model` 工具说明和 `caesar_capabilities().model_error_check_invocation` 均包含调用规则。支持MCP Prompts的宿主还可选择 `caesar_error_check` 或 `caesar_build_and_check` 两个中文提示词模板；不支持Prompts的宿主可直接使用上面的自然语言提示词。

- 使用当前对话最近一次模型工具实际返回的job；目标不明确时先确认，不猜目录、不另建模型。
- 原生模型导入成功、或修改物理输入并重新导入后，由宿主AI自行发起一次检查；用户明确暂不检查、只生成文件或自己手工检查时遵守要求。
- 同一份输入已检查过时不重复运行；输入改变后重新检查。检查运行中只查询原check_id，不反复新建检查。
- 权限拒绝、超时、缺少新WRN或退出未确认时说明阻断并停止自动重试；不自行删锁、提权或改工程条件消除警告。
- 读完所有消息分页，再按级别、编号、节点/单元、正文和人工建议逐条汇报。已有报告和未核实计数不能写成“本次零错误”。

“自行检查”是对宿主AI的工具调用要求。MCP本身不会因启动、生成提示词或打开文件夹而在后台运行检查；宿主需要遵循服务规则并实际调用工具。报告生成的选择仍按原报告规则处理，暂不生成Word不等于暂不执行检查。

### 工具调用示例

先调用 `caesar_capabilities()` 查看 `model_error_check` 和 `native_job_context_access`。程序需要切换普通作业定位；权限拒绝时不会假装已经运行检查。

```python
# job使用模型工具实际返回的任务或修订路径。
started = caesar_check_model(job=job, mode="run", timeout_seconds=60)

# 只在返回native_model_check_starting等运行状态时轮询。
status = caesar_get_model_check_status(job=job, check_id=started["check_id"])

# 报告较长时按report.next_offset继续读取，不能只看第一页。
page = caesar_get_model_check_status(job=job, check_id=started["check_id"], offset=50, limit=50)
```

读取已由CAESAR保存的原生报告不需要注册表写权限：

```python
# 默认读取当前job的MODEL.WRN；也可显式提供其他位置的WRN绝对路径。
report = caesar_check_model(job=job, mode="read_existing", report_path=report_absolute_path)
```

外部报告会保留真实文件路径和指纹，但不会被当作当前job本次生成的检查报告。`run` 禁止携带已有报告路径，避免把旧报告放入新运行充当成功凭据。

## 怎样读取返回值

| 字段 | 含义 |
| --- | --- |
| `status` | 运行、权限拒绝、报告可读、报告缺失、失败或退出未确认等实际状态 |
| `process_completed` | 原生进程确实正常结束；单独为true不能证明零错误 |
| `errors / warnings / notes` | 已解析报告中的消息条数；没有报告时为null，不能当作0 |
| `report.messages` | 当前页完整消息及严重级别、编号、节点/单元、原始行号、人工复核建议 |
| `report.reported_counts` | 按读取到的消息计数；编号末尾的E不代表严重级别 |
| `report.native_totals / totals_verified` | 文件若有明确的三类总数，会与逐条消息核对；缺项、冲突或无法解析时为未核实 |
| `native_error_check_verified` | 仅本轮运行产生的新报告、总数完整匹配、输入未变、进程退出及定位恢复均核实时为true |
| `zero_errors_verified` | 在上述条件基础上原生错误数为0；警告仍需人工核对 |
| `completed` | 完整检查证据已核实；只读历史报告或只运行前处理时保持false |
| `audit_file` | 本次完整JSON；协议分页和文本摘要不会删减磁盘明细 |

`success=true` 可表示已有报告成功读取，或本轮报告成功采集；不能代替 `native_error_check_verified` / `zero_errors_verified`。本工具始终保持 `analysis_complete=false` 和 `ready_for_engineering_use=false`。

常见终态：

| 状态 | 处理方式 |
| --- | --- |
| `native_model_check_access_denied` | 先处理MCP启动身份；反复调用或编译不能补齐注册表权限 |
| `native_model_check_reported` | 阅读全部诊断，再查看完整总数和输入绑定是否核实 |
| `native_model_check_report_unavailable` | 进程完成但没有新WRN，错误数未知；不能报告检查通过 |
| `native_model_check_existing_report_read` | 只读采集成功，没有执行新的模型检查 |
| `native_model_check_failed` | 查看message、原生进程状态和check.log；超时不会算作通过 |
| `native_model_check_stale` | 当前输入指纹已变化，返回的只是历史诊断，需重新检查 |
| `native_model_check_indeterminate` | 退出或恢复未确认，保留锁及保护句柄，不自行删锁重试 |

## 保存位置和原件保护

同一个job下保存 `model-checks/<check_id>/check.json`、独立输入副本、进程日志及定位事务；`native-model-check.json` 指向最近一次检查状态。不增加顶层job，不切换任务active修订，不覆盖源WRN、NTXT、工况或应力结果。副本检查不会改变当前已打开CAESAR输入窗口的检查状态。

运行前固定2019 PIERCK指纹，复制_A或受控C2输入，不复制旧检查报告、前处理中间文件或结果。前处理在自有Windows Job Object中运行，确认整棵进程树退出后才恢复定位并释放双锁。没有修改注册表ACL、启动器完整性标签或Harness配置。

## 本机验证范围（2026-11-23）

- 从用户手工检查生成的实际GB编码WRN读取4条消息：164E注意1条、24E警告2条（节点20、160）、172E警告1条（100–110异径管）。文件没有完整总数，保留覆盖范围未核实。
- 手工保存后的PSV1908模型隔离副本，PIERCK退出0并生成新的前处理文件，没有自动生成WRN；状态返回报告缺失，错误数为null。
- 原始导入副本的PIERCK运行12秒后超时，已终止自有进程树并还原定位；未将该副本视为检查通过。两种输入行为不同的具体原因尚未定位。
- 当前DSH受限启动器仍会在作业定位权限检查处返回拒绝；`read_existing`不需要该权限。
- 普通及受限启动器均通过实际stdio协议发现46个工具，并正确读出用户报告的3条警告和1条注意、按节点分页；普通进程的运行结果为报告缺失，受限进程为权限拒绝，两个分支均未标记零错误已核实。
- `python -B -m unittest discover -s tests`：1032项测试全部通过，包括输入改变使历史检查失效、超时、未知进程树、定位恢复失败及真实Windows源文件拒写保护。

因此，本轮提供了独立运行入口、原生报告解析和明确的未核验状态；尚未证明所有模型都能通过纯命令行自动获得完整Ctrl+E诊断。不会用工况检查结果或静态Python检查替代CAESAR原生物理输入检查，也不会把本工具输出写成已有严格分析前置条件的通过凭据。
