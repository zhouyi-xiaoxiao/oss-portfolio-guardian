"""End-to-end ``sync`` runs against replayed responses, see gh_replay.py."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import tests  # noqa: F401
from oss_portfolio_guardian import github_client, links
from oss_portfolio_guardian.cli import main
from oss_portfolio_guardian.github_client import check_read_only
from oss_portfolio_guardian.links import Hop
from tests.gh_replay import API, REPO, ReplayGh, default_api

OFFLINE = "error connecting to api.github.com"


def fake_web(url, timeout):
    return Hop("dns", detail="host name not found") if "gone." in url else Hop("http", 200)


class SyncTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.state = []
        self.requested = []

    def memory_store(self, *args, **kwargs):
        """State kept in memory as JSON text; test_state_file_is_used covers the real file."""
        store = mock.MagicMock()
        store.load.side_effect = lambda: json.loads(self.state[-1]) if self.state else None
        store.save.side_effect = lambda value: self.state.append(json.dumps(value))
        return store

    def sync(self, replay, web=fake_web, args=("--json",), real_state=False, **config):
        path = self.folder / "config.json"
        values = {"owned_repositories": [REPO], "state_path": str(self.folder / "state.json"), "lock_path": str(self.folder / "lock")}
        values.update(config)
        path.write_text(json.dumps(values), encoding="utf-8")

        def fetch(url, timeout):
            self.requested.append(url)
            return web(url, timeout)

        out = io.StringIO()
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(github_client.subprocess, "run", replay))
            stack.enter_context(mock.patch.object(links, "fetch_once", fetch))
            stack.enter_context(contextlib.redirect_stdout(out))
            if not real_state:
                stack.enter_context(mock.patch("oss_portfolio_guardian.cli.StateStore", self.memory_store))
            self.assertEqual(main(["sync", "--config", str(path)] + list(args)), 0)
        return json.loads(out.getvalue()) if "--json" in args else out.getvalue()

    @staticmethod
    def checks(report, index=0):
        return {item["check"]: item for item in report["repositories"][index]["hygiene"]}

    def test_owned_repository_is_read_and_json_is_printed(self):
        report = self.sync(ReplayGh())
        repo = report["repositories"][0]
        self.assertEqual(repo["fetch_status"], "ok", repo["error"])
        self.assertEqual((repo["open_issues"], repo["open_prs"], repo["stars"], repo["forks"]), (3, 2, 1, 0))

    def test_state_file_is_used(self):
        self.sync(ReplayGh(), real_state=True)
        saved = json.loads((self.folder / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["repositories"][0]["open_issues"], 3)
        report = self.sync(ReplayGh(fail=OFFLINE), real_state=True)
        self.assertEqual(report["repositories"][0]["open_issues"], 3)

    def test_every_check_on_replayed_data(self):
        checks = self.checks(self.sync(ReplayGh(), github_user="example-user"))
        status = {name: item["status"] for name, item in checks.items()}
        self.assertEqual(status, {
            "ci": "problem", "disabled_workflows": "problem", "homepage": "ok", "secret_scanning": "ok",
            "unanswered": "problem", "license": "problem", "readme_links": "problem", "release": "problem",
            "bot_commits": "problem"})
        self.assertIn("at least 20 failures in a row (workflow is disabled)", checks["ci"]["detail"])
        self.assertEqual(checks["unanswered"]["items"], ["#8"])
        self.assertEqual(checks["readme_links"]["items"], ["docs/lost.md", "https://gone.example-user.dev/page"])
        self.assertIn("91 of the last 100", checks["bot_commits"]["detail"])

    def test_each_url_is_requested_once(self):
        self.sync(ReplayGh(), owned_repositories=[REPO, "example-user/second"])
        self.assertEqual(len(self.requested), len(set(self.requested)))
        self.assertEqual(self.requested.count("https://demo-tool.example-user.dev/"), 1)

    def test_all_commands_are_reads(self):
        replay = ReplayGh()
        self.sync(replay, owned_user="example-user", repositories=["example-org/lib"], github_user="example-user")
        self.assertGreater(len(replay.commands), 10)
        for args in replay.commands:
            check_read_only(args)

    def test_offline_keeps_the_last_numbers_and_says_so(self):
        first = self.sync(ReplayGh())
        report = self.sync(ReplayGh(fail=OFFLINE), web=lambda url, timeout: Hop("dns"))
        repo = report["repositories"][0]
        self.assertEqual((repo["open_issues"], repo["stars"], repo["fetch_status"]), (3, 1, "stale_error"))
        self.assertEqual(repo["fetched_at"], first["repositories"][0]["fetched_at"])
        for item in repo["hygiene"]:
            self.assertEqual(item["status"], "unreadable", item)
            self.assertTrue(item["last_status"])
        self.assertEqual(report["events"], [])
        text = self.sync(ReplayGh(fail=OFFLINE), args=())
        self.assertIn("stale_error, counts from", text)
        self.assertIn("Some data could not be read", text)
        self.assertIn("Last result,", text)
        self.assertIn("None found in this run, but some checks could not be read", text)
        # The problems are old news when the network is back.
        self.assertEqual(self.sync(ReplayGh())["events"], [])

    def test_rate_limit_in_the_middle(self):
        self.sync(ReplayGh())
        api = default_api()
        api[API + "/actions/workflows?per_page=100"] = "gh: API rate limit exceeded (HTTP 403)"
        with mock.patch("oss_portfolio_guardian.analyzer.WORKERS", 1):
            checks = self.checks(self.sync(ReplayGh(api)))
        for name in ("ci", "disabled_workflows", "secret_scanning", "readme_links", "release", "bot_commits"):
            self.assertEqual(checks[name]["status"], "unreadable", name)
            self.assertTrue(checks[name]["last_status"], name)

    def test_never_read_repository_shows_unknown_not_zero(self):
        text = self.sync(ReplayGh(fail=OFFLINE), args=())
        self.assertIn("| unknown | unknown | unknown | unknown | stale_error, never read |", text)

    def test_owned_user_lists_public_sources_only(self):
        report = self.sync(ReplayGh(), owned_repositories=[], owned_user="example-user")
        self.assertEqual([item["repo"] for item in report["repositories"]], ["example-user/demo-tool", "example-user/old-tool"])
        self.assertEqual(report["fetch_status"]["owned_user:example-user"], "ok")

    def test_owned_user_reads_all_pages(self):
        api = default_api()
        base = "users/example-user/repos?type=owner&sort=full_name&per_page=100&page=%d"
        row = {"fork": False, "private": False}
        api[base % 1] = [dict(row, full_name="example-user/r%03d" % n) for n in range(100)]
        api[base % 2] = [dict(row, full_name="example-user/r100"), dict(row, full_name="example-user/hidden", private=True)]
        off = {name: False for name in self.checks(self.sync(ReplayGh()))}
        report = self.sync(ReplayGh(api), owned_repositories=[], owned_user="example-user", max_repositories=200, hygiene=off)
        self.assertEqual(len(report["repositories"]), 101)
        report = self.sync(ReplayGh(api), owned_repositories=[], owned_user="example-user", max_repositories=50, hygiene=off)
        self.assertEqual(len(report["repositories"]), 50)
        self.assertEqual(report["fetch_status"]["owned_repositories"], "truncated")

    def test_owned_user_offline_keeps_the_list(self):
        self.sync(ReplayGh(), owned_repositories=[], owned_user="example-user")
        report = self.sync(ReplayGh(fail=OFFLINE), owned_repositories=[], owned_user="example-user")
        self.assertEqual(len(report["repositories"]), 2)
        self.assertEqual(report["fetch_status"]["owned_user:example-user"], "stale_error")

    def test_call_limit_is_reported_not_hidden(self):
        with mock.patch("oss_portfolio_guardian.analyzer.WORKERS", 1):
            report = self.sync(ReplayGh(), owned_repositories=[REPO, "example-user/second"], max_api_calls=5)
        self.assertEqual(report["api_calls"], 5)
        self.assertEqual(report["repositories"][1]["fetch_status"], "stale_error")
        self.assertIn("limit of 5 GitHub calls", report["repositories"][1]["error"])

    def test_pull_request_limit_is_reported_not_hidden(self):
        class WithPullRequests(ReplayGh):
            def __call__(self, command, **kwargs):
                result = super().__call__(command, **kwargs)
                args = list(command[1:])
                if args[:2] != ["pr", "list"] or result.returncode:
                    return result
                fields = args[args.index("--json") + 1].split(",")
                rows = [dict(dict.fromkeys(fields), number=n, title="t", state="OPEN") for n in (1, 2)]
                return self._done(command, 0, json.dumps(rows[:int(args[args.index("--limit") + 1])]), "")

        settings = {"owned_repositories": [], "repositories": ["example-org/a", "example-org/b"], "github_user": "example-user"}
        for limit, shown, status in ((1, 1, "truncated"), (2, 2, "truncated"), (3, 3, "truncated"), (4, 4, "ok"), (5, 4, "ok")):
            report = self.sync(WithPullRequests(), max_prs=limit, **settings)
            self.assertEqual((len(report["prs"]), report["fetch_status"]["pull_requests"]), (shown, status), limit)
            self.assertEqual("max_prs" in report["fetch_errors"].get("pull_requests", ""), status == "truncated", limit)
        text = self.sync(WithPullRequests(), args=(), max_prs=2, **settings)
        self.assertIn("Only the first 2 open pull requests are listed", text)

    def test_every_check_can_be_switched_off(self):
        names = list(self.checks(self.sync(ReplayGh())))
        for name in names:
            report = self.sync(ReplayGh(), hygiene={name: False})
            self.assertEqual(set(self.checks(report)), set(names) - {name})
        replay = ReplayGh()
        self.requested.clear()
        self.sync(replay, hygiene={name: False for name in names})
        self.assertEqual([args[0] for args in replay.commands], ["repo"])
        self.assertEqual(self.requested, [])

    def test_old_state_with_false_zeros(self):
        old = {"generated_at": "2026-12-14T00:00:00Z", "version": 1, "repositories": [
            {"repo": REPO, "open_issues": 0, "open_prs": 0, "stars": 0, "forks": 0,
             "fetched_at": "2026-12-14T00:00:00Z", "fetch_status": "stale_error"}]}
        self.state.append(json.dumps(old))
        kinds = [event["kind"] for event in self.sync(ReplayGh())["events"]]
        self.assertFalse([kind for kind in kinds if kind.endswith("_DELTA")])


if __name__ == "__main__":
    unittest.main()
