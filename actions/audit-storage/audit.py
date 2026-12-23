"""Read-only GitHub inventory. Keep observations on a private collector."""
import calendar
import concurrent.futures
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import re
import runpy
import sys
import urllib.parse
import urllib.request

schema = runpy.run_path(str(Path(__file__).resolve().parents[2] / "consumers/scripts/storage-policy.py"))
GIB = 1024 ** 3
MIB = 1024 ** 2


def github(path):
    req = urllib.request.Request("https://api.github.com" + path, headers={
        "Authorization": "Bearer " + os.environ["AUDIT_TOKEN"],
        "Accept": "application/vnd.github+json",
    })
    with urllib.request.urlopen(req, timeout=25) as response:
        return json.load(response)


def pages(path, key=None):
    separator = "&" if "?" in path else "?"
    for page in range(1, 1001):
        response = github(f"{path}{separator}per_page=100&page={page}")
        items = response[key] if key else response
        if not isinstance(items, list):
            raise ValueError("inventory unavailable")
        yield from items
        if len(items) < 100:
            return
    raise ValueError("incomplete inventory")


def category(name):
    if name.startswith("gat-v1-"):
        kind, sep, label = name[7:].partition("--")
        if sep and label and kind in schema["CATEGORIES"] | {"docker-images", "docker-build-records"}:
            return kind
        return "unclassified"
    for prefix, kind in (
        ("docker-verified-", "docker-images"), ("docker-build-timings.", "docker-build-records"),
        ("macos-release-candidate-", "release-candidates"), ("macos-promoted-", "release-candidates"),
        ("macos-appcast-", "release-candidates"), ("macos-verification-", "verification"),
        ("node-integration-failures", "test-reports"), ("html-docs", "docs"),
        ("lesson-review-", "diagnostics"), ("xtdb-benchmark-results", "benchmarks"),
    ):
        if name.startswith(prefix):
            return kind
    if name.endswith(".dockerbuild"):
        return "docker-build-records"
    return next((c for c in schema["CATEGORIES"] if name.startswith(c + "-")), "unclassified")


def stamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def inventory(repo):
    name = repo["full_name"]
    row = dict(repository=name, private=repo["private"], artifacts=[], cache_bytes=None,
               policy={}, errors=[], violations=[])
    try:
        row["policy"] = schema["approved"](name, repo["default_branch"], os.environ["AUDIT_TOKEN"])
    except Exception as exc:
        row["errors"].append("policy " + type(exc).__name__)
    base = "/repos/" + name + "/actions"
    try:
        row["cache_bytes"] = github(base + "/cache/usage")["active_caches_size_in_bytes"]
        if row["cache_bytes"] and not schema["permission"](row["policy"], "cache"):
            row["violations"].append("cache present without current approval")
    except Exception as exc:
        row["errors"].append("cache " + type(exc).__name__)
    try:
        seen = set()
        for item in pages(base + "/artifacts", "artifacts"):
            if item["expired"] or item["id"] in seen:
                continue
            seen.add(item["id"])
            run = (item.get("workflow_run") or {}).get("id")
            cat = category(item["name"])
            options = schema["permission"](row["policy"], cat) if cat != "unclassified" else {}
            violations = []
            if not options:
                violations.append("unclassified" if cat == "unclassified" else "unapproved")
            else:
                if item["size_in_bytes"] > options["max-size-mib"] * MIB:
                    violations.append("oversize")
                ttl = stamp(item["expires_at"]) - stamp(item["created_at"])
                if ttl > timedelta(days=options["retention-days"], minutes=5):
                    violations.append("retention")
            row["artifacts"].append(dict(id=item["id"], name=item["name"], category=cat,
                bytes=item["size_in_bytes"], created=item["created_at"], expires=item["expires_at"],
                source=f"https://github.com/{name}/actions/runs/{run}" if run else "",
                violations=violations))
    except Exception as exc:
        row["errors"].append("artifacts " + type(exc).__name__)
    return row


def collect(owner, minimum):
    if not re.fullmatch("[A-Za-z0-9-]+", owner):
        raise ValueError("invalid organization")
    repos = {r["full_name"]: r for r in pages(f"/orgs/{owner}/repos?type=all")}
    if any(not re.fullmatch(re.escape(owner) + r"/[A-Za-z0-9._-]+", n, re.I) for n in repos):
        raise ValueError("inventory owner mismatch")
    gaps = []
    if len(repos) < max(1, minimum):
        gaps.append(f"only {len(repos)} of at least {minimum} repositories visible")
    with concurrent.futures.ThreadPoolExecutor(3) as workers:
        return list(workers.map(inventory, repos.values())), gaps


