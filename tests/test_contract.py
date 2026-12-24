"""Checks against recorded behaviour of the real GitHub CLI."""
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest import mock

import tests  # noqa: F401  (adds src to sys.path)
from oss_portfolio_guardian import github_client
from oss_portfolio_guardian.github_client import GhCliClient, GitHubClientError, check_read_only, parse_repository
from tests.gh_replay import FIXTURES, REPO, ReplayGh, fixture, gh_fields

ROOT = Path(__file__).resolve().parents[1]


class FieldContractTests(unittest.TestCase):
    def test_recorded_lists_are_complete(self):
        self.assertIn("pullRequests", gh_fields("gh_fields_repo_view.txt"))
        self.assertNotIn("openIssues", gh_fields("gh_fields_repo_view.txt"))
        self.assertGreater(len(gh_fields("gh_fields_repo_view.txt")), 50)
        self.assertIn("statusCheckRollup", gh_fields("gh_fields_pr_list.txt"))

    def test_requested_fields_exist_in_gh(self):
        self.assertEqual(set(github_client.REPO_VIEW_FIELDS) - set(gh_fields("gh_fields_repo_view.txt")), set())
        self.assertEqual(set(github_client.PR_LIST_FIELDS) - set(gh_fields("gh_fields_pr_list.txt")), set())

    @unittest.skipUnless(shutil.which("gh"), "gh is not installed")
    def test_requested_fields_exist_in_installed_gh(self):
        # gh rejects the unknown field before it opens a connection; the proxy address makes sure of it.
        env = dict(os.environ, GH_TOKEN="none", HTTPS_PROXY="http://127.0.0.1:9", GH_NO_UPDATE_NOTIFIER="1")
        for command, fields in ((["repo", "view", "a/b"], github_client.REPO_VIEW_FIELDS),
                                (["pr", "list", "--repo", "a/b"], github_client.PR_LIST_FIELDS)):
            result = subprocess.run(["gh"] + command + ["--json", "bogus"], capture_output=True, text=True, env=env, timeout=60)
            available = re.findall(r"^\s+(\w+)$", result.stderr, re.M)
            if not available:
                self.skipTest("this gh version printed no field list")
            self.assertEqual(set(fields) - set(available), set())


class ClientTests(unittest.TestCase):
    def run_with(self, replay):
        patcher = mock.patch.object(github_client.subprocess, "run", replay)
        patcher.start()
        self.addCleanup(patcher.stop)
        return GhCliClient()

    def test_recorded_repository_is_read(self):
        data = self.run_with(ReplayGh()).fetch_repository(REPO)
        self.assertEqual((data["open_issues"], data["open_prs"], data["stars"]), (3, 2, 1))

    def test_missing_count_is_an_error_not_zero(self):
        for field in ("issues", "pullRequests", "stargazerCount", "licenseInfo", "homepageUrl"):
            view = fixture("repo_view.json")
            del view[field]
            with self.assertRaises(GitHubClientError):
                parse_repository(view)
        for field, value in (("licenseInfo", "mit"), ("licenseInfo", {}), ("latestRelease", {}), ("defaultBranchRef", None), ("isArchived", None)):
            with self.assertRaises(GitHubClientError, msg=field):
                parse_repository(dict(fixture("repo_view.json"), **{field: value}))
        for bad in ({}, [], None, dict(fixture("repo_view.json"), issues={}), dict(fixture("repo_view.json"), stargazerCount=None)):
            with self.assertRaises(GitHubClientError):
                parse_repository(bad)

    def test_incomplete_pull_request_is_an_error(self):
        rows = [{"number": 1, "title": "x"}]
        client = GhCliClient()
        with mock.patch.object(client, "_run_json", return_value=rows), self.assertRaises(GitHubClientError):
            client.fetch_pull_requests([REPO], "example-user")

    def test_call_limit(self):
        replay = ReplayGh()
        client = self.run_with(replay)
        client.max_calls = 2
        client.fetch_repository(REPO)
        client.fetch_repository(REPO)
        with self.assertRaisesRegex(GitHubClientError, "limit of 2"):
            client.fetch_repository(REPO)
        self.assertEqual(len(replay.commands), 2)

    def test_rate_limit_and_bad_login_stop_the_run(self):
        for message in ("gh: API rate limit exceeded for user ID 1. (HTTP 403)", "gh: Too many requests (HTTP 429)",
                        "gh: Bad credentials (HTTP 401)"):
            replay = ReplayGh(fail=message)
            client = self.run_with(replay)
            for _ in range(5):
                with self.assertRaises(GitHubClientError):
                    client.get("repos/" + REPO)
            self.assertEqual(len(replay.commands), 1)

    def test_offline_stops_after_three_failures(self):
        replay = ReplayGh(fail='Get "https://api.github.com/repos/a/b": dial tcp: lookup api.github.com: no such host')
        client = self.run_with(replay)
        for _ in range(6):
            with self.assertRaises(GitHubClientError):
                client.get("repos/" + REPO)
        self.assertEqual(len(replay.commands), 3)

    def test_status_is_kept(self):
        with self.assertRaises(GitHubClientError) as caught:
            self.run_with(ReplayGh()).get("repos/%s/contents/none" % REPO)
        self.assertEqual(caught.exception.status, 404)


class ReadOnlyTests(unittest.TestCase):
    WRITES = (
        ["repo", "edit", "a/b"], ["repo", "delete", "a/b"], ["repo", "view"], ["repo", "view", "--web"],
        ["repo", "view", "a/b", "--web", "x"], ["pr", "comment", "1"], ["pr", "merge", "1"], ["pr", "list", "--web"],
        ["issue", "close", "1"], ["workflow", "enable", "1"], ["workflow", "run", "1"], ["release", "create", "v1"],
        ["api", "repos/a/b"], ["api", "--method", "POST", "repos/a/b/issues"], ["api", "--method", "PATCH", "repos/a/b"],
        ["api", "--method", "GET", "repos/a/b", "-f", "x=y"], ["api", "--method", "GET", "repos/a/b", "--input", "f"],
        ["api", "--method", "GET", "graphql"], ["api", "graphql"], ["api", "--method", "GET", "-XDELETE"],
        ["api", "--method", "GET", "https://example.org/x"], ["api", "--method", "GET", "repos/a/b/../../user"],
        ["api", "--method", "GET", "repos/a/b/contents/%2E%2e/x"], ["api", "--method", "GET", "repos/{owner}/{repo}"], ["secret", "list"], ["auth", "token"], [],
    )

    def test_everything_else_is_refused_before_a_process_starts(self):
        with mock.patch.object(github_client.subprocess, "run", side_effect=AssertionError("a process was started")):
            for args in self.WRITES:
                with self.assertRaises(ValueError, msg=args):
                    GhCliClient()._run_json(args)

    def test_only_one_place_starts_gh(self):
        source = "".join(path.read_text(encoding="utf-8") for path in (ROOT / "src").rglob("*.py"))
        self.assertEqual(len(re.findall(r"subprocess\.\w+\(", source)), 1)
        self.assertNotRegex(source, r"os\.(system|popen|exec|spawn)")
        self.assertEqual(re.findall(r'method="(\w+)"', source), ["GET"])
        self.assertNotRegex(source, r"Request\([^)]*data=")


if __name__ == "__main__":
    unittest.main()
