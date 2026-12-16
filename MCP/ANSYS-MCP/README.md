# Ansys Workbench MCP

在总仓库根目录运行 `python install.py ansys`，复制生成的配置。将 `ANSYS_INPUT_ROOT` 设为可信工程副本或导出表的绝对目录，调用时只传相对文件名。离线检查不需要安装 Ansys，可省略 `ANSYS_ROOT`。

| 工具 | 用法 |
| --- | --- |
| `ansys_doctor` | 检查输入目录、原生开关和指定版本目录内的程序，不检查许可证 |
| `ansys_inspect_workbench` | 用固定批处理脚本打开 WBPJ 副本，列出系统、常用组件及设计点 0 的参数；不刷新、不求解、不保存 |
| `ansys_verify_equations` | 依据用户提供的带符号系数、单位、绝对与相对容差，检查导出量的线性平衡 |
| `ansys_check_refinement` | 按网格间距从粗到细排序，检查最细两组的变化量及趋势，不代替收敛性论证 |

## 合成数据示例

在输入目录建 UTF-8 文件 `balance.csv`。每个量有唯一名称，单位须完全相同，不自动换算。表格上限为 8 MiB。

```csv
metric,value,unit
applied,10,N
reaction,-10,N
```

调用 `ansys_verify_equations`，预期和为 0：

```json
{"filename":"balance.csv","rules":[{"name":"balance","unit":"N","terms":{"applied":1,"reaction":1},"reference":0,"atol":0.01}]}
```

允许误差为 `atol + rtol * scale`。未指定尺度时，使用参考值和各加权项绝对值的最大值。网格检查另用 `metric,value,unit,spacing` 表，同一指标至少三组不同正间距；仅当最后一次变化不大于上一次且不超过 `atol + tolerance * abs(最细网格值)` 时通过。

## 原生模式

在安装并授权 Ansys 的 Windows 工作站设置 `ANSYS_ROOT` 为版本目录（包含 `Framework/bin/Win64/RunWB2.exe`），并显式设置 `ANSYS_ENABLE_WORKBENCH=1`。用 `ansys_inspect_workbench(filename="demo.wbpj")` 检查可信副本，同时准备配套的工程文件夹。Workbench 自身可能写锁文件、加载依赖或执行项目操作；目录限制不是沙箱。超时 600 秒后请检查本机进程。工具不接收命令、脚本或任意日志文件。

**Upstream / 来源**：选择性改编 [hongwenwang36-eng/ANSYS-Workbench-mcp @ 16333c08f4](https://github.com/hongwenwang36-eng/ANSYS-Workbench-mcp/tree/16333c08f4b68f1bbf28a27fe537b5dc72d8fa8b) 的程序定位、`ansys_mcp/journals/inspect.wbjn` 和 `ansys_mcp/verification.py`。保留 [MIT 许可](UPSTREAM_LICENSE.txt)。不包含远程控制、通用脚本执行、真实工程、检索库或商业软件。

**Verification**: run `python -m pytest tests` here with dependencies and pytest installed. The Workbench launcher is mocked; no commercial session is required for the tests.
