"""Check the logical size of the files selected for the evidence upload."""
import os
from pathlib import Path
import re
import stat


def check(paths, limit):
    total = 0
    seen = set()

    def count(path):
        nonlocal total
        if path in seen:
            return
        seen.add(path)
        mode = path.lstat()
        if stat.S_ISDIR(mode.st_mode):
            for child in path.iterdir():
                count(child)
        elif stat.S_ISREG(mode.st_mode):
            total += mode.st_size
            if total > limit:
                raise ValueError(f"evidence exceeds the {limit:,}-byte limit")
        else:
            raise ValueError("evidence paths must contain only regular files and directories")

    workspace = Path(os.environ["GITHUB_WORKSPACE"]).resolve()
    for entry in paths.splitlines():
        entry = entry.strip()
        if not entry:
            continue
        relative = Path(entry)
        if relative.is_absolute() or ".." in relative.parts or any(c in entry for c in "*?[]{}!~"):
            raise ValueError("evidence inputs must be literal checkout-relative paths")
        path = workspace
        for part in relative.parts:
            path /= part
            if path.is_symlink():
                raise ValueError("evidence paths must not traverse symlinks")
        if path.exists():
            count(path)
    return total


if __name__ == "__main__":
    try:
        override = os.environ.get("EVIDENCE_MAX_MIB", "") or "10"
        if not re.fullmatch(r"[1-9][0-9]{0,8}", override):
            raise ValueError("ACTIONS_EVIDENCE_MAX_MIB must be a positive whole number")
        total = check(os.environ["EVIDENCE_PATHS"], int(override) * 1024 * 1024)
        print(f"Evidence size: {total:,} bytes (limit: {override} MiB)")
    except (OSError, ValueError) as error:
        print(f"::warning::Skipping evidence upload: {error}")
        raise SystemExit(1) from None
