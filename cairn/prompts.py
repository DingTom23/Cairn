"""Local dispatch drafts linked to Issue revisions."""

from datetime import datetime, timezone
from hashlib import sha256
import json
import re
import sys

from cairn.assets import asset_lines, issue_asset_choices, load_assets, show_asset_usage
from cairn.errors import JournalError
from cairn.models import RECORD_REF, build_for_target, current_target, latest_field, require_unarchived
from cairn.store import _publish_file, display_ref, read_issue, reference_issue, scan_issues


TEMPLATE_NAME = re.compile(r"[a-z][a-z0-9-]*")
PROMPT_FILE = re.compile(r"[0-9]{6,}\.md")
DISPATCH_STATUSES = ("draft", "ready", "dispatched", "in-flight", "done", "stale")
DEFAULT_TEMPLATE = (
    "先读关联 Issue 的 Brief，确认目标范围、关键反例和下一步。"
    "从已登记的资产和证据开始。汇报观察、证据、实际使用的资产或跳过原因，以及下一步。"
)


def _local_path(root, *parts):
    path = root.joinpath("prompts", *parts)
    if path.resolve() != path:
        raise JournalError("提示词路径必须保留在当前项目的 prompts 目录内。")
    return path


def _prompt_paths(root, issue):
    directory = _local_path(root, "issues", issue)
    return sorted((path for path in directory.glob("*.md") if PROMPT_FILE.fullmatch(path.name)),
                  key=lambda path: int(path.stem))


def _prompt_ref(path):
    return f"PROMPT-{path.parent.name}@{int(path.stem)}"


def _prompt_path(root, ref):
    match = RECORD_REF.fullmatch(ref.removeprefix("PROMPT-")) if ref.startswith("PROMPT-") else None
    if not match or len(match[2]) > 12:
        raise JournalError(f"无效的提示词引用 {ref!r}，示例 PROMPT-R-01@1。")
    return _local_path(root, "issues", match[1], f"{int(match[2]):06d}.md")


def _read_prompt(root, path, issue):
    text = _local_path(root, "issues", issue, path.name).read_text(encoding="utf-8")
    header, marker, body = text[4:].partition("\n---\n")
    try:
        data = json.loads(header) if text.startswith("---\n") and marker else None
        if not isinstance(data, dict) or not isinstance(data.get("template"), str):
            raise ValueError
        if not isinstance(data.get("issue_ref"), str) or reference_issue(data["issue_ref"]) != issue:
            raise ValueError
        if data.get("from_ref") is not None and (
            not isinstance(data["from_ref"], str) or not RECORD_REF.fullmatch(data["from_ref"])
        ):
            raise ValueError
        assets = data.get("assets_required", [])
        watched = data.get("watch_status", {})
        if not isinstance(assets, list) or any(not isinstance(ref, str) for ref in assets):
            raise ValueError
        if not isinstance(watched, dict) or any(not isinstance(value, str) for value in watched.values()):
            raise ValueError
    except (ValueError, JournalError) as error:
        raise JournalError(f"提示词记录格式无效：{path.relative_to(root).as_posix()}") from error
    return data, body


def _marker_path(root, path, status):
    return _local_path(root, "issues", path.parent.name, f"{path.stem}.{status}.json")


