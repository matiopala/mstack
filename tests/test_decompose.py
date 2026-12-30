from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parent.parent
DECOMPOSE = ROOT / "skills" / "decompose" / "scripts" / "decompose.py"


def run_decompose(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(DECOMPOSE), *args],
        capture_output=True,
        text=True,
    )


def sample_spec() -> dict:
    return {
        "goal": "Support percentage coupon codes at checkout",
        "context": ["docs/checkout-coupons.md", "docs/adr/0012-atomic-discounts.md"],
        "requirements": [
            {
                "id": "R1",
                "summary": "Existing non-coupon totals stay identical",
                "kind": "preserve",
                "scenarios": ["S1"],
            },
            {
                "id": "R2",
                "summary": "Valid percentage coupon applies discount and persists atomically",
                "kind": "change",
                "scenarios": ["S2", "S3"],
            },
            {
                "id": "R3",
                "summary": "Rolling deploys stay compatible before coupon activation",
                "kind": "change",
                "scenarios": ["S4"],
            },
        ],
        "tasks": [
            {
                "slug": "pin-checkout-totals",
                "title": "Pin current checkout totals with characterization tests",
                "lens": "Safety Net",
                "purpose": "Lock down current checkout subtotal, tax, and rounding outputs before refactoring.",
                "preserved": "Zero production code changes.",
                "proof": "Characterization suite passes against untouched checkout code and catches mutated rounding.",
                "stop_here": "Main gains regression tests with zero behavior change.",
                "verifies": ["R1"],
                "scenarios": ["S1"],
                "touchpoints": {"existing": [], "new": ["tests/test_checkout_char.py"]},
            },
            {
                "slug": "extract-price-calculator",
                "title": "Extract pricing calculator out of checkout handler",
                "lens": "Tidy",
                "purpose": "Move line-item total calculation into pricing.py without altering outputs.",
                "preserved": "Exact checkout totals, rounding rules, and error messages.",
                "proof": "Characterization and existing checkout tests pass untouched.",
                "stop_here": "Pricing logic has one clear owner while main remains identical.",
                "depends_on": [
                    {"task": "pin-checkout-totals", "needs": "regression safety net before moving math"}
                ],
                "verifies": ["R1"],
                "scenarios": ["S1"],
                "touchpoints": {"existing": ["src/checkout.py"], "new": ["src/pricing.py"]},
                "reading_order": "Start in src/pricing.py, then confirm src/checkout.py delegates cleanly.",
            },
            {
                "slug": "add-nullable-coupon-column",
                "title": "Add nullable coupon code column for rolling deploys",
                "lens": "Migration",
                "secondary_constraints": ["zero-downtime expand-only"],
                "purpose": "Expand orders table with a nullable coupon_code column safe for old and new app replicas.",
                "preserved": "Existing queries, inserts without coupon_code, and zero table locks.",
                "proof": "Migration applies idempotently and old-schema inserts continue to succeed.",
                "stop_here": "Schema is forward-compatible even if coupon logic never ships.",
                "implements": ["R3"],
                "verifies": ["R3"],
                "scenarios": ["S4"],
                "touchpoints": {"existing": ["db/schema.sql"], "new": ["db/migrations/004_coupon.sql"]},
            },
            {
                "slug": "apply-percentage-coupons",
                "title": "Apply percentage coupon discounts atomically at checkout",
                "lens": "Behavior",
                "secondary_constraints": ["atomic persistence"],
                "purpose": "Validate coupon codes and commit code plus discounted total in one transaction through pricing.py.",
                "preserved": "Orders without a coupon produce identical totals and receipts.",
                "proof": (
                    "Coupon discount tests fail before and pass after; injecting a persistence error mid-commit "
                    "leaves zero partial redemption on fresh read; characterization tests stay green."
                ),
                "stop_here": "End-to-end coupon redemption works atomically and is fully verified.",
                "depends_on": [
                    {"task": "extract-price-calculator", "needs": "single pricing owner for discount math"},
                    {"task": "add-nullable-coupon-column", "needs": "persisted coupon_code column"},
                ],
                "implements": ["R2"],
                "verifies": ["R1", "R2", "R3"],
                "scenarios": ["S1", "S2", "S3", "S4"],
                "touchpoints": {
                    "existing": ["src/pricing.py", "src/checkout.py"],
                    "new": ["tests/test_coupons.py"],
                },
                "reading_order": "Read src/pricing.py first, then src/checkout.py, then tests/test_coupons.py.",
                "verifies_assembled": True,
            },
        ],
    }


class DecomposeBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="mstack decompose ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "repo"
        (self.repo / "src").mkdir(parents=True)
        (self.repo / "db").mkdir(parents=True)
        (self.repo / "src" / "checkout.py").write_text("# checkout\n")
        (self.repo / "db" / "schema.sql").write_text("-- schema\n")
        (self.repo / "README.md").write_text("# repo\n")

    def write_spec(self, data: dict, name: str = "spec.json") -> Path:
        p = self.root / name
        p.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return p


class AssemblyAndReachabilityTests(DecomposeBase):
    def test_rejects_two_independent_branches_both_claiming_assembled_verification(self):
        # Astra P0 #1: marking both parallel branches verifies_assembled=true must NOT exempt each other!
        spec = sample_spec()
        spec["tasks"][2]["depends_on"] = ["extract-price-calculator"]
        spec["tasks"][2]["verifies_assembled"] = True
        spec["tasks"][3]["depends_on"] = ["extract-price-calculator"]  # dropped dep on migration!
        spec["tasks"][3]["verifies_assembled"] = True
        p = self.write_spec(spec)

        proc = run_decompose("validate", "--spec", str(p), "--repo", str(self.repo))
        self.assertEqual(proc.returncode, 1)
        codes = {e["code"] for e in json.loads(proc.stdout)["errors"]}
        self.assertIn("no_complete_assembled_verifier", codes)

    def test_rejects_verification_or_scenarios_preceding_implementation(self):
        # Astra P0 #2: R2 verified on Wave 1 Safety Net before Wave 2 Behavior implements R2.
        spec = {
            "goal": "Coupon discounts",
            "requirements": [
                {"id": "R1", "summary": "Non-coupon totals unchanged", "kind": "preserve", "scenarios": ["S1"]},
                {"id": "R2", "summary": "Atomic coupon persistence", "kind": "change", "scenarios": ["S2"]},
            ],
            "tasks": [
                {
                    "slug": "pin-totals",
                    "title": "Pin checkout totals",
                    "lens": "Safety Net",
                    "purpose": "Pin baseline totals.",
                    "preserved": "Zero prod changes.",
                    "proof": "Characterization tests pass.",
                    "stop_here": "Main has tests.",
                    "verifies": ["R1", "R2"],
                    "scenarios": ["S1", "S2"],
                    "touchpoints": {"existing": [], "new": ["tests/test_char.py"]},
                },
                {
                    "slug": "apply-coupons",
                    "title": "Apply coupon discounts atomically",
                    "lens": "Behavior",
                    "purpose": "Implement atomic discounts.",
                    "preserved": "Non-coupon totals.",
                    "proof": "Coupon tests pass.",
                    "stop_here": "Coupons work.",
                    "depends_on": ["pin-totals"],
                    "implements": ["R2"],
                    "verifies": ["R1"],
                    "scenarios": ["S1"],
                    "touchpoints": {"existing": ["src/checkout.py"]},
                    "verifies_assembled": True,
                },
            ],
        }
        p = self.write_spec(spec, "backward-verify.json")
        proc = run_decompose("validate", "--spec", str(p))
        self.assertEqual(proc.returncode, 1)
        codes = {e["code"] for e in json.loads(proc.stdout)["errors"]}
        self.assertIn("verification_precedes_implementation", codes)
        self.assertIn("scenario_not_verified_against_requirement", codes)

        # Second variant: R2 verified on Behavior task, but S2 placed on earlier Safety Net!
        spec["tasks"][0]["verifies"] = ["R1"]
        spec["tasks"][1]["verifies"] = ["R1", "R2"]
        p2 = self.write_spec(spec, "misplaced-scenario.json")
        proc2 = run_decompose("validate", "--spec", str(p2))
        self.assertEqual(proc2.returncode, 1)
        self.assertIn(
            "scenario_not_verified_against_requirement",
            {e["code"] for e in json.loads(proc2.stdout)["errors"]},
        )

    def test_recovery_after_completed_final_verifier_succeeds_without_mutating_done_task(self):
        # Astra P0 #3: completed final verifier stays immutable while a follow-up Behavior fix supersedes it!
        baseline = sample_spec()
        for t in baseline["tasks"]:
            t["status"] = "done"
            t["evidence"] = ["all tests pass"]
        old_p = self.write_spec(baseline, "base-done.json")

        revised = copy.deepcopy(baseline)
        revised["tasks"].append(
            {
                "slug": "fix-fractional-discount-rounding",
                "title": "Fix fractional discount rounding in pricing calculator",
                "lens": "Behavior",
                "purpose": "Round fractional percentage discounts half-up consistently.",
                "preserved": "Integer discount results and non-coupon totals.",
                "proof": "Fractional rounding tests fail before and pass after; full assembled suite passes.",
                "stop_here": "Rounding bug is fixed and assembled checkout behavior is re-verified.",
                "depends_on": ["apply-percentage-coupons"],
                "implements": ["R2"],
                "verifies": ["R1", "R2", "R3"],
                "scenarios": ["S1", "S2", "S3", "S4"],
                "touchpoints": {"existing": ["src/pricing.py", "tests/test_coupons.py"]},
                "verifies_assembled": True,
                "status": "pending",
            }
        )
        new_p = self.write_spec(revised, "revised-recovery.json")
        proc = run_decompose("diff", "--old", str(old_p), "--new", str(new_p))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

        # And forgetting verifies_assembled=true on the follow-up task MUST fail even if relabeled Ops!
        ops_bypass = copy.deepcopy(revised)
        ops_bypass["tasks"][-1]["lens"] = "Ops"
        ops_bypass["tasks"][-1]["verifies_assembled"] = False
        ops_p = self.write_spec(ops_bypass, "ops-bypass.json")
        proc_ops = run_decompose("validate", "--spec", str(ops_p))
        self.assertEqual(proc_ops.returncode, 1)
        self.assertIn("no_complete_assembled_verifier", {e["code"] for e in json.loads(proc_ops.stdout)["errors"]})

    def test_no_lens_privilege_final_safety_net_can_verify_assembled_behavior(self):
        # Astra P1 #4: a dedicated final Safety Net / integration-test task is allowed to own verifies_assembled.
        spec = sample_spec()
        spec["tasks"][3]["verifies_assembled"] = False
        spec["tasks"].append(
            {
                "slug": "verify-end-to-end-checkout",
                "title": "Verify assembled checkout flow with end-to-end integration tests",
                "lens": "Safety Net",
                "purpose": "Exercise full migration + pricing + checkout flow end-to-end.",
                "preserved": "Zero production edits.",
                "proof": "End-to-end integration suite passes across real DB and checkout entry point.",
                "stop_here": "Full assembled flow is verified.",
                "depends_on": ["apply-percentage-coupons"],
                "verifies": ["R1", "R2", "R3"],
                "scenarios": ["S1", "S2", "S3", "S4"],
                "touchpoints": {"existing": [], "new": ["tests/test_e2e_checkout.py"]},
                "verifies_assembled": True,
            }
        )
        p = self.write_spec(spec)
        proc = run_decompose("validate", "--spec", str(p), "--repo", str(self.repo))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


