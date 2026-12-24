"""Replays ``gh`` responses in place of ``subprocess.run``.

Where the fixtures come from:

- Printed by gh, unchanged: the two field lists.
- Recorded, then names and addresses replaced and unused fields removed:
  repository settings, workflows and workflow runs. In ``repo_view.json`` the
  issue count was also changed, to match ``issues.json``.
- Derived from a recording: ``commits.json`` keeps which of 100 commits were
  written by a bot; the rest is synthetic.
- Written by hand with the field names of real responses: file tree, README,
  ``pyproject.toml``, issues, the repository list, and the replies below.

It answers like the real program: an unknown ``--json`` field ends with the
recorded error, an unknown path with HTTP 404, and any command that is not a
known read fails the test.
"""
import json
import re
import subprocess
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent / "fixtures"
REPO = "example-user/demo-tool"
API = "repos/" + REPO


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def gh_fields(name):
    """Field names from the list that gh prints after an unknown --json field."""
    text = (FIXTURES / name).read_text(encoding="utf-8")
    return re.findall(r"^  (\w+)$", text, re.M)


def default_api():
    return {
        API: fixture("repo_rest.json"),
        API + "/actions/workflows?per_page=100": fixture("workflows.json"),
        API + "/actions/workflows/101/runs?branch=main&per_page=20": fixture("runs_101.json"),
        API + "/actions/workflows/102/runs?branch=main&per_page=20": fixture("runs_102.json"),
        API + "/git/trees/main?recursive=1": fixture("tree.json"),
        API + "/readme": fixture("readme.json"),
        API + "/contents/pyproject.toml": fixture("pyproject.json"),
        API + "/tags?per_page=100": [],
        API + "/commits?sha=main&per_page=100": fixture("commits.json"),
        API + "/issues?state=open&per_page=100&page=1": fixture("issues.json"),
        API + "/issues/7/comments?per_page=100&page=1": [
            {"user": {"login": "example-user", "type": "User"}, "author_association": "OWNER", "created_at": "2026-10-02T00:00:00Z"},
            {"user": {"login": "helper[bot]", "type": "Bot"}, "author_association": "NONE", "created_at": "2026-10-03T00:00:00Z"}],
        API + "/pulls/6/reviews?per_page=100&page=1": [
            {"user": {"login": "example-user", "type": "User"}, "author_association": "OWNER", "submitted_at": "2026-10-06T00:00:00Z"}],
        "users/example-user/repos?type=owner&sort=full_name&per_page=100&page=1": fixture("user_repos.json"),
    }


class ReplayGh:
    def __init__(self, api=None, view=None, fail=""):
        self.api = default_api() if api is None else api
        self.view = view or fixture("repo_view.json")
        self.fail = fail
        self.commands = []

    def __call__(self, command, **kwargs):
        args = list(command[1:])
        self.commands.append(args)
        if self.fail:
            return self._done(command, 1, "", self.fail)
        if args[:2] == ["repo", "view"]:
            return self._fields(command, args, "gh_fields_repo_view.txt", dict(self.view, nameWithOwner=args[2]))
        if args[:2] == ["pr", "list"]:
            return self._fields(command, args, "gh_fields_pr_list.txt", [])
        if args[:3] == ["api", "--method", "GET"] and len(args) == 4:
            value = self.api.get(args[3])
            if isinstance(value, str):
                return self._done(command, 1, "", value)
            if value is None:
                return self._done(command, 1, '{"message":"Not Found","status":"404"}', "gh: Not Found (HTTP 404)\n")
            return self._done(command, 0, json.dumps(value), "")
        raise AssertionError("not a known read command: %r" % args)

    def _fields(self, command, args, name, value):
        known = gh_fields(name)
        for field in args[args.index("--json") + 1].split(","):
            if field not in known:
                error = (FIXTURES / name).read_text(encoding="utf-8").replace('"bogus"', '"%s"' % field)
                return self._done(command, 1, "", error)
        return self._done(command, 0, json.dumps(value), "")

    @staticmethod
    def _done(command, code, out, err):
        return subprocess.CompletedProcess(command, code, out, err)
