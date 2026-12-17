"""Data structures, constants, and pure state derivation helpers."""

from dataclasses import dataclass
from pathlib import Path
import re

from cairn.errors import JournalError

ISSUE_ID = re.compile(r"[A-Z][A-Z0-9]*-[0-9]+")
RECORD_REF = re.compile(rf"({ISSUE_ID.pattern})@([1-9][0-9]*)")
PREFIX_RE = re.compile(r"[A-Z][A-Z0-9]*")

STATUSES = ("open", "active", "paused", "closed")
VERIFICATION_VERDICTS = ("confirmed", "partial", "rejected")
VALUE_LEVELS = ("high", "medium", "low")
FINDING_VALUES = ("high", "medium", "low", "negative-gold")
VALUE_ORDER = {"high": 0, "medium": 1, None: 2, "low": 3}
CLEARABLE_RELATIONS = ("duplicate_of", "superseded_by", "blocked_by")


@dataclass
class Entry:
    ref: str
    path: Path
    data: dict
    note: str
    digest: str

    @property
    def kind(self) -> str:
        return self.data["kind"]

    @property
    def is_reference_record(self) -> bool:
        return self.kind == "note" and "ref_repair" not in self.data


def current_target(entries: list[Entry]) -> str | None:
    return next((entry.data["target"] for entry in reversed(entries) if entry.data.get("focus")), None)


def build_for_target(entries: list[Entry], target: str | None) -> str | None:
    return next(
        (entry.data["build"] for entry in reversed(entries)
         if entry.data.get("target") == target and "build" in entry.data),
        None,
    )


def latest_field(entries: list[Entry], key: str, default=None):
    return next((entry.data[key] for entry in reversed(entries) if key in entry.data), default)


def require_unarchived(issue: str, entries: list[Entry]) -> None:
    if latest_field(entries, "archived", False):
        raise JournalError(f"{issue} 已归档，请在 WebUI 恢复后再写入。")


def active_tags(entries: list[Entry]) -> dict[str, dict[str, list[str]]]:
    undone = {entry.data["operation"] for entry in entries if entry.kind == "undo"}
    tags: dict[str, dict[str, list[str]]] = {}
    for entry in entries:
        if entry.kind == "tag" and entry.ref not in undone:
            for ref in entry.data["targets"]:
                tags.setdefault(ref, {}).setdefault(entry.data["label"], []).append(entry.ref)
    return tags


def effective_value(entries: list[Entry]) -> dict[str, str]:
    merged: dict[str, str] = {}
    for entry in entries:
        if entry.kind != "note":
            continue
        value = entry.data.get("value")
        if isinstance(value, dict):
            for key in ("hypothesis", "expected", "finding", "info_gain"):
                if value.get(key):
                    merged[key] = value[key]
    return merged


def latest_verification(entries: list[Entry]) -> Entry | None:
    return next(
        (entry for entry in reversed(entries) if entry.kind == "note" and "verification" in entry.data),
        None,
    )


def current_judgments(entries: list[Entry], target: str | None) -> list[Entry]:
    judgments = []
    for field in ("issue_judgment", "judgment"):
        entry = next((
            entry for entry in reversed(entries) if field in entry.data
            and (field == "issue_judgment" or entry.data.get("target") in (None, target))
        ), None)
        if entry and entry not in judgments:
            judgments.append(entry)
    return judgments


def latest_reopen(entries: list[Entry]) -> Entry | None:
    status = "open"
    reopen = None
    for entry in entries:
        if "status" in entry.data:
            next_status = entry.data["status"]
            if status == "closed" and next_status in ("open", "active"):
                reopen = entry
            status = next_status
    return reopen


def verification_pending(entries: list[Entry], verification: Entry | None, reopen: Entry | None) -> bool:
    if reopen and verification and entries.index(verification) < entries.index(reopen):
        return True
    if verification is None:
        return bool(reopen and (reopen.data.get("recheck_of") or current_judgments(entries, current_target(entries))))
    reviewed = verification.data["verification"].get("reviewed_ref")
    judgments = current_judgments(entries, current_target(entries))
    if not reviewed:
        return any(entries.index(entry) > entries.index(verification) for entry in judgments)
    if any(entry.ref == reviewed for entry in judgments):
        return False
    reviewed_entry = next((entry for entry in entries if entry.ref == reviewed), None)
    return bool(judgments or reviewed_entry is None or {"judgment", "issue_judgment"} & reviewed_entry.data.keys())


def recheck_origin(entries: list[Entry], reopen: Entry) -> str | None:
    previous = latest_verification(entries[:entries.index(reopen)])
    return reopen.data.get("recheck_of") or (previous.data["verification"].get("reviewed_ref") if previous else None)


def effective_relations(entries: list[Entry]) -> dict:
    duplicate_of: str | None = None
    superseded_by: str | None = None
    blocked_by: list[str] = []
    for entry in entries:
        if entry.kind != "note":
            continue
        cleared = entry.data.get("clear_relation", [])
        if "duplicate_of" in cleared:
            duplicate_of = None
        if "superseded_by" in cleared:
            superseded_by = None
        if "blocked_by" in cleared:
            blocked_by = []
        if "duplicate_of" in entry.data:
            duplicate_of = entry.data["duplicate_of"]
        if "superseded_by" in entry.data:
            superseded_by = entry.data["superseded_by"]
        for issue in entry.data.get("blocked_by", []):
            if issue not in blocked_by:
                blocked_by.append(issue)
        for issue in entry.data.get("unblock", []):
            if issue in blocked_by:
                blocked_by.remove(issue)
    return {
        "duplicate_of": duplicate_of,
        "superseded_by": superseded_by,
        "blocked_by": blocked_by,
    }


@dataclass(frozen=True)
class IssueState:
    """Effective state of one history, including a history sliced at a snapshot."""

    ref: str
    title: str
    status: str
    archived: bool
    feedback_for: str | None
    target: str | None
    relations: dict
    value: dict[str, str]
    review: Entry | None
    reopen: Entry | None
    pending: bool

    @classmethod
    def from_entries(cls, entries: list[Entry]):
        review = latest_verification(entries)
        reopen = latest_reopen(entries)
        return cls(
            ref=entries[-1].ref, title=latest_field(entries, "title"),
            status=latest_field(entries, "status", "open"),
            archived=latest_field(entries, "archived", False),
            feedback_for=latest_field(entries, "feedback_for"), target=current_target(entries),
            relations=effective_relations(entries), value=effective_value(entries),
            review=review, reopen=reopen, pending=verification_pending(entries, review, reopen),
        )
