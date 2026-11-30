# Cairn

用同一个 Issue ID 在本地 Agent 会话之间交接研究。需要 Python 3.10+ 和支持硬链接的记录目录，例如 NTFS。每次 `record` 在 `research/<Issue ID>/` 追加一个 Markdown 文件，并返回 `ISSUE@版本` 和文件路径。`research/` 是本机数据，当前仓库将其忽略。项目目录默认是脚本所在目录，可用 `python -I research.py --root <项目目录> ...` 指定。exFAT 上的写入失败时会提示切换目录。

## 三个命令

```powershell
python -I research.py record R-01 --create --title '确认导入记录的排序规则' --status active --next '对照两份导出样本'
python -I research.py brief R-01
python -I research.py find '导出样本' --issue R-01
```

- `brief` 显示当前目标、判断及出处、下一步、反例和失败尝试。不同构建的结论显示在「其他目标的记录」。`find` 在全项目或指定 Issue 匹配记录内容、Markdown Notes、引用和有效标签，`--target` 可用版本子串过滤。
- 普通 Notes 用 `--text '直接写正文'` 或 `--note <UTF-8 文件>`。`--note` 读取文件，把当时的正文写入记录。两个参数互斥。`--judgment`、`--counterexample`、`--mapping` 需要 `--target`（具体样本或构建）和 `--evidence`（出处，可重复）。证据文件留在原处，映射只写本次使用的起点、终点、对应关系和验证边界。
- 第一次填写 `--target` 会设置当前目标。以后用 `--target <构建> --focus` 显式切换。补旧版结论时只给其 `--target`，旧版判断留在原范围。用 `--attempt` 记已经试过的路径，同次可传多次，每次都保留。用 `--next` 交代接手动作。耗时检查可加 `--decision`，写清哪种结果会改变哪项决定。

## 接手、写回与反馈

```powershell
python -I research.py brief
python -I research.py record R-01 --expect R-01@1 --text '首批样本都可读' --next '比较第二批样本' --ref R-01@1
python -I research.py record --feedback-for R-01 --title '反馈标题' --text '复现步骤、实际行为、期望行为'
python -I research.py brief --feedback
```

- `brief` 的队列默认显示 `open` 和 `active`。用 `--status paused` 或 `--status all` 查看其他状态。`record --status paused/closed` 带暂停原因、恢复条件或结论。详情保留相关历史，关闭后当前 Brief 不再显示待执行下一步。
- 整个 Issue 的裁决用 `--issue-judgment`，可与 `--status closed` 或 `--status paused` 一起提交。Brief 在按构建划分的判断之前显示它。已有记录把状态原因写在其他目标的 `--judgment` 时，Brief 也会在顶部标明该状态原因和适用目标。
- 新建用 `--create --title`，省略 Issue ID 会分配下一个 `R-*` 编号。指定 ID 已存在时拒绝。已有 Issue 用 `record <ID> --expect <版本>` 追加。改名用 `record <ID> --rename '新标题' --expect <版本>` 单独提交。旧脚本的新建调用需补 `--create`，已有记录可直接读取。
- `--expect` 用 Brief 顶部的版本。期间有新记录时写回报错，重读当前判断再决定如何追加。反馈自动分配 `F-*` ID，关联回原 Issue，用同一套状态跟踪处置。

## 搜索和固定证据

在 `research/sources.json` 登记只读来源。下面的配置允许搜索项目内 `notes/` 中的 Markdown，也允许在 `--evidence` 中指向该目录内的其他文件。`root` 可以是绝对路径或相对项目根目录。

```json
{
  "lab": {
    "root": ".",
    "paths": ["notes"]
  }
}
```

```powershell
python -I research.py find '排序规则' --source lab --pin --limit 5
python -I research.py pin notes/exports.md 12-14 --source lab
python -I research.py brief R-01 --check-evidence
```

- `find --source --pin` 固定命中行，直接 `pin <文件> <行号或区间> --source <来源>` 固定指定行。将返回的完整 `@lab/notes/exports.md#L12-L14 (excerpt-sha256=...)` 用引号括起来传给 `record --evidence`。写入时核对片段摘要，并把原文复制到 Issue 记录中。行不存在、超出来源范围或 pin 后片段变化时拒绝写入。
- `brief --check-evidence` 校验当前 Brief 展示的证据。`verified` 表示存档片段与当前原文仍一致。`verified_excerpt` 表示存档片段的摘要有效，另有 `source_anchor_changed` 或 `source_unavailable` 标明当前原文锚点的状态。片段缺失或损坏时返回非零。结论仍应按证据内容复核。
- 已有 `sha256=...` 定位器继续严格校验整文件，适合固定的样本。旧自由文本定位器显示 `legacy_unchecked`。历史记录可直接读取，切换到片段需要重新选取原文，并追加一条新记录。