class RecoveryAndDiffTests(DecomposeBase):
    def test_in_progress_evidence_cannot_be_dropped_or_removed(self):
        # Astra P1 #5: evidence on in_progress tasks must be append-only and never silently dropped!
        old_s = sample_spec()
        old_s["tasks"][0]["status"] = "in_progress"
        old_s["tasks"][0]["evidence"] = ["characterization run #1 passed"]
        old_p = self.write_spec(old_s, "old-ip.json")

        # Removing evidence while transitioning to done must fail.
        dropped_ev = copy.deepcopy(old_s)
        dropped_ev["tasks"][0]["status"] = "done"
        dropped_ev["tasks"][0]["evidence"] = []
        p1 = self.write_spec(dropped_ev, "dropped-ev.json")
        r1 = run_decompose("diff", "--old", str(old_p), "--new", str(p1))
        self.assertEqual(r1.returncode, 1)
        self.assertIn("recorded_evidence_mutated", {e["code"] for e in json.loads(r1.stdout)["errors"]})

        # Deleting an in_progress task carrying evidence must fail.
        deleted_task = copy.deepcopy(old_s)
        deleted_task["tasks"] = deleted_task["tasks"][1:]
        deleted_task["tasks"][0]["depends_on"] = []
        p2 = self.write_spec(deleted_task, "deleted-ip.json")
        r2 = run_decompose("diff", "--old", str(old_p), "--new", str(p2))
        self.assertEqual(r2.returncode, 1)
        self.assertIn("task_with_evidence_removed", {e["code"] for e in json.loads(r2.stdout)["errors"]})

    def test_reconcile_obligations_blocks_stale_and_unreachable_verification_for_mutated_requirement(self):
        # Astra v3 P0:
        # 1) Mutating a requirement already referenced by a completed task -> cannot_mutate_completed_requirement.
        old_done = sample_spec()
        for t in old_done["tasks"]:
            t["status"] = "done"
        p_old_done = self.write_spec(old_done, "old-all-done.json")
        mut_done = copy.deepcopy(old_done)
        mut_done["requirements"][1]["summary"] = "Prevent duplicate coupon redemption per customer"
        p_mut_done = self.write_spec(mut_done, "mut-done.json")
        r_done = run_decompose("diff", "--old", str(p_old_done), "--new", str(p_mut_done), "--reconcile-obligations")
        self.assertEqual(r_done.returncode, 1)
        self.assertIn("cannot_mutate_completed_requirement", {e["code"] for e in json.loads(r_done.stdout)["errors"]})

        # 2) Mutating R2 while transitioning its verifier from in_progress -> done with unchanged evidence MUST fail!
        old_ip = sample_spec()
        for t in old_ip["tasks"][:3]:
            t["status"] = "done"
        old_ip["tasks"][3]["status"] = "in_progress"
        old_ip["tasks"][3]["evidence"] = ["atomic checkout regression green"]
        p_old_ip = self.write_spec(old_ip, "old-ip-rec.json")

        mut_ip_to_done = copy.deepcopy(old_ip)
        mut_ip_to_done["requirements"][1]["summary"] = "Prevent duplicate coupon redemption per customer"
        mut_ip_to_done["tasks"][3]["status"] = "done"
        p_mut_ip = self.write_spec(mut_ip_to_done, "mut-ip-done.json")
        r_ip = run_decompose("diff", "--old", str(p_old_ip), "--new", str(p_mut_ip), "--reconcile-obligations")
        self.assertEqual(r_ip.returncode, 1)
        codes_ip = {e["code"] for e in json.loads(r_ip.stdout)["errors"]}
        self.assertIn("reconciled_requirement_lacks_fresh_verification", codes_ip)
        self.assertIn("reconciled_scenario_lacks_fresh_verification", codes_ip)

        # 3) Fresh pending verifier that omits R2 scenarios S2/S3 MUST fail reconciled_scenario_lacks_fresh_verification!
        mut_missing_scen = copy.deepcopy(mut_ip_to_done)
        mut_missing_scen["tasks"].append(
            {
                "slug": "verify-duplicate-redemption",
                "title": "Verify duplicate coupon redemption rejection",
                "lens": "Safety Net",
                "purpose": "Verify duplicate redemption protection.",
                "preserved": "Zero prod edits.",
                "proof": "Duplicate redemption test fails before and passes after.",
                "stop_here": "Safe.",
                "depends_on": ["apply-percentage-coupons"],
                "verifies": ["R2"],
                "scenarios": [],
                "touchpoints": {"existing": [], "new": ["tests/test_dup_coupon.py"]},
                "verifies_assembled": True,
                "status": "pending",
            }
        )
        p_ms = self.write_spec(mut_missing_scen, "mut-missing-scen.json")
        r_ms = run_decompose("diff", "--old", str(p_old_ip), "--new", str(p_ms), "--reconcile-obligations")
        self.assertEqual(r_ms.returncode, 1)
        self.assertIn("reconciled_scenario_lacks_fresh_verification", {e["code"] for e in json.loads(r_ms.stdout)["errors"]})

    def test_diff_order_independence_needs_detail_and_undeclared_touchpoint_delta(self):
        # Astra #9: reversing task order must not report moved_obligations; deleting touchpoints shows up in summary_delta!
        s1 = sample_spec()
        s2 = copy.deepcopy(s1)
        s2["tasks"] = list(reversed(s2["tasks"]))
        p1 = self.write_spec(s1, "order1.json")
        p2 = self.write_spec(s2, "order2.json")
        d_order = json.loads(run_decompose("diff", "--old", str(p1), "--new", str(p2)).stdout)
        self.assertTrue(d_order["ok"])
        self.assertEqual(d_order["moved_obligations"], [])
        self.assertEqual(d_order["moved_scenarios"], [])

        # Deleting all touchpoints shows undeclared_touchpoints_count rising [0, 4] in summary_delta.
        s3 = copy.deepcopy(s1)
        for t in s3["tasks"]:
            t.pop("touchpoints", None)
        p3 = self.write_spec(s3, "no-tp.json")
        d_tp = json.loads(run_decompose("diff", "--old", str(p1), "--new", str(p3)).stdout)
        self.assertEqual(d_tp["summary_delta"]["undeclared_touchpoints_count"], [0, 4])

        # Changing only depends_on.needs reports edges_changed=False and preserves full old/new dicts.
        s4 = copy.deepcopy(s1)
        s4["tasks"][1]["depends_on"][0]["needs"] = "updated rationale"
        p4 = self.write_spec(s4, "needs-change.json")
        d_needs = json.loads(run_decompose("diff", "--old", str(p1), "--new", str(p4)).stdout)
        self.assertEqual(len(d_needs["dependency_changes"]), 1)
        self.assertFalse(d_needs["dependency_changes"][0]["edges_changed"])
        self.assertNotEqual(d_needs["dependency_changes"][0]["old"], d_needs["dependency_changes"][0]["new"])


