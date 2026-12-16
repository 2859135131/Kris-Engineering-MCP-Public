# 练习8的 E3D 原生 TXT/PDF 出图

`e3d_export_exercise8_native` 从本机 E3D 已保存的练习8模型启动原生 ISODRAFT，直接调用 `FILE PDF`、`TRANSFERFILE` 和 `DETAIL`。PDF 轴测图、材料表、尺寸和 ASCII IDF 记录由 E3D 生成；MCP 负责传递命令、检查文件完整性和组织目录，不重绘 PDF 或自行拼写 IDF。

## 调用与目录

整组导出传入空参数对象：

```json
{}
```

指定子集时使用已保存的练习8管线名，例如：

```json
{
  "names": ["/MCP-EX8-250-B-5", "/MCP-EX8-100-C-12"]
}
```

`output_dir` 可选，默认是本仓库的 `exports/exercise8/native`。仅接受本MCP的 `exports/` 内独立子目录，须为无空格的本地 ASCII 路径；拒绝 `exports/` 根目录、其他任务的 `current/history` 及其内部路径，也拒绝将 `exports/` 链接到本MCP之外。名称仅接受固定的10条练习8管线及其子集。更换名字、安装位置或工程项目需要先适配，不能把任意 PML 命令传入参数。

```text
exports/exercise8/native/
├─ current/
│  ├─ index.html                     MCP生成的中文导航页
│  ├─ manifest.json                  原生来源、会话日志及SHA-256
│  ├─ MCP-EX8-250-B-5/
│  │  ├─ MCP-EX8-250-B-5001.pdf        E3D保留的原生文件名
│  │  ├─ native-transfer.txt          E3D原生ASCII IDF
│  │  └─ isodraft-messages.txt        E3D原生出图消息
│  └─ 其余管线目录/
└─ history/                          重导出前归档的旧current
```

打开 `exports/exercise8/native/current/index.html` 可按管线查看 PDF、TXT 和原生消息。导航页属于 MCP 辅助产物；其链接的原生文件保持原始字节。当前目录固定，旧导出仅归档到该任务内部，不为每条管线另开顶层 job。

非空 `current` 必须有 `schema="e3d-native-isodraft/1"` 且 `native_export=true` 的本工具清单，否则拒绝归档或覆盖。归档时仅重定位MCP `manifest.json` 中位于旧 `current` 的路径，并保存 `archive_from`、归档时间和原清单SHA-256；原生PDF、IDF和消息字节及其指纹保持不变。历史导航使用相对链接，归档后仍指向历史产物。

## 原生执行与来源证据

本机使用 AVEVA Everything3D 2.10、APS `/ALL`、`/MCP-SANDBOX` 中的练习8副本。出图加载厂商的 `apsiso/std/BASIC.MET-PDF`，先调用原生 `!!setGlobalFormats()` 初始化格式，再覆盖输出路径及 `NOVIEW` 等输出设置。`MARK DETAIL`、`MARK REVISION`、`REPEATABILITY` 关闭，不请求 `SAVEWORK`。

每条管线一个受管 ISODRAFT 会话。成功判据包括会话完成标记、消息中的目标管号及 `Plotted`、PDF 文件头/结尾、ASCII IDF 中还原的管号；仅出现宏结束标记不足以判定出图成功。原生文件完整落盘后才清理本次受管会话。`manifest.json` 保留文件指纹和原生日志路径，清理记录见对应 `runs/` 会话中的 `native-session.json`。

进程自然退出和提前清理采用相同的文件/`Plotted` 判据；没有本管 `Plotted` 或缺少消息文件时，即使宏返回完成标记也记录为导出失败。超时恢复仅接受超时异常、受管会话日志完成标记及完整原生产物证据，不把普通模块错误转换成成功。

这些检查证明文件来源与出图完成，不证明模型符合教程全部尺寸或满足工程设计规范。出图没有执行 CAESAR II 应力计算。

## 本机实测结果（2026-11-14）

