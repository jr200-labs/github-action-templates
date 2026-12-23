"""Publish drafts only when the tag and uploaded assets still match the build."""
import json
import os
import re
from urllib.parse import quote
from urllib.request import Request, urlopen


def request(path, body=None):
    endpoint = f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/{path}"
    headers = {
        "Authorization": f"Bearer {os.environ['RELEASE_TOKEN']}",
        "Content-Type": "application/json",
        "Accept": "application/vnd.github+json",
    }
    data = json.dumps(body).encode() if body else None
    with urlopen(Request(endpoint, data, headers, method="PATCH" if body else "GET"), timeout=60) as response:
        return json.load(response)


def promote(expected, assets):
    tag, sha, release_id = expected["tag_name"], expected["sha"], expected["release_id"]
    if not tag or not re.fullmatch("[0-9a-f]{40}", sha) or type(release_id) is not int or release_id <= 0:
        raise ValueError("Invalid release identity")
    path = f"releases/{release_id}"
    release = request(path)
    if release["id"] != release_id or release["tag_name"] != tag:
        raise ValueError(f"Release identity changed for {tag}")
    if request("commits/" + quote("refs/tags/" + tag, safe=""))["sha"] != sha:
        raise ValueError(f"Tag {tag} does not point to the built commit")
    uploaded = release["assets"]
    if any(asset["state"] != "uploaded" for asset in uploaded):
        raise ValueError(f"Incomplete uploads for {tag}")
    if assets != {} and (not assets or len(uploaded) != len(assets) or
                         {a["name"]: a["digest"] for a in uploaded} != assets):
        raise ValueError(f"Verified assets changed for {tag}")
    if release["draft"] is False:
        return  # A retry after a lost PATCH response.
    if release["draft"] is not True:
        raise ValueError(f"Unknown release state for {tag}")
    published = request(path, {"draft": False})
    if published["id"] != release_id or published["tag_name"] != tag or published["draft"] is not False:
        raise RuntimeError(f"Publication not confirmed for {tag}")
    print(f"Published {tag} at {sha}")


if __name__ == "__main__":
    for release in json.loads(os.environ["RELEASES"]):
        promote(release, json.loads(os.environ["EXPECTED_ASSETS"]))