class ReadinessFilesystemAndRenderingTests(DecomposeBase):
    def test_detects_symlink_and_case_insensitive_aliases_and_reports_blocked_tasks(self):
        # Astra P1 #6: symlink alias + macOS case-insensitive README.md vs readme.md + blocked tasks + wave precedence!
        link = self.repo / "src" / "checkout_alias.py"
        link.symlink_to(self.repo / "src" / "checkout.py")

        spec = sample_spec()
        spec["tasks"][0]["touchpoints"]["existing"] = ["src/checkout.py"]
        spec["tasks"][2]["touchpoints"]["existing"] = ["src/checkout_alias.py"]
        p_sym = self.write_spec(spec, "symlink.json")

        val_res = json.loads(run_decompose("validate", "--spec", str(p_sym), "--repo", str(self.repo)).stdout)
        self.assertGreaterEqual(val_res["summary"]["declared_write_conflict_count"], 1)
        self.assertIs(val_res["waves"][0]["no_declared_write_conflict"], False)

        rdy_res = json.loads(run_decompose("ready", "--spec", str(p_sym), "--repo", str(self.repo)).stdout)
        self.assertEqual(len(rdy_res["ready_write_conflicts"]), 1)
        for row in rdy_res["ready"]:
            self.assertIs(row["no_declared_write_conflict"], False)

        # Case-insensitive filesystem alias check (when hosted on case-insensitive FS such as macOS APFS).
        if (self.repo / "readme.md").exists() and os.path.samefile(self.repo / "README.md", self.repo / "readme.md"):
            case_spec = sample_spec()
            case_spec["tasks"][0]["touchpoints"]["existing"] = ["README.md"]
            case_spec["tasks"][2]["touchpoints"]["existing"] = ["readme.md"]
            p_case = self.write_spec(case_spec, "case-alias.json")
            case_rdy = json.loads(run_decompose("ready", "--spec", str(p_case), "--repo", str(self.repo)).stdout)
            self.assertEqual(len(case_rdy["ready_write_conflicts"]), 1)

        # Explicitly blocked tasks must be reported (not silently dropped).
        blk = sample_spec()
        for t in blk["tasks"]:
            t["status"] = "blocked"
            t["notes"] = "waiting on legal signoff"
        p_blk = self.write_spec(blk, "blocked.json")
        rdy_blk = json.loads(run_decompose("ready", "--spec", str(p_blk)).stdout)
        self.assertEqual(len(rdy_blk["explicitly_blocked"]), 4)

    def test_render_files_reserves_readme_updates_unmodified_generated_and_protects_manual_edits(self):
        # Astra P1 #7: slug 'readme' rejected; unmodified generated files update cleanly without --force;
        # manually edited files block overwrite without --force!
        bad_slug = sample_spec()
        bad_slug["tasks"][0]["slug"] = "readme"
        bad_slug["tasks"][1]["depends_on"] = ["readme"]
        p_bad = self.write_spec(bad_slug, "readme-slug.json")
        self.assertIn("reserved_slug", {e["code"] for e in json.loads(run_decompose("validate", "--spec", str(p_bad)).stdout)["errors"]})

        s1 = sample_spec()
        p1 = self.write_spec(s1, "ren-v1.json")
        out_dir = self.root / "rendered"
        self.assertEqual(run_decompose("render", "--spec", str(p1), "--format", "files", "--out", str(out_dir)).returncode, 0)

        # Legitimate plan revision updates unmodified generated files cleanly WITHOUT --force!
        s2 = copy.deepcopy(s1)
        s2["tasks"][0]["notes"] = "Updated note in spec"
        p2 = self.write_spec(s2, "ren-v2.json")
        r_update = run_decompose("render", "--spec", str(p2), "--format", "files", "--out", str(out_dir))
        self.assertEqual(r_update.returncode, 0, r_update.stderr + r_update.stdout)
        card = out_dir / "pin-checkout-totals.md"
        self.assertIn("Updated note in spec", card.read_text(encoding="utf-8"))

        # Manual progress edit blocks overwrite without --force, leaving file untouched.
        card.write_text(card.read_text(encoding="utf-8") + "\n## Progress\nManual evidence.\n", encoding="utf-8")
        r_block = run_decompose("render", "--spec", str(p1), "--format", "files", "--out", str(out_dir))
        self.assertEqual(r_block.returncode, 1)
        self.assertIn("Manual evidence.", card.read_text(encoding="utf-8"))

        # Astra v3 P1: rendering progressed/evidenced record, then regenerating from stale pending spec MUST fail!
        prog_dir = self.root / "rendered-prog"
        s_prog = sample_spec()
        s_prog["tasks"][0]["status"] = "done"
        s_prog["tasks"][0]["evidence"] = ["pytest characterization green"]
        p_prog = self.write_spec(s_prog, "prog.json")
        self.assertEqual(run_decompose("render", "--spec", str(p_prog), "--format", "files", "--out", str(prog_dir)).returncode, 0)
        stale_regen = run_decompose("render", "--spec", str(p1), "--format", "files", "--out", str(prog_dir))
        self.assertEqual(stale_regen.returncode, 1)
        self.assertIn("pytest characterization green", (prog_dir / "pin-checkout-totals.md").read_text(encoding="utf-8"))

        # Same guard on single-file --format md output!
        prog_md = self.root / "prog-tasks.md"
        self.assertEqual(run_decompose("render", "--spec", str(p_prog), "--format", "md", "--out", str(prog_md)).returncode, 0)
        stale_md = run_decompose("render", "--spec", str(p1), "--format", "md", "--out", str(prog_md))
        self.assertEqual(stale_md.returncode, 1)
        self.assertIn("pytest characterization green", prog_md.read_text(encoding="utf-8"))

    def test_ready_done_override_matches_persisted_done_repo_validation(self):
        # Astra v3 P1: ready --repo --done <creator> MUST reject missing created file identically to persisted status=done!
        s = sample_spec()
        p = self.write_spec(s, "ready-override.json")
        proc = run_decompose("ready", "--spec", str(p), "--repo", str(self.repo), "--done", "pin-checkout-totals")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("missing_completed_new_touchpoint", {e["code"] for e in json.loads(proc.stdout)["errors"]})


