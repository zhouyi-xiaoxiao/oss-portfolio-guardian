"""Read-only GitHub clients.

Every ``gh`` command passes through :func:`check_read_only`, which accepts only
``gh repo view``, ``gh pr list`` and ``gh api --method GET`` on a short list of
endpoints. Anything else is refused before a process is started.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
from typing import Any, Dict, Iterable, List, Mapping, Optional, Protocol, Sequence

# Names must exist in the "Available fields" list printed by gh.
# tests/fixtures holds that list and tests/test_contract.py compares them.
REPO_VIEW_FIELDS = (
    "nameWithOwner", "issues", "pullRequests", "stargazerCount", "forkCount", "defaultBranchRef",
    "isArchived", "isEmpty", "homepageUrl", "licenseInfo", "latestRelease",
)
PR_LIST_FIELDS = (
    "number", "title", "url", "state", "isDraft", "mergeable", "mergeStateStatus", "reviewDecision",
    "labels", "comments", "reviews", "statusCheckRollup", "createdAt", "updatedAt",
)

_NAME = r"[A-Za-z0-9._-]+"
_READ_ENDPOINT = re.compile(
    r"(?:users/" + _NAME + r"/repos"
    r"|repos/" + _NAME + "/" + _NAME +
    r"(?:/readme|/tags|/commits|/issues|/issues/\d+/comments|/pulls/\d+/reviews"
    r"|/actions/workflows|/actions/workflows/\d+/runs|/git/trees/[^/?#\s{}]+|/contents/[^?#\s{}]+)?)"
    r"(?:\?[^\s#{}]*)?"
)
_HTTP_STATUS = re.compile(r"\(HTTP (\d{3})\)|HTTP (\d{3})\b")
_TRANSPORT_ERROR = re.compile(
    r"error connecting|dial tcp|proxyconnect|no such host|connection re(?:fused|set)|i/o timeout|TLS handshake", re.I
)


class GitHubClientError(RuntimeError):
    """A bounded GitHub read failed."""

    def __init__(self, message: str, status: Optional[int] = None) -> None:
        super().__init__(message)
        self.status = status


class GitHubClient(Protocol):
    def fetch_pull_requests(self, repositories: Sequence[str], author: str, limit: int = 100) -> List[Dict[str, Any]]: ...
    def fetch_repository(self, repository: str) -> Dict[str, Any]: ...
    def get(self, path: str) -> Any: ...


def check_read_only(args: Sequence[str]) -> None:
    """Raise ValueError unless ``args`` is one of the known read commands."""
    args = list(args)
    if args[:2] == ["repo", "view"]:
        rest, allowed = args[3:], {"--json"}
        if len(args) < 3 or args[2].startswith("-"):
            raise ValueError("refused gh command: %s" % " ".join(args))
    elif args[:2] == ["pr", "list"]:
        rest, allowed = args[2:], {"--repo", "--author", "--state", "--limit", "--json"}
    elif args[:3] == ["api", "--method", "GET"] and len(args) == 4 and _READ_ENDPOINT.fullmatch(args[3]):
        parts = args[3].split("?")[0].lower().replace("%2e", ".").replace("%2f", "/").split("/")
        if not {".", ".."} & set(parts):
            return
        raise ValueError("refused gh command: %s" % " ".join(args))
    else:
        raise ValueError("refused gh command: %s" % " ".join(args))
    if len(rest) % 2 or any(flag not in allowed for flag in rest[::2]):
        raise ValueError("refused gh command: %s" % " ".join(args))


def _total(data: Mapping[str, Any], field: str) -> int:
    value = data.get(field)
    count = value.get("totalCount") if isinstance(value, Mapping) else None
    if type(count) is not int:
        raise GitHubClientError("GitHub CLI response has no count for %s" % field)
    return count


def parse_repository(data: Any) -> Dict[str, Any]:
    """Check a ``gh repo view`` response. A missing value is an error, never a zero."""
    if not isinstance(data, Mapping):
        raise GitHubClientError("GitHub CLI returned no repository object")
    missing = [field for field in REPO_VIEW_FIELDS if field not in data]
    if missing:
        raise GitHubClientError("GitHub CLI response is missing: %s" % ", ".join(missing))
    for field in ("stargazerCount", "forkCount"):
        if type(data[field]) is not int:
            raise GitHubClientError("GitHub CLI response has no count for %s" % field)
    for field in ("isArchived", "isEmpty"):
        if type(data[field]) is not bool:
            raise GitHubClientError("GitHub CLI response has no value for %s" % field)
    for field, key in (("defaultBranchRef", "name"), ("latestRelease", "tagName"), ("licenseInfo", "key")):
        value = data[field]
        if value is not None and not (isinstance(value, Mapping) and value.get(key)):
            raise GitHubClientError("GitHub CLI response has an unexpected %s" % field)
    if data["defaultBranchRef"] is None and not data["isEmpty"]:
        raise GitHubClientError("GitHub CLI response has no default branch")
    return {
        "open_issues": _total(data, "issues"),
        "open_prs": _total(data, "pullRequests"),
        "stars": data["stargazerCount"],
        "forks": data["forkCount"],
        "branch": str((data["defaultBranchRef"] or {}).get("name", "")),
        "archived": data["isArchived"],
        "empty": data["isEmpty"],
        "homepage": str(data.get("homepageUrl") or "").strip(),
        "license": str((data["licenseInfo"] or {}).get("key", "")),
        "release": str((data["latestRelease"] or {}).get("tagName", "")),
    }


class GhCliClient:
    """Use the installed GitHub CLI with timeouts, a call limit and no write operations."""

    # After this many network failures in a row the rest of the run is not attempted.
    MAX_TRANSPORT_FAILURES = 3

    def __init__(self, timeout: int = 40, executable: str = "gh", max_calls: int = 2000) -> None:
        self.timeout = timeout
        self.executable = executable
        self.max_calls = max_calls
        self.calls = 0
        self._transport_failures = 0
        self._blocked = ""
        self._lock = threading.Lock()

    def _reserve(self) -> None:
        with self._lock:
            if self._blocked:
                raise GitHubClientError(self._blocked)
            if self.calls >= self.max_calls:
                raise GitHubClientError("not read: the limit of %d GitHub calls per run was reached" % self.max_calls)
            self.calls += 1

    def _failed(self, detail: str, transport: bool = False, fatal: bool = False) -> None:
        with self._lock:
            self._transport_failures = self._transport_failures + 1 if transport else 0
            if fatal or self._transport_failures >= self.MAX_TRANSPORT_FAILURES:
                self._blocked = self._blocked or "not read: stopped after an earlier error: %s" % detail

    def _run_json(self, args: Sequence[str]) -> Any:
        check_read_only(args)
        self._reserve()
        command = [self.executable] + list(args)
        env = dict(os.environ, GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1")
        env.setdefault("LC_ALL", "C.UTF-8")
        try:
            result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                    timeout=self.timeout, env=env)
        except subprocess.TimeoutExpired as exc:
            detail = "GitHub CLI timed out after %ss" % self.timeout
            self._failed(detail, transport=True)
            raise GitHubClientError(detail) from exc
        except OSError as exc:
            detail = "unable to run GitHub CLI: %s" % exc
            self._failed(detail, fatal=True)
            raise GitHubClientError(detail) from exc
        if result.returncode:
            detail = (result.stderr or result.stdout or "command failed").strip().replace("\n", " ")[:300]
            found = _HTTP_STATUS.search(detail)
            status = int(found.group(1) or found.group(2)) if found else None
            limited = status == 429 or "rate limit" in detail.lower()
            self._failed(detail, transport=bool(_TRANSPORT_ERROR.search(detail)), fatal=limited or status == 401)
            raise GitHubClientError(detail, status)
        with self._lock:
            self._transport_failures = 0
        try:
            return json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise GitHubClientError("GitHub CLI returned invalid JSON") from exc

    def fetch_pull_requests(self, repositories: Sequence[str], author: str, limit: int = 100) -> List[Dict[str, Any]]:
        if not author:
            return []
        result: List[Dict[str, Any]] = []
        for repo in repositories:
            rows = self._run_json(["pr", "list", "--repo", repo, "--author", author, "--state", "open",
                                   "--limit", str(limit), "--json", ",".join(PR_LIST_FIELDS)])
            if not isinstance(rows, list):
                raise GitHubClientError("GitHub CLI returned no pull request list for %s" % repo)
            for row in rows:
                if not isinstance(row, Mapping) or any(field not in row for field in PR_LIST_FIELDS):
                    raise GitHubClientError("GitHub CLI returned an incomplete pull request for %s" % repo)
                item = dict(row)
                item["repo"] = repo
                result.append(item)
        return result[:limit]

    def fetch_repository(self, repository: str) -> Dict[str, Any]:
        return parse_repository(self._run_json(["repo", "view", repository, "--json", ",".join(REPO_VIEW_FIELDS)]))

    def get(self, path: str) -> Any:
        return self._run_json(["api", "--method", "GET", path])


class FakeGitHubClient:
    """Deterministic client for tests and offline demos.

    ``repositories`` holds ``gh repo view`` responses and ``api`` holds REST
    responses keyed by path. An exception stored as a value is raised.
    """

    def __init__(self, prs: Optional[Iterable[Mapping[str, Any]]] = None,
                 repositories: Optional[Mapping[str, Mapping[str, Any]]] = None,
                 errors: Optional[Mapping[str, str]] = None,
                 api: Optional[Mapping[str, Any]] = None) -> None:
        self.prs = [dict(item) for item in (prs or [])]
        self.repositories = {key: dict(value) for key, value in (repositories or {}).items()}
        self.errors = dict(errors or {})
        self.api = dict(api or {})
        self.calls = 0

    def fetch_pull_requests(self, repositories: Sequence[str], author: str, limit: int = 100) -> List[Dict[str, Any]]:
        if "prs" in self.errors:
            raise GitHubClientError(self.errors["prs"])
        selected = [item for item in self.prs if not repositories or item.get("repo") in repositories]
        return selected[:limit]

    def fetch_repository(self, repository: str) -> Dict[str, Any]:
        if repository in self.errors:
            raise GitHubClientError(self.errors[repository])
        if repository in self.repositories:
            return parse_repository(self.repositories[repository])
        raise GitHubClientError("no fake data for %s" % repository)

    def get(self, path: str) -> Any:
        value = self.api.get(path, GitHubClientError("no fake data for %s" % path))
        if isinstance(value, Exception):
            raise value
        return value
