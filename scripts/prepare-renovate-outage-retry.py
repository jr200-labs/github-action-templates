#!/usr/bin/env python3
"""Prepare a bounded retry when package metadata requests abort a full scan."""

import argparse
import json
import re
from pathlib import Path


def deferred_packages(report, repository):
    """Return exact datasource/package pairs only when the abort is fully explained."""
    if report["problems"] or set(report["repositories"]) != {repository}:
        return set()

    deferred = set()
    abort = False
    repo = report["repositories"][repository]
    for problem in repo["problems"]:
        message = problem.get("msg")
        error = problem.get("err", {})
        datasource = problem.get("datasource") or problem.get("hostType")
        package = problem.get("packageName")
        if (
            message not in {"Error fetching from url", "Host error"}
            or problem.get("level") != 40
            or problem.get("errors")
            or problem.get("warnings")
            or error.get("response", {}).get("statusCode") not in {502, 503, 504}
            or error.get("options", {}).get("method") != "GET"
            or not isinstance(datasource, str)
            or not re.fullmatch(r"[a-z0-9-]{1,60}", datasource)
            or not isinstance(package, str)
            or not re.fullmatch(r"[^\s\x00-\x1f\x7f]{1,200}", package)
        ):
            return set()
        deferred.add((datasource, package))
        abort |= message == "Host error"

    return deferred if abort else set()


def retry_config(config, deferred):
    rules = []
    for datasource, package in sorted(deferred):
        # Exact Renovate regular expression, including literal slashes.
        pattern = re.sub(r"[][\\.^$|?*+(){}/]", lambda match: "\\" + match[0], package)
        rules.append({
            "matchDatasources": [datasource],
            "matchPackageNames": [f"/^{pattern}$/"],
            "enabled": False,
        })
    return config | {
        "pruneStaleBranches": False,
        "packageRules": config.get("packageRules", []) + rules,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("repository")
    parser.add_argument("output", type=Path)
    parser.add_argument("--base", type=Path)
    args = parser.parse_args()
    try:
        report = json.loads(args.report.read_text())
        deferred = deferred_packages(report, args.repository)
        if not deferred:
            return
        base = json.loads(args.base.read_text()) if args.base else {}
        prepared = retry_config(base, deferred)
        with args.output.open("x") as output:
            json.dump(prepared, output)
            output.write("\n")
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        # Preserve the original run's failure whenever the report cannot be used.
        return
    print(f"Retrying with {len(deferred)} package lookup(s) deferred after registry service errors.")


if __name__ == "__main__":
    main()
