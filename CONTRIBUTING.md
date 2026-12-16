# 贡献指南 · Contributing

[中文首页](README.md) · [English](#english)

## 贡献署名与代推

GitHub 按提交中的作者邮箱关联账号。拥有写权限或负责推送，不会自动获得这次代码的作者署名。例如甲开发、乙代推，作者应保留甲，推送者是乙；若乙直接推送甲已有的提交，提交者也不会因此改变。

1. 提交前用 `git var GIT_AUTHOR_IDENT` 和 `git var GIT_COMMITTER_IDENT` 在本机检查身份。配置有误时，只在当前仓库用 `git config --local user.name` 和 `git config --local user.email` 设置自己的信息。可从 [GitHub 邮箱设置](https://github.com/settings/emails) 复制本人的 noreply 地址，不要照抄别人的配置。
2. 推送前核对实际提交。以已有的 `origin/main` 为例，执行 `git fetch origin main` 后，在本机查看 `git log --format=fuller origin/main..HEAD`。确认每条提交的作者及[共同作者](https://docs.github.com/en/pull-requests/how-tos/commit-changes/creating-a-commit-with-multiple-authors)。不要把包含邮箱的原始输出贴进 PR。
3. 使用 AI 时，要求它按 [仓库规则](AGENTS.md) 在上传前列出署名和预计推送账号。不确定时先确认；已推送的错误请联系维护者，不要自行强推。

## 推荐一个 MCP

提交建议时不用上传代码。可以通过[收录建议](https://github.com/2859135131/XJTU-Engineering-MCP-Public/issues/new?template=server.md)提供源码、用途、许可证、适用版本、写入风险和一条可复现的验证步骤。无需加入协作者名单。请通过 Fork 和 Pull Request 提交代码，由维护者审核。

## 每种软件一个独立目录

新增软件时，在 `MCP/` 下为它新建一个一级目录，沿用 `MCP/<软件名>-MCP/` 的命名方式。例如 `MCP/SOLIDWORKS-MCP/` 与 `MCP/Abaqus-MCP/` 并列。更新已有软件时沿用原目录。

每种软件的源码、依赖、测试、示例和说明都放在自己的目录中。不同软件不得共用目录、相互嵌套或仅用大小写区分。安装器读取 `catalog.toml` 时会忽略大小写检查重复路径。

## 提交目录变更

**提交前请执行[敏感信息清理准则](AGENTS.md)。** 仅处理总仓库副本。扫描暂存快照，人工检查示例、附件和元数据；发现疑点先暂停，按[安全反馈](SECURITY.md)私下联系维护者。PR 中只说明检查范围、结果和未验证项，不贴敏感原文。

1. 先确认可以将源码及相关材料复制到总仓库，并保留许可和署名。将已审核的源码、示例、文档与测试放在 `MCP/<项目名称>/` 下，不能只交链接或子模块。不包含 `.git`、虚拟环境、个人配置、机密数据和商业软件。已有服务的更新参考[同步指南](docs/sync.md)。
2. 在 [catalog.toml](catalog.toml) 增加唯一 ID（小写字母开头，允许数字和连字符）。填写实际相对路径 `path` 和本公开仓库的 `owner/repository`。按[同步指南](docs/sync.md)填写该目录的 40 位 Git 树 SHA，不使用浮动分支。
3. 当前安装器面向能通过 `uv sync` 安装的 Python 3.13 stdio 服务。若使用 `python -m package.server`，填写 `module`；否则使用仓库根目录的 `server.py`。环境变量写在对应的 `[ID.env]` 下，使用字符串占位符。其他运行时请先提 Issue 讨论。
4. 同步更新[源码目录](MCP/README.md)、[中文首页](README.md)、[英文首页](README.en.md)和[配置表](docs/setup.md)。不要提交本机生成的配置。
5. 在隔离环境检查安装，确认两个模板可以解析，并通过 MCP 客户端初始化、列出工具。不要用生产工程做测试。提交 Pull Request，说明实际验证范围及未验证事项，等待维护者审核。

**格式示例**（不是真实可安装项目）：

```toml
[example-cae]
name = "Example CAE"
path = "MCP/Example-CAE-MCP"
category = "后处理 / Postprocessing"
repo = "example-owner/example-cae"
revision = "<replace-with-full-tree-sha>"
module = "example_cae.server"

[example-cae.env]
EXAMPLE_OUTPUT_ROOT = "<separate-output-directory>"
```

## English

**Check attribution before pushing.** Write access and pushing do not confer authorship. Preserve the actual authors and confirmed co-authors when submitting on their behalf. Use a GitHub-linked email, preferably your own GitHub noreply address. Check the effective Git identities and the outgoing commits locally. AI assistants must show the user a privacy-safe attribution summary before upload and pause on unresolved mismatches. See [repository rules](AGENTS.md).

**Follow the [repository privacy rules](AGENTS.md) before every submission.** Sanitize the hub copy only, leaving private originals untouched. Scan the staged snapshot for secrets and manually check examples, attachments and metadata for personal paths, internal identifiers, project data and private templates. Stop if unsure and [report privately](SECURITY.md). Describe coverage, results and gaps in the PR without disclosing sensitive values.

**Use a separate directory for each application.** Create a new direct child of `MCP/` for each new application, following the `MCP/<software>-MCP/` naming convention. Reuse its existing folder for updates. Keep the source, dependencies, tests, examples and documentation together. Applications must not share or nest folders. The installer checks catalog paths for duplicates without regard to case. Update the [source index](MCP/README.md) along with the catalog.

Suggest a server through an [issue](https://github.com/2859135131/XJTU-Engineering-MCP-Public/issues/new?template=server.md), or submit a pull request. Fork the project to propose changes. A maintainer reviews each pull request. Include a reviewed copy of source, tests, documentation and required notices under `MCP/<project>/`. Do not include nested Git repositories, submodules or virtual environments. See [upstream sync](docs/sync.md). Include license information, platform requirements, operations that write data and a safe verification procedure.

Add a unique lowercase ID, bilingual category, relative source path, GitHub repository and the full Git tree SHA of the bundled directory to [catalog.toml](catalog.toml). The installer currently expects Python 3.13, uv and stdio. Set `module` for a Python module, or omit it for a root-level `server.py`. Use placeholders for environment settings. Discuss new runtimes before implementation.

Update both home pages and the setup guide. Verify isolated installation, parse the JSON and TOML templates, and list tools without touching a production project. Never submit client settings, licensed binaries, credentials or real project files. Document what was and was not tested.
