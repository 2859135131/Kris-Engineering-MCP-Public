# 原生 GUI worker 协议

`gui_worker.cs` 是独立 x86 .NET Framework UIA 客户端。本轮仅编译并运行托管守卫测试，未枚举进程窗口、读取 UI、加载厂商程序集或执行 GUI 动作。具体控件选择器应来自当前版本的实际 UIA 树；源码不预设控件坐标、兄弟索引或私有窗口消息。

父 Python 管理软件/作业双锁、普通作业定位事务、源原件拒写保护、GUI 会话所有权、完整进程家族、超时及求解结果核验。worker 不启动厂商程序、不修改注册表或 CONTROLU、不杀进程、不释放锁，也不把快捷键或 UIA Invoke 返回作为求解完成。

## 编译

使用本机 `.NET Framework v4.0.30319/csc.exe /platform:x86 /target:exe`，引用 `System.Web.Extensions.dll` 和 Framework `WPF` 目录中的 `UIAutomationClient.dll`、`UIAutomationTypes.dll`、`WindowsBase.dll`。产物放 `tmp` 或受控缓存目录，不提交 exe。

启动参数为 `gui_worker.exe ABS_REQUEST_JSON ABS_NEW_RESULT_JSON`。两份文件须位于 job_directory 内，结果不得已存在。结果同时输出 stdout。退出 0 仅表示本次请求动作/检查完成；异常退出 1，原生 UIA 超时可由父进程终止 worker，保留 GUI 会话及锁的未确认状态。

## 通用请求

```json
{
  "schema": "caesar-native-gui-request/1",
  "operation": "inspect",
  "parent_root": "C:/example/MCP/CAESAR-MCP",
  "job_directory": "C:/example/MCP/CAESAR-MCP/tmp/gui-copy",
  "source_job_directory": "C:/example/jobs/sample-pipe/revisions/r0002",
  "install_directory": "C:\\Program Files (x86)\\Intergraph CAS\\CAESAR II 2019",
  "model_a_sha256": "expected-current-copy-MODEL._A-sha256",
  "lease": {
    "token": "parent-owned-token",
    "job": "C:/example/MCP/CAESAR-MCP/tmp/gui-copy",
    "operation": "parent-operation",
    "root_lock": "C:/example/MCP/CAESAR-MCP/native-operation.lock",
    "job_lock": "C:/example/MCP/CAESAR-MCP/tmp/gui-copy/native-operation.lock",
    "created_at": "2026-11-15T13:00:00+00:00"
  },
  "session_file": "C:/example/MCP/CAESAR-MCP/tmp/gui-copy/gui-session.json",
  "session_sha256": "expected-session-json-sha256",
  "target": {"pid": 12345},
  "max_depth": 4,
  "max_nodes": 200,
  "include_values": false
}
```

路径必须为绝对真实路径且所有祖先无 symlink/junction。job 必须位于 lease.job 内且不同于 source_job_directory；只操作父进程明确建立的新副本。根锁固定在 parent_root/native-operation.lock，作业锁固定在 lease.job/native-operation.lock；两文件六字段与请求逐项一致。worker 在动作前复核锁、manifest SHA、注册表及 CONTROLU 的完整副本 MODEL 前缀。原作业 `_A` 还须与 manifest 的 source_model_a_sha256 一致。

安装硬固定本机 2019 四个 GUI 程序 SHA256，其他构建拒绝：

| 文件 | SHA256 |
| --- | --- |
| c2.exe | `56b699d9282939a934ff61fd3ceee10be7f0e999636b969447127d8c863e4286` |
| PREPIP.EXE | `e7221b7875c5bc06128e5556562031d1688c99246212c4b1bfebde1f73e467a1` |
| SLCEditor.exe | `f6a26df3985bbd2f1de721f4566d6939c578cc050eb014f82e53baf0b1ba674d` |
| OUTP02.EXE | `4670d7d5fdddfc791532f6b817281ab1346314a3738fc5490f2b96e5d5aaa099` |

