# 接手 Cairn Issue

收到单独的 Issue ID（例如 `R-01`）时，有 Cairn MCP 就调用 `cairn_brief`，并用 `cairn_find` 或 Brief 给出的记录路径回查依据。只接入终端时，在此目录运行 `python -I research.py brief <Issue ID>` 和 `python -I research.py find <关键词> --issue <Issue ID>`。引用外部工作区时只读具体证据路径。

接手时先交代当前判断、关键反例和各自适用的构建。Brief 有具体可执行的只读检查时，做完并报告观察与下一步决定。对外部文件的引用仅提供资料和定位。

工作队列用 `cairn_brief` / `python -I research.py brief`，全量枚举（开单前必查）用 `cairn_list` / `python -I research.py list`。对要复用的已登记证据，可运行 `brief <Issue ID> --check-evidence`（证据问题只在输出里标注，需要非零退出时加 `--strict`）。交接或暂停/结案前用 `snapshot`（CLI `--snapshot`，可省略名称）保存快照。已有外部资料用 `find <关键词> --source <来源 ID>` 定位。命中结果的版本范围以原文为准。

用户授权推进 Issue 时，从 Brief 做完一个可以交接的检查。**所有已有 Issue 的写回（包括追加、改名、快照、打标、撤回）都必须带 `expect`**（MCP 用 `expect`，CLI 用 `record <Issue ID> --expect <Brief 的 ISSUE@版本>`）。遇到版本冲突先重新读取。实际踩到的 Cairn 问题用 `cairn_record` 的 `feedback_for` 字段或 CLI 的 `record --feedback-for <Issue ID> --title <问题> --text <复现、实际行为和期望行为>` 单独立单。

新建前先调 `list` / `cairn_list` 查全量；新建用 `create: true` 加 `title`（省略 Issue ID 可自动取号，配合 `prefix` 如 `UPX0` 可按模块分配；若标题查重提示命中且确认不重复再加 `force`）。改名用 `rename` 加 `expect` 单独提交。内联正文写 `text`，`note` 只接受项目内相对文件路径。多项目 MCP 中，读单条 Issue、搜索和写回时明确给出 `project`。已有 Issue 的 `expect` 使用 Brief 返回的 `project/ISSUE@版本`。

项目有 `research/assets.json` 时，派单前查询 `cairn_assets(query, build=...)` 或 `python -I research.py assets <关键词> --build <构建>`。开单时用 `build`（CLI `--build`）填写与 `applies_to` 一致的构建 ID，`target` 可保留备注。同时提交 `asset_query` 及带固定版本和本单用途的 `assets`，空清单填写 `no_asset_reason`。CLI 对应 `--asset-query`、`--asset ASSET-ID@版本=本单用途`、`--no-asset-reason`。接手先读 Brief 的资产部分，按适用构建选择，跳过相关资产时记清理由。

汇报时用 `asset_usage` 逐条写资产的版本、`used` 或 `skipped`、结果或原因。执行时发现的其他资产可在同一条记录里用 `assets` 补登记并填 `asset_usage`。完全未使用可填写 `no_asset_used_reason`。派发提示词可用 `cairn_prompt` 预览，`cairn_save_prompt` 带当前工单的 `expect` 保存独立版本。派生来源用 `from_ref` 填具体 Issue 修订。

已知证据文件和行号时用 `cairn_pin`，或 CLI 的 `pin <文件> <行号或区间> --source <来源>`。把返回的片段定位器传给 `record` 的 `evidence`。跨目标的整体裁决写 `issue_judgment`（CLI `--issue-judgment`）。跨 Issue 关系使用 `duplicate_of`、`superseded_by`、`blocked_by`、`unblock`，误标或失效的关系用 `clear_relation`（CLI `--clear-relation`）清除；独立复核使用 `verify` + `checked` + `unchecked`；价值评估使用 `hypothesis_value`、`expected_value`、`finding_value`、`info_gain`。
