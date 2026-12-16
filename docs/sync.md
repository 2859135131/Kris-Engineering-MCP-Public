# 源码更新 · Updating bundled sources

七套服务的源码都在本仓库，安装器不从其他仓库下载服务。`catalog.toml` 的 `revision` 是各服务目录的完整 Git 树 SHA，不是提交号。可据此复核目录内容，无需追溯不公开的开发历史。选择性移植的代码还需在服务说明中记录上游提交和范围，并保留许可及署名。

1. 只移植审核过的变更，遵循[敏感信息清理准则](../AGENTS.md)。禁止整树覆盖、合并旧开发历史、上传个人模板、真实工程或本地配置。
2. 在相应服务目录运行测试和 MCP 握手，更新中英文首页、服务目录和安装说明。只暂存审查通过的文件。
3. 在仓库根目录按以下示例查看暂存目录的 SHA，其他服务请替换目录名。

```powershell
$tree = git write-tree
git rev-parse "$($tree):MCP/SOLIDWORKS-MCP"
```

4. 将返回值写入对应条目的 `revision`，再暂存 `catalog.toml`。检查 `git diff --cached`，重新扫描敏感信息并运行 `python install.py`。若源码有变动，应重新计算。

## English

The installer uses the bundled files only. Each revision is the full Git tree SHA of that service directory. Review and stage source changes, test the service, then use the example above to calculate the staged directory hash. Update the matching catalog entry, review the final diff and scan for sensitive material before submitting. Never merge unrelated development history or copy credentials, private templates or real project data.
