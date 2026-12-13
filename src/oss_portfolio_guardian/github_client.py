"""Read-only GitHub clients.

The CLI client only invokes ``gh`` read commands. It never creates comments,
issues, pull requests, labels, or other mutations.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
from typing import Any, Dict, Iterable, List, Mapping, Optional, Protocol, Sequence, Tuple


class GitHubClientError(RuntimeError):
    """A bounded GitHub read failed."""


class GitHubClient(Protocol):
    def fetch_pull_requests(self, repositories: Sequence[str], author: str, limit: int = 100) -> List[Dict[str, Any]]: ...
    def fetch_repository(self, repository: str) -> Dict[str, Any]: ...


_ORIGINAL_GETADDRINFO = socket.getaddrinfo


def _ipv4_first(host: Any, port: Any, family: int = 0, type: int = 0, proto: int = 0, flags: int = 0):
    if family == 0:
        try:
            records = _ORIGINAL_GETADDRINFO(host, port, socket.AF_INET, type, proto, flags)
            if records:
                return records
        except socket.gaierror:
            pass
    return _ORIGINAL_GETADDRINFO(host, port, family, type, proto, flags)


class GhCliClient:
    """Use the installed GitHub CLI with timeouts and no write operations."""

    def __init__(self, timeout: int = 40, executable: str = "gh") -> None:
        self.timeout = timeout
        self.executable = executable

    def _run_json(self, args: Sequence[str]) -> Any:
        command = [self.executable] + list(args)
        env = dict(os.environ)
        env.setdefault("LC_ALL", "C.UTF-8")
        old = socket.getaddrinfo
        socket.getaddrinfo = _ipv4_first
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=self.timeout, env=env)
        except subprocess.TimeoutExpired as exc:
            raise GitHubClientError("GitHub CLI timed out after %ss" % self.timeout) from exc
        except OSError as exc:
            raise GitHubClientError("unable to run GitHub CLI: %s" % exc) from exc
        finally:
            socket.getaddrinfo = old
        if result.returncode:
            detail = (result.stderr or result.stdout or "command failed").strip().replace("\n", " ")[:300]
            raise GitHubClientError(detail)
        try:
            return json.loads(result.stdout or "[]")
        except json.JSONDecodeError as exc:
            raise GitHubClientError("GitHub CLI returned invalid JSON") from exc

    def fetch_pull_requests(self, repositories: Sequence[str], author: str, limit: int = 100) -> List[Dict[str, Any]]:
        if not author:
            return []
        result: List[Dict[str, Any]] = []
        fields = "number,title,url,state,isDraft,mergeable,mergeStateStatus,reviewDecision,labels,comments,reviews,statusCheckRollup,createdAt,updatedAt"
        for repo in repositories:
            rows = self._run_json(["pr", "list", "--repo", repo, "--author", author, "--state", "open", "--limit", str(limit), "--json", fields])
            if isinstance(rows, list):
                for row in rows:
                    item = dict(row)
                    item["repo"] = repo
                    result.append(item)
        return result[:limit]

    def fetch_repository(self, repository: str) -> Dict[str, Any]:
        fields = "nameWithOwner,openIssues,openPRs,stargazerCount,forkCount"
        result = self._run_json(["repo", "view", repository, "--json", fields])
        return dict(result) if isinstance(result, dict) else {}


class FakeGitHubClient:
    """Deterministic client for tests and offline demos."""

    def __init__(self, prs: Optional[Iterable[Mapping[str, Any]]] = None,
                 repositories: Optional[Mapping[str, Mapping[str, Any]]] = None,
                 errors: Optional[Mapping[str, str]] = None) -> None:
        self.prs = [dict(item) for item in (prs or [])]
        self.repositories = {key: dict(value) for key, value in (repositories or {}).items()}
        self.errors = dict(errors or {})

    def fetch_pull_requests(self, repositories: Sequence[str], author: str, limit: int = 100) -> List[Dict[str, Any]]:
        if "prs" in self.errors:
            raise GitHubClientError(self.errors["prs"])
        selected = [item for item in self.prs if not repositories or item.get("repo") in repositories]
        return selected[:limit]

    def fetch_repository(self, repository: str) -> Dict[str, Any]:
        if repository in self.errors:
            raise GitHubClientError(self.errors[repository])
        if repository in self.repositories:
            return dict(self.repositories[repository])
        raise GitHubClientError("no fake data for %s" % repository)
