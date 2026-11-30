"""Local research journal. Run with `python research.py --help`."""

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import errno
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile

ISSUE_ID = re.compile(r"[A-Z][A-Z0-9]*-[0-9]+")
ROOT = Path(__file__).resolve().parent
STATUSES = ("open", "active", "paused", "closed")

# Load the sibling module explicitly. Python -I leaves the script directory off sys.path.
source_spec = spec_from_file_location("cairn_research_sources", ROOT / "research_sources.py")
research_sources = module_from_spec(source_spec)
sys.modules[source_spec.name] = research_sources
source_spec.loader.exec_module(research_sources)


class JournalError(ValueError):
    pass


@dataclass
class Entry:
    ref: str
    path: Path
    data: dict
    note: str
    digest: str

    @property
    def kind(self):
        return self.data["kind"]


def read_issue(root, issue):
    if not ISSUE_ID.fullmatch(issue):
        raise JournalError(f"无效的 Issue ID {issue!r}，示例 R-01。")
    directory = root / "research" / issue
    paths = [p for p in directory.glob("*.md") if re.fullmatch(r"[0-9]{6,}\.md", p.name)]
    paths.sort(key=lambda p: int(p.stem))
    entries = []
    for version, path in enumerate(paths, 1):
        ref = f"{issue}@{version}"
        if path.name != f"{version:06}.md":
            raise JournalError(f"{ref} 的记录缺失或编号不连续，检查 {path}。")
        raw = path.read_bytes().replace(b"\r\n", b"\n")
        text = raw.decode("utf-8")
        header, delimiter, note = text[4:].partition("\n---\n")
        try:
            data = json.loads(header) if text.startswith("---\n") and delimiter else None
            if not isinstance(data, dict) or data.get("kind") not in ("note", "snapshot", "tag", "undo"):
                raise ValueError("缺少有效的 kind")
        except ValueError as error:
            raise JournalError(f"{path} 的记录头无效：{error}") from error
        entries.append(Entry(ref, path, data, note, sha256(raw).hexdigest()))
    if entries and not entries[0].data.get("title"):
        raise JournalError(f"{issue} 的首条记录缺少标题。")
    return entries


def append_entry(root, args, entries, data, note=""):
    version = len(entries) + 1
    ref = f"{args.issue}@{version}"
    path = root / "research" / args.issue / f"{version:06}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {**data, "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    header = json.dumps(data, ensure_ascii=False, indent=2)
    # Publish a complete file at the next revision. A competing writer gets a conflict.
    with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as temporary:
        pending = Path(temporary.name)
    try:
        pending.write_bytes(f"---\n{header}\n---\n{note}".encode("utf-8"))
        try:
            os.link(pending, path)
        except FileExistsError as error:
            raise JournalError(f"{args.issue} 已有新记录，请重新读取 brief 后重试。") from error
        except OSError as error:
            # Windows reports ERROR_INVALID_FUNCTION or ERROR_NOT_SUPPORTED on some volumes.
            if getattr(error, "winerror", None) in (1, 50) or error.errno in (errno.ENOSYS, errno.ENOTSUP):
                raise JournalError(
                    f"记录目录 {path.parent} 无法创建硬链接。Cairn 发布记录需要支持硬链接的文件系统。"
                    f"请用 --root 指向支持硬链接的项目目录，例如 NTFS。系统错误：{error}"
                ) from error
            raise
    finally:
        pending.unlink(missing_ok=True)
    print(f"{display_ref(args, ref)}  {path.relative_to(root).as_posix()}")
    return ref


def current_target(entries):
    return next((entry.data["target"] for entry in reversed(entries) if entry.data.get("focus")), None)


def latest_field(entries, key, default=None):
    return next((entry.data[key] for entry in reversed(entries) if key in entry.data), default)


def issue_ids(root):
    return sorted(path.name for path in (root / "research").glob("*")
                  if path.is_dir() and ISSUE_ID.fullmatch(path.name))


