"""Read views for Cairn: brief, queue, list, and find."""

from collections import Counter
import re
import sys

from cairn.errors import JournalError, SourceError
from cairn.models import (
    STATUSES,
    VALUE_ORDER,
    Entry,
    active_tags,
    current_target,
    effective_relations,
    effective_value,
    latest_field,
    latest_verification,
)
from cairn.sources import describe_evidence, find_notes, load_sources
from cairn.store import display_ref, issue_ids, read_issue, reverse_relations, snapshot_index

SNAPSHOT_HINT_AFTER = 5
STATE_NOTE_LINES = 20
_STATUS_TAG = re.compile(r" \[([a-z_]+)\]")


def _evidence_tag(text: str) -> str:
    tags = _STATUS_TAG.findall(text.split(" · ", 1)[0])
    return tags[-1] if tags else "unknown"


def _print_evidence_summary(results: list[tuple[str, bool | None]]) -> int:
    passed = sum(1 for _, ok in results if ok)
    failed = [text for text, ok in results if ok is False]
    unchecked = sum(1 for _, ok in results if ok is None)
    print("\n## 证据核验")
    if not results:
        print("本 Brief 未展示证据。")
        return 0
    print(f"共 {len(results)} 条：通过 {passed} · 未通过 {len(failed)} · 无法核验 {unchecked}")
    if failed:
        counts = Counter(_evidence_tag(text) for text in failed)
        print("未通过：" + "、".join(f"[{tag}] ×{count}" for tag, count in counts.most_common()))
    if unchecked:
        print("无法核验的是旧格式自由文本定位器（[legacy_unchecked]），需要人工核对，或改用 pin 生成的片段定位器。")
    return len(failed)


def _clip_note(root, entry: Entry) -> str:
    lines = entry.note.rstrip().splitlines()
    if len(lines) <= STATE_NOTE_LINES:
        return "\n".join(lines)
    path = entry.path.relative_to(root).as_posix()
    return "\n".join(lines[:STATE_NOTE_LINES]) + f"\n…（共 {len(lines)} 行，全文见 `{path}`）"


def _fold_hint(hidden: int, issue: str) -> None:
    print(f"- 另有 {hidden} 条更早的记录未显示，可用 `find <关键词> --issue {issue}` 检索，或用 `--at <快照>` 回看。")


def scope_label(entry: Entry, target: str | None) -> str:
    scope = entry.data.get("target")
    if not scope:
        return "Issue 通用"
    if scope == target:
        return scope
    return f"其他目标 {scope}"


def format_issue_badges(entries: list[Entry]) -> str:
    badges: list[str] = []
    rel = effective_relations(entries)
    if rel["duplicate_of"]:
        badges.append(f"[dup→{rel['duplicate_of']}]")
    if rel["superseded_by"]:
        badges.append(f"[sup→{rel['superseded_by']}]")
    if rel["blocked_by"]:
        badges.append(f"[blocked:{','.join(rel['blocked_by'])}]")
    ver = latest_verification(entries)
    if ver:
        badges.append(f"[ver:{ver.data['verification']['verdict']}]")
    val = effective_value(entries)
    if val.get("finding"):
        badges.append(f"[find:{val['finding']}]")
    elif val.get("expected"):
        badges.append(f"[exp:{val['expected']}]")
    elif val.get("hypothesis"):
        badges.append(f"[hyp:{val['hypothesis']}]")
    return (" " + " ".join(badges)) if badges else ""


def _show_entry(root, entry: Entry, key: str, target: str | None, sourced: set[str], evidence) -> None:
    value = entry.data[key]
    items = value if isinstance(value, list) else [value]
    scope = "Issue 通用" if key == "issue_judgment" else scope_label(entry, target)
    for item in items:
        print(f"- {entry.ref} [{scope}] {item}")
    if key == "next" and entry.data.get("decision"):
        print(f"  - 会改变的决定：{entry.data['decision']}")
    if entry.ref in sourced:
        return
    for loc in entry.data.get("evidence", []):
        print(f"  - 依据 {evidence(loc, entry)}")
    refs = entry.data.get("refs", [])
    if refs:
        print("  - 引用 " + ", ".join(refs))
    print(f"  - 记录 `{entry.path.relative_to(root).as_posix()}`")
    sourced.add(entry.ref)


