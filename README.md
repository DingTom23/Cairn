# Cairn

用同一个 Issue ID 在本地 Agent 会话之间交接研究。需要 Python 3.10+ 和支持硬链接的记录目录，例如 NTFS。每次 `record` 在 `research/<Issue ID>/` 追加一个 Markdown 文件，并返回 `ISSUE@版本` 和文件路径。`research/` 是本机数据，当前仓库将其忽略。项目目录默认是脚本所在目录，可用 `python -I research.py --root <项目目录> ...` 指定。exFAT 上的写入失败时会提示切换目录。

## 三个命令

```powershell
python -I research.py record R-01 --title '确认导入记录的排序规则' --status active --next '对照两份导出样本'
python -I research.py brief R-01
python -I research.py find '导出样本' --issue R-01
```

- `brief` 显示当前目标、判断及出处、下一步、反例和失败尝试。不同构建的结论显示在「其他目标的记录」。`find` 在全项目或指定 Issue 匹配记录内容、Markdown Notes、引用和有效标签，`--target` 可用版本子串过滤。
- 普通 Notes 用 `--note <UTF-8 文件>` 随手记。`--judgment`、`--counterexample`、`--mapping` 需要 `--target`（具体样本或构建）和 `--evidence`（出处，可重复）。证据文件留在原处，定位器可带 Git 提交或样本哈希。映射只写本次使用的起点、终点、对应关系和验证边界。
- 第一次填写 `--target` 会设置当前目标。以后用 `--target <构建> --focus` 显式切换。补旧版结论时只给其 `--target`，旧版判断留在原范围。用 `--attempt` 记已经试过的路径，同次可传多次，每次都保留。用 `--next` 交代接手动作。耗时检查可加 `--decision`，写清哪种结果会改变哪项决定。

## 接手、写回与反馈

```powershell
python -I research.py brief
python -I research.py record R-01 --expect R-01@1 --text '首批样本都可读' --next '比较第二批样本' --ref R-01@1
python -I research.py record --feedback-for R-01 --title '反馈标题' --text '复现步骤、实际行为、期望行为'
python -I research.py brief --feedback
```

- `brief` 的队列默认显示 `open` 和 `active`。用 `--status paused` 或 `--status all` 查看其他状态。`record --status paused/closed` 带暂停原因、恢复条件或结论。详情保留相关历史，关闭后当前 Brief 不再显示待执行下一步。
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
python -I research.py brief R-01 --check-evidence
```

- `find --source` 返回 `@来源/相对路径#L行号`。加 `--pin` 后，从同一份文件内容取命中行并算 SHA-256。把整个 `@lab/notes/exports.md#L12 (sha256=...)` 用引号括起来传给 `record --evidence`。缺失或无法读取的源文件会报错并返回非零。
- `brief --check-evidence` 检查当前 Brief 展示的证据，校验已提供的行号与 SHA-256。缺失、越界或摘要不一致时返回非零。旧自由文本定位器可照常阅读，显式检查时显示 `legacy_unchecked` 并返回非零。`verified` 确认文件版本与行号，结论仍应按原文复核。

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

## 回归测试

```powershell
python -I -m unittest discover -s tests -v
```