## 交接快照与标签

```powershell
python -I research.py record R-01 --snapshot before-scan
python -I research.py brief R-01 --since before-scan
python -I research.py brief R-01 --at before-scan
python -I research.py record R-01 --tag needs-recheck --on R-01@2 --chain
python -I research.py record R-01 --tag needs-recheck --on R-01@1
python -I research.py record R-01 --undo '<整链打标返回的操作 ID>' --reason '撤回此次批量选择'
```

`--snapshot` 保存当时的记录引用和 SHA-256，散列按 LF 计算。`brief` 默认比较最新快照，汇总此后登记的目标、判断、反例、对象映射和下一步。`--at` 读快照当时的视图。快照引用与原记录不符时命令报错，外部证据仍由原定位器和摘要定位。

`--tag` 默认给 Issue 打标，`--on` 可指定单条记录。`--chain` 从指定版本沿已记录的 `--ref` 展开同一 Issue 的上游引用，并保存当次命中清单。打标回执明示 `操作 ID`，值就是该次打标记录的 `ISSUE@版本`。把它传给 `--undo`。重复撤回返回同一条撤回记录，另一笔操作产生的同名标签继续有效。

## 本地 MCP

`research_mcp.py` 由客户端通过 `stdio` 启动，并调用 `research.py` 执行命令。`--root` 固定 server 使用的项目目录。安装依赖时使用和客户端启动命令相同的 Python 环境。原 CLI 无需安装 MCP 依赖。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-mcp.txt
```

macOS 或 Linux 的虚拟环境解释器路径为 `.venv/bin/python`。

在使用 Cairn 的受信任 Codex 项目下创建 `.codex/config.toml`，将下面的路径改为本机绝对路径。`--root` 指向项目数据目录，和解释器及脚本路径分别填写。[Codex MCP 配置](https://developers.openai.com/codex/mcp)

```toml
[mcp_servers.cairn]
command = 'D:\Cairn\.venv\Scripts\python.exe'
args = ['-I', 'D:\Cairn\research_mcp.py', '--root', 'D:\Cairn']
```

| 工具 | 入参示例 | 行为 |
| --- | --- | --- |
| `cairn_brief` | `{"issue":"R-01","check_evidence":true}` | 读 Issue 或快照，省略 `issue` 读工作队列。 |
| `cairn_find` | `{"query":"排序规则","source":"lab","pin":true}` | 搜本地记录或已登记的只读来源。 |
| `cairn_pin` | `{"source":"lab","path":"notes/exports.md","lines":"12-14"}` | 按文件与行号生成片段定位器。 |
| `cairn_record` | `{"issue":"R-01","expect":"R-01@2","next":"比较第二批样本"}` | 追加记录，也能创建快照、打标、撤回和反馈。新建用 `create: true` 和 `title`，改名用 `rename` 和 `expect`，整单判断用 `issue_judgment`。`attempt`、`evidence`、`ref` 接受数组，`note` 只接受项目内相对路径。 |

MCP 成功和执行错误都返回 `structuredContent` 中的 `exit_code`、`stdout`、`stderr`，并显示原 CLI 文本。版本冲突、证据校验失败等以 `isError: true` 返回。启动或超时错误的 `exit_code` 为 `null`。写回超时后先读 Brief 确认记录状态，再决定是否重试。

### 同一会话管理多个本地仓库

需要统一队列时，启动参数用 `--projects-config <projects.json 的绝对路径>`。配置文件把项目 ID 映射到目录。相对路径从配置文件所在目录解析，目录须存在且不能重复登记。每个目录仍使用自己的 `research/` 和 `research/sources.json`。

```json
{
  "alpha": "../repo-a",
  "beta": "../repo-b"
}
```

- `cairn_brief({})` 按项目分组列队列，`limit` 对每个项目生效。读指定 Issue 和调用 `cairn_find`、`cairn_pin` 时提供 `project`。
- `cairn_record` 总是要求 `project`。写回已有记录还要传该项目的 `expect`，例如 `{"project":"alpha","issue":"R-01","expect":"alpha/R-01@2","next":"复核摘要"}`。别的仓库即使也有 `R-01@2`，仍会拒绝这次写入。`structuredContent.project` 标出所用项目，总队列时为 `null`。

## 回归测试

```powershell
python -I -m unittest discover -s tests -v
```

使用安装了 `requirements-mcp.txt` 的解释器运行同一命令，就会同时执行真实 `stdio` 协议测试。