def display_ref(args, ref):
    return f"{args.project_id}/{ref}" if args.project_id else ref


def snapshot_refs(entries):
    return {entry.ref: entry.digest for entry in entries if entry.kind != "snapshot"}


def snapshot_index(entries, name):
    for index, entry in enumerate(entries):
        if entry.kind == "snapshot" and entry.data["name"] == name:
            if entry.data["refs"] != snapshot_refs(entries[:index]):
                raise JournalError(f"快照 {name!r} 的引用与记录不符，检查被改动的 Markdown 文件。")
            return index
    raise JournalError(f"没有快照 {name!r}。")


def entry_by_ref(entries, ref):
    for entry in entries:
        if entry.ref == ref and entry.kind == "note":
            return entry
    raise JournalError(f"找不到本 Issue 的记录 {ref!r}。")


def tag_targets(entries, issue, on, chain):
    if on == issue and not chain:
        return [issue]
    root = entry_by_ref(entries, on)
    selected = {}
    stack = [root]
    while stack:
        entry = stack.pop()
        if entry.ref in selected:
            continue
        selected[entry.ref] = entry
        if chain:
            stack.extend(entry_by_ref(entries, ref) for ref in reversed(entry.data.get("refs", [])))
    return list(selected)


def record(args, entries):
    fields = ("title", "target", "focus", "issue_judgment", "judgment", "counterexample", "attempt", "next", "decision",
              "mapping", "status", "feedback_for")
    note_fields = {key: getattr(args, key) for key in fields if getattr(args, key)}
    if len(args.attempt) == 1:
        note_fields["attempt"] = args.attempt[0]
    creating = args.create or bool(args.feedback_for)
    if creating and args.expect:
        raise JournalError("新建不能与 --expect 合用。")
    if args.expect and (not entries or entries[-1].ref != args.expect):
        actual = display_ref(args, entries[-1].ref) if entries else "未创建"
        raise JournalError(f"版本冲突：期望 {display_ref(args, args.expect)}，当前 {actual}。重新读 brief 后再提交。")
    is_operation = bool(args.rename or args.snapshot or args.tag or args.undo)
    if is_operation and (note_fields or args.note or args.text or args.evidence or args.ref):
        raise JournalError("改名、快照、打标、撤回须单独提交。")
    if (args.on or args.chain) and not args.tag:
        raise JournalError("--on 和 --chain 用于 --tag。")
    if args.reason and not args.undo:
        raise JournalError("--reason 用于 --undo。")
    if creating and entries:
        raise JournalError(f"{args.issue} 已存在，新建已拒绝。")
    if not creating and not entries:
        raise JournalError(f"找不到 Issue {args.issue}。如需新建，使用 --create --title。")
    if creating and not args.title:
        raise JournalError("新建需要 --title。")
    if args.title and not creating:
        raise JournalError("--title 只用于新建。修改已有 Issue 标题请用 --rename <新标题> --expect <当前版本>。")
    if args.feedback_for:
        if entries or not args.issue.startswith("F-"):
            raise JournalError("--feedback-for 只用于创建 F-* 工单。")
        if not read_issue(args.root, args.feedback_for):
            raise JournalError(f"找不到反馈关联的 Issue {args.feedback_for}。")
    if args.rename:
        if not args.expect:
            raise JournalError("改名需要 --expect <当前版本>。")
        append_entry(args.root, args, entries, {"kind": "note", "title": args.rename})
        return
    if args.snapshot:
        if any(entry.kind == "snapshot" and entry.data["name"] == args.snapshot for entry in entries):
            raise JournalError(f"快照 {args.snapshot!r} 已存在。")
        append_entry(args.root, args, entries, {
            "kind": "snapshot", "name": args.snapshot, "refs": snapshot_refs(entries),
        })
        return
    if args.tag:
        on = args.on or args.issue
        targets = tag_targets(entries, args.issue, on, args.chain)
        operation = append_entry(args.root, args, entries, {
            "kind": "tag", "label": args.tag, "on": on, "chain": args.chain, "targets": targets,
        })
        print(f"操作 ID：{display_ref(args, operation)}（--undo {operation}）")
        print("已打标：" + ", ".join(targets))
        return
    if args.undo:
        if not any(entry.kind == "tag" and entry.ref == args.undo for entry in entries):
            raise JournalError(f"找不到本 Issue 的打标操作 {args.undo!r}。")
        for entry in entries:
            if entry.kind == "undo" and entry.data["operation"] == args.undo:
                print(f"{display_ref(args, entry.ref)}  已撤回 {display_ref(args, args.undo)}")
                return
        if not args.reason:
            raise JournalError("撤回需要 --reason。")
        append_entry(args.root, args, entries, {"kind": "undo", "operation": args.undo, "reason": args.reason})
        return
    if args.decision and not args.next:
        raise JournalError("--decision 需要与 --next 一起填写。")
    if args.focus and not args.target:
        raise JournalError("--focus 需要明确的 --target。")
    if (args.judgment or args.counterexample or args.mapping) and not (args.target and args.evidence):
        raise JournalError("--judgment、--counterexample、--mapping 需要同时提供 --target 和 --evidence。")
    for ref in args.ref:
        entry_by_ref(entries, ref)
    note = args.note.read_text(encoding="utf-8-sig") if args.note else args.text or ""
    if args.issue.startswith("F-") and not entries and not note.strip():
        raise JournalError("反馈工单需要 --text 或 --note，写清复现步骤、实际行为与期望行为。")
    if args.status in ("paused", "closed") and not (note.strip() or args.next or args.judgment or args.issue_judgment):
        raise JournalError(f"切换到 {args.status} 时，请提供正文、判断或下一步作为原因或恢复条件。")
    if not (note.strip() or note_fields or args.evidence or args.ref):
        raise JournalError("没有内容可记录。普通 Notes 用 --note <UTF-8 Markdown 文件>。")
    if args.target and current_target(entries) is None:
        note_fields["focus"] = True
    if (args.attempt or args.next) and not args.target:
        target = current_target(entries)
        if target:
            note_fields["target"] = target
    data = {"kind": "note", **note_fields}
    if args.evidence:
        data["evidence"] = list(dict.fromkeys(args.evidence))
        excerpts = research_sources.capture_excerpts(args.root, data["evidence"])
        if excerpts:
            data["evidence_excerpts"] = excerpts
    if args.ref:
        data["refs"] = list(dict.fromkeys(args.ref))
    append_entry(args.root, args, entries, data, note)


