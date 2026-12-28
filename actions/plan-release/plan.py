"""Plan all publishers before starting any irreversible registry writes."""
import json
import os
from pathlib import Path
import re
import subprocess

GRAPH = Path(".github/workflows/release-artifacts.yaml")
CATALOG = Path(".github/artifacts.yaml")
RESOLVER = Path(__file__).resolve().parents[2] / "scripts/resolve-artifact-renovate.sh"


def read_yaml(path):
    return json.loads(subprocess.check_output(["yq", "-o=json", ".", path]))


def validate_revision(sha, config):
    if not re.fullmatch("[a-f0-9]{40}", sha):
        raise ValueError("Missing or invalid release SHA")
    # Release Please can advance while this caller waits for a runner.
    result = subprocess.run(["git", "diff", "--quiet", "HEAD", sha, "--", ".github", config])
    if result.returncode:
        raise ValueError(
            f"Release configuration differs or {sha} is unavailable. "
            "Replay the release workflow from the release commit. "
            "Publishers with protected-branch access must run from the protected default branch at that commit."
        )


def owners(lanes, packages, configured):
    if not isinstance(configured, dict) or set(configured) - set(lanes):
        raise ValueError("release-publishers must map installed publishers to package paths")
    result = {}
    for lane in lanes:
        paths = configured.get(lane)
        if paths is None and lane not in configured:
            if len(packages) == 1 or lane in ("cargo", "docker"):
                paths = list(packages)
            elif "." in packages:
                paths = ["."]
            else:
                raise ValueError(f"Set release-publishers.{lane} to the owning package path list")
        if not isinstance(paths, list) or not paths or any(path not in packages for path in paths):
            raise ValueError(f"Invalid package list for {lane}")
        if lane not in ("cargo", "docker") and len(paths) != 1:
            raise ValueError(f"{lane} publishes one repository artifact and needs one owner")
        result[lane] = paths
    return result


def plan(releases, config):
    for sha in {release["sha"] for release in releases}:
        validate_revision(sha, config)
    jobs = read_yaml(GRAPH)["jobs"]
    lanes = [name for name in jobs if name != "finish"]
    if jobs["finish"].get("needs", []) != lanes:
        raise ValueError("Publisher dependencies are stale. Run sync-shared.")
    packages = json.loads(Path(config).read_text())["packages"]
    settings = read_yaml(".github/.shared-config.yaml")
    mapping = owners(lanes, packages, settings.get("release-publishers", {}))
    if len(mapping.get("docker", [])) > 1:
        images = Path(".github/images.yaml")
        components = [packages[path].get("component", path) for path in mapping["docker"]]
        if not images.exists() or "." in components or len(set(components)) != len(components):
            raise ValueError("Set release-publishers.docker to one owner or use distinct named image components")
    seen = set()
    for release in releases:
        path = release["path"]
        if path not in packages or path in seen:
            raise ValueError(f"Unknown or duplicate release path {path}")
        seen.add(path)
        selected = [lane for lane, paths in mapping.items() if path in paths]
        release["publishers"] = selected
        release["targets"] = []
        if CATALOG.exists():
            matches = json.loads(subprocess.check_output([
                RESOLVER, CATALOG, " ".join(["release", *selected]), release["component"]
            ]))
            release["targets"] = [item for item in matches["include"] if item["configured"]]
        # Old synced callers must continue to use their barrier until upgraded.
        release["inline"] = (len(selected) == 1 and selected[0] != "docker"
                             and not release["targets"]
                             and "!fromJSON(inputs.release).inline" in jobs["finish"]["if"])
    return releases


if __name__ == "__main__":
    releases = plan(json.loads(os.environ["RELEASES"]), os.environ["CONFIG"])
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        print("releases=" + json.dumps(releases), file=output)
        if all(not r["publishers"] and not r["targets"] for r in releases):
            print("promoted=true", file=output)
