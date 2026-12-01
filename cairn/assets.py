"""Local asset catalog and dispatch checks."""

from hashlib import sha256
import json
from pathlib import Path
import re
from stat import S_ISREG

from cairn.errors import JournalError
from cairn.models import RECORD_REF


ASSET_REF = re.compile(r"ASSET-[A-Z0-9][A-Z0-9-]*@[1-9][0-9]*")
ASSET_OUTCOMES = {"used": "已使用", "skipped": "跳过"}


def load_assets(root):
    path = root / "research" / "assets.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None
    except ValueError as error:
        raise JournalError(f"{path} 无法读取：{error}") from error
    if not isinstance(data, dict) or not isinstance(data.get("assets"), list):
        raise JournalError(f"{path} 需要包含 assets 数组。")

    catalog = {}
    for index, raw in enumerate(data["assets"], 1):
        label = f"assets.json 的第 {index} 条资产"
        if not isinstance(raw, dict):
            raise JournalError(f"{label} 需要是对象。")
        asset = {}
        for key in ("ref", "purpose", "entry", "usage"):
            value = raw.get(key)
            if not isinstance(value, str) or not value.strip():
                raise JournalError(f"{label} 缺少 {key}。")
            asset[key] = value.strip()
        ref = asset["ref"]
        if not ASSET_REF.fullmatch(ref) or ref in catalog:
            raise JournalError(f"资产引用无效或重复：{ref!r}。示例 ASSET-SYMBOLS@1。")
        for key in ("applies_to", "keywords"):
            items = raw.get(key, [])
            if not isinstance(items, list) or any(not isinstance(item, str) or not item.strip() for item in items):
                raise JournalError(f"{ref} 的 {key} 需要是非空字符串的数组。")
            asset[key] = list(dict.fromkeys(item.strip() for item in items))
        for key, pattern in (
            ("verified_by", RECORD_REF),
            ("git_commit", re.compile(r"[a-fA-F0-9]{40}|[a-fA-F0-9]{64}")),
            ("sha256", re.compile(r"[a-fA-F0-9]{64}")),
        ):
            value = raw.get(key)
            if value is not None:
                if not isinstance(value, str) or not pattern.fullmatch(value):
                    raise JournalError(f"{ref} 的 {key} 格式无效。")
                asset[key] = value
        catalog[ref] = asset
    return catalog


def matches_target(asset, target):
    return target and target.casefold() in {value.casefold() for value in asset["applies_to"]}


def search_assets(catalog, query, target):
    tokens = (query or "").casefold().split()
    found = []
    for asset in catalog.values():
        search = " ".join((asset["ref"], asset["purpose"], asset["entry"], asset["usage"],
                           *asset["applies_to"], *asset["keywords"])).casefold()
        if all(token in search for token in tokens):
            found.append(asset)
    return sorted(found, key=lambda asset: (not matches_target(asset, target), asset["ref"]))


def build_asset_review(args, build_or_target, *, intake):
    catalog = load_assets(args.root)
    query, choices, reason = args.asset_query, args.asset, args.no_asset_reason
    if catalog is None and not (query or choices or reason):
        return None
    if intake and not query:
        raise JournalError(
            "新建研究 Issue 必须填写 asset_query（CLI --asset-query），即使已声明 assets（CLI --asset）。"
            "请先用 cairn_assets（CLI assets）搜索，并传入使用的查询词。"
        )
    if reason and not query:
        raise JournalError("填写 no_asset_reason（CLI --no-asset-reason）时还需填写 asset_query（CLI --asset-query）。")
    if choices and reason:
        raise JournalError("--asset 和 --no-asset-reason 二选一。")
    if not (choices or reason):
        raise JournalError("资产检查需要 --asset 或 --no-asset-reason。")

    catalog = catalog or {}
    selected = []
    seen = set()
    for ref, purpose in choices:
        if ref not in catalog:
            raise JournalError(f"找不到已登记的资产 {ref!r}，请用 assets 查询确切版本。")
        if ref in seen:
            raise JournalError(f"重复声明资产 {ref}。")
        seen.add(ref)
        selected.append({"asset": catalog[ref], "purpose": purpose})
    return {
        "query": query,
        "candidate_refs": [asset["ref"] for asset in search_assets(catalog, query, build_or_target)] if query else [],
        "assets": selected,
        "no_asset_reason": reason,
    }


def asset_lines(root, asset, target, *, build=None, project_id=None):
    applies_to = asset["applies_to"]
    if not (build or target):
        scope = "任务未指定目标"
    elif not applies_to:
        scope = "资产适用构建待核"
    elif matches_target(asset, build or target):
        scope = "目标匹配"
    elif build:
        scope = "适用构建不同"
    else:
        scope = "构建未验证"
    path = root / Path(asset["entry"])
    try:
        available = path.exists()
    except (OSError, ValueError):
        available = False
    availability = "" if available else " · 入口当前不可用"
    yield f"- `{asset['ref']}` · {asset['purpose']} [{scope}]"
    yield f"  - 入口 `{path}`{availability}"
    yield f"  - 用法 {asset['usage']}"
    yield "  - 适用构建 " + ("、".join(applies_to) or "待核")
    if verified := asset.get("verified_by"):
        ref = f"{project_id}/{verified}" if project_id else verified
        yield f"  - 验收来源 `{ref}`"
    else:
        yield "  - 未登记验收来源"
    for key in ("git_commit", "sha256"):
        if value := asset.get(key):
            yield f"  - {key} `{value}`"


