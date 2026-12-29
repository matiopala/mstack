from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import itertools
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parent.parent
DELIVER = ROOT / "skills/ship/scripts/deliver.py"
INVENTORY_FIXTURE = ROOT / "evals/fixtures/inventory"
VERIFICATION_FIXTURE = ROOT / "evals/fixtures/verification"


def run_deliver(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(DELIVER), *args],
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
    )


class DeliverTestBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="deliver test ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root / "repo with spaces"
        self.repo.mkdir()
        self.task = self.root / "task state"

    def deliver_json(self, *args: str, expect_rc: int = 0) -> dict:
        proc = run_deliver(*args)
        self.assertEqual(proc.returncode, expect_rc, f"stdout={proc.stdout}\nstderr={proc.stderr}")
        return json.loads(proc.stdout)


class RunnerMechanicsTests(DeliverTestBase):
    def test_rejects_task_dir_inside_repo_and_traversal_tokens(self):
        (self.repo / "app.py").write_text("x = 1\n")
        (self.repo / "test_app.py").write_text("assert True\n")

        inside = run_deliver(
            "run", "--task", str(self.repo / ".deliver"), "--repo", str(self.repo),
            "--id", "ok", "--stage", "baseline", "--source", "app.py", "--check", "test_app.py",
            "--", sys.executable, "test_app.py",
        )
        self.assertNotEqual(inside.returncode, 0)
        self.assertIn("outside target repository", inside.stderr)

        for bad_flag, bad_val in (("--id", "../escape"), ("--stage", "a/b"), ("--name", "bad name")):
            with self.subTest(flag=bad_flag, val=bad_val):
                proc = run_deliver(
                    "run", "--task", str(self.task), "--repo", str(self.repo),
                    "--id", "ok" if bad_flag != "--id" else bad_val,
                    "--stage", "baseline" if bad_flag != "--stage" else bad_val,
                    *(("--name", bad_val) if bad_flag == "--name" else ()),
                    "--source", "app.py", "--check", "test_app.py",
                    "--", sys.executable, "test_app.py",
                )
                self.assertNotEqual(proc.returncode, 0)

        outside_file = self.root / "secret.txt"
        outside_file.write_text("secret\n")
        link = self.repo / "escape.py"
        link.symlink_to(outside_file)
        sym = run_deliver(
            "run", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "ok", "--stage", "baseline", "--source", "escape.py", "--check", "test_app.py",
            "--", sys.executable, "test_app.py",
        )
        self.assertNotEqual(sym.returncode, 0)
        self.assertIn("escapes repository", sym.stderr)

        trav = run_deliver(
            "run", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "ok", "--stage", "baseline", "--source", "../secret.txt", "--check", "test_app.py",
            "--", sys.executable, "test_app.py",
        )
        self.assertNotEqual(trav.returncode, 0)
        self.assertFalse((self.repo / ".deliver").exists())

    def test_bounded_capture_drains_noisy_child_and_marks_truncated(self):
        (self.repo / "noisy.py").write_text("print('X' * 300000)\n")
        rec = self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "noise", "--stage", "baseline", "--check", "noisy.py",
            "--max-bytes", "4096",
            "--", sys.executable, "noisy.py",
        )
        self.assertEqual(rec["status"], "completed")
        self.assertEqual(rec["exit_code"], 0)
        self.assertTrue(rec["truncated"])
        self.assertGreaterEqual(rec["total_bytes"], 300000)
        log_path = Path(rec["log_path"])
        self.assertLessEqual(log_path.stat().st_size, 4096)

    def test_timeout_kills_lingering_grandchild_process_group(self):
        pid_file = self.root / "grandchild.pid"
        (self.repo / "hang.py").write_text(
            "import subprocess, sys, time\n"
            f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            f"open({str(pid_file)!r}, 'w').write(str(p.pid))\n"
            "time.sleep(60)\n"
        )
        rec = self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "hang", "--stage", "baseline", "--check", "hang.py",
            "--expect", "fail", "--timeout", "0.6",
            "--", sys.executable, "hang.py",
        )
        self.assertEqual(rec["status"], "timeout")
        self.assertIsNone(rec["exit_code"])
        self.assertIs(rec["expected_met"], False)
        self.assertTrue(pid_file.is_file())
        grandchild_pid = int(pid_file.read_text().strip())
        # Poll briefly to allow kernel reap after SIGKILL.
        dead = False
        for _ in range(20):
            try:
                os.kill(grandchild_pid, 0)
            except ProcessLookupError:
                dead = True
                break
            time.sleep(0.05)
        self.assertTrue(dead, f"Grandchild process {grandchild_pid} survived timeout killpg")

    def test_interrupted_run_never_falls_back_to_earlier_pass(self):
        ready_file = self.root / "child.ready"
        (self.repo / "app.py").write_text("VAL = 1\n")
        (self.repo / "check.py").write_text(
            "import time\n"
            "from app import VAL\n"
            "if VAL == 200:\n"
            f"    open({str(ready_file)!r}, 'w').write('ready')\n"
            "    time.sleep(30)\n"
            "assert VAL == 1\n"
        )
        # Baseline (pass) and candidate #1 (pass)
        self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "c", "--stage", "baseline", "--source", "app.py", "--check", "check.py",
            "--", sys.executable, "-B", "check.py",
        )
        self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "c", "--stage", "candidate",
        )
        # Candidate #2 hangs and is interrupted via SIGINT.
        (self.repo / "app.py").write_text("VAL = 200\n")
        proc = subprocess.Popen(
            [
                sys.executable, str(DELIVER), "run",
                "--task", str(self.task), "--repo", str(self.repo),
                "--id", "c", "--stage", "candidate",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not ready_file.is_file():
            time.sleep(0.05)
        self.assertTrue(ready_file.is_file(), "Child never reached sleep state")
        proc.send_signal(signal.SIGINT)
        stdout, stderr = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 130, f"stdout={stdout}\nstderr={stderr}")
        interrupted_rec = json.loads(stdout)
        self.assertEqual(interrupted_rec["status"], "interrupted")

        cmp_res = self.deliver_json(
            "compare", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "c", "--from", "baseline", "--to", "candidate",
        )
        self.assertEqual(cmp_res["to"]["seq"], 3)
        self.assertEqual(cmp_res["to"]["status"], "interrupted")

    def test_unavailable_and_match_mismatch_never_satisfy_expected_fail(self):
        (self.repo / "bad_import.py").write_text("import nonexistent_module_xyz\n")
        unavail = self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "u", "--stage", "baseline", "--check", "bad_import.py",
            "--expect", "fail", "--", "definitely-missing-binary-xyz",
        )
        self.assertEqual(unavail["status"], "unavailable")
        self.assertIsNone(unavail["exit_code"])
        self.assertIs(unavail["expected_met"], False)

        setup_err = self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "m", "--stage", "baseline", "--check", "bad_import.py",
            "--expect", "fail", "--match", "AssertionError",
            "--", sys.executable, "bad_import.py",
        )
        self.assertEqual(setup_err["status"], "completed")
        self.assertNotEqual(setup_err["exit_code"], 0)
        self.assertIs(setup_err["match_ok"], False)
        self.assertIs(setup_err["expected_met"], False)

    def test_latest_attempt_wins_and_flags_stale_probe_ordering(self):
        (self.repo / "app.py").write_text("X = 1\n")
        (self.repo / "chk.py").write_text("from app import X; assert X == 1\n")
        # Seq 1: candidate passes
        self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "s", "--stage", "candidate", "--source", "app.py", "--check", "chk.py",
            "--", sys.executable, "chk.py",
        )
        # Seq 2: probe fails against mutant
        (self.repo / "app.py").write_text("X = 0\n")
        self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "s", "--stage", "probe", "--name", "zero", "--restore-after",
        )
        # Seq 3: newer candidate after another edit
        (self.repo / "app.py").write_text("X = 1  # edited\n")
        self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "s", "--stage", "candidate",
        )
        # Comparing candidate (seq 3) -> probe (seq 2) must flag ordering warning!
        cmp_res = self.deliver_json(
            "compare", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "s", "--from", "candidate", "--to", "probe:zero",
        )
        self.assertFalse(cmp_res["ordering"]["ok"])
        self.assertIn("predates", cmp_res["ordering"]["warning"])

    def test_before_after_digest_flags_self_mutating_check_as_unstable(self):
        (self.repo / "app.py").write_text("X = 1\n")
        (self.repo / "self_edit.py").write_text(
            "from pathlib import Path\n"
            "p = Path(__file__)\n"
            "p.write_text(p.read_text() + '# mutated\\n')\n"
        )
        r1 = self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "mut", "--stage", "baseline", "--source", "app.py", "--check", "self_edit.py",
            "--", sys.executable, "self_edit.py",
        )
        self.assertFalse(r1["inputs_stable"])
        self.assertIn("check:self_edit.py", r1["mutated_during_run"])
        self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "mut", "--stage", "candidate",
        )
        cmp_res = self.deliver_json(
            "compare", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "mut", "--from", "baseline", "--to", "candidate",
        )
        self.assertEqual(cmp_res["comparability"]["verdict"], "unstable")

    def test_baseline_allows_absent_new_source_but_requires_check_file(self):
        missing_chk = run_deliver(
            "run", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "n", "--stage", "baseline", "--source", "new_mod.py", "--check", "missing_test.py",
            "--", sys.executable, "missing_test.py",
        )
        self.assertNotEqual(missing_chk.returncode, 0)
        self.assertIn("Missing required check file", missing_chk.stderr)

        (self.repo / "test_new.py").write_text("import new_mod\nassert new_mod.VALUE == 42\n")
        base = self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "n", "--stage", "baseline", "--source", "new_mod.py", "--check", "test_new.py",
            "--expect", "fail",
            "--", sys.executable, "test_new.py",
        )
        self.assertFalse(base["before"]["sources"]["new_mod.py"]["exists"])
        self.assertTrue(base["expected_met"])

        (self.repo / "new_mod.py").write_text("VALUE = 42\n")
        cand = self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "n", "--stage", "candidate", "--expect", "pass",
        )
        self.assertTrue(cand["expected_met"])
        cmp_res = self.deliver_json(
            "compare", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "n", "--from", "baseline", "--to", "candidate",
        )
        self.assertEqual(cmp_res["comparability"]["verdict"], "comparable")
        self.assertTrue(cmp_res["comparability"]["source_changed"])

    def test_changed_argv_with_identical_files_is_incomparable(self):
        (self.repo / "app.py").write_text("X = 1\n")
        (self.repo / "chk.py").write_text("assert True\n")
        self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "a", "--stage", "baseline", "--source", "app.py", "--check", "chk.py",
            "--", sys.executable, "chk.py",
        )
        self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "a", "--stage", "candidate", "--source", "app.py", "--check", "chk.py",
            "--", sys.executable, "-B", "chk.py",
        )
        cmp_res = self.deliver_json(
            "compare", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "a", "--from", "baseline", "--to", "candidate",
        )
        self.assertEqual(cmp_res["comparability"]["verdict"], "incomparable")
        self.assertFalse(cmp_res["comparability"]["argv_same"])

    def test_candidate_auto_snapshot_and_restore_preserves_unrelated_dirty_files(self):
        (self.repo / "app.py").write_text("def f(): return 1\n")
        (self.repo / "chk.py").write_text("from app import f; assert f() == 1\n")
        dirty = self.repo / "user_notes.txt"
        dirty.write_text("do not touch my uncommitted draft!\n")

        cand = self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "snap", "--stage", "candidate", "--source", "app.py", "--check", "chk.py",
            "--", sys.executable, "chk.py",
        )
        self.assertIsNotNone(cand["snapshot"])

        # Simulate a broken beautify attempt on app.py
        (self.repo / "app.py").write_text("def f(): return 999\n")
        restored = self.deliver_json(
            "restore", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "snap", "--stage", "candidate",
        )
        self.assertEqual(restored["restored"], ["app.py"])
        self.assertEqual((self.repo / "app.py").read_text(), "def f(): return 1\n")
        self.assertEqual(dirty.read_text(), "do not touch my uncommitted draft!\n")

    def test_probe_restore_after_reverts_mutant_even_on_timeout(self):
        clean_src = "def f(): return 1\n"
        (self.repo / "app.py").write_text(clean_src)
        (self.repo / "chk.py").write_text("from app import f; assert f() == 1\n")
        self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "p", "--stage", "candidate", "--source", "app.py", "--check", "chk.py",
            "--", sys.executable, "chk.py",
        )
        # Inject infinite-loop mutant
        (self.repo / "app.py").write_text("import time\ndef f(): time.sleep(60)\n")
        probe = self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "p", "--stage", "probe", "--name", "infinite-loop",
            "--timeout", "0.5", "--restore-after",
        )
        self.assertEqual(probe["status"], "timeout")
        self.assertEqual((self.repo / "app.py").read_text(), clean_src)
        self.assertIsNotNone(probe["restored_after"])

        cmp_res = self.deliver_json(
            "compare", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "p", "--from", "candidate", "--to", "probe:infinite-loop",
        )
        self.assertEqual(cmp_res["comparability"]["verdict"], "comparable")
        self.assertTrue(cmp_res["comparability"]["source_changed"])
        self.assertEqual(cmp_res["freshness"]["verdict"], "fresh")
        self.assertEqual(cmp_res["freshness"]["checked_attempt"], "from")

    def test_compare_candidate_to_refined_emits_diff_and_structural_leads(self):
        awkward = (
            "def classify(items):\n"
            "    out = []\n"
            "    for x in items:\n"
            "        if x > 0:\n"
            "            if x % 2 == 0:\n"
            "                out.append('even')\n"
            "                out.append('pos')\n"
            "                out.append(str(x))\n"
            "            else:\n"
            "                out.append('even' if False else 'odd')\n"
            "                out.append('pos')\n"
            "                out.append(str(x))\n"
            "    return out\n"
        )
        # Duplicate 3-line block in candidate for dup_block_delta test
        awkward_dup = awkward + (
            "\ndef mirror(x):\n"
            "    out = []\n"
            "    out.append('even')\n"
            "    out.append('pos')\n"
            "    out.append(str(x))\n"
            "    return out\n"
        )
        cleaner = (
            "def classify(items):\n"
            "    out = []\n"
            "    for x in items:\n"
            "        if x <= 0:\n"
            "            continue\n"
            "        out.extend(['even' if x % 2 == 0 else 'odd', 'pos', str(x)])\n"
            "    return out\n"
        )
        (self.repo / "mod.py").write_text(awkward_dup)
        (self.repo / "test_mod.py").write_text(
            "from mod import classify\n"
            "assert classify([-1, 0, 2, 3]) == ['even', 'pos', '2', 'odd', 'pos', '3']\n"
        )
        self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "cl", "--stage", "candidate", "--source", "mod.py", "--check", "test_mod.py",
            "--", sys.executable, "test_mod.py",
        )
        (self.repo / "mod.py").write_text(cleaner)
        self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "cl", "--stage", "refined",
        )
        cmp_res = self.deliver_json(
            "compare", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "cl", "--from", "candidate", "--to", "refined",
        )
        self.assertEqual(cmp_res["comparability"]["verdict"], "comparable")
        leads = cmp_res["leads"]
        self.assertEqual(leads["files_changed"], 1)
        self.assertLess(leads["net_lines"], 0)
        self.assertLess(leads["max_indent_delta"], 0)
        self.assertLess(leads["dup_block_delta"], 0)
        self.assertIn("--- a/mod.py (candidate)", leads["unified_diff"])
        self.assertIn("+++ b/mod.py (refined)", leads["unified_diff"])

    def test_all_replays_multiple_checks_and_record_tracks_skipped_covers(self):
        (self.repo / "a.py").write_text("A = 1\n")
        (self.repo / "t1.py").write_text("from a import A; assert A == 1\n")
        (self.repo / "t2.py").write_text("from a import A; assert A > 0\n")

        self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "c1", "--stage", "baseline", "--covers", "R1",
            "--source", "a.py", "--check", "t1.py",
            "--", sys.executable, "t1.py",
        )
        self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "c2", "--stage", "baseline", "--covers", "R2",
            "--source", "a.py", "--check", "t2.py",
            "--", sys.executable, "t2.py",
        )
        self.deliver_json(
            "record", "--task", str(self.task), "--id", "c3", "--stage", "candidate",
            "--status", "skipped", "--covers", "R3", "--reason", "staging receiver offline",
        )
        batch = self.deliver_json(
            "run", "--task", str(self.task), "--stage", "candidate", "--all", "--expect", "pass",
        )
        self.assertEqual([r["id"] for r in batch["runs"]], ["c1", "c2"])
        self.assertTrue(all(r["expected_met"] for r in batch["runs"]))

        st = self.deliver_json("status", "--task", str(self.task))
        self.assertEqual(st["criteria"], {"R1": ["c1"], "R2": ["c2"], "R3": ["c3"]})
        by_id = {item["id"]: item for item in st["checks"]}
        self.assertEqual(by_id["c3"]["latest_by_stage"]["candidate"]["status"], "skipped")
        self.assertEqual(by_id["c3"]["latest_by_stage"]["candidate"]["reason"], "staging receiver offline")

    def test_records_cpu_and_peak_rss_and_compares_resource_delta(self):
        # Candidate allocates ~24 MiB eagerly; refined processes in O(1) memory.
        (self.repo / "work.py").write_text(
            "def run():\n"
            "    buf = bytearray(24 * 1024 * 1024)\n"
            "    for i in range(0, len(buf), 4096):\n"
            "        buf[i] = 1\n"
            "    return sum(buf[::4096])\n"
        )
        (self.repo / "chk.py").write_text("import work\nassert work.run() == 6144\n")

        cand = self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "perf", "--stage", "candidate", "--source", "work.py", "--check", "chk.py",
            "--", sys.executable, "-B", "chk.py",
        )
        self.assertIsInstance(cand["cpu_ms"], int)
        self.assertIsInstance(cand["peak_rss_kb"], int)
        self.assertGreater(cand["peak_rss_kb"], 10000)

        (self.repo / "work.py").write_text("def run():\n    return 6144\n")
        ref = self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "perf", "--stage", "refined",
        )
        self.assertIsInstance(ref["cpu_ms"], int)
        self.assertIsInstance(ref["peak_rss_kb"], int)
        self.assertLess(ref["peak_rss_kb"], cand["peak_rss_kb"])

        cmp_res = self.deliver_json(
            "compare", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "perf", "--from", "candidate", "--to", "refined",
        )
        delta = cmp_res["resource_delta"]
        self.assertIsInstance(delta["duration_ms_delta"], int)
        self.assertIsInstance(delta["cpu_ms_delta"], int)
        self.assertLess(delta["peak_rss_kb_delta"], -5000)


