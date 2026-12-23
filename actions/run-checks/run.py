"""Bounded, same-runner execution for independent, trusted commands."""

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


def run_check(path, argv, timeout):
    start = time.monotonic()
    with path.open("wb") as log:
        try:
            with subprocess.Popen(
                argv, stdout=log, stderr=subprocess.STDOUT, start_new_session=True
            ) as proc:
                try:
                    code = proc.wait(timeout=timeout)
                    result = "passed" if code == 0 else f"failed ({code})"
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    result = "timed out"
        except OSError as error:
            log.write(str(error).encode())
            result = "failed to start"
    return result, time.monotonic() - start


def main():
    checks = json.loads(os.environ["CHECKS"])
    workers = int(os.environ["CHECK_WORKERS"])
    timeout = int(os.environ["CHECK_TIMEOUT"])
    if not 1 <= workers <= 4 or timeout < 1:
        raise ValueError("Invalid worker count or timeout")
    if not isinstance(checks, dict) or not checks:
        raise ValueError("Expected a nonempty check map")
    for name, argv in checks.items():
        if not (re.fullmatch(r"[a-zA-Z0-9_-]+", name) and isinstance(argv, list)
                and argv and all(isinstance(arg, str) for arg in argv)):
            raise ValueError(f"Invalid check {name!r}")

    if hasattr(os, "sched_getaffinity"):
        workers = min(workers, len(os.sched_getaffinity(0)))
    start = time.monotonic()
    rows = ["| Check | Result | Seconds |", "|---|---|---:|"]
    failed = False
    with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(workers) as pool:
        jobs = {
            name: pool.submit(run_check, Path(tmp, name), argv, timeout)
            for name, argv in checks.items()
        }
        for name, job in jobs.items():
            result, seconds = job.result()
            failed |= result != "passed"
            rows.append(f"| {name} | {result} | {seconds:.2f} |")
            print(f"::group::{name} - {result} ({seconds:.2f}s)", flush=True)
            with Path(tmp, name).open("rb") as log:
                shutil.copyfileobj(log, sys.stdout.buffer)
            print("\n::endgroup::", flush=True)
    elapsed = time.monotonic() - start
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as summary:
        print(f"### Checks ({elapsed:.2f}s elapsed, up to {workers} workers)\n", file=summary)
        print(*rows, sep="\n", file=summary)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
