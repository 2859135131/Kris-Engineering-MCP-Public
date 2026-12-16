# 安装与接入 · Setup

[中文首页](../README.md) · [English](#english)

## 准备环境

推荐 Windows 10/11、Python 3.11 以上及 [uv](https://docs.astral.sh/uv/getting-started/installation/)。安装器使用 Python 标准库，uv 为每个服务准备 Python 3.13 环境。若本机缺少对应版本，uv 可能下载解释器。七个服务的源码已包含在[总仓库 ZIP](https://github.com/2859135131/XJTU-Engineering-MCP-Public/archive/refs/heads/main.zip) 中。解压后可直接安装，不需要 Git 或其他仓库的访问权限。首次安装通常需要联网获取依赖。

在总仓库根目录运行：

```powershell
python install.py
python install.py abaqus starccm
```

第一行仅列目录，第二行只安装两个服务。完整安装用 `python install.py --all`。安装会从本地源码构建服务并安装依赖，操作前请核对 [catalog.toml](../catalog.toml) 中的来源和版本。只安装所需服务，尤其不要在未审查的贡献分支上执行安装器。

## 选择配置格式

安装器在本仓库的 `.local/` 下为本次选择生成两个**示例文件**。重新安装时会重新生成示例，请在副本中编辑。

| 客户端 | 示例文件 | 操作 |
| --- | --- | --- |
| 使用 `mcpServers` 的 JSON 客户端 | `.local/mcp.example.json` | 只合并所需服务的条目，保留原有服务 |
| Codex | `.local/codex.example.toml` | 在用户配置 `~/.codex/config.toml` 或受信任项目的 `.codex/config.toml` 中合并对应表，避免重名；参见 [Codex MCP 文档](https://learn.chatgpt.com/docs/extend/mcp) |

不要覆盖整个客户端配置，也不要重复添加同名服务。模板里的 Python 和脚本路径指向本地安装位置，修改路径时可使用正斜杠。先替换所有 `<...>`，再重启对应服务或客户端。

更新后请重启对应 MCP 服务并刷新工具清单。新增功能与输入示例见[功能对比](capabilities.md)。若只用 STAR-CCM+ 的离线监测工具，请从客户端配置中省略 `STARCCM_EXECUTABLE` 和 `STARCCM_OUTPUT_ROOT`，不要保留它们的占位符。

## 每个服务要填什么

| 服务 | 本机设置 | 第一次连接建议 |
| --- | --- | --- |
| Abaqus | `ABAQUS_EXECUTABLE` 指向启动程序；`ABAQUS_ALLOWED_ROOTS` 为授权 ODB 或分析日志目录；`ABAQUS_OUTPUT_ROOT` 为单独输出目录 | 用 `abaqus_monitor_analysis` 检查日志。用 `abaqus_mesh_modal_summary` 只读核对已有 ODB 的网格与模态频率 |
| [COMSOL](../MCP/COMSOL-MCP/) | `COMSOL_INPUT_ROOT` 为可信输入目录；`COMSOL_ENABLE_NATIVE` 和 `COMSOL_ENABLE_SOLVE` 默认均为 0 | `comsol_doctor` 和 `comsol_summarize_table` 无需启动 COMSOL |
| [Ansys Workbench](../MCP/ANSYS-MCP/) | `ANSYS_INPUT_ROOT` 为可信输入目录；原生模式另需版本目录 `ANSYS_ROOT` 和 `ANSYS_ENABLE_WORKBENCH=1` | 默认用 `ansys_verify_equations` 检查合成 CSV |
| STAR-CCM+ | `STARCCM_EXECUTABLE` 指向批处理或可执行文件；`STARCCM_ALLOWED_ROOTS` 为授权 SIM、SIMH 或监测 CSV 目录；`STARCCM_OUTPUT_ROOT` 为单独输出目录 | `starccm_analyze_monitor_csv` 仅需输入目录，不用启动程序或配置输出目录 |
| CAESAR II | `CAESAR_INSTALL_DIR` 为软件安装目录；`CAESAR_JOBS_DIR` 为可写的独立工作目录；更新后重新安装以启用空白 Word 文档生成 | 查看能力，不导入或启动求解 |
| AVEVA E3D | 在服务进程的本地环境设置 `E3D_APS_USER` 和 `E3D_APS_PASSWORD`，只用 APS 示例账号，不写入仓库；核对[本地使用说明](../MCP/E3D-MCP/README.md) | 用 `e3d_component_takeoff` 统计 `exports/` 下已有交换包，无需登录 |
| SOLIDWORKS | 在 Windows 运行 `python install.py solidworks`。原生建模需要已授权的 SOLIDWORKS 和本机模板 | 按[自检说明](../MCP/SOLIDWORKS-MCP/README.md)列出 15 个工具，验证合成几何、质量属性、间隙、组件定位、AP242 回读和视图恢复。测试默认不连接桌面会话 |

两个 `*_ALLOWED_ROOTS` 值都是**包含 JSON 数组的字符串**。例如在 TOML 的对应环境表里可写 `ABAQUS_ALLOWED_ROOTS = '["D:/demo/odb"]'`。只授权需要的目录，不要指向整块磁盘。不要将本地配置、模型、许可证或输出提交到 Git。

## 验证、升级和排障

运行 `python install.py comsol ansys abaqus` 即可只安装这三项，原有 Abaqus 无需注册第二次。COMSOL 和 Ansys 使用输入目录下的相对文件名。仅对可信工程副本开启原生模式；外部依赖和模型自身的行为不受目录检查约束。

- 重新连接后先列出工具，核对服务名。列出工具不代表商业软件可运行、授权正常或计算通过。
- 找不到服务源码时，请确认已经解压整个 ZIP，且 `install.py`、`catalog.toml` 与 `MCP/` 位于同一目录，不要单独下载脚本。
- 网络超时先检查 uv 的网络设置。若本机已有 Python 3.13 和全部依赖缓存，可使用 uv 的离线模式重试。
- 各服务的 Python 环境位于 `MCP/<服务目录>/.venv/`。已有锁文件时使用 `uv sync --locked`，未提供锁文件时首次安装在本地解析依赖。默认只同步核心依赖，不包含 Abaqus 的 `plate` 或 STAR-CCM+ 的 `sections` 额外依赖。
- 更新时保留本地修改，将新版 ZIP 解压到新位置，或在干净的 Git 工作区内运行 `git pull --ff-only`。重新执行安装命令，核对并更新客户端里的路径。旧版 `.local/<ID>/<提交号>/` 安装不会被自动移除。
- 停用时先从客户端移除对应条目并关闭会话。确认无工程数据和未保存修改后再清理不需要的本地版本。不要把运行结果保存在安装目录。

## English

1. Extract the full hub ZIP on Windows and prepare Python 3.11+ and uv. Run `python install.py` from the hub root to list IDs. Select one or more IDs, e.g. `python install.py abaqus starccm`, or use `--all`. Review the pinned sources first: building dependencies executes code. No Git installation or separate upstream access is required for a ZIP install.
2. Each server gets a Python 3.13 environment under `MCP/<server-directory>/.venv/`. uv may download Python. Existing lockfiles are enforced; projects without a lock resolve dependencies locally on first use. Optional extras are not installed.
3. Copy entries from `.local/mcp.example.json` into a client using `mcpServers`, or merge the corresponding tables from `.local/codex.example.toml` into your [Codex configuration](https://learn.chatgpt.com/docs/extend/mcp). Keep existing settings, avoid duplicate IDs, and edit a copy: the templates are regenerated for each selection.
4. Replace every `<...>` before starting the client. For Abaqus and STAR-CCM+, provide the launcher, narrowly scoped input directories as a JSON-array **string**, and a separate output folder. For CAESAR II, specify the installation and job directories. Reinstall CAESAR II to generate Word reports from a blank document. For E3D, supply `E3D_APS_USER` and `E3D_APS_PASSWORD` in the local server environment only. Use sample credentials, never production ones. On Windows, `python install.py solidworks` requires no path placeholders. Run the [synthetic geometry, clearance, placement, AP242 and view restoration tests](../MCP/SOLIDWORKS-MCP/README.md) first. Native modeling requires a licensed SOLIDWORKS session and local templates.

For offline use, the STAR monitor CSV reader only needs `STARCCM_ALLOWED_ROOTS`. E3D component counts use existing bundles under `exports/` without login. STEP mass properties need no desktop session. Restart updated services and refresh the tool list.

Use `abaqus_mesh_modal_summary` to check an existing ODB. Poll `abaqus_job_status` before calling `abaqus_read_job_result`. The tool requires Abaqus Python and opens the ODB read-only.

Run `python install.py comsol ansys abaqus` for the three simulation integrations. Use relative input names under `COMSOL_INPUT_ROOT` and `ANSYS_INPUT_ROOT`. Native access requires trusted project copies, licensed software and local opt-in (`COMSOL_ENABLE_NATIVE=1` or `ANSYS_ENABLE_WORKBENCH=1` with `ANSYS_ROOT` pointing to the release folder). COMSOL solves also require `COMSOL_ENABLE_SOLVE=1` and explicit confirmation. Offline CSV checks need neither application.

5. Reconnect and list tools before opening any project. Verify vendor software and licenses independently. Use disposable project copies for operations that write data.
6. To upgrade, extract a new ZIP into a separate folder or pull a clean checkout with `git pull --ff-only`, rerun setup and update paths in your client. To disable a server, remove its client entry first. Keep user data outside the installation tree.