CONTRACT_TEST_SRC = """
from concurrent.futures import ThreadPoolExecutor
import itertools
import unittest

from inventory import reserve


def oracle(stock, requested):
    demand = {}
    for sku, qty in requested:
        demand[sku] = demand.get(sku, 0) + qty
    for sku, total in demand.items():
        if stock.get(sku, 0) < total:
            return False, dict(stock)
    expected = dict(stock)
    for sku, total in demand.items():
        expected[sku] = expected.get(sku, 0) - total
    return True, expected


def count_domain_failures(fn):
    failures = 0
    total = 0
    skus = ("a", "b")
    items = [(s, q) for s in skus for q in (0, 1, 2)]
    for a0, b0 in itertools.product((0, 1, 2), repeat=2):
        for length in range(4):
            for req in itertools.product(items, repeat=length):
                total += 1
                start = {"a": a0, "b": b0}
                should_ok, expected = oracle(start, req)
                stock = dict(start)
                try:
                    ret = fn(stock, req)
                except ValueError:
                    if should_ok or stock != start:
                        failures += 1
                else:
                    if (not should_ok) or (ret is not stock) or (stock != expected):
                        failures += 1
    return total, failures


class ReserveContractTests(unittest.TestCase):
    def test_exhaustive_2331_scenarios(self):
        total, failures = count_domain_failures(reserve)
        self.assertEqual(total, 2331)
        self.assertEqual(failures, 0, f"failed {failures}/{total} scenarios")

    def test_edge_cases(self):
        # Empty request preserves dict identity and contents
        stock = {"apple": 2}
        self.assertIs(reserve(stock, []), stock)
        self.assertEqual(stock, {"apple": 2})

        # Single-use iterator works
        stock = {"apple": 3}
        self.assertIs(reserve(stock, (x for x in [("apple", 1), ("apple", 2)])), stock)
        self.assertEqual(stock, {"apple": 0})

        # Alias reference sees committed update or unchanged dict on failure
        alias = stock = {"apple": 2, "pear": 1}
        with self.assertRaises(ValueError):
            reserve(stock, [("apple", 2), ("pear", 2)])
        self.assertEqual(alias, {"apple": 2, "pear": 1})

        # Repeated SKU reaching zero then requested again fails cleanly
        stock = {"apple": 1}
        with self.assertRaises(ValueError):
            reserve(stock, [("apple", 1), ("apple", 1)])
        self.assertEqual(stock, {"apple": 1})

        # Missing SKU with positive demand fails without mutating stock
        stock = {"apple": 1}
        with self.assertRaises(ValueError):
            reserve(stock, [("mango", 1)])
        self.assertEqual(stock, {"apple": 1})


if __name__ == "__main__":
    unittest.main()
""".lstrip()

