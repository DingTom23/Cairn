# Cairn

用同一个 Issue ID 在本地 Agent 会话之间交接研究。需要 Python 3.10+ 和支持硬链接的记录目录，例如 NTFS。每次 `record` 在 `research/<Issue ID>/` 追加一个 Markdown 文件，并返回 `ISSUE@版本` 和文件路径。`research/` 是本机数据，当前仓库将其忽略。`cairn` 默认使用当前工作目录，可用 `cairn --root <项目目录> ...` 指定。exFAT 上的写入失败时会提示切换目录。

## 安装

在仓库目录下，用项目的 Python 环境安装。

```powershell
python -m pip install .
cairn list
```

直接从源码运行可用 `python -m cairn list`。兼容入口 `python -I research.py list` 仍以脚本所在的项目为默认根目录。

## 包结构

核心逻辑位于 `cairn/` 包内。

- `cairn/errors.py`：领域与来源异常（`CairnError`、`JournalError`、`SourceError`）
- `cairn/models.py`：常量、数据模型 `Entry`、有效状态推导（`effective_relations`、`latest_verification`、`effective_value`）
- `cairn/sources.py`：只读外部来源校验、行片段 pin 与摘要核验
- `cairn/store.py`：原子落盘、`--prefix` 并发安全自动取号、标题查重与反向关系查询
- `cairn/records.py`：`record` 参数校验、强制 `--expect` 检查、关系/验收/价值记录写入
- `cairn/views.py`：`brief`、`queue`、`list`、`find` 视图渲染
- `cairn/cli.py`：命令行子命令解析与调度
- `cairn/mcp_server.py`：本地 stdio MCP server
- `cairn/worker.py`：MCP 按项目复用的 CLI 子进程

项目列表、队列、全局搜索和其他工单的 Brief 遇到无法读取的工单时，保留可读结果，在 stderr 标明跳过的 ID 和原因。WebUI 会在页面上提示。此时查询结果不完整，即使下游列表为空，也不能据此断定没有依赖。直接读取损坏的工单仍会报错，普通新建也会在无法完成标题查重时停止。

普通新建会在同一个项目锁内查重并写入，即使多个进程使用不同前缀，同时提交同一标题也只会成功一次。显式 `--force` 仍可跳过查重。改名和单独的 `--feedback-for` 沿用原有规则。

## 核心命令

```powershell
cairn list
cairn record --create --prefix UPX0 --title '确认导入记录的排序规则' --status active --expected-value high --next '对照两份导出样本'
cairn brief UPX0-01
cairn find '导出样本' --issue UPX0-01
```

- `list` 全量枚举已有工单（ID、状态、标题、关系/验收/价值徽章及最新版本），默认不截断。可用 `--status`、`--prefix`、`--feedback`、`--limit` 过滤。开单前应先看全量，防止撞车或重复立项。
- `brief` 显示当前目标、关系、价值评估、独立验收、判断及出处、下一步、反例和失败尝试。不同构建的结论显示在「其他目标的记录」。`find` 在全项目或指定 Issue 匹配记录内容、Markdown Notes、引用、有效标签以及关系/验收/价值字段，`--target` 可用版本子串过滤。
- 普通 Notes 用 `--text '直接写正文'` 或 `--note <UTF-8 文件路径>`。`--note` 仅接受文件路径（误传正文会报错并提示改用 `--text`）；两个参数互斥。`--judgment`、`--counterexample`、`--mapping` 需要 `--target`（具体样本或构建）和 `--evidence`（出处，可重复）。证据文件留在原处，映射只写本次使用的起点、终点、对应关系和验证边界。
- 第一次填写 `--target` 会设置当前目标。以后用 `--target <构建> --focus` 显式切换。补旧版结论时只给其 `--target`，旧版判断留在原范围。用 `--attempt` 记已经试过的路径，同次可传多次，每次都保留。用 `--next` 交代接手动作。耗时检查建议加 `--decision`，写清哪种结果会改变哪项决定。

## 接手、写回、关系与验收

```powershell
cairn brief
cairn record R-01 --expect R-01@1 --text '首批样本都可读' --next '比较第二批样本' --ref R-01@1
cairn record --feedback-for R-01 --title '反馈标题' --text '复现步骤、实际行为、期望行为'
cairn brief --feedback
```

