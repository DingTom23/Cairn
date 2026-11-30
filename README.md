# Cairn

用同一个 Issue ID 在本地 Agent 会话之间交接研究。需要 Python 3.10+ 和支持硬链接的记录目录，例如 NTFS。每次 `record` 在 `research/<Issue ID>/` 追加一个 Markdown 文件，并返回 `ISSUE@版本` 和文件路径。`research/` 是本机数据，当前仓库将其忽略。项目目录默认是脚本所在目录，可用 `python -I research.py --root <项目目录> ...` 指定。exFAT 上的写入失败时会提示切换目录。

## 包结构

核心逻辑位于 `cairn/` 包内，根目录脚本为兼容 `python -I` 的薄入口：

- `cairn/errors.py`：领域与来源异常（`CairnError`、`JournalError`、`SourceError`）
- `cairn/models.py`：常量、数据模型 `Entry`、有效状态推导（`effective_relations`、`latest_verification`、`effective_value`）
- `cairn/sources.py`：只读外部来源校验、行片段 pin 与摘要核验
- `cairn/store.py`：原子落盘、`--prefix` 并发安全自动取号、标题查重与反向关系查询
- `cairn/records.py`：`record` 参数校验、强制 `--expect` 检查、关系/验收/价值记录写入
- `cairn/views.py`：`brief`、`queue`、`list`、`find` 视图渲染
- `cairn/cli.py`：命令行子命令解析与调度
- `cairn/mcp_server.py`：本地 stdio MCP server

## 核心命令

```powershell
python -I research.py list
python -I research.py record --create --prefix UPX0 --title '确认导入记录的排序规则' --status active --expected-value high --next '对照两份导出样本'
python -I research.py brief UPX0-01
python -I research.py find '导出样本' --issue UPX0-01
```

- `list` 全量枚举已有工单（ID、状态、标题、关系/验收/价值徽章及最新版本），默认不截断。可用 `--status`、`--prefix`、`--feedback`、`--limit` 过滤。开单前应先看全量，防止撞车或重复立项。
- `brief` 显示当前目标、关系、价值评估、独立验收、判断及出处、下一步、反例和失败尝试。不同构建的结论显示在「其他目标的记录」。`find` 在全项目或指定 Issue 匹配记录内容、Markdown Notes、引用、有效标签以及关系/验收/价值字段，`--target` 可用版本子串过滤。
- 普通 Notes 用 `--text '直接写正文'` 或 `--note <UTF-8 文件路径>`。`--note` 仅接受文件路径（误传正文会报错并提示改用 `--text`）；两个参数互斥。`--judgment`、`--counterexample`、`--mapping` 需要 `--target`（具体样本或构建）和 `--evidence`（出处，可重复）。证据文件留在原处，映射只写本次使用的起点、终点、对应关系和验证边界。
- 第一次填写 `--target` 会设置当前目标。以后用 `--target <构建> --focus` 显式切换。补旧版结论时只给其 `--target`，旧版判断留在原范围。用 `--attempt` 记已经试过的路径，同次可传多次，每次都保留。用 `--next` 交代接手动作。耗时检查建议加 `--decision`，写清哪种结果会改变哪项决定。

## 接手、写回、关系与验收

```powershell
python -I research.py brief
python -I research.py record R-01 --expect R-01@1 --text '首批样本都可读' --next '比较第二批样本' --ref R-01@1
python -I research.py record --feedback-for R-01 --title '反馈标题' --text '复现步骤、实际行为、期望行为'
python -I research.py brief --feedback
```