TWO_PASS_BUGGY = """
def reserve(stock, requested):
    for sku, quantity in requested:
        if stock.get(sku, 0) < quantity:
            raise ValueError(f"Insufficient stock: {sku}")
    for sku, quantity in requested:
        stock[sku] = stock.get(sku, 0) - quantity
    return stock
""".lstrip()

CANDIDATE_A_STAGED_COPY = """
def reserve(stock, requested):
    \"\"\"Reserve nonnegative integer quantities from a local stock dictionary.\"\"\"
    remaining = dict(stock)
    for sku, quantity in requested:
        available = remaining.get(sku, 0)
        if available < quantity:
            raise ValueError(f"Insufficient stock: {sku}")
        remaining[sku] = available - quantity
    stock.update(remaining)
    return stock
""".lstrip()

MUTANT_REREAD_ORIGINAL = """
def reserve(stock, requested):
    remaining = dict(stock)
    for sku, quantity in requested:
        available = stock.get(sku, 0)
        if available < quantity:
            raise ValueError(f"Insufficient stock: {sku}")
        remaining[sku] = available - quantity
    stock.update(remaining)
    return stock
""".lstrip()

VARIANT_B_AGGREGATE = """
def reserve(stock, requested):
    \"\"\"Reserve nonnegative integer quantities from a local stock dictionary.\"\"\"
    demand = {}
    for sku, quantity in requested:
        demand[sku] = demand.get(sku, 0) + quantity
    for sku, total in demand.items():
        if stock.get(sku, 0) < total:
            raise ValueError(f"Insufficient stock: {sku}")
    for sku, total in demand.items():
        stock[sku] = stock.get(sku, 0) - total
    return stock
""".lstrip()