def _format_change_value(key: str, raw) -> str:
    if key == "verification" and isinstance(raw, dict):
        parts = [raw.get("verdict", "")]
        if raw.get("checked"):
            parts.append("抽查=" + ",".join(raw["checked"]))
        if raw.get("unchecked"):
            parts.append("未验=" + raw["unchecked"])
        return " ".join(part for part in parts if part)
    if key == "value" and isinstance(raw, dict):
        return ", ".join(f"{k}={v}" for k, v in raw.items())
    if isinstance(raw, list):
        return ", ".join(str(item) for item in raw)
    return str(raw)


def _show_changes(entries: list[Entry], start: int, limit: int) -> None:
    fields = {
        "issue_judgment": "Issue 级判断",
        "judgment": "判断",
        "counterexample": "反例",
        "mapping": "对象映射",
        "next": "下一步",
        "decision": "决定条件",
        "status": "状态",
        "title": "标题",
        "verification": "独立验收",
        "value": "价值评估",
        "duplicate_of": "重复指向",
        "superseded_by": "被取代于",
        "blocked_by": "新增阻塞",
        "unblock": "解除阻塞",
        "clear_relation": "清除关系",
    }
    changes = []
    target = current_target(entries[:start])
    for entry in entries[start:]:
        scope = entry.data.get("target")
        if entry.data.get("focus") and scope != target:
            changes.append(f"{entry.ref} 目标 {target or '未设定'} → {scope}")
            target = scope
        for key, label in fields.items():
            if key in entry.data:
                change_scope = (
                    "Issue 通用"
                    if key in (
                        "issue_judgment", "value", "duplicate_of", "superseded_by",
                        "blocked_by", "unblock", "clear_relation",
                    )
                    else scope or "Issue 通用"
                )
                formatted = _format_change_value(key, entry.data[key])
                changes.append(f"{entry.ref} {label} [{change_scope}] {formatted}")
    for change in changes[-limit:]:
        print(f"- {change}")
    if len(changes) > limit:
        print(f"另有 {len(changes) - limit} 项更早的变化，可提高 --limit 查看。")
    if not changes:
        print("没有记录到判断、反例、目标、对象映射或下一步的变化。")


