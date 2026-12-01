"""Validation and write logic for Cairn journal records."""

from datetime import datetime
from pathlib import Path

from cairn.assets import build_asset_review, build_asset_usage
from cairn.errors import JournalError
from cairn.models import PREFIX_RE, Entry, build_for_target, current_judgments, current_target, effective_relations, latest_field
from cairn.prompts import build_dispatch_receipt
from cairn.sources import capture_excerpts
from cairn.store import (
    append_entry,
    create_auto_entry,
    display_ref,
    entry_by_ref,
    find_similar_issues,
    read_issue,
    reference_issue,
    snapshot_refs,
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


def _validate_relation_target(root: Path, self_issue: str | None, target_issue: str, flag: str) -> None:
    if self_issue and target_issue == self_issue:
        raise JournalError(f"{flag} 不能指向当前 Issue 自身（{target_issue}）。")
    if not read_issue(root, target_issue):
        raise JournalError(f"{flag} 引用的 Issue {target_issue} 不存在。")


def _reject_relation_cycle(root: Path, self_issue: str | None, target_issue: str, key: str, flag: str) -> None:
    """Refuse a duplicate/supersede edge whose chain from the target leads back to this Issue."""
    if not self_issue:
        return
    chain = [target_issue]
    current = target_issue
    while True:
        following = effective_relations(read_issue(root, current))[key]
        if following is None or following in chain:
            return
        chain.append(following)
        if following == self_issue:
            path = " → ".join([self_issue, *chain])
            raise JournalError(
                f"{flag} 会形成循环：{path}。先在 {chain[-2]} 上用 --clear-relation {key} 清除旧关系"
                f"（需要它的 --expect），再提交本条。"
            )
        current = following


def _validate_clear_relation(entries: list[Entry], args, clear: list[str]) -> None:
    current = effective_relations(entries)
    for key in clear:
        if not current[key]:
            raise JournalError(f"当前没有生效的 {key}，无需清除。")
    if "duplicate_of" in clear and getattr(args, "duplicate_of", None):
        raise JournalError("改重复指向直接传新的 --duplicate-of；清除和设置不能同时提交。")
    if "superseded_by" in clear and getattr(args, "superseded_by", None):
        raise JournalError("改取代指向直接传新的 --superseded-by；清除和设置不能同时提交。")
    if "blocked_by" in clear and getattr(args, "unblock", None):
        raise JournalError("--clear-relation blocked_by 已清空全部阻塞，不需要再加 --unblock。")


def _auto_snapshot_name(entries: list[Entry]) -> str:
    return f"auto-{datetime.now().astimezone():%Y-%m-%d}-v{len(entries)}"


def _snapshot_hint(project_id: str | None, status: str, ref: str) -> None:
    print(
        f"提示：已切到 {status}。交接前建议保存快照：record --snapshot --expect {display_ref(project_id, ref)}"
        "（MCP 传 snapshot=true，省略名称会自动命名）。"
    )


def _build_value_payload(args) -> dict[str, str]:
    value: dict[str, str] = {}
    mapping = (
        ("hypothesis", getattr(args, "hypothesis_value", None)),
        ("expected", getattr(args, "expected_value", None)),
        ("finding", getattr(args, "finding_value", None)),
        ("info_gain", getattr(args, "info_gain", None)),
    )
    for key, val in mapping:
        if val is not None:
            value[key] = val
    return value


def _build_verification_payload(args, note_text: str, entries: list[Entry]) -> dict | None:
    verify = getattr(args, "verify", None)
    checked = _unique_preserve(getattr(args, "checked", []) or [])
    unchecked = getattr(args, "unchecked", None)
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


def record(args) -> None:
    project_id = getattr(args, "project_id", None)
    creating = bool(args.create or args.feedback_for)
    prefix = getattr(args, "prefix", None)
    force = bool(getattr(args, "force", False))

    if prefix is not None:
        if not args.create or args.issue or args.feedback_for:
            raise JournalError("--prefix 仅可在省略 Issue ID 且使用 --create 自动取号时指定。")
        if not PREFIX_RE.fullmatch(prefix):
            raise JournalError(f"无效前缀 {prefix!r}，需以大写字母开头，仅含大写字母和数字，例如 UPX0。")
    if force and not args.create:
        raise JournalError("--force 只用于 --create 跳过重复标题拦截。")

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
        if latest_field(entries, "archived", False):
            raise JournalError(f"{args.issue} 已归档，请在 WebUI 恢复后再写入。")

    if creating and not args.title:
        raise JournalError("新建需要 --title。")
    if args.title and not creating:
        raise JournalError("--title 只用于新建。修改已有 Issue 标题请用 --rename <新标题> --expect <当前版本>。")

    if args.feedback_for:
        if args.issue and not args.issue.startswith("F-"):
            raise JournalError("--feedback-for 只用于创建 F-* 工单。")
        if not read_issue(args.root, args.feedback_for):
            raise JournalError(f"找不到反馈关联的 Issue {args.feedback_for}。")

    if args.create and not force:
        similar = find_similar_issues(args.root, args.title)
        if similar:
            lines = "\n".join(
                f"- {display_ref(project_id, issue)} [{status}] {title}"
                for issue, status, title, _ in similar[:5]
            )
            raise JournalError(
                f"检测到疑似重复的已有 Issue：\n{lines}\n"
                "如确认非重复，请加 --force 重新提交；若应追加到已有单，请改用 --expect。"
            )

    fields = (
        "title", "target", "build", "focus", "issue_judgment", "judgment", "counterexample",
        "attempt", "next", "decision", "mapping", "status", "feedback_for", "recheck_of",
    )
    note_fields = {key: getattr(args, key) for key in fields if getattr(args, key)}
    if len(args.attempt) == 1:
        note_fields["attempt"] = args.attempt[0]

    duplicate_of = getattr(args, "duplicate_of", None)
    superseded_by = getattr(args, "superseded_by", None)
    blocked_by = _unique_preserve(getattr(args, "blocked_by", []) or [])
    unblock = _unique_preserve(getattr(args, "unblock", []) or [])
    clear_relation = _unique_preserve(getattr(args, "clear_relation", []) or [])
    has_relation_args = bool(duplicate_of or superseded_by or blocked_by or unblock or clear_relation)
    has_verify_args = bool(
        args.verify or args.checked or args.unchecked or args.reviewed_ref
    )
    has_asset_args = bool(args.asset_query or args.asset or args.no_asset_reason)
    has_asset_usage = bool(args.asset_usage or args.no_asset_used_reason)
    has_dispatch = bool(args.prompt_ref or args.dispatch_event)
    value_payload = _build_value_payload(args)

    is_operation = bool(args.rename or args.snapshot is not None or args.tag or args.undo)
    if is_operation and (
        note_fields or args.note is not None or args.text or args.evidence or args.ref
        or has_relation_args or has_verify_args or has_asset_args or has_asset_usage or has_dispatch or value_payload
    ):
        raise JournalError("改名、快照、打标、撤回须单独提交。")
    if (args.on or args.chain) and not args.tag:
        raise JournalError("--on 和 --chain 用于 --tag。")
    if args.reason and not args.undo:
        raise JournalError("reason（CLI --reason）只用于 undo（撤回标签）。普通说明请用 text（CLI --text）。")

    if args.rename:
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
            {"kind": "snapshot", "name": name, "refs": snapshot_refs(entries)},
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
    if duplicate_of:
        _validate_relation_target(args.root, args.issue, duplicate_of, "--duplicate-of")
        _reject_relation_cycle(args.root, args.issue, duplicate_of, "duplicate_of", "--duplicate-of")
    if superseded_by:
        _validate_relation_target(args.root, args.issue, superseded_by, "--superseded-by")
        _reject_relation_cycle(args.root, args.issue, superseded_by, "superseded_by", "--superseded-by")
    for dep in blocked_by:
        _validate_relation_target(args.root, args.issue, dep, "--blocked-by")
    for dep in unblock:
        _validate_relation_target(args.root, args.issue, dep, "--unblock")

    referenced = {args.issue: entries}
    for ref in args.ref:
        issue = reference_issue(ref)
        if issue not in referenced:
            referenced[issue] = read_issue(args.root, issue)
        if issue == args.issue:
            entry_by_ref(entries, ref)
        elif not any(entry.ref == ref and entry.is_reference_record for entry in referenced[issue]):
            raise JournalError(f"找不到引用的普通记录 {ref!r}。")

    note = read_note_file(args.note) if args.note is not None else args.text or ""
    if args.recheck_of:
        if latest_field(entries, "status") != "closed" or args.status not in ("open", "active"):
            raise JournalError("--recheck-of 用于将 closed 工单重开为 open 或 active。")
        entry_by_ref(entries, args.recheck_of)
        if not (note.strip() or args.next or args.counterexample or args.issue_judgment):
            raise JournalError("--recheck-of 需要正文、下一步、反例或 Issue 级判断说明重开原因。")
    verification_payload = _build_verification_payload(args, note, entries)

    is_feedback_create = bool(args.feedback_for) or (args.issue is not None and args.issue.startswith("F-") and not entries)
    if is_feedback_create and not note.strip():
        raise JournalError("反馈工单需要 --text 或 --note，写清复现步骤、实际行为与期望行为。")
    intake = creating and not is_feedback_create
    active_target = current_target(entries)
    target = args.target or active_target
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

    if not (
        note.strip() or note_fields or has_relation_args or verification_payload
        or value_payload or args.evidence or args.ref or asset_review or has_asset_usage or dispatch_receipt
    ):
        raise JournalError("没有内容可记录。内联正文请用 --text，文件请用 --note <UTF-8 Markdown 文件>。")

    if args.target and active_target is None:
        note_fields["focus"] = True
    if target and not args.target and (args.build or args.attempt or args.next or has_asset_usage):
        note_fields["target"] = target

    data: dict = {"kind": "note", **note_fields}
    if clear_relation:
        data["clear_relation"] = clear_relation
    if duplicate_of:
        data["duplicate_of"] = duplicate_of
    if superseded_by:
        data["superseded_by"] = superseded_by
    if blocked_by:
        data["blocked_by"] = blocked_by
    if unblock:
        data["unblock"] = unblock
    if verification_payload:
        data["verification"] = verification_payload
    if value_payload:
        data["value"] = value_payload
    if asset_review:
        data["asset_review"] = asset_review
    if asset_usage:
        data["asset_usage"] = asset_usage
    if args.no_asset_used_reason:
        data["no_asset_used_reason"] = args.no_asset_used_reason
    if dispatch_receipt:
        data.update(dispatch_receipt)
    if args.evidence:
        data["evidence"] = _unique_preserve(args.evidence)
        excerpts = capture_excerpts(args.root, data["evidence"])
        if excerpts:
            data["evidence_excerpts"] = excerpts
    if args.ref:
        data["refs"] = _unique_preserve(args.ref)

    if args.status in ("open", "active"):
        pending = Entry("", Path(), data, note, "")
        after = effective_relations([*entries, pending])
        for key, flag in (("duplicate_of", "重复指向"), ("superseded_by", "被取代于")):
            if after[key]:
                raise JournalError(
                    f"{args.issue or '新 Issue'} 仍有{flag} {after[key]}，不能处于 {args.status}。"
                    f"关系已失效请在同一次提交加 --clear-relation {key}。"
                )

    if not args.issue:
        auto_prefix = "F" if args.feedback_for else (prefix or "R")
        _, ref = create_auto_entry(args.root, auto_prefix, data, note, project_id=project_id)
    else:
        ref = append_entry(args.root, args.issue, entries, data, note, project_id=project_id)
    if args.status in ("paused", "closed"):
        _snapshot_hint(project_id, args.status, ref)
