"""Transfer bounded flat bundles to an immutable, job-authenticated private store."""
import io
import json
import os
from pathlib import Path
import re
import shutil
import urllib.parse
import urllib.request
import zipfile

LIMIT = 128 * 1024 * 1024


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def request(path, data=None):
    base = os.environ["PRIVATE_CANDIDATE_URL"]
    parts = urllib.parse.urlsplit(base)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.query or parts.fragment:
        raise ValueError("invalid private service")
    opener = urllib.request.build_opener(NoRedirect)
    oidc = os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"]
    query = urllib.parse.urlencode({"audience": base})
    token = urllib.request.Request(oidc + ("&" if "?" in oidc else "?") + query,
        headers={"Authorization": "Bearer " + os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]})
    with opener.open(token, timeout=15) as response:
        bearer = json.load(response)["value"]
    req = urllib.request.Request(base.rstrip("/") + "/" + path, data=data,
        method="GET" if data is None else "PUT", headers={"Authorization": "Bearer " + bearer,
                                                         "Content-Type": "application/octet-stream"})
    with opener.open(req, timeout=120) as response:
        raw = response.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError("oversized private response")
    return raw


def pack(paths):
    buf = io.BytesIO()
    total = 0
    with zipfile.ZipFile(buf, "w") as bundle:
        for path in paths:
            if path.is_symlink() or not path.is_file():
                raise ValueError("private bundle requires regular files")
            total += path.stat().st_size
            if total > LIMIT:
                raise ValueError("private bundle too large")
            bundle.write(path, path.name)
    if buf.tell() > LIMIT:
        raise ValueError("private bundle too large")
    return buf.getvalue()


def unpack(data, root):
    root.mkdir(mode=0o700)
    with zipfile.ZipFile(io.BytesIO(data)) as bundle:
        if not 1 <= len(bundle.infolist()) <= 4 or sum(i.file_size for i in bundle.infolist()) > LIMIT:
            raise ValueError("invalid private bundle size")
        for item in bundle.infolist():
            if item.compress_type != zipfile.ZIP_STORED or not re.fullmatch("[A-Za-z0-9][A-Za-z0-9._-]*", item.filename):
                raise ValueError("invalid private file")
            with bundle.open(item) as src, (root / item.filename).open("xb") as target:
                shutil.copyfileobj(src, target)


if __name__ == "__main__":
    name = os.environ["BUNDLE_NAME"]
    temp = Path(os.environ["RUNNER_TEMP"])
    paths = os.environ.get("BUNDLE_PATHS", "")
    if paths:
        files = []
        for entry in paths.splitlines():
            path = Path(entry)
            if not path.resolve().is_relative_to(temp.resolve()) or path.is_symlink():
                raise ValueError("invalid private path")
            files.extend(path.iterdir() if path.is_dir() else [path])
        request(name, pack(files))
    else:
        unpack(request(name), Path(os.environ["BUNDLE_DESTINATION"]))