## 父进程会话 manifest

```json
{
  "schema": "caesar-native-gui-session/1",
  "lease_token": "parent-owned-token",
  "job_directory": "ABS_COPY_DIRECTORY",
  "source_job_directory": "ABS_SOURCE_DIRECTORY",
  "created_as_new_copy": true,
  "created_at_utc": "2026-11-15T13:00:01+00:00",
  "source_model_a_sha256": "source-_A-sha256",
  "initial_model_a_sha256": "same-source-_A-sha256",
  "root_mode": "parent_attested_existing_c2",
  "phase": "job_open",
  "root_pid": 12345,
  "root_window_handle": 123456,
  "root_full_window_title": "actual-main-title-containing-ABS_COPY_DIRECTORY\\MODEL",
  "processes": [
    {"pid": 12345, "executable_name": "c2.exe", "started_at_utc": "actual-process-start-with-offset"},
    {"pid": 23456, "executable_name": "prepip.exe", "started_at_utc": "actual-process-start-with-offset", "window_title": "exact-observed-prepip-title-ending-in-\\MODEL]"}
  ]
}
```

root_mode 为 `new_process` 或 `parent_attested_existing_c2`。后者允许父进程已明确核实并接管的现有 c2 root，worker 不自动搜索或接管未知 GUI。除该显式 existing root 外，登记进程均须在本 lease 建立之后启动（允许 2 秒时间边界）。父进程提供实际进程开始时间；回读允许 1 ms 的序列化精度差，PID 复用/路径/SHA 不符拒绝。子进程当前父子谱系必须可追溯到登记 c2 root；无法证明则拒绝，不凭同名进程猜所有权。最多登记 32 个 GUI 进程。

phase=`before_open` 时仅允许 inspect/open_job 和关闭请求，不允许一般控件操作或分析。`open_job` 只能选择副本 MODEL.C2/._A。原生 CLI 启动是否成功应由父进程观测窗口/进程证明，worker 不假定 `c2.exe <MODEL>` 支持或成功。

phase=`job_open` 时，root_window_handle 与 root_full_window_title 必须来自已实际打开副本的主窗，后者必须含完整副本 MODEL 路径。每次变更动作都会复核该 root 窗口真实 PID、完整标题及 registry/CONTROLU。PREPIP 窗口允许厂商缩略标题，但必须与登记 window_title 精确一致、含正确盘符根且以 `\\MODEL]` 结尾；标题缩略本身不作为路径证据，完整 root 标题、定位及谱系共同绑定目标。

父进程发现新生 PREPIP/SLCEditor/OUTP02 后，应重新核实并更新 manifest，再以新 SHA 发下一次请求。worker 不自行收养新生或已有窗口。

## target 和选择器

target 必填已登记 `pid`，可附 `window_handle` 或 `window_selector`。句柄须仍属于该 PID；否则在该 PID 可见顶层窗口中按选择器查找，必须唯一。

selector_path 为 1..12 个语义选择器，每步默认仅搜索直接子元素，可显式 `scope="descendants"`。每步仍须唯一匹配，绝不按第 N 项选择：

```json
[
  {"automation_id": "actual-id", "scope": "descendants"},
  {"name": "actual-visible-name", "control_type": "ControlType.Button"}
]
```

可用字段为 automation_id/name/class_name/control_type/framework_id。选择器至少含 automation_id，或 name/class_name 加 control_type，严格区分大小写，不支持正则、坐标、索引或模糊文本。inspect 的 index/parent_index 仅用于呈现树结构，不能作为操作选择器。

## operations

