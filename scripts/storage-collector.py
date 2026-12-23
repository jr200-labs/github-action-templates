"""Private WSGI endpoint. Mount behind TLS with one isolated instance per org."""
import hmac
import json
import os
import sqlite3
import subprocess
from datetime import datetime
from pathlib import Path


def accept(body):
    owner = os.environ["STORAGE_OWNER"]
    with sqlite3.connect(os.environ["STORAGE_DATABASE"], timeout=15) as db:
        db.execute("CREATE TABLE IF NOT EXISTS reports(observed TEXT PRIMARY KEY, body BLOB)")
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT body FROM reports ORDER BY observed DESC LIMIT 1").fetchone()
        prior = json.loads(row[0])["state"] if row else {}
        if prior and prior["organization"] != owner:
            raise ValueError("wrong database")
        if body is None:
            return json.dumps(prior).encode()
        report = json.loads(body)
        state = report["state"]
        observed = report["observed"]
        if (owner != report["organization"] or owner != state["organization"]
                or state["observed"] != observed or datetime.fromisoformat(observed).utcoffset() is None):
            raise ValueError("wrong report")
        if row and row[0] == body:
            return b"{}"
        if prior and observed <= prior["observed"]:
            raise ValueError("stale report")
        db.execute("INSERT INTO reports VALUES (?, ?)", (observed, body))
        if report["daily"] or report["notify"]:
            # Advance the cursor only after the operator's delivery adapter succeeds.
            command = Path(os.environ["STORAGE_NOTIFY"])
            if not command.is_absolute():
                raise ValueError("expected absolute notification command")
            subprocess.run([str(command)], input=body, timeout=10, check=True,
                           env={"PATH": "/usr/bin:/bin"}, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
        return b"{}"


def application(env, start_response):
    def respond(status, body=b"{}"):
        start_response(status, [("Content-Type", "application/json"), ("Cache-Control", "no-store")])
        return [body]

    token = os.environ.get("STORAGE_AUDIT_TOKEN", "")
    if (not token or env.get("wsgi.url_scheme") != "https"
            or env["PATH_INFO"] != "/" + os.environ["STORAGE_OWNER"]
            or not hmac.compare_digest(env.get("HTTP_AUTHORIZATION", "").encode(),
                                       ("Bearer " + token).encode())):
        return respond("403 Forbidden")
    try:
        body = None
        if env["REQUEST_METHOD"] == "POST":
            length = int(env.get("CONTENT_LENGTH") or 0)
            if not 0 < length <= 16 * 1024 * 1024:
                return respond("413 Content Too Large")
            body = env["wsgi.input"].read(length)
        elif env["REQUEST_METHOD"] != "GET":
            return respond("405 Method Not Allowed")
        return respond("200 OK", accept(body))
    except (ValueError, TypeError, KeyError, OSError, sqlite3.Error, subprocess.SubprocessError):
        return respond("503 Service Unavailable")
