# XJTU Engineering MCP

本项目的代码及文档采用 [MIT 许可证](LICENSE)。第三方依赖及商业工程软件分别适用其自身许可。

**机械设计、工程仿真与管道设计工具集** · [English](README.en.md) · [浏览全部源码](MCP/) · [下载完整 ZIP](https://github.com/2859135131/XJTU-Engineering-MCP-Public/archive/refs/heads/main.zip) · [安装指南](docs/setup.md)

需要从 Abaqus 的 ODB 导出应力云图，还是把 E3D 管线交给 CAESAR II 做分析准备？从下表选择对应的 MCP 服务即可，不必安装整套工具。

> **八套服务 · 147 个工具** · 一个 ZIP 包含全部服务源码、示例和测试。工程软件及其许可证需要自行准备。COMSOL 和 Ansys 默认仅启用离线检查。

## 按工作选工具

| 领域 | 服务与源码 | 适用任务 | 安装 ID |
| :--- | :--- | :--- | :--- |
| 有限元分析 | [Abaqus](MCP/Abaqus-MCP) | 检查作业日志、网格和模态频率，统计 ODB 场变量，导出历程 CSV 与云图 | `abaqus` |
| 多物理场 | [COMSOL Multiphysics](MCP/COMSOL-MCP) | 统计导出表，检查 MPH 模型、参数和解序列，按授权运行指定研究 | `comsol` |
| 工程仿真 | [Ansys Workbench](MCP/ANSYS-MCP) | 检查工程系统和参数、核对平衡方程与网格细化趋势 | `ansys` |
| 计算流体力学 | [Ansys Fluent](MCP/ANSYS-Fluent-MCP) | SpaceClaim 切域、Watertight 划网格、Fluent 求解、多工况扫参、流场绘图与质量诊断 | `ansys-fluent` |
| 计算流体力学 | [STAR-CCM+](MCP/STAR-CCM-MCP) | 检查 SIM 报告、分析监测 CSV、导出历史帧与截面、修复绑定 | `starccm` |
| 管道应力分析 | [CAESAR II](MCP/CAESAR-MCP) | 核对管道输入与工况，准备分析、读取已有结果 | `caesar-ii` |
| 三维管道设计 | [AVEVA E3D](MCP/E3D-MCP) | 预演布管，导出交换包并离线统计管件 | `aveva-e3d` |
| 机械设计 | [SOLIDWORKS](MCP/SOLIDWORKS-MCP) | 提取 STEP、计算质量属性、检查间隙和干涉，创建零件与固定装配，导出模型视图和 AP242 装配 | `solidworks` |

[公开项目对比与工具示例](docs/capabilities.md)

## 快速开始

在 Windows 上准备 Python 3.11+ 和 [uv](https://docs.astral.sh/uv/getting-started/installation/)。[下载 ZIP](https://github.com/2859135131/XJTU-Engineering-MCP-Public/archive/refs/heads/main.zip) 并解压，在包含 `install.py` 的目录打开 PowerShell。也可以直接克隆本仓库，不需要初始化子模块。

```powershell
python install.py
```

最后一行只列出目录。选择**一种**安装方式：

| 目标 | 命令 |
| :--- | :--- |
| 只做有限元后处理 | `python install.py abaqus` |
| COMSOL、Ansys 和 Abaqus | `python install.py comsol ansys abaqus` |
| 管道建模与应力分析准备 | `python install.py aveva-e3d caesar-ii` |
| STEP 几何检查与 SOLIDWORKS 原生建模 | `python install.py solidworks` |
| 全部七个服务 | `python install.py --all` |

安装器读取 [MCP/](MCP/) 下的源码，为每个服务建立独立环境。首次安装可能需要联网下载 Python 和依赖。安装后，按[配置指南](docs/setup.md)把生成的 JSON 或 Codex TOML **复制到自己的配置中并填写实际路径**。不会自动修改客户端、启动求解器或打开工程。

## 第一次使用

先用工程副本，把任务限定为检查。例如：

> 用 Abaqus MCP 只读列出这个 ODB 中的分析步、最后一帧和可用场变量。不要启动新计算，也不要导出图片。

> 用 E3D MCP 先检查可用规格，只预演一段管道，不要保存。给出待确认的尺寸和材料清单。

CAESAR II 接口的分析准备成功不代表已经求解。模型写入、报告修复与求解操作应分别确认，工程结果由专业人员复核。

## 加入目录

想添加新的软件接口？可[提交收录建议](https://github.com/2859135131/XJTU-Engineering-MCP-Public/issues/new?template=server.md)，或按[贡献指南](CONTRIBUTING.md)提交 Pull Request。无需邀请即可 Fork 并提出修改，由维护者审核合并。版本见 [catalog.toml](catalog.toml)，后续更新按[同步说明](docs/sync.md)手动引入。

[发布前检查与许可状态](docs/release.md) · [安全反馈](SECURITY.md)
