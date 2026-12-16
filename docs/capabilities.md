# 工程 MCP 功能对比与调用示例

[中文首页](../README.md) · [安装配置](setup.md) · [源码目录](../MCP/README.md)

2026-12-16 核对七种软件。COMSOL、Ansys 及 Abaqus 新能力选择性改编自 MIT 项目，具体上游提交和许可见各服务说明。没有导入上游的配置、真实工程或开发历史。

| 软件 | 公开项目对照 | 总仓库本次补充 | 仍有差异 |
| --- | --- | --- | --- |
| Abaqus | [Abaqus-Control-MCP](https://github.com/Whfkl/Abaqus-Control-MCP) | [分析日志、ODB 场变量极值、网格与模态频率](../MCP/Abaqus-MCP/README.md)，保留历程与云图导出 | 不连接 GUI、不执行任意脚本、不提交或终止作业 |
| COMSOL | [COMSOL Multiphysics MCP](https://github.com/wjc9011/COMSOL_Multiphysics_MCP) | [导出表、模型、参数、解序列、指定研究](../MCP/COMSOL-MCP/) | 研究结果不写回模型，不提供通用脚本执行 |
| Ansys | [Ansys Workbench MCP](https://github.com/hongwenwang36-eng/ANSYS-Workbench-mcp) | [系统、参数、平衡方程及网格细化检查](../MCP/ANSYS-MCP/) | 不是全套 Ansys 产品接口，不提交求解或修改项目 |
| STAR-CCM+ | [starccm-mcp](https://github.com/RHerAle/starccm-mcp) 可读取部分版本 SIM 内的监测历史 | [分析导出的监测 CSV](../MCP/STAR-CCM-MCP/docs/TOOLS.md#监测量趋势) | 尚未直接解码 SIM 监测曲线；统计结果不是收敛判定 |
| AVEVA E3D | [aveva-e3d-mcp](https://github.com/nitin-121/aveva-e3d-mcp) 包括材料统计和连接路径查询 | [按规格和端口通径统计交换包中的显式元件](../MCP/E3D-MCP/docs/STRESS_BUNDLE.md#显式元件统计) | 尚未汇总隐式直管切割长度、损耗或采购重量 |
| SOLIDWORKS | [solidworks-mcp](https://github.com/soheil-mp/solidworks-mcp) 包括质量属性、装配 BOM 和工程图 | [计算质量属性](../MCP/SOLIDWORKS-MCP/README.md#step-质量属性)、[导出 AP242 装配](../MCP/SOLIDWORKS-MCP/README.md#多文件-step-装配)和[模型视图](../MCP/SOLIDWORKS-MCP/README.md#导出模型视图) | 不推断原生材料，不生成装配 BOM 和工程图 |
| CAESAR II | 本次未找到可核实、可直接对照的公开同类工具，按[现有原生接口](../MCP/CAESAR-MCP/docs/NATIVE_EXECUTION.md)核对 | 保留准备工况、回读工况和导出现有结果的流程 | 完整自动求解仍缺主程序调度后端。准备成功不能当作求解成功 |

## 可以直接交给助手的任务

- **Abaqus**：「先用 `abaqus_list_history_outputs` 检查最后一个分析步。列出有 RF1 的区域，让我选定后再用 `abaqus_export_history` 导出。报告样本数、横轴含义和 CSV 位置。」两个操作都要等待任务完成。横轴与复数数据语义见 [Abaqus HistoryOutput](https://docs.software.vt.edu/abaqusv2026/English/SIMACAEKERRefMap/simaker-c-historyoutputpyc.htm)。
- **STAR-CCM+**：「用 `starccm_analyze_monitor_csv` 检查这份 CSV 里 Continuity 最后 50 个样本，给出标准差和最大绝对值。样本不足时不要判定达标。」
- **E3D**：「用 `e3d_component_takeoff` 核对这个交换包里的三通数量，按侧口大小分开，列出缺规格的数量，不打开模型。」
- **SOLIDWORKS**：「用 `step_mass_properties` 检查这份 STEP，先给出体积、表面积和形心。没有材料密度就不要填质量。」

## 验证范围

在独立目录安装总仓库副本后，用 MCP 客户端执行 `tools/list`：Abaqus 11 个，COMSOL 6 个，Ansys 4 个，STAR-CCM+ 14 个，E3D 36 个，SOLIDWORKS 15 个，CAESAR II 48 个，共 134 个。工具数只表示注册和发现成功。Abaqus 的网格与模态摘要另用 2023 版实机验证，详见[验证范围](../MCP/Abaqus-MCP/docs/VALIDATION.md)。

使用本机 Abaqus Python 创建合成 ODB，通过 MCP 分页列出位移和反力，核对反力 CSV 的全部样本和源文件字节。STAR 和 E3D 使用合成 CSV、交换包；STEP 使用 Open CASCADE 合成实体与独立曲面。测试不涉及真实工程、生产数据库或商业求解任务。
