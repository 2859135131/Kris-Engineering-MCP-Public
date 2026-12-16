# 本机验收摘要

验收环境：Windows、AVEVA Everything3D 2.10、APS /ALL、Python 3.13。

## 结果

- 主验收：40 项通过，0 项失败。
- 补充验收：7 组场景通过。
- 直管回归：通过。
- 中文注释调整后：6 个 Python 文件语法有效，排除说明文字后的执行语法树与修改前一致；MCP stdio 握手、26 个工具的中文描述及能力查询通过。

## 实际保存并读回的模型

以下类型均由 MCP 客户端调用 E3D 创建，在新会话中读取数据库引用与组件类型，并检查数据一致性。具体随机测试名称保留在执行电脑的本地验收记录。

| 类型 | 分支数量 | 实际原生管件类型 |
| --- | --- | --- |
| straight_pipe | 1 | 隐式直管材 |
| elbow_route | 1 | ELBO, ELBO |
| bend_route | 1 | BEND |
| tee | 2 | TEE |
| olet | 2 | OLET |
| cross | 3 | CROS |
| reducer | 1 | REDU |
| flanged_joint | 1 | FLAN, GASK, FLAN |
| valve | 1 | FLAN, GASK, VALV, GASK, FLAN |
| filter | 1 | FLAN, GASK, FILT, GASK, FLAN |
| instrument | 1 | FLAN, GASK, INST, GASK, FLAN |
| piping_component | 1 | FLAN, GASK, PCOM, GASK, FLAN |
| weld | 1 | WELD |
| coupling | 1 | COUP |
| fixed_tube | 1 | FTUB |
| support_attachment | 1 | ATTA |
| cap | 1 | CAP |
| blind_flange | 1 | FLAN, GASK, FBLI |
| closure | 1 | COUP, CLOS |
| pipe_assembly | 1 | FLAN, GASK, VALV, GASK, FLAN, ELBO, WELD |

## 补充检查

目录工具创建焊缝并回滚、拒绝目录类型错配和不存在的规格项、80→100 / 150→100 / 100→150 变径、DN15 螺纹堵头、垂直及负方向弯头路线。

主验收另验证 DN50 预演不落库、数据一致性检查失败时不保存、命令注入输入被拒绝、重名不覆盖、模型清单和目录分页查询。

## 复现

TXT 导出补充验收：`verify_export.py` 对 20 个已保存的 E3D 示例模型导出并检查 12E13.6 列宽、坐标增量、分支节点连接与弯头半径标志，另有 3 个错误输入拦截检查通过。此轮共有 27 个 MCP 工具。外径和壁厚在该测试中使用明确标注的演示数值；CAESAR II 未安装，因此尚未验证目标软件实际导入和应力计算。

再次复查：20 个模型重新通过 TXT 导出验收，新增从文本增量独立重建连通图、核对累计坐标的验证；错误输入拦截扩展为 4 组。`verify_sizes.py` 验证 DN80、DN150 的直管创建、保存、读回及实际外径/壁厚传递，并确认不存在的 DN123 被拒绝且未保存。测试截面仍只用于格式与参数传递验收。

```powershell
uv sync --locked
uv run --locked python smoke.py
uv run --locked python verify_tools.py
uv run --locked python verify_catalogue.py
uv run --locked python verify_export.py
uv run --locked python verify_sizes.py
```

smoke.py 与 verify_tools.py 会在示例项目中保存演示模型；verify_catalogue.py 仅预演。原始结果位于本地 verification.json、verification-catalogue.json，实际 PML 宏与 E3D 日志位于 runs/，均不纳入版本控制。

通过这些检查不代表目录的全部规格组合、其他 E3D 版本、真实工程项目或应力计算已获验证。

## 练习8修复和图纸（2026-11-12）

当前共31个 MCP 工具。练习8修复预演后回读确认未落库。注入测试错误的修复被原生检查拦截，没有留下部分修改。通过 MCP 保存后，独立会话确认10条管线和13只接口代理均通过检查，管线诊断从26条降到0条。保存结果含27个分支、275个显式管件。原样例快照修复前后匹配。

