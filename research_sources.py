"""Backward-compatible wrapper for cairn.sources."""

from pathlib import Path
import sys

ROOT = str(Path(__file__).resolve().parent)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from cairn.sources import (  # noqa: E402
    EXCERPT_LOCATOR,
    LOCATOR,
    SOURCE_ID,
    Source,
    SourceError,
    capture_excerpts,
    describe_evidence,
    describe_excerpt,
    excerpt_digest,
    excerpt_locator,
    find_notes,
    load_sources,
    pin_excerpt,
    read_excerpt,
    source_for,
)

__all__ = [
    "EXCERPT_LOCATOR",
    "LOCATOR",
    "SOURCE_ID",
    "Source",
    "SourceError",
    "capture_excerpts",
    "describe_evidence",
    "describe_excerpt",
    "excerpt_digest",
    "excerpt_locator",
    "find_notes",
    "load_sources",
    "pin_excerpt",
    "read_excerpt",
    "source_for",
]
