"""Classify pull requests, retain safe counts, and emit deduplicated alerts."""
from __future__ import annotations

import datetime as dt
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from . import hygiene
from .config import HYGIENE_CHECKS, GuardianConfig
from .github_client import GitHubClient, GitHubClientError
from .links import LinkChecker
from .models import AlertEvent, HygieneResult, PRSnapshot, PortfolioSnapshot, RepoSnapshot

WORKERS = 8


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
        # Commit statuses have no conclusion; their result is in "state".
        if (conclusion or status) in {"FAILURE", "ERROR", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE"}:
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


def _event_key(kind: str, repo: str, number: Optional[int], detail: str = "") -> str:
    # The day count of STALE_nD changes daily; the condition does not.
    return "%s|%s|%s|%s" % (re.sub(r"^STALE_\d+D$", "STALE", kind), repo, number or "", detail)


def _list_owned(client: GitHubClient, config: GuardianConfig, previous: Optional[PortfolioSnapshot],
                statuses: Dict[str, str], errors: Dict[str, str]) -> List[str]:
    """Explicit repositories plus every public non-fork repository of ``owned_user``."""
    names = list(config.owned_repositories)
    if config.owned_user:
        key = "owned_user:%s" % config.owned_user
        found: List[str] = []
        page = 1
        try:
            while True:
                rows = client.get("users/%s/repos?type=owner&sort=full_name&per_page=100&page=%d" % (config.owned_user, page))
                if not isinstance(rows, list):
                    raise GitHubClientError("unexpected response from GitHub")
                found.extend(str(row["full_name"]) for row in rows if not row["fork"] and not row["private"])
                if len(rows) < 100 or len(found) > config.max_repositories:
                    break
                page += 1
            statuses[key] = "ok"
        except (GitHubClientError, KeyError, TypeError) as exc:
            statuses[key] = "stale_error"
            errors[key] = str(exc)
            prefix = config.owned_user.lower() + "/"
            found.extend(item.repo for item in (previous.repositories if previous else [])
                         if item.repo.lower().startswith(prefix))
        names.extend(found)
    unique: Dict[str, str] = {}
    for name in names:
        unique.setdefault(name.lower(), name)
    result = list(unique.values())
    if len(result) > config.max_repositories:
        statuses["owned_repositories"] = "truncated"
        errors["owned_repositories"] = "only the first %d repositories were read (max_repositories)" % config.max_repositories
    return result[:config.max_repositories]


def _read_owned(client: GitHubClient, config: GuardianConfig, repo: str, now: dt.datetime) -> Tuple[Any, Dict[str, Any]]:
    try:
        view = client.fetch_repository(repo)
    except GitHubClientError as exc:
        return exc, {}
    return view, hygiene.read_repository(client, repo, view, config, now)


def _owned_snapshots(client: GitHubClient, config: GuardianConfig, names: Sequence[str], now: dt.datetime,
                     previous: Optional[PortfolioSnapshot], checker: LinkChecker) -> List[RepoSnapshot]:
    generated = iso_utc(now)
    old_repos = _previous_repo_map(previous)
    with ThreadPoolExecutor(WORKERS) as pool:
        reads = list(pool.map(lambda repo: _read_owned(client, config, repo, now), names))
    outcomes = hygiene.finish({repo: work for repo, (_, work) in zip(names, reads)}, checker)
    result: List[RepoSnapshot] = []
    for repo, (view, _) in zip(names, reads):
        old = old_repos.get(repo)
        found = outcomes[repo]
        if isinstance(view, GitHubClientError):
            item = RepoSnapshot(repo=repo, fetch_status="stale_error", error=str(view))
            if old:
                item.open_issues, item.open_prs, item.stars, item.forks = old.open_issues, old.open_prs, old.stars, old.forks
                item.fetched_at, item.archived = old.fetched_at, old.archived
            found = {check: hygiene.Outcome("unreadable", "the repository could not be read, see Fetch status") for check in HYGIENE_CHECKS if config.hygiene.get(check)}
        else:
            item = RepoSnapshot(repo=repo, open_issues=view["open_issues"], open_prs=view["open_prs"], stars=view["stars"],
                                forks=view["forks"], fetched_at=generated, archived=view["archived"])
        before = {entry.check: entry for entry in (old.hygiene if old else [])}
        item.hygiene = [hygiene.to_result(check, outcome, before.get(check), generated) for check, outcome in found.items()]
        result.append(item)
    return result


def analyze(client: GitHubClient, config: GuardianConfig, previous: Optional[PortfolioSnapshot] = None,
            now: Optional[dt.datetime] = None, checker: Optional[LinkChecker] = None) -> PortfolioSnapshot:
    now = now or utc_now()
    generated = iso_utc(now)
    checker = checker or LinkChecker(config.link_timeout, config.max_links)
    prs: List[PRSnapshot] = []
    statuses: Dict[str, str] = {}
    errors: Dict[str, str] = {}
    try:
        # One more than the limit, so that a list that was cut short can be told from a full one.
        rows = client.fetch_pull_requests(config.repositories, config.github_user, config.max_prs + 1) if config.repositories else []
        more = len(rows) > config.max_prs
        rows = rows[:config.max_prs]
        prs = [classify_pr(item, config.stale_days, config.github_user, config.bot_logins, now) for item in rows]
        statuses["pull_requests"] = "ok"
        if not config.repositories or not (config.github_user or rows):
            statuses["pull_requests"] = "not_configured"
        elif more:
            statuses["pull_requests"] = "truncated"
            errors["pull_requests"] = ("only the first %d open pull requests were read (max_prs); those of repositories "
                                       "later in the list may be missing" % config.max_prs)
    except (GitHubClientError, AttributeError, TypeError, ValueError) as exc:
        statuses["pull_requests"] = "stale_error"
        errors["pull_requests"] = str(exc) if isinstance(exc, GitHubClientError) else "unexpected response from GitHub"
        if previous:
            prs = list(previous.prs)
            for item in prs:
                item.fetch_status = "stale_error"
    names = _list_owned(client, config, previous, statuses, errors)
    repositories = _owned_snapshots(client, config, names, now, previous, checker)
    for item in repositories:
        statuses["repo:%s" % item.repo] = item.fetch_status
        if item.error:
            errors["repo:%s" % item.repo] = item.error
    events = emit_events(prs, repositories, previous, generated)
    return PortfolioSnapshot(generated_at=generated, prs=prs, repositories=repositories, events=events,
                             fetch_status=statuses, fetch_errors=errors, api_calls=getattr(client, "calls", 0),
                             link_requests=checker.requests)


def _known_problems(result: Optional[HygieneResult]) -> Set[str]:
    if not result:
        return set()
    known = set(result.items) if result.status == "problem" else set()
    return known | (set(result.last_items) if result.last_status == "problem" else set())


def emit_events(prs: Sequence[PRSnapshot], repositories: Sequence[RepoSnapshot],
                previous: Optional[PortfolioSnapshot], generated: str) -> List[AlertEvent]:
    """Return conditions that were not present in the previous snapshot."""
    old_keys = {_event_key(status, pr.repo, pr.number) for pr in (previous.prs if previous else []) for status in pr.statuses}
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
        old_checks = {item.check: item for item in (before.hygiene if before else [])}
        for item in repo.hygiene:
            new = [name for name in item.items if name not in _known_problems(old_checks.get(item.check))]
            if item.status == "problem" and new:
                kind = "HYGIENE_%s" % item.check.upper()
                events.append(AlertEvent(key=_event_key(kind, repo.repo, None, ",".join(new)), kind=kind,
                                         message="%s %s" % (repo.repo, ", ".join(new)), repo=repo.repo, created_at=generated))
        if not before or repo.fetch_status != "ok":
            continue
        for field in ("open_issues", "open_prs", "stars", "forks"):
            now_value, old_value = getattr(repo, field), getattr(before, field)
            if now_value is None or old_value is None or now_value == old_value:
                continue
            delta = now_value - old_value
            kind = "REPO_%s_DELTA" % field.upper()
            events.append(AlertEvent(key=_event_key(kind, repo.repo, None, str(delta)), kind=kind, message="%s %s %+d" % (repo.repo, field, delta), repo=repo.repo, created_at=generated))
    return events
