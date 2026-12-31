#!/usr/bin/env python3
"""Execute the real targeted workflow step without contacting GitHub."""

import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def workflow_step(name):
    text = (ROOT / ".github/workflows/renovate.yaml").read_text()
    step = text.split(f"      - name: {name}\n", 1)[1]
    run = step.split("        run: |\n", 1)[1].split("\n      - name:", 1)[0]
    return "\n".join(line.removeprefix("          ") for line in run.splitlines())


def matches(patterns, name):
    positive = [pattern for pattern in patterns if not pattern.startswith("!")]

    def match(pattern):
        if pattern.startswith("/") and pattern.endswith("/"):
            return re.search(pattern[1:-1], name) is not None
        return pattern.lower() == name.lower()

    return (not positive or any(match(pattern) for pattern in positive)) and not any(
        match(pattern[1:]) for pattern in patterns if pattern.startswith("!")
    )


class LockfileMaintenanceTest(unittest.TestCase):
    def prepare(self, mode, dependencies, files=None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "output"
            for path, contents in (files or {}).items():
                workflow = root / path
                workflow.parent.mkdir(parents=True, exist_ok=True)
                workflow.write_text(contents)
            result = subprocess.run(
                ["bash", "-c", workflow_step("Prepare Renovate writable dirs")],
                check=False,
                cwd=root,
                env=dict(
                    os.environ,
                    LOCKFILE_MAINTENANCE=mode,
                    DEPENDENCY_NAMES=dependencies,
                    GITHUB_WORKSPACE=directory,
                    GITHUB_OUTPUT=str(output),
                ),
                capture_output=True,
                text=True,
            )
            return result, output.read_text() if output.exists() else ""

    def test_scheduled_and_targeted_maintenance_policy(self):
        for mode, dependencies, disabled in [
            ("auto", "", False),
            ("auto", '["example/widget"]', True),
            ("inherit", '["example/widget"]', False),
            ("disabled", "", True),
            ("disabled", '["example/widget"]', True),
        ]:
            with self.subTest(mode=mode, dependencies=dependencies):
                result, output = self.prepare(mode, dependencies)
                self.assertEqual(result.returncode, 0, result.stderr)
                if disabled:
                    key, value = output.strip().split("=", 1)
                    self.assertEqual(key, "renovate-force")
                    self.assertEqual(
                        json.loads(value), {"lockFileMaintenance": {"enabled": False}}
                    )
                else:
                    self.assertEqual(output, "")

    def test_excludes_only_generated_consumer_workflows(self):
        marker = "# GENERATED/SHARED WORKFLOW: copied into consuming repos by sync-shared.\n"
        result, output = self.prepare(
            "disabled",
            "",
            {
                ".github/workflows/sync-shared-drift.yaml": marker,
                ".github/workflows/other-shared.yml": marker,
                ".github/workflows/ci.yaml": "name: local CI\n",
                ".github/workflows/bespoke_local.yaml": marker,
                "consumers/workflows/sync-shared-drift.yaml": marker,
            },
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        outputs = dict(line.split("=", 1) for line in output.splitlines())
        self.assertEqual(
            json.loads(outputs["renovate-config"]),
            {
                "packageRules": [
                    {
                        "matchManagers": ["github-actions"],
                        "matchFileNames": [
                            ".github/workflows/sync-shared-drift.yaml",
                            ".github/workflows/other-shared.yml",
                        ],
                        "enabled": False,
                    }
                ]
            },
        )
        self.assertEqual(
            json.loads(outputs["renovate-force"]),
            {"lockFileMaintenance": {"enabled": False}},
        )

    def test_rejects_unknown_modes(self):
        result, output = self.prepare("enabled", "")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("lockfile-maintenance must be", result.stdout)
        self.assertEqual(output, "")


class TargetedConfigTest(unittest.TestCase):
    def generate(self, dependencies, filename="base.json"):
        base = {
            "extends": ["github>example/preset"],
            "customManagers": [{"customType": "regex"}],
            "packageRules": [
                {"matchManagers": ["helm-values"], "enabled": False},
                {"matchDepNames": ["blocked"], "enabled": False},
            ],
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".renovate-out").mkdir()
            (root / filename).write_text(json.dumps(base))
            environment = dict(
                os.environ,
                DEPENDENCY_NAMES=json.dumps(dependencies),
                BASE_CONFIG=filename,
                GITHUB_WORKSPACE=directory,
                GITHUB_OUTPUT=str(root / "output"),
            )
            result = subprocess.run(
                ["bash", "-euo", "pipefail", "-c", workflow_step("Build targeted Renovate config")],
                check=False,
                cwd=directory,
                env=environment,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            generated = json.loads(
                (root / ".renovate-out/targeted-config.json").read_text()
            )
            self.assertIn(
                "config-file=.renovate-out/targeted-config.json",
                (root / "output").read_text(),
            )
        if filename == "renovate.json":
            return generated
        self.assertEqual(generated["customManagers"], base["customManagers"])
        self.assertEqual(generated["extends"], base["extends"])
        self.assertEqual(generated["packageRules"][:2], base["packageRules"])
        self.assertFalse(generated["pruneStaleBranches"])
        return generated["packageRules"][2:]

    def test_default_config_does_not_duplicate_repository_managers(self):
        overlay = self.generate(["example/widget"], "renovate.json")
        self.assertNotIn("customManagers", overlay)
        self.assertNotIn("extends", overlay)
        self.assertFalse(overlay["pruneStaleBranches"])
        self.assertEqual(len(overlay["packageRules"]), 1)
        rule = overlay["packageRules"][0]
        self.assertFalse(rule["enabled"])
        self.assertTrue(matches(rule["matchDepNames"], "other/widget"))
        self.assertFalse(matches(rule["matchDepNames"], "example/widget"))

    def test_targeting_does_not_reenable_a_disabled_scanner(self):
        filters = self.generate(["ghcr.io/example/widget", "blocked"])
        for manager, originally_enabled, name, expected in [
            ("helm-values", False, "ghcr.io/example/widget", False),
            ("custom.regex", True, "ghcr.io/example/widget", True),
            ("npm", False, "blocked", False),
            ("custom.regex", True, "ghcr.io/example/other", False),
        ]:
            enabled = originally_enabled
            for rule in filters:
                if matches(
                    rule.get("matchDepNames", rule.get("matchPackageNames", [])), name
                ):
                    enabled = rule["enabled"]
            self.assertEqual(enabled, expected, (manager, name, filters))

    def test_names_are_literal_and_lookup_package_identity_is_not_used(self):
        names = [
            "@scope/pkg",
            "example/pkg.name+suffix",
            "!special",
            "name[abc]",
            "back\\slash",
        ]
        filters = self.generate(names + names)
        self.assertEqual(len(filters), 1)
        rule = filters[0]
        self.assertFalse(rule["enabled"])
        self.assertEqual(len(rule["matchDepNames"]), len(names))
        for name in names:
            self.assertFalse(matches(rule["matchDepNames"], name), name)
        for name in [
            "@scope/pkg-extra",
            "example/pkgXname+suffix",
            "namea",
            "unselected",
        ]:
            self.assertTrue(matches(rule["matchDepNames"], name), name)
        self.assertNotIn("matchPackageNames", rule)


if __name__ == "__main__":
    unittest.main()
