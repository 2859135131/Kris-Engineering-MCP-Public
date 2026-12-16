# ANSYS Fluent MCP Server (`ansys-fluent-mcp`)

一个基于 Model Context Protocol (MCP) 的本地 **ANSYS SpaceClaim + Fluent 自动化仿真服务**。让 Antigravity、Claude Desktop、Cursor 等任意 MCP 客户端直接通过自然语言驱动本机 ANSYS 进行几何切域、Watertight 划网格、Fluent 求解、结果导出、流场出图、多工况扫参与自动质量诊断。

> **本地安全运行**：所有 CAD 与流场计算均在你自己的电脑上调用本地 `SpaceClaim.exe` 和 `fluent.exe` 完成，不上传模型、不经过外部服务器。

---

## 目录结构

```text
ansys_fluent_mcp/
├── pyproject.toml
├── README.md
├── skills/ansys-fluent-cfd/SKILL.md   # 给 AI 的 CFD 调优操作手册
├── runs/                              # 独立算例输出目录（按 case_id 隔离）
├── src/fluent_mcp/
│   ├── server.py                      # MCP Server (Stdio) 入口与 14 个工具
│   ├── config.py                      # ANSYS 路径自动探测 + 流体/固体预设库
│   ├── schemas.py                     # Pydantic 参数校验模型
│   ├── case_store.py                  # 算例 manifest 与目录管理
│   ├── job_manager.py                 # 异步后台任务 + 单机并发锁 + MPI 清理
│   ├── parsers.py                     # 力报告/y+/残差/历史/CSV 解析器
│   ├── diagnostics.py                 # 自动化网格、残差、稳定性、y+ 诊断引擎
│   ├── templates/                     # 参数化 SpaceClaim (IronPython 2.7) & Fluent (V252) 模板
│   └── runners/                       # SpaceClaim / Meshing / Solver / Postprocess / Sweep
└── tests/                             # 单元测试、真实数据验证与 MCP Stdio 握手测试
```

---

## 支持的物理场景（已内置 + 预留扩展）

| 场景 (`problem_type`) | 状态 | 核心能力 |
| :--- | :--- | :--- |
| `external_aero` | **已完整验证 (Ansys 2025 R2)** | 自动/手动流体域与尾流 BOI、半模/全模、SST $k\text{-}\omega$ 曲率修正、升阻力/功率、`y+` 统计与 4 张高清流场/收敛图 |
| `internal_flow` | **已就绪** | 速度/质量流量/压力入口、压力出口、进出口总压降与质量守恒通量核查 |
| `heat_transfer_cht` | **已就绪** | 能量方程、流固共轭材料、热壁面 BC（恒温/热流/对流）、体积热源、重力浮升力、壁面温度与热平衡核查 |
| `transient_rotating` / `compressible_high_speed` / `multiphase` | **已预留枚举与注册表接口** | 可直接在 `templates/` 中增量扩展模板 |

---

## 安装与客户端接入指南（分享给他人使用）

### 1. 环境前提
- **操作系统**：Windows（推荐 Windows 10/11）
- **ANSYS**：本机已安装 ANSYS（含 SpaceClaim 与 Fluent，已验证 **2025 R2 / v252**，需有效 License）；通常安装器会自动设置 `AWP_ROOT252` 等环境变量。
- **Python**：Python `>= 3.10`。

### 2. 安装依赖
```powershell
cd ansys_fluent_mcp
python -m venv .venv
.\.venv\Scripts\pip install -e ".[dev]"
```

### 3. 在 AI 客户端中配置 MCP

#### Antigravity (`~/.gemini/config/mcp_config.json`)
```json
{
  "mcpServers": {
    "ansys-fluent": {
      "command": "C:/path/to/ansys_fluent_mcp/.venv/Scripts/python.exe",
      "args": ["-m", "fluent_mcp.server"]
    }
  }
}
```

#### Claude Desktop (`%APPDATA%\Claude\claude_desktop_config.json`) 或 Cursor (`.cursor/mcp.json`)
配置格式完全相同，将 `command` 指向你本机 `ansys_fluent_mcp\.venv\Scripts\python.exe` 即可。

---

## 核心 MCP Tools 一览

1. `check_ansys_environment` — 自动探测 `AWP_ROOT*`、`SpaceClaim.exe`、`fluent.exe`、CPU 核数（默认 `8` 核）。
2. `list_templates_and_presets` — 查看支持的物理模板与物性预设（`titan_n2_1km`、`earth_air_sea_level`、`mars_co2_surface`、`water_20c` 等）。
3. `create_cfd_case` — 创建隔离算例目录并导入 STEP / `.scdocx` / `.msh.h5` / `.cas.h5`。
4. `build_fluid_domain` — 无头 SpaceClaim 切出外流场、BOI 加密体与 Named Selections。
5. `generate_mesh` — Fluent Meshing Watertight Geometry 划 Poly-Hexcore 体网格 + 棱柱边界层。
6. `run_fluent_solver` — 配置材料/边界/求解器并运行计算（先落盘 `.cas.h5/.dat.h5` 再导出）。
7. `export_fluent_results` — 复用已算完的 `.cas.h5/.dat.h5` 重导升阻力、`y+` 与表面 CSV。
8. `postprocess_and_plot` — 汇总结构化 JSON 指标、出图并自动运行诊断。
9. `diagnose_cfd_case` — 独立运行质量诊断并计算目标 `y+` 对应的建议首层网格高度。
10. `run_full_cfd_pipeline` — 一键串联全流程（支持从 `domain`/`mesh`/`solve`/`postprocess` 任意阶段续跑）。
11. `run_parameter_sweep` — 复用同一 `.msh.h5` 批量扫描多风速/多攻角/多热流工况并生成 `sweep_summary.csv` 与对比图。
12. `get_job_status` — 查询异步任务状态、日志尾行与实时 `.trn` 残差/迭代进度。
13. `cancel_job` — 安全中止任务并调用 `cleanup-fluent-*.bat` 清理 MPI 进程。
14. `list_cases` — 列出所有历史算例及关键气动/热工 KPI。