def _body_digest(body):
    return sha256(body.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")).hexdigest()


def _dispatch_outcomes(entries, ref):
    return {
        item["ref"]: item
        for entry in entries if entry.data.get("prompt_ref") == ref
        for item in entry.data.get("asset_usage", [])
    }


def _dispatch_state(root, path, entries):
    try:
        data = json.loads(_marker_path(root, path, "dispatched").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ("ready" if _marker_path(root, path, "ready").is_file() else "draft"), None
    except ValueError as error:
        raise JournalError(f"{_prompt_ref(path)} 的派发回执无效。") from error
    if not isinstance(data, dict) or not isinstance(data.get("recipient"), str) or not data["recipient"].strip():
        raise JournalError(f"{_prompt_ref(path)} 的派发回执缺少接收人。")
    ref = _prompt_ref(path)
    event = next((entry.data["dispatch_event"] for entry in reversed(entries)
                  if entry.data.get("prompt_ref") == ref and "dispatch_event" in entry.data), None)
    return ("done" if event == "done" else "in-flight" if event else "dispatched"), data["recipient"]


def _dispatch_scope(entries):
    target = current_target(entries)
    build = build_for_target(entries, target)
    next_step = None
    if latest_field(entries, "status", "open") != "closed":
        next_step = next((entry.data["next"] for entry in reversed(entries)
                          if "next" in entry.data and entry.data.get("target") in (None, target)), None)
    return target, build, next_step


def _prompt_validity(root, data, body, entries):
    stale, review = [], []
    if data.get("sha256") != _body_digest(body):
        stale.append("正文 SHA-256 已变化或尚未登记")
    basis = data["issue_ref"]
    current = entries[-1].ref if entries else None
    if basis != current:
        index = next((i for i, entry in enumerate(entries) if entry.ref == basis), None)
        if index is None:
            stale.append(f"生成依据 {basis} 不可用")
        else:
            old_target, old_build, old_next = _dispatch_scope(entries[:index + 1])
            target, build, next_step = _dispatch_scope(entries)
            for label, before, after in (("目标范围", old_target, target), ("构建", old_build, build)):
                if before != after:
                    stale.append(f"{label} {before or '未设定'} → {after or '未设定'}")
            if old_next != next_step:
                review.append(f"下一步已变化，请复核（{basis} → {current}）")
    for issue, expected in data.get("watch_status", {}).items():
        prerequisite = entries if issue == reference_issue(basis) else read_issue(root, issue)
        actual = latest_field(prerequisite, "status", "open") if prerequisite else "不可用"
        if actual != expected:
            stale.append(f"{issue} 状态 {expected} → {actual}")
    required = data.get("assets_required", [])
    if required:
        try:
            catalog = load_assets(root) or {}
        except (JournalError, OSError, UnicodeError):
            return [*stale, "资产目录不可用"], review
        newer = []
        for asset in required:
            family, _, version = asset.partition("@")
            if asset not in catalog:
                stale.append(f"资产 {asset} 不可用")
            if version.isdecimal() and any(
                ref.startswith(f"{family}@") and int(ref.rpartition("@")[2]) > int(version) for ref in catalog
            ):
                newer.append(asset)
        if newer:
            review.append("资产有新版待复核 " + "、".join(newer))
    return stale, review


def _dispatch_details(root, path, data, body, entries, project_id):
    state, recipient = _dispatch_state(root, path, entries)
    stale, review = _prompt_validity(root, data, body, entries)
    details = f" · `{display_ref(project_id, _prompt_ref(path))}` · 派发状态 {state}"
    if recipient:
        details += f" · 接收人 {recipient}"
        outcomes = _dispatch_outcomes(entries, _prompt_ref(path))
        required = data.get("assets_required", [])
        if required:
            details += f" · 资产回执 {sum(ref in outcomes for ref in required)}/{len(required)}"
    if stale:
        details += " · stale · " + "、".join(stale)
    if review:
        details += " · " + " · ".join(review)
    return details


def mark_prompt(args):
    path = _prompt_path(args.root, args.prompt_ref)
    issue = path.parent.name
    entries = read_issue(args.root, issue)
    if not entries or not path.is_file():
        raise JournalError(f"找不到关联工单或提示词 {args.prompt_ref}。")
    require_unarchived(issue, entries)
    if args.status == "dispatched" and not args.recipient:
        raise JournalError("标记 dispatched 时需要 --recipient。")
    if args.status == "ready" and args.recipient:
        raise JournalError("--recipient 用于 dispatched。")
    data, body = _read_prompt(args.root, path, issue)
    state, _ = _dispatch_state(args.root, path, entries)
    previous = "draft" if args.status == "ready" else "ready"
    if state != previous:
        raise JournalError(f"{args.prompt_ref} 当前为 {state}，标记 {args.status} 前需处于 {previous}。")
    stale, review = _prompt_validity(args.root, data, body, entries)
    if stale:
        raise JournalError("提示词已 stale，请重新核对并保存新版本：" + "、".join(stale))
    marker = _marker_path(args.root, path, args.status)
    receipt = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "recipient": args.recipient}
    try:
        _publish_file(args.root, marker, json.dumps(receipt, ensure_ascii=False).encode("utf-8"))
    except FileExistsError as error:
        raise JournalError("派发状态已更新，请重新读取提示词。") from error
    print(f"{display_ref(args.project_id, args.prompt_ref)} · {args.status}" +
          (f" · 接收人 {args.recipient}" if args.recipient else ""))
    for hint in review:
        print(hint)


def build_dispatch_receipt(args, entries, asset_usage):
    ref, event = args.prompt_ref, args.dispatch_event
    if not (ref or event):
        return None
    if not ref or not args.issue:
        raise JournalError("派发回执需要指定工单及 --prompt-ref。")
    path = _prompt_path(args.root, ref)
    if path.parent.name != args.issue:
        raise JournalError(f"{ref} 不属于工单 {args.issue}。")
    if not path.is_file():
        raise JournalError(f"找不到提示词 {ref}。")
    data, body = _read_prompt(args.root, path, args.issue)
    state, _ = _dispatch_state(args.root, path, entries)
    if state not in ("dispatched", "in-flight"):
        raise JournalError(f"{ref} 当前为 {state}，只有已派发或进行中的提示词可提交回执。")
    event = event or "started"
    if event == "done":
        outcomes = _dispatch_outcomes(entries, ref)
        outcomes.update((item["ref"], item) for item in asset_usage or [])
        required = data.get("assets_required", [])
        missing = [asset for asset in required if asset not in outcomes]
        if missing:
            raise JournalError(f"{ref} 缺少本次派发的资产回执：" + "、".join(missing)
                               + "。请用 --asset-usage 登记 used 或 skipped 及原因。")
        for asset in required:
            if outcomes[asset]["outcome"] == "skipped":
                print(f"{ref} 跳过资产 {asset} · {outcomes[asset]['reason']}", file=sys.stderr)
    stale, review = _prompt_validity(args.root, data, body, entries)
    if stale:
        print(f"{ref} 已 stale · " + "、".join(stale), file=sys.stderr)
    for hint in review:
        print(f"{ref} {hint}", file=sys.stderr)
    return {"prompt_ref": ref, "dispatch_event": event}


def _template(root, name):
    if not TEMPLATE_NAME.fullmatch(name):
        raise JournalError("提示词模板名需以小写字母开头，只使用小写字母、数字或连字符。")
    path = _local_path(root, "templates", f"{name}.md")
    try:
        instructions = path.read_text(encoding="utf-8-sig").strip()
    except FileNotFoundError as error:
        if name == "default":
            return DEFAULT_TEMPLATE
        raise JournalError(f"找不到提示词模板 {name!r}。") from error
    if not instructions:
        raise JournalError(f"提示词模板 {name!r} 为空。")
    return instructions


def _compose_prompt(args, entries):
    project_id = getattr(args, "project_id", None)
    template = args.template or "default"
    target, build, next_step = _dispatch_scope(entries)
    title = latest_field(entries, "title")
    ref = entries[-1].ref
    lines = [
        _template(args.root, template),
        f"\n## 工单 {display_ref(project_id, args.issue)} {title}",
        f"- 生成依据 `{display_ref(project_id, ref)}`",
    ]
    if target:
        lines.append(f"- 目标范围 {target}")
    if build:
        lines.append(f"- 构建 {build}")
    if args.from_ref:
        upstream = reference_issue(args.from_ref)
        upstream_entries = entries if upstream == args.issue else read_issue(args.root, upstream)
        upstream_entry = next((entry for entry in upstream_entries if entry.ref == args.from_ref), None)
        if upstream_entry is None:
            raise JournalError(f"找不到来源修订 {display_ref(project_id, args.from_ref)}。")
        upstream_title = latest_field(upstream_entries[:upstream_entries.index(upstream_entry) + 1], "title")
        lines.append(f"- 派生自 `{display_ref(project_id, args.from_ref)}` {upstream_title}")
    if next_step:
        lines.append(f"- 下一步 {next_step}")
    if args.instructions:
        lines.extend(("\n## 本次派发说明", args.instructions))
    choices = issue_asset_choices(entries)
    required = list(dict.fromkeys(args.assets_required or choices))
    for asset in required:
        if asset not in choices:
            raise JournalError(f"{asset} 尚未在本单声明，请先用 record --asset 登记。")
    watched = {}
    for issue in dict.fromkeys(args.watch_issue):
        prerequisite = entries if issue == args.issue else read_issue(args.root, issue)
        if not prerequisite:
            raise JournalError(f"找不到前提工单 {issue}。")
        watched[issue] = latest_field(prerequisite, "status", "open")
    if watched:
        lines.append("- 前提状态 " + "、".join(f"{display_ref(project_id, issue)} [{state}]" for issue, state in watched.items()))
    if choices:
        lines.append("\n## 可用资产")
    for choice in choices.values():
        lines.extend(asset_lines(args.root, choice["asset"], target, build=build, project_id=project_id))
        lines.append(f"  - 本单用途 {choice['purpose']}")
    if required:
        lines.append("- 需交代使用情况的资产 " + "、".join(required))
        lines.append("- 执行中可自行查找其他资产。交单时用 `assets`（CLI `--asset`）补登记，"
                     "并在同一条 `asset_usage` 回执里说明实际用法。")
    show_asset_usage(entries, target, None, project_id, lines.append)
    return {
        "issue_ref": ref, "from_ref": args.from_ref, "template": template,
        "assets_required": required, "watch_status": watched,
    }, "\n".join(lines) + "\n"


def _prompt_summary(root, path, data, status, project_id):
    version = int(path.stem)
    ref = display_ref(project_id, data["issue_ref"])
    summary = f"提示词版本 {version} · 工单状态 {status} · 生成依据 `{ref}`"
    if parent := data.get("from_ref"):
        summary += f" · 派生自 `{display_ref(project_id, parent)}`"
    return summary + f" · `{path.relative_to(root).as_posix()}`"


def show_prompt_link(root, issue, status, entries, project_id, emit):
    try:
        paths = _prompt_paths(root, issue)
        if paths:
            path = paths[-1]
            data, body = _read_prompt(root, path, issue)
            emit("\n## 派发提示词")
            emit("- " + _prompt_summary(root, path, data, status, project_id)
                 + _dispatch_details(root, path, data, body, entries, project_id))
    except (JournalError, OSError, UnicodeError) as error:
        emit(f"\n提示词不可用：{error}")


def _list_prompts(args, project_id):
    shown = 0
    for issue, entries in scan_issues(args.root):
        status = latest_field(entries, "status", "open")
        for path in reversed(_prompt_paths(args.root, issue)):
            data, body = _read_prompt(args.root, path, issue)
            state, _ = _dispatch_state(args.root, path, entries)
            if args.status == "stale":
                if not _prompt_validity(args.root, data, body, entries)[0]:
                    continue
            elif args.status and args.status != state:
                continue
            if shown == args.limit:
                print("还有提示词，可提高 --limit 查看。")
                return
            print(_prompt_summary(args.root, path, data, status, project_id)
                  + _dispatch_details(args.root, path, data, body, entries, project_id))
            shown += 1
    if not shown:
        print("没有匹配的派发提示词。")


def prompt(args):
    project_id = getattr(args, "project_id", None)
    configuration = args.template or args.from_ref or args.instructions or args.expect or args.assets_required or args.watch_issue
    if not args.issue:
        if args.save or args.preview or args.revision or configuration:
            raise JournalError("预览、保存或读取指定版本时需给出 Issue ID。")
        _list_prompts(args, project_id)
        return
    if args.status:
        raise JournalError("--status 用于提示词队列，省略 Issue ID。")
    entries = read_issue(args.root, args.issue)
    if not entries:
        raise JournalError(f"找不到 Issue {args.issue}。")
    status = latest_field(entries, "status", "open")
    if not (args.save or args.preview):
        if configuration:
            raise JournalError("提示词生成选项用于 --preview 或 --save。")
        paths = _prompt_paths(args.root, args.issue)
        if args.revision is not None:
            paths = [path for path in paths if int(path.stem) == args.revision]
            if not paths:
                raise JournalError(f"找不到 {args.issue} 的提示词版本 {args.revision}。")
        if not paths:
            print(f"{display_ref(project_id, args.issue)} [{status}] 尚未保存派发提示词，可用 --preview 预览。")
            return
        path = paths[-1]
        data, body = _read_prompt(args.root, path, args.issue)
        print(_prompt_summary(args.root, path, data, status, project_id)
              + _dispatch_details(args.root, path, data, body, entries, project_id))
        print()
        print(body, end="")
        return

    current = entries[-1].ref
    if args.save:
        require_unarchived(args.issue, entries)
    if args.save and args.expect != current:
        raise JournalError(f"保存提示词需要 --expect {display_ref(project_id, current)}。请先读最新 Brief。")
    if args.preview and args.expect:
        raise JournalError("--expect 用于 --save。")
    data, body = _compose_prompt(args, entries)
    if args.preview:
        print(f"{display_ref(project_id, args.issue)} [{status}] · 提示词预览")
    else:
        paths = _prompt_paths(args.root, args.issue)
        version = int(paths[-1].stem) + 1 if paths else 1
        path = _local_path(args.root, "issues", args.issue, f"{version:06d}.md")
        data["created_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        data["sha256"] = _body_digest(body)
        header = json.dumps(data, ensure_ascii=False, indent=2)
        live_entries = read_issue(args.root, args.issue)
        if not live_entries or args.expect != live_entries[-1].ref:
            raise JournalError("Issue 在生成提示词期间发生变化。请先读最新 Brief。")
        try:
            _publish_file(args.root, path, f"---\n{header}\n---\n{body}".encode("utf-8"))
        except FileExistsError as error:
            raise JournalError("已有新提示词版本，请重新读取后再保存。") from error
        print("已保存 · " + _prompt_summary(args.root, path, data, status, project_id)
              + _dispatch_details(args.root, path, data, body, entries, project_id))
    print()
    print(body, end="")
