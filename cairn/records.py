"""Validation and write logic for Cairn journal records."""

from collections import deque
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path

from cairn.assets import build_asset_review, build_asset_usage
from cairn.errors import JournalError
from cairn.models import (
    PREFIX_RE, Entry, build_for_target, current_judgments, current_target,
    effective_relations, latest_field, require_unarchived,
)
from cairn.prompts import build_dispatch_receipt
from cairn.sources import capture_excerpts
from cairn.store import (
    append_entry,
    create_auto_entry,
    display_ref,
    entry_by_ref,
    find_similar_issues,
    project_lock,
    read_issue,
    reference_issue,
    snapshot_data,
    tag_targets,
)


def read_note_file(path_value) -> str:
    raw = str(path_value)
    preview = raw.replace("\r", " ").replace("\n", " ").strip()
    if len(preview) > 60:
        preview = preview[:60] + "…"
    if not raw.strip() or "\n" in raw or "\r" in raw:
        raise JournalError(
            f"找不到 --note 文件（{preview or '<空>'}）。--note 需要 UTF-8 文件路径；直接写内联正文请改用 --text。"
        )
    candidate = Path(raw)
    try:
        is_file = candidate.is_file()
    except OSError:
        is_file = False
    if not is_file:
        raise JournalError(
            f"找不到 --note 文件（{preview}）。--note 需要 UTF-8 文件路径；直接写内联正文请改用 --text。"
        )
    return candidate.read_text(encoding="utf-8-sig")


