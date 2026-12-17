from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import urlencode
import unittest
from unittest.mock import patch


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from cairn.web import CairnHandler


class CairnWebTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), CairnHandler)
        self.server.root = self.root
        self.server.csrf = "test-token"
        thread = Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def cli(self, *args, code=0):
        result = subprocess.run(
            [sys.executable, "-I", str(REPO_ROOT / "research.py"), "--root", str(self.root), *args],
            capture_output=True, encoding="utf-8",
        )
        self.assertEqual(result.returncode, code, result.stderr)
        return result.stderr if code else result.stdout

    def request(self, path, form=None):
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            if form is None:
                connection.request("GET", path)
            else:
                connection.request("POST", path, urlencode(form), {"Content-Type": "application/x-www-form-urlencoded"})
            response = connection.getresponse()
            return response.status, response.read().decode("utf-8")
        finally:
            connection.close()

    def test_cross_issue_graph_links_and_drift(self):
        self.cli("record", "R-09", "--create", "--title", "输入格式", "--target", "build-a",
                 "--judgment", "按 ID 排序", "--evidence", "sample#order")
        self.cli("record", "R-01", "--create", "--title", "导入任务", "--text", "引用输入格式", "--ref", "R-09@1")
        self.cli("record", "R-02", "--create", "--title", "任务评审", "--text", "检查任务规格", "--ref", "R-01@1")
        self.cli("record", "R-09", "--expect", "R-09@1", "--target", "build-a",
                 "--judgment", "额外检查重复 ID", "--evidence", "sample-b#order")

        status, graph = self.request("/issue/R-09?rev=R-09%401&downstream=1")
        self.assertEqual(status, 200)
        self.assertIn('data-from="R-09@1" data-to="R-01@1" data-cross="true"', graph)
        self.assertIn('data-from="R-01@1" data-to="R-02@1" data-cross="true"', graph)
        self.assertLess(graph.index('data-node="R-09@1"'), graph.index('data-node="R-01@1"'))
        self.assertLess(graph.index('data-node="R-01@1"'), graph.index('data-node="R-02@1"'))
        self.assertIn('href="/issue/R-01?rev=R-01%401&amp;downstream=1#graph"', graph)

        with patch("cairn.views.read_issue", side_effect=AssertionError("重复读取已加载的工单")):
            status, consumer = self.request("/issue/R-01?rev=R-01%401")
        self.assertEqual(status, 200)
        self.assertIn('href="/issue/R-09?rev=R-09%401#record"><code>R-09@1</code>', consumer)
        self.assertIn('href="/issue/R-09?rev=R-09%402#record"><code>R-09@2</code>', consumer)
        self.assertIn("同范围判断有更新", consumer)

    def test_broken_sibling_does_not_hide_healthy_issues(self):
        self.cli("record", "--create", "--title", "正常工单")
        bad = self.root / "research/R-02/000001.md"
        bad.parent.mkdir()
        bad.write_bytes(b"\xff")
        status, html = self.request("/issue/R-01")
        self.assertEqual(status, 200)
        self.assertIn("跳过 R-02", html)
        self.assertIn("正常工单", html)
        self.assertEqual(self.request("/issue/R-02")[0], 400)

    def test_issue_graph_and_archive_lifecycle(self):
        self.cli("record", "R-01", "--create", "--title", "入口 <script>", "--text", "原始记录")
        self.cli("record", "R-01", "--expect", "R-01@1", "--ref", "R-01@1", "--text", "下游记录")
        self.cli("record", "R-01", "--expect", "R-01@2", "--snapshot", "before-archive")
        self.cli("prompt", "R-01", "--save", "--expect", "R-01@3")
        issue_dir = self.root / "research" / "R-01"
        original = {path: path.read_bytes() for path in issue_dir.glob("*.md")}
        status, html = self.request("/issue/R-01?rev=R-01%401&downstream=1")
        self.assertEqual(status, 200)
        self.assertIn("入口 &lt;script&gt;", html)
        self.assertIn('data-from="R-01@1" data-to="R-01@2"', html)

        path = "/issue/R-01/archive"
        form = {"csrf": "wrong-token", "expect": "R-01@3", "action": "archive"}
        self.assertEqual(self.request(path, form)[0], 403)
        self.assertEqual(self.request(path, {**form, "csrf": "test-token", "expect": "R-01@2"})[0], 409)
        self.assertEqual(self.request(path, {**form, "csrf": "test-token"})[0], 303)
        self.assertIn("已归档", self.request("/issue/R-01")[1])
        self.assertNotIn("R-01", self.cli("list"))
        self.assertIn("已归档", self.cli("record", "R-01", "--expect", "R-01@4", "--text", "修改", code=1))
        self.assertIn("快照", self.cli("brief", "R-01", "--at", "before-archive"))
        self.assertIn("提示词版本 1", self.cli("prompt", "R-01"))
        self.assertIn("已归档", self.cli("prompt", "R-01", "--save", "--expect", "R-01@4", code=1))
        self.assertIn("已归档", self.cli("mark-prompt", "PROMPT-R-01@1", "ready", code=1))

        self.assertEqual(self.request(path, {"csrf": "test-token", "expect": "R-01@4", "action": "restore"})[0], 303)
        self.assertIn("R-01 [open]", self.cli("list"))
        self.assertIn("ready", self.cli("mark-prompt", "PROMPT-R-01@1", "ready"))
        self.assertEqual({path: path.read_bytes() for path in original}, original)