def active_tags(entries):
    undone = {entry.data["operation"] for entry in entries if entry.kind == "undo"}
    tags = {}
    for entry in entries:
        if entry.kind == "tag" and entry.ref not in undone:
            for ref in entry.data["targets"]:
                tags.setdefault(ref, {}).setdefault(entry.data["label"], []).append(entry.ref)
    return tags


def scope_label(entry, target):
    scope = entry.data.get("target")
    if not scope:
        return "Issue 通用"
    if scope == target:
        return scope
    return f"其他目标 {scope}"


def show_entry(root, entry, key, target, sourced, evidence):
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


def show_changes(entries, start, limit):
    fields = {"issue_judgment": "Issue 级判断", "judgment": "判断", "counterexample": "反例", "mapping": "对象映射", "next": "下一步",
              "decision": "决定条件", "status": "状态", "title": "标题"}
    changes = []
    target = current_target(entries[:start])
    for entry in entries[start:]:
        scope = entry.data.get("target")
        if entry.data.get("focus") and scope != target:
            changes.append(f"{entry.ref} 目标 {target or '未设定'} → {scope}")
            target = scope
        for key, label in fields.items():
            if key in entry.data:
                change_scope = "Issue 通用" if key == "issue_judgment" else scope or "Issue 通用"
                changes.append(f"{entry.ref} {label} [{change_scope}] {entry.data[key]}")
    for change in changes[-limit:]:
        print(f"- {change}")
    if len(changes) > limit:
        print(f"另有 {len(changes) - limit} 项更早的变化，可提高 --limit 查看。")
    if not changes:
        print("没有记录到判断、反例、目标、对象映射或下一步的变化。")


