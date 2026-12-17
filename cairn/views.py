"""Read views for Cairn: brief, queue, list, and find."""

from collections import Counter
from functools import partial
import re
import sys

from cairn.assets import ASSET_OUTCOMES, show_asset_usage, show_issue_assets
from cairn.errors import JournalError, SourceError
from cairn.prompts import show_prompt_link
from cairn.models import (
    STATUSES,
    VALUE_ORDER,
    Entry,
    IssueState,
    active_tags,
    build_for_target,
    current_target,
    recheck_origin,
)
from cairn.sources import describe_evidence, find_notes, load_sources
from cairn.store import (
    display_ref,
    downstream_parents,
    effective_refs,
    entry_by_ref,
    issue_ids,
    read_issue,
    read_state,
    scan_issues,
    reference_edges,
    reference_issue,
    reference_updates,
    relation_index,
    snapshot_index,
)

SNAPSHOT_HINT_AFTER = 5
STATE_NOTE_LINES = 20
_STATUS_TAG = re.compile(r" \[([a-z_]+)\]")


def _evidence_tag(text: str) -> str:
    tags = _STATUS_TAG.findall(text.split(" · ", 1)[0])
    return tags[-1] if tags else "unknown"


def _print_evidence_summary(results: list[tuple[str, bool | None]], emit) -> int:
    passed = sum(1 for _, ok in results if ok)
    failed = [text for text, ok in results if ok is False]
    unchecked = sum(1 for _, ok in results if ok is None)
    emit("\n## 证据核验")
    if not results:
        emit("本 Brief 未展示证据。")
        return 0
    emit(f"共 {len(results)} 条：通过 {passed} · 未通过 {len(failed)} · 无法核验 {unchecked}")
    if failed:
        counts = Counter(_evidence_tag(text) for text in failed)
        emit("未通过：" + "、".join(f"[{tag}] ×{count}" for tag, count in counts.most_common()))
    if unchecked:
        emit("无法核验的是旧格式自由文本定位器（[legacy_unchecked]），需要人工核对，或改用 pin 生成的片段定位器。")
    return len(failed)


def _clip_note(root, entry: Entry) -> str:
    lines = entry.note.rstrip().splitlines()
    if len(lines) <= STATE_NOTE_LINES:
        return "\n".join(lines)
    path = entry.path.relative_to(root).as_posix()
    return "\n".join(lines[:STATE_NOTE_LINES]) + f"\n…（共 {len(lines)} 行，全文见 `{path}`）"


def _fold_hint(hidden: int, issue: str, emit) -> None:
    emit(f"- 另有 {hidden} 条更早的记录未显示，可用 `find <关键词> --issue {issue}` 检索，或用 `--at <快照>` 回看。")


def scope_label(entry: Entry, target: str | None) -> str:
    scope = entry.data.get("target")
    if not scope:
        return "Issue 通用"
    if scope == target:
        return scope
    return f"其他目标 {scope}"


def format_issue_badges(state: IssueState) -> str:
    badges: list[str] = []
    rel, val = state.relations, state.value
    if rel["duplicate_of"]:
        badges.append(f"[dup→{rel['duplicate_of']}]")
    if rel["superseded_by"]:
        badges.append(f"[sup→{rel['superseded_by']}]")
    if rel["blocked_by"]:
        badges.append(f"[blocked:{','.join(rel['blocked_by'])}]")
    ver = state.review
    if state.pending:
        badges.append("[待复核]")
    elif ver:
        badges.append(f"[ver:{ver.data['verification']['verdict']}]")
    if val.get("finding"):
        badges.append(f"[find:{val['finding']}]")
    elif val.get("expected"):
        badges.append(f"[exp:{val['expected']}]")
    elif val.get("hypothesis"):
        badges.append(f"[hyp:{val['hypothesis']}]")
    return (" " + " ".join(badges)) if badges else ""


def _show_entry(root, entry: Entry, key: str, target: str | None, sourced: set[str], evidence, emit_refs, emit) -> None:
    value = entry.data[key]
    items = value if isinstance(value, list) else [value]
    scope = "Issue 通用" if key == "issue_judgment" else scope_label(entry, target)
    for item in items:
        emit(f"- {entry.ref} [{scope}] {item}")
    if key == "next" and entry.data.get("decision"):
        emit(f"  - 会改变的决定：{entry.data['decision']}")
    if entry.ref in sourced:
        return
    for loc in entry.data.get("evidence", []):
        emit(f"  - 依据 {evidence(loc, entry)}")
    emit_refs(entry)
    emit(f"  - 记录 `{entry.path.relative_to(root).as_posix()}`")
    sourced.add(entry.ref)


