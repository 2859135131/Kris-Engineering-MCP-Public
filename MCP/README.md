# 工程 MCP 源码 · Source snapshots

**每种软件一个独立目录。** 新增软件时在 `MCP/` 下新建并列文件夹，更新已有软件时沿用原目录。详见[贡献指南](../CONTRIBUTING.md)。

打开对应目录查看服务源码和测试。使用总仓库的[安装器](../install.py)可一次配置多项服务。

| 工具 | 本仓库服务入口 | 维护位置 |
| --- | --- | --- |
| [Abaqus](Abaqus-MCP/) | [src/abaqus_mcp/server.py](Abaqus-MCP/src/abaqus_mcp/server.py) · [网格与模态](Abaqus-MCP/docs/MESH_MODAL.md) | [本仓库](../README.md) |
| [COMSOL Multiphysics](COMSOL-MCP/) | [server.py](COMSOL-MCP/server.py) | [本仓库](../README.md) |
| [Ansys Workbench](ANSYS-MCP/) | [server.py](ANSYS-MCP/server.py) | [本仓库](../README.md) |
| [Ansys Fluent](ANSYS-Fluent-MCP/) | [src/fluent_mcp/server.py](ANSYS-Fluent-MCP/src/fluent_mcp/server.py) | [本仓库](../README.md) |
| [STAR-CCM+](STAR-CCM-MCP/) | [src/starccm_mcp/server.py](STAR-CCM-MCP/src/starccm_mcp/server.py) | [本仓库](../README.md) |
| [CAESAR II](CAESAR-MCP/) | [server.py](CAESAR-MCP/server.py) | [本仓库](../README.md) |
| [AVEVA E3D](E3D-MCP/) | [server.py](E3D-MCP/server.py) | [本仓库](../README.md) |
| [SOLIDWORKS](SOLIDWORKS-MCP/) | [server.py](SOLIDWORKS-MCP/server.py) · [质量属性](SOLIDWORKS-MCP/README.md#step-质量属性) · [AP242 装配](SOLIDWORKS-MCP/README.md#多文件-step-装配) · [视图](SOLIDWORKS-MCP/README.md#导出模型视图) · [原生建模与间隙检查示例](SOLIDWORKS-MCP/README.md#原生建模示例) | [本仓库](../README.md) |

七套服务均可独立安装，`catalog.toml` 记录各目录的 Git 树 SHA。功能说明见[对比与示例](../docs/capabilities.md)。CAESAR II 从空白文档生成报告，E3D 的示例项目登录信息须在本机提供。

These are regular files, not Git submodules. Revisions identify bundled Git trees; see the [hub-specific tools](../docs/capabilities.md). Use the [hub setup guide](../docs/setup.md#english) and adapt the generated templates to your machine.

[返回首页](../README.md) · [版本来源](../catalog.toml) · [同步更新](../docs/sync.md)