def brief(args, entries: list[Entry]) -> bool:
    project_id = getattr(args, "project_id", None)
    if args.at:
        entries = entries[:snapshot_index(entries, args.at)]
    since = args.since
    if not since and not args.at:
        since = next((e.data["name"] for e in reversed(entries) if e.kind == "snapshot"), None)
    start = snapshot_index(entries, since) + 1 if since else None

    title = latest_field(entries, "title")
    target = current_target(entries)
    status = latest_field(entries, "status", "open")
    notes = [entry for entry in reversed(entries) if entry.kind == "note"]
    applicable = [entry for entry in notes if entry.data.get("target") in (target, None)]

    rel = effective_relations(entries)
    ver_entry = latest_verification(entries)
    val = effective_value(entries)
    rev = reverse_relations(args.root, args.issue) if not args.at else {"unblocks": [], "duplicated_by": [], "supersedes": []}

    rendered = {}
    locators = [loc for entry in notes for loc in entry.data.get("evidence", []) if loc.startswith("@")]
    legacy_sources = any(" (excerpt-sha256=" not in loc for loc in locators)
    sources = {}
    if legacy_sources or (args.check_evidence and locators):
        try:
            sources = load_sources(args.root)
        except (SourceError, OSError, UnicodeError) as error:
            if legacy_sources:
                raise
            print(f"research: 无法打开来源配置，将仅核验存档片段：{error}", file=sys.stderr)

    def evidence(locator: str, entry: Entry) -> str:
        key = (entry.ref, locator)
        if key not in rendered:
            excerpt = entry.data.get("evidence_excerpts", {}).get(locator)
            rendered[key] = describe_evidence(locator, sources, args.check_evidence, excerpt)
        return rendered[key][0]

    has_judgment = any(entry.kind == "note" and ("judgment" in entry.data or "issue_judgment" in entry.data) for entry in entries)
    ver_suffix = ""
    if ver_entry:
        ver_suffix = f" · 已验收({ver_entry.data['verification']['verdict']})"
    elif (status == "closed" or has_judgment) and not rel["duplicate_of"] and not rel["superseded_by"]:
        ver_suffix = " · 未独立验收"

    latest_ref = display_ref(project_id, entries[-1].ref)
    print(f"# {display_ref(project_id, args.issue)} {title}")
    print(f"目标：{target or '未设定'} · {status} · 读到 {latest_ref}{ver_suffix}")
    related = latest_field(entries, "feedback_for")
    if related:
        print(f"关联 Issue：{related}")
    if args.at:
        print(f"快照 `{args.at}`")
    else:
        last_snapshot = next((i for i in range(len(entries) - 1, -1, -1) if entries[i].kind == "snapshot"), None)
        unsaved = len(entries) - (last_snapshot + 1 if last_snapshot is not None else 0)
        if unsaved >= SNAPSHOT_HINT_AFTER:
            origin = f"快照 `{entries[last_snapshot].data['name']}`" if last_snapshot is not None else "建单"
            print(f"提示：自{origin}以来已有 {unsaved} 条记录未进快照，交接前建议保存快照（做法见末尾）。")

    if rel["duplicate_of"] or rel["superseded_by"] or rel["blocked_by"] or rev["duplicated_by"] or rev["supersedes"] or rev["unblocks"]:
        print("\n## 关联关系")
        if rel["duplicate_of"]:
            target_status = latest_field(read_issue(args.root, rel["duplicate_of"]), "status", "open")
            print(f"- 重复指向：`{rel['duplicate_of']}` [{target_status}]")
        if rel["superseded_by"]:
            target_status = latest_field(read_issue(args.root, rel["superseded_by"]), "status", "open")
            print(f"- 被取代于：`{rel['superseded_by']}` [{target_status}]")
        if rel["blocked_by"]:
            items = [
                f"`{dep}` [{latest_field(read_issue(args.root, dep), 'status', 'open')}]"
                for dep in rel["blocked_by"]
            ]
            print("- 被阻断于：" + "、".join(items))
        if rev["duplicated_by"]:
            print("- 重复来源：" + "、".join(f"`{i}` [{s}]" for i, s in rev["duplicated_by"]))
        if rev["supersedes"]:
            print("- 取代了：" + "、".join(f"`{i}` [{s}]" for i, s in rev["supersedes"]))
        if rev["unblocks"]:
            print("- 解阻下游：" + "、".join(f"`{i}` [{s}]" for i, s in rev["unblocks"]))

    if val or rev["unblocks"]:
        print("\n## 价值评估")
        if val.get("hypothesis"):
            print(f"- 假设重要性：{val['hypothesis']}")
        if val.get("expected"):
            print(f"- 预估重要性：{val['expected']}")
        if val.get("finding"):
            print(f"- 结论重要性：{val['finding']}")
        if val.get("info_gain"):
            print(f"- 信息增益：{val['info_gain']}")
        if rev["unblocks"]:
            print("- 阻塞影响：" + "、".join(f"`{i}` [{s}]" for i, s in rev["unblocks"]))

    sourced: set[str] = set()
    if args.issue.startswith("F-"):
        print(f"\n## 反馈\n{entries[0].note.rstrip()}")
        for loc in entries[0].data.get("evidence", []):
            print(f"- 依据 {evidence(loc, entries[0])}")

    state_entry = next((entry for entry in notes if "status" in entry.data), None)
    if state_entry and not (args.issue.startswith("F-") and state_entry is entries[0]):
        if state_entry.note.strip():
            print(f"\n## 状态说明 ({state_entry.ref})\n{_clip_note(args.root, state_entry)}")
        elif status in ("paused", "closed") and "issue_judgment" not in state_entry.data:
            reason = "judgment" if "judgment" in state_entry.data else "next"
            if reason in state_entry.data:
                print("\n## 状态说明")
                _show_entry(args.root, state_entry, reason, target, sourced, evidence)

    issue_judgment = next((entry for entry in notes if "issue_judgment" in entry.data), None)
    if issue_judgment:
        print("\n## Issue 级判断")
        _show_entry(args.root, issue_judgment, "issue_judgment", target, sourced, evidence)

    if ver_entry:
        ver_data = ver_entry.data["verification"]
        print("\n## 独立验收")
        print(f"- {ver_entry.ref} [{scope_label(ver_entry, target)}] 结论：{ver_data['verdict']}")
        if ver_data.get("checked"):
            print("  - 抽查锚点：" + "；".join(ver_data["checked"]))
        if ver_data.get("unchecked"):
            print(f"  - 未验残余：{ver_data['unchecked']}")
        if ver_entry.ref not in sourced:
            for loc in ver_entry.data.get("evidence", []):
                print(f"  - 依据 {evidence(loc, ver_entry)}")
            refs = ver_entry.data.get("refs", [])
            if refs:
                print("  - 引用 " + ", ".join(refs))
            print(f"  - 记录 `{ver_entry.path.relative_to(args.root).as_posix()}`")
            sourced.add(ver_entry.ref)

    for heading, key, count in (
        ("当前目标判断" if issue_judgment else "当前判断", "judgment", 1),
        ("下一步", "next", 1),
        ("反例", "counterexample", 3),
        ("走过的弯路", "attempt", 3),
        ("对象映射", "mapping", 2),
    ):
        if key == "next" and status == "closed":
            continue
        matching = [entry for entry in applicable if key in entry.data]
        if not matching and key not in ("judgment", "next"):
            continue
        print(f"\n## {heading}")
        if not matching:
            print("当前范围暂无记录。")
        for entry in matching[:count]:
            _show_entry(args.root, entry, key, target, sourced, evidence)
        if len(matching) > count:
            _fold_hint(len(matching) - count, args.issue)

    history = [
        (entry, key)
        for entry in notes
        if entry.data.get("target") not in (target, None)
        for key in ("judgment", "counterexample", "attempt", "mapping")
        if key in entry.data
    ]
    if history:
        print("\n## 其他目标的记录")
        for entry, key in history[:3]:
            _show_entry(args.root, entry, key, target, sourced, evidence)
        if len(history) > 3:
            _fold_hint(len(history) - 3, args.issue)

    if start is not None:
        print(f"\n## 自 `{since}` 起改变判断或行动的记录")
        _show_changes(entries, start, args.limit)
    elif not args.at:
        print(
            f"\n尚未保存交接快照。交接前用 `--snapshot --expect {latest_ref}` 保存"
            "（MCP 传 snapshot=true，省略名称自动命名）。"
        )

    tags = active_tags(entries)
    if tags:
        print("\n## 标签")
        for ref, labels in list(tags.items())[:args.limit]:
            for label, operations in labels.items():
                print(f"- {ref} `{label}` · {', '.join(operations)}")
        if len(tags) > args.limit:
            print("其余标签可用 find 检索。")
    if not args.check_evidence:
        return True
    failed = _print_evidence_summary(list(rendered.values()))
    # Evidence problems are reported in the output; only --strict turns them into a non-zero exit.
    return not (getattr(args, "strict", False) and failed)


