"""Disk storage, atomic record publication, deduplication, and relation queries."""

from collections import defaultdict, deque
from contextlib import contextmanager
from datetime import datetime, timezone
from difflib import SequenceMatcher
import errno
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile

from cairn.errors import JournalError
from cairn.models import Entry, IssueState, ISSUE_ID, PREFIX_RE, RECORD_REF, effective_relations, latest_field

_NORM_RE = re.compile(r"[\s\-_/:：，,。.;；()（）\[\]【】]+")


def display_ref(project_id: str | None, ref: str) -> str:
    return f"{project_id}/{ref}" if project_id else ref


def issue_ids(root: Path) -> list[str]:
    try:
        stream = os.scandir(root / "research")
    except FileNotFoundError:
        return []
    with stream:
        return sorted(item.name for item in stream if ISSUE_ID.fullmatch(item.name) and item.is_dir())


def _record_files(root: Path, issue: str):
    if not ISSUE_ID.fullmatch(issue):
        raise JournalError(f"无效的 Issue ID {issue!r}，示例 R-01。")
    try:
        stream = os.scandir(root / "research" / issue)
    except FileNotFoundError:
        return []
    with stream:
        files = [item for item in stream if re.fullmatch(r"[0-9]{6,}\.md", item.name)]
    return sorted(files, key=lambda item: int(item.name[:-3]))


def read_issue(root: Path, issue: str) -> list[Entry]:
    return _read_entries(issue, (Path(item.path) for item in _record_files(root, issue)))


def _read_entries(issue, paths, *, summary=False):
    entries = []
    for version, path in enumerate(paths, 1):
        ref = f"{issue}@{version}"
        if path.name != f"{version:06}.md":
            raise JournalError(f"{ref} 的记录缺失或编号不连续，检查 {path}。")
        raw = path.read_bytes().replace(b"\r\n", b"\n")
        try:
            text = raw.decode("utf-8")
            header, delimiter, note = text[4:].partition("\n---\n")
            data = json.loads(header) if text.startswith("---\n") and delimiter else None
            if not isinstance(data, dict) or data.get("kind") not in ("note", "snapshot", "tag", "undo"):
                raise ValueError("缺少有效的 kind")
            _validate_header(data)
        except (ValueError, RecursionError) as error:
            raise JournalError(f"{path} 的记录无效：{error}") from error
        if summary:
            entries.append(Entry(ref, path, data, "", ""))
        else:
            entries.append(Entry(ref, path, data, note, sha256(raw).hexdigest()))
    if entries and not entries[0].data.get("title"):
        raise JournalError(f"{issue} 的首条记录缺少标题。")
    return entries


def _validate_header(data):
    for key in ("title", "status", "target", "duplicate_of", "superseded_by", "feedback_for",
                "name", "label", "operation", "judgment", "issue_judgment", "counterexample", "next"):
        if key in data and not isinstance(data[key], str):
            raise ValueError(f"{key} 应为字符串")
    arrays = ("blocked_by", "unblock", "clear_relation", "evidence", "targets")
    if data["kind"] == "note":
        arrays += ("refs",)
    for key in arrays:
        if key in data and (not isinstance(data[key], list) or not all(isinstance(v, str) for v in data[key])):
            raise ValueError(f"{key} 应为字符串数组")
    required = {"snapshot": ("name", "refs"), "tag": ("label", "targets"), "undo": ("operation",)}
    for key in required.get(data["kind"], ()):
        if key not in data:
            raise ValueError(f"缺少 {key}")
    if data.get("focus") and not data.get("target"):
        raise ValueError("focus 缺少 target")
    if "verification" in data:
        review = data["verification"]
        if not isinstance(review, dict) or not isinstance(review.get("verdict"), str):
            raise ValueError("缺少有效的 verification.verdict")
    values = data.get("value", {})
    if not isinstance(values, dict) or any(not isinstance(v, str) for v in values.values()):
        raise ValueError("value 应为字符串值组成的对象")
    if "ref_repair" in data:
        repair = data["ref_repair"]
        if not isinstance(repair, dict) or not isinstance(repair.get("target"), str):
            raise ValueError("引用修复缺少有效的 target")
        refs = repair.get("after_refs")
        if not isinstance(refs, list) or not all(isinstance(ref, str) for ref in refs):
            raise ValueError("引用修复缺少有效的 after_refs")


@lru_cache(maxsize=2048)
def _cached_state(directory, signature):
    # Only cache derived project summaries. Direct reads and snapshot hashes always use disk.
    paths = (directory / name for name, *_ in signature)
    return IssueState.from_entries(_read_entries(directory.name, paths, summary=True))


def read_state(root: Path, issue: str) -> IssueState | None:
    files = _record_files(root, issue)
    if not files:
        return None
    signature = []
    for item in files:
        info = item.stat()
        signature.append((item.name, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
    return _cached_state(root / "research" / issue, tuple(signature))


def scan_issues(root, *, ids=None, load=read_issue, warn=None, required=None):
    """Best-effort only for project views. Never skip errors in a targeted read or write."""
    for issue in issue_ids(root) if ids is None else ids:
        try:
            result = load(root, issue)
        except (JournalError, OSError, UnicodeError) as error:
            if issue == required:
                raise
            message = f"结果不完整，跳过 {issue}：{error}"
            if warn is None:
                print(message, file=sys.stderr)
            else:
                warn(message)
            continue
        if result:
            yield issue, result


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


@contextmanager
def project_lock(root: Path, name: str, *, wait=False):
    """Serialize checks and writes that span multiple Issue histories."""
    path = root / "research" / f".{name}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise JournalError(f"无法取得项目锁 {name}，请稍后重试：{error}") from error
        yield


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


def snapshot_data(root: Path, entries: list[Entry], name: str) -> dict:
    data = {"kind": "snapshot", "name": name, "refs": snapshot_refs(entries)}
    rel = effective_relations(entries)
    targets = [rel["duplicate_of"], rel["superseded_by"], *rel["blocked_by"]]
    statuses = {}
    for issue in dict.fromkeys(targets):
        if not issue:
            continue
        try:
            related = read_issue(root, issue)
        except (JournalError, OSError, UnicodeError):
            related = []
        statuses[issue] = latest_field(related, "status", "open") if related else "不可用"
    if statuses:
        data["relation_statuses"] = statuses
    return data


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
        state = read_state(root, issue)
        if not state:
            continue
        existing_title = state.title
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
            matches.append((issue, state.status, existing_title, score))
    matches.sort(key=lambda item: (-item[3], item[0]))
    return matches


def relation_index(target_issue: str, states):
    """Collect sibling statuses and reverse edges in one pass."""
    statuses = {}
    result: dict[str, list[tuple[str, str]]] = {
        "unblocks": [],
        "duplicated_by": [],
        "supersedes": [],
    }
    for issue, state in states:
        if issue == target_issue:
            continue
        status = state.status
        statuses[issue] = status
        rel = state.relations
        if rel["duplicate_of"] == target_issue:
            result["duplicated_by"].append((issue, status))
        if rel["superseded_by"] == target_issue:
            result["supersedes"].append((issue, status))
        if target_issue in rel["blocked_by"]:
            result["unblocks"].append((issue, status))
    return statuses, result