def list_assets(args):
    catalog = load_assets(args.root)
    if catalog is None:
        print("本项目尚未登记 research/assets.json。")
        return
    found = search_assets(catalog, args.query, args.build or args.target)
    for asset in found[:args.limit]:
        print("\n".join(asset_lines(args.root, asset, args.target, build=args.build, project_id=args.project_id)))
    if not found:
        print("没有匹配的已登记资产。")
    elif len(found) > args.limit:
        print(f"另有 {len(found) - args.limit} 条，可提高 --limit 查看。")


def check_asset_hash(root, ref):
    if not ref or not ASSET_REF.fullmatch(ref):
        raise JournalError("--check-hash 需要一个完整的资产引用，例如 ASSET-INDEX@1。")
    asset = (load_assets(root) or {}).get(ref)
    if asset is None:
        raise JournalError(f"找不到已登记的资产 {ref}。")
    expected = asset.get("sha256")
    if not expected:
        print(f"{ref} [no_hash] 未登记 SHA-256。")
        return False
    path = root / Path(asset["entry"])
    try:
        if not S_ISREG(path.stat().st_mode):
            print(f"{ref} [not_file] 入口不是普通文件。")
            return False
        digest = sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
    except (FileNotFoundError, NotADirectoryError):
        print(f"{ref} [missing] 找不到入口文件。")
        return False
    except (OSError, ValueError) as error:
        print(f"{ref} [unreadable] 无法读取入口文件。{error}")
        return False
    actual = digest.hexdigest()
    if actual != expected.lower():
        print(f"{ref} [hash_mismatch] expected={expected} actual={actual}")
        return False
    print(f"{ref} [verified] sha256={actual}")
    return True


def issue_asset_choices(entries):
    return {
        choice["asset"]["ref"]: choice
        for entry in entries
        for choice in entry.data.get("asset_review", {}).get("assets", [])
    }


def build_asset_usage(args, entries, asset_review):
    if not args.asset_usage:
        return None
    declared = issue_asset_choices(entries)
    declared.update((choice["asset"]["ref"], choice) for choice in (asset_review or {}).get("assets", []))
    seen = set()
    results = []
    for ref, outcome, reason in args.asset_usage:
        if ref not in declared:
            raise JournalError(f"{ref} 尚未在本单声明。请用 --asset 补充，再登记实际使用情况。")
        if ref in seen:
            raise JournalError(f"同一次汇报只能记录 {ref} 的一种使用结果。")
        if args.no_asset_used_reason and outcome == "used":
            raise JournalError("存在已使用的资产时不能填写 --no-asset-used-reason。")
        seen.add(ref)
        results.append({"ref": ref, "outcome": outcome, "reason": reason})
    return results


def show_issue_assets(root, entries, target, limit, project_id, emit, *, build=None):
    reviews = [entry.data["asset_review"] for entry in entries if "asset_review" in entry.data]
    if not reviews:
        return
    emit("\n## 可用资产")
    last_check = next((review for review in reversed(reviews) if review["query"]), None)
    if last_check:
        emit(f"- 检索 {last_check['query']} · 候选 {len(last_check['candidate_refs'])} 条")
        if last_check["candidate_refs"]:
            emit("  - 命中 " + "、".join(f"`{ref}`" for ref in last_check["candidate_refs"][:limit]))
        if reason := last_check["no_asset_reason"]:
            emit(f"- 未选用原因 {reason}")
    choices = issue_asset_choices(entries)
    for choice in list(choices.values())[:limit]:
        for line in asset_lines(root, choice["asset"], target, build=build, project_id=project_id):
            emit(line)
        emit(f"  - 本单用途 {choice['purpose']}")
    if len(choices) > limit:
        emit(f"另有 {len(choices) - limit} 条资产，可提高 --limit 查看。")


def show_asset_usage(entries, target, limit, project_id, emit):
    outcomes, unused = {}, {}
    for entry in entries:
        scope = entry.data.get("target")
        if "asset_usage" in entry.data or "no_asset_used_reason" in entry.data:
            unused.pop(scope, None)
        if reason := entry.data.get("no_asset_used_reason"):
            unused[scope] = (entry.ref, reason)
        for usage in entry.data.get("asset_usage", []):
            outcomes[(scope, usage["ref"])] = (entry.ref, usage)
    if not (outcomes or unused):
        return

    emit("\n## 实际资产使用")
    rows = []
    for (scope, ref), (revision, usage) in outcomes.items():
        rows.append((scope, revision, f"`{ref}` {ASSET_OUTCOMES[usage['outcome']]} · {usage['reason']}"))
    for scope, (revision, reason) in unused.items():
        rows.append((scope, revision, f"本次未使用已登记资产 · {reason}"))
    # Put reports for the current target first, followed by other scopes.
    rows.sort(key=lambda row: row[0] not in (None, target))
    for scope, revision, description in rows[:limit]:
        report_ref = f"{project_id}/{revision}" if project_id else revision
        emit(f"- {report_ref} [{scope or 'Issue 通用'}] {description}")
    if limit is not None and len(rows) > limit:
        emit(f"另有 {len(rows) - limit} 条，可提高 --limit 查看。")