def queue(args) -> None:
    project_id = getattr(args, "project_id", None)
    states = ("open", "active") if args.status is None else STATUSES if args.status == "all" else (args.status,)
    rows = []
    for issue in issue_ids(args.root):
        if args.feedback and not issue.startswith("F-"):
            continue
        entries = read_issue(args.root, issue)
        if not entries:
            continue
        status = latest_field(entries, "status", "open")
        if status in states:
            priority = 0 if status == "active" else 1
            val_rank = VALUE_ORDER.get(effective_value(entries).get("expected"), 2)
            related = latest_field(entries, "feedback_for")
            link = f" · 关联 {related}" if related else ""
            title = latest_field(entries, "title")
            badges = format_issue_badges(entries)
            row = f"{display_ref(project_id, issue)} [{status}] {title}{link}{badges} · {display_ref(project_id, entries[-1].ref)}"
            rows.append((priority, val_rank, issue, row))
    for _, _, _, row in sorted(rows, key=lambda item: (item[0], item[1], item[2]))[:args.limit]:
        print(row)
    if not rows:
        print("没有匹配的工单。")
    elif len(rows) > args.limit:
        print(f"另有 {len(rows) - args.limit} 条，可提高 --limit 查看。")


def list_issues(args) -> None:
    project_id = getattr(args, "project_id", None)
    status_filter = getattr(args, "status", "all") or "all"
    states = STATUSES if status_filter == "all" else (status_filter,)
    prefix = getattr(args, "prefix", None)
    prefix_tag = f"{prefix}-" if prefix else None
    feedback_only = bool(getattr(args, "feedback", False))
    limit = getattr(args, "limit", None)

    rows = []
    counts: dict[str, int] = {}
    for issue in issue_ids(args.root):
        if feedback_only and not issue.startswith("F-"):
            continue
        if prefix_tag and not issue.startswith(prefix_tag):
            continue
        entries = read_issue(args.root, issue)
        if not entries:
            continue
        status = latest_field(entries, "status", "open")
        if status not in states:
            continue
        counts[status] = counts.get(status, 0) + 1
        related = latest_field(entries, "feedback_for")
        link = f" · 关联 {related}" if related else ""
        title = latest_field(entries, "title")
        badges = format_issue_badges(entries)
        rows.append(
            f"{display_ref(project_id, issue)} [{status}] {title}{link}{badges} · {display_ref(project_id, entries[-1].ref)}"
        )

    if not rows:
        print("没有匹配的工单。")
        return

    shown = rows[:limit] if limit is not None else rows
    for row in shown:
        print(row)
    if limit is not None and len(rows) > limit:
        print(f"另有 {len(rows) - limit} 条，可去掉或提高 --limit 查看。")
    summary = ", ".join(f"{state}: {counts[state]}" for state in STATUSES if counts.get(state))
    print(f"共 {len(rows)} 条（{summary}）")