- `brief` 队列默认显示 `open` 和 `active`（按 `active` 优先、同状态内按 `--expected-value` 从高到低排序）。用 `--status paused` 或 `--status all` 查看其他状态。`record --status paused/closed` 须带暂停原因、恢复条件或结论/关系。
- **所有对已有 Issue 的写回**（追加记录、改名、快照、打标、撤回）都**必须**传 `--expect <当前版本>`。CLI 和 MCP 都可以从 `expect` 推断省略的工单 ID，例如 `cairn record --snapshot --expect R-01@1`。遇到版本冲突先重读 Brief。
- 新建用 `--create --title`，省略 Issue ID 会自动分配 `R-*`（或通过 `--prefix UPX0` 分配 `UPX0-*`）编号，并在并发碰撞时自动顺延重试。新建时会检查与现有全状态 Issue 的标题相似度，命中疑似重复时拒绝创建；确认非重复可用 `--force` 放行。`--prefix F` 和显式指定 `F-*` 都会创建反馈单，须用 `--text` 或 `--note` 写明反馈内容。
- 改名用 `record <ID> --rename '新标题' --expect <当前版本>` 单独提交；普通追加拒绝 `--title`。
- **一等跨 Issue 关系**：`--duplicate-of`（别名 `--duplicate`）、`--superseded-by`、`--blocked-by`、`--unblock`。`brief` 展示正向与反向关系，`list`/`brief` 队列显示 `[dup→X]`、`[sup→X]`、`[blocked:X]` 徽章。
- **清除误标关系**：`--clear-relation duplicate_of|superseded_by|blocked_by`（可重复，`blocked_by` 清空全部阻塞）。重复和取代关系一起检查，混用两种关系形成的环也会被拒绝。并发设置这两种关系时，若项目锁被占用，请稍后重读 Brief 再试。设置关系时会检查提交后的状态，默认 `open` 或当前 `active` 的工单可同时提交 `--status closed`。重开为 `open` 或 `active` 时须在同一次提交里清除仍生效的重复或取代关系。

  ```powershell
  cairn record R-02 --expect R-02@2 --status open --clear-relation duplicate_of --text '关系方向反了，本单才是正主'
  ```
- **独立验收记录**：`--verify confirmed|partial|rejected` 配合 `--checked`（或 `--evidence`）与 `--unchecked`。`partial` 必填 `--unchecked` 说明未验残余；`rejected` 须用 `--unchecked`、`--counterexample` 或正文说明驳回理由。
- `--verify` 把审阅范围存为 `verification.reviewed_ref`。用 `--reviewed-ref R-01@2` 明确指定；当前只有一条判断时可自动绑定。没有判断时绑定最新普通记录，同次写判断与验收时绑定该次记录。历史验收缺少该字段时显示「审阅版本未登记」。
- 将 `closed` 改回 `open` 或 `active` 时，可用 `--recheck-of R-01@2` 指向要复查的记录，并用 `--text`、`--next` 等写明原因或下一项检查。Brief 显示重开交接及下游查询命令，重开前的验收移入历史区。被新判断替代的验收也显示「待复核」。MCP 使用 `reviewed_ref` 和 `recheck_of`。
- **轻量化价值评估**：区分假设重要性（`--hypothesis-value high|medium|low`）、预估重要性（`--expected-value high|medium|low`）、结论重要性（`--finding-value high|medium|low|negative-gold`）与信息增益（`--info-gain`）。结案或后续复用时可单独追加价值评估以动态修订结论价值。

## 派单前检查资产

在项目的 `research/assets.json` 登记可复用的入口。新增版本时保留旧条目，使用新的 `ASSET-ID@版本`。示例配置如下。

```json
{
  "assets": [
    {
      "ref": "ASSET-UI-NAMES@1",
      "purpose": "查找界面名称及归属模块",
      "entry": "artifacts/ui-names.csv",
      "usage": "按显示名或内部索引检索",
      "applies_to": ["build-a"],
      "keywords": ["UI", "名称", "索引"],
      "verified_by": "R-01@2"
    }
  ]
}
```

`entry` 可用绝对路径或项目相对路径。`verified_by` 可省略，`applies_to` 为空时显示范围待核。需要固定实际产物时可登记 `sha256` 或 `git_commit`。Cairn 展示入口和登记内容，入口的使用由接手者决定。

