"""Command-line interface for Cairn."""

import argparse
from pathlib import Path
import sys

from cairn.assets import ASSET_OUTCOMES, check_asset_hash, list_assets
from cairn.errors import CairnError
from cairn.prompts import DISPATCH_STATUSES, mark_prompt, prompt
from cairn.models import CLEARABLE_RELATIONS, FINDING_VALUES, STATUSES, VALUE_LEVELS, VERIFICATION_VERDICTS
from cairn.records import record
from cairn.sources import pin_excerpt
from cairn.store import read_issue
from cairn.views import brief, find, list_issues, queue

ROOT = Path(__file__).resolve().parents[1]


def nonempty(value: str) -> str:
    if not value.strip():
        raise argparse.ArgumentTypeError("内容不能为空。")
    return value.strip()


def positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("需要正整数。")
    return number


def asset_choice(value: str) -> tuple[str, str]:
    ref, _, purpose = value.partition("=")
    if not ref.strip() or not purpose.strip():
        raise argparse.ArgumentTypeError("资产声明格式为 ASSET-ID@版本=本单用途。")
    return ref.strip(), purpose.strip()


def asset_outcome(value: str) -> tuple[str, str, str]:
    prefix, _, detail = value.partition("=")
    ref, _, outcome = prefix.rpartition(":")
    if outcome not in ASSET_OUTCOMES or not ref.strip() or not detail.strip():
        raise argparse.ArgumentTypeError("资产使用格式为 ASSET-ID@版本:used=结果 或 ASSET-ID@版本:skipped=原因。")
    return ref.strip(), outcome, detail.strip()


