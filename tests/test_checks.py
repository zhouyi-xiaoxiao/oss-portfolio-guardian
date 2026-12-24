"""Rules of the individual hygiene checks."""
import base64
import datetime as dt
import unittest

import tests  # noqa: F401
from oss_portfolio_guardian import hygiene
from oss_portfolio_guardian.config import HYGIENE_CHECKS, ConfigError, GuardianConfig
from oss_portfolio_guardian.github_client import FakeGitHubClient, GitHubClientError, parse_repository
from oss_portfolio_guardian.links import Hop, LinkChecker
from oss_portfolio_guardian.models import HygieneResult, RepoSnapshot
from oss_portfolio_guardian.renderer import render_markdown
from oss_portfolio_guardian.models import PortfolioSnapshot
from tests.gh_replay import API, REPO, default_api, fixture

NOW = dt.datetime(2026, 12, 24, tzinfo=dt.timezone.utc)
DENIED = GitHubClientError("Resource not accessible (HTTP 403)", 403)


def content(text, path="README.md"):
    return {"path": path, "encoding": "base64", "content": base64.b64encode(text.encode("utf-8")).decode("ascii")}


def run_of(conclusion, event="push", status="completed", day=20):
    return {"event": event, "status": status, "conclusion": conclusion, "created_at": "2026-12-%02dT00:00:00Z" % day}


