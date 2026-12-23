"""Copy only regular files into an isolated, byte-limited upload directory."""
import os
import shutil
import tempfile
from pathlib import Path


def stage(paths, dest, limit):
    total = count = 0
    for path in paths:
        if path.is_symlink() or not path.exists() or not (path.is_file() or path.is_dir()):
            raise ValueError("expected regular file or directory")
        for src in path.rglob("*") if path.is_dir() else [path]:
            if src.is_symlink():
                raise ValueError("symlinks are not permitted")
            if src.is_dir():
                continue
            if not src.is_file():
                raise ValueError("unsupported file type")
            rel = src.relative_to(path) if path.is_dir() else Path(src.name)
            if any(p.startswith(".") for p in rel.parts):
                raise ValueError("hidden files are not permitted")
            count += 1
            if count > 10000 or src.stat().st_size > limit - total:
                raise ValueError("artifact exceeds approved size or file count")
            target = dest / rel
            target.parent.mkdir(exist_ok=True, parents=True)
            with src.open("rb") as f, target.open("xb") as out:
                while chunk := f.read(65536):
                    total += len(chunk)
                    if total > limit:
                        raise ValueError("artifact exceeds approved size")
                    out.write(chunk)
    return count, total


def main(env):
    category = env["CATEGORY"]
    name = env["NAME"]
    if not name or "\n" in name or "\r" in name or category == "cache":
        raise ValueError("invalid artifact name or category")
    days = min(int(env["DAYS"]), int(env["CEILING"]))
    if not 1 <= days <= 5:
        raise ValueError("invalid retention period")
    dest = Path(tempfile.mkdtemp(dir=env["RUNNER_TEMP"], prefix="gat-artifact-"))
    try:
        paths = [Path(p) for p in env["PATHS"].splitlines() if p.strip()]
        roots = [Path.cwd().resolve(), Path(env["RUNNER_TEMP"]).resolve()]
        for path in paths:
            if not any(path.resolve().is_relative_to(root) for root in roots):
                raise ValueError("artifact must be inside the workspace or runner temp")
        if env["MISSING"] == "ignore":
            paths = [p for p in paths if p.exists()]
        count, size = stage(paths, dest, int(env["MIB"]) * 1048576)
        if not count:
            if env["MISSING"] == "ignore":
                shutil.rmtree(dest)
                return
            raise ValueError("empty artifact")
        with open(env["GITHUB_OUTPUT"], "a") as output:
            print(f"path={dest}\ndays={days}", file=output)
        with open(env["GITHUB_STEP_SUMMARY"], "a") as summary:
            print(f"Approved {category} • {size} bytes • {days} day(s) • "
                  f"up to {size * days * 24 / 2**30:.4f} GiB-hours", file=summary)
    except Exception:
        shutil.rmtree(dest, ignore_errors=True)
        raise


if __name__ == "__main__":
    main(os.environ)
