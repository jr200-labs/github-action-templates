"""Private release handoff. One TLS-only WSGI deployment per repository."""
import json
import os
import re
import sqlite3
import sys
from datetime import datetime, timezone
from functools import lru_cache

ISSUER = "https://token.actions.githubusercontent.com"
LIMIT = 128 * 1024 * 1024
TTL = 5 * 86400


@lru_cache(maxsize=1)
def keys():
    import jwt
    return jwt.PyJWKClient(ISSUER + "/.well-known/jwks", timeout=8)


def identity(header):
    import jwt
    if not header.startswith("Bearer "):
        raise PermissionError
    token = header[7:]
    try:
        return jwt.decode(token, keys().get_signing_key_from_jwt(token).key,
                          algorithms=["RS256"], issuer=ISSUER,
                          audience=os.environ["CANDIDATE_URL"],
                          options={"require": ["exp", "iat", "nbf"]})
    except jwt.PyJWTError as exc:
        raise PermissionError from exc


def authorize(claims, method, name):
    repo = os.environ["CANDIDATE_REPOSITORY"]
    run, attempt = claims["run_id"], claims["run_attempt"]
    if (claims["repository"] != repo or claims["repository_id"] != os.environ["CANDIDATE_REPOSITORY_ID"]
            or not re.fullmatch("[0-9a-f]{40}", claims["job_workflow_sha"])
            or claims["job_workflow_sha"] not in os.environ["CANDIDATE_WORKFLOW_SHAS"].split(",")
            or not re.fullmatch("[1-9][0-9]*", run) or not re.fullmatch("[1-9][0-9]*", attempt)):
        raise PermissionError
    caller = claims["workflow_ref"].partition("@")[0]
    workflow = claims["job_workflow_ref"].partition("@")[0]
    base = "jr200-labs/github-action-templates/.github/workflows/"
    branch = os.environ["CANDIDATE_BRANCH"]
    event = claims["event_name"]
    ref = claims.get("ref", "")
    actor = str(claims.get("actor_id", ""))
    def trusted(key):
        return actor.isdecimal() and actor in os.environ.get(key, "").split(",")

    # Replays require a reviewed tag-to-commit binding, even for an authorized operator.
    replay = (event == "workflow_dispatch" and ref.startswith("refs/tags/")
              and trusted("CANDIDATE_OPERATOR_IDS")
              and re.fullmatch("[0-9a-f]{40}", claims.get("sha", ""))
              and json.loads(os.getenv("CANDIDATE_REPLAY_TAGS", "{}")).get(ref[10:]) == claims["sha"])
    if event == "workflow_dispatch" and not (replay or
            (ref == "refs/heads/" + branch and trusted("CANDIDATE_OPERATOR_IDS"))):
        raise PermissionError
    if workflow == base + "build_macos_app.yaml":
        if event == "pull_request" and not (
                trusted("CANDIDATE_RELEASE_BOT_IDS") and claims.get("base_ref") == branch
                and re.fullmatch(r"refs/pull/[1-9][0-9]*/merge", ref)
                and claims.get("head_ref", "").startswith("release-please--branches--")):
            raise PermissionError
        if (caller != repo + "/.github/workflows/macos-app.yaml"
                or claims["event_name"] not in ("pull_request", "workflow_dispatch")
                or method != "PUT"
                or not re.fullmatch(f"macos-release-candidate-[a-f0-9]{{40}}-{run}-{attempt}", name)):
            raise PermissionError
        return
    if (workflow != base + "publish_macos_app.yaml"
            or caller not in (repo + "/.github/workflows/macos-app.yaml",
                              repo + "/.github/workflows/release-please.yaml")
            or claims["event_name"] not in ("push", "repository_dispatch", "workflow_dispatch")
            or (ref != "refs/heads/" + branch and not replay)):
        raise PermissionError
    if method == "GET" and re.fullmatch(r"(?:index/[a-f0-9]{40}|metadata/[1-9][0-9]*|data/[1-9][0-9]*)", name):
        return
    suffix = attempt if method == "PUT" else "[1-9][0-9]*"
    if not re.fullmatch(f"macos-(?:promoted|appcast)-[1-9][0-9]*-{run}-{suffix}", name):
        raise PermissionError


def metadata(row):
    key, name, created = row
    return dict(id=key, name=name, created_at=datetime.fromtimestamp(created, timezone.utc).isoformat(),
                expired=False, workflow_run=dict(id=int(name.split("-")[-2])))


def prune(db, now):
    db.execute("CREATE TABLE IF NOT EXISTS objects(id INTEGER PRIMARY KEY AUTOINCREMENT, "
               "name TEXT UNIQUE, created INTEGER, data BLOB)")
    db.execute("DELETE FROM objects WHERE created <= ?", (now - TTL,))


def transfer(db, method, name, stream, size, now):
    prune(db, now)
    if method == "PUT":
        if not 0 < size <= LIMIT:
            raise ValueError
        used = db.execute("SELECT COALESCE(SUM(length(data)),0) FROM objects").fetchone()[0]
        if used + size > 4 * 1024 ** 3:
            raise ValueError("private handoff capacity exceeded")
        data = stream.read(size)
        if len(data) != size:
            raise ValueError
        db.execute("INSERT INTO objects(name, created, data) VALUES (?, ?, ?)", (name, now, data))
        return b"{}"
    kind, _, value = name.partition("/")
    if kind == "index":
        rows = db.execute("SELECT id,name,created FROM objects WHERE name GLOB ? ORDER BY id DESC LIMIT 100",
                          ("macos-release-candidate-" + value + "-*",))
        return json.dumps([metadata(row) for row in rows]).encode()
    if kind in ("metadata", "data"):
        row = db.execute("SELECT id,name,created FROM objects WHERE id=? AND name GLOB 'macos-release-candidate-*'",
                         (value,)).fetchone()
        if not row:
            raise FileNotFoundError
        if kind == "metadata":
            return json.dumps(metadata(row)).encode()
        name = row[1]
    row = db.execute("SELECT data FROM objects WHERE name=?", (name,)).fetchone()
    if not row:
        raise FileNotFoundError
    return row[0]


def application(env, start_response):
    status, response = "200 OK", b""
    try:
        method, name = env["REQUEST_METHOD"], env["PATH_INFO"][1:]
        if env.get("wsgi.url_scheme") != "https" or method not in ("GET", "PUT"):
            raise PermissionError
        authorize(identity(env.get("HTTP_AUTHORIZATION", "")), method, name)
        with sqlite3.connect(os.environ["CANDIDATE_DATABASE"], timeout=15) as db:
            response = transfer(db, method, name, env["wsgi.input"], int(env.get("CONTENT_LENGTH") or 0),
                                int(datetime.now(timezone.utc).timestamp()))
    except (PermissionError, KeyError, TypeError):
        status = "403 Forbidden"
    except FileNotFoundError:
        status = "404 Not Found"
    except sqlite3.IntegrityError:
        status = "409 Conflict"
    except ValueError:
        status = "400 Bad Request"
    start_response(status, [("Cache-Control", "no-store"), ("Content-Type", "application/octet-stream")])
    return [response]


if __name__ == "__main__":
    if sys.argv[1:] != ["--prune"]:
        sys.exit("expected --prune")
    with sqlite3.connect(os.environ["CANDIDATE_DATABASE"], timeout=15) as db:
        prune(db, int(datetime.now(timezone.utc).timestamp()))
