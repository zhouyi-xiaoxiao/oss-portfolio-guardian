"""Markdown and JSON renderers."""
from __future__ import annotations

import json
import re
from typing import List, Optional

from .config import HYGIENE_CHECKS
from .models import HygieneResult, PortfolioSnapshot, RepoSnapshot

TITLES = {
    "ci": "CI on the default branch",
    "disabled_workflows": "Disabled workflows",
    "homepage": "Homepage",
    "secret_scanning": "Secret scanning",
    "unanswered": "Unanswered issues and pull requests",
    "license": "License",
    "readme_links": "README links",
    "release": "Release or tag",
    "bot_commits": "Bot commits",
}
CELLS = {"ok": "ok", "problem": "**problem**", "partial": "partial", "unreadable": "unreadable", "not_applicable": "n/a"}


def render_json(snapshot: PortfolioSnapshot) -> str:
    return json.dumps(snapshot.to_dict(), indent=2, ensure_ascii=False, sort_keys=True) + "\n"


def _text(value: object) -> str:
    """Make text from GitHub safe inside a table cell or list item."""
    return re.sub(r"([\\`*_\[\]<>|])", r"\\\1", " ".join(str(value).split()))


def _count(value: Optional[int]) -> str:
    return "unknown" if value is None else str(value)


def _fetch(repo: RepoSnapshot) -> str:
    if repo.fetch_status == "ok":
        return "ok"
    return "%s, %s" % (repo.fetch_status, "counts from %s" % repo.fetched_at if repo.fetched_at else "never read")


def _entry(repo: RepoSnapshot, item: HygieneResult) -> str:
    line = "- `%s`%s: %s" % (repo.repo, " (archived)" if repo.archived else "", _text(item.detail))
    if item.last_status and item.status != "problem":
        line += ". Last result, %s: %s, %s" % (item.last_checked_at, item.last_status.replace("_", " "), _text(item.last_detail))
    return line


def _hygiene(repositories: List[RepoSnapshot]) -> List[str]:
    found = [(repo, item) for repo in repositories for item in repo.hygiene]
    checks = [check for check in HYGIENE_CHECKS if any(item.check == check for _, item in found)]
    if not checks:
        return []
    lines = ["", "## Repository hygiene", "",
             "| Repository | %s |" % " | ".join(TITLES[check] for check in checks), "| --- |%s" % (" --- |" * len(checks))]
    for repo in repositories:
        cells = {item.check: CELLS.get(item.status, "unreadable") for item in repo.hygiene}
        lines.append("| `%s` | %s |" % (repo.repo, " | ".join(cells.get(check, "off") for check in checks)))
    for title, statuses in (("Problems", ("problem",)), ("Not fully read", ("partial", "unreadable"))):
        lines += ["", "### %s" % title]
        chosen = [(repo, item) for repo, item in found if item.status in statuses]
        if not chosen:
            missing = title == "Problems" and any(item.status in ("partial", "unreadable") for _, item in found)
            lines += ["", "None found in this run, but some checks could not be read. See below." if missing else "None."]
        for check in checks:
            rows = [_entry(repo, item) for repo, item in chosen if item.check == check]
            if rows:
                lines += ["", "**%s**" % TITLES[check], ""] + rows
    # Problems and partial results already show this in their own entry.
    rows = [_entry(repo, item) for repo, item in found if item.unjudged and item.status in ("ok", "not_applicable")]
    if rows:
        lines += ["", "### No result to judge", ""] + rows
    return lines


def render_markdown(snapshot: PortfolioSnapshot) -> str:
    lines = ["# OSS portfolio report", "", "Generated: `%s`" % snapshot.generated_at, ""]
    if "stale_error" in snapshot.fetch_status.values():
        lines += ["Some data could not be read in this run. Rows marked `stale_error` show the last values that were read.", ""]
    lines += ["## Pull requests", ""]
    if snapshot.fetch_status.get("pull_requests") == "not_configured":
        lines.append("Pull request tracking is not configured.")
    elif not snapshot.prs:
        failed = snapshot.fetch_status.get("pull_requests") == "stale_error"
        lines.append("Pull requests could not be read." if failed else "No open pull requests were returned.")
    else:
        lines.append("| Repository | PR | Title | Status | Idle days | Fetch |")
        lines.append("| --- | ---: | --- | --- | ---: | --- |")
        for pr in snapshot.prs:
            title = _text(pr.title or "untitled")
            link = "[%s](%s)" % (title, pr.url) if pr.url else title
            lines.append("| `%s` | %s | %s | %s | %d | %s |" % (pr.repo, pr.number, link, ", ".join(pr.statuses), pr.idle_days, pr.fetch_status))
        if snapshot.fetch_status.get("pull_requests") == "truncated":
            lines += ["", "Only the first %d open pull requests are listed, see Fetch status." % len(snapshot.prs)]
    lines += ["", "## Owned repositories", ""]
    if not snapshot.repositories:
        listed = [value for key, value in snapshot.fetch_status.items() if key.startswith("owned_user:")]
        if "stale_error" in listed:
            lines.append("The repository list could not be read.")
        else:
            lines.append("No public non-fork repositories were found." if listed else "No owned repositories are configured.")
    else:
        lines.append("| Repository | Issues | PRs | Stars | Forks | Fetch |")
        lines.append("| --- | ---: | ---: | ---: | ---: | --- |")
        for repo in snapshot.repositories:
            lines.append("| `%s`%s | %s | %s | %s | %s | %s |" % (
                repo.repo, " (archived)" if repo.archived else "", _count(repo.open_issues), _count(repo.open_prs),
                _count(repo.stars), _count(repo.forks), _fetch(repo)))
        lines += _hygiene(snapshot.repositories)
    lines += ["", "## New alerts", ""]
    if not snapshot.events:
        lines.append("No new alerts.")
    else:
        for event in snapshot.events:
            lines.append("- **%s** %s" % (event.kind, _text(event.message)))
    lines += ["", "## Fetch status", ""]
    for key, value in sorted(snapshot.fetch_status.items()):
        error = snapshot.fetch_errors.get(key)
        lines.append("- `%s`: `%s`%s" % (key, value, " " + _text(error) if error else ""))
    lines += ["", "GitHub calls: %d. Links requested: %d." % (snapshot.api_calls, snapshot.link_requests)]
    return "\n".join(lines) + "\n"
