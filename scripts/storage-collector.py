"""Per-organization WSGI receiver and durable worker. Run behind HTTPS."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import runpy
import sqlite3
import subprocess
import sys
import time

audit = runpy.run_path(str(Path(__file__).resolve().parents[1] / "actions/audit-storage/audit.py"))


@contextmanager
def database():
    db = sqlite3.connect(os.environ["STORAGE_DATABASE"], timeout=15)
    try:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS reports(observed TEXT PRIMARY KEY, body BLOB)")
            db.execute("CREATE TABLE IF NOT EXISTS queue(kind TEXT, key TEXT, body BLOB, due INTEGER, created INTEGER, "
                       "PRIMARY KEY(kind,key))")
            db.execute("CREATE TABLE IF NOT EXISTS health(name TEXT PRIMARY KEY, updated INTEGER)")
            db.execute("BEGIN IMMEDIATE")
            yield db
    finally:
        db.close()


def latest(db):
    row = db.execute("SELECT body FROM reports ORDER BY observed DESC LIMIT 1").fetchone()
    previous = json.loads(row[0]) if row else {}
    if previous and previous["organization"] != os.environ["STORAGE_OWNER"]:
        raise ValueError("wrong database")
    return previous


def record(db, report):
    key = report["observed"]
    db.execute("INSERT INTO reports VALUES (?, ?)", (key, json.dumps(report).encode()))
    # Keep retries independently of the inventory window. Bound each notification.
    fresh = report["notify"]
    for offset in range(0, max(int(report["daily"]), len(fresh)), 12):
        notice = dict(report, daily=report["daily"] and offset == 0, notify=fresh[offset:offset+12])
        notice["delivery_id"] = f"{report['organization']}/{key}/{offset}"
        notice.pop("state")
        notice["rows"] = [{} for _ in report["rows"]]
        db.execute("INSERT INTO queue VALUES ('notify',?,?,0,?)",
                   (f"{key}/{offset:08}", json.dumps(notice).encode(), int(time.time())))
    if not report.get("partial"):
        db.execute("INSERT OR REPLACE INTO health VALUES ('inventory', ?)", (int(time.time()),))
    db.execute("DELETE FROM reports WHERE julianday(observed) < julianday(?) - 62", (key,))


def accept(body):
    owner = os.environ["STORAGE_OWNER"]
    with database() as db:
        previous = latest(db)
        prior = previous.get("state", {})
        if body is None:
            return json.dumps(prior).encode()
        report = json.loads(body)
        state = report["state"]
        observed = report["observed"]
        if (owner != report["organization"] or owner != state["organization"]
                or state["observed"] != observed or datetime.fromisoformat(observed).utcoffset() is None):
            raise ValueError("wrong report")
        if prior and observed == prior["observed"] and previous == report:
            return b"{}"
        if prior and observed <= prior["observed"]:
            raise ValueError("stale report")
        # A webhook may have arrived between the scheduler's GET and POST.
        if prior and report.get("base") != prior["observed"]:
            raise ValueError("refresh history and retry")
        record(db, report)
    return b"{}"


def webhook(env, body):
    secret = os.environ.get("STORAGE_WEBHOOK_SECRET", "")
    signature = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    if not secret or not hmac.compare_digest(signature, env.get("HTTP_X_HUB_SIGNATURE_256", "")):
        raise PermissionError
    event = env.get("HTTP_X_GITHUB_EVENT")
    payload = json.loads(body)
    if event not in ("workflow_run", "workflow_job") or payload.get("action") != "completed":
        return
    repo = payload["repository"]
    name = repo["full_name"]
    if not re.fullmatch(re.escape(os.environ["STORAGE_OWNER"]) + r"/[a-zA-Z0-9_.-]+", name):
        raise PermissionError
    # Coalesce bursts of completed jobs. Never execute workflow code or follow payload URLs.
    with database() as db:
        db.execute("INSERT INTO queue VALUES ('scan',?,?,0,?) ON CONFLICT(kind,key) "
                   "DO UPDATE SET body=excluded.body,due=0",
                   (name, json.dumps({k: repo[k] for k in ("full_name", "private", "default_branch")}), int(time.time())))


def scan(repo):
    os.environ["AUDIT_TOKEN"] = Path(os.environ["STORAGE_READ_TOKEN_FILE"]).read_text().strip()
    row = audit["inventory"](repo)
    # Preserve observed artifacts even if a separate cache or policy request failed.
    with database() as db:
        previous = latest(db)
        prior = previous.get("state", {})
        now = datetime.now(timezone.utc)
        result = audit["report"](os.environ["STORAGE_OWNER"], [row], prior, now,
                                 previous.get("quota_mib", 0), [], partial=True)
        record(db, result)
    if row["errors"]:
        raise ValueError("incomplete event scan")


def work(kind):
    with database() as db:
        row = db.execute("SELECT key,body FROM queue WHERE kind=? AND due<=? ORDER BY due,key LIMIT 1",
                         (kind, int(time.time()))).fetchone()
        if not row:
            return False
        key, body = row
        lease = int(time.time()) + 60
        db.execute("UPDATE queue SET due=? WHERE kind=? AND key=?", (lease, kind, key))
    if kind == "scan":
        scan(json.loads(body))
    else:
        command = Path(os.environ["STORAGE_NOTIFY"])
        if not command.is_absolute():
            raise ValueError("expected absolute notification command")
        subprocess.run([str(command)], input=body, timeout=10, check=True,
                       env={"PATH": "/usr/bin:/bin"}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with database() as db:
        db.execute("DELETE FROM queue WHERE kind=? AND key=? AND due=?", (kind, key, lease))
    return True


def heartbeat():
    with database() as db:
        db.execute("INSERT OR REPLACE INTO health VALUES ('worker', ?)", (int(time.time()),))


def healthy():
    with database() as db:
        stamps = dict(db.execute("SELECT name, updated FROM health"))
        now = int(time.time())
        pending = db.execute("SELECT count(*) FROM queue WHERE created < ?", (now - 300,)).fetchone()[0]
        return (now - stamps.get("worker", 0) < 120 and
                now - stamps.get("inventory", 0) < 7 * 3600 and not pending)


def application(env, start_response):
    def respond(status, body=b"{}"):
        start_response(status, [("Content-Type", "application/json"), ("Cache-Control", "no-store")])
        return [body]

    owner = os.environ["STORAGE_OWNER"]
    if env.get("wsgi.url_scheme") != "https":
        return respond("403 Forbidden")
    try:
        path = env["PATH_INFO"]
        token = os.environ.get("STORAGE_AUDIT_TOKEN", "")
        hook = path == "/" + owner + "/events"
        if not hook and (path != "/" + owner or not token or not hmac.compare_digest(
                env.get("HTTP_AUTHORIZATION", "").encode(), ("Bearer " + token).encode())):
            raise PermissionError
        body = None
        if env["REQUEST_METHOD"] == "POST":
            length = int(env.get("CONTENT_LENGTH") or 0)
            if not 0 < length <= 16 * 1024 * 1024:
                return respond("413 Content Too Large")
            body = env["wsgi.input"].read(length)
            if hook:
                webhook(env, body)
                return respond("202 Accepted")
        elif env["REQUEST_METHOD"] != "GET" or hook:
            return respond("405 Method Not Allowed")
        return respond("200 OK", accept(body))
    except PermissionError:
        return respond("403 Forbidden")
    except (ValueError, TypeError, KeyError, OSError, sqlite3.Error):
        return respond("503 Service Unavailable")


if __name__ == "__main__":
    if sys.argv[1:] == ["--health"]:
        sys.exit(0 if healthy() else 1)
    if sys.argv[1:] != ["--worker"]:
        sys.exit("expected --worker or --health")
    while True:
        heartbeat()
        busy = False
        for kind in ("notify", "scan"):
            try:
                busy |= work(kind)
            except Exception as exc:
                print(kind, type(exc).__name__, "retry pending", file=sys.stderr, flush=True)
        if not busy:
            time.sleep(2)