class StrictSchemaAndTouchpointEdgeTests(DecomposeBase):
    def test_rejects_explicit_nulls_nul_bytes_duplicate_new_and_undeclared_scenarios(self):
        # Astra P1 #8: explicit JSON null must fail; \u0000 must not crash; duplicate new rejected;
        # undeclared task scenarios rejected even when requirements declare zero scenarios!
        spec = sample_spec()
        spec["context"] = None
        spec["tasks"][0]["secondary_constraints"] = None
        spec["tasks"][0]["evidence"] = None
        spec["tasks"][0]["depends_on"] = None
        spec["tasks"][0]["implements"] = None
        spec["tasks"][0]["scenarios"] = None
        p_null = self.write_spec(spec, "nulls.json")
        proc_null = run_decompose("validate", "--spec", str(p_null))
        self.assertEqual(proc_null.returncode, 1)
        self.assertGreaterEqual(len(json.loads(proc_null.stdout)["errors"]), 6)

        # Embedded NUL byte must return clean validation error, not ValueError traceback.
        nul_spec = sample_spec()
        nul_spec["tasks"][0]["touchpoints"]["existing"] = ["src/check\u0000out.py"]
        p_nul = self.write_spec(nul_spec, "nul.json")
        proc_nul = run_decompose("validate", "--spec", str(p_nul), "--repo", str(self.repo))
        self.assertEqual(proc_nul.returncode, 1)
        self.assertNotIn("Traceback", proc_nul.stderr)
        self.assertIn("invalid_repo_path", {e["code"] for e in json.loads(proc_nul.stdout)["errors"]})

        # Duplicate touchpoints.new across sequential tasks rejected.
        dup_new = sample_spec()
        dup_new["tasks"][3]["touchpoints"]["new"].append("src/pricing.py")
        p_dup = self.write_spec(dup_new, "dup-new.json")
        proc_dup = run_decompose("validate", "--spec", str(p_dup))
        self.assertEqual(proc_dup.returncode, 1)
        self.assertIn("duplicate_new_touchpoint", {e["code"] for e in json.loads(proc_dup.stdout)["errors"]})

        # Undeclared task scenario rejected even when requirements declare no scenarios.
        no_scen = sample_spec()
        for r in no_scen["requirements"]:
            r.pop("scenarios", None)
        no_scen["tasks"][0]["scenarios"] = ["S99"]
        for t in no_scen["tasks"][1:]:
            t.pop("scenarios", None)
        p_ns = self.write_spec(no_scen, "undeclared-scen.json")
        proc_ns = run_decompose("validate", "--spec", str(p_ns))
        self.assertEqual(proc_ns.returncode, 1)
        self.assertIn("unknown_scenario", {e["code"] for e in json.loads(proc_ns.stdout)["errors"]})

    def test_completed_task_deleted_touchpoint_passes_repo_validation(self):
        # Astra P1 #5: completed task that legitimately deleted an existing file remains valid against --repo.
        spec = sample_spec()
        spec["tasks"][0]["status"] = "done"
        spec["tasks"][0]["touchpoints"] = {"existing": [], "new": [], "deleted": ["src/old_helper.py"]}
        p = self.write_spec(spec, "deleted-done.json")
        proc = run_decompose("validate", "--spec", str(p), "--repo", str(self.repo))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_ordered_touchpoint_lifecycle_and_duplicate_dependencies_and_unassigned_warning(self):
        # Astra v3 P1: Create -> Delete -> Edit, Delete -> Edit, Create -> Delete -> Delete,
        # and Completed Create -> Delete -> Create missing vs present on disk!
        base = {
            "goal": "Lifecycle checks",
            "requirements": [{"id": "R1", "summary": "Lifecycle verified", "kind": "change"}],
            "tasks": [
                {
                    "slug": "create-file",
                    "title": "Create temporary adapter file",
                    "lens": "Behavior",
                    "purpose": "Create adapter.",
                    "preserved": "Existing files.",
                    "proof": "Adapter works.",
                    "stop_here": "Safe.",
                    "implements": ["R1"],
                    "touchpoints": {"existing": [], "new": ["src/temp.py"], "deleted": []},
                },
                {
                    "slug": "delete-file",
                    "title": "Delete temporary adapter file",
                    "lens": "Cleanup",
                    "purpose": "Delete adapter.",
                    "preserved": "Existing files.",
                    "proof": "Removed cleanly.",
                    "stop_here": "Safe.",
                    "depends_on": ["create-file"],
                    "touchpoints": {"existing": [], "new": [], "deleted": ["src/temp.py"]},
                },
                {
                    "slug": "edit-after-delete",
                    "title": "Edit deleted adapter file",
                    "lens": "Behavior",
                    "purpose": "Invalid edit after delete.",
                    "preserved": "Nothing.",
                    "proof": "Fails.",
                    "stop_here": "Safe.",
                    "depends_on": ["delete-file"],
                    "verifies": ["R1"],
                    "touchpoints": {"existing": ["src/temp.py"], "new": [], "deleted": []},
                    "verifies_assembled": True,
                },
            ],
        }
        p_cde = self.write_spec(base, "cde.json")
        r_cde = run_decompose("validate", "--spec", str(p_cde), "--repo", str(self.repo))
        self.assertEqual(r_cde.returncode, 1)
        res_cde = json.loads(r_cde.stdout)
        self.assertIn("edit_of_deleted_touchpoint", {e["code"] for e in res_cde["errors"]})
        # delete-file declared no obligations -> emits unassigned_task warning!
        self.assertIn("unassigned_task", {w["code"] for w in res_cde["warnings"]})

        # Completed Create -> Delete -> Create with file ABSENT fails; with file PRESENT succeeds cleanly (no false warning)!
        cdc = copy.deepcopy(base)
        cdc["tasks"][0]["status"] = "done"
        cdc["tasks"][1]["status"] = "done"
        cdc["tasks"][2]["slug"] = "recreate-file"
        cdc["tasks"][2]["title"] = "Recreate adapter file"
        cdc["tasks"][2]["status"] = "done"
        cdc["tasks"][2]["touchpoints"] = {"existing": [], "new": ["src/temp.py"], "deleted": []}
        p_cdc = self.write_spec(cdc, "cdc.json")
        r_cdc_missing = run_decompose("validate", "--spec", str(p_cdc), "--repo", str(self.repo))
        self.assertEqual(r_cdc_missing.returncode, 1)
        self.assertIn("missing_completed_new_touchpoint", {e["code"] for e in json.loads(r_cdc_missing.stdout)["errors"]})

        (self.repo / "src" / "temp.py").write_text("# recreated\n")
        r_cdc_ok = run_decompose("validate", "--spec", str(p_cdc), "--repo", str(self.repo))
        self.assertEqual(r_cdc_ok.returncode, 0, r_cdc_ok.stdout + r_cdc_ok.stderr)
        self.assertNotIn("deleted_touchpoint_still_exists", {w["code"] for w in json.loads(r_cdc_ok.stdout)["warnings"]})

        # Duplicate dependency targeting same task slug is rejected.
        dup_dep = sample_spec()
        dup_dep["tasks"][1]["depends_on"] = [
            {"task": "pin-checkout-totals", "needs": "reason A"},
            {"task": "pin-checkout-totals", "needs": "reason B"},
        ]
        p_dd = self.write_spec(dup_dep, "dup-dep.json")
        r_dd = run_decompose("validate", "--spec", str(p_dd))
        self.assertEqual(r_dd.returncode, 1)
        self.assertIn("duplicate_dependency", {e["code"] for e in json.loads(r_dd.stdout)["errors"]})


