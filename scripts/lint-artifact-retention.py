#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["PyYAML==6.0.3"]
# ///
"""Check artifact retention and managed cache policy in workflows and composite actions."""
import argparse
import runpy
import os
from pathlib import Path
import re
import sys

import yaml

MAX_DAYS = 5


class Loader(yaml.BaseLoader):
    def construct_mapping(self, node, deep=False):
        result = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if key in result:
                raise ValueError(f"duplicate YAML key: {key}")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


def valid_days(value):
    return isinstance(value, str) and re.fullmatch(r"[1-5]", value) is not None


MANAGED = "true"
GUARD = "env.GAT_MANAGED_CACHE == 'false'"


def storage_violation(action, step, env, template):
    """Consumers need literal opt-outs. Only GAT may use the tested shared guard."""
    inputs = step.get("with", {})
    condition = str(step.get("if", ""))
    condition = condition.removeprefix("${{").removesuffix("}}").strip()
    guarded = template and "||" not in condition and GUARD in condition.split(" && ")
    if not template and (action.endswith(("/upload-artifact", "/download-artifact"))
                         or action.startswith(("actions/cache/", "actions/upload-artifact/"))):
        if not action.startswith("jr200-labs/github-action-templates/actions/"):
            return "direct artifact transfer or cache operation"
    if not template and any(k.startswith("GAT_ALLOW_") or k == "GAT_MANAGED_CACHE" and v != "true"
                            for k, v in env.items()):
        return "storage policy override"
    if not template and re.search(
            r"@actions/(artifact|cache)|CreateArtifact|FinalizeArtifact|ACTIONS_RESULTS_URL|"
            r"ACTIONS_CACHE_URL|ACTIONS_RUNTIME_TOKEN|GAT_(ALLOW_\w+|MANAGED_CACHE)\s*=",
            str(step.get("run", "")), re.I):
        return "direct storage access or policy override"
    if action in {"actions/cache", "actions/cache/save", "actions/cache/restore",
                  "actions/upload-artifact", "actions/upload-pages-artifact",
                  "actions/download-artifact", "swatinem/rust-cache"}:
        if not guarded:
            return "GitHub cache or intermediate artifact"
    disabled = {"false"}
    if template:
        disabled.update(("${{ " + GUARD + " }}", "${{ env.GAT_MANAGED_CACHE == 'true' && 'false' || 'auto' }}"))
    switches = {"actions/setup-node": "package-manager-cache", "actions/setup-go": "cache",
                "docker/setup-buildx-action": "cache-binary", "docker/setup-qemu-action": "cache-image",
                "astral-sh/setup-uv": "enable-cache"}
    if action in switches and inputs.get(switches[action]) not in disabled:
        return f"implicit cache (set {switches[action]} to false)"
    if action == "golangci/golangci-lint-action" and inputs.get("skip-cache") != "true":
        if not template or inputs.get("skip-cache") != "${{ env.GAT_MANAGED_CACHE }}":
            return "implicit cache (set skip-cache to true)"
    if action in {"actions/setup-node", "actions/setup-python", "actions/setup-java", "pnpm/action-setup"}:
        if inputs.get("cache", "") not in {"", "false"}:
            if not template or inputs["cache"] != "${{ env.GAT_MANAGED_CACHE == 'false' && 'pnpm' || '' }}":
                return "package caching"
    if action == "bazel-contrib/setup-bazel":
        for key in ("bazelisk-cache", "disk-cache", "repository-cache", "external-cache"):
            if inputs.get(key, "") not in {"", "false"}:
                if not template or inputs[key] != "${{ steps.bazel-cache.outputs.archives }}":
                    return key
    if action in {"docker/build-push-action", "docker/bake-action"}:
        if str(env.get("DOCKER_BUILD_RECORD_UPLOAD", "")).lower() != "false":
            return "Docker build record uploads"
    for key in ("cache-to", "cache-from", "set"):
        for line in str(inputs.get(key, "")).splitlines():
            if template and line.strip().startswith("${{ " + GUARD + " && ") and line.endswith(" || '' }}") and line.count("||") == 1:
                continue
            if re.search(r"type\s*=\s*gha\b|buildcache-|cache-to.*type\s*=\s*registry", line, re.I) or (
                    key == "cache-to" and line.strip() and "type=local" not in line):
                return "external Docker cache transfer"
    if re.search(r"type\s*=\s*gha\b|--cache-to[=\s]+[^\n]*type=registry|\bgh\s+cache\s+(?:save|upload)\b",
                 str(step.get("run", "")), re.I):
        return "external cache command"
    return None


