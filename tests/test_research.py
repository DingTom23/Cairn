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
        self.run_cli("record", "R-01", "--create", "--title", "两版样本对照", "--target", "3.3.0 build-a",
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
        self.run_cli("record", "R-01", "--expect", "R-01@1", "--snapshot", "before-upgrade")
        self.run_cli("record", "R-01", "--expect", "R-01@2", "--target", "3.4.0 build-b", "--focus",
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
        self.run_cli("record", "R-01", "--expect", "R-01@1", "--snapshot", "saved")
        path = self.root / "research" / "R-01" / "000001.md"
        raw = path.read_bytes()
        path.write_bytes(raw.replace(b"\n", b"\r\n"))
        self.run_cli("brief", "R-01", "--at", "saved")
        path.write_bytes(raw + b"edited")
        self.assertIn("引用与记录不符", self.run_cli("brief", "R-01", "--at", "saved", code=1))

    def test_undo_chain_keeps_independent_same_label(self):
        self.run_cli("record", "R-01", "--expect", "R-01@1", "--target", "3.3.0 build-a", "--attempt", "另一方法", "--ref", "R-01@1")
        batch = self.run_cli("record", "R-01", "--expect", "R-01@2", "--tag", "handoff", "--on", "R-01@2", "--chain")
        self.assertIn("已打标：R-01@2, R-01@1", batch)
        self.assertIn("操作 ID：R-01@3（--undo R-01@3）", batch)
        self.run_cli("record", "R-01", "--expect", "R-01@3", "--tag", "handoff", "--on", "R-01@1")
        self.run_cli("record", "R-01", "--expect", "R-01@4", "--snapshot", "before-undo")
        self.run_cli("record", "R-01", "--expect", "R-01@5", "--undo", "R-01@3", "--reason", "重新选择")
        retried = self.run_cli("record", "R-01", "--expect", "R-01@6", "--undo", "R-01@3")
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
        self.run_cli("record", "R-01", "--expect", "R-01@1", "--note", str(note))
        self.assertIn("R-01@2 [Issue 通用]", self.run_cli("find", "特殊同义词"))
        self.assertIn("未找到", self.run_cli("find", "特殊同义词", "--target", "3.3.0"))
        self.assertIn("同时提供 --target 和 --evidence", self.run_cli(
            "record", "R-01", "--expect", "R-01@2", "--judgment", "范围不明", "--evidence", "a.bin", code=1,
        ))
        self.assertIn("找不到本 Issue", self.run_cli(
            "record", "R-01", "--expect", "R-01@2", "--attempt", "引用不存在", "--ref", "R-01@90", code=1,
        ))

    def test_downstream_traces_explicit_refs_and_reports_shortest_path(self):
        self.run_cli("record", "R-01", "--expect", "R-01@1", "--text", "整理原始判断", "--ref", "R-01@1")
        self.run_cli("record", "R-01", "--expect", "R-01@2", "--target", "3.4.0 build-b",
                     "--judgment", "导入器要求有序", "--evidence", "new.bin#order", "--ref", "R-01@2")
        self.run_cli("record", "R-01", "--expect", "R-01@3", "--text", "仅提到 R-01@1 与 R-01@10")
        self.run_cli("record", "R-01", "--expect", "R-01@4", "--text", "两条引用路径",
                     "--ref", "R-01@3", "--ref", "R-01@1")
        self.run_cli("record", "R-01", "--expect", "R-01@5", "--snapshot", "before-recheck")

        hits = self.run_cli("find", "--downstream", "R-01@1")
        self.assertIn("直接引用 · R-01@1 → R-01@2", hits)
        self.assertIn("直接引用 · R-01@1 → R-01@5", hits)
        self.assertIn("间接引用 · R-01@1 → R-01@2 → R-01@3", hits)
        self.assertIn("R-01@3 [其他目标 3.4.0 build-b] research/R-01/000003.md", hits)
        self.assertIn("判断 · 导入器要求有序", hits)
        self.assertEqual(hits.count("R-01@5 ["), 1)
        for omitted in ("R-01@4", "R-01@6"):
            self.assertNotIn(omitted, hits)

        limited = self.run_cli("find", "--downstream", "R-01@1", "--limit", "2")
        self.assertIn("还有下游引用", limited)
        self.assertNotIn("R-01@3", limited)
        self.assertIn("无已登记的下游引用", self.run_cli("find", "--downstream", "R-01@4"))
        self.assertIn("找不到本 Issue", self.run_cli("find", "--downstream", "R-01@10", code=1))
        self.assertIn("找不到本 Issue", self.run_cli("find", "--downstream", "R-01@6", code=1))
        self.assertIn("需要记录引用", self.run_cli("find", "--downstream", "R-01", code=1))
        self.assertIn("不能与", self.run_cli("find", "--downstream", "R-01@1", "--source", "lab", code=1))
        self.run_cli("find", "关键词", "--downstream", "R-01@1", code=2)
        self.assertIn("R-01@4", self.run_cli("find", "仅提到", "--issue", "R-01"))
        self.assertEqual(len(list((self.root / "research" / "R-01").glob("*.md"))), 6)

    def test_cross_issue_reference_paths_and_scoped_update_hints(self):
        self.run_cli("record", "R-02", "--create", "--title", "批量导入规格",
                     "--text", "采用旧版排序前提", "--ref", "R-01@1")
        self.run_cli("record", "R-03", "--create", "--title", "导入规格评审",
                     "--next", "抽查规格", "--ref", "R-02@1")
        self.run_cli("record", "R-02", "--expect", "R-02@1", "--snapshot", "pinned")
        self.run_cli("record", "R-01", "--expect", "R-01@1", "--target", "3.4.0 build-b",
                     "--judgment", "另一构建结论", "--evidence", "other.bin#order")
        self.assertNotIn("同范围判断有更新", self.run_cli("brief", "R-02"))

        self.run_cli("record", "R-01", "--expect", "R-01@2", "--target", "3.3.0 build-a",
                     "--judgment", "重复 ID 需要额外检查", "--evidence", "new.bin#order")
        self.run_cli("record", "R-01", "--expect", "R-01@3", "--snapshot", "later")
        brief = self.run_cli("brief", "R-02")
        self.assertIn("引用 `R-01@1`", brief)
        self.assertIn("同范围判断有更新：`R-01@1` → `R-01@3` [3.3.0 build-a]", brief)
        historical = self.run_cli("brief", "R-02", "--at", "pinned")
        self.assertIn("引用 `R-01@1`", historical)
        self.assertNotIn("同范围判断有更新", historical)

        downstream = self.run_cli("find", "--downstream", "R-01@1")
        self.assertIn("直接引用 · R-01@1 → R-02@1", downstream)
        self.assertIn("间接引用 · R-01@1 → R-02@1 → R-03@1", downstream)
        self.assertIn("无已登记的下游引用", self.run_cli("find", "--downstream", "R-01@3"))
        tag = self.run_cli("record", "R-02", "--expect", "R-02@2", "--tag", "recheck", "--on", "R-02@1", "--chain")
        self.assertIn("已打标：R-02@1", tag)
        self.assertNotIn("R-01@", tag)

        for ref, expected in (("R-01@4", "找不到引用的普通记录"),
                              ("R-99@1", "找不到引用的普通记录"), ("R-01@latest", "版本必须固定")):
            with self.subTest(ref=ref):
                self.assertIn(expected, self.run_cli("record", "R-03", "--expect", "R-03@1", "--ref", ref, code=1))

    def test_repair_refs_force_preserves_locked_revision_and_snapshot(self):
        self.run_cli("record", "R-02", "--create", "--title", "待补引用的判断", "--next", "抽查采信的规则")
        self.run_cli("record", "R-02", "--expect", "R-02@1", "--snapshot", "before")
        directory = self.root / "research" / "R-02"
        revision = directory / "000001.md"
        raw = revision.read_bytes()
        snapshot = (directory / "000002.md").read_bytes()
        history = self.run_cli("brief", "R-02", "--at", "before")
        original_hash = sha256(raw).hexdigest()
        repair = ("repair", "refs", "R-02@1", "--add", "R-01@1")

        preview = self.run_cli(*repair)
        self.assertIn('[] → ["R-01@1"]', preview)
        self.assertIn("当前 SHA-256：" + original_hash, preview)
        self.assertIn("覆盖快照：before", preview)
        self.assertCountEqual([file.name for file in directory.iterdir()], ["000001.md", "000002.md"])
        self.assertFalse((directory.parent / ".refs-repair.lock").exists())
        apply = ("--apply", "--expect-sha256", original_hash, "--reason", "补录采信关系")
        self.assertIn("锁定", self.run_cli(*repair, *apply, code=1))
        self.assertIn("SHA-256 冲突", self.run_cli(
            *repair, "--apply", "--expect-sha256", "0" * 64, "--reason", "错误的哈希", "--force", code=1))
        self.run_cli(*repair, *apply, "--force")

        receipt = json.loads((directory / "000003.md").read_text(encoding="utf-8").split("---\n")[1])["ref_repair"]
        self.assertEqual(receipt["before_sha256"], original_hash)
        self.assertEqual(receipt["after_refs"], ["R-01@1"])
        self.assertEqual(receipt["reason"], "补录采信关系")
        self.assertTrue(receipt["forced"])
        self.assertNotEqual(receipt["after_sha256"], original_hash)
        self.assertEqual(revision.read_bytes(), raw)
        self.assertEqual((directory / "000002.md").read_bytes(), snapshot)
        self.assertEqual(self.run_cli("brief", "R-02", "--at", "before"), history)
        self.assertIn("引用 `R-01@1`", self.run_cli("brief", "R-02"))
        hits = self.run_cli("find", "--downstream", "R-01@1")
        self.assertIn("直接引用 · R-01@1 → R-02@1", hits)
        self.assertNotIn("R-02@3", hits)
        self.assertIn("会形成循环", self.run_cli("repair", "refs", "R-01@1", "--add", "R-02@1", code=1))

        remove = ("repair", "refs", "R-02@1", "--remove", "R-01@1", "--force", "--apply", "--reason", "修正补录")
        self.assertIn("SHA-256 冲突", self.run_cli(*remove, "--expect-sha256", original_hash, code=1))
        self.run_cli(*remove, "--expect-sha256", receipt["after_sha256"])
        self.assertIn("无已登记的下游引用", self.run_cli("find", "--downstream", "R-01@1"))
        self.assertEqual(self.run_cli("brief", "R-02", "--at", "before"), history)

    def test_reopen_preserves_historical_verification_and_exposes_recheck_origin(self):
        self.run_cli("record", "R-01", "--expect", "R-01@1", "--status", "closed",
                     "--verify", "confirmed", "--checked", "第一份样本")
        closed = self.run_cli("brief", "R-01")
        self.assertIn("已验收(confirmed)", closed.splitlines()[1])
        self.assertIn("审阅版本：R-01@1", closed)
        self.run_cli("record", "R-01", "--expect", "R-01@2", "--snapshot", "closed")
        self.run_cli("record", "R-01", "--expect", "R-01@3", "--status", "open",
                     "--recheck-of", "R-01@1", "--text", "发现重复 ID", "--next", "对照新样本")
        current = self.run_cli("brief", "R-01")
        self.assertIn("open · 读到 R-01@4 · 待复核", current)
        self.assertIn("## 历史验收", current)
        self.assertIn("## 重开交接 (R-01@4)", current)
        self.assertIn("发现重复 ID", current)
        self.assertIn("下一项检查：对照新样本", current)
        self.assertIn("find --downstream R-01@1", current)
        self.assertIn("[待复核]", self.run_cli("list"))
        self.assertIn("已验收(confirmed)", self.run_cli("brief", "R-01", "--at", "closed").splitlines()[1])

        self.run_cli("record", "R-01", "--expect", "R-01@4", "--verify", "confirmed",
                     "--reviewed-ref", "R-01@1", "--checked", "第四份样本")
        self.assertIn("已验收(confirmed)", self.run_cli("brief", "R-01").splitlines()[1])
        self.run_cli("record", "R-01", "--expect", "R-01@5", "--target", "3.3.0 build-a",
                     "--judgment", "仅唯一 ID 有序", "--evidence", "new.bin#order")
        self.assertIn("待复核", self.run_cli("brief", "R-01").splitlines()[1])
        invalid = self.run_cli("record", "R-01", "--expect", "R-01@6", "--verify", "confirmed",
                               "--reviewed-ref", "R-01@3", "--checked", "样本", code=1)
        self.assertIn("找不到本 Issue", invalid)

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
        self.run_cli("record", "R-01", "--expect", "R-01@1", "--attempt", "旧的单条尝试")
        self.run_cli("record", "R-01", "--expect", "R-01@2", "--attempt", "第一条尝试", "--attempt", "第二条尝试")
        detail = self.run_cli("brief", "R-01")
        self.assertIn("- R-01@2 [3.3.0 build-a] 旧的单条尝试", detail)
        self.assertIn("- R-01@3 [3.3.0 build-a] 第一条尝试", detail)
        self.assertIn("- R-01@3 [3.3.0 build-a] 第二条尝试", detail)
        self.assertIn("· 第一条尝试", self.run_cli("find", "第一条尝试"))
        self.assertIn("· 第二条尝试", self.run_cli("find", "第二条尝试"))

    def test_record_creation_and_rename_are_explicit(self):
        self.assertIn("找不到 Issue R-99", self.run_cli("record", "R-99", "--title", "误写", code=1))
        self.assertFalse((self.root / "research" / "R-99").exists())
        self.assertIn("新建已拒绝", self.run_cli("record", "R-01", "--create", "--title", "撞号", code=1))
        self.assertIn("--title 只用于新建", self.run_cli("record", "R-01", "--expect", "R-01@1", "--title", "误改名", code=1))
        self.assertIn("改名需要 --expect", self.run_cli("record", "R-01", "--rename", "暂不允许", code=1))
        self.run_cli("record", "R-01", "--expect", "R-01@1", "--text", "新一轮观察")
        self.assertIn("两版样本对照", self.run_cli("brief", "R-01"))
        self.run_cli("record", "R-01", "--expect", "R-01@2", "--snapshot", "before-rename")
        self.assertIn("版本冲突", self.run_cli("record", "R-01", "--rename", "过期", "--expect", "R-01@2", code=1))
        self.assertIn("R-01@4", self.run_cli("record", "R-01", "--rename", "新版标题", "--expect", "R-01@3"))
        self.assertIn("# R-01 新版标题", self.run_cli("brief", "R-01"))
        self.assertIn("# R-01 两版样本对照", self.run_cli("brief", "R-01", "--at", "before-rename"))
        self.assertIn("R-02@1", self.run_cli("record", "--create", "--title", "自动分配"))

    def test_issue_judgment_and_legacy_status_reason_appear_before_target(self):
        self.run_cli("record", "R-01", "--expect", "R-01@1", "--status", "closed", "--target", "build-b",
                     "--judgment", "旧写法的关单理由", "--evidence", "b.bin")
        old = self.run_cli("brief", "R-01")
        self.assertLess(old.index("旧写法的关单理由"), old.index("## 当前判断"))
        self.run_cli("record", "R-01", "--expect", "R-01@2", "--status", "closed", "--issue-judgment", "全局关单理由")
        brief = self.run_cli("brief", "R-01")
        self.assertLess(brief.index("[Issue 通用] 全局关单理由"), brief.index("## 当前目标判断"))
        self.assertIn("目标：3.3.0 build-a", brief)
        self.assertNotIn("## 下一步", brief)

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
        first_digest = sha256("特殊版本".encode()).hexdigest()
        last_digest = sha256("再查特殊版本".encode()).hexdigest()
        self.assertIn(f"@lab/results.md#L2 (excerpt-sha256={first_digest})", pinned)
        self.assertIn(f"@lab/results.md#L3 (excerpt-sha256={last_digest})", pinned)
        self.assertIn("需要与 --source 一起使用", self.run_cli("find", "特殊版本", "--pin", code=1))
        locator = next(row.split(" [外部笔记", 1)[0] for row in pinned.splitlines() if "#L2 " in row)
        self.assertEqual(locator, self.run_cli("pin", "results.md", "2", "--source", "lab").strip())
        interval = self.run_cli("pin", "results.md", "2-3", "--source", "lab").strip()
        interval_digest = sha256("特殊版本\n再查特殊版本".encode()).hexdigest()
        self.assertEqual(f"@lab/results.md#L2-L3 (excerpt-sha256={interval_digest})", interval)
        self.assertIn("不存在", self.run_cli("pin", "results.md", "9", "--source", "lab", code=1))
        self.run_cli("record", "R-02", "--create", "--title", "引用旧资料", "--target", "build-b", "--judgment", "已核对",
                     "--evidence", interval)
        self.run_cli("record", "R-03", "--create", "--title", "旧格式证据", "--target", "build-b", "--judgment", "已核对",
                     "--evidence", f"@lab/results.md#L2 (sha256={sha256(content).hexdigest()})")
        self.assertIn("[verified]", self.run_cli("brief", "R-02", "--check-evidence"))
        relocated = root.rename(self.root / "moved")
        config.write_text(json.dumps({"lab": {"root": "moved", "paths": ["results.md"]}}), encoding="utf-8")
        self.assertIn(normcase(str(relocated)), normcase(self.run_cli("brief", "R-02", "--check-evidence")))
        (relocated / evidence.name).write_bytes(content + b"changed")
        self.assertIn("[verified]", self.run_cli("brief", "R-02", "--check-evidence"))
        mismatch = self.run_cli("brief", "R-03", "--check-evidence")
        self.assertIn("[hash_mismatch]", mismatch)
        self.assertIn("未通过：[hash_mismatch] ×1", mismatch)
        self.assertIn("[hash_mismatch]", self.run_cli("brief", "R-03", "--check-evidence", "--strict", code=1, output="stdout"))
        (relocated / evidence.name).write_bytes(b"prefix\n" + content)
        moved = self.run_cli("brief", "R-02", "--check-evidence")
        self.assertIn("[verified_excerpt] [source_anchor_changed]", moved)
        self.assertIn("特殊版本", moved)
        self.assertIn("与 pin 时不一致", self.run_cli("record", "R-04", "--create", "--title", "过期定位器",
                                                    "--evidence", locator, code=1))
        self.assertFalse((self.root / "research/R-04").exists())
        (relocated / evidence.name).unlink()
        self.assertIn("[verified_excerpt] [source_unavailable]", self.run_cli("brief", "R-02", "--check-evidence"))
        self.assertIn("[missing]", self.run_cli("brief", "R-03", "--check-evidence", "--strict", code=1, output="stdout"))
        archived = self.root / "research/R-02/000001.md"
        archived.write_text(archived.read_text(encoding="utf-8").replace("特殊版本", "错误内容"), encoding="utf-8")
        self.assertIn("未通过：[excerpt_mismatch] ×1", self.run_cli("brief", "R-02", "--check-evidence"))
        self.assertIn("需要与 --check-evidence 一起使用", self.run_cli("brief", "R-02", "--strict", code=1))


    def test_asset_review_gates_intake_and_pins_brief(self):
        asset_file = self.root / "artifacts" / "ui-v2.csv"
        asset_file.parent.mkdir()
        asset_file.write_text("name,module\nSettings,Main\n", encoding="utf-8")
        catalog = {"assets": [
            {"ref": "ASSET-UI@1", "purpose": "UI 名称旧索引", "entry": "artifacts/ui-v1.csv",
             "usage": "按名称查", "applies_to": ["build-a"]},
            {"ref": "ASSET-UI@2", "purpose": "UI 名称索引", "entry": "artifacts/ui-v2.csv",
             "usage": "按显示名称检索", "applies_to": ["build-b"], "verified_by": "R-01@1",
             "sha256": sha256(asset_file.read_bytes()).hexdigest()},
        ]}
        path = self.root / "research" / "assets.json"
        path.write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
        hits = self.run_cli("assets", "UI 名称", "--target", "build-b")
        self.assertLess(hits.index("ASSET-UI@2"), hits.index("ASSET-UI@1"))
        self.assertIn("入口当前不可用", hits)
        create = ("record", "R-02", "--create", "--title", "定位菜单入口", "--target", "build-b")
        self.assertIn("--asset-query", self.run_cli(*create, "--force", code=1))
        self.assertIn("--no-asset-reason", self.run_cli(*create, "--asset-query", "UI 名称", code=1))
        self.assertIn("找不到已登记的资产", self.run_cli(
            *create, "--asset-query", "UI 名称", "--asset", "ASSET-UI@9=候选", code=1))
        self.assertFalse((self.root / "research" / "R-02").exists())
        self.run_cli(*create, "--asset-query", "UI 名称", "--asset", "ASSET-UI@2=直接查名称",
                     "--next", "对照显示名称")
        first = self.root / "research" / "R-02" / "000001.md"
        review = json.loads(first.read_text(encoding="utf-8").split("---\n")[1])["asset_review"]
        self.assertEqual(review["candidate_refs"], ["ASSET-UI@2", "ASSET-UI@1"])
        self.assertEqual(review["assets"][0]["purpose"], "直接查名称")
        brief = self.run_cli("brief", "R-02")
        self.assertLess(brief.index("## 可用资产"), brief.index("## 下一步"))
        self.assertIn("验收来源 `R-01@1`", brief)
        self.assertIn(normcase(str(asset_file)), normcase(brief))
        self.run_cli("record", "R-02", "--expect", "R-02@1", "--snapshot", "before")

        catalog["assets"][1]["usage"] = "后来改过说明"
        path.write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
        self.run_cli("record", "R-02", "--expect", "R-02@2", "--asset", "ASSET-UI@1=仅供旧版对照",
                     "--asset-usage", "ASSET-UI@2:used=查到名称", "--asset-usage", "ASSET-UI@1:skipped=旧构建")
        current = self.run_cli("brief", "R-02")
        self.assertIn("[构建未验证]", current)
        self.assertIn("仅供旧版对照", current)
        self.assertIn("## 实际资产使用", current)
        self.assertIn("`ASSET-UI@2` 已使用 · 查到名称", current)
        self.assertIn("`ASSET-UI@1` 跳过 · 旧构建", current)
        self.assertIn("尚未在本单声明", self.run_cli("record", "R-02", "--expect", "R-02@3",
                                                     "--asset-usage", "ASSET-UI@9:used=结果", code=1))
        self.assertIn("不能填写", self.run_cli("record", "R-02", "--expect", "R-02@3",
                                               "--asset-usage", "ASSET-UI@2:used=结果",
                                               "--no-asset-used-reason", "冲突", code=1))
        historical = self.run_cli("brief", "R-02", "--at", "before")
        self.assertIn("按显示名称检索", historical)
        self.assertNotIn("后来改过说明", historical)
        self.assertNotIn("仅供旧版对照", historical)
        self.assertNotIn("## 实际资产使用", historical)

        self.run_cli("record", "--create", "R-03", "--title", "复核空清单", "--asset-query", "不存在的索引",
                     "--no-asset-reason", "目录中暂无对应资产")
        self.assertIn("目录中暂无对应资产", self.run_cli("brief", "R-03"))
        self.run_cli("record", "R-03", "--expect", "R-03@1", "--no-asset-used-reason", "本次只读公开名称表")
        self.assertIn("本次未使用已登记资产 · 本次只读公开名称表", self.run_cli("brief", "R-03"))
        self.run_cli("record", "--feedback-for", "R-01", "--title", "目录反馈", "--text", "记录复现")
        self.run_cli("record", "R-01", "--expect", "R-01@1", "--text", "现有工单仍可推进")

    def test_explicit_build_is_bound_to_the_target(self):
        (self.root / "research" / "assets.json").write_text(json.dumps({"assets": [
            {"ref": "ASSET-INDEX@1", "purpose": "名称索引", "entry": "index.csv",
             "usage": "按名称检索", "applies_to": ["build-a"]},
        ]}), encoding="utf-8")
        target = "build-a（已上线）"
        self.run_cli("record", "R-02", "--create", "--title", "按发布构建检索索引", "--target", target,
                     "--asset-query", "索引", "--asset", "ASSET-INDEX@1=查名称")
        self.assertIn("[目标匹配]", self.run_cli("assets", "--target", "build-a"))
        self.assertIn("[构建未验证]", self.run_cli("assets", "--target", target))
        self.run_cli("record", "R-02", "--expect", "R-02@1", "--snapshot", "before")
        self.run_cli("prompt", "R-02", "--save", "--expect", "R-02@2")
        historical = self.run_cli("brief", "R-02", "--at", "before")
        self.assertIn("[构建未验证]", historical)

        self.run_cli("record", "R-02", "--expect", "R-02@2", "--build", "BUILD-A")
        current = self.run_cli("brief", "R-02")
        self.assertIn(f"目标：{target}", current)
        self.assertIn("构建：BUILD-A", current)
        self.assertIn("[目标匹配]", current)
        self.assertEqual(self.run_cli("brief", "R-02", "--at", "before"), historical)
        self.assertIn("[目标匹配]", self.run_cli("prompt", "R-02", "--preview"))
        self.assertIn("[构建未验证]", self.run_cli("prompt", "R-02", "--revision", "1"))

        self.run_cli("record", "R-02", "--expect", "R-02@3", "--target", "build-b（候选）", "--focus")
        self.assertIn("[构建未验证]", self.run_cli("prompt", "R-02", "--preview"))
        self.run_cli("record", "R-02", "--expect", "R-02@4", "--build", "build-b")
        self.assertIn("[适用构建不同]", self.run_cli("prompt", "R-02", "--preview"))

    def test_dispatch_prompts_use_separate_store_and_follow_issue_status(self):
        self.run_cli("record", "R-02", "--create", "--title", "准备交接草稿", "--target", "build-b",
                     "--next", "检查索引")
        self.run_cli("record", "R-02", "--expect", "R-02@1", "--snapshot", "before")
        original = {file: file.read_bytes() for file in (self.root / "research").rglob("*.md")}
        template = self.root / "prompts" / "templates" / "review.md"
        template.parent.mkdir(parents=True)
        template.write_text("请按模板复查。", encoding="utf-8")
        options = ("--template", "review", "--from-ref", "R-01@1", "--instructions", "解释证据范围",
                   "--watch-issue", "R-01")
        preview = self.run_cli("prompt", "R-02", "--preview", *options)
        self.assertIn("提示词预览", preview)
        self.assertIn("请按模板复查。", preview)
        self.assertIn("派生自 `R-01@1`", preview)
        self.assertIn("下一步 检查索引", preview)
        self.assertFalse((self.root / "prompts" / "issues").exists())
        self.assertIn("--expect R-02@2", self.run_cli("prompt", "R-02", "--save", "--expect", "R-02@1", code=1))
        self.assertIn("找不到来源修订", self.run_cli("prompt", "R-02", "--preview", "--from-ref", "R-01@99", code=1))
        self.assertIn("派生自 `R-02@2`", self.run_cli("prompt", "R-02", "--preview", "--from-ref", "R-02@2"))
        self.run_cli("prompt", "R-02", "--save", "--expect", "R-02@2", *options)
        saved = self.root / "prompts" / "issues" / "R-02" / "000001.md"
        self.assertTrue(saved.is_file())
        self.assertEqual({file: file.read_bytes() for file in (self.root / "research").rglob("*.md")}, original)
        self.assertIn("## 派发提示词", self.run_cli("brief", "R-02"))
        self.assertNotIn("派发提示词", self.run_cli("brief", "R-02", "--at", "before"))

        template.write_text("这是新的模板。", encoding="utf-8")
        ref = "PROMPT-R-02@1"
        self.run_cli("mark-prompt", ref, "ready")
        self.run_cli("mark-prompt", ref, "dispatched", "--recipient", "reviewer")
        self.run_cli("record", "R-01", "--expect", "R-01@1", "--status", "active")
        stale = self.run_cli("prompt", "--status", "stale")
        self.assertIn(ref, stale)
        self.assertIn("派发状态 dispatched · 接收人 reviewer · stale · R-01 状态 open → active", stale)
        self.run_cli("record", "R-02", "--expect", "R-02@2", "--status", "closed", "--text", "已验收草稿")
        prior = self.run_cli("prompt", "R-02")
        self.assertIn("工单状态 closed · 生成依据 `R-02@2`", prior)
        self.assertIn("请按模板复查。", prior)
        self.run_cli("prompt", "R-02", "--save", "--expect", "R-02@3", "--template", "review")
        latest = self.run_cli("prompt", "R-02")
        self.assertIn("提示词版本 2", latest)
        self.assertNotIn("下一步 检查索引", latest)
        self.assertEqual(prior, self.run_cli("prompt", "R-02", "--revision", "1"))
        saved.write_text(saved.read_text(encoding="utf-8") + "正文被改动\n", encoding="utf-8")
        self.assertIn("正文 SHA-256 已变化", self.run_cli("prompt", "R-02", "--revision", "1"))

    def test_prompt_checks_dispatch_scope_against_saved_issue_revision(self):
        self.run_cli("record", "R-02", "--create", "--title", "准备索引复核", "--target", "样本 A",
                     "--build", "build-a", "--next", "检查第一张表")
        self.run_cli("prompt", "R-02", "--save", "--expect", "R-02@1")
        first_ref = "PROMPT-R-02@1"
        first_path = self.root / "prompts" / "issues" / "R-02" / "000001.md"
        original = first_path.read_bytes()
        self.run_cli("record", "R-02", "--expect", "R-02@1", "--text", "补充讨论记录")
        self.run_cli("mark-prompt", first_ref, "ready")
        self.run_cli("record", "R-02", "--expect", "R-02@2", "--next", "检查第二张表")
        self.assertIn("没有匹配", self.run_cli("prompt", "--status", "stale"))
        dispatch = self.run_cli("mark-prompt", first_ref, "dispatched", "--recipient", "reviewer")
        self.assertIn("下一步已变化，请复核", dispatch)

        self.run_cli("prompt", "R-02", "--save", "--expect", "R-02@3")
        self.run_cli("record", "R-02", "--expect", "R-02@3", "--build", "build-b")
        stale = self.run_cli("prompt", "--status", "stale")
        self.assertIn("派发状态 dispatched · 接收人 reviewer · stale", stale)
        self.assertIn("构建 build-a → build-b", self.run_cli("mark-prompt", "PROMPT-R-02@2", "ready", code=1))

        self.run_cli("prompt", "R-02", "--save", "--expect", "R-02@4")
        self.run_cli("mark-prompt", "PROMPT-R-02@3", "ready")
        self.run_cli("record", "R-02", "--expect", "R-02@4", "--target", "样本 B", "--focus", "--build", "build-b")
        self.assertIn("目标范围 样本 A → 样本 B", self.run_cli(
            "mark-prompt", "PROMPT-R-02@3", "dispatched", "--recipient", "reviewer", code=1))
        self.assertEqual(first_path.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
