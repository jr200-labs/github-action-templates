"""One storage schema shared by generation, lint, runtime and inventory."""
import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

CONFIG = ".github/.shared-config.yaml"
CATEGORIES = {"test-reports", "screenshots", "release-candidates", "diagnostics",
              "wheels", "docs", "benchmarks", "verification", "appcasts"}
KINDS = {"artifacts", "docker-images", "docker-build-records", "cache"}


def unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate configuration key")
        result[key] = value
    return result


def parse(raw):
    doc = subprocess.run(["yq", "-p=yaml", "-o=json", ".", "-"], input=raw,
                         stdout=subprocess.PIPE, check=True).stdout
    config = json.loads(doc, object_pairs_hook=unique)
    if not isinstance(config, dict):
        raise ValueError("expected one shared configuration mapping")
    policy = config.get("storage", {})
    if not isinstance(policy, dict) or policy.keys() - KINDS - {"max-total-mib"}:
        raise ValueError("invalid storage capability")
    policy = dict(policy)
    total = policy.pop("max-total-mib", 50)
    if type(total) is not int or not 1 <= total <= 5120:
        raise ValueError("storage.max-total-mib must be between 1 and 5120")
    for kind, options in policy.items():
        keys = {"enabled"}
        if kind != "cache":
            keys.update(("max-size-mib", "retention-days"))
        if kind == "artifacts":
            keys.add("allow")
        if (not isinstance(options, dict) or options.keys() - keys
                or type(options.get("enabled")) is not bool):
            raise ValueError("invalid storage options for " + kind)
        if kind == "cache":
            continue
        for key, default, high in (("retention-days", 1, 5), ("max-size-mib", 50, 5120)):
            value = options.setdefault(key, default)
            if type(value) is not int or not 1 <= value <= high:
                raise ValueError(f"{kind}.{key} must be an integer between 1 and {high}")
        options["max-total-mib"] = total
        if kind == "artifacts" and options["enabled"] and "allow" not in options:
            raise ValueError("enabled artifacts require an explicit allow list")
        if "allow" in options:
            allowed = options["allow"]
            if (not isinstance(allowed, list) or not allowed
                    or any(not isinstance(v, str) or v not in CATEGORIES for v in allowed)
                    or len(set(allowed)) != len(allowed)):
                raise ValueError("invalid storage.artifacts.allow")
    return policy


def artifact_name(category, name):
    """Keep protocol names used by immutable promotion. Encode custom labels reversibly."""
    if not name:
        return ""
    if "\n" in name or "\r" in name:
        raise ValueError("invalid artifact label")
    if category == "docker-images" and name.startswith("docker-verified-"):
        return name
    if category == "release-candidates" and name.startswith(
            ("macos-release-candidate-", "macos-appcast-", "macos-promoted-")):
        return name
    return f"gat-v1-{category}--{name}"


def permission(policy, category):
    kind = "artifacts" if category in CATEGORIES else category
    if kind not in KINDS:
        raise ValueError("unknown storage category")
    options = policy.get(kind, {})
    if options.get("enabled") and category in options.get("allow", [category]):
        return options
    return {}


def approved(repo, branch, token):
    # No workspace paths, PR ref or caller-provided policy. Never follow a symlink.
    if not branch:
        raise ValueError("repository default branch unavailable")
    ref = urllib.parse.quote("refs/heads/" + branch, safe="")
    url = f"https://api.github.com/repos/{repo}/contents/{CONFIG}?ref={ref}"
    request = urllib.request.Request(url, headers={
        "Authorization": "Bearer " + token, "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            item = json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return {}
        raise
    import base64
    if item.get("type") != "file" or item.get("encoding") != "base64":
        raise ValueError("expected a regular shared config file")
    return parse(base64.b64decode(item["content"]))


def remaining_bytes(repo, token, ceiling):
    # A concurrent writer can still race this snapshot. Never guess on a partial listing.
    remaining = ceiling * 1048576
    seen = set()
    for page in range(1, 101):
        request = urllib.request.Request(
            f"https://api.github.com/repos/{repo}/actions/artifacts?per_page=100&page={page}",
            headers={"Authorization": "Bearer " + token})
        with urllib.request.urlopen(request, timeout=15) as response:
            result = json.load(response)
        items = result["artifacts"]
        for item in items:
            size = item["size_in_bytes"]
            if type(size) is not int or size < 0 or item["id"] in seen:
                raise ValueError("inconsistent artifact inventory")
            seen.add(item["id"])
            if item["expired"] is not True:
                remaining -= size
        if len(seen) == result["total_count"]:
            return max(0, remaining)
        if len(items) < 100:
            break
    raise ValueError("incomplete artifact inventory")


def resolve():
    env = os.environ
    token = env.pop("POLICY_TOKEN")
    policy = approved(env["GITHUB_REPOSITORY"], env["DEFAULT_BRANCH"], token)
    category = env.get("CATEGORY", "")
    required = env.get("REQUIRED", "false")
    if required not in {"true", "false"} or (required == "true" and not category):
        raise ValueError("invalid storage request")
    if category:
        if category in {"cache", "artifacts"}:
            raise ValueError("cache approval cannot authorize an artifact")
        options = permission(policy, category)
        if not options and required == "true":
            raise ValueError("required storage denied by default branch policy for " + category)
        limit = options.get("max-size-mib", 0) * 1048576
        if options and env.get("UPLOAD") == "true":
            limit = min(limit, remaining_bytes(env["GITHUB_REPOSITORY"], token, options["max-total-mib"]))
            if not limit:
                raise ValueError("repository storage allowance exhausted")
        with open(env["GITHUB_OUTPUT"], "a") as output:
            print("name=" + artifact_name(category, env.get("ARTIFACT_NAME", "")), file=output)
            print("allowed=" + str(bool(options)).lower(), file=output)
            print("bytes=" + str(limit), file=output)
            print("days=" + str(options.get("retention-days", 1)), file=output)
            print("mib=" + str(options.get("max-size-mib", 0)), file=output)
        return
    with open(env["GITHUB_ENV"], "a") as output:
        local = env.get("LOCAL_ONLY") == "true"
        cache = bool(permission(policy, "cache")) and not local
        print("GAT_MANAGED_CACHE=" + str(not cache).lower(), file=output)
        for category in sorted(CATEGORIES | {"docker-images", "docker-build-records"}):
            key = "GAT_ALLOW_" + category.replace("-", "_").upper()
            print(key + "=" + str(bool(permission(policy, category))).lower(), file=output)


if __name__ == "__main__":
    if sys.argv[1:] == ["resolve"]:
        resolve()
    else:
        parse(sys.stdin.buffer.read())