- `brief` 队列默认显示 `open` 和 `active`（按 `active` 优先、同状态内按 `--expected-value` 从高到低排序）。用 `--status paused` 或 `--status all` 查看其他状态。`record --status paused/closed` 须带暂停原因、恢复条件或结论/关系。
- **所有对已有 Issue 的写回**（追加记录、改名、快照、打标、撤回）都**必须**传 `--expect <当前版本>`，拒绝无 `--expect` 的静默追加。遇到版本冲突先重读 Brief。
- 新建用 `--create --title`，省略 Issue ID 会自动分配 `R-*`（或通过 `--prefix UPX0` 分配 `UPX0-*`）编号，并在并发碰撞时自动顺延重试。新建时会检查与现有全状态 Issue 的标题相似度，命中疑似重复时拒绝创建；确认非重复可用 `--force` 放行。
- 改名用 `record <ID> --rename '新标题' --expect <当前版本>` 单独提交；普通追加拒绝 `--title`。
- **一等跨 Issue 关系**：`--duplicate-of`（别名 `--duplicate`）、`--superseded-by`、`--blocked-by`、`--unblock`。`brief` 展示正向与反向关系，`list`/`brief` 队列显示 `[dup→X]`、`[sup→X]`、`[blocked:X]` 徽章。
- **清除误标关系**：`--clear-relation duplicate_of|superseded_by|blocked_by`（可重复，`blocked_by` 清空全部阻塞）。重复/取代指向若会形成环（A→B→A）则拒绝写入，并提示先清除对方的旧关系。仍挂着重复或取代关系的 Issue 不能切回 `open`/`active`，需要在同一次提交里清除：

  ```powershell
  python -I research.py record R-02 --expect R-02@2 --status open --clear-relation duplicate_of --text '关系方向反了，本单才是正主'
  ```
- **独立验收记录**：`--verify confirmed|partial|rejected` 配合 `--checked`（或 `--evidence`）与 `--unchecked`。`partial` 必填 `--unchecked` 说明未验残余；`rejected` 须用 `--unchecked`、`--counterexample` 或正文说明驳回理由。
- **轻量化价值评估**：区分假设重要性（`--hypothesis-value high|medium|low`）、预估重要性（`--expected-value high|medium|low`）、结论重要性（`--finding-value high|medium|low|negative-gold`）与信息增益（`--info-gain`）。结案或后续复用时可单独追加价值评估以动态修订结论价值。

## 搜索和固定证据

在 `research/sources.json` 登记只读来源。`paths` 的每一项可以是文件、目录或 glob（`*`、`?`、`[...]`、跨目录的 `**`）；可选的 `exclude` 用同样的写法排除子集。下面的配置允许搜索 `notes/` 下任意层级的 Markdown（新笔记无需逐个登记），但不包括 `notes/archive/`。`root` 可以是绝对路径或相对项目根目录；所有路径都限制在 `root` 内，含 `..` 或绝对路径的条目会被拒绝。

```json
{
  "lab": {
    "root": ".",
    "paths": ["notes/**/*.md"],
    "exclude": ["notes/archive/**"]
  }
}
```

含 `*`、`?` 或 `[` 的条目按 glob 处理；Windows 上匹配不区分大小写。

```powershell
python -I research.py find '排序规则' --source lab --pin --limit 5
python -I research.py pin notes/exports.md 12-14 --source lab
python -I research.py brief R-01 --check-evidence
```

- `find --source --pin` 固定命中行，直接 `pin <文件> <行号或区间> --source <来源>` 固定指定行。将返回的完整 `@lab/notes/exports.md#L12-L14 (excerpt-sha256=...)` 用引号括起来传给 `record --evidence`。写入时核对片段摘要，并把原文复制到 Issue 记录中。行不存在、超出来源范围或 pin 后片段变化时拒绝写入。
- `brief --check-evidence` 校验当前 Brief 展示的证据。`verified` 表示存档片段与当前原文仍一致。`verified_excerpt` 表示存档片段的摘要有效，另有 `source_anchor_changed` 或 `source_unavailable` 标明当前原文锚点的状态。末尾的「证据核验」一节汇总通过、未通过（按标记计数）和无法核验（旧格式自由文本定位器 `legacy_unchecked`）的条数。证据有问题不会让命令失败，Brief 照常退出 0；需要机器判定时加 `--strict`，有未通过项时以非零退出（`legacy_unchecked` 不算未通过）。结论仍应按证据内容复核。