```powershell
cairn assets 'UI 名称' --build build-a
cairn record --create --title '定位界面入口' --target 'build-a（已上线）' --build build-a --asset-query 'UI 名称' --asset 'ASSET-UI-NAMES@1=查询界面名称' --next '打开索引检索名称'
cairn record --create --title '核对另一版本的入口' --target 'build-b（候选）' --build build-b --asset-query 'UI 名称' --no-asset-reason '现有资产只验过 build-a'
```

- 项目创建 `research/assets.json` 后，新建研究 Issue 必须提交 `--asset-query`，再用 `--asset` 声明固定版本和本单用途，或用 `--no-asset-reason` 解释空清单。开单时 Cairn 执行查询并保存候选引用。仅含 `{"assets":[]}` 的目录也会启用检查。无目录的旧项目仍可照常开单，反馈工单沿用原入口。
- `brief` 顶部展示已选资产、当前目标下的适用情况和入口。接手者可用 `record <ID> --expect <版本> --asset 'ASSET-ID@版本=本单用途'` 补充，用已有的 `--attempt` 说明实际跳过的理由。快照读取当时登记的资产版本、入口和说明。
- `--build` 填 `applies_to` 使用的构建 ID，匹配时忽略大小写。`--target` 可保留样本范围和备注。给旧 Issue 补构建可用 `record R-01 --expect R-01@3 --build build-a`，省略 `--target` 时绑定当前目标。切换到其他目标后，使用该目标已登记的构建。没有 `build` 时按 `target` 原文精确匹配，未命中显示「构建未验证」。已保存的提示词可生成新版本以应用新匹配结果。
- MCP 用 `cairn_assets(query="UI 名称", build="build-a")` 查询。开单用 `cairn_record` 的 `build`、`asset_query`、`assets=[{"ref":"ASSET-UI-NAMES@1","purpose":"查询界面名称"}]` 或 `no_asset_reason`。多项目模式下用 `project` 指定资产目录所属项目。
- 汇报时用 `--asset-usage 'ASSET-UI-NAMES@1:used=查到显示名称'` 或 `--asset-usage 'ASSET-UI-NAMES@1:skipped=只覆盖旧构建'`。MCP 对应 `asset_usage=[{"ref":"ASSET-UI-NAMES@1","outcome":"used","reason":"查到显示名称"}]`。用本单已声明的固定版本，或同次用 `--asset` 补声明。本次完全未使用可写 `--no-asset-used-reason`（MCP `no_asset_used_reason`）。Brief 在计划资产下面显示实际使用记录。

对登记了 `sha256` 的单文件资产，用 `cairn assets ASSET-UI-NAMES@1 --check-hash` 或 `cairn_assets(query="ASSET-UI-NAMES@1", check_hash=true)` 读取入口文件并核验。返回 `verified`、`hash_mismatch`、`missing`、`no_hash`、`not_file` 或 `unreadable`，只有 `verified` 返回退出码 0。普通查询展示登记值，派发队列沿用资产版本检查。

## 派发提示词

项目根目录单独放置 `prompts/templates/<名称>.md` 和 `prompts/issues/<Issue ID>/<版本>.md`。模板是普通 Markdown，默认使用内置模板，也可用本地 `default.md` 覆盖。保存时把模板正文、工单目标、下一步、已选资产和使用回执写入一份新的提示词版本。

```powershell
cairn prompt R-02 --preview --template review --from-ref R-01@2
cairn prompt R-02 --save --expect R-02@1 --template review --from-ref R-01@2
cairn prompt R-02
```

先创建或选择目标 Issue。`--from-ref` 指向作为来源的确切修订，可跨同一项目的 Issue。`--instructions` 可补本次派发的要求。预览是只读的，保存需要最新的 `--expect`。默认读取最新提示词，`--revision` 可读指定版本。

MCP 使用 `cairn_prompt(issue="R-02", preview=true)` 预览，`cairn_save_prompt(issue="R-02", expect="R-02@1", from_ref="R-01@2")` 保存。读取提示词或当前 Brief 时，显示提示词版本、生成依据和关联 Issue 的当前状态。执行者仍通过 `record --status` 更新原工单。历史 Issue 快照按当时的工单记录回放，已保存的提示词有独立版本号。

### 派发与交单