class CheckTests(unittest.TestCase):
    def outcome(self, check, api=None, view=None, web=None, **config):
        values = {"hygiene": {name: name == check for name in HYGIENE_CHECKS}}
        values.update(config)
        data = parse_repository(dict(fixture("repo_view.json"), **(view or {})))
        client = FakeGitHubClient(api=dict(default_api(), **{API + key if not key.startswith("users/") else key: value for key, value in (api or {}).items()}))
        work = hygiene.read_repository(client, REPO, data, GuardianConfig.from_mapping(values), NOW)
        checker = LinkChecker(fetch=web or (lambda url, timeout: Hop("http", 200)))
        return hygiene.finish({REPO: work}, checker)[REPO][check]

    def ci(self, *runs, total=None):
        api = {"/actions/workflows?per_page=100": {"total_count": 1, "workflows": [
                   {"id": 5, "name": "t", "path": "t.yml", "state": "active"}]},
               "/actions/workflows/5/runs?branch=main&per_page=20": {"total_count": total or len(runs), "workflow_runs": list(runs)}}
        return self.outcome("ci", api)

    def test_denied_reads_are_never_ok(self):
        api = {key[len(API):]: DENIED for key in default_api() if key.startswith(API)}
        for check in HYGIENE_CHECKS:
            if check in ("homepage", "license"):
                continue
            self.assertEqual(self.outcome(check, api).status, "unreadable", check)

    def test_malformed_responses_are_never_ok(self):
        for bad in ({}, [], [{}], None, {"workflows": [{}], "total_count": 1}, "text"):
            api = {key[len(API):]: bad for key in default_api() if key.startswith(API)}
            for check in ("ci", "disabled_workflows", "secret_scanning", "unanswered", "readme_links", "release", "bot_commits"):
                self.assertNotEqual(self.outcome(check, api).status, "ok", (check, bad))

    def test_ci_uses_the_latest_conclusive_run(self):
        self.assertEqual(self.ci(run_of("success"), run_of("failure")).status, "ok")
        self.assertEqual(self.ci(run_of(None, status="in_progress"), run_of("cancelled"), run_of("failure"), run_of("success")).status, "problem")
        self.assertEqual(self.ci(run_of("startup_failure")).status, "problem")
        self.assertEqual(self.ci(run_of("failure", event="pull_request"), run_of("success")).status, "ok")
        self.assertEqual(self.ci(run_of("surprise")).status, "partial")
        self.assertEqual(self.ci(dict(run_of("success"), created_at=None)).status, "partial")
        self.assertEqual(self.ci().status, "not_applicable")
        self.assertEqual(self.ci(run_of("cancelled"), total=50).status, "partial")

    def test_workflow_without_a_result_is_named(self):
        path = "/actions/workflows/%d/runs?branch=main&per_page=20"
        workflows = {"total_count": 2, "workflows": [
            {"id": 101, "name": "tests", "path": "tests.yml", "state": "active"},
            {"id": 102, "name": "deploy", "path": "deploy.yml", "state": "active"}]}
        for silent in ([], [run_of("cancelled")], [run_of("skipped")], [run_of(None, status="in_progress")]):
            for conclusion, status in (("success", "ok"), ("failure", "problem"), ("surprise", "partial")):
                result = self.outcome("ci", {
                    "/actions/workflows?per_page=100": workflows,
                    path % 101: {"total_count": 1, "workflow_runs": [run_of(conclusion)]},
                    path % 102: {"total_count": len(silent), "workflow_runs": silent}})
                self.assertEqual(result.status, status)
                self.assertIn("no conclusive run on main: deploy", result.detail)
                self.assertEqual(list(result.items), ["tests.yml"] if status == "problem" else [])
        many = [{"id": 200 + n, "name": "job-%02d" % n, "path": "%d.yml" % n, "state": "active"} for n in range(12)]
        api = {path % item["id"]: {"total_count": 0, "workflow_runs": []} for item in many}
        api["/actions/workflows?per_page=100"] = {"total_count": len(many), "workflows": many}
        self.assertIn("job-11", self.outcome("ci", api).detail)
        self.assertNotIn("no conclusive run", self.ci(run_of("success")).detail)
        self.assertIn("no conclusive run on main: t", self.ci().detail)

    def test_workflow_without_a_result_is_in_the_report(self):
        for status in ("ok", "not_applicable"):
            entry = HygieneResult("ci", status, "no conclusive run on main: deploy", unjudged=["deploy"])
            repo = RepoSnapshot(repo=REPO, fetch_status="ok", hygiene=[entry])
            text = render_markdown(PortfolioSnapshot("2026-12-24T00:00:00Z", repositories=[repo]))
            self.assertIn("### No result to judge", text)
            self.assertIn("- `%s`: no conclusive run on main: deploy" % REPO, text)
            entry.unjudged = []
            text = render_markdown(PortfolioSnapshot("2026-12-24T00:00:00Z", repositories=[repo]))
            self.assertNotIn("### No result to judge", text)

    def test_one_unreadable_workflow_is_partial(self):
        result = self.outcome("ci", {"/actions/workflows/101/runs?branch=main&per_page=20": DENIED})
        self.assertEqual(result.status, "partial")
        self.assertIn("weekly-audit", result.detail)

    def test_damaged_run_does_not_hide_another_failure(self):
        damaged = {"total_count": 1, "workflow_runs": [{}]}
        result = self.outcome("ci", {"/actions/workflows/102/runs?branch=main&per_page=20": damaged})
        self.assertEqual(result.status, "problem")
        self.assertIn("not verified: site-pages", result.detail)

    def test_disabled_workflow_and_incomplete_list(self):
        self.assertIn("disabled_inactivity", self.outcome("disabled_workflows").detail)
        many = dict(fixture("workflows.json"), total_count=150)
        result = self.outcome("disabled_workflows", {"/actions/workflows?per_page=100": many})
        self.assertEqual(result.status, "problem")
        self.assertIn("of 150 workflows were returned", result.detail)

    def test_damaged_workflow_entry_does_not_hide_the_others(self):
        good = {"id": 101, "name": "good", "path": "good.yml", "state": "active"}
        off = {"id": 102, "name": "off", "path": "off.yml", "state": "disabled_manually"}
        for bad in ({"id": 103, "name": "bad", "path": "bad.yml"}, dict(good, state=None), dict(good, id=None), None):
            for check in ("ci", "disabled_workflows"):
                for entries, status in (([good, bad], "partial"), ([bad], "partial")):
                    api = {"/actions/workflows?per_page=100": {"total_count": len(entries), "workflows": entries},
                           "/actions/workflows/101/runs?branch=main&per_page=20": {"total_count": 1, "workflow_runs": [run_of("success")]}}
                    result = self.outcome(check, api)
                    self.assertEqual(result.status, status, (check, bad))
                    self.assertIn("damaged", result.detail)
            result = self.outcome("disabled_workflows", {"/actions/workflows?per_page=100": {"total_count": 2, "workflows": [bad, off]}})
            self.assertEqual((result.status, list(result.items)), ("problem", ["off.yml"]))

    def test_secret_scanning(self):
        self.assertEqual(self.outcome("secret_scanning", {"": {"security_and_analysis": {"secret_scanning": {"status": "disabled"}}}}).status, "problem")
        self.assertEqual(self.outcome("secret_scanning", {"": {"full_name": REPO}}).status, "unreadable")

    def test_license(self):
        self.assertEqual(self.outcome("license").status, "problem")
        self.assertEqual(self.outcome("license", view={"licenseInfo": {"key": "mit"}}).status, "ok")
        self.assertIn("not recognised", self.outcome("license", view={"licenseInfo": {"key": "other"}}).detail)

    def test_release(self):
        self.assertIn("1.2.0", self.outcome("release").detail)
        self.assertEqual(self.outcome("release", {"/tags?per_page=100": [{"name": "v1"}]}).status, "ok")
        self.assertEqual(self.outcome("release", view={"latestRelease": {"tagName": "v1.2.0"}}).detail, "latest release v1.2.0")
        self.assertEqual(self.outcome("release", {"/contents/pyproject.toml": DENIED}).status, "unreadable")
        self.assertEqual(self.outcome("release", {"/contents/pyproject.toml": content('[tool.x]\nversion = "1"')}).status, "not_applicable")

    def test_version_files(self):
        parsers = dict(hygiene.VERSION_FILES)
        self.assertEqual(parsers["package.json"]('{"version": "2.0.0"}'), "2.0.0")
        self.assertEqual(parsers["package.json"]('{"version": "2.0.0", "private": true}'), "")
        self.assertEqual(parsers["Cargo.toml"]('[package]\nversion = "0.3.0"\n[dependencies]\nversion = "9"'), "0.3.0")
        self.assertEqual(parsers["pyproject.toml"]('[project]\ndynamic = ["version"]\n[tool.setuptools.dynamic]\nversion = {attr = "a"}'), "")
        self.assertEqual(parsers["setup.py"]('setup(name="x", version="1.4")'), "1.4")
        self.assertEqual(parsers["setup.cfg"]("[metadata]\nversion = attr: a.b"), "")
        self.assertEqual(parsers["CITATION.cff"]('cff-version: 1.2.0\nversion: "0.5"'), "0.5")

    def test_bot_commits(self):
        self.assertEqual(self.outcome("bot_commits", bot_commit_ratio=0.95).status, "ok")
        person = {"author": None, "commit": {"author": {"name": "Someone"}}}
        script = {"author": None, "commit": {"author": {"name": "release[bot]"}}}
        path = "/commits?sha=main&per_page=100"
        self.assertEqual(self.outcome("bot_commits", {path: [person] * 30}).status, "ok")
        self.assertEqual(self.outcome("bot_commits", {path: [script] * 20 + [person] * 10}).status, "problem")
        self.assertEqual(self.outcome("bot_commits", {path: [script] * 5}).status, "not_applicable")
        self.assertEqual(self.outcome("bot_commits", {path: [{}] * 30}).status, "unreadable")
        self.assertEqual(self.outcome("bot_commits", {path: [{"author": None, "commit": {"author": None}}] * 30}).status, "unreadable")

    def test_unanswered(self):
        self.assertEqual(self.outcome("unanswered").items, ["#8"])
        self.assertEqual(self.outcome("unanswered", unanswered_days=60).status, "ok")
        # A new question after the maintainer's reply waits again.
        replies = default_api()[API + "/issues/7/comments?per_page=100&page=1"]
        question = {"user": {"login": "visitor", "type": "User"}, "author_association": "NONE", "created_at": "2026-10-04T00:00:00Z"}
        result = self.outcome("unanswered", {"/issues/7/comments?per_page=100&page=1": replies + [question]})
        self.assertEqual(sorted(result.items), ["#7", "#8"])
        self.assertIn("#7 has waited 81 days", result.detail)
        result = self.outcome("unanswered", {"/issues/7/comments?per_page=100&page=1": DENIED}, unanswered_days=60)
        self.assertEqual(result.status, "partial")

    def test_damaged_thread_does_not_hide_the_others(self):
        path = "/issues?state=open&per_page=100&page=1"
        rows = default_api()[API + path]
        visitor = {"number": 99, "comments": 0, "user": {"login": "visitor", "type": "User"}}
        for bad in (visitor, dict(visitor, created_at=None), dict(visitor, created_at="2026-01-01"),
                    {"created_at": "2026-01-01T00:00:00Z", "comments": 0}, None):
            result = self.outcome("unanswered", {path: rows + [bad]})
            self.assertEqual((result.status, list(result.items)), ("problem", ["#8"]), bad)
            self.assertIn("not verified", result.detail)
            self.assertEqual(self.outcome("unanswered", {path: rows + [bad]}, unanswered_days=60).status, "partial", bad)

    def test_damaged_reply_is_not_skipped(self):
        listing = "/issues?state=open&per_page=100&page=1"
        visitor = {"user": {"login": "visitor", "type": "User"}, "author_association": "NONE"}
        thread = dict(visitor, number=99, comments=1, created_at="2026-01-01T00:00:00Z")
        owner = {"user": {"login": "example-user", "type": "User"}, "author_association": "OWNER",
                 "created_at": "2026-01-02T00:00:00Z", "submitted_at": "2026-01-02T00:00:00Z", "state": "COMMENTED"}
        view = {"issues": {"totalCount": 1}, "pullRequests": {"totalCount": 0}}

        def status(row, item, path):
            return self.outcome("unanswered", {listing: [item], path + "?per_page=100&page=1": [owner, row]}, view).status

        for bad in (visitor, dict(visitor, created_at=None), {}, None):
            self.assertEqual(status(bad, thread, "/issues/99/comments"), "partial", bad)
        self.assertEqual(status(dict(visitor, created_at="2026-01-01T12:00:00Z"), dict(thread, comments=2), "/issues/99/comments"), "ok")
        # GitHub counts three replies but returns two.
        self.assertEqual(status(dict(visitor, created_at="2026-01-01T12:00:00Z"), dict(thread, comments=3), "/issues/99/comments"), "partial")
        pull = dict(thread, comments=0, pull_request={})
        self.assertEqual(status(dict(visitor, state="COMMENTED"), pull, "/pulls/99/reviews"), "partial")
        # A review that was started but not sent has no date.
        self.assertEqual(status(dict(visitor, state="PENDING"), pull, "/pulls/99/reviews"), "ok")

    def test_no_open_threads_needs_no_request(self):
        view = {"issues": {"totalCount": 0}, "pullRequests": {"totalCount": 0}}
        self.assertEqual(self.outcome("unanswered", {"/issues?state=open&per_page=100&page=1": DENIED}, view).status, "ok")

    def test_missing_threads_are_reported(self):
        self.assertEqual(self.outcome("unanswered", view={"issues": {"totalCount": 9}}, unanswered_days=60).status, "partial")

    def test_homepage(self):
        for hop, status in ((Hop("http", 200), "ok"), (Hop("http", 404), "problem"), (Hop("http", 503), "problem"),
                            (Hop("http", 403), "unreadable"), (Hop("error", detail="timed out"), "unreadable")):
            self.assertEqual(self.outcome("homepage", web=lambda url, timeout: hop).status, status, hop)
        self.assertEqual(self.outcome("homepage", view={"homepageUrl": ""}).status, "not_applicable")
        self.assertEqual(self.outcome("homepage", view={"homepageUrl": "http://localhost/"}).status, "unreadable")
        self.assertEqual(self.outcome("homepage", view={"homepageUrl": "demo.example-user.dev"}).status, "ok")

    def test_readme_links(self):
        self.assertEqual(self.outcome("readme_links").items, ["docs/lost.md"])
        cut = dict(fixture("tree.json"), truncated=True)
        self.assertEqual(self.outcome("readme_links", {"/git/trees/main?recursive=1": cut}).status, "partial")
        self.assertEqual(self.outcome("readme_links", {"/readme": GitHubClientError("Not Found", 404)}).status, "not_applicable")
        self.assertEqual(self.outcome("readme_links", {"/readme": content("no links")}).status, "not_applicable")
        blocked = self.outcome("readme_links", {"/readme": content("https://a.dev/")}, web=lambda url, timeout: Hop("http", 403))
        self.assertEqual(blocked.status, "partial")

    def test_damaged_readme_is_unreadable(self):
        whole = content("https://a.dev/")
        for damaged in (dict(whole, content="?!"), dict(whole, content="", size=14), dict(whole, encoding="none")):
            self.assertEqual(self.outcome("readme_links", {"/readme": damaged}).status, "unreadable")

    def test_empty_repository(self):
        self.assertEqual(self.outcome("ci", view={"isEmpty": True, "defaultBranchRef": None}).status, "not_applicable")

    def test_last_readable_result_survives_two_failures(self):
        first = hygiene.to_result("ci", hygiene.Outcome("problem", "red", ["t.yml"]), None, "day1")
        second = hygiene.to_result("ci", hygiene.Outcome("unreadable", "offline"), first, "day2")
        third = hygiene.to_result("ci", hygiene.Outcome("unreadable", "offline"), second, "day3")
        self.assertEqual((third.status, third.last_status, third.last_items, third.last_checked_at), ("unreadable", "problem", ["t.yml"], "day1"))

    def test_repeated_partial_result_is_not_shown_twice(self):
        first = hygiene.to_result("ci", hygiene.Outcome("partial", "one missing"), None, "day1")
        second = hygiene.to_result("ci", hygiene.Outcome("partial", "one missing"), first, "day2")
        self.assertEqual(second.last_status, "")

    def test_text_from_github_cannot_break_the_table(self):
        item = HygieneResult("ci", "problem", "bad | [x](y)\n# title <img>", ["a"])
        text = render_markdown(PortfolioSnapshot("now", repositories=[RepoSnapshot(REPO, 1, 1, 1, 1, "now", hygiene=[item])]))
        self.assertIn(r"bad \| \[x\](y) # title \<img\>", text)
        self.assertNotIn("\n# title", text)


class ConfigTests(unittest.TestCase):
    def test_bad_values(self):
        for bad in ({"hygiene": {"nope": True}}, {"hygiene": {"ci": "yes"}}, {"hygiene": []}, {"owned_user": "a/b"}, {"owned_user": 3}, {"owned_user": "x[bot]"}, {"github_user": "--web"},
                    {"max_api_calls": 0}, {"max_links": "9"}, {"stale_days": True}, {"bot_commit_ratio": 0}, {"bot_commit_ratio": "1"},
                    {"owned_repositories": ["--web/x"]}, {"owned_repositories": ["a/b?c"]}):
            with self.assertRaises(ConfigError, msg=bad):
                GuardianConfig.from_mapping(bad)

    def test_app_login_can_be_the_author(self):
        self.assertEqual(GuardianConfig.from_mapping({"github_user": "helper[bot]"}).github_user, "helper[bot]")

    def test_checks_are_on_unless_switched_off(self):
        config = GuardianConfig.from_mapping({"hygiene": {"homepage": False}})
        self.assertFalse(config.hygiene["homepage"])
        self.assertEqual(sum(config.hygiene.values()), len(HYGIENE_CHECKS) - 1)


if __name__ == "__main__":
    unittest.main()
