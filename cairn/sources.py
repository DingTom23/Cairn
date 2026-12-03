"""Read-only access to explicitly registered local sources."""

from dataclasses import dataclass, field
from hashlib import sha256
from itertools import islice
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys

from cairn.errors import SourceError

SOURCE_ID = r"[a-z][a-z0-9-]*"
LOCATOR = re.compile(rf"@({SOURCE_ID})/([^#]+?)(?:#L([1-9][0-9]*))?(?: \(sha256=([a-fA-F0-9]{{64}})\))?")
EXCERPT_LOCATOR = re.compile(
    rf"@({SOURCE_ID})/([^#]+)#L([1-9][0-9]*)(?:-L([1-9][0-9]*))? \(excerpt-sha256=([a-fA-F0-9]{{64}})\)"
)


GLOB_CHARS = re.compile(r"[*?\[]")


def _check_relative(relative):
    path = PurePosixPath(relative)
    if path.is_absolute() or ".." in path.parts or ":" in relative or "\\" in relative:
        raise SourceError(f"外部证据路径必须是相对路径：{relative}")
    return path


def _segment_regex(segment):
    piece = ""
    position = 0
    while position < len(segment):
        char = segment[position]
        end = segment.find("]", position + 2) if char == "[" else -1
        if char == "*":
            piece += "[^/]*"
        elif char == "?":
            piece += "[^/]"
        elif end != -1:
            body = segment[position + 1:end]
            negate = body.startswith("!")
            body = re.sub(r"([\\^])", r"\\\1", body[1:] if negate else body)
            piece += "[" + ("^" if negate else "") + body + "]"
            position = end
        else:
            piece += re.escape(char)
        position += 1
    return piece


def _compile_glob(pattern):
    """Translate a POSIX glob (`*`, `?`, `[...]`, `**`) into a full-match regex over relative paths."""
    segments = PurePosixPath(pattern).parts
    regex = ""
    for index, segment in enumerate(segments):
        last = index == len(segments) - 1
        if segment == "**":
            regex += ".*" if last else "(?:[^/]+/)*"
        else:
            regex += _segment_regex(segment) + ("" if last else "/")
    return re.compile(regex, re.IGNORECASE if os.name == "nt" else 0)


@dataclass
class Source:
    root: Path
    paths: list
    patterns: list = field(default_factory=list)
    excludes: list = field(default_factory=list)

    def _relative(self, actual):
        return actual.relative_to(self.root).as_posix()

    def allows(self, actual):
        if not actual.is_relative_to(self.root):
            return False
        relative = self._relative(actual)
        if any(regex.fullmatch(relative) for _, regex in self.excludes):
            return False
        if any(actual.is_relative_to(p) for p in self.paths):
            return True
        return any(regex.fullmatch(relative) for _, regex in self.patterns)

    def locate(self, relative):
        path = _check_relative(relative)
        actual = (self.root / path).resolve()
        if not self.allows(actual):
            raise SourceError(f"路径不在来源的允许范围内：{relative}")
        return actual

    def candidates(self):
        """Yield `(entry, path)` for every configured file, directory, or glob match."""
        for path in self.paths:
            yield path, path
        for pattern, _ in self.patterns:
            for match in sorted(self.root.glob(pattern)):
                yield pattern, match


def _pattern_list(name, entry, key):
    values = entry.get(key, [])
    if not isinstance(values, list):
        raise SourceError(f"{name} 的 {key} 需要是列表。")
    compiled = []
    for value in values:
        if not isinstance(value, str) or not PurePosixPath(value).parts:
            raise SourceError(f"{name} 的 {key} 需要具体的文件、目录或 glob。")
        _check_relative(value)
        compiled.append((value, _compile_glob(value)))
    return compiled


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
        allowed, patterns = [], []
        for relative in paths:
            if not isinstance(relative, str) or not PurePosixPath(relative).parts:
                raise SourceError(f"{name} 的 paths 需要具体文件、目录或 glob。")
            if GLOB_CHARS.search(relative):
                _check_relative(relative)
                patterns.append((relative, _compile_glob(relative)))
            else:
                allowed.append(Source(root, [root]).locate(relative))
        excludes = _pattern_list(name, entry, "exclude")
        sources[name] = Source(root, allowed, patterns, excludes)
    return sources


def excerpt_digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


def read_excerpt(path, first, last):
    if last < first or last > sys.maxsize:
        raise SourceError("证据行范围无效。")
    with path.open(encoding="utf-8-sig", newline="\n") as stream:
        lines = [line.rstrip("\r\n") for line in islice(stream, first - 1, last)]
    if len(lines) != last - first + 1:
        raise SourceError(f"所选行在 {path} 中不存在。")
    return "\n".join(lines)


