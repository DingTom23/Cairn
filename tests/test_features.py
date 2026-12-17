import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "research.py"
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from cairn.store import create_auto_entry, project_lock, read_issue, read_state  # noqa: E402


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_discards_worker_and_does_not_retry_write(self):
        from cairn.worker import ProjectWorker

        with TemporaryDirectory() as directory:
            root = Path(directory)
            worker = ProjectWorker(root)
            try:
                await worker.run(["list"])
                original = worker.process
                with project_lock(root, "titles"):
                    with self.assertRaises(asyncio.TimeoutError):
                        await asyncio.wait_for(worker.run(["record", "--create", "--title", "超时"]), 0.3)
                self.assertIsNotNone(original.returncode)
                code, out, err = await worker.run(["record", "--create", "--title", "新请求"])
                self.assertEqual(code, 0, err)
                self.assertIn("R-01@1", out)
                self.assertEqual(read_issue(root, "R-01")[0].data["title"], "新请求")
            finally:
                await worker.close()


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

    def test_concurrent_create_checks_titles_across_prefixes(self):
        def create(prefix):
            return subprocess.run(
                [sys.executable, "-I", str(SCRIPT), "--root", str(self.root),
                 "record", "--create", "--prefix", prefix, "--title", "并发对照"],
                capture_output=True, encoding="utf-8", timeout=20,
            )

        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(create, ("R", "TASK", "R", "CASE")))
        self.assertEqual(sorted(r.returncode for r in results), [0, 1, 1, 1])
        for result in results:
            if result.returncode:
                self.assertIn("疑似重复", result.stderr)
        self.assertEqual(len(list(self.root.glob("research/*/000001.md"))), 1)

    def test_summary_cache_tracks_external_edits_and_direct_reads_bypass_it(self):
        self.run_cli("record", "--create", "--title", "原始标题")
        self.assertEqual(read_state(self.root, "R-01").title, "原始标题")
        with patch.object(Path, "read_bytes", side_effect=AssertionError("重复读文件")):
            self.assertEqual(read_state(self.root, "R-01").title, "原始标题")
            with self.assertRaisesRegex(AssertionError, "重复读文件"):
                read_issue(self.root, "R-01")
        path = self.root / "research/R-01/000001.md"
        path.write_text(path.read_text(encoding="utf-8").replace("原始标题", "人工修订"), encoding="utf-8")
        self.assertEqual(read_state(self.root, "R-01").title, "人工修订")
        self.run_cli("record", "--expect", "R-01@1", "--rename", "改名")
        self.assertEqual(read_state(self.root, "R-01").title, "改名")

    def test_broken_sibling_warns_in_views_but_blocks_incomplete_dedup(self):
        self.run_cli("record", "--create", "--title", "正常工单")
        bad = self.root / "research/R-02/000001.md"
        bad.parent.mkdir()
        bad.write_bytes(b"broken")
        for args in (("list",), ("brief",), ("brief", "R-01"), ("find", "正常"), ("find", "--downstream", "R-01@1")):
            with self.subTest(args=args):
                self.assertIn("R-01", self.run_cli(*args))
                self.assertIn("跳过 R-02", self.run_cli(*args, output="stderr"))
        for args in (("brief", "R-02"), ("record", "--create", "--title", "新工单")):
            self.assertIn("000001.md", self.run_cli(*args, code=1))
        self.assertFalse((self.root / "research/R-03").exists())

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

    def test_feedback_prefix_requires_body_like_explicit_id(self):
        (self.root / "research").mkdir()
        (self.root / "research/assets.json").write_text('{"assets":[]}', encoding="utf-8")
        for target in (("F-01",), ("--prefix", "F")):
            error = self.run_cli("record", "--create", *target, "--title", "反馈", code=1)
            self.assertIn("反馈工单需要", error)
        result = self.run_cli("record", "--create", "--prefix", "F", "--title", "反馈", "--text", "复现说明")
        self.assertIn("F-01@1", result)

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
        snapshot = self.run_cli("brief", "R-01", "--at", "while-blocked")
        self.run_cli("record", "R-02", "--expect", "R-02@1", "--status", "active")
        self.assertIn("被阻断于：`R-02` [active]", self.run_cli("brief", "R-01"))
        self.assertEqual(snapshot, self.run_cli("brief", "R-01", "--at", "while-blocked"))
        self.run_cli("record", "R-01", "--expect", "R-01@3", "--unblock", "R-02", "--text", "已解除依赖")
        self.run_cli("record", "R-03", "--expect", "R-03@1", "--status", "closed", "--superseded-by", "R-01")

        brief_now = self.run_cli("brief", "R-01")
        self.assertIn("取代了：`R-03` [closed]", brief_now)
        self.assertNotIn("被阻断于", brief_now)
        self.assertIn("R-01@4 解除阻塞 [Issue 通用] R-02", brief_now)

        brief_snap = self.run_cli("brief", "R-01", "--at", "while-blocked")
        self.assertIn("被阻断于：`R-02` [open]", brief_snap)

        path = self.root / "research/R-01/000003.md"
        data = json.loads(path.read_text(encoding="utf-8").split("---")[1])
        del data["relation_statuses"]
        path.write_text(f"---\n{json.dumps(data)}\n---\n", encoding="utf-8")
        legacy = self.run_cli("brief", "R-01", "--at", "while-blocked")
        self.assertIn("被阻断于：`R-02` [快照未记录状态]", legacy)

        listing = self.run_cli("list")
        self.assertIn("R-03 [closed] 旧版方案 [sup→R-01]", listing)

    def test_mixed_relation_cycle(self):
        self.run_cli("record", "R-01", "--create", "--title", "甲")
        self.run_cli("record", "R-02", "--create", "--title", "乙", "--status", "closed", "--duplicate-of", "R-01")
        self.run_cli("record", "R-03", "--create", "--title", "丙", "--status", "closed", "--superseded-by", "R-02")
        error = self.run_cli("record", "R-01", "--expect", "R-01@1", "--status", "closed",
                             "--superseded-by", "R-03", code=1)
        self.assertIn("R-01 → R-03 → R-02 → R-01", error)
        self.assertIn("R-02 上用 --clear-relation duplicate_of", error)

    def test_concurrent_redirect_is_rejected_without_blocking_ordinary_notes(self):
        self.run_cli("record", "R-01", "--create", "--title", "甲")
        self.run_cli("record", "R-02", "--create", "--title", "乙")
        with project_lock(self.root, "relations"):
            error = self.run_cli("record", "R-01", "--expect", "R-01@1", "--status", "closed",
                                 "--duplicate-of", "R-02", code=1)
            self.assertIn("项目锁", error)
            self.run_cli("record", "R-01", "--expect", "R-01@1", "--text", "普通更新")
        self.run_cli("record", "R-01", "--expect", "R-01@2", "--status", "closed", "--duplicate-of", "R-02")

    def test_relation_requires_inactive_status_even_when_omitted(self):
        self.run_cli("record", "R-01", "--create", "--title", "主线")
        self.assertIn("open", self.run_cli("record", "--create", "--title", "副本", "--duplicate-of", "R-01", code=1))
        self.run_cli("record", "R-02", "--create", "--title", "旧任务", "--status", "active")
        self.assertIn("active", self.run_cli("record", "R-02", "--expect", "R-02@1", "--superseded-by", "R-01", code=1))
        self.run_cli("record", "R-02", "--expect", "R-02@1", "--status", "closed", "--superseded-by", "R-01")
        self.run_cli("record", "R-02", "--expect", "R-02@2", "--text", "补充说明")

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

    def test_clear_relation_cycle_guard_and_reopen(self):
        # F-04: a mistaken duplicate_of must be clearable, and reversing it must not form a cycle.
        self.run_cli("record", "R-01", "--create", "--title", "早期占位单")
        self.run_cli("record", "R-02", "--create", "--title", "完整战线单")
        self.run_cli("record", "R-02", "--expect", "R-02@1", "--status", "closed", "--duplicate-of", "R-01")
        self.assertIn("R-02 [closed] 完整战线单 [dup→R-01]", self.run_cli("list"))

        cycle = self.run_cli("record", "R-01", "--expect", "R-01@1", "--status", "closed", "--duplicate-of", "R-02", code=1)
        self.assertIn("循环", cycle)
        self.assertIn("--clear-relation duplicate_of", cycle)

        reopen = self.run_cli("record", "R-02", "--expect", "R-02@2", "--status", "open", "--text", "重开", code=1)
        self.assertIn("--clear-relation duplicate_of", reopen)
        self.assertIn("没有生效的 superseded_by", self.run_cli(
            "record", "R-02", "--expect", "R-02@2", "--clear-relation", "superseded_by", code=1,
        ))
        self.assertIn("清除和设置不能同时提交", self.run_cli(
            "record", "R-02", "--expect", "R-02@2", "--clear-relation", "duplicate_of", "--duplicate-of", "R-01", code=1,
        ))

        self.run_cli("record", "R-02", "--expect", "R-02@2", "--status", "open", "--clear-relation", "duplicate_of",
                     "--text", "关系方向反了，本单才是正主")
        self.run_cli("record", "R-01", "--expect", "R-01@1", "--status", "closed", "--duplicate-of", "R-02")
        listing = self.run_cli("list")
        self.assertIn("R-02 [open] 完整战线单 · R-02@3", listing)
        self.assertIn("R-01 [closed] 早期占位单 [dup→R-02]", listing)
        brief = self.run_cli("brief", "R-02")
        self.assertNotIn("重复指向", brief)
        self.assertIn("重复来源：`R-01` [closed]", brief)

        self.run_cli("record", "R-03", "--create", "--title", "依赖甲")
        self.run_cli("record", "R-03", "--expect", "R-03@1", "--blocked-by", "R-01", "--blocked-by", "R-02")
        self.run_cli("record", "R-03", "--expect", "R-03@2", "--clear-relation", "blocked_by")
        self.assertNotIn("[blocked:", self.run_cli("list", "--prefix", "R"))

    def test_snapshot_default_name_and_hints(self):
        # F-06: snapshots get an automatic name and brief/record prompt for them.
        self.run_cli("record", "R-01", "--create", "--title", "长线战线", "--target", "build-a", "--next", "第 1 步")
        for version in range(1, 5):
            self.run_cli("record", "R-01", "--expect", f"R-01@{version}", "--next", f"第 {version + 1} 步")
        brief = self.run_cli("brief", "R-01")
        self.assertIn("提示：自建单以来已有 5 条记录未进快照", brief)
        self.assertIn("尚未保存交接快照。交接前用 `--snapshot --expect R-01@5`", brief)

        saved = self.run_cli("record", "R-01", "--expect", "R-01@5", "--snapshot")
        self.assertIn("R-01@6", saved)
        name = next(line for line in saved.splitlines() if line.startswith("快照名："))[4:].split("（")[0]
        self.assertRegex(name, r"^auto-\d{4}-\d{2}-\d{2}-v5$")
        after = self.run_cli("brief", "R-01")
        self.assertNotIn("提示：", after)
        self.assertIn(f"自 `{name}` 起", after)
        self.assertIn("第 5 步", self.run_cli("brief", "R-01", "--at", name))

        paused = self.run_cli("record", "R-01", "--expect", "R-01@6", "--status", "paused", "--text", "等样本")
        self.assertIn("交接前建议保存快照：record --snapshot --expect R-01@7", paused)
        self.assertIn("R-01@8", self.run_cli("record", "--snapshot", "--expect", "R-01@7"))
        self.assertIn("版本冲突", self.run_cli("record", "--snapshot", "--expect", "R-01@7", code=1))

    def test_brief_folds_older_records_and_long_state_notes(self):
        # F-08: hidden records are counted, and long status notes are clipped to a pointer.
        self.run_cli("record", "R-01", "--create", "--title", "折叠测试", "--target", "b1",
                     "--attempt", "试 1", "--attempt", "试 2", "--attempt", "试 3", "--attempt", "试 4")
        long_note = "\n".join(f"第 {n} 行" for n in range(1, 31))
        self.run_cli("record", "R-01", "--expect", "R-01@1", "--status", "paused", "--text", long_note)
        brief = self.run_cli("brief", "R-01")
        self.assertIn("第 20 行", brief)
        self.assertNotIn("第 21 行", brief)
        self.assertIn("共 30 行，全文见 `research/R-01/000002.md`", brief)
        # Four attempts in one record are a single entry, so add more records to exceed the cap of 3.
        for version in range(2, 6):
            self.run_cli("record", "R-01", "--expect", f"R-01@{version}", "--attempt", f"再试 {version}")
        folded = self.run_cli("brief", "R-01")
        self.assertIn("另有 2 条更早的记录未显示", folded)
        self.assertIn("find <关键词> --issue R-01", folded)

    def test_legacy_locators_are_unchecked_not_failed(self):
        # F-05: free-form legacy locators cannot be verified; they must not fail the brief, even with --strict.
        self.run_cli("record", "R-01", "--create", "--title", "旧格式依据", "--target", "b1",
                     "--judgment", "早期判断", "--evidence", "research.py:155")
        out = self.run_cli("brief", "R-01", "--check-evidence", "--strict")
        self.assertIn("research.py:155 [legacy_unchecked]", out)
        self.assertIn("共 1 条：通过 0 · 未通过 0 · 无法核验 1", out)

    def test_source_globs_and_excludes(self):
        # F-07: sources.json accepts glob entries and an exclude list.
        notes = self.root / "ext" / "notes"
        (notes / "archive").mkdir(parents=True)
        (notes / "deep").mkdir()
        (notes / "new.md").write_text("关键 新笔记\n", encoding="utf-8")
        (notes / "deep" / "nested.md").write_text("关键 嵌套\n", encoding="utf-8")
        (notes / "archive" / "old.md").write_text("关键 归档\n", encoding="utf-8")
        (notes / "skip.txt").write_text("关键 非 md\n", encoding="utf-8")
        (self.root / "ext" / "outside.md").write_text("关键 根外\n", encoding="utf-8")
        (self.root / "research").mkdir()
        (self.root / "research" / "sources.json").write_text(json.dumps({
            "lab": {"root": "ext", "paths": ["notes/**/*.md"], "exclude": ["notes/archive/**"]},
        }), encoding="utf-8")

        found = self.run_cli("find", "关键", "--source", "lab")
        self.assertIn("@lab/notes/new.md#L1", found)
        self.assertIn("@lab/notes/deep/nested.md#L1", found)
        self.assertNotIn("archive", found)
        self.assertNotIn("outside", found)
        self.assertNotIn("skip.txt", found)

        locator = self.run_cli("pin", "notes/deep/nested.md", "1", "--source", "lab").strip()
        self.run_cli("record", "R-01", "--create", "--title", "引用新笔记", "--target", "b1",
                     "--judgment", "可引用", "--evidence", locator)
        self.assertIn("[verified]", self.run_cli("brief", "R-01", "--check-evidence", "--strict"))
        self.assertIn("允许范围", self.run_cli("pin", "notes/archive/old.md", "1", "--source", "lab", code=1))
        self.assertIn("允许范围", self.run_cli("pin", "outside.md", "1", "--source", "lab", code=1))
        self.assertIn("相对路径", self.run_cli("pin", "../ext/notes/new.md", "1", "--source", "lab", code=1))

        (self.root / "research" / "sources.json").write_text(json.dumps({
            "lab": {"root": "ext", "paths": ["../**/*.md"]},
        }), encoding="utf-8")
        self.assertIn("相对路径", self.run_cli("find", "关键", "--source", "lab", code=1))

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
