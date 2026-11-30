"""Disk storage, atomic record publication, deduplication, and relation queries."""

from collections import defaultdict, deque
from datetime import datetime, timezone
from difflib import SequenceMatcher
import errno
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from cairn.errors import JournalError
from cairn.models import Entry, ISSUE_ID, PREFIX_RE, RECORD_REF, effective_relations, latest_field

_NORM_RE = re.compile(r"[\s\-_/:：，,。.;；()（）\[\]【】]+")


def display_ref(project_id: str | None, ref: str) -> str:
    return f"{project_id}/{ref}" if project_id else ref


def issue_ids(root: Path) -> list[str]:
    return sorted(
        path.name for path in (root / "research").glob("*")
        if path.is_dir() and ISSUE_ID.fullmatch(path.name)
    )


def read_issue(root: Path, issue: str) -> list[Entry]:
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


def next_issue_number(root: Path, prefix: str) -> int:
    if not PREFIX_RE.fullmatch(prefix):
        raise JournalError(f"无效前缀 {prefix!r}，需以大写字母开头，仅含大写字母和数字，例如 UPX0。")
    tag = f"{prefix}-"
    used = []
    for issue in issue_ids(root):
        if issue.startswith(tag):
            suffix = issue[len(tag):]
            if suffix.isdigit():
                used.append(int(suffix))
    return max(used, default=0) + 1


def next_issue_id(root: Path, prefix: str) -> str:
    return f"{prefix}-{next_issue_number(root, prefix):02}"