练习8逐条生成工程图和检验报告。另用 DN80 直管、四通、管帽、目录组装四个真实 MCP 调用验证保存自动出图与预演不出正式报告。测试模型已清理。

上文通用工具与 TXT 导出验收为清理旧演示模型之前的历史记录。练习8仍需对照教程复核尺寸及外部边界，完整的 CAESAR II 交换尚未验收。详见 [练习8说明](TUTORIAL_EXERCISE8.md)。

## 管件选型及布管规则（2026-11-12）

通过 MCP 读取建模指南与 /A3B 目录点集。RC100X80 的两只连接端口回读为 DN100/DN80、BWD，PA100 回读一只 TUB 端口及目录壁厚。不实目录项和固定弯头的自定义半径被拒绝。

DN100 弯头路线的实测最短直管为 847.6 mm。900 mm 的项目限值拦截保存，800 mm 的限值通过预演、保存和报告回读。另验证目录组装、带法兰阀门组件和支架附着点预演。练习8的10条管线重新生成报告并通过原生检查与独立回读，测试模型已清理。服务现注册32个工具。

## 原生ISODRAFT出图（2026-11-14）

此轮原生出图新增 `e3d_export_exercise8_native`，真实 MCP stdio 调用完成练习8整组10管导出：10份原生PDF、12张A2横版图纸，以及10份原生ASCII IDF TXT。100-C-12与50-B-9各2页，其余每管1页。入口为 `exports/exercise8/native/current/index.html`；原生来源、会话日志和文件SHA-256保存在同目录 `manifest.json`。

使用 `pdfinfo` 与 `pypdf` 确认页数、A2尺寸及目标管号；全部12页渲染并查看缩略图，另放大检查3张典型/复杂页。图形、尺寸、连接续页标记及BOM可读，未见明显图框裁切。检查后30份原生PDF/TXT/消息文件指纹均与清单一致，没有重新绘图、合并PDF或改写原生TXT。只读QA记录在 `current/qa/`，仅保留本机。

原生消息仍含：全部10管的Arial字体替代，8管的材料短码超过8字符，4管的多管道等级短码提示，以及250-B-5的E19螺栓需求计算失败/E17螺栓分配失败。部分图有 `MATL HOLD`，具体范围见[原生出图复核表](NATIVE_ISODRAFT.md#原生提示与人工复核)。成功出图不表示这些问题已经解决，不替代工程审核或CAESAR应力检查。

`tests/test_native_isodraft.py` 的22项mock测试通过，覆盖路径/管名白名单、原生文件格式与管号、超时证据、会话完成回调、同任务历史归档、导航链接与原生字节指纹。新增回归核对自然退出缺少Plotted时不得成功、非本工具current不得归档、输出根限制exports内部子目录，以及历史清单路径重定位和原生字节保持不变。mock测试不替代上述真实E3D出图；测试中的假文件不作为原生产物交付。本次防护修复只在临时目录运行测试，未重新调用实际E3D出图或修改已有current产物。

## IDF身份增强（2026-11-14）

该轮协议实际注册35个工具，清单重新通过MCP `tools/list` 导出。新增 `e3d_enrich_stress_bundle_from_idf` 已由真实stdio客户端调用，从已有10份原生IDF按管号和数据库ref关联练习8完整包的275个元件，275匹配、0缺配、0多余数字ref；没有启动E3D或重新出图。

结果保留31只原VALV，并确认5只INST为CVFL控制阀、3只INST为OP孔板；63只FLAN和68只GASK各有明确原生身份，3只PCOM为SB特殊盲板。其它102元件保留原始类型和unknown显示分类，不声称其显示细分已实现。派生包按SHA-256保存在 `exports/exercise8/enriched/`，原bundle、10份IDF和10份PDF共21文件指纹保持一致，没有添加或猜测任何重量。

`tests/test_idf_identity.py` 的19项临时样本测试通过，覆盖重复ref/管号、跨管与缺配、材料索引、源类型冲突、原始类型/重量保留、记录行号与SHA、原文件不改写和同内容复用。字段合同与可用性限制见[IDF身份增强](IDF_IDENTITY.md)。