def excerpt_locator(name, relative, first, last, text):
    if "#" in relative:
        raise SourceError(f"证据路径含不能用于行定位器的 #：{relative}")
    range_suffix = f"-L{last}" if last != first else ""
    return f"@{name}/{relative}#L{first}{range_suffix} (excerpt-sha256={excerpt_digest(text)})"


def source_for(sources, name, *, project=None):
    if name not in sources:
        config = (project if project is not None else Path()) / "research" / "sources.json"
        raise SourceError(f"找不到来源 {name!r}，检查所选项目的来源配置 {config}。")
    return sources[name]


def pin_excerpt(project, name, relative, lines):
    match = re.fullmatch(r"([1-9][0-9]*)(?:-([1-9][0-9]*))?", lines)
    if not match:
        raise SourceError("行号用正整数或区间，例如 42 或 42-45。")
    first, last = (int(value or match[1]) for value in match.groups())
    path = source_for(load_sources(project), name, project=project).locate(relative)
    return excerpt_locator(name, relative, first, last, read_excerpt(path, first, last))


def capture_excerpts(project, locators):
    excerpts = {}
    pinned = [locator for locator in locators if " (excerpt-sha256=" in locator]
    if not pinned:
        return excerpts
    sources = load_sources(project)
    for locator in pinned:
        match = EXCERPT_LOCATOR.fullmatch(locator)
        if not match:
            raise SourceError(f"证据片段定位器无效：{locator}")
        name, relative, first, last, digest = match.groups()
        path = source_for(sources, name, project=project).locate(relative)
        excerpt = read_excerpt(path, int(first), int(last or first))
        if excerpt_digest(excerpt) != digest.lower():
            raise SourceError(f"证据片段与 pin 时不一致：{locator}。核对原文后重新 pin。")
        excerpts[locator] = excerpt
    return excerpts


def find_notes(project, name, query, limit, *, pin=False):
    source = source_for(load_sources(project), name, project=project)
    print(f"来源 {name} · {source.root}")
    seen = set()
    shown = 0
    incomplete = False
    for _, path in source.candidates():
        if not path.exists():
            print(f"[missing] {path}", file=sys.stderr)
            incomplete = True
            continue
        paths = sorted(path.rglob("*.md")) if path.is_dir() else [path]
        for note in paths:
            if note in seen or note.suffix.lower() != ".md" or not note.is_file():
                continue
            seen.add(note)
            actual = note.resolve()
            if actual.is_relative_to(source.root) and not source.allows(actual):
                continue  # excluded by `exclude`; paths escaping the root still fail in locate()
            relative = note.relative_to(source.root).as_posix()
            try:
                actual = source.locate(relative)
                with actual.open(encoding="utf-8-sig", newline="\n") as stream:
                    for number, line in enumerate(stream, 1):
                        if query not in line.casefold():
                            continue
                        if shown == limit:
                            print("还有匹配项，可提高 --limit 查看。")
                            return not incomplete
                        locator = f"@{name}/{relative}#L{number}"
                        if pin:
                            locator = excerpt_locator(name, relative, number, number, line.rstrip("\r\n"))
                        print(f"{locator} [外部笔记，范围待核] · {line.strip()[:220]}")
                        shown += 1
            except (SourceError, OSError, UnicodeError) as error:
                print(f"[unreadable] {note} · {error}", file=sys.stderr)
                incomplete = True
    if not shown and not incomplete:
        print("外部笔记未找到匹配项。")
    return not incomplete


def describe_excerpt(locator, sources, verify, excerpt):
    match = EXCERPT_LOCATOR.fullmatch(locator)
    if not match:
        return f"{locator} [invalid_locator]", False
    if excerpt is None:
        return f"{locator} [excerpt_unstored]", False
    name, relative, first, last, digest = match.groups()
    if not isinstance(excerpt, str) or excerpt_digest(excerpt) != digest.lower():
        return f"{locator} [excerpt_mismatch]", False
    preview = repr(excerpt[:220]) + (" …" if len(excerpt) > 220 else "")
    if not verify:
        return f"{locator} [stored_excerpt] · {preview}", True
    try:
        path = source_for(sources, name).locate(relative)
        current = read_excerpt(path, int(first), int(last or first))
    except (OSError, UnicodeError, SourceError):
        return f"{locator} [verified_excerpt] [source_unavailable] · {preview}", True
    if current != excerpt:
        return f"{locator} → {path}:{first} [verified_excerpt] [source_anchor_changed] · {preview}", True
    return f"{locator} → {path}:{first} [verified] · {preview}", True


def describe_evidence(locator, sources, verify, excerpt=None):
    if " (excerpt-sha256=" in locator:
        return describe_excerpt(locator, sources, verify, excerpt)
    if not locator.startswith("@"):
        # Free-form legacy locators cannot be checked; report them as unknown rather than failed.
        return (f"{locator} [legacy_unchecked]", None) if verify else (locator, True)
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