def scan(path, managed=True, template=False):
    errors = []
    try:
        source = path.read_text()
        data = yaml.load(source, Loader=Loader)
        if not isinstance(data, dict):
            raise ValueError("expected a YAML mapping")
        if template and "GAT_MANAGED_CACHE" in source and "runs" not in data:
            if data.get("env", {}).get("GAT_MANAGED_CACHE") != MANAGED:
                errors.append(f"{path}: missing managed cache policy")
        jobs = data.get("jobs", {})
        if "runs" in data:
            jobs = {"composite": data["runs"]}
        for name, job in jobs.items():
            env = {**data.get("env", {}), **job.get("env", {})}
            for index, step in enumerate(job.get("steps", [])):
                action = str(step.get("uses", "")).split("@", 1)[0].lower()
                inputs = step.get("with", {})
                effective_env = {**env, **step.get("env", {})}
                if template and "runs" not in data and effective_env.get("GAT_MANAGED_CACHE", MANAGED) != MANAGED:
                    errors.append(f"{path}: {name} step {index + 1}: managed cache policy override")
                if template and action in {"actions/upload-artifact", "actions/download-artifact", "actions/upload-pages-artifact"}:
                    if action == "actions/upload-pages-artifact" or path.resolve() != Path(action, "action.yml").resolve():
                        errors.append(f"{path}: direct artifact transfer outside storage wrapper")
                        continue
                    expected = ("steps.stage.outputs.path != ''" if action == "actions/upload-artifact"
                                else "steps.policy.outputs.allowed == 'true'")
                    if step.get("if") != expected or (
                            action == "actions/upload-artifact" and
                            (inputs.get("retention-days") != "${{ steps.stage.outputs.days }}" or
                             inputs.get("path") != "${{ steps.stage.outputs.path }}")):
                        errors.append(f"{path}: missing storage guard")
                    continue
                if managed:
                    violation = storage_violation(action, step, effective_env, template)
                    if violation:
                        errors.append(f"{path}: {name} step {index + 1}: {action or 'run'}: {violation} prohibited under managed cache policy")
                if action in {"actions/upload-artifact", "actions/upload-pages-artifact"}:
                    days = inputs.get("retention-days")
                    # Pages' action has a documented one-day default.
                    if days is None and action == "actions/upload-pages-artifact":
                        continue
                    if not valid_days(days):
                        errors.append(f"{path}: {name} step {index + 1}: {action} requires literal retention-days: 1..{MAX_DAYS}")
                if action in {"docker/build-push-action", "docker/bake-action"}:
                    if str(effective_env.get("DOCKER_BUILD_RECORD_UPLOAD", "")).lower() == "false":
                        continue
                    if not valid_days(effective_env.get("DOCKER_BUILD_RECORD_RETENTION_DAYS")):
                        errors.append(f"{path}: {name} step {index + 1}: Docker records require literal DOCKER_BUILD_RECORD_RETENTION_DAYS: 1..{MAX_DAYS}")
    except (OSError, ValueError, TypeError, AttributeError, yaml.YAMLError) as error:
        errors.append(f"{path}: invalid workflow: {error}")
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directories", nargs="*", default=[".github/workflows", ".github/actions", "actions"])
    args = parser.parse_args()
    # Always check consumers, including hosted failover and jobs without org variables.
    managed = True
    template = os.getenv("GITHUB_REPOSITORY") == "jr200-labs/github-action-templates"
    errors = []
    config = Path(".github/.shared-config.yaml")
    if config.is_file():
        schema = Path(__file__).resolve().parents[1] / "consumers/scripts/storage-policy.py"
        runpy.run_path(str(schema))["parse"](config.read_bytes())
    files = set()
    for directory in args.directories:
        root = Path(directory)
        if root.is_file():
            files.add(root)
        else:
            files.update(root.rglob("*.yaml"))
            files.update(root.rglob("*.yml"))
    for path in sorted(files):
        errors.extend(scan(path, managed=managed, template=template))
    if not template:
        for root in map(Path, ("scripts", ".github/scripts", ".github/actions", "actions")):
            for path in sorted(root.rglob("*")):
                if path.suffix not in {".sh", ".bash", ".js", ".mjs", ".cjs", ".ts", ".py", ".ps1"} and path.suffix:
                    continue
                if path.is_file() and not path.is_symlink():
                    violation = storage_violation("", {"run": path.read_text(errors="replace")}, {}, False)
                    if violation:
                        errors.append(f"{path}: {violation} prohibited under managed cache policy")
    for error in errors:
        print(error, file=sys.stderr)
    if not errors:
        print(f"Managed cache policy {managed}. Artifact retention passed: {len(files)} YAML files, maximum {MAX_DAYS} days")
    return bool(errors)


if __name__ == "__main__":
    sys.exit(main())