```powershell
cairn mark-prompt PROMPT-R-02@1 ready
cairn mark-prompt PROMPT-R-02@1 dispatched --recipient '执行者'
cairn record R-02 --expect R-02@1 --prompt-ref PROMPT-R-02@1 --dispatch-event started
cairn record R-02 --expect R-02@2 --prompt-ref PROMPT-R-02@1 --dispatch-event done --asset-usage 'ASSET-UI-NAMES@1:used=查到名称'
cairn prompt --status in-flight
```

每个提示词版本有独立的 `PROMPT-ISSUE@版本` 引用。实际派发后，用 `mark-prompt`（MCP `cairn_mark_prompt`）登记接收人。默认从已选资产固定 `assets_required`，保存时也可用重复的 `--require-asset` 指定所需子集。交单的 `done` 检查带同一 `prompt_ref` 的必需资产回执，漏填即拒绝，填 `skipped` 及原因可交单并提示跳过。执行者可以自行检索其他资产，交单时同时用 `--asset`（MCP `assets`）补登记并用 `--asset-usage`（MCP `asset_usage`）汇报用法。Issue 状态沿用原工单。

保存时用 `--watch-issue` 纳入前提工单的当前状态。正文摘要（按 LF）或已纳入的前提变化会显示 `stale`，仍可查看原来的派发进度和接收人。已固定的资产撤出目录也会触发 `stale`，有较新版本时显示待复核提示。可用 `prompt --status stale` 或 `cairn_prompt(status="stale")` 查。

读取和标记派发时还会从 `issue_ref` 回放生成时的工单。当前 `target` 或 `build` 变化会标 `stale`，就绪和派发前需保存新版本。`next` 变化会提示复核，仍可标记。补笔记和打标签等操作只增加修订号时，派发提示词保持有效。

## 搜索和固定证据

多项目 MCP 先选工单的 `project`。MCP 启动说明会列出每个项目实际读取的 `research/sources.json`。在那个文件里登记来源，`cairn_pin(project="alpha", source="lab", path="notes/exports.md", lines="12-14")` 会按 `lab` 的 `root` 解析相对路径。把完整返回值传给同一项目的 `cairn_record.evidence`，再用 `cairn_brief(check_evidence=true)` 核验。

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

`find --source` 搜索允许范围内的 Markdown。`pin` 按文件和行号读取允许范围内的 UTF-8 文本，也可以固定脚本或 JSON 的片段。

```powershell
cairn find '排序规则' --source lab --pin --limit 5
cairn pin notes/exports.md 12-14 --source lab
cairn brief R-01 --check-evidence
```

- `find --source --pin` 固定命中行，直接 `pin <文件> <行号或区间> --source <来源>` 固定指定行。将返回的完整 `@lab/notes/exports.md#L12-L14 (excerpt-sha256=...)` 用引号括起来传给 `record --evidence`。写入时核对片段摘要，并把原文复制到 Issue 记录中。行不存在、超出来源范围或 pin 后片段变化时拒绝写入。
- `brief --check-evidence` 校验当前 Brief 展示的证据。`verified` 表示存档片段与当前原文仍一致。`verified_excerpt` 表示存档片段的摘要有效，另有 `source_anchor_changed` 或 `source_unavailable` 标明当前原文锚点的状态。末尾的「证据核验」一节汇总通过、未通过（按标记计数）和无法核验（旧格式自由文本定位器 `legacy_unchecked`）的条数。证据有问题不会让命令失败，Brief 照常退出 0；需要机器判定时加 `--strict`，有未通过项时以非零退出（`legacy_unchecked` 不算未通过）。结论仍应按证据内容复核。

## 查引用这条判断的记录

写新判断时，用 `record --ref R-01@2` 或 `cairn_record(ref=["R-01@2"])` 登记它实际采用的上游记录。`--ref` 可以跨同一项目内的 Issue，通过存在性校验后保存固定的 `ISSUE@版本`。引用目标须是普通记录。多项目 MCP 可传本项目限定引用，如 `alpha/R-01@2`。

用 `cairn find --downstream R-01@2` 或 `cairn_find(downstream="R-01@2")` 反查项目内通过 `refs` 直接或间接引用它的记录。输出包括记录号、目标和一条最短引用路径，直接引用排在间接引用之前。用 `--limit` 或 MCP 的 `limit` 控制条数。起点存在但没有下游时返回「无已登记的下游引用」，起点无效时返回错误。

