#!/usr/bin/env python3
"""Point the protected workflow channels at approved immutable releases."""

import argparse
import json
import os
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.request import Request, urlopen

REPOSITORY = "jr200-labs/github-action-templates"
CHANNELS = {"org-channel-1", "org-channel-2", "org-channel-3"}
RELEASE = re.compile(r"shared-v[0-9]+\.[0-9]+\.[0-9]+")
BRANCHES = sorted(f"refs/heads/{channel}" for channel in CHANNELS)
VERSIONS_FILE = Path(__file__).resolve().parents[1] / "shared-channel-versions.json"


def load_versions(raw):
    try:
        versions = json.loads(raw)
    except json.JSONDecodeError:
        raise SystemExit("Expected a JSON map of channel pins.") from None
    if not isinstance(versions, dict) or set(versions) != CHANNELS or any(
        not isinstance(tag, str) or not RELEASE.fullmatch(tag) for tag in versions.values()
    ):
        raise SystemExit("Expected one shared-vX.Y.Z pin for each supported channel.")
    return versions


def github(path, *, method="GET", payload=None, allow_missing=False):
    request = Request(
        f"https://api.github.com/repos/{REPOSITORY}/{path}",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {os.environ['GH_TOKEN']}",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        data=None if payload is None else json.dumps(payload).encode(),
        method=method,
    )
    try:
        with urlopen(request, timeout=30) as response:
            return json.load(response)
    except HTTPError as error:
        if error.code == 404 and allow_missing:
            return None
        raise SystemExit(f"GitHub API {method} {path} returned HTTP {error.code}.") from error


def verify_branch_rules():
    rulesets = github("rulesets?includes_parents=false&per_page=100")
    matches = [rule["id"] for rule in rulesets if rule["name"] == "gat-org-promotion"]
    if len(matches) != 1:
        raise SystemExit("Create the gat-org-promotion repository ruleset before promoting releases.")
    rule = github(f"rulesets/{matches[0]}?includes_parents=false")
    refs = rule.get("conditions", {}).get("ref_name", {})
    if (
        rule.get("target") != "branch"
        or rule.get("enforcement") != "active"
        or sorted(refs.get("include", [])) != BRANCHES
        or refs.get("exclude") != []
        or not {"creation", "update", "deletion"} <= {r["type"] for r in rule.get("rules", [])}
    ):
        raise SystemExit("The promotion ruleset must restrict creation, updates and deletion of all three workflow channels.")
    if "bypass_actors" in rule and rule["bypass_actors"] != [{
        "actor_id": int(os.environ["RELEASE_APP_ID"]),
        "actor_type": "Integration",
        "bypass_mode": "always",
    }]:
        raise SystemExit("Only the release App may bypass the promotion ruleset.")


def release_sha(tag):
    release = github(f"releases/tags/{tag}")
    if release.get("immutable") is not True or release.get("draft") or release.get("prerelease"):
        raise SystemExit(f"{tag} must be a published immutable release.")
    ref = github(f"git/ref/tags/{tag}")["object"]
    if ref["type"] == "tag":
        ref = github(f"git/tags/{ref['sha']}")["object"]
    if ref["type"] != "commit" or not re.fullmatch(r"[a-f0-9]{40}", ref["sha"]):
        raise SystemExit(f"{tag} does not resolve to a commit.")
    return ref["sha"]


def promote(versions):
    verify_branch_rules()
    commits = {tag: release_sha(tag) for tag in sorted(set(versions.values()))}
    for channel, tag in sorted(versions.items()):
        branch = f"heads/{channel}"
        sha = commits[tag]
        current = github(f"git/ref/{branch}", allow_missing=True)
        if current is None:
            github("git/refs", method="POST", payload={"ref": f"refs/{branch}", "sha": sha})
        elif current["object"]["sha"] != sha:
            # Tagged release commits are siblings of later master history,
            # so the protected promotion branches cannot always fast-forward.
            github(f"git/refs/{branch}", method="PATCH", payload={"sha": sha, "force": True})
        print(f"{channel} uses {tag} ({sha})")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Validate the committed channel pins without API calls.")
    args = parser.parse_args()
    versions = load_versions(VERSIONS_FILE.read_text())
    if not args.check:
        promote(versions)


if __name__ == "__main__":
    main()