def priority(line):
    critical = ("projected quota exhaustion", "estimated usage reached 90%")
    return (0 if line in critical else 1 if "75%" in line or "unapproved" in line else 2, line)


def report(owner, rows, previous, now, quota_mib, gaps, *, expected=(), retired=(), partial=False):
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=calendar.monthrange(now.year, now.month)[1])
    prior = previous.get("history", {})
    if previous and previous.get("organization") != owner:
        raise ValueError("wrong history owner")
    old = (set(previous.get("repositories", [])) | set(expected)) - set(retired)
    visible = {r["repository"] for r in rows}
    if set(retired) & (set(expected) | visible):
        raise ValueError("cannot retire a current or required repository")
    missing = set() if partial else old - visible
    for name in sorted(missing):
        gaps.append(name + " missing from inventory")
    history = {k: dict(v) for k, v in prior.items() if stamp(v["expires"]) > start}
    current = set()
    violations = []
    if partial:
        # Keep other repositories' notifications and coverage status intact.
        violations = [line for line in previous.get("violations", [])
                      if not any(line.startswith((repo + " ", repo + "/")) for repo in visible)]
        gaps.extend(line for line in previous.get("gaps", [])
                    if not any(line.startswith(repo + " ") for repo in visible))
    for row in rows:
        name = row["repository"]
        if row["errors"]:
            gaps.append(name + " " + ", ".join(row["errors"]))
        violations.extend(name + " " + v for v in row["violations"])
        for item in row["artifacts"]:
            key = f"{name}/{item['id']}"
            current.add(key)
            history[key] = dict(item, private=row["private"], last=now.isoformat())
            if item["violations"]:
                violations.append(key + " " + ", ".join(item["violations"]))
    complete = {r["repository"] for r in rows if not r["errors"]}
    accrued = projected = uncertainty = 0
    for key, item in history.items():
        if not item["private"]:
            continue
        first = max(start, stamp(item["created"]))
        expiry = stamp(item["expires"])
        last = min(stamp(item["last"]), expiry, now)
        if key not in current and "missing_at" not in item and key.rsplit("/", 1)[0] in complete:
            item["missing_at"] = now.isoformat()
        missing_at = stamp(item["missing_at"]) if "missing_at" in item else None
        if missing_at and missing_at >= expiry:
            # No earlier evidence of deletion. Estimate through scheduled expiry.
            last = min(expiry, now)
        elif missing_at:
            uncertainty += item["bytes"] * max(0, (missing_at - last).total_seconds()) / GIB / 3600
        live = key in current or (partial and key.rsplit("/", 1)[0] not in visible and not missing_at)
        stop = min(end, expiry) if live else last
        accrued += item["bytes"] * max(0, (last - first).total_seconds()) / GIB / 3600
        projected += item["bytes"] * max(0, (stop - first).total_seconds()) / GIB / 3600
    capacity = quota_mib / 1024 * (end - start).total_seconds() / 3600
    alerts = list(violations)
    if capacity:
        threshold = next((v for v in [90, 75, 50] if 100 * accrued >= v * capacity), None)
        if threshold:
            alerts.append(f"estimated usage reached {threshold}%")
        if projected >= capacity:
            alerts.append("projected quota exhaustion")
    elif "quota unavailable" not in gaps:
        gaps.append("quota unavailable")
    when = now.isoformat()
    state = dict(organization=owner, observed=when, history=history, violations=violations, gaps=gaps,
                 repositories=sorted(old | {r["repository"] for r in rows}),
                 alerts=alerts + gaps, daily=previous.get("daily") if partial else when[:10])
    return dict(organization=owner, observed=when, rows=rows, state=state, gaps=gaps,
                base=previous.get("observed"), partial=partial,
                new=sorted(current - prior.keys()), alerts=alerts,
                notify=sorted(set(alerts + gaps) - set(previous.get("alerts", [])), key=priority),
                daily=not partial and previous.get("daily") != when[:10], accrued=accrued, projected=projected,
                quota_gib_hours=capacity or None, quota_mib=quota_mib, uncertainty=uncertainty)


def safe(text):
    return re.sub(r"[^a-zA-Z0-9._/@+ -]", "_", str(text))[:140]