def _flatten_strings(value) -> list[str]:
    if isinstance(value, dict):
        result: list[str] = []
        for k, v in value.items():
            result.append(str(k))
            result.extend(_flatten_strings(v))
        return result
    if isinstance(value, list):
        result = []
        for item in value:
            result.extend(_flatten_strings(item))
        return result
    return [str(value)]


def find(args) -> bool:
    project_id = getattr(args, "project_id", None)
    query = args.query.casefold()
    if args.source:
        if args.issue or args.target:
            raise JournalError("外部笔记的范围由原文确认，--source 不能和 --issue 或 --target 合用。")
        return find_notes(args.root, args.source, query, args.limit, pin=args.pin)
    if args.pin:
        raise JournalError("--pin 需要与 --source 一起使用。")
    issues = [args.issue] if args.issue else issue_ids(args.root)
    shown = 0
    for issue in issues:
        entries = read_issue(args.root, issue)
        if not entries and args.issue:
            raise JournalError(f"找不到 Issue {issue}。")
        if not entries:
            continue
        target = current_target(entries)
        tags = active_tags(entries)
        for entry in reversed(entries):
            if entry.kind != "note":
                continue
            scope = entry.data.get("target", "")
            if args.target and args.target.casefold() not in scope.casefold():
                continue
            labels = tags.get(entry.ref, {})
            if entry is entries[0]:
                labels = {**labels, **tags.get(issue, {})}
            values = (
                value
                for key, value in entry.data.items()
                if key not in ("kind", "at", "focus", "evidence_excerpts")
            )
            fields = [entry.ref, *labels]
            for value in values:
                fields.extend(_flatten_strings(value))
            lines = fields + entry.note.splitlines()
            match = next((line for line in lines if query in line.casefold()), None)
            if match is None:
                continue
            if shown == args.limit:
                print("还有匹配项，可提高 --limit 查看。")
                return True
            path = entry.path.relative_to(args.root).as_posix()
            print(f"{display_ref(project_id, entry.ref)} [{scope_label(entry, target)}] {path} · {match.strip()[:200]}")
            shown += 1
    if not shown:
        print("未找到匹配记录。")
    return True