def _unique_preserve(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


def _validate_relation_target(root: Path, self_issue: str | None, target_issue: str, flag: str) -> list[Entry]:
    if self_issue and target_issue == self_issue:
        raise JournalError(f"{flag} 不能指向当前 Issue 自身（{target_issue}）。")
    entries = read_issue(root, target_issue)
    if not entries:
        raise JournalError(f"{flag} 引用的 Issue {target_issue} 不存在。")
    return entries


def _validate_redirect(root: Path, self_issue: str | None, target_issue: str, flag: str) -> None:
    """Both duplicate and supersede edges redirect the reader to another Issue."""
    target_entries = _validate_relation_target(root, self_issue, target_issue, flag)
    if not self_issue:
        return
    parents = {target_issue: self_issue}
    pending = deque([target_issue])
    while pending:
        current = pending.popleft()
        rel = effective_relations(target_entries if current == target_issue else read_issue(root, current))
        for key in ("duplicate_of", "superseded_by"):
            following = rel[key]
            if following == self_issue:
                chain = [self_issue, current]
                while chain[-1] != self_issue:
                    chain.append(parents[chain[-1]])
                path = " → ".join(reversed(chain))
                raise JournalError(
                    f"{flag} 会形成循环：{path}。先在 {current} 上用 --clear-relation {key} 清除旧关系"
                    f"（需要它的 --expect），再提交本条。"
                )
            if following and following not in parents:
                parents[following] = current
                pending.append(following)


def _validate_clear_relation(entries: list[Entry], args, clear: list[str]) -> None:
    current = effective_relations(entries)
    for key in clear:
        if not current[key]:
            raise JournalError(f"当前没有生效的 {key}，无需清除。")
    if "duplicate_of" in clear and args.duplicate_of:
        raise JournalError("改重复指向直接传新的 --duplicate-of；清除和设置不能同时提交。")
    if "superseded_by" in clear and args.superseded_by:
        raise JournalError("改取代指向直接传新的 --superseded-by；清除和设置不能同时提交。")
    if "blocked_by" in clear and args.unblock:
        raise JournalError("--clear-relation blocked_by 已清空全部阻塞，不需要再加 --unblock。")


def _auto_snapshot_name(entries: list[Entry]) -> str:
    return f"auto-{datetime.now().astimezone():%Y-%m-%d}-v{len(entries)}"


def _snapshot_hint(project_id: str | None, status: str, ref: str) -> None:
    if project_id:
        print(f'提示：已切到 {status}。交接前建议保存快照：cairn_record(expect="{display_ref(project_id, ref)}", snapshot=true)')
        return
    print(
        f"提示：已切到 {status}。交接前建议保存快照：record --snapshot --expect {ref}"
        "（MCP 传 snapshot=true，省略名称会自动命名）。"
    )


def _build_value_payload(args) -> dict[str, str]:
    values = {
        "hypothesis": args.hypothesis_value, "expected": args.expected_value,
        "finding": args.finding_value, "info_gain": args.info_gain,
    }
    return {key: value for key, value in values.items() if value is not None}


def _build_verification_payload(args, note_text: str, entries: list[Entry]) -> dict | None:
    verify = args.verify
    checked = _unique_preserve(args.checked)
    unchecked = args.unchecked
    reviewed_ref = args.reviewed_ref
    if (checked or unchecked or reviewed_ref) and not verify:
        raise JournalError("--checked、--unchecked 和 --reviewed-ref 需要与 --verify 一起使用。")
    if not verify:
        return None
    if not (checked or args.evidence):
        raise JournalError("--verify 需要至少提供 --checked 抽查项或 --evidence 证据锚点。")
    if verify == "partial" and not unchecked:
        raise JournalError("--verify partial 必须用 --unchecked 写明尚未验证的残余范围。")
    if verify == "rejected" and not (unchecked or args.counterexample or note_text.strip()):
        raise JournalError("--verify rejected 需要用 --unchecked、--counterexample 或正文说明驳回原因。")
    if reviewed_ref:
        entry_by_ref(entries, reviewed_ref)
    elif entries and not (args.judgment or args.issue_judgment):
        judgments = current_judgments(entries, args.target or current_target(entries))
        if len(judgments) > 1:
            raise JournalError("当前有多条判断，请用 --reviewed-ref 指明实际审过的记录。")
        reviewed = judgments[0] if judgments else next(entry for entry in reversed(entries) if entry.is_reference_record)
        reviewed_ref = reviewed.ref
    payload: dict = {"verdict": verify, "reviewed_ref": reviewed_ref}
    if checked:
        payload["checked"] = checked
    if unchecked:
        payload["unchecked"] = unchecked
    return payload


def _load_for_write(args, creating: bool) -> list[Entry]:
    project_id = args.project_id
    prefix = args.prefix

    if prefix is not None:
        if not args.create or args.issue or args.feedback_for:
            raise JournalError("--prefix 仅可在省略 Issue ID 且使用 --create 自动取号时指定。")
        if not PREFIX_RE.fullmatch(prefix):
            raise JournalError(f"无效前缀 {prefix!r}，需以大写字母开头，仅含大写字母和数字，例如 UPX0。")
    if args.force and not args.create:
        raise JournalError("--force 只用于 --create 跳过重复标题拦截。")

    if not creating and not args.issue and args.expect:
        args.issue = reference_issue(args.expect)
    if not args.issue and not creating:
        raise JournalError("record 需要 Issue ID。新建可用 --create（可配合 --prefix）或 --feedback-for 自动取号。")
    if creating and args.expect:
        raise JournalError("新建不能与 --expect 合用。")

    entries = read_issue(args.root, args.issue) if args.issue else []
    if creating and entries:
        raise JournalError(f"{args.issue} 已存在，新建已拒绝。")
    if not creating and not entries:
        raise JournalError(f"找不到 Issue {args.issue}。如需新建，使用 --create --title。")

    if not creating:
        if not args.expect:
            if args.rename:
                raise JournalError("改名需要 --expect <当前版本>。")
            expected_now = display_ref(project_id, entries[-1].ref)
            raise JournalError(f"修改已有 Issue {args.issue} 需要 --expect {expected_now}。请先读 brief 确认当前版本。")
        if entries[-1].ref != args.expect:
            actual = display_ref(project_id, entries[-1].ref)
            raise JournalError(
                f"版本冲突：期望 {display_ref(project_id, args.expect)}，当前 {actual}。重新读 brief 后再提交。"
            )
        require_unarchived(args.issue, entries)

    if creating and not args.title:
        raise JournalError("新建需要 --title。")
    if args.title and not creating:
        raise JournalError("--title 只用于新建。修改已有 Issue 标题请用 --rename <新标题> --expect <当前版本>。")

    if args.feedback_for:
        if args.issue and not args.issue.startswith("F-"):
            raise JournalError("--feedback-for 只用于创建 F-* 工单。")
        if not read_issue(args.root, args.feedback_for):
            raise JournalError(f"找不到反馈关联的 Issue {args.feedback_for}。")

    return entries


def _reject_duplicate_title(args) -> None:
    similar = find_similar_issues(args.root, args.title)
    if similar:
        lines = "\n".join(
            f"- {display_ref(args.project_id, issue)} [{status}] {title}"
            for issue, status, title, _ in similar[:5]
        )
        raise JournalError(
            f"检测到疑似重复的已有 Issue：\n{lines}\n"
            "如确认非重复，请加 --force 重新提交；若应追加到已有单，请改用 --expect。"
        )


def _write_operation(args, entries: list[Entry]) -> None:
    project_id = args.project_id
    allowed = {"command", "root", "project_id", "issue", "expect", "rename", "snapshot",
               "tag", "on", "chain", "undo", "reason"}
    if any(value for key, value in vars(args).items() if key not in allowed):
        raise JournalError("改名、快照、打标、撤回须单独提交。")
    if args.rename:
        with project_lock(args.root, "titles", wait=True):
            append_entry(args.root, args.issue, entries, {"kind": "note", "title": args.rename}, project_id=project_id)
        return
    if args.snapshot is not None:
        # `--snapshot` without a value parses to True and gets an automatic name.
        name = _auto_snapshot_name(entries) if args.snapshot is True else args.snapshot
        if any(entry.kind == "snapshot" and entry.data["name"] == name for entry in entries):
            raise JournalError(f"快照 {name!r} 已存在。")
        append_entry(
            args.root,
            args.issue,
            entries,
            snapshot_data(args.root, entries, name),
            project_id=project_id,
        )
        if args.snapshot is True:
            print(f"快照名：{name}（brief --at {name} 可回看）")
        return
    if args.tag:
        on = args.on or args.issue
        targets = tag_targets(entries, args.issue, on, args.chain)
        operation = append_entry(
            args.root,
            args.issue,
            entries,
            {"kind": "tag", "label": args.tag, "on": on, "chain": args.chain, "targets": targets},
            project_id=project_id,
        )
        print(f"操作 ID：{display_ref(project_id, operation)}（--undo {operation}）")
        print("已打标：" + ", ".join(targets))
        return
    if args.undo:
        if not any(entry.kind == "tag" and entry.ref == args.undo for entry in entries):
            raise JournalError(f"找不到本 Issue 的打标操作 {args.undo!r}。")
        for entry in entries:
            if entry.kind == "undo" and entry.data["operation"] == args.undo:
                print(f"{display_ref(project_id, entry.ref)}  已撤回 {display_ref(project_id, args.undo)}")
                return
        if not args.reason:
            raise JournalError("撤回需要 --reason。")
        append_entry(
            args.root,
            args.issue,
            entries,
            {"kind": "undo", "operation": args.undo, "reason": args.reason},
            project_id=project_id,
        )
        return


def _validate_refs(args, entries: list[Entry]) -> None:
    referenced = {args.issue: entries}
    for ref in args.ref:
        issue = reference_issue(ref)
        if issue not in referenced:
            referenced[issue] = read_issue(args.root, issue)
        if issue == args.issue:
            entry_by_ref(entries, ref)
        elif not any(entry.ref == ref and entry.is_reference_record for entry in referenced[issue]):
            raise JournalError(f"找不到引用的普通记录 {ref!r}。")


def _build_note(args, entries: list[Entry], creating: bool) -> tuple[dict, str]:
    fields = (
        "title", "target", "build", "focus", "issue_judgment", "judgment", "counterexample",
        "attempt", "next", "decision", "mapping", "status", "feedback_for", "recheck_of",
    )
    note_fields = {key: getattr(args, key) for key in fields if getattr(args, key)}
    if len(args.attempt) == 1:
        note_fields["attempt"] = args.attempt[0]

    duplicate_of, superseded_by = args.duplicate_of, args.superseded_by
    blocked_by = _unique_preserve(args.blocked_by)
    unblock = _unique_preserve(args.unblock)
    clear_relation = _unique_preserve(args.clear_relation)
    if args.decision and not args.next:
        raise JournalError("--decision 需要与 --next 一起填写。")
    if args.focus and not args.target:
        raise JournalError("--focus 需要明确的 --target。")
    if (args.judgment or args.counterexample or args.mapping) and not (args.target and args.evidence):
        raise JournalError("--judgment、--counterexample、--mapping 需要同时提供 --target 和 --evidence。")

    if clear_relation:
        if creating:
            raise JournalError("--clear-relation 只用于已有 Issue。")
        _validate_clear_relation(entries, args, clear_relation)
    for dep in blocked_by:
        _validate_relation_target(args.root, args.issue, dep, "--blocked-by")
    for dep in unblock:
        _validate_relation_target(args.root, args.issue, dep, "--unblock")

    _validate_refs(args, entries)
    note = read_note_file(args.note) if args.note is not None else args.text or ""
    if args.recheck_of:
        if latest_field(entries, "status") != "closed" or args.status not in ("open", "active"):
            raise JournalError("--recheck-of 用于将 closed 工单重开为 open 或 active。")
        entry_by_ref(entries, args.recheck_of)
        if not (note.strip() or args.next or args.counterexample or args.issue_judgment):
            raise JournalError("--recheck-of 需要正文、下一步、反例或 Issue 级判断说明重开原因。")
    verification_payload = _build_verification_payload(args, note, entries)

    is_feedback_create = creating and (bool(args.feedback_for) or args.prefix == "F" or (args.issue or "").startswith("F-"))
    if is_feedback_create and not note.strip():
        raise JournalError("反馈工单需要 --text 或 --note，写清复现步骤、实际行为与期望行为。")
    intake = creating and not is_feedback_create
    active_target = current_target(entries)
    target = args.target or active_target
    has_asset_args = args.asset_query or args.asset or args.no_asset_reason
    asset_review = (
        build_asset_review(args, args.build or build_for_target(entries, target) or target, intake=intake)
        if intake or has_asset_args else None
    )
    asset_usage = build_asset_usage(args, entries, asset_review)
    dispatch_receipt = build_dispatch_receipt(args, entries, asset_usage)

    if args.status in ("paused", "closed") and not (
        note.strip() or args.next or args.judgment or args.issue_judgment
        or duplicate_of or superseded_by or verification_payload
    ):
        raise JournalError(f"切换到 {args.status} 时，请提供正文、判断、关系或下一步作为原因或恢复条件。")

    if args.target and active_target is None:
        note_fields["focus"] = True
    if target and not args.target and (args.build or args.attempt or args.next or asset_usage or args.no_asset_used_reason):
        note_fields["target"] = target

    optional = {
        "clear_relation": clear_relation, "duplicate_of": duplicate_of, "superseded_by": superseded_by,
        "blocked_by": blocked_by, "unblock": unblock, "verification": verification_payload,
        "value": _build_value_payload(args), "asset_review": asset_review, "asset_usage": asset_usage,
        "no_asset_used_reason": args.no_asset_used_reason,
    }
    data: dict = {"kind": "note", **note_fields}
    data.update((key, value) for key, value in optional.items() if value)
    data.update(dispatch_receipt or {})
    if args.evidence:
        data["evidence"] = _unique_preserve(args.evidence)
        excerpts = capture_excerpts(args.root, data["evidence"])
        if excerpts:
            data["evidence_excerpts"] = excerpts
    if args.ref:
        data["refs"] = _unique_preserve(args.ref)

    if not note.strip() and len(data) == 1:
        raise JournalError("没有内容可记录。内联正文请用 --text，文件请用 --note <UTF-8 Markdown 文件>。")
    return data, note


def record(args) -> None:
    creating = bool(args.create or args.feedback_for)
    entries = _load_for_write(args, creating)
    if (args.on or args.chain) and not args.tag:
        raise JournalError("--on 和 --chain 用于 --tag。")
    if args.reason and not args.undo:
        raise JournalError("reason（CLI --reason）只用于 undo（撤回标签）。普通说明请用 text（CLI --text）。")

    if args.rename or args.snapshot is not None or args.tag or args.undo:
        _write_operation(args, entries)
        return

    data, note = _build_note(args, entries, creating)
    # Keep the title check and publication in the same critical section, even across prefixes.
    with (project_lock(args.root, "titles", wait=True) if creating else nullcontext()):
        if args.create and not args.force:
            _reject_duplicate_title(args)
        with (project_lock(args.root, "relations") if args.duplicate_of or args.superseded_by else nullcontext()):
            if args.duplicate_of:
                _validate_redirect(args.root, args.issue, args.duplicate_of, "--duplicate-of")
            if args.superseded_by:
                _validate_redirect(args.root, args.issue, args.superseded_by, "--superseded-by")
            ref = _publish_note(args, entries, data, note)
    if args.status in ("paused", "closed"):
        _snapshot_hint(args.project_id, args.status, ref)


def _publish_note(args, entries, data, note):
    status = args.status or latest_field(entries, "status", "open")
    project_id = args.project_id
    if status in ("open", "active") and (args.status or args.duplicate_of or args.superseded_by):
        pending = Entry("", Path(), data, note, "")
        after = effective_relations([*entries, pending])
        for key, flag in (("duplicate_of", "重复指向"), ("superseded_by", "被取代于")):
            if after[key]:
                raise JournalError(
                    f"{args.issue or '新 Issue'} 仍有{flag} {after[key]}，不能处于 {status}。"
                    f"确认关系时请加 --status closed，关系已失效请在同一次提交加 --clear-relation {key}。"
                )

    if not args.issue:
        auto_prefix = "F" if args.feedback_for else (args.prefix or "R")
        _, ref = create_auto_entry(args.root, auto_prefix, data, note, project_id=project_id)
        return ref
    return append_entry(args.root, args.issue, entries, data, note, project_id=project_id)
