#!/usr/bin/env bash
# Run in the release checkout before tagging. Keep the source branch untouched.
set -euo pipefail
ref=${1:?Expected shared release tag}
[[ $ref =~ ^shared-v[0-9]+\.[0-9]+\.[0-9]+$ ]] || exit 1
# Pin the entire reusable workflow graph, including helper checkouts and raw scripts.
python3 - "$ref" <<'PYTHON'
from pathlib import Path
import re
import subprocess
import sys

tag = sys.argv[1]
repo = "jr200-labs/github-action-templates"
uses = re.compile(r"(?m)^([ \t]*(?:-[ \t]+)?uses:\s*['\"]?" + repo + r"/[^@\s]+@)([^\s'\"#]+)")
checkout = re.compile(r"(repository:\s*" + repo + r"\s+ref: [^\n]*)\bmaster\b")
files = subprocess.check_output(["git", "ls-files", "-z", "--", ".github/workflows",
                                 ".github/actions", "actions", "consumers/workflows"]).decode()
for filename in files.split("\0"):
    path = Path(filename)
    if path.suffix not in {".yaml", ".yml"}:
        continue
    source = path.read_text()
    for _, revision in uses.findall(source):
        if revision not in {"master", tag}:
            raise SystemExit(f"{path}: unexpected GAT revision {revision}")
    pinned = uses.sub(lambda m: m[1] + tag, source)
    pinned = checkout.sub(lambda m: m[1] + tag, pinned)
    pinned = pinned.replace(f"raw.githubusercontent.com/{repo}/master/", f"raw.githubusercontent.com/{repo}/{tag}/")
    if pinned != source:
        path.write_text(pinned)
        subprocess.run(["git", "add", "--", filename], check=True)
PYTHON
