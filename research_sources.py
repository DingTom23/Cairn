"""Read-only access to explicitly registered local sources."""

from dataclasses import dataclass
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path, PurePosixPath
import re
import sys


SOURCE_ID = r"[a-z][a-z0-9-]*"
LOCATOR = re.compile(rf"@({SOURCE_ID})/([^#]+?)(?:#L([1-9][0-9]*))?(?: \(sha256=([a-fA-F0-9]{{64}})\))?")


class SourceError(ValueError):
    pass


@dataclass
class Source:
    root: Path
    paths: list

    def locate(self, relative):
        path = PurePosixPath(relative)
        if path.is_absolute() or ".." in path.parts or ":" in relative or "\\" in relative:
            raise SourceError(f"外部证据路径必须是相对路径：{relative}")
        actual = (self.root / path).resolve()
        if not actual.is_relative_to(self.root) or not any(actual.is_relative_to(p) for p in self.paths):
            raise SourceError(f"路径不在来源的允许范围内：{relative}")
        return actual


def load_sources(project):
    config = project / "research" / "sources.json"
    try:
        data = json.loads(config.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except ValueError as error:
        raise SourceError(f"{config} 无法读取：{error}") from error
    if not isinstance(data, dict):
        raise SourceError(f"{config} 应包含来源 ID 与配置的映射。")
    sources = {}
    for name, entry in data.items():
        if not re.fullmatch(SOURCE_ID, name) or not isinstance(entry, dict):
            raise SourceError(f"无效来源配置：{name!r}")
        path, paths = entry.get("root"), entry.get("paths")
        if not isinstance(path, str) or not path or not isinstance(paths, list) or not paths:
            raise SourceError(f"{name} 需要 root 与非空 paths。")
        root = (project / path).resolve()
        allowed = []
        for relative in paths:
            if not isinstance(relative, str) or not PurePosixPath(relative).parts:
                raise SourceError(f"{name} 的 paths 需要具体文件或目录。")
            allowed.append(Source(root, [root]).locate(relative))
        sources[name] = Source(root, allowed)
    return sources


def find_notes(project, name, query, limit, *, pin=False):
    sources = load_sources(project)
    if name not in sources:
        raise SourceError(f"找不到来源 {name!r}，检查 research/sources.json。")
    source = sources[name]
    print(f"来源 {name} · {source.root}")
    seen = set()
    shown = 0
    incomplete = False
    for path in source.paths:
        if not path.exists():
            print(f"[missing] {path}", file=sys.stderr)
            incomplete = True
            continue
        paths = sorted(path.rglob("*.md")) if path.is_dir() else [path]
        for note in paths:
            if note in seen or note.suffix.lower() != ".md":
                continue
            seen.add(note)
            relative = note.relative_to(source.root).as_posix()
            try:
                actual = source.locate(relative)
                if pin:
                    # Keep the line numbers and digest tied to the very same bytes.
                    raw = actual.read_bytes()
                    reader = StringIO(raw.decode("utf-8-sig"), newline="\n")
                else:
                    reader = actual.open(encoding="utf-8-sig", newline="\n")
                suffix = ""
                with reader as stream:
                    for number, line in enumerate(stream, 1):
                        if query not in line.casefold():
                            continue
                        if shown == limit:
                            print("还有匹配项，可提高 --limit 查看。")
                            return not incomplete
                        if pin and not suffix:
                            suffix = f" (sha256={sha256(raw).hexdigest()})"
                        print(f"@{name}/{relative}#L{number}{suffix} [外部笔记，范围待核] · {line.strip()[:220]}")
                        shown += 1
            except (SourceError, OSError, UnicodeError) as error:
                print(f"[unreadable] {note} · {error}", file=sys.stderr)
                incomplete = True
    if not shown and not incomplete:
        print("外部笔记未找到匹配项。")
    return not incomplete


def describe_evidence(locator, sources, verify):
    if not locator.startswith("@"):
        return (f"{locator} [legacy_unchecked]" if verify else locator), not verify
    match = LOCATOR.fullmatch(locator)
    if not match:
        return f"{locator} [invalid_locator]", False
    name, relative, line, expected = match.groups()
    if " (sha256=" in relative:
        return f"{locator} [invalid_locator]", False
    if name not in sources:
        return f"{locator} [unknown_source]", False
    try:
        path = sources[name].locate(relative)
    except SourceError:
        return f"{locator} [outside_source]", False
    location = f"{locator} → {path}" + (f":{line}" if line else "")
    if not path.is_file():
        return f"{location} [missing]", False
    if verify and (expected or line):
        try:
            with path.open("rb") as stream:
                if expected:
                    digest = sha256()
                    for block in iter(lambda: stream.read(1024 * 1024), b""):
                        digest.update(block)
                    if digest.hexdigest() != expected.lower():
                        return f"{location} [hash_mismatch]", False
                    stream.seek(0)
                if line:
                    line_number = int(line)
                    if not any(number == line_number for number, _ in enumerate(stream, 1)):
                        return f"{location} [line_missing]", False
        except OSError as error:
            return f"{location} [unreadable] {error}", False
    state = "verified" if verify and expected else "present"
    return f"{location} [{state}]", True
