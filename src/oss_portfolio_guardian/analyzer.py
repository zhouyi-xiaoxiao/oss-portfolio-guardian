"""Classify pull requests, retain safe counts, and emit deduplicated alerts."""
from __future__ import annotations

import datetime as dt
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from .config import GuardianConfig
from .github_client import GitHubClient, GitHubClientError
from .models import AlertEvent, PRSnapshot, PortfolioSnapshot, RepoSnapshot


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def iso_utc(value: Optional[dt.datetime] = None) -> str:
    return (value or utc_now()).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(value: str) -> Optional[dt.datetime]:
    if not value:
        return None
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


def is_bot_login(login: str, configured: Iterable[str] = ()) -> bool:
    low = (login or "").strip().lower()
    bots = {item.lower() for item in configured}
    return not low or low in bots or low.endswith("[bot]") or low.endswith("-bot")


def _author(item: Mapping[str, Any]) -> str:
    value = item.get("author") or {}
    return str(value.get("login") if isinstance(value, Mapping) else value or "")


def human_feedback(data: Mapping[str, Any], user: str, bots: Iterable[str]) -> List[Dict[str, Any]]:
    output: List[Dict[str, Any]] = []
    for section, date_key in (("comments", "createdAt"), ("reviews", "submittedAt")):
        for entry in data.get(section) or []:
            if not isinstance(entry, Mapping):
                continue
            author = _author(entry)
            if author.lower() == user.lower() or is_bot_login(author, bots):
                continue
            body = str(entry.get("body") or "").replace("\n", " ").strip()
            output.append({"id": entry.get("id"), "author": author, "at": entry.get(date_key),
                           "state": entry.get("state"), "snippet": body[:180]})
    return output