通过实际 MCP stdio 工具调用，10条管线全部生成原生 PDF 和 TXT，共 **10份PDF、12张A2横版图纸、10份ASCII IDF TXT**：

| 管线 | PDF页数 |
| --- | --- |
| 250-B-5 | 1 |
| 80-B-14 | 1 |
| 80-A-11 | 1 |
| 100-C-12 | 2 |
| 150-A-3 | 1 |
| 100-B-1 | 1 |
| 50-B-9 | 2 |
| 40-B-10 | 1 |
| 100-B-1A | 1 |
| 100-B-1B | 1 |

`pdfinfo` 和 `pypdf` 均确认页数及 A2 尺寸，各份文本含对应管号。PDF 的 Producer 为 `PDF-XChange 4.0.0201.0000 (Windows)`；原生来源依据是 E3D 的 `DETAIL` 会话、`Plotted` 消息、配套 IDF 及清单，不把 Producer 字段改写为 AVEVA。

12页全部渲染并查看缩略图，另放大检查100-C-12第2页、50-B-9第2页和250-B-5。轴测图、尺寸、连接续页标记与 BOM 可读，未见明显图框裁切。检查前后10份PDF、10份TXT、10份消息文件的 SHA-256 均与原生清单一致。只读检查记录和渲染图位于本机 `current/qa/`，不进入版本控制。

## 原生提示与人工复核

E3D 数据一致性 `CHECK` 通过与 ISODRAFT 出图消息是两类检查。本次出图仍保留以下提示：

| 提示 | 本次涉及范围 | 人工复核内容 |
| --- | --- | --- |
| `Arial Unicode MS` 无法打开，替换为 `Arial` | 全部10条管线 | 字符、材料描述及图注是否正确显示 |
| `(33:123)` 材料短码超过8字符 | 250-B-5、80-B-14、100-C-12、150-A-3、100-B-1、50-B-9、100-B-1A、100-B-1B | 规格引用与 BOM 项目码是否完整且无歧义 |
| `(33:235)` 材料表使用多个管道等级的短码 | 80-B-14、80-A-11、150-A-3、50-B-9 | 不同等级下相同短码是否对应正确材料 |
| `(61:392)` 无法计算螺栓需求 | 250-B-5 的 `/E19` PCOMPONENT | 组件、法兰配对与螺栓目录定义 |
| `(33:479)` 无法分配螺栓 | 250-B-5 的 `/E17` FLANGE | 螺栓数量、长度、规格与材料表缺项 |
| 图中 `MATL HOLD` | 部分原生图纸 | 对应材料及规格待确认项 |

导航页会摘取常见消息并链接完整原文。尺寸、外部接管、开放排凝、设备边界和教程差异仍按[练习8人工复核](TUTORIAL_EXERCISE8.md#人工复核)检查；支吊架、材料性能及计算工况以工程资料为准。保留提示原文，不通过删除警告或隐藏图形代替修复。

## 与 CAESAR 交换文件的区别

本工具的 `native-transfer.txt` 是 **E3D ISODRAFT ASCII IDF**，不是 CAESAR CII，也不是12列 Data Matrix。不能仅改扩展名送入 CII 导入器，也不能把 PDF 中的材料表当作完整应力输入卡片。

需要传递全部管件、端口、连接和温压来源时，使用 [`e3d_export_caesar_bundle`](STRESS_BUNDLE.md)，交由独立 CAESAR MCP 完成映射、补充条件和目标软件校核。仅需要旧工具支持范围内的 Data Matrix 几何交换时，使用 [`e3d_export_caesar_txt`](CAESAR_EXPORT.md)。三条路径保留各自格式声明，不混用。

原生命令依据：[FILE PDF](https://help.aveva.com/AVEVA_Everything3D/2.1/ISORM/ISORM3.03.054.html)、[DETAIL](https://help.aveva.com/AVEVA_Everything3D/2.1/ISORM/ISORM3.03.041.html)、[ASCII IDF transfer](https://help.aveva.com/AVEVA_Everything3D/2.1/ISOUG/ISOUG13.13.1.html)。