def _publish_file(root: Path, path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as temporary:
        pending = Path(temporary.name)
    try:
        pending.write_bytes(payload)
        try:
            os.link(pending, path)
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


def _format_entry_bytes(data: dict, note: str, ref: str) -> bytes:
    payload_data = {**data, "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    verification = data.get("verification")
    if verification and "reviewed_ref" in verification and verification["reviewed_ref"] is None:
        payload_data["verification"] = {**verification, "reviewed_ref": ref}
    header = json.dumps(payload_data, ensure_ascii=False, indent=2)
    return f"---\n{header}\n---\n{note}".encode("utf-8")


def append_entry(root: Path, issue: str, entries: list[Entry], data: dict, note: str = "", *, project_id: str | None = None) -> str:
    version = len(entries) + 1
    ref = f"{issue}@{version}"
    path = root / "research" / issue / f"{version:06}.md"
    payload = _format_entry_bytes(data, note, ref)
    try:
        _publish_file(root, path, payload)
    except FileExistsError as error:
        raise JournalError(f"{issue} 已有新记录，请重新读取 brief 后重试。") from error
    print(f"{display_ref(project_id, ref)}  {path.relative_to(root).as_posix()}")
    return ref


def create_auto_entry(
    root: Path,
    prefix: str,
    data: dict,
    note: str = "",
    *,
    project_id: str | None = None,
    max_retries: int = 100,
) -> tuple[str, str]:
    """Atomically allocate the next available `<prefix>-NN` ID and publish `000001.md`."""
    number = next_issue_number(root, prefix)
    for offset in range(max_retries):
        issue = f"{prefix}-{number + offset:02}"
        ref = f"{issue}@1"
        path = root / "research" / issue / "000001.md"
        if (root / "research" / issue).exists():
            continue
        try:
            _publish_file(root, path, _format_entry_bytes(data, note, ref))
        except FileExistsError:
            continue
        print(f"{display_ref(project_id, ref)}  {path.relative_to(root).as_posix()}")
        return issue, ref
    raise JournalError(f"前缀 {prefix} 自动取号重试 {max_retries} 次仍冲突，请稍后重试。")


def set_archived(root: Path, issue: str, expect: str, archived: bool) -> str:
    entries = read_issue(root, issue)
    if not entries:
        raise JournalError(f"找不到 Issue {issue}。")
    if entries[-1].ref != expect:
        raise JournalError(f"版本冲突：期望 {expect}，当前 {entries[-1].ref}。请刷新后重试。")
    if latest_field(entries, "archived", False) == archived:
        return entries[-1].ref
    return append_entry(root, issue, entries, {"kind": "note", "archived": archived})


def snapshot_refs(entries: list[Entry]) -> dict[str, str]:
    return {entry.ref: entry.digest for entry in entries if entry.kind != "snapshot"}


def snapshot_index(entries: list[Entry], name: str) -> int:
    for index, entry in enumerate(entries):
        if entry.kind == "snapshot" and entry.data["name"] == name:
            if entry.data["refs"] != snapshot_refs(entries[:index]):
                raise JournalError(f"快照 {name!r} 的引用与记录不符，检查被改动的 Markdown 文件。")
            return index
    raise JournalError(f"没有快照 {name!r}。")


def entry_by_ref(entries: list[Entry], ref: str) -> Entry:
    for entry in entries:
        if entry.ref == ref and entry.is_reference_record:
            return entry
    raise JournalError(f"找不到本 Issue 的记录 {ref!r}。")


def reference_issue(ref: str) -> str:
    match = RECORD_REF.fullmatch(ref)
    if not match:
        raise JournalError(f"{ref!r} 需要记录引用 ISSUE@版本，例如 R-01@2。版本必须固定。")
    return match[1]


def reference_updates(entries: list[Entry], ref: str) -> list[tuple[str, str]]:
    """Give the newest later judgment in each exact scope of a pinned record."""
    pinned = entry_by_ref(entries, ref)
    later = entries[entries.index(pinned) + 1:]
    target = pinned.data.get("target")
    updates = []
    for field, label in (("issue_judgment", "Issue 级"), ("judgment", target or "无目标判断")):
        if field not in pinned.data:
            continue
        newest = next((
            entry for entry in reversed(later) if field in entry.data
            and (field == "issue_judgment" or entry.data.get("target") == target)
        ), None)
        if newest:
            updates.append((newest.ref, label))
    return updates


def effective_refs(entries) -> dict[str, list[str]]:
    refs = {}
    for entry in entries:
        if entry.is_reference_record:
            refs[entry.ref] = entry.data.get("refs", [])
        elif "ref_repair" in entry.data:
            repair = entry.data["ref_repair"]
            if repair["target"] in refs:
                refs[repair["target"]] = repair["after_refs"]
    return refs


def reference_edges(entries):
    """Yield (upstream, downstream) for explicit refs between existing note revisions."""
    entries = list(entries)
    refs = effective_refs(entries)
    notes = {entry.ref: entry for entry in entries if entry.is_reference_record}
    for entry in notes.values():
        for ref in dict.fromkeys(refs[entry.ref]):
            if ref in notes:
                yield notes[ref], entry


def downstream_parents(edges, origin: str) -> dict[str, str | None]:
    """Map descendants to their predecessor on a shortest path from origin."""
    children = defaultdict(list)
    for upstream, downstream in edges:
        children[upstream.ref].append(downstream.ref)
    parents: dict[str, str | None] = {origin: None}
    pending = deque([origin])
    while pending:
        parent = pending.popleft()
        for child in children[parent]:
            if child not in parents:
                parents[child] = parent
                pending.append(child)
    return parents


def tag_targets(entries: list[Entry], issue: str, on: str, chain: bool) -> list[str]:
    if on == issue and not chain:
        return [issue]
    root = entry_by_ref(entries, on)
    refs = effective_refs(entries)
    selected = {}
    stack = [root]
    while stack:
        entry = stack.pop()
        if entry.ref in selected:
            continue
        selected[entry.ref] = entry
        if chain:
            stack.extend(
                entry_by_ref(entries, ref) for ref in reversed(refs[entry.ref])
                if ref.partition("@")[0] == issue
            )
    return list(selected)


def _normalize_title(text: str) -> str:
    return _NORM_RE.sub("", text.casefold())


def _bigram_jaccard(left: str, right: str) -> float:
    if len(left) < 2 or len(right) < 2:
        return 0.0
    left_set = {left[i:i + 2] for i in range(len(left) - 1)}
    right_set = {right[i:i + 2] for i in range(len(right) - 1)}
    union = left_set | right_set
    return len(left_set & right_set) / len(union) if union else 0.0


def find_similar_issues(root: Path, title: str, threshold: float = 0.75) -> list[tuple[str, str, str, float]]:
    """Return `(issue, status, existing_title, score)` for existing issues with similar titles."""
    norm_new = _normalize_title(title)
    if not norm_new:
        return []
    matches: list[tuple[str, str, str, float]] = []
    for issue in issue_ids(root):
        entries = read_issue(root, issue)
        if not entries:
            continue
        existing_title = latest_field(entries, "title", "")
        norm_old = _normalize_title(existing_title)
        if not norm_old:
            continue
        if norm_new == norm_old:
            score = 1.0
        elif min(len(norm_new), len(norm_old)) >= 6:
            ratio = SequenceMatcher(None, norm_new, norm_old).ratio()
            jaccard = _bigram_jaccard(norm_new, norm_old)
            score = max(ratio, jaccard)
        else:
            score = 0.0
        if score >= threshold:
            status = latest_field(entries, "status", "open")
            matches.append((issue, status, existing_title, score))
    matches.sort(key=lambda item: (-item[3], item[0]))
    return matches


def reverse_relations(root: Path, target_issue: str) -> dict[str, list[tuple[str, str]]]:
    """Scan sibling issues to find reverse duplicate, supersede, and blocking edges."""
    result: dict[str, list[tuple[str, str]]] = {
        "unblocks": [],
        "duplicated_by": [],
        "supersedes": [],
    }
    for issue in issue_ids(root):
        if issue == target_issue:
            continue
        entries = read_issue(root, issue)
        if not entries:
            continue
        status = latest_field(entries, "status", "open")
        rel = effective_relations(entries)
        if rel["duplicate_of"] == target_issue:
            result["duplicated_by"].append((issue, status))
        if rel["superseded_by"] == target_issue:
            result["supersedes"].append((issue, status))
        if target_issue in rel["blocked_by"]:
            result["unblocks"].append((issue, status))
    return result