def build_parser(*, default_root=ROOT) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="cairn", description="Cairn 本地研究日志")
    parser.add_argument("--root", type=Path, default=default_root, help="项目目录（默认 %(default)s）")
    parser.add_argument("--project-id", help=argparse.SUPPRESS)
    commands = parser.add_subparsers(dest="command", required=True)

    web = commands.add_parser("web", help="启动本地 WebUI（仅监听 127.0.0.1）")
    web.add_argument("--port", type=int, default=8765, help="监听端口；0 由系统分配空闲端口")

    repair = commands.add_parser("repair", help="本地维护命令")
    repairs = repair.add_subparsers(dest="repair_command", required=True)
    repair_refs = repairs.add_parser("refs", help="预览或修复历史修订的 refs")
    repair_refs.add_argument("revision", type=nonempty, metavar="ISSUE@版本")
    repair_refs.add_argument("--add", type=nonempty, action="append", default=[], help="补录指定 ISSUE@版本，可重复")
    repair_refs.add_argument("--remove", type=nonempty, action="append", default=[], help="移除指定引用，可重复")
    repair_refs.add_argument("--apply", action="store_true", help="追加修复记录")
    repair_refs.add_argument("--expect-sha256", type=nonempty, help="预览输出的当前 SHA-256")
    repair_refs.add_argument("--reason", type=nonempty, help="写入修复记录的原因")
    repair_refs.add_argument("--force", action="store_true", help="为已经被快照覆盖的记录追加修复，历史快照仍可核验")

    read = commands.add_parser("brief", help="读工作队列或单个 Issue")
    read.add_argument("issue", nargs="?")
    read.add_argument("--since", type=nonempty, help="比较指定快照，默认比较最近一次")
    read.add_argument("--at", type=nonempty, help="读取指定快照时的 Brief")
    read.add_argument("--check-evidence", action="store_true", help="检查 Brief 显示的已登记外部证据，结果在末尾汇总")
    read.add_argument("--strict", action="store_true", help="配合 --check-evidence：有证据未通过时以非零退出")
    read.add_argument("--feedback", action="store_true", help="队列只列反馈工单")
    read.add_argument("--status", choices=(*STATUSES, "all"), help="过滤工作队列，默认 open 和 active")
    read.add_argument("--limit", type=positive, default=8, help="队列、变化或标签各自的展示上限")

    listing = commands.add_parser("list", help="全量枚举 Issue 列表（ID、状态、标题与关系徽章）")
    listing.add_argument("--status", choices=(*STATUSES, "all"), default="all", help="按状态过滤，默认 all")
    listing.add_argument("--feedback", action="store_true", help="只列反馈工单")
    listing.add_argument("--prefix", type=nonempty, help="按 ID 前缀过滤，例如 UPX0")
    listing.add_argument("--limit", type=positive, default=None, help="可选上限，默认不截断全量输出")

    assets = commands.add_parser("assets", help="搜索已登记的可复用资产")
    assets.add_argument("query", nargs="?", type=nonempty, help="关键词或资产引用，省略时列出资产")
    assets.add_argument("--target", type=nonempty, help="兼容旧用法，无 --build 时按原文精确匹配")
    assets.add_argument("--build", type=nonempty, help="优先显示适用于该构建 ID 的资产")
    assets.add_argument("--check-hash", action="store_true", help="核验 query 指定的完整 ASSET-ID@版本的入口文件")
    assets.add_argument("--limit", type=positive, default=20)

    prompts = commands.add_parser("prompt", help="查看或生成本地工单派发提示词")
    prompts.add_argument("issue", nargs="?", type=nonempty, help="省略时列出项目的派发提示词")
    prompt_mode = prompts.add_mutually_exclusive_group()
    prompt_mode.add_argument("--preview", action="store_true", help="预览一个新的派发提示词")
    prompt_mode.add_argument("--save", action="store_true", help="保存一个新的派发提示词版本")
    prompt_mode.add_argument("--revision", type=positive, help="读取指定的提示词版本")
    prompts.add_argument("--template", type=nonempty, help="prompts/templates/ 下的模板名，默认 default")
    prompts.add_argument("--from-ref", type=nonempty, help="派生来源 ISSUE@版本")
    prompts.add_argument("--instructions", type=nonempty, help="本次派发的补充说明")
    prompts.add_argument("--expect", type=nonempty, help="保存所依据的当前 ISSUE@版本")
    prompts.add_argument("--require-asset", dest="assets_required", type=nonempty, action="append", default=[],
                         help="需交代用法的资产版本，可重复，默认本单已选择的资产")
    prompts.add_argument("--watch-issue", type=nonempty, action="append", default=[], help="记录前提工单的当前状态，可重复")
    prompts.add_argument("--status", choices=DISPATCH_STATUSES, help="筛选项目的派发状态或 stale")
    prompts.add_argument("--limit", type=positive, default=20)

    mark = commands.add_parser("mark-prompt", help="标记提示词就绪或已派发")
    mark.add_argument("prompt_ref", type=nonempty)
    mark.add_argument("status", choices=("ready", "dispatched"))
    mark.add_argument("--recipient", type=nonempty, help="派发接收人")

    search = commands.add_parser("find", help="检索记录、Notes、引用和有效标签")
    search_mode = search.add_mutually_exclusive_group(required=True)
    search_mode.add_argument("query", nargs="?", type=nonempty)
    search_mode.add_argument("--downstream", type=nonempty, metavar="ISSUE@版本", help="在本项目按 refs 反查直接和间接引用")
    search.add_argument("--issue")
    search.add_argument("--source", type=nonempty, help="只读搜索已登记的外部 Markdown 笔记")
    search.add_argument("--pin", action="store_true", help="让外部命中包含可传给 --evidence 的文件 SHA-256")
    search.add_argument("--target", type=nonempty, help="按样本或构建字符串过滤，可用版本号子串")
    search.add_argument("--limit", type=positive, default=20)

    pin = commands.add_parser("pin", help="按来源、文件与行号生成片段定位器")
    pin.add_argument("path", type=nonempty)
    pin.add_argument("lines", type=nonempty, help="行号或行范围，例如 42 或 42-45")
    pin.add_argument("--source", type=nonempty, required=True)

    write = commands.add_parser("record", help="追加 Markdown、快照、标签或标签撤回")
    write.add_argument("issue", nargs="?")
    body = write.add_mutually_exclusive_group()
    body.add_argument("--note", type=nonempty, help="UTF-8 Markdown 文件路径（允许 BOM），不能传内联文本")
    body.add_argument("--text", type=nonempty, help="直接追加短 Markdown 笔记")
    write.add_argument("--title", type=nonempty, help="新建 Issue 的标题")
    write.add_argument("--prefix", type=nonempty, help="配合 --create 自动取号的前缀，例如 UPX0（默认 R）")
    write.add_argument("--force", action="store_true", help="配合 --create 强制忽略重复标题警告")
    write.add_argument("--status", choices=STATUSES, help="设置 Issue 状态")
    write.add_argument("--expect", type=nonempty, help="修改已有 Issue 必填 ISSUE@版本，可省略前面的 Issue ID")
    write.add_argument("--feedback-for", type=nonempty, help="为此 Issue 创建反馈工单，可省略 F-* ID")
    write.add_argument("--target", type=nonempty, help="该条记录的具体样本或构建身份")
    write.add_argument("--build", type=nonempty, help="对应 --target 或当前目标的构建 ID，与资产 applies_to 精确匹配")
    write.add_argument("--asset-query", type=nonempty, help="启用资产检查时的开单检索词，已声明 --asset 也要填")
    write.add_argument("--asset", type=asset_choice, action="append", default=[], help="声明资产 ASSET-ID@版本=本单用途，可重复")
    write.add_argument("--no-asset-reason", type=nonempty, help="空资产清单的理由")
    write.add_argument("--asset-usage", type=asset_outcome, action="append", default=[],
                       help="汇报实际使用 ASSET-ID@版本:used=结果 或 :skipped=原因，可重复")
    write.add_argument("--no-asset-used-reason", type=nonempty, help="汇报本次完全没有使用已登记资产的原因")
    write.add_argument("--prompt-ref", type=nonempty, help="这次汇报对应的提示词版本")
    write.add_argument("--dispatch-event", choices=("started", "done"), help="派发回执阶段，带 --prompt-ref 时默认 started")
    write.add_argument("--focus", action="store_true", help="把 Issue 的当前目标切到 --target")
    write.add_argument("--issue-judgment", type=nonempty, help="整个 Issue 的判断，不受 target 切换影响")
    write.add_argument("--judgment", type=nonempty)
    write.add_argument("--counterexample", type=nonempty)
    write.add_argument("--attempt", type=nonempty, action="append", default=[], help="记一次尝试，可重复")
    write.add_argument("--next", type=nonempty)
    write.add_argument("--decision", type=nonempty, help="下一项检查的什么结果会改变什么决定")
    write.add_argument("--mapping", type=nonempty, help="实际使用的对象对应和适用边界")
    write.add_argument("--evidence", type=nonempty, action="append", default=[], help="原始文件、提交或样本定位器，可重复")
    write.add_argument("--ref", type=nonempty, action="append", default=[], help="本项目的上游 ISSUE@版本，可跨 Issue、可重复")
    write.add_argument("--recheck-of", type=nonempty, help="将 closed 工单重开时，指定待复查的 ISSUE@版本")

    # Cross-issue relations
    write.add_argument("--duplicate-of", "--duplicate", dest="duplicate_of", type=nonempty, help="标记此 Issue 与指定 Issue 重复")
    write.add_argument("--superseded-by", type=nonempty, help="标记此 Issue 已被指定 Issue 取代")
    write.add_argument("--blocked-by", type=nonempty, action="append", default=[], help="声明被指定 Issue 阻断，可重复")
    write.add_argument("--unblock", type=nonempty, action="append", default=[], help="解除指定阻塞 Issue，可重复")
    write.add_argument(
        "--clear-relation", choices=CLEARABLE_RELATIONS, action="append", default=[],
        help="清除当前生效的关系（blocked_by 清空全部阻塞），可重复",
    )

    # Independent verification
    write.add_argument("--verify", choices=VERIFICATION_VERDICTS, help="记录独立验收结论")
    write.add_argument("--reviewed-ref", type=nonempty, help="配合 --verify，指定实际审过的 ISSUE@版本")
    write.add_argument("--checked", type=nonempty, action="append", default=[], help="独立抽查过的锚点或样本，可重复")
    write.add_argument("--unchecked", type=nonempty, help="尚未验证的残余范围或驳回理由")

    # Value layer
    write.add_argument("--hypothesis-value", choices=VALUE_LEVELS, help="假设成立后的潜在影响")
    write.add_argument("--expected-value", choices=VALUE_LEVELS, help="当前投入研究的预期收益")
    write.add_argument("--finding-value", choices=FINDING_VALUES, help="研究结案或复核后的实际结论价值")
    write.add_argument("--info-gain", type=nonempty, help="可消除的不确定性或可决定的下游选择")

    operation = write.add_mutually_exclusive_group()
    operation.add_argument("--create", action="store_true", help="只新建，已有 ID 会报错，省略 ID 时分配 R-* 或 <prefix>-* ID")
    operation.add_argument("--rename", type=nonempty, help="显式修改已有 Issue 的标题，需要 --expect")
    operation.add_argument(
        "--snapshot", type=nonempty, nargs="?", const=True,
        help="保存当前引用及其 SHA-256；省略名称时自动命名为 auto-<日期>-v<版本>",
    )
    operation.add_argument("--tag", type=nonempty)
    operation.add_argument("--undo", type=nonempty, help="按操作引用撤回一次打标")
    write.add_argument("--on", type=nonempty, help="标签目标，默认 Issue 本身，或指定 ISSUE@版本")
    write.add_argument("--chain", action="store_true", help="从 --on 指定的记录在同一 Issue 内沿 --ref 向上游打标")
    write.add_argument("--reason", type=nonempty, help="撤回标签的理由，只用于 --undo")
    return parser