## 交接快照与标签

```powershell
python -I research.py record R-01 --expect R-01@2 --snapshot before-scan
python -I research.py record R-01 --expect R-01@3 --snapshot
python -I research.py brief R-01 --since before-scan
python -I research.py brief R-01 --at before-scan
python -I research.py record R-01 --expect R-01@3 --tag needs-recheck --on R-01@2 --chain
python -I research.py record R-01 --expect R-01@4 --tag needs-recheck --on R-01@1
python -I research.py record R-01 --expect R-01@5 --undo '<整链打标返回的操作 ID>' --reason '撤回此次批量选择'
```

`--snapshot` 保存当时的记录引用和 SHA-256，散列按 LF 计算。省略名称时自动命名为 `auto-<日期>-v<版本>` 并打印出来（MCP 传 `snapshot=true`）。`brief` 默认比较最新快照，汇总此后登记的目标、判断、反例、对象映射、关系、验收、价值与下一步变化。`--at` 读快照当时的视图。

为了让快照真正被用上：自上次快照（或建单）起累计 5 条以上记录时，`brief` 顶部会提示保存；没有快照时末尾给出带当前版本的保存命令；`record --status paused/closed` 写入后也会提示随手保存快照。

`brief` 保持一页纸：当前判断和下一步只显示最新 1 条，反例、弯路各 3 条，对象映射 2 条，其他目标 3 条；被折叠的条数会写明，并提示用 `find <关键词> --issue <ID>` 或 `--at <快照>` 翻历史。状态说明超过 20 行时截断，并给出记录文件路径。

## 本地 MCP

`research_mcp.py` 由客户端通过 `stdio` 启动，并调用 `research.py` 执行命令。`--root` 固定 server 使用的项目目录。安装依赖时使用和客户端启动命令相同的 Python 环境。原 CLI 无需安装 MCP 依赖。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-mcp.txt
```

macOS 或 Linux 的虚拟环境解释器路径为 `.venv/bin/python`。

| 工具 | 入参示例 | 行为 |
| --- | --- | --- |
| `cairn_list` | `{"status":"all"}` | 全量枚举已有 Issue（ID、状态、标题与徽章），默认不截断。 |
| `cairn_brief` | `{"issue":"R-01","check_evidence":true}` | 读 Issue 或快照，省略 `issue` 读按价值排序的工作队列。`check_evidence` 只标注不报错，加 `strict` 才在证据未通过时返回错误。 |
| `cairn_find` | `{"query":"排序规则","source":"lab","pin":true}` | 搜本地记录或已登记的只读来源。 |
| `cairn_pin` | `{"source":"lab","path":"notes/exports.md","lines":"12-14"}` | 按文件与行号生成片段定位器。 |
| `cairn_record` | `{"issue":"R-01","expect":"R-01@2","next":"比较第二批样本"}` | 创建或追加记录、快照、打标、撤回和反馈。支持 `prefix`/`force`、`duplicate_of`/`superseded_by`/`blocked_by`/`unblock`/`clear_relation`、`verify`/`checked`/`unchecked` 以及价值字段。`snapshot=true` 自动命名快照。 |

### 同一会话管理多个本地仓库

使用 `--projects-config <projects.json 的绝对路径>` 启用多项目模式。`cairn_list({})` 与 `cairn_brief({})` 按项目分组输出；读单条 Issue、`cairn_find`、`cairn_pin` 和 `cairn_record` 均需指定 `project`。修改已有 Issue 时 `expect` 须使用 `project/ISSUE@版本`。

## 回归测试

```powershell
python -I -m unittest discover -s tests -v
```

使用安装了 `requirements-mcp.txt` 的解释器运行同一命令，就会同时执行真实 `stdio` 协议测试。