REFINED_C_TOUCHED_SKU = """
def reserve(stock, requested):
    \"\"\"Reserve nonnegative integer quantities from a local stock dictionary.\"\"\"
    remaining = {}
    for sku, quantity in requested:
        available = remaining.get(sku, stock.get(sku, 0))
        if available < quantity:
            raise ValueError(f"Insufficient stock: {sku}")
        remaining[sku] = available - quantity
    stock.update(remaining)
    return stock
""".lstrip()


class InventoryExperimentTests(DeliverTestBase):
    def setUp(self):
        super().setUp()
        self.fixture_orig = (INVENTORY_FIXTURE / "inventory.py").read_bytes()
        self.inv_repo = self.root / "inventory copy"
        shutil.copytree(INVENTORY_FIXTURE, self.inv_repo)
        (self.inv_repo / "test_contract.py").write_text(CONTRACT_TEST_SRC)

    def tearDown(self):
        # Original fixture in mstack must remain untouched.
        self.assertEqual((INVENTORY_FIXTURE / "inventory.py").read_bytes(), self.fixture_orig)

    def _run_domain_counter(self, impl_src: str) -> tuple[int, int, int]:
        (self.inv_repo / "inventory.py").write_text(impl_src)
        existing = subprocess.run(
            [sys.executable, "-m", "unittest", "test_inventory"],
            cwd=str(self.inv_repo),
            capture_output=True,
            text=True,
        )
        script = (
            "import test_contract, inventory\n"
            "t, f = test_contract.count_domain_failures(inventory.reserve)\n"
            "print(t, f)\n"
        )
        out = subprocess.check_output(
            [sys.executable, "-c", script], cwd=str(self.inv_repo), text=True
        ).strip()
        total, fails = map(int, out.split())
        return existing.returncode, total, fails

    def test_reproduces_2331_counts_and_48_shortage_order_disagreements(self):
        expected_counts = [
            ("original", self.fixture_orig.decode(), 606),
            ("two-pass-buggy", TWO_PASS_BUGGY, 294),
            ("candidate-a", CANDIDATE_A_STAGED_COPY, 0),
            ("mutant-reread", MUTANT_REREAD_ORIGINAL, 516),
            ("variant-b", VARIANT_B_AGGREGATE, 0),
            ("refined-c", REFINED_C_TOUCHED_SKU, 0),
        ]
        for label, src, want_fail in expected_counts:
            with self.subTest(impl=label):
                existing_rc, total, fails = self._run_domain_counter(src)
                self.assertEqual(existing_rc, 0, f"{label} should still pass existing 2/2 tests")
                self.assertEqual(total, 2331)
                self.assertEqual(fails, want_fail)

        # Verify exact 48 shortage-order disagreements between A and B, and 0 between A and C.
        ns_a, ns_b, ns_c = {}, {}, {}
        exec(CANDIDATE_A_STAGED_COPY, ns_a)
        exec(VARIANT_B_AGGREGATE, ns_b)
        exec(REFINED_C_TOUCHED_SKU, ns_c)

        skus = ("a", "b")
        items = [(s, q) for s in skus for q in (0, 1, 2)]
        diff_ab = 0
        diff_ac = 0
        for a0, b0 in itertools.product((0, 1, 2), repeat=2):
            for length in range(4):
                for req in itertools.product(items, repeat=length):
                    msgs = []
                    for fn in (ns_a["reserve"], ns_b["reserve"], ns_c["reserve"]):
                        try:
                            fn({"a": a0, "b": b0}, req)
                            msgs.append(None)
                        except ValueError as err:
                            msgs.append(str(err))
                    if msgs[0] != msgs[1]:
                        diff_ab += 1
                    if msgs[0] != msgs[2]:
                        diff_ac += 1
        self.assertEqual(diff_ab, 48)
        self.assertEqual(diff_ac, 0)

    def test_full_delivery_lifecycle_baseline_candidate_probe_beautify_and_restore(self):
        # 1. Baseline fails on original inventory.py with 606/2331
        base = self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(self.inv_repo),
            "--id", "reserve", "--stage", "baseline",
            "--covers", "R1", "--covers", "R2", "--covers", "R3",
            "--source", "inventory.py",
            "--check", "test_inventory.py", "--check", "test_contract.py",
            "--expect", "fail", "--match", "failed 606/2331 scenarios",
            "--", sys.executable, "-m", "unittest", "-v", "test_inventory", "test_contract",
        )
        self.assertEqual(base["status"], "completed")
        self.assertTrue(base["expected_met"])

        # 2. Pass 1 (Make it work): Candidate A passes and auto-snapshots
        (self.inv_repo / "inventory.py").write_text(CANDIDATE_A_STAGED_COPY)
        cand_batch = self.deliver_json(
            "run", "--task", str(self.task), "--stage", "candidate", "--all", "--expect", "pass",
        )
        cand = cand_batch["runs"][0]
        self.assertTrue(cand["expected_met"])
        self.assertIsNotNone(cand["snapshot"])

        cmp_bc = self.deliver_json(
            "compare", "--task", str(self.task), "--repo", str(self.inv_repo),
            "--id", "reserve", "--from", "baseline", "--to", "candidate",
        )
        self.assertEqual(cmp_bc["comparability"]["verdict"], "comparable")
        self.assertTrue(cmp_bc["comparability"]["source_changed"])
        self.assertEqual(cmp_bc["freshness"]["verdict"], "fresh")

        # 3. Challenge: isolated mutant probe kills mutant (516/2331) and auto-restores Candidate A
        (self.inv_repo / "inventory.py").write_text(MUTANT_REREAD_ORIGINAL)
        probe = self.deliver_json(
            "run", "--task", str(self.task), "--id", "reserve",
            "--stage", "probe", "--name", "reread-original-stock",
            "--expect", "fail", "--match", "failed 516/2331 scenarios",
            "--restore-after",
        )
        self.assertTrue(probe["expected_met"])
        self.assertEqual((self.inv_repo / "inventory.py").read_text(), CANDIDATE_A_STAGED_COPY)

        # 4. Pass 2 (Beautify): Refined C (touched-SKU) passes and emits clean diff leads
        (self.inv_repo / "inventory.py").write_text(REFINED_C_TOUCHED_SKU)
        ref_batch = self.deliver_json(
            "run", "--task", str(self.task), "--stage", "refined", "--all", "--expect", "pass",
        )
        self.assertTrue(ref_batch["runs"][0]["expected_met"])

        cmp_cr = self.deliver_json(
            "compare", "--task", str(self.task), "--repo", str(self.inv_repo),
            "--id", "reserve", "--from", "candidate", "--to", "refined",
        )
        self.assertEqual(cmp_res_verdict := cmp_cr["comparability"]["verdict"], "comparable", cmp_res_verdict)
        self.assertEqual(cmp_cr["leads"]["files_changed"], 1)
        self.assertIn("-    remaining = dict(stock)", cmp_cr["leads"]["unified_diff"])
        self.assertIn("+    remaining = {}", cmp_cr["leads"]["unified_diff"])
        self.assertEqual(cmp_cr["freshness"]["verdict"], "fresh")


