"""Data structures, constants, and pure state derivation helpers."""

from dataclasses import dataclass
from pathlib import Path
import re

ISSUE_ID = re.compile(r"[A-Z][A-Z0-9]*-[0-9]+")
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


def current_target(entries: list[Entry]) -> str | None:
    return next((entry.data["target"] for entry in reversed(entries) if entry.data.get("focus")), None)


def latest_field(entries: list[Entry], key: str, default=None):
    return next((entry.data[key] for entry in reversed(entries) if key in entry.data), default)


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
