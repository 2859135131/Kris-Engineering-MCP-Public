# 公开发布检查 · Release checklist

每次发布前复核源码、文档、样例、依赖和再分发权限。商业工程软件、许可证和真实工程数据不在本项目的发行范围内。

## 当前检查范围

| 项目 | 公开前需要确认的事项 |
| --- | --- |
| 总仓库 | 复查七套源码及总仓库历史，包括文档、样例、测试、模板及维护脚本，核实各项目许可与署名要求 |
| Abaqus | 检查日志摘要、原生适配代码、可选报告依赖及[上游许可](../MCP/Abaqus-MCP/UPSTREAM_LICENSE.txt) |
| COMSOL | 核对[上游许可](../MCP/COMSOL-MCP/UPSTREAM_LICENSE.txt)，排除 MPH 文件、恢复目录、论文、知识库和本机配置；默认禁用原生访问和求解 |
| Ansys | 核对[上游许可](../MCP/ANSYS-MCP/UPSTREAM_LICENSE.txt)，仅保留固定检查脚本，不上传工程、结果及工作目录；默认禁用 Workbench |
| STAR-CCM+ | 核对示例、宏文件、测试路径和可选截面处理依赖 |
| CAESAR II | 主分支当前版本已去除个人模板和配套资料。发布前必须另查历史版本、分支、PR 及附件 |
| AVEVA E3D | 本地提供 APS 示例登录信息；复查工程引用、图纸示例与历史版本 |
| SOLIDWORKS | 检查桌面接口和几何库的许可，排除工程模型、活动文档路径和本机测试报告 |

该清单基于当前目录版本的文件检查，不代表完成历史扫描、授权审查或商业软件实机测试。

## 发布前逐项确认

- [ ] 确认作者、单位及第三方材料的再分发许可。逐仓库选择并添加适用的 [LICENSE](https://docs.github.com/en/repositories/managing-your-repositorys-settings-and-features/customizing-your-repository/licensing-a-repository)。
- [ ] 检查全部拟公开的分支、标签、历史、议题、附件、工作流日志和制品。发现泄露的凭据先撤销或轮换；仅删除最新版中的内容不足以清除历史。
- [ ] 按[敏感信息清理准则](../AGENTS.md)扫描实际下载包，人工复查示例、附件及元数据。确认无私人模板、配套资料、个人路径、凭据、内部信息、真实项目数据或未经授权的文件。
- [ ] 历史或其他拟公开内容仍包含敏感资料时，停止公开原仓库。经维护者批准，可使用审核通过的无历史快照建立独立发布仓库。
- [ ] 验证下载总仓库 ZIP 后，无原仓库权限也能安装；若某个快照不允许公开，不能只删除最新版本的文件，应使用审核过的内容独立发布。
- [ ] 使用无敏感数据的样例验证读写边界；区分工具发现、商业软件运行和工程结果验证。
- [ ] 由维护者确认发布范围并核对目录的 Git 树 SHA、安装说明及下载链接。

## English

Review licensing for the hub and each integration separately. Inspect the entire history, logs, attachments, project references, templates and native bridges before publication. Rotate any exposed secrets. Verify installation from a fresh hub ZIP. Obtain the owner's approval for the exact release scope before changing visibility.
