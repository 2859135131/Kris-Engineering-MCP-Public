# 教程练习8参考复建与检查

Everything3D 2.10 的 APS /ALL 示例项目包含练习8的对应管线。MCP 在 `/SITE-PIPING-AREA01/MCP-SANDBOX` 保存8条主管线和100-B-1的两条泵口连接管，名称以 `/MCP-EX8-` 开头。

1. `e3d_build_tutorial_exercise8(dry_run=true)` 预演原生复制和组内引用映射。false 时保存参考副本和检查消息。
2. `e3d_repair_tutorial_exercise8(dry_run=true)` 预演固定修复配方。false 时只有整组通过原生检查才保存。
3. `e3d_read_tutorial_exercise8()` 只读回管线、端点、管件、目录、接口与检查结果。
4. `e3d_export_exercise8_native()` 从已保存模型调用原生 ISODRAFT，导出整组或 `names` 指定子集的 PDF 轴测图和 ASCII IDF TXT。

## 修复结果

初始参考模型报告26条诊断。修复后10条管线、27个分支、275个显式管件全部通过原生一致性检查。13个外部接口代理也通过检查。用 `.venv/Scripts/python.exe verify_tutorial.py` 可核对本机已保存的结果，包括接口回指、位置、通径和连接类型。

- 250-B-5、50-B-9、80-A-11 去除了练习图外的附加取压、排凝和备用三通，处理了附加对象上的 D900、D400、A200、A210 和 D300。
- 40-B-10 的两只异径短节采用教程标注的 40×25 NSB 目录件，修复 D610。原端口坐标保留。
- 接管及组外管线在本组内以独立接口几何表示，11只接管副本和2只组外管线代理。两条泵口排凝支管尾端采用开放边界。

本机报告位于 `report/练习8/<版本>/总览.md`。各管线目录包含工程图、构造条件、回读数据、原生检查与人工复核清单。组级操作记录包含修复前后数据、被移除的对象与原样例指纹。

## 原生TXT和PDF

2026-11-14通过真实 MCP 调用生成10份原生PDF，共12张A2横版图纸；100-C-12、50-B-9各2页，其余每管1页。10份配套 `native-transfer.txt` 为 E3D 原生 ASCII IDF。入口为 `exports/exercise8/native/current/index.html`，每管同时保留 `isodraft-messages.txt`，来源和 SHA-256 见 `manifest.json`。再次导出时旧结果归档到同一任务的 `history/`。

导航页由 MCP 生成，PDF/IDF 由 E3D 原生 `DETAIL` 输出；与 `report/` 中依据回读数据生成的 HTML/SVG 核对图分开使用。完整说明及原生提示见[原生出图与复核](NATIVE_ISODRAFT.md)。

## 人工复核

APS 参考副本仍有需要按教程核对的差异。250-B-5 保留样例的 C1101/N3，教程标注 N2。100-B-1 的泵腿沿用样例的两条独立连接管。工程应用需核对设备接管、开放排凝边界、尺寸和碰撞。用于应力计算前还需确认实际截面、材料、支吊架及工况。CAESAR II 的导入、输入检查和求解结论分别以独立 CAESAR MCP 的对应 job 记录为准，E3D 原生出图成功不替代这些验证。

本次 ISODRAFT 消息还含字体替代、材料短码超过8字符、多等级短码混用及250-B-5的螺栓需求/分配失败；部分图有 `MATL HOLD`。这些提示保留在原文件和导航中，须人工核对，不能以先前 `CHECK` 通过推断全部出图提示已消除。