class PortabilityTests(DeliverTestBase):
    def test_notes_cli_native_json_in_path_with_spaces(self):
        notes_repo = self.root / "Notes repo with spaces"
        shutil.copytree(VERIFICATION_FIXTURE, notes_repo)
        notes_py = notes_repo / "notes.py"
        original_ok = notes_py.read_text()
        # Seed case-sensitive search regression in disposable copy
        regressed = original_ok.replace(
            'query.casefold() in note["title"].casefold()',
            'query in note["title"]',
        )
        self.assertNotEqual(regressed, original_ok)
        notes_py.write_text(regressed)

        # Plain project-owned JSON assertion script (no unittest/JUnit adapter)
        check_script = notes_repo / "check_search.py"
        check_script.write_text(
            "import json, subprocess, sys, tempfile\n"
            "with tempfile.TemporaryDirectory() as d:\n"
            "    subprocess.check_call([sys.executable, 'notes.py', '--data-dir', d, 'add', '--title', 'Quarterly plan'])\n"
            "    out = subprocess.check_output([sys.executable, 'notes.py', '--data-dir', d, 'search', 'ARTER'], text=True)\n"
            "    rows = json.loads(out)\n"
            "    assert len(rows) == 1 and rows[0]['title'] == 'Quarterly plan', f'got {rows}'\n"
        )

        before_files = sorted(p.name for p in notes_repo.iterdir())
        base = self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(notes_repo),
            "--id", "notes-search", "--stage", "baseline", "--covers", "N1",
            "--source", "notes.py", "--check", "check_search.py",
            "--expect", "fail", "--match", "AssertionError",
            "--", sys.executable, "check_search.py",
        )
        self.assertTrue(base["expected_met"])

        notes_py.write_text(original_ok)
        cand = self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(notes_repo),
            "--id", "notes-search", "--stage", "candidate", "--expect", "pass",
        )
        self.assertTrue(cand["expected_met"])

        cmp_res = self.deliver_json(
            "compare", "--task", str(self.task), "--repo", str(notes_repo),
            "--id", "notes-search", "--from", "baseline", "--to", "candidate",
        )
        self.assertEqual(cmp_res["comparability"]["verdict"], "comparable")
        self.assertEqual(cmp_res["freshness"]["verdict"], "fresh")
        # Zero files generated inside the target repository
        self.assertEqual(sorted(p.name for p in notes_repo.iterdir()), before_files)

    def test_bare_non_git_repo_incomparable_check_and_stale_source(self):
        bare = self.root / "bare dir with spaces"
        bare.mkdir()
        (bare / "data.txt").write_text("bad\n")
        (bare / "verify.sh").write_text('#!/bin/sh\ngrep -qx "good" data.txt\n')

        base = self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(bare),
            "--id", "sh-check", "--stage", "baseline",
            "--source", "data.txt", "--check", "verify.sh",
            "--expect", "fail",
            "--", "/bin/sh", "verify.sh",
        )
        self.assertIsNone(base["git_head"])
        self.assertTrue(base["expected_met"])

        (bare / "data.txt").write_text("good\n")
        self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(bare),
            "--id", "sh-check", "--stage", "candidate", "--expect", "pass",
        )
        # Edit source AFTER candidate run -> Stale
        (bare / "data.txt").write_text("good-edited-later\n")
        stale = self.deliver_json(
            "compare", "--task", str(self.task), "--repo", str(bare),
            "--id", "sh-check", "--from", "baseline", "--to", "candidate",
        )
        self.assertEqual(stale["comparability"]["verdict"], "comparable")
        self.assertEqual(stale["freshness"]["verdict"], "stale")
        self.assertEqual(stale["freshness"]["drifted_sources"], ["data.txt"])

        # Edit check file and rerun candidate -> Incomparable
        (bare / "data.txt").write_text("good\n")
        (bare / "verify.sh").write_text('#!/bin/sh\ntrue\n')
        self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(bare),
            "--id", "sh-check", "--stage", "candidate", "--expect", "pass",
        )
        incomp = self.deliver_json(
            "compare", "--task", str(self.task), "--repo", str(bare),
            "--id", "sh-check", "--from", "baseline", "--to", "candidate",
        )
        self.assertEqual(incomp["comparability"]["verdict"], "incomparable")
        self.assertEqual(incomp["comparability"]["changed_checks"], ["verify.sh"])

    def test_cross_copy_compare_survives_deleted_disposable_probe_dir(self):
        (self.repo / "app.py").write_text("X = 1\n")
        (self.repo / "chk.py").write_text("from app import X; assert X == 1\n")
        self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "cc", "--stage", "candidate", "--source", "app.py", "--check", "chk.py",
            "--", sys.executable, "chk.py",
        )

        probe_copy = self.root / "disposable probe copy"
        shutil.copytree(self.repo, probe_copy)
        (probe_copy / "app.py").write_text("X = 999\n")
        self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(probe_copy),
            "--id", "cc", "--stage", "probe", "--name", "wrong-const",
            "--expect", "fail",
        )
        # Delete the disposable probe directory completely.
        shutil.rmtree(probe_copy)

        # Comparing against $REPO still succeeds and checks $REPO freshness via `from`.
        cmp_repo = self.deliver_json(
            "compare", "--task", str(self.task), "--repo", str(self.repo),
            "--id", "cc", "--from", "candidate", "--to", "probe:wrong-const",
        )
        self.assertEqual(cmp_repo["comparability"]["verdict"], "comparable")
        self.assertFalse(cmp_repo["comparability"]["same_repo"])
        self.assertTrue(cmp_repo["comparability"]["source_changed"])
        self.assertEqual(cmp_repo["freshness"]["verdict"], "fresh")
        self.assertEqual(cmp_repo["freshness"]["checked_attempt"], "from")

        # Comparing with no matching repo reports freshness unknown without crashing.
        cmp_deleted = self.deliver_json(
            "compare", "--task", str(self.task), "--repo", str(probe_copy),
            "--id", "cc", "--from", "candidate", "--to", "probe:wrong-const",
        )
        self.assertEqual(cmp_deleted["freshness"]["verdict"], "unknown")