def classify_pr(data: Mapping[str, Any], stale_days: int = 45, user: str = "",
                bot_logins: Iterable[str] = (), now: Optional[dt.datetime] = None) -> PRSnapshot:
    now = now or utc_now()
    repository = data.get("repository")
    repository_name = repository.get("nameWithOwner") if isinstance(repository, Mapping) else repository
    repo = str(data.get("repo") or repository_name or "")
    number = int(data.get("number") or 0)
    updated = str(data.get("updatedAt") or data.get("updated_at") or "")
    updated_dt = parse_time(updated)
    idle = max(0, int((now - updated_dt).total_seconds() // 86400)) if updated_dt else 0
    failed: List[str] = []
    pending: List[str] = []
    checks: Dict[str, int] = {}
    for check in data.get("statusCheckRollup") or data.get("checks_raw") or []:
        if not isinstance(check, Mapping):
            continue
        name = str(check.get("name") or check.get("context") or "check")
        conclusion = str(check.get("conclusion") or "").upper()
        status = str(check.get("status") or check.get("state") or "").upper()
        bucket = conclusion or status or "UNKNOWN"
        checks[bucket] = checks.get(bucket, 0) + 1
        if conclusion in {"FAILURE", "ERROR", "TIMED_OUT", "ACTION_REQUIRED"}:
            failed.append(name)
        elif status in {"IN_PROGRESS", "QUEUED", "PENDING", "EXPECTED"}:
            pending.append(name)
    labels = [str(item.get("name") if isinstance(item, Mapping) else item) for item in (data.get("labels") or [])]
    labels = [item for item in labels if item]
    cla = bool(data.get("cla_not_signed"))
    for check in data.get("statusCheckRollup") or []:
        text = str(check).lower()
        if "cla" in text and any(token in text for token in ("not_signed", "pending", "failure")):
            cla = True
    for comment in data.get("comments") or []:
        body = str((comment or {}).get("body") or "")
        author = _author(comment or {})
        if author.lower() == "claassistant" and "not_signed" in body.lower():
            cla = True
    feedback = human_feedback(data, user, bot_logins)
    mergeable = str(data.get("mergeable") or "")
    merge_state = str(data.get("mergeStateStatus") or data.get("merge_state_status") or "")
    review = str(data.get("reviewDecision") or data.get("review_decision") or "")
    statuses: List[str] = []
    if mergeable.upper() == "CONFLICTING" or merge_state.upper() == "DIRTY" or any(label.lower() == "merge-conflict" for label in labels):
        statuses.append("MERGE_CONFLICT")
    if failed:
        statuses.append("CI_FAILURE")
    if review.upper() == "CHANGES_REQUESTED":
        statuses.append("CHANGES_REQUESTED")
    if cla:
        statuses.append("CLA_BLOCKED")
    if feedback:
        statuses.append("HUMAN_FEEDBACK")
    if idle >= stale_days:
        statuses.append("STALE_%dD" % idle)
    if not statuses:
        statuses.append("ALL_GREEN")
    return PRSnapshot(repo=repo, number=number, title=str(data.get("title") or ""), url=str(data.get("url") or ""),
                      state=str(data.get("state") or "OPEN"), is_draft=bool(data.get("isDraft") or data.get("is_draft")),
                      mergeable=mergeable, merge_state_status=merge_state, review_decision=review,
                      labels=labels, checks=checks, failed_checks=failed, pending_checks=pending,
                      cla_not_signed=cla, human_feedback=feedback, created_at=str(data.get("createdAt") or ""),
                      updated_at=updated, idle_days=idle, statuses=statuses)


def _previous_repo_map(previous: Optional[PortfolioSnapshot]) -> Dict[str, RepoSnapshot]:
    return {item.repo: item for item in (previous.repositories if previous else [])}


def _preserve_repo(previous: Optional[RepoSnapshot], repo: str, fetched_at: str, error: str) -> RepoSnapshot:
    if previous:
        return RepoSnapshot(repo=repo, open_issues=previous.open_issues, open_prs=previous.open_prs,
                            stars=previous.stars, forks=previous.forks, fetched_at=previous.fetched_at,
                            fetch_status="stale_error", error=error)
    return RepoSnapshot(repo=repo, fetched_at=fetched_at, fetch_status="stale_error", error=error)


def _event_key(kind: str, repo: str, number: Optional[int], detail: str = "") -> str:
    return "%s|%s|%s|%s" % (kind, repo, number or "", detail)


def analyze(client: GitHubClient, config: GuardianConfig, previous: Optional[PortfolioSnapshot] = None,
            now: Optional[dt.datetime] = None) -> PortfolioSnapshot:
    now = now or utc_now()
    generated = iso_utc(now)
    prs: List[PRSnapshot] = []
    repositories: List[RepoSnapshot] = []
    statuses: Dict[str, str] = {}
    try:
        rows = client.fetch_pull_requests(config.repositories, config.github_user, config.max_prs)
        prs = [classify_pr(item, config.stale_days, config.github_user, config.bot_logins, now) for item in rows]
        statuses["pull_requests"] = "ok"
    except GitHubClientError as exc:
        statuses["pull_requests"] = "stale_error"
        if previous:
            prs = list(previous.prs)
            for item in prs:
                item.fetch_status = "stale_error"
    old_repos = _previous_repo_map(previous)
    for repo in config.owned_repositories:
        try:
            data = client.fetch_repository(repo)
            repositories.append(RepoSnapshot(repo=repo,
                open_issues=int(data.get("openIssues") or data.get("open_issues") or 0),
                open_prs=int(data.get("openPRs") or data.get("open_prs") or 0),
                stars=int(data.get("stargazerCount") or data.get("stars") or 0),
                forks=int(data.get("forkCount") or data.get("forks") or 0),
                fetched_at=generated, fetch_status="ok"))
            statuses["repo:%s" % repo] = "ok"
        except (GitHubClientError, ValueError, TypeError) as exc:
            repositories.append(_preserve_repo(old_repos.get(repo), repo, generated, str(exc)))
            statuses["repo:%s" % repo] = "stale_error"
    events = emit_events(prs, repositories, previous, generated)
    return PortfolioSnapshot(generated_at=generated, prs=prs, repositories=repositories,
                             events=events, fetch_status=statuses)


def emit_events(prs: Sequence[PRSnapshot], repositories: Sequence[RepoSnapshot],
                 previous: Optional[PortfolioSnapshot], generated: str) -> List[AlertEvent]:
    old_keys = {event.key for event in (previous.events if previous else [])}
    events: List[AlertEvent] = []
    for pr in prs:
        for status in pr.statuses:
            if status == "ALL_GREEN":
                continue
            key = _event_key(status, pr.repo, pr.number)
            if key not in old_keys:
                events.append(AlertEvent(key=key, kind=status, message="%s %s" % (pr.key, status), repo=pr.repo, number=pr.number, created_at=generated))
    old_repos = _previous_repo_map(previous)
    for repo in repositories:
        before = old_repos.get(repo.repo)
        if not before or repo.fetch_status != "ok" or before.fetch_status != "ok":
            continue
        for field in ("open_issues", "open_prs", "stars", "forks"):
            delta = getattr(repo, field) - getattr(before, field)
            if delta:
                kind = "REPO_%s_DELTA" % field.upper()
                key = _event_key(kind, repo.repo, None, str(delta))
                if key not in old_keys:
                    events.append(AlertEvent(key=key, kind=kind, message="%s %s %+d" % (repo.repo, field, delta), repo=repo.repo, created_at=generated))
    return events
