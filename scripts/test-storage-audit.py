import os
import hashlib
import hmac
import io
import json
import tempfile
import subprocess
import runpy
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

audit = runpy.run_path(str(Path(__file__).resolve().parents[1] / "actions/audit-storage/audit.py"))
now = datetime(2026, 12, 15, tzinfo=timezone.utc)
repo = dict(full_name="o/r", private=True, default_branch="main")
artifact = dict(id=12, name="docker-verified-x", expired=False, size_in_bytes=2**30,
                created_at=(now - timedelta(days=2)).isoformat(),
                expires_at=(now + timedelta(days=2)).isoformat(), workflow_run=dict(id=10))


class Audit(unittest.TestCase):
    def inventory(self, policy):
        def fake(path):
            if "cache/usage" in path:
                return {"active_caches_size_in_bytes": 0}
            return {"artifacts": [artifact, artifact, dict(artifact, id=13, expired=True)]}
        with patch.dict(os.environ, AUDIT_TOKEN="test"), \
                patch.dict(audit["inventory"].__globals__, github=fake), \
                patch.dict(audit["schema"], approved=lambda *a: policy):
            return audit["inventory"](repo)

    def test_default_denial_and_independent_caps(self):
        row = self.inventory({"artifacts": {"enabled": True}})
        self.assertEqual(len(row["artifacts"]), 1)
        self.assertEqual(row["artifacts"][0]["violations"], ["unapproved"])
        row = self.inventory({"docker-images": {"enabled": True, "retention-days": 1, "max-size-mib": 50}})
        self.assertEqual(row["artifacts"][0]["violations"], ["oversize", "retention"])

    def test_accrual_survives_deletion_without_double_counting(self):
        row = self.inventory({})
        report = audit["report"]
        first = report("o", [row], {}, now, 2048, [])
        self.assertEqual(first["accrued"], 48)
        self.assertEqual(first["projected"], 96)
        self.assertEqual(first["quota_gib_hours"], 1488)
        self.assertTrue(first["daily"] and first["notify"])
        again = report("o", [row], first["state"], now + timedelta(hours=6), 2048, [])
        self.assertEqual(again["accrued"], 54)
        self.assertFalse(again["notify"] or again["new"] or again["daily"])
        deleted = report("o", [], again["state"], now + timedelta(days=1), 2048, [])
        self.assertTrue(deleted["gaps"])
        self.assertEqual(deleted["accrued"], 54)
        self.assertEqual(deleted["projected"], 54)
        self.assertEqual(report("o", [], deleted["state"], now + timedelta(days=31), 2048, [])["accrued"], 0)

    def test_thresholds_and_projection(self):
        row = self.inventory({})
        for target in [50, 75, 90]:
            row["artifacts"][0]["bytes"] = int((target + 1) / 100 * 1488 / 48 * 2**30)
            result = audit["report"]("o", [row], {}, now, 2048, [])
            self.assertIn(f"estimated usage reached {target}%", result["alerts"])
            self.assertIn("projected quota exhaustion", result["alerts"])
        row["private"] = False
        self.assertEqual(audit["report"]("o", [row], {}, now, 2048, [])["accrued"], 0)

    def test_private_delivery_and_retry(self):
        collector = runpy.run_path(str(Path(__file__).with_name("storage-collector.py")))
        app = collector["application"]
        first = audit["report"]("o", [self.inventory({})], {}, now, 2048, [])

        def send(data=None, token="fixture"):
            payload = json.dumps(data).encode()
            env = {"wsgi.url_scheme": "https", "PATH_INFO": "/o", "HTTP_AUTHORIZATION": "Bearer " + token,
                   "REQUEST_METHOD": "POST" if data else "GET", "CONTENT_LENGTH": str(len(payload)),
                   "wsgi.input": io.BytesIO(payload)}
            status = []
            body = app(env, lambda code, headers: status.append(code))
            return int(status[0][:3]), json.loads(body[0])

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, STORAGE_OWNER="o",
                STORAGE_DATABASE=str(Path(tmp, "test.db")), STORAGE_AUDIT_TOKEN="fixture",
                STORAGE_NOTIFY="/example/adapter"), patch("subprocess.run") as delivery:
            self.assertEqual(send(token="wrong")[0], 403)
            delivery.side_effect = subprocess.CalledProcessError(1, "adapter")
            self.assertEqual(send(first)[0], 200)
            self.assertEqual(send(), (200, first["state"]))
            self.assertFalse(collector["healthy"]())
            collector["heartbeat"]()
            self.assertTrue(collector["healthy"]())
            with patch("time.time", return_value=100), self.assertRaises(subprocess.CalledProcessError):
                collector["work"]("notify")
            self.assertEqual(send(), (200, first["state"]))
            delivery.side_effect = None
            self.assertTrue(collector["work"]("notify"))
            self.assertFalse(collector["work"]("notify"))
            self.assertEqual(send(first)[0], 200)
            self.assertEqual(send(first)[0], 200)
            self.assertEqual(send(), (200, first["state"]))
            self.assertEqual(delivery.call_count, 2)
            self.assertEqual(json.loads(delivery.call_args.kwargs["input"])["notify"], first["notify"])

    def test_expiry_early_deletion_and_retirement(self):
        row = self.inventory({})
        row["artifacts"][0].update(created=(now - timedelta(hours=18)).isoformat(),
                                   expires=(now + timedelta(hours=6)).isoformat())
        report = audit["report"]
        first = report("o", [row], {}, now, 2048, [], expected={"o/hidden"})
        self.assertIn("o/hidden missing from inventory", first["gaps"])
        row["artifacts"] = []
        expired = report("o", [row], first["state"], now + timedelta(hours=6), 2048, [],
                         retired={"o/hidden"})
        self.assertEqual(expired["accrued"], 24)
        self.assertFalse(expired["gaps"])
        early = report("o", [row], first["state"], now + timedelta(hours=2), 2048, [])
        later = report("o", [row], early["state"], now + timedelta(hours=7), 2048, [])
        self.assertEqual((later["accrued"], later["uncertainty"]), (18, 2))
        with self.assertRaises(ValueError):
            report("o", [row], {}, now, 2048, [], retired={"o/r"})

    def test_transfer_categories_round_trip_without_guessing_custom_labels(self):
        schema = audit["schema"]
        for kind in schema["CATEGORIES"] | {"docker-images", "docker-build-records"}:
            stored = schema["artifact_name"](kind, "arbitrary-test.output")
            self.assertEqual(audit["category"](stored), kind)
        self.assertEqual(schema["artifact_name"]("docker-images", "docker-verified-x"), "docker-verified-x")
        self.assertEqual(audit["category"]("gat-v1-cache--name"), "unclassified")

    def test_signed_event_before_next_daily_scan(self):
        collector = runpy.run_path(str(Path(__file__).with_name("storage-collector.py")))
        event = json.dumps(dict(action="completed", repository=repo)).encode()
        env = {"HTTP_X_GITHUB_EVENT": "workflow_run"}
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, STORAGE_OWNER="o",
                STORAGE_DATABASE=str(Path(tmp, "test.db")), STORAGE_WEBHOOK_SECRET="fixture",
                STORAGE_READ_TOKEN_FILE=str(Path(tmp, "mock"))):
            Path(tmp, "mock").write_text("fixture")
            with self.assertRaises(PermissionError):
                collector["webhook"](env, event)
            env["HTTP_X_HUB_SIGNATURE_256"] = "sha256=" + hmac.new(b"fixture", event, hashlib.sha256).hexdigest()
            for _ in range(2):
                collector["webhook"](env, event)
            row = self.inventory({})
            other = dict(row, repository="o/other")
            prior = audit["report"]("o", [other], {}, now, 2048, [])
            with collector["database"]() as db:
                collector["record"](db, prior)
            with patch.dict(collector["audit"], inventory=lambda repo: row), patch.dict(
                    collector["scan"].__globals__, datetime=unittest.mock.Mock(now=lambda zone: now + timedelta(hours=1))):
                self.assertTrue(collector["work"]("scan"))
                self.assertFalse(collector["work"]("scan"))
            with collector["database"]() as db:
                result = collector["latest"](db)
                self.assertEqual(result["notify"], ["o/r/12 unapproved"])
                self.assertFalse(result["daily"] or result["gaps"])
                self.assertIn("o/other/12 unapproved", result["alerts"])
                self.assertEqual(db.execute("SELECT count(*) FROM queue WHERE kind='notify'").fetchone()[0], 2)

    def test_pagination_and_inaccessible_repos(self):
        pages = audit["pages"]
        with patch.dict(pages.__globals__, github=lambda p: [1] * (100 if p.endswith("page=1") else 1)):
            self.assertEqual(len(list(pages("/a?type=all"))), 101)
        with patch.dict(audit["collect"].__globals__, github=lambda p: [repo] if p.startswith("/orgs/") else {}), \
                patch.dict(audit["schema"], approved=lambda *a: {}), patch.dict(os.environ, AUDIT_TOKEN="test"):
            rows, warnings = audit["collect"]("o", 2)
        self.assertTrue(warnings)
        self.assertEqual(len(rows[0]["errors"]), 2)
        self.assertIsNone(rows[0]["cache_bytes"])


if __name__ == "__main__":
    unittest.main()
