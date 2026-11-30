import subprocess
import sys
from hashlib import sha256
import json
from os.path import normcase
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "research.py"


class ResearchCLI(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.run_cli("record", "R-01", "--title", "两版样本对照", "--target", "3.3.0 build-a",
                     "--judgment", "顺序保持", "--evidence", "old.bin#order",
                     "--next", "读下一版本的顺序")

    def run_cli(self, *args, code=0, output=None):
        result = subprocess.run(
            [sys.executable, "-I", str(SCRIPT), "--root", str(self.root), *args],
            capture_output=True, encoding="utf-8", check=False,
        )
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return getattr(result, output or ("stderr" if code else "stdout"))

    def test_snapshot_and_scoped_brief(self):
        self.run_cli("record", "R-01", "--snapshot", "before-upgrade")
        self.run_cli("record", "R-01", "--target", "3.4.0 build-b", "--focus",
                     "--counterexample", "H-07 被证伪", "--evidence", "new.bin#order")
        brief = self.run_cli("brief", "R-01")
        self.assertIn("目标：3.4.0 build-b", brief)
        self.assertIn("## 当前判断\n当前范围暂无记录", brief)
        self.assertIn("[其他目标 3.3.0 build-a] 顺序保持", brief)
        self.assertIn("R-01@3 目标 3.3.0 build-a → 3.4.0 build-b", brief)
        self.assertIn("H-07 被证伪", brief)
        self.assertNotIn("读下一版本的顺序", brief)
        historical = self.run_cli("brief", "R-01", "--at", "before-upgrade")
        self.assertIn("读下一版本的顺序", historical)
        self.assertNotIn("H-07 被证伪", historical)

    def test_snapshot_detects_changed_records(self):
        self.run_cli("record", "R-01", "--snapshot", "saved")
        path = self.root / "research" / "R-01" / "000001.md"
        raw = path.read_bytes()
        path.write_bytes(raw.replace(b"\n", b"\r\n"))
        self.run_cli("brief", "R-01", "--at", "saved")
        path.write_bytes(raw + b"edited")
        self.assertIn("引用与记录不符", self.run_cli("brief", "R-01", "--at", "saved", code=1))

    def test_undo_chain_keeps_independent_same_label(self):
        self.run_cli("record", "R-01", "--target", "3.3.0 build-a", "--attempt", "另一方法", "--ref", "R-01@1")
        batch = self.run_cli("record", "R-01", "--tag", "handoff", "--on", "R-01@2", "--chain")
        self.assertIn("已打标：R-01@2, R-01@1", batch)
        self.assertIn("操作 ID：R-01@3（--undo R-01@3）", batch)
        self.run_cli("record", "R-01", "--tag", "handoff", "--on", "R-01@1")
        self.run_cli("record", "R-01", "--snapshot", "before-undo")
        self.run_cli("record", "R-01", "--undo", "R-01@3", "--reason", "重新选择")
        retried = self.run_cli("record", "R-01", "--undo", "R-01@3")
        self.assertIn("R-01@6", retried)
        self.assertFalse((self.root / "research" / "R-01" / "000007.md").exists())
        brief = self.run_cli("brief", "R-01")
        self.assertIn("R-01@1 `handoff` · R-01@4", brief)
        self.assertNotIn("R-01@2 `handoff`", brief)
        hits = self.run_cli("find", "handoff")
        self.assertIn("R-01@1", hits)
        self.assertNotIn("R-01@2", hits)
        historical = self.run_cli("brief", "R-01", "--at", "before-undo")
        self.assertIn("R-01@2 `handoff` · R-01@3", historical)

    def test_plain_notes_and_required_scope(self):
        note = self.root / "note.md"
        note.write_text("# 普通观察\n\n特殊同义词\n", encoding="utf-8-sig")
        self.run_cli("record", "R-01", "--note", str(note))
        self.assertIn("R-01@2 [Issue 通用]", self.run_cli("find", "特殊同义词"))
        self.assertIn("未找到", self.run_cli("find", "特殊同义词", "--target", "3.3.0"))
        self.assertIn("同时提供 --target 和 --evidence", self.run_cli(
            "record", "R-01", "--judgment", "范围不明", "--evidence", "a.bin", code=1,
        ))
        self.assertIn("找不到本 Issue", self.run_cli(
            "record", "R-01", "--attempt", "引用不存在", "--ref", "R-01@90", code=1,
        ))

    def test_work_queue_stale_write_and_feedback(self):
        self.assertIn("R-01 [open]", self.run_cli("brief"))
        self.run_cli("record", "R-01", "--expect", "R-01@1", "--status", "active")
        self.assertIn("当前 R-01@2", self.run_cli(
            "record", "R-01", "--expect", "R-01@1", "--next", "过期的检查", code=1,
        ))
        self.assertIn("F-01@1", self.run_cli("record", "--feedback-for", "R-01", "--title", "读不到证据",
                                            "--text", "复现：改路径。实际：打开失败。期望：提示缺失。"))
        self.assertIn("关联 R-01", self.run_cli("brief", "--feedback"))
        self.assertIn("改路径", self.run_cli("brief", "F-01"))
        self.run_cli("record", "R-01", "--expect", "R-01@2", "--status", "closed", "--text", "已验证")
        detail = self.run_cli("brief", "R-01")
        self.assertIn("已验证", detail)
        self.assertNotIn("## 下一步", detail)
        self.assertIn("R-01 [closed]", self.run_cli("brief", "--status", "closed"))
        self.assertNotIn("R-01 [closed]", self.run_cli("brief"))

    def test_attempts_keep_each_value_and_read_single_attempt(self):
        self.run_cli("record", "R-01", "--attempt", "旧的单条尝试")
        self.run_cli("record", "R-01", "--attempt", "第一条尝试", "--attempt", "第二条尝试")
        detail = self.run_cli("brief", "R-01")
        self.assertIn("- R-01@2 [3.3.0 build-a] 旧的单条尝试", detail)
        self.assertIn("- R-01@3 [3.3.0 build-a] 第一条尝试", detail)
        self.assertIn("- R-01@3 [3.3.0 build-a] 第二条尝试", detail)
        self.assertIn("· 第一条尝试", self.run_cli("find", "第一条尝试"))
        self.assertIn("· 第二条尝试", self.run_cli("find", "第二条尝试"))

    def test_external_source_search_relocation_and_hash(self):
        root = self.root / "external"
        root.mkdir()
        evidence = root / "results.md"
        content = "# 研究\r\n特殊版本\r\n再查特殊版本\r\n".encode("utf-8-sig")
        evidence.write_bytes(content)
        (root / "unregistered.md").write_bytes(content)
        config = self.root / "research" / "sources.json"
        config.write_text(json.dumps({"lab": {"root": "external", "paths": ["results.md"]}}), encoding="utf-8")
        results = self.run_cli("find", "特殊版本", "--source", "lab")
        self.assertIn("@lab/results.md#L2", results)
        self.assertNotIn("unregistered", results)
        self.assertNotIn("sha256=", results)
        pinned = self.run_cli("find", "特殊版本", "--source", "lab", "--pin")
        digest = sha256(content).hexdigest()
        self.assertIn(f"@lab/results.md#L2 (sha256={digest})", pinned)
        self.assertIn(f"@lab/results.md#L3 (sha256={digest})", pinned)
        self.assertIn("需要与 --source 一起使用", self.run_cli("find", "特殊版本", "--pin", code=1))
        locator = next(row.split(" [外部笔记", 1)[0] for row in pinned.splitlines() if "#L2 " in row)
        self.run_cli("record", "R-02", "--title", "引用旧资料", "--target", "build-b", "--judgment", "已核对",
                     "--evidence", locator)
        self.assertIn("[verified]", self.run_cli("brief", "R-02", "--check-evidence"))
        relocated = root.rename(self.root / "moved")
        config.write_text(json.dumps({"lab": {"root": "moved", "paths": ["results.md"]}}), encoding="utf-8")
        self.assertIn(normcase(str(relocated)), normcase(self.run_cli("brief", "R-02", "--check-evidence")))
        (relocated / evidence.name).write_bytes(content + b"changed")
        self.assertIn("[hash_mismatch]", self.run_cli("brief", "R-02", "--check-evidence", code=1, output="stdout"))
        (relocated / evidence.name).unlink()
        self.assertIn("[missing]", self.run_cli("brief", "R-02", "--check-evidence", code=1, output="stdout"))


if __name__ == "__main__":
    unittest.main()
