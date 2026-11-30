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
                await session.initialize()
                tools = {item.name: item for item in (await session.list_tools()).tools}
                self.assertEqual(set(tools), {"cairn_brief", "cairn_find", "cairn_record"})
                self.assertTrue(tools["cairn_brief"].annotations.readOnlyHint)
                self.assertTrue(tools["cairn_find"].annotations.readOnlyHint)
                self.assertIn("exit_code", tools["cairn_record"].outputSchema["properties"])
                found = await self.tool(session, "find", query="évidence", source="lab", pin=True)
                locator = f"@lab/notes/source.md#L2 (sha256={sha256(sample).hexdigest()})"
                self.assertIn(locator, found)
                created = await self.tool(session, "record", issue="R-01", title="évidence", status="active",
                                          target="sample", judgment="观察", evidence=[locator])
                self.assertIn("R-01@1", created)
                self.assertIn("R-01 [active]", await self.tool(session, "brief"))
                self.assertIn("[verified]", await self.tool(session, "brief", issue="R-01", check_evidence=True))
                await self.tool(session, "record", issue="R-01", expect="R-01@1", snapshot="before")
                await self.tool(session, "record", issue="R-01", expect="R-01@2", attempt=["一", "二"],
                                ref=["R-01@1"], note="notes/source.md")
                before = await self.tool(session, "brief", issue="R-01", at="before")
                self.assertNotIn("走过的弯路", before)
                current = await self.tool(session, "brief", issue="R-01")
                self.assertIn("[sample] 一", current)
                self.assertIn("[sample] 二", current)
                hits = await self.tool(session, "find", query="évidence originale", issue="R-01")
                self.assertIn("R-01@3", hits)
                tag = await self.tool(session, "record", issue="R-01", expect="R-01@3",
                                      tag="recheck", on="R-01@3", chain=True)
                self.assertIn("操作 ID：R-01@4", tag)
                self.assertIn("R-01@3, R-01@1", tag)
                await self.tool(session, "record", issue="R-01", expect="R-01@4", undo="R-01@4", reason="试验")
                self.assertNotIn("## 标签", await self.tool(session, "brief", issue="R-01"))
                await self.tool(session, "record", feedback_for="R-01", title="反馈", text="复现与期望")
                self.assertIn("F-01 [open]", await self.tool(session, "brief", feedback=True))
                (notes / "source.md").write_bytes(sample + b"changed")
                failed = await session.call_tool("cairn_brief", {"issue": "R-01", "check_evidence": True})
                self.assertTrue(failed.isError, failed)
                self.assertEqual(failed.structuredContent["exit_code"], 1)
                self.assertIn("[hash_mismatch]", failed.structuredContent["stdout"])
                self.assertIn("[hash_mismatch]", failed.content[0].text)

    async def test_structured_errors_and_option_boundaries(self):
        async with stdio_client(self.server_params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                await self.tool(session, "record", issue="R-01", title="--help", text="--root=unrelated")
                found = await self.tool(session, "find", query="--root=unrelated")
                self.assertIn("R-01@1", found)
                await self.tool(session, "record", issue="R-01", expect="R-01@1", next="继续")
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
                    self.assertIn(message, result.content[0].text)
                self.assertIn("读到 R-01@2", await self.tool(session, "brief", issue="R-01"))


if __name__ == "__main__":
    unittest.main()