| operation | 额外请求与行为 |
| --- | --- |
| inspect | 可指定 max_depth=0..8、max_nodes=1..500、include_values。target 未限定窗口时枚举该登记 PID 最多 16 个可见顶层窗口，返回 windows 及各自有限树；否则返回 target_window/controls。密码字段不读值。 |
| wait_main | 按 target 等待唯一窗口，timeout_ms=0..30000，默认 10000；不点击。 |
| invoke_control | selector_path；action 为 invoke/select/expand/collapse/set_value。set_value 需要 value，可用 expected_value 防止覆盖已变化的控件值。只用公开 UIA pattern；不支持的 pattern 直接失败。 |
| open_job | target 为登记 root c2 主窗或其已打开的 #32770 文件对话框；model_file 必须为副本 MODEL.C2/._A；path_selector/open_selector 为文件名及打开按钮路径。可提供 open_dialog_selector 先 Invoke 主窗的打开按钮，再等待同 PID 唯一 #32770；填入完整副本路径并逐字回读后才 Invoke 打开。此返回仅为打开请求，父进程须再次检查完整 root 标题再切 phase。 |
| send_shortcut | shortcut 必须精确 `Ctrl+R`，target 仅登记 PREPIP。检查无已按住的 Ctrl/Alt/Shift/Win/R，目标可见且启用，核实 PID/版本/完整 root 绑定/精确缩略标题，取得并再次核对 foreground 后单次 SendInput。任何失败均不重试快捷键。部分发送仅补释放键，不重发动作。 |
| close_window | 对唯一登记窗口执行 WindowPattern.Close；不杀进程，不自动确认保存/警告对话框。 |
| close_session | 按 OUTP02→SLCEditor→PREPIP→c2 顺序对已登记可见窗口发 Close。默认保留显式 attach 的 existing c2 root；父进程需明确 close_attached_root=true 才请求关闭该 root。所有关闭都可能弹出未处理对话框，不能按 Close 返回判断已退出。 |

Ctrl+R 是本机官方 Classic Piping Input Batch Run，可能完整执行检查、静力计算并打开 OUTP02；不把它用于 SLCEditor。当前没有放开 Ctrl+E/Ctrl+S/Alt+F4，也没有发送私有消息或伪造求解器启动参数。

## 结果与生命周期

结果 schema=`caesar-native-gui-worker/1`，包含 operation/job_directory/source_job_directory/parent_root/lease_token，以及 model_a_before/after、source_model_a_before/after、processes_before/after（登记进程 PID/开始时间/角色/alive）。动作完成用 action_completed，实际已调用动作另有 gui_action_invoked；发 Ctrl+R 仅增加 analysis_action_requested=true 和 SendInput 数量/前后台句柄。

成功 status 分别为 native_gui_inspected、native_gui_window_found、native_gui_control_invoked、native_gui_job_open_requested、native_gui_shortcut_sent、native_gui_window_close_requested、native_gui_session_close_requested。失败统一 native_gui_worker_failed。即使失败，gui_action_invoked=true 表示可能已有动作，父进程不得盲重试。

solver_completion_verified/native_output_ready/stress_analysis_verified 恒为 false。registered_processes_still_alive 仅覆盖 manifest 已登记进程；all_session_processes_exited_verified 恒为 false，requires_parent_session_tracking=true。快捷键之后可能出现未登记的求解器/输出进程，即使登记进程均退出也不能据此释放锁。父进程必须持续跟踪完整厂商家族、验证新输出及退出状态，正常关闭已登记 GUI，待整个会话确定结束后再恢复定位/释放保护和双锁。保留 OUTP02 可见时，操作仍须 pending，并保持相应生命周期所有权。

## 纯托管守卫测试

`tests/test_native_gui_worker.py` 使用假 `_A`、空安装目录及假 PID，确保在 UI/进程读取前拒绝错误 lease、root、源/副本、输出覆盖、指纹、旧 PID 声明、未登记进程、不支持的快捷键/选择器。有效静态请求也只到空 profile 拒绝，不读取任何现有 UI。此测试不能代替 root 后续对实际 UIA 控件/发送快捷键/正常关闭的实测。