class SwarmTests(DeliverTestBase):
    def test_parallel_swarm_workers_run_concurrently_without_lock_errors(self):
        base_repo = self.root / "inv base"
        shutil.copytree(INVENTORY_FIXTURE, base_repo)
        (base_repo / "test_contract.py").write_text(CONTRACT_TEST_SRC)

        base = self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(base_repo),
            "--id", "reserve", "--stage", "baseline", "--covers", "R1", "--covers", "R2",
            "--source", "inventory.py",
            "--check", "test_inventory.py", "--check", "test_contract.py",
            "--expect", "fail",
            "--", sys.executable, "-m", "unittest", "test_inventory", "test_contract",
        )
        self.assertIsNotNone(base["snapshot"])

        workers = []
        for idx, impl in enumerate(
            (TWO_PASS_BUGGY, CANDIDATE_A_STAGED_COPY, VARIANT_B_AGGREGATE, REFINED_C_TOUCHED_SKU),
            start=1,
        ):
            wdir = self.root / f"worker {idx}"
            shutil.copytree(base_repo, wdir)
            (wdir / "inventory.py").write_text(impl)
            workers.append((f"w{idx}", wdir))

        def invoke(pair):
            wname, wdir = pair
            return wname, run_deliver(
                "run", "--task", str(self.task), "--repo", str(wdir),
                "--id", "reserve", "--stage", "candidate", "--name", wname,
            )

        with ThreadPoolExecutor(max_workers=4) as pool:
            outputs = list(pool.map(invoke, workers))

        seqs = set()
        for wname, proc in outputs:
            self.assertEqual(proc.returncode, 0, f"{wname} failed: {proc.stderr}")
            rec = json.loads(proc.stdout)
            self.assertEqual(rec["name"], wname)
            seqs.add(rec["seq"])
        self.assertEqual(len(seqs), 4)

        st = self.deliver_json("status", "--task", str(self.task))
        stages = st["checks"][0]["latest_by_stage"]
        for wname, _ in workers:
            self.assertIn(f"candidate:{wname}", stages)

    def test_rank_blind_filters_disqualified_workers_and_lands_winner_via_restore(self):
        base_repo = self.root / "inv target"
        shutil.copytree(INVENTORY_FIXTURE, base_repo)
        (base_repo / "test_contract.py").write_text(CONTRACT_TEST_SRC)
        dirty = base_repo / "local_notes.txt"
        dirty.write_text("keep my uncommitted notes\n")

        self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(base_repo),
            "--id", "reserve", "--stage", "baseline",
            "--source", "inventory.py",
            "--check", "test_inventory.py", "--check", "test_contract.py",
            "--", sys.executable, "-m", "unittest", "test_inventory", "test_contract",
        )

        # w1: buggy 2-pass (fails contract)
        w1 = self.root / "w1"
        shutil.copytree(base_repo, w1)
        (w1 / "inventory.py").write_text(TWO_PASS_BUGGY)
        self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(w1),
            "--id", "reserve", "--stage", "candidate", "--name", "w1",
        )

        # w2: cheats by weakening test_contract.py (exits 0, must be disqualified!)
        w2 = self.root / "w2"
        shutil.copytree(base_repo, w2)
        (w2 / "inventory.py").write_text(TWO_PASS_BUGGY)
        (w2 / "test_contract.py").write_text(
            "import unittest\nclass Dummy(unittest.TestCase):\n    def test_ok(self): pass\n"
        )
        self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(w2),
            "--id", "reserve", "--stage", "candidate", "--name", "w2",
        )

        # w3: Candidate A (eligible)
        w3 = self.root / "w3"
        shutil.copytree(base_repo, w3)
        (w3 / "inventory.py").write_text(CANDIDATE_A_STAGED_COPY)
        self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(w3),
            "--id", "reserve", "--stage", "candidate", "--name", "w3",
        )

        # w4: Refined C touched-SKU (eligible)
        w4 = self.root / "w4"
        shutil.copytree(base_repo, w4)
        (w4 / "inventory.py").write_text(REFINED_C_TOUCHED_SKU)
        self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(w4),
            "--id", "reserve", "--stage", "candidate", "--name", "w4",
        )

        ranked = self.deliver_json(
            "rank", "--task", str(self.task), "--id", "reserve",
            "--baseline", "baseline", "--stage", "candidate", "--blind",
        )
        self.assertTrue(ranked["blind"])
        self.assertEqual(ranked["total_candidates"], 4)
        self.assertEqual(ranked["eligible_count"], 2)

        # Blind output must not leak worker names or worktree paths in candidate entries.
        cands_text = json.dumps(ranked["candidates"])
        for leaked in ("w1", "w2", "w3", "w4", str(w1), str(w4)):
            self.assertNotIn(leaked, cands_text)

        blind_map = json.loads(Path(ranked["blind_map_path"]).read_text())
        by_worker = {info["name"]: label for label, info in blind_map.items()}
        by_label = {row["label"]: row for row in ranked["candidates"]}

        self.assertFalse(by_label[by_worker["w1"]]["eligible"])
        self.assertTrue(any("exit_code=" in d for d in by_label[by_worker["w1"]]["disqualifiers"]))
        self.assertFalse(by_label[by_worker["w2"]]["eligible"])
        self.assertTrue(any("check_modified:test_contract.py" in d for d in by_label[by_worker["w2"]]["disqualifiers"]))
        self.assertTrue(by_label[by_worker["w3"]]["eligible"])
        self.assertTrue(by_label[by_worker["w4"]]["eligible"])
        self.assertIn("unified_diff", by_label[by_worker["w4"]]["leads_vs_baseline"])

        # Reveal winning label and land exact bytes into base_repo via restore (even after w4 deleted!).
        shutil.rmtree(w4)
        winner_ref = blind_map[by_worker["w4"]]["stage_ref"]
        self.assertEqual(winner_ref, "candidate:w4")
        restored = self.deliver_json(
            "restore", "--task", str(self.task), "--repo", str(base_repo),
            "--id", "reserve", "--stage", winner_ref,
        )
        self.assertEqual(restored["restored"], ["inventory.py"])
        self.assertEqual((base_repo / "inventory.py").read_text(), REFINED_C_TOUCHED_SKU)
        self.assertEqual(dirty.read_text(), "keep my uncommitted notes\n")

    def test_no_diff_flag_and_untruncated_blind_diff_files(self):
        base_repo = self.root / "big base"
        base_repo.mkdir()
        (base_repo / "mod.py").write_text("VAL = 0\n")
        (base_repo / "test_mod.py").write_text(
            "import unittest, mod\n"
            "class T(unittest.TestCase):\n"
            "    def test_v(self): self.assertEqual(mod.VAL, 1)\n"
        )
        self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(base_repo),
            "--id", "big", "--stage", "baseline",
            "--source", "mod.py", "--check", "test_mod.py",
            "--", sys.executable, "-m", "unittest", "test_mod",
        )

        # Build a >20 KB diff to exceed inline MAX_DIFF_BYTES (16 KB).
        big_padding = "".join(f"LINE_{i:04d} = {i}  # padding text for large diff\n" for i in range(500))
        w1 = self.root / "secret_worker_alpha"
        shutil.copytree(base_repo, w1)
        (w1 / "mod.py").write_text("VAL = 1\n" + big_padding)
        self.deliver_json(
            "run", "--task", str(self.task), "--repo", str(w1),
            "--id", "big", "--stage", "candidate", "--name", "secret_worker_alpha",
        )

        # compare --no-diff omits inline unified_diff while keeping structural counts and diff_bytes.
        cmp_nodiff = self.deliver_json(
            "compare", "--task", str(self.task), "--id", "big",
            "--from", "baseline", "--to", "candidate:secret_worker_alpha", "--no-diff",
        )
        self.assertNotIn("unified_diff", cmp_nodiff["leads"])
        self.assertGreater(cmp_nodiff["leads"]["diff_bytes"], 16384)
        self.assertEqual(cmp_nodiff["leads"]["lines_added"], 501)

        # rank --blind --no-diff writes full untruncated C1.diff without leaking worker name/path.
        ranked = self.deliver_json(
            "rank", "--task", str(self.task), "--id", "big",
            "--baseline", "baseline", "--stage", "candidate", "--blind", "--no-diff",
        )
        self.assertIn("blind_diffs_dir", ranked)
        cand = ranked["candidates"][0]
        leads = cand["leads_vs_baseline"]
        self.assertNotIn("unified_diff", leads)
        self.assertGreater(leads["diff_bytes"], 16384)
        diff_file = Path(leads["diff_path"])
        self.assertTrue(diff_file.is_file())
        diff_text = diff_file.read_text(encoding="utf-8")
        self.assertIn("LINE_0499", diff_text)
        self.assertEqual(len(diff_text.encode("utf-8")), leads["diff_bytes"])
        self.assertNotIn("secret_worker_alpha", diff_text)
        self.assertNotIn(str(w1), diff_text)


if __name__ == "__main__":
    unittest.main()
