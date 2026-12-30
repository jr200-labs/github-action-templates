import copy
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location(
    "retry", Path(__file__).with_name("prepare-renovate-outage-retry.py")
)
retry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(retry)


class OutageRetryTest(unittest.TestCase):
    def setUp(self):
        self.package = "example.org/tool"
        self.problems = [{
            "level": 40,
            "msg": "Host error",
            "hostType": "example-registry",
            "packageName": self.package,
            "err": {"options": {"method": "GET"}, "response": {"statusCode": 503}},
        }]
        self.report = {"problems": [], "repositories": {"example/repo": {"problems": self.problems}}}

    def classify(self):
        return retry.deferred_packages(self.report, "example/repo")

    def test_defers_only_exact_failed_package_and_keeps_existing_config(self):
        problem = copy.deepcopy(self.problems[0])
        problem.update(msg="Error fetching from url", datasource="example-registry", packageName="other")
        self.problems.insert(0, problem)
        self.assertEqual(self.classify(), {("example-registry", self.package), ("example-registry", "other")})
        existing = {"packageRules": [{"matchPackageNames": ["retained"], "enabled": True}]}
        config = retry.retry_config(existing, self.classify())
        self.assertFalse(config["pruneStaleBranches"])
        self.assertEqual(config["packageRules"][0], existing["packageRules"][0])
        self.assertEqual(config["packageRules"][1], {
            "matchDatasources": ["example-registry"],
            "matchPackageNames": [r"/^example\.org\/tool$/"],
            "enabled": False,
        })

    def test_authentication_and_other_client_errors_are_not_outages(self):
        response = self.problems[0]["err"]["response"]
        for code in (401, 403, 404, 429):
            with self.subTest(code=code):
                response["statusCode"] = code
                self.assertEqual(self.classify(), set())

    def test_does_not_retry_when_there_is_an_unrelated_report_problem(self):
        for problems in (self.problems, self.report["problems"]):
            problems.append({"level": 40, "msg": "Cannot access vulnerability alerts"})
            self.assertEqual(self.classify(), set())
            problems.pop()

    def test_requires_a_package_specific_read_that_aborted_the_scan(self):
        problem = self.problems[0]
        for field, value in (("msg", "Error fetching from url"), ("packageName", None), ("level", 50)):
            with self.subTest(field=field):
                old = problem[field]
                problem[field] = value
                self.assertEqual(self.classify(), set())
                problem[field] = old
        problem["err"]["options"]["method"] = "PUT"
        self.assertEqual(self.classify(), set())


if __name__ == "__main__":
    unittest.main()
