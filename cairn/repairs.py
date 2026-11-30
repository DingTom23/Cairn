"""CLI-only repairs to historical reference metadata."""

from contextlib import contextmanager, nullcontext
from hashlib import sha256
import json
import os
import re

from cairn.errors import JournalError
from cairn.store import (
    append_entry,
    downstream_parents,
    effective_refs,
    entry_by_ref,
    issue_ids,
    read_issue,
    reference_edges,
    reference_issue,
)


@contextmanager
def _repair_lock(root):
    # Repairs may add edges in different Issues. Validate and publish them one at a time.
    path = root / "research" / ".refs-repair.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise JournalError(f"无法取得 refs 修复锁。请检查是否已有修复在执行：{error}") from error
        yield


def _refs_hash(file_hash, original, refs):
    if refs == original:
        return file_hash
    value = json.dumps({"file_sha256": file_hash, "refs": refs}, ensure_ascii=False, separators=(",", ":"))
    return sha256(value.encode("utf-8")).hexdigest()


def repair_refs(args):
    if not args.add and not args.remove:
        raise JournalError("repair refs 需要 --add 或 --remove。")
    add, remove = list(dict.fromkeys(args.add)), set(args.remove)
    if remove.intersection(add):
        raise JournalError("同一个引用不能同时 --add 和 --remove。")
    if args.apply and (not args.reason or not re.fullmatch(r"[0-9a-fA-F]{64}", args.expect_sha256 or "")):
        raise JournalError("--apply 需要 --expect-sha256 <预览的当前 SHA-256> 和 --reason。")
    if not args.apply and (args.expect_sha256 or args.reason):
        raise JournalError("--expect-sha256 和 --reason 用于 --apply。")

    issue = reference_issue(args.revision)
    with (_repair_lock(args.root) if args.apply else nullcontext()):
        entries = read_issue(args.root, issue)
        target = entry_by_ref(entries, args.revision)
        raw = target.path.read_bytes()
        if sha256(raw.replace(b"\r\n", b"\n")).hexdigest() != target.digest:
            raise JournalError("修订在读取期间发生变化，请重新预览。")
        file_hash = sha256(raw).hexdigest()
        original_refs = target.data.get("refs", [])
        current = effective_refs(entries)[target.ref]
        updated = list(dict.fromkeys([*(ref for ref in current if ref not in remove), *add]))
        before_hash = _refs_hash(file_hash, original_refs, current)
        after_hash = _refs_hash(file_hash, original_refs, updated)
        if args.apply and args.expect_sha256.lower() != before_hash:
            raise JournalError(f"SHA-256 冲突：当前 {before_hash}。请重新预览。")
        if current == updated:
            print(f"{target.ref} 的 refs 无变更。")
            return

        covering = [entry.data["name"] for entry in entries[entries.index(target) + 1:] if entry.kind == "snapshot"]
        if args.apply and covering and not args.force:
            raise JournalError(f"{target.ref} 被快照 {', '.join(covering)} 锁定。"
                               "如需修复当前引用，请在 CLI 加 --force 追加修复记录。")

        added = [ref for ref in add if ref not in current]
        if added:
            upstream_entries = []
            for ref in added:
                upstream_issue = reference_issue(ref)
                notes = entries if upstream_issue == issue else read_issue(args.root, upstream_issue)
                upstream_entries.append(entry_by_ref(notes, ref))
            # Every proposed source already exists, so its upstream history exists
            # before we begin loading the graph across Issues.
            graph_entries = (
                item for key in issue_ids(args.root)
                for item in (entries if key == issue else read_issue(args.root, key))
            )
            descendants = downstream_parents(reference_edges(graph_entries), target.ref)
            for upstream in upstream_entries:
                if upstream.ref in descendants:
                    raise JournalError(f"引用 {upstream.ref} 会形成循环。")
                if upstream.ref.startswith(f"{issue}@"):
                    later = entries.index(upstream) > entries.index(target)
                else:
                    upstream_time, target_time = upstream.data.get("at"), target.data.get("at")
                    later = upstream_time and target_time and upstream_time > target_time
                if later:
                    raise JournalError(f"{upstream.ref} 晚于 {target.ref}，请用 record 追加新的引用。")

        print(f"{target.ref} refs: {json.dumps(current, ensure_ascii=False)} → {json.dumps(updated, ensure_ascii=False)}")
        print(f"原文件 SHA-256：{file_hash}")
        print(f"当前 SHA-256：{before_hash}")
        print(f"修复后 SHA-256：{after_hash}")
        if covering:
            print(f"覆盖快照：{', '.join(covering)}。应用时需要 --force。")
        if not args.apply:
            print("预览。应用时传 --apply --expect-sha256 <当前 SHA-256> --reason <原因>。")
            return
        if target.path.read_bytes() != raw:
            raise JournalError("原文件在预览后发生变化，请重新预览。")
        data = {
            "target": target.ref,
            "before_refs": current,
            "after_refs": updated,
            "source_sha256": file_hash,
            "before_sha256": before_hash,
            "after_sha256": after_hash,
            "reason": args.reason,
            "forced": args.force,
        }
        append_entry(args.root, issue, entries, {"kind": "note", "ref_repair": data})