def main(argv=None, *, default_root=ROOT) -> int:
    parser = build_parser(default_root=default_root)
    args = parser.parse_args(argv)
    args.root = args.root.resolve()
    try:
        if args.command == "web":
            from cairn.web import serve
            if not 0 <= args.port <= 65535:
                raise CairnError("--port 需要在 0 到 65535 之间。")
            serve(args.root, args.port)
            return 0
        if args.command == "repair":
            from cairn.repairs import repair_refs
            repair_refs(args)
            return 0
        if args.command == "pin":
            print(pin_excerpt(args.root, args.source, args.path, args.lines))
            return 0
        if args.command == "find":
            return 0 if find(args) else 1
        if args.command == "list":
            list_issues(args)
            return 0
        if args.command == "assets":
            if args.check_hash:
                return 0 if check_asset_hash(args.root, args.query) else 1
            list_assets(args)
            return 0
        if args.command == "prompt":
            prompt(args)
            return 0
        if args.command == "mark-prompt":
            mark_prompt(args)
            return 0
        if args.command == "record":
            record(args)
        elif not args.issue:
            if args.at or args.since or args.check_evidence or args.strict:
                raise CairnError("--at、--since、--check-evidence、--strict 需要指定 Issue ID。")
            queue(args)
        else:
            if args.feedback or args.status:
                raise CairnError("--feedback 和 --status 用于工作队列，省略 Issue ID。")
            if args.strict and not args.check_evidence:
                raise CairnError("--strict 需要与 --check-evidence 一起使用。")
            entries = read_issue(args.root, args.issue)
            if not entries:
                raise CairnError(f"找不到 Issue {args.issue}。")
            return 0 if brief(args, entries) else 1
    except (CairnError, OSError, UnicodeError) as error:
        print(f"cairn: {error}", file=sys.stderr)
        return 1
    return 0


def console_main() -> int:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    return main(default_root=Path.cwd())