def _format_change_value(key: str, raw) -> str:
    if key == "asset_usage":
        return "、".join(f"{item['ref']} {ASSET_OUTCOMES[item['outcome']]}：{item['reason']}" for item in raw)
    if key == "asset_review":
        return ", ".join(choice["asset"]["ref"] for choice in raw["assets"]) or raw["no_asset_reason"]
    if key == "ref_repair":
        before = ", ".join(raw["before_refs"]) or "无"
        after = ", ".join(raw["after_refs"]) or "无"
        return f"{raw['target']} [{before}] → [{after}] · {raw['reason']}"
    if key == "verification" and isinstance(raw, dict):
        parts = [raw.get("verdict", "")]
        if raw.get("reviewed_ref"):
            parts.append("审阅=" + raw["reviewed_ref"])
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


def _show_changes(entries: list[Entry], start: int, limit: int, emit) -> None:
    fields = {
        "issue_judgment": "Issue 级判断",
        "judgment": "判断",
        "counterexample": "反例",
        "mapping": "对象映射",
        "next": "下一步",
        "asset_review": "资产检查",
        "asset_usage": "资产使用",
        "no_asset_used_reason": "未使用资产",
        "prompt_ref": "派发提示词",
        "dispatch_event": "派发回执",
        "decision": "决定条件",
        "status": "状态",
        "title": "标题",
        "verification": "独立验收",
        "ref_repair": "引用修复",
        "recheck_of": "重查记录",
        "build": "构建",
        "archived": "归档",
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
        emit(f"- {change}")
    if len(changes) > limit:
        emit(f"另有 {len(changes) - limit} 项更早的变化，可提高 --limit 查看。")
    if not changes:
        emit("没有记录到判断、反例、目标、对象映射或下一步的变化。")


def brief(args, entries: list[Entry], *, output=None, error_output=None, journals=None, states=None) -> bool:
    emit = partial(print, file=output)
    project_id = getattr(args, "project_id", None)
    if args.at:
        index = snapshot_index(entries, args.at)
        statuses = entries[index].data.get("relation_statuses", {})
        entries = entries[:index]
        rev = {"unblocks": [], "duplicated_by": [], "supersedes": []}
    else:
        if states is None:
            ids = (key for key in issue_ids(args.root) if key != args.issue)
            siblings = scan_issues(args.root, ids=ids, load=read_state,
                                   warn=partial(print, file=error_output or sys.stderr))
        else:
            siblings = states.items()
        statuses, rev = relation_index(args.issue, siblings)
    since = args.since
    if not since and not args.at:
        since = next((e.data["name"] for e in reversed(entries) if e.kind == "snapshot"), None)
    start = snapshot_index(entries, since) + 1 if since else None

    state = states[args.issue] if states is not None and not args.at else IssueState.from_entries(entries)
    title, target, status = state.title, state.target, state.status
    build = build_for_target(entries, target)
    notes = [entry for entry in reversed(entries) if entry.is_reference_record]
    applicable = [entry for entry in notes if entry.data.get("target") in (target, None)]
    active_refs = effective_refs(entries)
    rel, val = state.relations, state.value
    ver_entry, reopen, pending = state.review, state.reopen, state.pending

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
            print(f"research: 无法打开来源配置，将仅核验存档片段：{error}", file=error_output or sys.stderr)

    def evidence(locator: str, entry: Entry) -> str:
        key = (entry.ref, locator)
        if key not in rendered:
            excerpt = entry.data.get("evidence_excerpts", {}).get(locator)
            rendered[key] = describe_evidence(locator, sources, args.check_evidence, excerpt)
        return rendered[key][0]

    references = {} if journals is None else journals

    def emit_refs(entry: Entry) -> None:
        refs = active_refs.get(entry.ref, [])
        if refs:
            emit("  - 引用 " + ", ".join(f"`{display_ref(project_id, ref)}`" for ref in refs))
        if args.at:
            return
        for ref in refs:
            source = ref.partition("@")[0]
            if source == args.issue:
                continue
            try:
                if journals is None and source not in references:
                    references[source] = read_issue(args.root, reference_issue(ref))
                updates = reference_updates(references.get(source, []), ref)
            except (OSError, UnicodeError, JournalError):
                emit(f"  - 引用记录不可用：`{display_ref(project_id, ref)}`")
                continue
            for updated, scope in updates:
                original = display_ref(project_id, ref)
                newer = display_ref(project_id, updated)
                emit(f"  - 同范围判断有更新：`{original}` → `{newer}` [{scope}]")

    has_judgment = any(entry.kind == "note" and ("judgment" in entry.data or "issue_judgment" in entry.data) for entry in entries)
    ver_suffix = ""
    if pending:
        ver_suffix = " · 待复核"
    elif ver_entry:
        verdict = ver_entry.data["verification"]
        ver_suffix = f" · 已验收({verdict['verdict']})"
        if verdict.get("reviewed_ref"):
            ver_suffix += f" · 审阅 {display_ref(project_id, verdict['reviewed_ref'])}"
    elif (status == "closed" or has_judgment) and not rel["duplicate_of"] and not rel["superseded_by"]:
        ver_suffix = " · 未独立验收"

    latest_ref = display_ref(project_id, entries[-1].ref)
    emit(f"# {display_ref(project_id, args.issue)} {title}")
    emit(f"目标：{target or '未设定'} · {status} · 读到 {latest_ref}{ver_suffix}")
    if build:
        emit(f"构建：{build}")
    if state.archived:
        emit("已归档 · 可在 WebUI 恢复")
    related = state.feedback_for
    if related:
        emit(f"关联 Issue：{related}")
    if args.at:
        emit(f"快照 `{args.at}`")
    else:
        last_snapshot = next((i for i in range(len(entries) - 1, -1, -1) if entries[i].kind == "snapshot"), None)
        unsaved = len(entries) - (last_snapshot + 1 if last_snapshot is not None else 0)
        if unsaved >= SNAPSHOT_HINT_AFTER:
            origin = f"快照 `{entries[last_snapshot].data['name']}`" if last_snapshot is not None else "建单"
            emit(f"提示：自{origin}以来已有 {unsaved} 条记录未进快照，交接前建议保存快照（做法见末尾）。")

    show_issue_assets(args.root, entries, target, args.limit, project_id, emit, build=build)
    show_asset_usage(entries, target, args.limit, project_id, emit)
    if not args.at:
        show_prompt_link(args.root, args.issue, status, entries, project_id, emit)

    def related_label(issue):
        status = statuses.get(issue, "快照未记录状态" if args.at else "不可用")
        return f"`{issue}` [{status}]"

    if any(rel.values()) or any(rev.values()):
        emit("\n## 关联关系")
        if rel["duplicate_of"]:
            emit("- 重复指向：" + related_label(rel["duplicate_of"]))
        if rel["superseded_by"]:
            emit("- 被取代于：" + related_label(rel["superseded_by"]))
        if rel["blocked_by"]:
            emit("- 被阻断于：" + "、".join(map(related_label, rel["blocked_by"])))
        if rev["duplicated_by"]:
            emit("- 重复来源：" + "、".join(f"`{i}` [{s}]" for i, s in rev["duplicated_by"]))
        if rev["supersedes"]:
            emit("- 取代了：" + "、".join(f"`{i}` [{s}]" for i, s in rev["supersedes"]))
        if rev["unblocks"]:
            emit("- 解阻下游：" + "、".join(f"`{i}` [{s}]" for i, s in rev["unblocks"]))

    if val or rev["unblocks"]:
        emit("\n## 价值评估")
        if val.get("hypothesis"):
            emit(f"- 假设重要性：{val['hypothesis']}")
        if val.get("expected"):
            emit(f"- 预估重要性：{val['expected']}")
        if val.get("finding"):
            emit(f"- 结论重要性：{val['finding']}")
        if val.get("info_gain"):
            emit(f"- 信息增益：{val['info_gain']}")
        if rev["unblocks"]:
            emit("- 阻塞影响：" + "、".join(f"`{i}` [{s}]" for i, s in rev["unblocks"]))

    sourced: set[str] = set()
    if args.issue.startswith("F-"):
        emit(f"\n## 反馈\n{entries[0].note.rstrip()}")
        for loc in entries[0].data.get("evidence", []):
            emit(f"- 依据 {evidence(loc, entries[0])}")

    state_entry = next((entry for entry in notes if "status" in entry.data), None)
    has_reopen_handoff = reopen is not None and (pending or status in ("open", "active"))
    if state_entry and not (has_reopen_handoff and state_entry is reopen) and not (
        args.issue.startswith("F-") and state_entry is entries[0]
    ):
        if state_entry.note.strip():
            emit(f"\n## 状态说明 ({state_entry.ref})\n{_clip_note(args.root, state_entry)}")
        elif status in ("paused", "closed") and "issue_judgment" not in state_entry.data:
            reason = "judgment" if "judgment" in state_entry.data else "next"
            if reason in state_entry.data:
                emit("\n## 状态说明")
                _show_entry(args.root, state_entry, reason, target, sourced, evidence, emit_refs, emit)

    if has_reopen_handoff:
        emit(f"\n## 重开交接 ({display_ref(project_id, reopen.ref)})")
        if reopen.note.strip():
            emit(_clip_note(args.root, reopen))
        elif reopen.data.get("counterexample"):
            emit("重开反例：" + reopen.data["counterexample"])
        if reopen.data.get("next"):
            emit("下一项检查：" + reopen.data["next"])
        root_ref = recheck_origin(entries, reopen)
        if root_ref:
            prefix = f'project="{project_id}", ' if project_id else ""
            ref = display_ref(project_id, root_ref)
            emit(f"- 复查起点 `{ref}`")
            emit(f'- 下游引用 `cairn_find({prefix}downstream="{ref}")` 或 `find --downstream {root_ref}`')
        else:
            emit("- 重查记录未登记")

    issue_judgment = next((entry for entry in notes if "issue_judgment" in entry.data), None)
    if issue_judgment:
        emit("\n## Issue 级判断")
        _show_entry(args.root, issue_judgment, "issue_judgment", target, sourced, evidence, emit_refs, emit)

    if ver_entry:
        ver_data = ver_entry.data["verification"]
        emit("\n## 历史验收" if pending else "\n## 独立验收")
        emit(f"- {ver_entry.ref} [{scope_label(ver_entry, target)}] 结论：{ver_data['verdict']}")
        reviewed = ver_data.get("reviewed_ref")
        emit(f"  - 审阅版本：{display_ref(project_id, reviewed)}" if reviewed else "  - 审阅版本未登记")
        if ver_data.get("checked"):
            emit("  - 抽查锚点：" + "；".join(ver_data["checked"]))
        if ver_data.get("unchecked"):
            emit(f"  - 未验残余：{ver_data['unchecked']}")
        if ver_entry.ref not in sourced:
            for loc in ver_entry.data.get("evidence", []):
                emit(f"  - 依据 {evidence(loc, ver_entry)}")
            emit_refs(ver_entry)
            emit(f"  - 记录 `{ver_entry.path.relative_to(args.root).as_posix()}`")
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
        emit(f"\n## {heading}")
        if not matching:
            emit("当前范围暂无记录。")
        for entry in matching[:count]:
            _show_entry(args.root, entry, key, target, sourced, evidence, emit_refs, emit)
        if len(matching) > count:
            _fold_hint(len(matching) - count, args.issue, emit)

    history = [
        (entry, key)
        for entry in notes
        if entry.data.get("target") not in (target, None)
        for key in ("judgment", "counterexample", "attempt", "mapping")
        if key in entry.data
    ]
    if history:
        emit("\n## 其他目标的记录")
        for entry, key in history[:3]:
            _show_entry(args.root, entry, key, target, sourced, evidence, emit_refs, emit)
        if len(history) > 3:
            _fold_hint(len(history) - 3, args.issue, emit)

    other_refs = [
        entry for entry in notes if entry.ref not in sourced
        and any(ref.partition("@")[0] != args.issue for ref in active_refs[entry.ref])
    ]
    if other_refs:
        emit("\n## 跨单引用")
        for entry in other_refs[:3]:
            emit(f"- `{display_ref(project_id, entry.ref)}` [{scope_label(entry, target)}]")
            emit_refs(entry)
        if len(other_refs) > 3:
            _fold_hint(len(other_refs) - 3, args.issue, emit)

    if start is not None:
        emit(f"\n## 自 `{since}` 起改变判断或行动的记录")
        _show_changes(entries, start, args.limit, emit)
    elif not args.at and project_id:
        emit(f'\n尚未保存交接快照。交接前用 `cairn_record(expect="{latest_ref}", snapshot=true)` 保存。')
    elif not args.at:
        emit(
            f"\n尚未保存交接快照。交接前用 `--snapshot --expect {latest_ref}` 保存"
            "（MCP 传 snapshot=true，省略名称自动命名）。"
        )

    tags = active_tags(entries)
    if tags:
        emit("\n## 标签")
        for ref, labels in list(tags.items())[:args.limit]:
            for label, operations in labels.items():
                emit(f"- {ref} `{label}` · {', '.join(operations)}")
        if len(tags) > args.limit:
            emit("其余标签可用 find 检索。")
    if not args.check_evidence:
        return True
    failed = _print_evidence_summary(list(rendered.values()), emit)
    # Evidence problems are reported in the output; only --strict turns them into a non-zero exit.
    return not (getattr(args, "strict", False) and failed)


def _issue_rows(args):
    project_id = getattr(args, "project_id", None)
    states = ("open", "active") if args.status is None else STATUSES if args.status == "all" else (args.status,)
    prefix = getattr(args, "prefix", None)
    ids = (issue for issue in issue_ids(args.root)
           if (not args.feedback or issue.startswith("F-")) and (not prefix or issue.startswith(f"{prefix}-")))
    for issue, state in scan_issues(args.root, ids=ids, load=read_state):
        if state.archived or state.status not in states:
            continue
        link = f" · 关联 {state.feedback_for}" if state.feedback_for else ""
        row = (f"{display_ref(project_id, issue)} [{state.status}] {state.title}{link}"
               f"{format_issue_badges(state)} · {display_ref(project_id, state.ref)}")
        yield state.status, state.value.get("expected"), row


def queue(args) -> None:
    # Stable sort preserves issue_ids() order for ties.
    rows = sorted(_issue_rows(args), key=lambda item: (item[0] != "active", VALUE_ORDER.get(item[1], 2)))
    for _, _, row in rows[:args.limit]:
        print(row)
    if not rows:
        print("没有匹配的工单。")
    elif len(rows) > args.limit:
        print(f"另有 {len(rows) - args.limit} 条，可提高 --limit 查看。")


def list_issues(args) -> None:
    rows = list(_issue_rows(args))
    if not rows:
        print("没有匹配的工单。")
        return

    for _, _, row in rows[:args.limit]:
        print(row)
    if args.limit is not None and len(rows) > args.limit:
        print(f"另有 {len(rows) - args.limit} 条，可去掉或提高 --limit 查看。")
    counts = Counter(status for status, _, _ in rows)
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


def _find_downstream(args) -> bool:
    if args.issue or args.target or args.source or args.pin:
        raise JournalError("--downstream 不能与 --issue、--target、--source 或 --pin 合用。")
    issue = reference_issue(args.downstream)
    journals = dict(scan_issues(args.root, required=issue))
    origin = entry_by_ref(journals.get(issue, []), args.downstream)
    records = {entry.ref: entry for entries in journals.values() for entry in entries}
    parents = downstream_parents(reference_edges(records.values()), origin.ref)
    hits = list(parents)[1:]
    project_id = getattr(args, "project_id", None)
    targets = {key: current_target(entries) for key, entries in journals.items()}
    for hit in hits[:args.limit]:
        entry = records[hit]
        path = []
        ref: str | None = hit
        while ref is not None:
            path.append(display_ref(project_id, ref))
            ref = parents[ref]
        relation = "直接" if parents[hit] == origin.ref else "间接"
        location = entry.path.relative_to(args.root).as_posix()
        print(f"{path[0]} [{scope_label(entry, targets[reference_issue(hit)])}] {location}")
        print(f"  {relation}引用 · {' → '.join(reversed(path))}")
        judgment = entry.data.get("issue_judgment") or entry.data.get("judgment")
        if judgment:
            print(f"  判断 · {judgment.splitlines()[0][:200]}")

    if not hits:
        print(f"{display_ref(project_id, origin.ref)} 无已登记的下游引用。")
    elif len(hits) > args.limit:
        print("还有下游引用，可提高 --limit 查看。")
    return True


def find(args) -> bool:
    if args.downstream is not None:
        return _find_downstream(args)
    project_id = getattr(args, "project_id", None)
    query = args.query.casefold()
    if args.source:
        if args.issue or args.target:
            raise JournalError("外部笔记的范围由原文确认，--source 不能和 --issue 或 --target 合用。")
        return find_notes(args.root, args.source, query, args.limit, pin=args.pin)
    if args.pin:
        raise JournalError("--pin 需要与 --source 一起使用。")
    if args.issue:
        entries = read_issue(args.root, args.issue)
        if not entries:
            raise JournalError(f"找不到 Issue {args.issue}。")
        journals = [(args.issue, entries)]
    else:
        journals = scan_issues(args.root)
    shown = 0
    for issue, entries in journals:
        target = current_target(entries)
        tags = active_tags(entries)
        active_refs = effective_refs(entries)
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
                if key not in ("kind", "at", "focus", "evidence_excerpts", "refs")
            )
            fields = [entry.ref, *labels, *active_refs.get(entry.ref, [])]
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
