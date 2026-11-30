from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "research.py"
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from cairn.store import create_auto_entry  # noqa: E402


class CairnFeaturesTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def run_cli(self, *args, code=0, output=None):
        result = subprocess.run(
            [sys.executable, "-I", str(SCRIPT), "--root", str(self.root), *args],
            capture_output=True, encoding="utf-8", check=False,
        )
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return getattr(result, output or ("stderr" if code else "stdout"))

    def test_mandatory_expect_on_existing_issue_operations(self):
        self.run_cli("record", "R-01", "--create", "--title", "强制 expect 基线", "--text", "初始记录")
        for extra in (
            ("--text", "静默追加"),
            ("--snapshot", "snap1"),
            ("--tag", "t1"),
            ("--rename", "新名字"),
        ):
            err = self.run_cli("record", "R-01", *extra, code=1)
            self.assertIn("--expect", err)
        self.run_cli("record", "R-01", "--expect", "R-01@1", "--tag", "t1")
        err_undo = self.run_cli("record", "R-01", "--undo", "R-01@2", "--reason", "测试", code=1)
        self.assertIn("--expect R-01@2", err_undo)

    def test_prefix_auto_allocation_and_collision_retry(self):
        out1 = self.run_cli("record", "--create", "--prefix", "UPX0", "--title", "解析 UPX0 节区头结构")
        self.assertIn("UPX0-01@1", out1)
        out2 = self.run_cli("record", "--create", "--prefix", "UPX0", "--title", "验证 UPX0 动态解压分支")
        self.assertIn("UPX0-02@1", out2)

        # Simulate a concurrent writer creating UPX0-03 right as auto-allocation starts from 03
        (self.root / "research" / "UPX0-03").mkdir(parents=True)
        (self.root / "research" / "UPX0-03" / "000001.md").write_text(
            '---\n{"kind":"note","title":"并发抢占"}\n---\n', encoding="utf-8",
        )
        # create_auto_entry should skip UPX0-03 and land UPX0-04 cleanly
        issue, ref = create_auto_entry(self.root, "UPX0", {"kind": "note", "title": "顺延分配"})
        self.assertEqual(issue, "UPX0-04")
        self.assertEqual(ref, "UPX0-04@1")

        bad_prefix = self.run_cli("record", "--create", "--prefix", "bad-prefix", "--title", "无效前缀", code=1)
        self.assertIn("无效前缀", bad_prefix)
        wrong_prefix_usage = self.run_cli("record", "R-99", "--create", "--prefix", "UPX0", "--title", "带ID不能用prefix", code=1)
        self.assertIn("--prefix", wrong_prefix_usage)

    def test_duplicate_title_detection_and_force_override(self):
        self.run_cli("record", "--create", "--prefix", "UPX0", "--title", "分析 UPX0 数据区 3.4 迁移规则", "--status", "closed", "--text", "已关闭也查重")
        dup_zh = self.run_cli("record", "--create", "--prefix", "UPX0", "--title", "分析UPX0数据区3.4迁移规则", code=1)
        self.assertIn("疑似重复", dup_zh)
        self.assertIn("UPX0-01 [closed]", dup_zh)
        self.assertIn("--force", dup_zh)

        forced = self.run_cli("record", "--create", "--prefix", "UPX0", "--force", "--title", "分析UPX0数据区3.4迁移规则")
        self.assertIn("UPX0-02@1", forced)

        self.run_cli("record", "--create", "--title", "Parse exception table layout")
        dup_en = self.run_cli("record", "--create", "--title", "Parse exception-table layout!", code=1)
        self.assertIn("疑似重复", dup_en)

        self.run_cli("record", "--create", "--title", "解析 UPX0 压缩节区数据格式")
        dup_fuzzy = self.run_cli("record", "--create", "--title", "UPX0 压缩节区数据格式解析", code=1)
        self.assertIn("疑似重复", dup_fuzzy)

    def test_list_returns_all_issues_without_truncation_and_filters(self):
        topics = [
            "异常表步长对齐检查",
            "全局标识符枚举统计",
            "客户端资源清单校验",
            "黑屏初始化链路追踪",
            "脚本虚拟机指令集解码",
            "网络协议校验和逆向",
            "动态内存补丁入口定位",
            "崩溃转储堆栈符号恢复",
            "内核驱动通讯接口审计",
            "离线资源分包压缩格式",
            "多线程状态竞争复现",
        ]
        for i, topic in enumerate(topics, 1):
            prefix = "UPX0" if i <= 4 else "R"
            status = "closed" if i % 3 == 0 else "active" if i % 2 == 0 else "open"
            self.run_cli("record", "--create", "--prefix", prefix, "--title", topic, "--status", status, "--text", "内容")

        full = self.run_cli("list")
        for topic in topics:
            self.assertIn(topic, full)
        self.assertIn("共 11 条", full)

        upx_only = self.run_cli("list", "--prefix", "UPX0")
        self.assertIn("UPX0-04", upx_only)
        self.assertNotIn("R-01", upx_only)
        self.assertIn("共 4 条", upx_only)

        limited = self.run_cli("list", "--limit", "3")
        self.assertIn("另有 8 条", limited)

    def test_note_vs_text_errors_and_empty_hint(self):
        self.run_cli("record", "R-01", "--create", "--title", "正文报错测试")
        err_inline = self.run_cli("record", "R-01", "--expect", "R-01@1", "--note", "这是一段很长的内联分析正文而不是文件路径", code=1)
        self.assertIn("找不到 --note 文件", err_inline)
        self.assertIn("改用 --text", err_inline)

        err_multiline = self.run_cli("record", "R-01", "--expect", "R-01@1", "--note", "第一行\n第二行", code=1)
        self.assertIn("改用 --text", err_multiline)

        err_empty = self.run_cli("record", "R-01", "--expect", "R-01@1", code=1)
        self.assertIn("--text", err_empty)
        self.assertIn("--note", err_empty)

    def test_cross_issue_relations_and_snapshot_isolation(self):
        self.run_cli("record", "R-01", "--create", "--title", "主线问题", "--status", "active")
        self.run_cli("record", "R-02", "--create", "--title", "依赖前提", "--status", "open")
        self.run_cli("record", "R-03", "--create", "--title", "旧版方案", "--status", "active")

        self.assertIn("不能指向当前 Issue 自身", self.run_cli(
            "record", "R-01", "--expect", "R-01@1", "--blocked-by", "R-01", code=1,
        ))
        self.assertIn("不存在", self.run_cli(
            "record", "R-01", "--expect", "R-01@1", "--duplicate-of", "R-99", code=1,
        ))

        self.run_cli("record", "R-01", "--expect", "R-01@1", "--blocked-by", "R-02")
        self.run_cli("record", "R-01", "--expect", "R-01@2", "--snapshot", "while-blocked")
        self.run_cli("record", "R-01", "--expect", "R-01@3", "--unblock", "R-02", "--text", "已解除依赖")
        self.run_cli("record", "R-03", "--expect", "R-03@1", "--status", "closed", "--superseded-by", "R-01")

        brief_now = self.run_cli("brief", "R-01")
        self.assertIn("取代了：`R-03` [closed]", brief_now)
        self.assertNotIn("被阻断于", brief_now)
        self.assertIn("R-01@4 解除阻塞 [Issue 通用] R-02", brief_now)

        brief_snap = self.run_cli("brief", "R-01", "--at", "while-blocked")
        self.assertIn("被阻断于：`R-02` [open]", brief_snap)

        listing = self.run_cli("list")
        self.assertIn("R-03 [closed] 旧版方案 [sup→R-01]", listing)

    def test_independent_verification_lifecycle(self):
        self.run_cli("record", "R-01", "--create", "--title", "待验收问题", "--target", "3.4.0", "--judgment", "初判成立", "--evidence", "a.bin")
        self.assertIn("未独立验收", self.run_cli("brief", "R-01"))

        self.assertIn("必须用 --unchecked", self.run_cli(
            "record", "R-01", "--expect", "R-01@1", "--verify", "partial", "--checked", "样本A", code=1,
        ))
        self.assertIn("至少提供 --checked 抽查项或 --evidence", self.run_cli(
            "record", "R-01", "--expect", "R-01@1", "--verify", "confirmed", code=1,
        ))
        self.assertIn("驳回原因", self.run_cli(
            "record", "R-01", "--expect", "R-01@1", "--verify", "rejected", "--checked", "样本A", code=1,
        ))

        self.run_cli(
            "record", "R-01", "--expect", "R-01@1",
            "--verify", "partial", "--checked", "样本A偏移0x20", "--unchecked", "未验证 ARM64 变体",
        )
        brief = self.run_cli("brief", "R-01")
        self.assertIn("已验收(partial)", brief)
        self.assertIn("## 独立验收", brief)
        self.assertIn("抽查锚点：样本A偏移0x20", brief)
        self.assertIn("未验残余：未验证 ARM64 变体", brief)
        self.assertIn("R-01@2", self.run_cli("find", "ARM64"))

    def test_value_layer_sorting_partial_merge_and_posthoc_update(self):
        self.run_cli("record", "R-01", "--create", "--title", "低预期任务", "--status", "active", "--expected-value", "low", "--hypothesis-value", "medium")
        self.run_cli("record", "R-02", "--create", "--title", "高预期任务", "--status", "active", "--expected-value", "high", "--info-gain", "决定两条路线")
        self.run_cli("record", "R-03", "--create", "--title", "高假设低预期", "--status", "open", "--hypothesis-value", "high", "--expected-value", "low")

        q = self.run_cli("brief")
        self.assertLess(q.index("R-02 [active]"), q.index("R-01 [active]"))

        # Close R-01, then update finding-value later without overwriting hypothesis/expected
        self.run_cli("record", "R-01", "--expect", "R-01@1", "--status", "closed", "--text", "排除死路")
        self.run_cli("record", "R-01", "--expect", "R-01@2", "--finding-value", "negative-gold")

        detail = self.run_cli("brief", "R-01")
        self.assertIn("假设重要性：medium", detail)
        self.assertIn("预估重要性：low", detail)
        self.assertIn("结论重要性：negative-gold", detail)
        self.assertIn("[find:negative-gold]", self.run_cli("list"))

    def test_backward_compatibility_with_legacy_entries(self):
        legacy_dir = self.root / "research" / "R-09"
        legacy_dir.mkdir(parents=True)
        (legacy_dir / "000001.md").write_text(
            '---\n{"kind":"note","title":"历史遗留单","status":"open","at":"2026-01-01T00:00:00+00:00"}\n---\n旧内容\n',
            encoding="utf-8",
        )
        brief = self.run_cli("brief", "R-09")
        self.assertIn("# R-09 历史遗留单", brief)
        listing = self.run_cli("list")
        self.assertIn("R-09 [open] 历史遗留单 · R-09@1", listing)


if __name__ == "__main__":
    unittest.main()