def summary(data):
    quota = data["quota_gib_hours"]
    used = f"{100 * data['accrued'] / quota:.1f}% of {quota:.1f} GiB-hours" if quota else "unknown"
    yield "## Actions storage for " + data["organization"]
    yield (f"Observed private artifacts this UTC month • {data['accrued']:.2f} GiB-hours • "
           f"{used} • {data['projected']:.2f} projected through expiry")
    yield f"Early deletion uncertainty • up to {data['uncertainty']:.2f} additional GiB-hours"
    yield "Estimates exclude unobserved uploads and Packages. Cache use is separate. Billing may differ."
    yield f"Newly observed artifacts • {len(data['new'])}"
    for gap in data["gaps"]:
        yield "- Coverage warning • " + safe(gap)
    for alert in data["alerts"]:
        yield "- Alert • " + safe(alert)
    yield "\n| Repository | Live MiB | Cache MiB | Enabled exceptions |"
    yield "|---|---:|---:|---|"
    for row in data["rows"]:
        total = sum(i["bytes"] for i in row["artifacts"])
        cache = row["cache_bytes"]
        approved = ", ".join(k for k, v in row["policy"].items() if v["enabled"])
        yield (f"| {row['repository']} | {total/MIB:.3f} | "
               f"{round(cache/MIB, 2) if cache is not None else 'unknown'} | {approved or 'none'} |")
    yield "\n| Repository | Artifact | Bytes | Created | Expires | Review |"
    yield "|---|---|---:|---|---|---|"
    for row in data["rows"]:
        for item in row["artifacts"]:
            label = safe(item["name"])
            if item["source"]:
                label = f"[{label}]({item['source']})"
            yield (f"| {row['repository']} | {label} | {item['bytes']} | {item['created']} | "
                   f"{item['expires']} | {', '.join(item['violations']) or 'within policy'} |")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def collector(owner, payload=None):
    endpoint = os.environ["STORAGE_AUDIT_URL"].rstrip("/")
    if not endpoint.startswith("https://") or not os.environ.get("STORAGE_AUDIT_TOKEN"):
        raise ValueError("private collector requires HTTPS and authentication")
    request = urllib.request.Request(endpoint + "/" + owner,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + os.environ["STORAGE_AUDIT_TOKEN"]})
    with urllib.request.build_opener(NoRedirect).open(request, timeout=30) as response:
        if payload is None:
            return json.load(response)


def repo_names(owner, key):
    names = os.getenv(key, "").replace(",", " ").split()
    if any(not re.fullmatch(r"[A-Za-z0-9_.-]+", name) for name in names):
        raise ValueError("invalid repository list")
    return {owner + "/" + name for name in names}


def main():
    owner = os.environ["GITHUB_REPOSITORY_OWNER"]
    rows, gaps = collect(owner, int(os.environ["MIN_REPOS"]))
    previous = {}
    connected = bool(os.getenv("STORAGE_AUDIT_URL"))
    if connected:
        try:
            previous = collector(owner)
        except Exception:
            connected = False
            gaps.append("private collector unavailable")
    else:
        gaps.append("private history and notification delivery not configured")
    if not os.getenv("EXPECTED_REPOSITORIES", "").strip():
        gaps.append("independent repository inventory missing")
    for attempt in range(3):
        result = report(owner, rows, previous, datetime.now(timezone.utc),
                        int(os.environ.get("QUOTA_MIB") or 0), list(gaps),
                        expected=repo_names(owner, "EXPECTED_REPOSITORIES"),
                        retired=repo_names(owner, "RETIRED_REPOSITORIES"))
        if not connected:
            break
        try:
            collector(owner, result)
            break
        except Exception:
            if attempt == 2:
                result["gaps"].append("private history delivery failed")
                break
            try:
                previous = collector(owner)
            except Exception:
                result["gaps"].append("private history refresh failed")
                break
    gaps = result["gaps"]
    if os.environ.get("PRIVATE_REPORT") != "true":
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as output:
            print(f"Checked {len(rows)} repositories. {len(gaps)} coverage warnings and "
                  f"{len(result['alerts'])} alerts. Details restricted to the private collector.", file=output)
        return int(bool(result["alerts"] or gaps))
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as output:
        for line in summary(result):
            if output.tell() + len(line.encode()) > 1000000:
                print("Report truncated at the job summary limit", file=output)
                break
            print(line, file=output)
    for line in gaps:
        print("::warning::" + safe(line))
    for line in result["alerts"]:
        print("::error::" + safe(line))
    return int(bool(result["alerts"] or gaps))


if __name__ == "__main__":
    sys.exit(main())
