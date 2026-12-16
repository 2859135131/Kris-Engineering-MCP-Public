# COMSOL Multiphysics MCP

在总仓库根目录运行 `python install.py comsol`。复制生成的配置，填写 `COMSOL_INPUT_ROOT`（仅允许可信样例的绝对目录）。文件名使用该目录下的相对路径。不要开放同步盘根目录或接收外来模型的下载目录。

| 工具 | 用法 |
| --- | --- |
| `comsol_doctor` | 检查 MPh 版本和本机开关，不启动 COMSOL，不测试许可证 |
| `comsol_summarize_table` | 读取不超过 16 MiB 的 UTF-8 逗号分隔表，跳过 % 注释，统计指定数字列的个数和极值 |
| `comsol_inspect_model` | 查看 MPH 文件中的组件、物理场、网格、研究和数据集 |
| `comsol_list_parameters` | 分页返回参数表达式和说明，不求值 |
| `comsol_solution_values` | 按数据集返回已保存的内层（如时间）或外层（扫描）索引和值，不是空间场数据 |
| `comsol_solve_study` | 确认后在内存中运行一个指定研究，仅汇报解和数据集名称，不保存结果 |

**离线试用**：在输入目录建 `demo.csv`，写入下面的合成数据。调用 `comsol_summarize_table(filename="demo.csv", column=1)`，预期最小值 20、最大值 24。列号从零开始，不推断单位。

```csv
% time,temperature
0,20
1,24
```

**原生模式**：安装并授权 COMSOL 后，在本机设置 `COMSOL_ENABLE_NATIVE=1`。可选 `COMSOL_MCP_VERSION` 选择安装版本。每次请求启动独立的 [MPh](https://mph.readthedocs.io/en/stable/) 会话，从磁盘加载模型，结束后不保留会话。先用 `comsol_inspect_model(filename="demo.mph")` 核对名称。分页参数 `offset` 从 0 开始，`limit` 为 1–200。求解还需 `COMSOL_ENABLE_SOLVE=1`、精确研究名和 `confirm=true`。原生任务限时 900 秒，超时后检查本机进程和许可证占用。模型可能引用外部文件或执行内置操作，目录限制不是沙箱；只用可信副本。

**Upstream / 来源**：选择性改编 [wjc9011/COMSOL_Multiphysics_MCP @ 4cc1185d3a](https://github.com/wjc9011/COMSOL_Multiphysics_MCP/tree/4cc1185d3a4612ce07e50f3d05b5ef1e31be14f7) 的 `src/tools/{session,model,parameters,study,results}.py`。保留 [MIT 许可](UPSTREAM_LICENSE.txt)。不包含上游模型、论文、知识库、凭据或远端会话。MPh 与 COMSOL 单独安装，各自遵循原许可。

**Verification**: run `python -m pytest tests` in this directory with the project dependencies and pytest installed. Tests use synthetic tables and model doubles, not licensed solves.
