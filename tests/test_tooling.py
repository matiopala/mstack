from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parent.parent


class InstallerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="skills tooling ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.agents = self.root / "agents"
        self.claude = self.root / "claude"
        self.antigravity = self.root / ".gemini/config/skills"
        self.environment = dict(os.environ, HOME=str(self.root))
        self.environment.pop("ANTIGRAVITY_SKILLS_DIR", None)

    def install(self, *arguments):
        return self.run_script("install", *arguments)

    def run_script(self, script, *arguments):
        environment = dict(
            self.environment,
            AGENTS_SKILLS_DIR=str(self.agents),
            CLAUDE_SKILLS_DIR=str(self.claude),
        )
        return subprocess.run(
            [str(ROOT / "scripts" / script), *arguments],
            cwd=ROOT,
            env=environment,
            capture_output=True,
            text=True,
        )

    def assert_links(self, directory, names):
        self.assertEqual({path.name for path in directory.iterdir()}, names)
        for name in names:
            link = directory / name
            self.assertTrue(link.is_symlink(), str(link))
            self.assertEqual(link.resolve(), ROOT / "skills" / name)

    def test_copied_dependency_blocks_all_writes(self):
        for skill, dependency in (
            ("deliver", "grill-me"), ("implement", "code-review"),
            ("deliver", "design-verification"), ("plan", "design-verification"),
            ("tech-spec", "design-verification"), ("decompose", "design-verification"),
            ("beautify", "correct"), ("beautify", "uncomment"), ("ship", "beautify"),
        ):
            with self.subTest(skill=skill):
                self.agents = self.root / skill / dependency / "agents"
                self.claude = self.root / skill / dependency / "claude"
                copied = self.agents / dependency
                copied.mkdir(parents=True)
                (copied / "SKILL.md").write_text("Existing user copy\n")

                result = self.install(skill)

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Refusing to replace existing path", result.stderr)
                self.assertEqual(list(self.agents.iterdir()), [copied])
                self.assertEqual((copied / "SKILL.md").read_text(), "Existing user copy\n")
                self.assertFalse(self.claude.exists())

    def test_conflict_in_second_harness_blocks_first_harness(self):
        self.claude.mkdir()
        existing = self.claude / "bro"
        existing.write_text("Keep this file\n")

        result = self.install("bro")

        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.agents.exists())
        self.assertEqual(existing.read_text(), "Keep this file\n")

    def test_antigravity_conflict_blocks_all_harnesses(self):
        self.antigravity.mkdir(parents=True)
        copied = self.antigravity / "plan"
        copied.mkdir()

        result = self.install("deep-plan")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(str(copied), result.stderr)
        self.assertEqual(list(self.antigravity.iterdir()), [copied])
        self.assertFalse(self.agents.exists())
        self.assertFalse(self.claude.exists())

    def test_unrelated_and_dangling_links_are_preserved(self):
        self.claude.mkdir()
        for name in ("bro", "grill-me"):
            destination = self.root / ("other-" + name)
            if name == "bro":
                destination.mkdir()
            (self.claude / name).symlink_to(destination)

        result = self.install("bro", "grill-me")

        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.agents.exists())
        self.assertEqual(result.stderr.count("Refusing to replace link"), 2)
        for name in ("bro", "grill-me"):
            self.assertEqual(
                (self.claude / name).readlink(), self.root / ("other-" + name)
            )

    def test_unknown_skill_blocks_preceding_valid_skill(self):
        result = self.install("bro", "missing-skill")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unknown or invalid skill: missing-skill", result.stderr)
        self.assertFalse(self.agents.exists())
        self.assertFalse(self.claude.exists())

    def test_blocked_destination_ancestor_prevents_all_writes(self):
        blocked = self.root / "blocked"
        blocked.write_text("Keep this file\n")
        self.claude = blocked / "nested" / "skills"

        result = self.install("bro")

        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.agents.exists())
        self.assertEqual(blocked.read_text(), "Keep this file\n")

    def test_install_all_is_repeatable(self):
        expected = {path.name for path in (ROOT / "skills").iterdir() if path.is_dir()}

        for _ in range(2):
            result = self.install()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assert_links(self.agents, expected)
            self.assert_links(self.claude, expected)
            self.assert_links(self.antigravity, expected)

    def test_antigravity_only_install_and_uninstall_at_custom_path(self):
        destination = self.root / "custom skills"
        self.environment["ANTIGRAVITY_SKILLS_DIR"] = str(destination)

        result = self.install("--harness", "antigravity", "deep-plan")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_links(destination, {"deep-plan", "plan", "adr", "design-verification"})
        self.assertFalse(self.agents.exists())
        self.assertFalse(self.claude.exists())
        self.assertFalse(self.antigravity.exists())

        copied = destination / "bro"
        copied.mkdir()
        unrelated = destination / "grill-me"
        unrelated.symlink_to(self.root / "other-checkout")
        result = self.run_script("uninstall")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(set(destination.iterdir()), {copied, unrelated})
        self.assertTrue(copied.is_dir())
        self.assertEqual(unrelated.readlink(), self.root / "other-checkout")

    def test_workflow_dependencies_are_installed_for_selected_harness(self):
        workflows = {
            "beautify": {"beautify", "correct", "uncomment"},
            "deep-plan": {"deep-plan", "plan", "adr", "design-verification"},
            "deliver": {"deliver", "grill-me", "research", "plan", "implement",
                        "design-review", "blast-radius", "code-review", "adr",
                        "design-verification"},
            "ship": {"ship", "grill-me", "research", "plan", "design-review",
                     "blast-radius", "code-review", "adr", "design-verification",
                     "correct", "beautify", "uncomment"},
            "implement": {"implement", "code-review", "adr"},
            "research": {"research", "adr"},
            "plan": {"plan", "adr", "design-verification"},
            "tech-spec": {"tech-spec", "adr", "design-verification"},
            "decompose": {"decompose", "adr", "design-verification"},
        }
        for skill, expected in workflows.items():
            for harness in ("codex", "pi", "claude"):
                with self.subTest(skill=skill, harness=harness):
                    self.agents = self.root / skill / harness / "agents"
                    self.claude = self.root / skill / harness / "claude"

                    result = self.install("--harness", harness, skill)

                    self.assertEqual(result.returncode, 0, result.stderr)
                    if harness == "claude":
                        installed, unused = self.claude, self.agents
                    else:
                        installed, unused = self.agents, self.claude
                    self.assert_links(installed, expected)
                    self.assertFalse(unused.exists())

    def test_independent_skills_install_without_companions(self):
        for skill in ("crux", "prototype", "session-review", "code-review", "design-review",
                      "blast-radius", "bro", "create-verification-skill",
                      "maintain-verification-skill", "design-verification", "method"):
            for harness in ("codex", "pi", "claude"):
                with self.subTest(skill=skill, harness=harness):
                    self.agents = self.root / skill / harness / "agents"
                    self.claude = self.root / skill / harness / "claude"

                    result = self.install("--harness", harness, skill)

                    self.assertEqual(result.returncode, 0, result.stderr)
                    if harness == "claude":
                        installed, unused = self.claude, self.agents
                    else:
                        installed, unused = self.agents, self.claude
                    self.assert_links(installed, {skill})
                    self.assertFalse(unused.exists())

    def test_project_plan_installs_adr_only_in_selected_harness(self):
        for harness in ("codex", "pi", "claude"):
            with self.subTest(harness=harness):
                self.agents = self.root / harness / "agents"
                self.claude = self.root / harness / "claude"

                result = self.install("--harness", harness, "project-plan")

                self.assertEqual(result.returncode, 0, result.stderr)
                if harness == "claude":
                    installed, unused = self.claude, self.agents
                else:
                    installed, unused = self.agents, self.claude
                self.assert_links(installed, {"project-plan", "adr"})
                self.assertFalse(unused.exists())

    def test_method_installation_preserves_both_explicit_invocation_policies(self):
        result = self.install("method")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_links(self.agents, {"method"})
        self.assert_links(self.claude, {"method"})
        frontmatter = (self.claude / "method/SKILL.md").read_text().split("---", 2)[1]
        claude_policy = yaml.safe_load(frontmatter)
        self.assertIs(claude_policy["disable-model-invocation"], True)
        self.assertNotEqual(claude_policy.get("context"), "fork")
        self.assertIsNot(claude_policy.get("user-invocable"), False)
        codex_policy = yaml.safe_load((self.agents / "method/agents/openai.yaml").read_text())
        self.assertIs(codex_policy["policy"]["allow_implicit_invocation"], False)
        self.assertEqual((self.agents / "method/scripts/method.py").resolve(),
                         (self.claude / "method/scripts/method.py").resolve())

    def test_ship_installation_preserves_explicit_invocation_and_shared_runner(self):
        result = self.install("ship")
        self.assertEqual(result.returncode, 0, result.stderr)
        expected = {"ship", "grill-me", "research", "plan", "design-review",
                    "blast-radius", "code-review", "adr", "design-verification",
                    "correct", "beautify", "uncomment"}
        self.assert_links(self.agents, expected)
        self.assert_links(self.claude, expected)
        self.assert_links(self.antigravity, expected)
        frontmatter = (self.claude / "ship/SKILL.md").read_text().split("---", 2)[1]
        claude_policy = yaml.safe_load(frontmatter)
        self.assertIs(claude_policy["disable-model-invocation"], True)
        codex_policy = yaml.safe_load((self.agents / "ship/agents/openai.yaml").read_text())
        self.assertIs(codex_policy["policy"]["allow_implicit_invocation"], False)
        self.assertEqual((self.agents / "ship/scripts/deliver.py").resolve(),
                         (self.claude / "ship/scripts/deliver.py").resolve())

    def test_decompose_installation_shares_helper_script_across_harnesses(self):
        result = self.install("decompose")
        self.assertEqual(result.returncode, 0, result.stderr)
        expected = {"decompose", "adr", "design-verification"}
        self.assert_links(self.agents, expected)
        self.assert_links(self.claude, expected)
        self.assert_links(self.antigravity, expected)
        self.assertEqual((self.agents / "decompose/scripts/decompose.py").resolve(),
                         (self.claude / "decompose/scripts/decompose.py").resolve())

    def test_standalone_interview_has_no_automatic_adr_dependency(self):
        result = self.install("--harness", "claude", "grill-me")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_links(self.claude, {"grill-me"})
        self.assertFalse(self.agents.exists())
        self.assertFalse(self.antigravity.exists())


class ValidatorTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="skills validator ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.script = self.root / "scripts" / "validate"
        self.script.parent.mkdir()
        shutil.copyfile(ROOT / "scripts/validate", self.script)
        self.skill = self.root / "skills" / "fixture"
        self.skill.mkdir(parents=True)

    def validate(self, metadata):
        (self.skill / "SKILL.md").write_text(
            "---\n" + metadata + "\n---\nSkill instructions.\n"
        )
        return subprocess.run(
            [sys.executable, str(self.script)],
            cwd=self.root,
            capture_output=True,
            text=True,
        )

    def test_rejects_malformed_yaml_and_empty_descriptions(self):
        cases = {
            "malformed YAML": "description: Review changes: check behavior",
            "empty block": "description: |",
            "whitespace": 'description: "   "',
            "missing": "",
        }
        for label, description in cases.items():
            with self.subTest(label=label):
                result = self.validate("name: fixture\n" + description)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("fixture:", result.stderr)
                self.assertNotIn("Traceback", result.stderr)

    def test_requires_string_fields(self):
        for field in ("name", "description"):
            for value in ("42", "true", "null", "[value]", "{key: value}"):
                with self.subTest(field=field, value=value):
                    metadata = {"name": "fixture", "description": "Review changes"}
                    metadata[field] = value
                    result = self.validate(
                        "\n".join(f"{key}: {value}" for key, value in metadata.items())
                    )
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(f"{field} must be a string", result.stderr)
                    self.assertNotIn("Traceback", result.stderr)

    def test_requires_a_mapping(self):
        for metadata in ("", "plain text", "- name: fixture\n- description: Review changes"):
            with self.subTest(metadata=metadata):
                result = self.validate(metadata)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("frontmatter must be a YAML mapping", result.stderr)

    def test_accepts_quoted_and_multiline_descriptions(self):
        for description in (
            '"Review changes: check behavior"',
            "|\n  Review changes.\n  Check behavior.",
            ">-\n  Review changes\n  and check behavior.",
        ):
            with self.subTest(description=description):
                result = self.validate(
                    "name: fixture # YAML comments are allowed\n"
                    f"description: {description}\n"
                    "metadata:\n  category: review"
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("OK: fixture", result.stdout)


if __name__ == "__main__":
    unittest.main()