Brief 显示跨单引用原来的版本。如果来源工单后来在同一判断范围有更新，会额外提示较新的修订。Issue 级判断和各构建分别比较。提示供接手者核对，引用仍固定在原修订。`brief --at` 只显示快照原有的固定引用。反查只读取显式登记的 `refs`，沿上游打标的 `--chain` 仍在当前 Issue 内操作。

### 维护历史引用

```powershell
cairn repair refs R-02@4 --add R-01@2
cairn repair refs R-02@4 --add R-01@2 --apply --expect-sha256 '<预览的当前 SHA-256>' --reason '补录实际采信的记录'
```

`repair refs` 默认预览。可以重复传 `--add` 或 `--remove`，执行需要 `--apply`、预览中的当前哈希和修复原因。目标修订已被快照覆盖时，显式加 `--force`。入口限本地 CLI，沿用运行命令的本机账号权限。

每次执行向目标 Issue 追加一条修复记录，保留源 Markdown 和已有快照。当前 Brief、下游反查和 WebUI 使用修复后的引用，历史快照使用当时的引用。修复记录保存目标、原因、前后引用、原文件 SHA-256 和前后状态 SHA-256。未修复时状态哈希等于原文件哈希，修复后由原文件哈希和当前引用列表计算。并发追加或哈希冲突时重新预览。

## 交接快照与标签

```powershell
cairn record R-01 --expect R-01@2 --snapshot before-scan
cairn record R-01 --expect R-01@3 --snapshot
cairn brief R-01 --since before-scan
cairn brief R-01 --at before-scan
cairn record R-01 --expect R-01@4 --tag needs-recheck --on R-01@2 --chain
cairn record R-01 --expect R-01@5 --tag needs-recheck --on R-01@1
cairn record R-01 --expect R-01@6 --undo R-01@5 --reason '撤回此次批量选择'
```

`--snapshot` 保存当时的记录引用和 SHA-256，散列按 LF 计算。省略名称时自动命名为 `auto-<日期>-v<版本>` 并打印出来（MCP 传 `snapshot=true`）。`brief` 默认比较最新快照，汇总此后登记的目标、判断、反例、对象映射、关系、验收、价值与下一步变化。`--at` 读快照当时的视图。

快照会保存重复、取代和阻塞关系所指向的工单在保存时的状态。旧快照缺少这一信息时，`brief --at` 显示“快照未记录状态”。查看实时状态用 `brief <Issue ID>`。

自上次快照或建单起累计 5 条记录后，`brief` 顶部会提示保存快照。尚无快照时，末尾会给出带当前版本的保存命令。`record --status paused/closed` 写入后也会提示保存快照。

`brief` 保持一页纸：当前判断和下一步只显示最新 1 条，反例、弯路各 3 条，对象映射 2 条，其他目标 3 条；被折叠的条数会写明，并提示用 `find <关键词> --issue <ID>` 或 `--at <快照>` 翻历史。状态说明超过 20 行时截断，并给出记录文件路径。

## 本地 WebUI

```powershell
cairn web
cairn --root D:/path/to/project web --port 8765
```

浏览器打开 `http://127.0.0.1:8765`。WebUI 使用同一份 `research/`，提供工单筛选、交接简报、修订历史、已固定的证据片段及 SHA‑256。引用链从左向右连接明确登记的 `refs`，跨单边用虚线表示，点节点可跳到对应工单的具体修订。「本单与近邻」显示和当前 Issue 直接相连的关系，「所选记录的下游」显示该修订在整个项目里的下游链。

归档和恢复从 WebUI 的工单详情操作。归档会追加一条带版本检查的记录，把工单移出 CLI、MCP 和 WebUI 的常规列表。归档期间仍可查看历史记录和提示词。要追加记录、保存提示词或标记就绪和派发，请先在 WebUI 的归档列表里恢复工单。WebUI 固定监听本机地址，无需额外安装依赖。

## 本地 MCP

每个项目第一次调用时启动独立子进程，后续请求复用到服务退出。同项目请求依次执行，不同项目可并行。30 秒超时包含排队时间。正在执行的命令超时后会终止对应进程，下次调用重新启动，不自动重试写入。写入超时请先查看最新记录或派发状态。

查询列表、队列、反向关系或检查重复标题时，MCP 会复用内存中的工单摘要，最多缓存 2,048 个版本。每次仍会枚举记录文件，按文件名、大小和时间戳识别改动。直接读取工单和快照校验始终读取 Markdown。若用外部工具原地替换内容并保留全部文件元数据，可重启 MCP 清空缓存。单独执行的 CLI 命令之间不共享缓存。

