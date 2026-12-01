"""Local asset catalog and dispatch checks."""

import json
from pathlib import Path
import re

from cairn.errors import JournalError
from cairn.models import RECORD_REF


ASSET_REF = re.compile(r"ASSET-[A-Z0-9][A-Z0-9-]*@[1-9][0-9]*")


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


def build_asset_review(args, target, *, intake):
    catalog = load_assets(args.root)
    query, choices, reason = args.asset_query, args.asset, args.no_asset_reason
    if catalog is None and not (query or choices or reason):
        return None
    if (intake or reason) and not query:
        raise JournalError("开单资产检查需要 --asset-query。请先用 assets 查询，再声明 --asset 或 --no-asset-reason。")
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
        "candidate_refs": [asset["ref"] for asset in search_assets(catalog, query, target)] if query else [],
        "assets": selected,
        "no_asset_reason": reason,
    }


def asset_lines(root, asset, target, *, project_id=None):
    applies_to = asset["applies_to"]
    if not target:
        scope = "任务未指定目标"
    elif not applies_to:
        scope = "资产适用构建待核"
    elif matches_target(asset, target):
        scope = "目标匹配"
    else:
        scope = "目标未验证 · 适用构建不同"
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
    found = search_assets(catalog, args.query, args.target)
    for asset in found[:args.limit]:
        print("\n".join(asset_lines(args.root, asset, args.target, project_id=args.project_id)))
    if not found:
        print("没有匹配的已登记资产。")
    elif len(found) > args.limit:
        print(f"另有 {len(found) - args.limit} 条，可提高 --limit 查看。")


def show_issue_assets(root, entries, target, limit, project_id, emit):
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
    choices = {choice["asset"]["ref"]: choice for review in reviews for choice in review["assets"]}
    for choice in list(choices.values())[:limit]:
        for line in asset_lines(root, choice["asset"], target, project_id=project_id):
            emit(line)
        emit(f"  - 本单用途 {choice['purpose']}")
    if len(choices) > limit:
        emit(f"另有 {len(choices) - limit} 条资产，可提高 --limit 查看。")