class CoreInvariantsTests(DecomposeBase):
    def test_rejects_artificial_titles_banned_lenses_non_bool_and_empty_diff_baseline(self):
        for bad_title in ("T01", "T01 Pin totals", "Task 2 Extract", "[T03] Add column"):
            s = sample_spec()
            s["tasks"][0]["title"] = bad_title
            p = self.write_spec(s, f"t-{abs(hash(bad_title))}.json")
            proc = run_decompose("validate", "--spec", str(p))
            self.assertEqual(proc.returncode, 1)
            self.assertIn("artificial_id_title", {e["code"] for e in json.loads(proc.stdout)["errors"]})

        s_bad = sample_spec()
        s_bad["tasks"][0]["lens"] = "Other"
        s_bad["tasks"][1]["lens"] = "Security"  # custom lens missing lens_question
        s_bad["tasks"][2]["verifies_assembled"] = "false"
        p_bad = self.write_spec(s_bad, "lens-bool.json")
        codes = {e["code"] for e in json.loads(run_decompose("validate", "--spec", str(p_bad)).stdout)["errors"]}
        self.assertIn("vague_review_lens", codes)
        self.assertIn("custom_lens_missing_question", codes)
        self.assertIn("invalid_field_type", codes)

        empty_p = self.write_spec({"goal": "Empty", "requirements": [], "tasks": []}, "empty.json")
        good_p = self.write_spec(sample_spec(), "good.json")
        diff_empty = run_decompose("diff", "--old", str(empty_p), "--new", str(good_p))
        self.assertEqual(diff_empty.returncode, 1)
        self.assertNotIn("Traceback", diff_empty.stderr)

    def test_ready_excludes_provisional_enforces_closure_and_brief_preserves_context(self):
        s = sample_spec()
        s["tasks"][0]["status"] = "done"
        s["tasks"][1]["status"] = "provisional"
        p = self.write_spec(s, "prov.json")
        rdy = json.loads(run_decompose("ready", "--spec", str(p)).stdout)
        self.assertNotIn("extract-price-calculator", [t["slug"] for t in rdy["ready"]])
        self.assertEqual([t["slug"] for t in rdy["provisional"]], ["extract-price-calculator"])

        fresh_p = self.write_spec(sample_spec(), "fresh.json")
        bad_done = run_decompose("ready", "--spec", str(fresh_p), "--done", "extract-price-calculator")
        self.assertEqual(bad_done.returncode, 1)
        self.assertIn("incomplete_prerequisite_for_status", {e["code"] for e in json.loads(bad_done.stdout)["errors"]})

        brf = json.loads(run_decompose("brief", "--spec", str(fresh_p), "--task", "apply-percentage-coupons").stdout)
        self.assertEqual(brf["context"], ["docs/checkout-coupons.md", "docs/adr/0012-atomic-discounts.md"])


if __name__ == "__main__":
    unittest.main()