在仓库目录安装 MCP 依赖和命令。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install ".[mcp]"
```

把虚拟环境中 `cairn-mcp` 的绝对路径填入客户端的 `command`。Windows 使用 `.venv/Scripts/cairn-mcp.exe`，macOS 和 Linux 使用 `.venv/bin/cairn-mcp`。示例配置如下。

```json
{
  "mcpServers": {
    "cairn": {
      "command": "D:/path/to/Cairn/.venv/Scripts/cairn-mcp.exe",
      "args": ["--root", "D:/path/to/Cairn"]
    }
  }
}
```

`--root` 明确指定数据目录。客户端使用 `stdio` 连接，错误文本会显示工具名和问题，完整诊断在结构化 `stderr`。现有的 `python -I research_mcp.py --root ...` 配置也可以继续使用。

| 工具 | 入参示例 | 行为 |
| --- | --- | --- |
| `cairn_list` | `{"status":"all"}` | 全量枚举已有 Issue（ID、状态、标题与徽章），默认不截断。 |
| `cairn_brief` | `{"issue":"R-01","check_evidence":true}` | 读 Issue 或快照，省略 `issue` 读按价值排序的工作队列。`check_evidence` 只标注不报错，加 `strict` 才在证据未通过时返回错误。 |
| `cairn_find` | `{"query":"排序规则","source":"lab","pin":true}` 或 `{"downstream":"R-01@2"}` | 搜本地记录或已登记的只读来源，或在本项目按 `refs` 反查下游。 |
| `cairn_assets` | `{"query":"UI 名称","build":"build-a"}` | 搜已登记的可复用资产，优先返回适用目标构建的条目。 |
| `cairn_prompt` | `{"issue":"R-02","preview":true,"from_ref":"R-01@2"}` | 读取已保存的派发提示词和工单状态，或生成预览。 |
| `cairn_save_prompt` | `{"issue":"R-02","expect":"R-02@1","from_ref":"R-01@2"}` | 保存提示词版本及其生成依据。 |
| `cairn_mark_prompt` | `{"prompt_ref":"PROMPT-R-02@1","status":"dispatched","recipient":"执行者"}` | 标记就绪或登记实际派发及接收人。 |
| `cairn_pin` | `{"source":"lab","path":"notes/exports.md","lines":"12-14"}` | 按文件与行号生成片段定位器。 |
| `cairn_record` | `{"issue":"R-01","expect":"R-01@2","next":"比较第二批样本"}` | 创建或追加记录、快照、打标、撤回和反馈。支持 `prefix`/`force`、`duplicate_of`/`superseded_by`/`blocked_by`/`unblock`/`clear_relation`、`verify`/`checked`/`unchecked` 以及价值字段。`snapshot=true` 自动命名快照。 |

### 同一会话管理多个本地仓库

使用 `--projects-config <projects.json 的绝对路径>`，将项目 ID 映射到各自已存在的数据目录。已有项目可以登记原目录，新项目可以从空目录开始。项目 ID 保留大小写，调用时使用配置中的写法。注册表在 MCP 启动时加载。

```json
{
  "alpha": "D:/cairn-data/alpha",
  "beta": "D:/cairn-data/beta"
}
```

`cairn_list({})` 和 `cairn_brief({})` 按项目分组输出。只登记一个项目时可使用短工单 ID 和短 `expect`，输出会带项目名。

登记多个项目后，`cairn_brief(issue="R-01")` 会读取唯一命中的工单。重号时返回候选，例如 `alpha/R-01` 和 `beta/R-01`，用完整 ID 即可选择。修改已有工单可用 `cairn_record(expect="alpha/R-01@2", text="更新")`，由 `expect` 确定项目、工单和版本。显式传入的项目和带项目前缀的引用必须一致。

新建工单、查询资产、固定证据及没有工单引用的关键词搜索，需要显式选择 `project`。有工单、修订或提示词引用的查询及派发操作可以用带项目的引用，例如 `cairn_find(downstream="alpha/R-01@2")`。

## 回归测试

```powershell
python -I -m unittest discover -s tests -v
```

使用安装了 `requirements-mcp.txt` 的解释器运行同一命令，就会同时执行真实 `stdio` 协议测试。
