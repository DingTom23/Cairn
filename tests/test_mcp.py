import asyncio
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

try:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
except ModuleNotFoundError as error:
    if error.name != "mcp":
        raise
    raise unittest.SkipTest("Install requirements-mcp.txt to test the MCP server.") from None


SCRIPT = Path(__file__).resolve().parents[1] / "research_mcp.py"


class CairnMCP(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.server_params = StdioServerParameters(
            command=sys.executable, args=["-I", str(SCRIPT), "--root", str(self.root)],
        )

    async def tool(self, session, name, **arguments):
        result = await session.call_tool(f"cairn_{name}", arguments)
        self.assertFalse(result.isError, result)
        self.assertEqual(result.structuredContent["exit_code"], 0)
        return result.structuredContent["stdout"]

    async def test_stdio_research_and_feedback(self):
        notes = self.root / "notes"
        notes.mkdir()
        sample = "# Source\névidence originale\n".encode("utf-8")
        (notes / "source.md").write_bytes(sample)
        (self.root / "research").mkdir()
        (self.root / "research/sources.json").write_text(
            json.dumps({"lab": {"root": ".", "paths": ["notes"]}}), encoding="utf-8",
        )
        async with stdio_client(self.server_params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                init_result = await session.initialize()
                for expected_instr in ("cairn_list", "open", "active", "paused", "closed", "text", "note"):
                    self.assertIn(expected_instr, init_result.instructions)
                self.assertIn(str(self.root.resolve() / "research" / "sources.json"), init_result.instructions)
                tools = {item.name: item for item in (await session.list_tools()).tools}
                self.assertEqual(set(tools), {"cairn_brief", "cairn_list", "cairn_find", "cairn_pin", "cairn_record",
                                              "cairn_assets", "cairn_prompt", "cairn_save_prompt", "cairn_mark_prompt"})
                self.assertTrue(tools["cairn_brief"].annotations.readOnlyHint)
                self.assertTrue(tools["cairn_list"].annotations.readOnlyHint)
                self.assertTrue(tools["cairn_find"].annotations.readOnlyHint)
                self.assertIn("exit_code", tools["cairn_record"].outputSchema["properties"])
                schema = tools["cairn_record"].inputSchema
                self.assertEqual(schema["properties"]["evidence"]["type"], "array")
                self.assertEqual(schema["properties"]["evidence"]["items"]["type"], "string")
                self.assertNotIn("evidence", schema.get("required", []))
                self.assertIn("even if assets are supplied", schema["properties"]["asset_query"]["description"])
                self.assertIn("only with undo", schema["properties"]["reason"]["description"])
                found = await self.tool(session, "find", query="évidence", source="lab", pin=True)
                digest = sha256("évidence originale".encode()).hexdigest()
                locator = f"@lab/notes/source.md#L2 (excerpt-sha256={digest})"
                self.assertIn(locator, found)
                self.assertEqual(locator, (await self.tool(session, "pin", source="lab", path="notes/source.md", lines=2)).strip())
                created = await self.tool(session, "record", issue="R-01", create=True, title="évidence", status="active",
                                          target="sample", judgment="观察", evidence=locator)
                self.assertIn("R-01@1", created)
                self.assertIn("R-01 [active]", await self.tool(session, "brief"))
                self.assertIn("[verified]", await self.tool(session, "brief", issue="R-01", check_evidence=True))
                await self.tool(session, "record", issue="R-01", expect="R-01@1", snapshot="before", evidence=None)
                await self.tool(session, "record", issue="R-01", expect="R-01@2", attempt=["一", "二"],
                                ref=["R-01@1"], note="notes/source.md")
                before = await self.tool(session, "brief", issue="R-01", at="before")
                self.assertNotIn("走过的弯路", before)
                current = await self.tool(session, "brief", issue="R-01")
                self.assertIn("[sample] 一", current)
                self.assertIn("[sample] 二", current)
                hits = await self.tool(session, "find", query="évidence originale", issue="R-01")
                self.assertIn("R-01@3", hits)
                downstream = await self.tool(session, "find", downstream="R-01@1")
                self.assertIn("直接引用 · R-01@1 → R-01@3", downstream)
                tag = await self.tool(session, "record", issue="R-01", expect="R-01@3",
                                      tag="recheck", on="R-01@3", chain=True)
                self.assertIn("操作 ID：R-01@4", tag)
                self.assertIn("R-01@3, R-01@1", tag)
                invalid = await session.call_tool("cairn_record", {
                    "issue": "R-01", "expect": "R-01@4", "text": "一般说明", "reason": "一般理由",
                })
                self.assertTrue(invalid.isError)
                self.assertIn("普通说明请用 text", invalid.structuredContent["stderr"])
                await self.tool(session, "record", issue="R-01", expect="R-01@4", undo="R-01@4", reason="试验")
                self.assertNotIn("## 标签", await self.tool(session, "brief", issue="R-01"))
                await self.tool(session, "record", feedback_for="R-01", title="反馈", text="复现与期望")
                self.assertIn("F-01 [open]", await self.tool(session, "brief", feedback=True))
                await self.tool(session, "record", issue="R-02", create=True, title="legacy", target="sample",
                                judgment="legacy reference", evidence=[f"@lab/notes/source.md#L2 (sha256={sha256(sample).hexdigest()})"])
                (notes / "source.md").write_bytes(sample + b"changed")
                self.assertIn("[verified]", await self.tool(session, "brief", issue="R-01", check_evidence=True))
                # Evidence problems are reported in the brief, not as a failed tool call (F-05).
                flagged = await self.tool(session, "brief", issue="R-02", check_evidence=True)
                self.assertIn("[hash_mismatch]", flagged)
                self.assertIn("未通过：[hash_mismatch] ×1", flagged)
                failed = await session.call_tool("cairn_brief", {"issue": "R-02", "check_evidence": True, "strict": True})
                self.assertTrue(failed.isError, failed)
                self.assertEqual(failed.structuredContent["exit_code"], 1)
                self.assertIn("[hash_mismatch]", failed.content[0].text)
                auto = await self.tool(session, "record", issue="R-02", expect="R-02@1", snapshot=True)
                self.assertIn("快照名：auto-", auto)
                await self.tool(session, "record", issue="R-02", expect="R-02@2", status="closed",
                                verify="confirmed", reviewed_ref="R-02@1", checked=["原样本"])
                await self.tool(session, "record", issue="R-02", expect="R-02@3", status="open",
                                recheck_of="R-02@1", text="换样本复查")
                handoff = await self.tool(session, "brief", issue="R-02")
                self.assertIn("读到 R-02@4 · 待复核", handoff)
                self.assertIn("find --downstream R-02@1", handoff)

    async def test_asset_intake_and_brief_over_stdio(self):
        (self.root / "research").mkdir()
        (self.root / "catalog.csv").write_text("name,module\n", encoding="utf-8")
        (self.root / "research" / "assets.json").write_text(json.dumps({"assets": [
            {"ref": "ASSET-NAMES@1", "purpose": "UI 名称查询", "entry": "catalog.csv",
             "usage": "按名称检索", "applies_to": ["build-a"]},
            {"ref": "ASSET-LABELS@1", "purpose": "替代字段索引", "entry": "catalog.csv",
             "usage": "按字段检索", "applies_to": ["build-b"]},
        ]}), encoding="utf-8")
        async with stdio_client(self.server_params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                target = "build-a（已上线）"
                listing = await self.tool(session, "assets", target=target, build="build-a")
                self.assertIn("ASSET-NAMES@1", listing)
                self.assertLess(listing.index("ASSET-NAMES@1"), listing.index("ASSET-LABELS@1"))
                self.assertIn("目标匹配", listing)
                self.assertIn("适用构建不同", listing)
                blocked = await session.call_tool("cairn_record", {
                    "create": True, "title": "定位入口",
                    "assets": [{"ref": "ASSET-NAMES@1", "purpose": "查字段"}],
                })
                self.assertTrue(blocked.isError)
                self.assertIn("--asset-query", blocked.structuredContent["stderr"])
                self.assertIn("即使已声明 assets", blocked.structuredContent["stderr"])
                self.assertFalse((self.root / "research" / "R-01").exists())
                created = await self.tool(session, "record", create=True, title="定位入口", target=target, build="build-a",
                                          asset_query="名称", assets=[{"ref": "ASSET-NAMES@1", "purpose": "查字段=显示名称"}])
                self.assertIn("R-01@1", created)
                await self.tool(session, "record", issue="R-01", expect="R-01@1", asset_usage=[
                    {"ref": "ASSET-NAMES@1", "outcome": "used", "reason": "打开名称索引"},
                ])
                preview = await self.tool(session, "prompt", issue="R-01", preview=True)
                self.assertIn("提示词预览", preview)
                self.assertIn("构建 build-a", preview)
                self.assertIn("[目标匹配]", preview)
                self.assertIn("执行中可自行查找其他资产", preview)
                self.assertIn("已使用 · 打开名称索引", preview)
                self.assertFalse((self.root / "prompts" / "issues").exists())
                ref = "PROMPT-R-01@1"
                saved = await self.tool(session, "save_prompt", issue="R-01", expect="R-01@2", from_ref="R-01@1")
                self.assertIn(ref, saved)
                self.assertIn("派发状态 draft", saved)
                await self.tool(session, "mark_prompt", prompt_ref=ref, status="ready")
                missing = await session.call_tool("cairn_mark_prompt", {"prompt_ref": ref, "status": "dispatched"})
                self.assertTrue(missing.isError)
                self.assertIn("--recipient", missing.structuredContent["stderr"])
                await self.tool(session, "mark_prompt", prompt_ref=ref, status="dispatched", recipient="reviewer-a")
                failed = await session.call_tool("cairn_record", {
                    "issue": "R-01", "expect": "R-01@2", "prompt_ref": ref, "dispatch_event": "done",
                })
                self.assertTrue(failed.isError)
                self.assertIn("缺少本次派发的资产回执：ASSET-NAMES@1", failed.structuredContent["stderr"])
                await self.tool(session, "record", issue="R-01", expect="R-01@2", status="active", prompt_ref=ref)
                queued = await self.tool(session, "prompt", status="in-flight")
                self.assertIn("接收人 reviewer-a", queued)
                await self.tool(
                    session, "record", issue="R-01", expect="R-01@3", prompt_ref=ref, dispatch_event="done",
                    assets=[{"ref": "ASSET-LABELS@1", "purpose": "用替代索引交叉验证"}],
                    asset_usage=[
                        {"ref": "ASSET-NAMES@1", "outcome": "skipped", "reason": "改用字段索引"},
                        {"ref": "ASSET-LABELS@1", "outcome": "used", "reason": "查到显示名称"},
                    ],
                )
        async with stdio_client(self.server_params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                brief = await self.tool(session, "brief", issue="R-01")
                self.assertIn("本单用途 查字段=显示名称", brief)
                self.assertIn("跳过 · 改用字段索引", brief)
                self.assertIn("`ASSET-LABELS@1` 已使用 · 查到显示名称", brief)
                prompt = await self.tool(session, "prompt", issue="R-01")
                self.assertIn("工单状态 active · 生成依据 `R-01@2`", prompt)
                self.assertIn("派发状态 done · 接收人 reviewer-a · 资产回执 1/1", prompt)

    async def test_asset_hash_checks_exact_revision_over_stdio(self):
        (self.root / "research").mkdir()
        entry = self.root / "index.csv"
        entry.write_bytes(b"name,category\n")
        digest = sha256(entry.read_bytes()).hexdigest()
        asset = {"ref": "ASSET-INDEX@1", "purpose": "索引", "entry": entry.name, "usage": "检索"}
        (self.root / "research" / "assets.json").write_text(json.dumps({"assets": [
            {**asset, "sha256": digest.upper()},
            {**asset, "ref": "ASSET-INDEX@2"},
            {**asset, "ref": "ASSET-INDEX@3", "entry": "research", "sha256": digest},
        ]}), encoding="utf-8")
        async with stdio_client(self.server_params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                verified = await self.tool(session, "assets", query="ASSET-INDEX@1", check_hash=True)
                self.assertIn(f"[verified] sha256={digest}", verified)

                listing = await self.tool(session, "assets", query="ASSET-INDEX@1")
                self.assertNotIn("[verified]", listing)
                entry.write_bytes(b"name,changed\n")
                mismatch = await session.call_tool("cairn_assets", {"query": "ASSET-INDEX@1", "check_hash": True})
                self.assertTrue(mismatch.isError)
                self.assertIn("[hash_mismatch]", mismatch.structuredContent["stdout"])
                entry.unlink()
                for revision, expected in [(1, "missing"), (2, "no_hash"), (3, "not_file")]:
                    result = await session.call_tool("cairn_assets", {
                        "query": f"ASSET-INDEX@{revision}", "check_hash": True,
                    })
                    self.assertTrue(result.isError)
                    self.assertIn(f"[{expected}]", result.structuredContent["stdout"])
                partial = await session.call_tool("cairn_assets", {"query": "ASSET-INDEX", "check_hash": True})
                self.assertTrue(partial.isError)
                self.assertIn("需要一个完整的资产引用", partial.structuredContent["stderr"])

    async def test_structured_errors_and_option_boundaries(self):
        async with stdio_client(self.server_params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                await self.tool(session, "record", issue="R-01", create=True, title="--help", text="--root=unrelated")
                found = await self.tool(session, "find", query="--root=unrelated")
                self.assertIn("R-01@1", found)
                await self.tool(session, "record", expect="R-01@1", next="继续")
                checks = (
                    ("cairn_record", {"issue": "R-01", "expect": "R-01@1", "next": "过期"}, 1, "版本冲突"),
                    ("cairn_record", {"issue": "R-01", "note": "../outside.md"}, None, "项目目录内"),
                    ("cairn_brief", {"issue": "R-99"}, 1, "找不到 Issue"),
                    ("cairn_brief", {"issue": "--help"}, 1, "无效的 Issue ID"),
                )
                for name, args, code, message in checks:
                    result = await session.call_tool(name, args)
                    self.assertTrue(result.isError, result)
                    self.assertEqual(result.structuredContent["exit_code"], code)
                    self.assertIn(message, result.structuredContent["stderr"])
                    self.assertTrue(result.content[0].text.startswith(f"{name}: "))
                    self.assertIn(message, result.content[0].text)
                invalid_limit = await session.call_tool("cairn_prompt", {"limit": 0})
                self.assertTrue(invalid_limit.isError)
                self.assertEqual(invalid_limit.structuredContent["exit_code"], 2)
                self.assertIn("usage: cairn prompt", invalid_limit.structuredContent["stderr"])
                self.assertEqual(invalid_limit.content[0].text, "cairn_prompt: limit 需要正整数。")
                self.assertIn("读到 R-01@2", await self.tool(session, "brief", issue="R-01"))

    async def test_parallel_calls_and_large_responses(self):
        async with stdio_client(self.server_params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                await self.tool(session, "record", create=True, title="原始工单")
                await self.tool(session, "list")
                await self.tool(session, "record", expect="R-01@1", rename="更新后工单")
                instructions = "长文本" * 12000
                listing, preview, detail = await asyncio.gather(
                    self.tool(session, "list"),
                    self.tool(session, "prompt", issue="R-01", preview=True, instructions=instructions),
                    self.tool(session, "brief", issue="R-01"),
                )
                self.assertIn("更新后工单", listing)
                self.assertNotIn("长文本", listing)
                self.assertIn(instructions, preview)
                self.assertIn("读到 R-01@2", detail)
                self.assertNotIn("长文本", detail)

    async def test_multi_project_queue_and_write_isolation(self):
        config = self.root / "projects.json"
        config.write_text(json.dumps({"alpha": "checkout a", "beta": "checkout b"}), encoding="utf-8")
        for directory in ("checkout a", "checkout b"):
            (self.root / directory).mkdir()
        params = StdioServerParameters(command=sys.executable, args=["-I", str(SCRIPT), "--projects-config", str(config)])
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                initialized = await session.initialize()
                for project, folder in (("alpha", "checkout a"), ("beta", "checkout b")):
                    path = self.root.resolve() / folder / "research" / "sources.json"
                    self.assertIn(f"project={project!r} · {path}", initialized.instructions)
                missing_source = await session.call_tool("cairn_pin", {
                    "project": "beta", "source": "lab", "path": "notes/sample.md", "lines": 1,
                })
                self.assertTrue(missing_source.isError)
                self.assertIn(str(self.root.resolve() / "checkout b" / "research" / "sources.json"),
                              missing_source.structuredContent["stderr"])
                for project in ("alpha", "beta"):
                    created = await self.tool(session, "record", project=project, create=True, title=f"{project} title")
                    self.assertIn(f"{project}/R-01@1", created)
                cross_prompt = await session.call_tool("cairn_save_prompt", {
                    "project": "alpha", "issue": "alpha/R-01", "expect": "alpha/R-01@1", "from_ref": "beta/R-01@1",
                })
                self.assertTrue(cross_prompt.isError)
                self.assertIn("不匹配", cross_prompt.structuredContent["stderr"])
                await self.tool(session, "save_prompt", issue="R-01", expect="alpha/R-01@1")
                await self.tool(session, "mark_prompt", prompt_ref="alpha/PROMPT-R-01@1", status="ready")
                self.assertIn("尚未保存派发提示词", await self.tool(session, "prompt", issue="beta/R-01"))
                queue = await self.tool(session, "brief")
                self.assertIn("## alpha\nalpha/R-01 [open]", queue)
                self.assertIn("## beta\nbeta/R-01 [open]", queue)
                ambiguous = await session.call_tool("cairn_brief", {"issue": "R-01"})
                self.assertTrue(ambiguous.isError)
                self.assertIn("alpha/R-01、beta/R-01", ambiguous.structuredContent["stderr"])
                missing = await session.call_tool("cairn_brief", {"issue": "R-99"})
                self.assertTrue(missing.isError)
                self.assertIn("找不到 Issue R-99", missing.structuredContent["stderr"])
                checks = (
                    ({"issue": "R-01", "expect": "R-01@1", "next": "no project"}, "请选择"),
                    ({"issue": "alpha/R-02", "create": True, "title": "no project"}, "明确指定 project"),
                    ({"project": "gamma", "issue": "R-01", "next": "unknown project"}, "请选择"),
                    ({"project": "beta", "issue": "R-01", "expect": "alpha/R-01@1", "next": "wrong project"}, "不匹配"),
                    ({"issue": "beta/R-01", "expect": "alpha/R-01@1", "next": "wrong issue project"}, "不匹配"),
                    ({"project": "beta", "issue": "R-01", "next": "no revision"}, "需要 expect"),
                )
                for args, expected in checks:
                    result = await session.call_tool("cairn_record", args)
                    self.assertTrue(result.isError, result)
                    self.assertIn(expected, result.structuredContent["stderr"])
                detail = await session.call_tool("cairn_brief", {"issue": "beta/R-01"})
                self.assertFalse(detail.isError)
                self.assertEqual(detail.structuredContent["project"], "beta")
                self.assertIn("读到 beta/R-01@1", detail.structuredContent["stdout"])
                renamed = await self.tool(session, "record", expect="alpha/R-01@1", rename="alpha new title")
                self.assertIn("alpha/R-01@2", renamed)
                matches = await self.tool(session, "find", project="alpha", query="alpha new title")
                self.assertIn("alpha/R-01@2", matches)
                self.assertNotIn("alpha new title", await self.tool(session, "brief", project="beta", issue="R-01"))
                self.assertFalse((self.root / "checkout b/research/R-01/000002.md").exists())

                listing = await self.tool(session, "list")
                self.assertIn("## alpha\nalpha/R-01 [open] alpha new title", listing)
                self.assertIn("## beta\nbeta/R-01 [open] beta title", listing)

                await self.tool(session, "record", project="alpha", issue="R-01", expect="alpha/R-01@2",
                                text="采用首条记录", ref=["alpha/R-01@1"])
                downstream = await self.tool(session, "find", downstream="alpha/R-01@1")
                self.assertIn("alpha/R-01@1 → alpha/R-01@3", downstream)
                empty = await self.tool(session, "find", project="beta", downstream="beta/R-01@1")
                self.assertIn("beta/R-01@1 无已登记的下游引用", empty)
                wrong_project = await session.call_tool("cairn_find", {
                    "project": "beta", "downstream": "alpha/R-01@1",
                })
                self.assertTrue(wrong_project.isError, wrong_project)
                self.assertIn("不匹配", wrong_project.structuredContent["stderr"])

                await self.tool(session, "record", project="alpha", create=True, prefix="UPX0", title="alpha upx issue")
                await self.tool(session, "record", project="alpha", issue="UPX0-01", expect="alpha/UPX0-01@1",
                                text="采用另一工单的记录", ref=["alpha/R-01@3"])
                downstream = await self.tool(session, "find", project="alpha", downstream="alpha/R-01@1")
                self.assertIn("alpha/R-01@1 → alpha/R-01@3 → alpha/UPX0-01@2", downstream)
                self.assertIn("引用 `alpha/R-01@3`", await self.tool(session, "brief", issue="UPX0-01"))
                cross_ref = await session.call_tool("cairn_record", {
                    "project": "alpha", "issue": "UPX0-01", "expect": "alpha/UPX0-01@2",
                    "ref": ["beta/R-01@1"],
                })
                self.assertTrue(cross_ref.isError, cross_ref)
                self.assertIn("不匹配", cross_ref.structuredContent["stderr"])
                cross_rel = await session.call_tool("cairn_record", {
                    "project": "alpha", "issue": "alpha/UPX0-01", "expect": "alpha/UPX0-01@2",
                    "blocked_by": ["beta/R-01"],
                })
                self.assertTrue(cross_rel.isError)
                self.assertIn("不匹配", cross_rel.structuredContent["stderr"])

    async def test_one_registered_project_accepts_unqualified_calls(self):
        config = self.root / "projects.json"
        config.write_text(json.dumps({"FallenDoll": "."}), encoding="utf-8")
        params = StdioServerParameters(command=sys.executable, args=["-I", str(SCRIPT), "--projects-config", str(config)])
        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                created = await self.tool(session, "record", create=True, title="Existing workflow")
                self.assertIn("FallenDoll/R-01@1", created)
                self.assertIn("FallenDoll/R-01@1", await self.tool(session, "brief", issue="R-01"))
                updated = await self.tool(session, "record", issue="R-01", expect="R-01@1", text="普通追加")
                self.assertIn("FallenDoll/R-01@2", updated)
                prompt = await self.tool(session, "save_prompt", issue="R-01", expect="R-01@2")
                self.assertIn("FallenDoll/PROMPT-R-01@1", prompt)

    async def test_single_project_list_prefix_dedup_note_relations_verify_value(self):
        async with stdio_client(self.server_params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                first = await self.tool(
                    session, "record", create=True, prefix="UPX0",
                    title="分析 UPX0 节区结构", status="active",
                    hypothesis_value="high", expected_value="high", info_gain="决定是否继续逆向打包器",
                )
                self.assertIn("UPX0-01@1", first)

                missing_expect = await session.call_tool("cairn_record", {"issue": "UPX0-01", "text": "忘记传 expect"})
                self.assertTrue(missing_expect.isError)
                self.assertIn("需要 --expect UPX0-01@1", missing_expect.structuredContent["stderr"])

                inline_note = await session.call_tool("cairn_record", {
                    "issue": "UPX0-01", "expect": "UPX0-01@1", "note": "第一行正文\n第二行正文",
                })
                self.assertTrue(inline_note.isError)
                self.assertIn("请改用 text", inline_note.structuredContent["stderr"])

                dup_reject = await session.call_tool("cairn_record", {
                    "create": True, "prefix": "UPX0", "title": "分析UPX0节区结构",
                })
                self.assertTrue(dup_reject.isError)
                self.assertIn("疑似重复", dup_reject.structuredContent["stderr"])

                second = await self.tool(
                    session, "record", create=True, prefix="UPX0", force=True,
                    title="分析UPX0节区结构（补充）", status="closed", duplicate_of="UPX0-01",
                )
                self.assertIn("UPX0-02@1", second)

                verified = await self.tool(
                    session, "record", issue="UPX0-01", expect="UPX0-01@1",
                    verify="partial", checked=["header@0x100"], unchecked="未抽查 3.4.5 beta",
                    finding_value="negative-gold", status="closed",
                )
                self.assertIn("UPX0-01@2", verified)

                listing = await self.tool(session, "list")
                self.assertIn("UPX0-01 [closed]", listing)
                self.assertIn("[ver:partial]", listing)
                self.assertIn("[find:negative-gold]", listing)
                self.assertIn("[dup→UPX0-01]", listing)

                detail = await self.tool(session, "brief", issue="UPX0-01")
                self.assertIn("## 独立验收", detail)
                self.assertIn("未验残余：未抽查 3.4.5 beta", detail)
                self.assertIn("## 价值评估", detail)
                self.assertIn("结论重要性：negative-gold", detail)
                self.assertIn("重复来源：`UPX0-02` [closed]", detail)


if __name__ == "__main__":
    unittest.main()