def brief(args, entries):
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
    rendered = {}
    locators = [loc for entry in notes for loc in entry.data.get("evidence", []) if loc.startswith("@")]
    legacy_sources = any(" (excerpt-sha256=" not in loc for loc in locators)
    sources = {}
    if legacy_sources or (args.check_evidence and locators):
        try:
            sources = research_sources.load_sources(args.root)
        except (research_sources.SourceError, OSError, UnicodeError) as error:
            if legacy_sources:
                raise
            print(f"research: 无法打开来源配置，将仅核验存档片段：{error}", file=sys.stderr)

    def evidence(locator, entry):
        key = (entry.ref, locator)
        if key not in rendered:
            excerpt = entry.data.get("evidence_excerpts", {}).get(locator)
            rendered[key] = research_sources.describe_evidence(locator, sources, args.check_evidence, excerpt)
        return rendered[key][0]

    print(f"# {display_ref(args, args.issue)} {title}")
    print(f"目标：{target or '未设定'} · {status} · 读到 {display_ref(args, entries[-1].ref)}")
    related = latest_field(entries, "feedback_for")
    if related:
        print(f"关联 Issue：{related}")
    if args.at:
        print(f"快照 `{args.at}`")

    sourced = set()
    if args.issue.startswith("F-"):
        print(f"\n## 反馈\n{entries[0].note.rstrip()}")
        for loc in entries[0].data.get("evidence", []):
            print(f"- 依据 {evidence(loc, entries[0])}")
    state_entry = next((entry for entry in notes if "status" in entry.data), None)
    if state_entry and not (args.issue.startswith("F-") and state_entry is entries[0]):
        if state_entry.note.strip():
            print(f"\n## 状态说明 ({state_entry.ref})\n{state_entry.note.rstrip()}")
        elif status in ("paused", "closed") and "issue_judgment" not in state_entry.data:
            reason = "judgment" if "judgment" in state_entry.data else "next"
            if reason in state_entry.data:
                print("\n## 状态说明")
                show_entry(args.root, state_entry, reason, target, sourced, evidence)
    issue_judgment = next((entry for entry in notes if "issue_judgment" in entry.data), None)
    if issue_judgment:
        print("\n## Issue 级判断")
        show_entry(args.root, issue_judgment, "issue_judgment", target, sourced, evidence)
    for heading, key, count in (
        ("当前目标判断" if issue_judgment else "当前判断", "judgment", 1), ("下一步", "next", 1),
        ("反例", "counterexample", 3), ("走过的弯路", "attempt", 3), ("对象映射", "mapping", 2),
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
            show_entry(args.root, entry, key, target, sourced, evidence)

    history = [(entry, key) for entry in notes if entry.data.get("target") not in (target, None)
               for key in ("judgment", "counterexample", "attempt", "mapping") if key in entry.data]
    if history:
        print("\n## 其他目标的记录")
        for entry, key in history[:3]:
            show_entry(args.root, entry, key, target, sourced, evidence)

    if start is not None:
        print(f"\n## 自 `{since}` 起改变判断或行动的记录")
        show_changes(entries, start, args.limit)
    elif not args.at:
        print("\n尚未保存交接快照。")

    tags = active_tags(entries)
    if tags:
        print("\n## 标签")
        for ref, labels in list(tags.items())[:args.limit]:
            for label, operations in labels.items():
                print(f"- {ref} `{label}` · {', '.join(operations)}")
        if len(tags) > args.limit:
            print("其余标签可用 find 检索。")
    return not args.check_evidence or all(ok for _, ok in rendered.values())


def queue(args):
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
            related = latest_field(entries, "feedback_for")
            link = f" · 关联 {related}" if related else ""
            title = latest_field(entries, "title")
            rows.append((priority, f"{display_ref(args, issue)} [{status}] {title}{link} · {display_ref(args, entries[-1].ref)}"))
    for _, row in sorted(rows, key=lambda item: item[0])[:args.limit]:
        print(row)
    if not rows:
        print("没有匹配的工单。")
    elif len(rows) > args.limit:
        print(f"另有 {len(rows) - args.limit} 条，可提高 --limit 查看。")


def find(args):
    query = args.query.casefold()
    if args.source:
        if args.issue or args.target:
            raise JournalError("外部笔记的范围由原文确认，--source 不能和 --issue 或 --target 合用。")
        return research_sources.find_notes(args.root, args.source, query, args.limit, pin=args.pin)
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
            values = (value for key, value in entry.data.items() if key not in ("kind", "at", "focus", "evidence_excerpts"))
            fields = [entry.ref, *labels]
            for value in values:
                if isinstance(value, list):
                    fields.extend(value)
                else:
                    fields.append(value)
            lines = [str(value) for value in fields] + entry.note.splitlines()
            match = next((line for line in lines if query in line.casefold()), None)
            if match is None:
                continue
            if shown == args.limit:
                print("还有匹配项，可提高 --limit 查看。")
                return True
            path = entry.path.relative_to(args.root).as_posix()
            print(f"{display_ref(args, entry.ref)} [{scope_label(entry, target)}] {path} · {match.strip()[:200]}")
            shown += 1
    if not shown:
        print("未找到匹配记录。")
    return True


def nonempty(value):
    if not value.strip():
        raise argparse.ArgumentTypeError("内容不能为空。")
    return value.strip()


def positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("需要正整数。")
    return number


def main(argv=None):
    parser = argparse.ArgumentParser(description="Cairn 本地研究日志")
    parser.add_argument("--root", type=Path, default=ROOT, help="项目目录，默认使用脚本所在目录")
    parser.add_argument("--project-id", help=argparse.SUPPRESS)
    commands = parser.add_subparsers(dest="command", required=True)

    read = commands.add_parser("brief", help="读工作队列或单个 Issue")
    read.add_argument("issue", nargs="?")
    read.add_argument("--since", type=nonempty, help="比较指定快照，默认比较最近一次")
    read.add_argument("--at", type=nonempty, help="读取指定快照时的 Brief")
    read.add_argument("--check-evidence", action="store_true", help="检查 Brief 显示的已登记外部证据")
    read.add_argument("--feedback", action="store_true", help="队列只列反馈工单")
    read.add_argument("--status", choices=(*STATUSES, "all"), help="过滤工作队列，默认 open 和 active")
    read.add_argument("--limit", type=positive, default=8, help="队列、变化或标签各自的展示上限")

    search = commands.add_parser("find", help="检索记录、Notes、引用和有效标签")
    search.add_argument("query", type=nonempty)
    search.add_argument("--issue")
    search.add_argument("--source", type=nonempty, help="只读搜索已登记的外部 Markdown 笔记")
    search.add_argument("--pin", action="store_true", help="让外部命中包含可传给 --evidence 的文件 SHA-256")
    search.add_argument("--target", type=nonempty, help="按样本或构建字符串过滤，可用版本号子串")
    search.add_argument("--limit", type=positive, default=20)

    pin = commands.add_parser("pin", help="按来源、文件与行号生成片段定位器")
    pin.add_argument("path", type=nonempty)
    pin.add_argument("lines", type=nonempty, help="行号或行范围，例如 42 或 42-45")
    pin.add_argument("--source", type=nonempty, required=True)

    write = commands.add_parser("record", help="追加 Markdown、快照、标签或标签撤回")
    write.add_argument("issue", nargs="?")
    body = write.add_mutually_exclusive_group()
    body.add_argument("--note", type=Path, help="UTF-8 Markdown 文件，允许 BOM")
    body.add_argument("--text", type=nonempty, help="直接追加短 Markdown 笔记")
    write.add_argument("--title", type=nonempty, help="新建 Issue 的标题")
    write.add_argument("--status", choices=STATUSES, help="设置 Issue 状态")
    write.add_argument("--expect", type=nonempty, help="仅在 Issue 仍为此版本时提交")
    write.add_argument("--feedback-for", type=nonempty, help="为此 Issue 创建反馈工单，可省略 F-* ID")
    write.add_argument("--target", type=nonempty, help="该条记录的具体样本或构建身份")
    write.add_argument("--focus", action="store_true", help="把 Issue 的当前目标切到 --target")
    write.add_argument("--issue-judgment", type=nonempty, help="整个 Issue 的判断，不受 target 切换影响")
    write.add_argument("--judgment", type=nonempty)
    write.add_argument("--counterexample", type=nonempty)
    write.add_argument("--attempt", type=nonempty, action="append", default=[], help="记一次尝试，可重复")
    write.add_argument("--next", type=nonempty)
    write.add_argument("--decision", type=nonempty, help="下一项检查的什么结果会改变什么决定")
    write.add_argument("--mapping", type=nonempty, help="实际使用的对象对应和适用边界")
    write.add_argument("--evidence", type=nonempty, action="append", default=[], help="原始文件、提交或样本定位器，可重复")
    write.add_argument("--ref", type=nonempty, action="append", default=[], help="本 Issue 的上游记录引用，可重复")
    operation = write.add_mutually_exclusive_group()
    operation.add_argument("--create", action="store_true", help="只新建，已有 ID 会报错，省略 ID 时分配 R-* ID")
    operation.add_argument("--rename", type=nonempty, help="显式修改已有 Issue 的标题，需要 --expect")
    operation.add_argument("--snapshot", type=nonempty, help="按名称保存当前引用及其 SHA-256")
    operation.add_argument("--tag", type=nonempty)
    operation.add_argument("--undo", type=nonempty, help="按操作引用撤回一次打标")
    write.add_argument("--on", type=nonempty, help="标签目标，默认 Issue 本身，或指定 ISSUE@版本")
    write.add_argument("--chain", action="store_true", help="从 --on 指定的记录沿 --ref 向上游打标")
    write.add_argument("--reason", type=nonempty, help="撤回理由")

    args = parser.parse_args(argv)
    args.root = args.root.resolve()
    try:
        if args.command == "pin":
            print(research_sources.pin_excerpt(args.root, args.source, args.path, args.lines))
            return 0
        if args.command == "find":
            return 0 if find(args) else 1
        if args.command == "record":
            if not args.issue:
                if not (args.feedback_for or args.create):
                    raise JournalError("record 需要 Issue ID。新建可用 --create 或 --feedback-for 自动取号。")
                prefix = "F-" if args.feedback_for else "R-"
                used = [int(issue[2:]) for issue in issue_ids(args.root) if issue.startswith(prefix)]
                args.issue = f"{prefix}{max(used, default=0) + 1:02}"
            record(args, read_issue(args.root, args.issue))
        elif not args.issue:
            if args.at or args.since or args.check_evidence:
                raise JournalError("--at、--since、--check-evidence 需要指定 Issue ID。")
            queue(args)
        else:
            if args.feedback or args.status:
                raise JournalError("--feedback 和 --status 用于工作队列，省略 Issue ID。")
            entries = read_issue(args.root, args.issue)
            if not entries:
                raise JournalError(f"找不到 Issue {args.issue}。")
            return 0 if brief(args, entries) else 1
    except (JournalError, research_sources.SourceError, OSError, UnicodeError) as error:
        print(f"research: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    sys.exit(main())
