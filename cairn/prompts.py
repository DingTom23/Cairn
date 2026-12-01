"""Local dispatch drafts linked to Issue revisions."""

from datetime import datetime, timezone
import json
import re

from cairn.assets import asset_lines, issue_asset_choices, show_asset_usage
from cairn.errors import JournalError
from cairn.models import RECORD_REF, current_target, latest_field
from cairn.store import _publish_file, display_ref, read_issue, reference_issue


TEMPLATE_NAME = re.compile(r"[a-z][a-z0-9-]*")
PROMPT_FILE = re.compile(r"[0-9]{6,}\.md")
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
    except (ValueError, JournalError) as error:
        raise JournalError(f"提示词记录格式无效：{path.relative_to(root).as_posix()}") from error
    return data, body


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
    target = current_target(entries)
    title = latest_field(entries, "title")
    ref = entries[-1].ref
    lines = [
        _template(args.root, template),
        f"\n## 工单 {display_ref(project_id, args.issue)} {title}",
        f"- 生成依据 `{display_ref(project_id, ref)}`",
    ]
    if target:
        lines.append(f"- 目标范围 {target}")
    if args.from_ref:
        upstream = reference_issue(args.from_ref)
        upstream_entries = entries if upstream == args.issue else read_issue(args.root, upstream)
        upstream_entry = next((entry for entry in upstream_entries if entry.ref == args.from_ref), None)
        if upstream_entry is None:
            raise JournalError(f"找不到来源修订 {display_ref(project_id, args.from_ref)}。")
        upstream_title = latest_field(upstream_entries[:upstream_entries.index(upstream_entry) + 1], "title")
        lines.append(f"- 派生自 `{display_ref(project_id, args.from_ref)}` {upstream_title}")
    if latest_field(entries, "status", "open") != "closed":
        next_step = next((entry.data["next"] for entry in reversed(entries)
                          if "next" in entry.data and entry.data.get("target") in (None, target)), None)
        if next_step:
            lines.append(f"- 下一步 {next_step}")
    if args.instructions:
        lines.extend(("\n## 本次派发说明", args.instructions))
    choices = issue_asset_choices(entries)
    if choices:
        lines.append("\n## 可用资产")
    for choice in choices.values():
        lines.extend(asset_lines(args.root, choice["asset"], target, project_id=project_id))
        lines.append(f"  - 本单用途 {choice['purpose']}")
    show_asset_usage(entries, target, None, project_id, lines.append)
    return {"issue_ref": ref, "from_ref": args.from_ref, "template": template}, "\n".join(lines) + "\n"


def _prompt_summary(root, path, data, status, project_id):
    version = int(path.stem)
    ref = display_ref(project_id, data["issue_ref"])
    summary = f"提示词版本 {version} · 工单状态 {status} · 生成依据 `{ref}`"
    if parent := data.get("from_ref"):
        summary += f" · 派生自 `{display_ref(project_id, parent)}`"
    return summary + f" · `{path.relative_to(root).as_posix()}`"


def show_prompt_link(root, issue, status, project_id, emit):
    try:
        paths = _prompt_paths(root, issue)
        if paths:
            path = paths[-1]
            data, _ = _read_prompt(root, path, issue)
            emit("\n## 派发提示词")
            emit("- " + _prompt_summary(root, path, data, status, project_id))
    except (JournalError, OSError, UnicodeError) as error:
        emit(f"\n提示词不可用：{error}")


def prompt(args):
    project_id = getattr(args, "project_id", None)
    entries = read_issue(args.root, args.issue)
    if not entries:
        raise JournalError(f"找不到 Issue {args.issue}。")
    status = latest_field(entries, "status", "open")
    if not (args.save or args.preview):
        if args.template or args.from_ref or args.instructions or args.expect:
            raise JournalError("--template、--from-ref、--instructions 用于 --preview 或 --save。")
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
        print(_prompt_summary(args.root, path, data, status, project_id))
        print()
        print(body, end="")
        return

    current = entries[-1].ref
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
        header = json.dumps(data, ensure_ascii=False, indent=2)
        live_entries = read_issue(args.root, args.issue)
        if not live_entries or args.expect != live_entries[-1].ref:
            raise JournalError("Issue 在生成提示词期间发生变化。请先读最新 Brief。")
        try:
            _publish_file(args.root, path, f"---\n{header}\n---\n{body}".encode("utf-8"))
        except FileExistsError as error:
            raise JournalError("已有新提示词版本，请重新读取后再保存。") from error
        print("已保存 · " + _prompt_summary(args.root, path, data, status, project_id))
    print()
    print(body, end="")
