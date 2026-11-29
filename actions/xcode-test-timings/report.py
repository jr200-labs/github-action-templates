#!/usr/bin/env python3
"""Preserve phase and individual XCTest timings without changing test selection."""
import argparse
import json
import os
from pathlib import Path
import re
import sys

TEST = re.compile(r"Test Case '(.+)' (passed|failed|skipped) \(([0-9.]+) seconds\)")
COMMAND = re.compile(r"CI command elapsed: ([0-9.]+)s")


def budget_failures(phases, max_test_seconds=None, max_case_seconds=None):
    if max_test_seconds is None and max_case_seconds is None:
        return []
    phase = phases['test']
    if phase['state'] != 'recorded' or not phase['tests']:
        return ['Fast test timing evidence is missing or incomplete']
    failures = []
    if max_test_seconds is not None and phase['seconds'] > max_test_seconds:
        failures.append(f"Test phase {phase['seconds']:.1f}s exceeds {max_test_seconds:g}s budget")
    if max_case_seconds is not None:
        for test in phase['tests']:
            if test['seconds'] > max_case_seconds:
                failures.append(f"{test['id']}: {test['seconds']:.3f}s exceeds {max_case_seconds:g}s case budget")
    return failures


def read_phase(path):
    path = Path(path)
    if not path.exists():
        return {"state": "missing", "seconds": None, "tests": []}
    content = path.read_text(errors="replace")
    elapsed = COMMAND.findall(content)
    tests = [{"id": match[0], "status": match[1], "seconds": float(match[2])}
             for match in TEST.findall(content)]
    return {"state": "recorded" if elapsed else "interrupted",
            "seconds": float(elapsed[-1]) if elapsed else None, "tests": tests}


def summary(report):
    lines = ["## Verification timings", "", f"Revision: `{report['revision']}`", "",
             "| Phase | Seconds | Observation |", "| --- | ---: | --- |"]
    for name, phase in report["phases"].items():
        seconds = "unknown" if phase["seconds"] is None else f"{phase['seconds']:.1f}"
        lines.append(f"| {name} | {seconds} | {phase['state']} |")
    tests = sorted(report["phases"]["test"]["tests"], key=lambda test: test["seconds"], reverse=True)
    lines += ["", "Slowest individual tests (inside the test phase):", "",
              "| Test | Seconds | Result |", "| --- | ---: | --- |"]
    for test in tests[:10]:
        name = test["id"].replace("|", "\\|").replace("`", "")
        lines.append(f"| `{name}` | {test['seconds']:.3f} | {test['status']} |")
    if not tests:
        lines += ["", "No completed XCTest case durations were observed; do not treat this as verified coverage."]
    if report.get('budgetFailures'):
        lines += ['', 'Runtime budget failed:', ''] + ['- ' + failure for failure in report['budgetFailures']]
    lines += ["", "<details><summary>Complete timing evidence</summary>", "", "```json",
              json.dumps(report, indent=2, sort_keys=True), "```", "", "</details>", ""]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build-log", required=True, type=Path)
    parser.add_argument("--test-log", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--summary", type=Path)
    parser.add_argument("--max-test-seconds", type=float)
    parser.add_argument("--max-case-seconds", type=float)
    args = parser.parse_args()
    for limit in (args.max_test_seconds, args.max_case_seconds):
        if limit is not None and not 0 < limit < float('inf'):
            parser.error('Timing budgets must be finite positive seconds')
    report = {"schemaVersion": 1, "revision": os.environ.get("GITHUB_SHA", "local"),
              "phases": {"build": read_phase(args.build_log), "test": read_phase(args.test_log)}}
    report['budgetFailures'] = budget_failures(report['phases'], args.max_test_seconds, args.max_case_seconds)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    if args.summary:
        with args.summary.open("a") as output:
            output.write(summary(report))
    for failure in report['budgetFailures']:
        print('::error::' + failure)
    return 1 if report['budgetFailures'] else 0


if __name__ == "__main__":
    sys.exit(main())
