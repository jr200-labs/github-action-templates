"""Execute Rust test targets from a successful Bazel build event stream."""
import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

TIMEOUT = {"SMALL": 60, "MEDIUM": 300, "LARGE": 900, "ENORMOUS": 3600}


def collect(events):
    tests = {}
    finished = False
    for line in events:
        event = json.loads(line)
        if "finished" in event:
            finished = event["finished"].get("overallSuccess") is True
        config = event.get("configured", {})
        if "testSize" not in config:
            continue
        label = event["id"]["targetConfigured"]["label"]
        if config["targetKind"] != "rust_test rule" or not label.startswith("//"):
            raise ValueError(f"Unsupported test runner for {label}")
        package, name = label[2:].split(":")
        path = Path.cwd() / "bazel-bin" / package / name
        root = Path(str(path) + ".runfiles").resolve()
        exe = root / "_main" / package / name
        if not exe.is_file() or not exe.samefile(path):
            raise ValueError(f"Missing test runfiles for {label}")
        tests[label] = (exe, root, TIMEOUT[config["testSize"]])
    if not finished:
        raise ValueError("Missing successful Bazel build completion")
    if not tests:
        raise ValueError("No Rust unit tests in build event stream")
    return tests


def run(item):
    label, (exe, root, timeout) = item
    with tempfile.TemporaryDirectory() as temp:
        env = dict(os.environ, TEST_TMPDIR=temp, TMPDIR=temp, TEST_WORKSPACE="_main",
                   TEST_TARGET=label, RUNFILES_DIR=str(root), TEST_SRCDIR=str(root),
                   TEST_BINARY=str(exe.relative_to(root / "_main")), RUST_TEST_THREADS="1")
        try:
            status = subprocess.run([exe], cwd=root / "_main", env=env, timeout=timeout,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        except subprocess.TimeoutExpired:
            print(f"TIMEOUT {label}", flush=True)
            return False
        print(f"{'FAIL' if status.returncode else 'PASS'} {label}", flush=True)
        if status.returncode:
            sys.stderr.buffer.write(status.stdout)
        return status.returncode == 0


if __name__ == "__main__":
    with open(sys.argv[1]) as stream:
        tests = collect(stream)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, tests.items()))
    print(f"{sum(results)}/{len(results)} Rust test targets passed")
    sys.exit(0 if all(results) else 1)
