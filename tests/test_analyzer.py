import datetime as dt
import unittest

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from oss_portfolio_guardian.analyzer import analyze, classify_pr, emit_events, human_feedback, is_bot_login
from oss_portfolio_guardian.config import HYGIENE_CHECKS, GuardianConfig
from oss_portfolio_guardian.github_client import FakeGitHubClient, GitHubClientError
from oss_portfolio_guardian.models import PortfolioSnapshot, RepoSnapshot
from tests.gh_replay import fixture

NOW = dt.datetime(2026, 1, 31, tzinfo=dt.timezone.utc)
BASE = {"repo": "example-org/example-lib", "number": 4, "title": "Example", "updatedAt": "2026-01-30T00:00:00Z"}


class AnalyzerTests(unittest.TestCase):
    def test_all_green(self):
        result = classify_pr(BASE, now=NOW)
        self.assertEqual(result.statuses, ["ALL_GREEN"])

    def test_ci_failure(self):
        data = dict(BASE, statusCheckRollup=[{"name": "unit", "conclusion": "FAILURE"}])
        result = classify_pr(data, now=NOW)
        self.assertIn("CI_FAILURE", result.statuses)
        self.assertEqual(result.failed_checks, ["unit"])

    def test_merge_conflict(self):
        result = classify_pr(dict(BASE, mergeable="CONFLICTING"), now=NOW)
        self.assertIn("MERGE_CONFLICT", result.statuses)

    def test_dirty_merge_state(self):
        result = classify_pr(dict(BASE, mergeStateStatus="DIRTY"), now=NOW)
        self.assertIn("MERGE_CONFLICT", result.statuses)

    def test_changes_requested(self):
        result = classify_pr(dict(BASE, reviewDecision="CHANGES_REQUESTED"), now=NOW)
        self.assertIn("CHANGES_REQUESTED", result.statuses)

    def test_cla_comment(self):
        data = dict(BASE, comments=[{"author": {"login": "claassistant"}, "body": "not_signed"}])
        result = classify_pr(data, now=NOW)
        self.assertTrue(result.cla_not_signed)
        self.assertIn("CLA_BLOCKED", result.statuses)

    def test_human_comment_is_kept(self):
        data = dict(BASE, comments=[{"id": 1, "author": {"login": "reviewer"}, "body": "Please revise"}])
        result = classify_pr(data, user="example-user", now=NOW)
        self.assertEqual(result.human_feedback[0]["author"], "reviewer")
        self.assertIn("HUMAN_FEEDBACK", result.statuses)

    def test_user_comment_is_filtered(self):
        data = dict(BASE, comments=[{"author": {"login": "example-user"}, "body": "self note"}])
        result = classify_pr(data, user="example-user", now=NOW)
        self.assertEqual(result.human_feedback, [])

    def test_bot_comment_is_filtered(self):
        data = dict(BASE, comments=[{"author": {"login": "automation[bot]"}, "body": "bot note"}])
        self.assertEqual(human_feedback(data, "example-user", ["automation"]), [])

    def test_stale_45_days(self):
        result = classify_pr(dict(BASE, updatedAt="2025-12-10T00:00:00Z"), stale_days=45, now=NOW)
        self.assertIn("STALE_52D", result.statuses)

    def test_pending_checks_are_recorded(self):
        result = classify_pr(dict(BASE, statusCheckRollup=[{"name": "build", "status": "IN_PROGRESS"}]), now=NOW)
        self.assertEqual(result.pending_checks, ["build"])

    def test_multiple_statuses_coexist(self):
        data = dict(BASE, mergeable="CONFLICTING", reviewDecision="CHANGES_REQUESTED",
                    statusCheckRollup=[{"name": "test", "conclusion": "FAILURE"}])
        result = classify_pr(data, now=NOW)
        self.assertEqual(result.statuses[:3], ["MERGE_CONFLICT", "CI_FAILURE", "CHANGES_REQUESTED"])

    def test_bot_detection(self):
        self.assertTrue(is_bot_login("github-actions[bot]"))
        self.assertTrue(is_bot_login("build-bot"))
        self.assertFalse(is_bot_login("human"))

    def test_repository_name_mapping(self):
        result = classify_pr({"repository": {"nameWithOwner": "octocat/Hello-World"}, "number": 1}, now=NOW)
        self.assertEqual(result.repo, "octocat/Hello-World")

    def test_deduplicated_alerts(self):
        current = PortfolioSnapshot(generated_at="now", prs=[classify_pr(dict(BASE, mergeable="CONFLICTING"), now=NOW)])
        previous = PortfolioSnapshot(generated_at="old", prs=current.prs,
                                     events=emit_events(current.prs, [], None, "old"))
        events = emit_events(current.prs, [], previous, "new")
        self.assertEqual(events, [])

    def test_owned_repo_deltas(self):
        old = PortfolioSnapshot(generated_at="old", repositories=[RepoSnapshot("example-user/demo-tool", stars=2, forks=1)])
        current = [RepoSnapshot("example-user/demo-tool", stars=5, forks=1, fetch_status="ok")]
        events = emit_events([], current, old, "new")
        self.assertEqual([e.kind for e in events], ["REPO_STARS_DELTA"])
        self.assertIn("+3", events[0].message)

    def test_transient_error_preserves_prs(self):
        old_pr = classify_pr(BASE, now=NOW)
        previous = PortfolioSnapshot(generated_at="old", prs=[old_pr])
        config = GuardianConfig.from_mapping({"repositories": ["example-org/example-lib"], "github_user": "example-user"})
        client = FakeGitHubClient(errors={"prs": "temporary network error"})
        result = analyze(client, config, previous=previous, now=NOW)
        self.assertEqual(result.fetch_status["pull_requests"], "stale_error")
        self.assertEqual(result.prs[0].key, old_pr.key)
        self.assertEqual(result.prs[0].fetch_status, "stale_error")

    def test_malformed_pull_request_keeps_the_previous_ones(self):
        previous = PortfolioSnapshot(generated_at="old", prs=[classify_pr(BASE, now=NOW)])
        config = GuardianConfig.from_mapping({"repositories": ["example-org/example-lib"], "github_user": "example-user"})
        for bad in (dict(BASE, number="x"), dict(BASE, labels=5)):
            result = analyze(FakeGitHubClient(prs=[bad]), config, previous=previous, now=NOW)
            self.assertEqual(result.fetch_status["pull_requests"], "stale_error")
            self.assertEqual(result.prs[0].fetch_status, "stale_error")

    def test_transient_error_preserves_repo_counts(self):
        previous = PortfolioSnapshot(generated_at="old", repositories=[RepoSnapshot("example-user/demo-tool", 3, 2, 9, 4)])
        config = GuardianConfig.from_mapping({"owned_repositories": ["example-user/demo-tool"]})
        result = analyze(FakeGitHubClient(errors={"example-user/demo-tool": "offline"}), config, previous=previous, now=NOW)
        repo = result.repositories[0]
        self.assertEqual((repo.open_issues, repo.open_prs, repo.stars, repo.forks), (3, 2, 9, 4))
        self.assertEqual(repo.fetch_status, "stale_error")

    def test_successful_fake_client(self):
        config = GuardianConfig.from_mapping({"repositories": ["example-org/example-lib"], "owned_repositories": ["example-user/demo-tool"],
                                              "hygiene": {name: False for name in HYGIENE_CHECKS}})
        client = FakeGitHubClient(prs=[BASE], repositories={"example-user/demo-tool": dict(fixture("repo_view.json"), stargazerCount=8)})
        result = analyze(client, config, now=NOW)
        self.assertEqual(len(result.prs), 1)
        self.assertEqual(result.repositories[0].stars, 8)

    def test_failed_commit_status_is_a_failure(self):
        # Commit statuses carry "state" instead of "conclusion".
        result = classify_pr(dict(BASE, statusCheckRollup=[{"context": "external-ci", "state": "FAILURE"}]), now=NOW)
        self.assertEqual(result.failed_checks, ["external-ci"])
        self.assertIn("CI_FAILURE", result.statuses)

    def test_same_condition_is_not_repeated_on_later_runs(self):
        config = GuardianConfig.from_mapping({"repositories": ["example-org/example-lib"], "github_user": "example-user"})
        client = FakeGitHubClient(prs=[dict(BASE, mergeable="CONFLICTING", updatedAt="2025-11-01T00:00:00Z")])
        snapshot, counts = None, []
        for day in range(4):
            snapshot = analyze(client, config, previous=snapshot, now=NOW + dt.timedelta(days=day))
            counts.append(len(snapshot.events))
        self.assertEqual(counts, [2, 0, 0, 0])

    def test_event_key_includes_status(self):
        pr = classify_pr(dict(BASE, mergeable="CONFLICTING"), now=NOW)
        event = emit_events([pr], [], None, "now")[0]
        self.assertIn("MERGE_CONFLICT", event.key)


if __name__ == "__main__":
    unittest.main()
