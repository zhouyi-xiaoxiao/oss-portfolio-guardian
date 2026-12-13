"""Markdown and JSON renderers."""
from __future__ import annotations

import json
from typing import Any, Dict

from .models import PortfolioSnapshot


def render_json(snapshot: PortfolioSnapshot) -> str:
    return json.dumps(snapshot.to_dict(), indent=2, ensure_ascii=False, sort_keys=True) + "\n"


def render_markdown(snapshot: PortfolioSnapshot) -> str:
    lines = ["# OSS portfolio report", "", "Generated: `%s`" % snapshot.generated_at, ""]
    lines += ["## Pull requests", ""]
    if not snapshot.prs:
        lines.append("No open pull requests were returned.")
    else:
        lines.append("| Repository | PR | Status | Idle days | Fetch |")
        lines.append("| --- | ---: | --- | ---: | --- |")
        for pr in snapshot.prs:
            link = "[%s](%s)" % (pr.title or "untitled", pr.url) if pr.url else (pr.title or "untitled")
            lines.append("| `%s` | %s | %s | %d | %s |" % (pr.repo, pr.number, ", ".join(pr.statuses), pr.idle_days, pr.fetch_status))
    lines += ["", "## Owned repositories", ""]
    if not snapshot.repositories:
        lines.append("No owned repositories are configured.")
    else:
        lines.append("| Repository | Issues | PRs | Stars | Forks | Fetch |")
        lines.append("| --- | ---: | ---: | ---: | ---: | --- |")
        for repo in snapshot.repositories:
            lines.append("| `%s` | %d | %d | %d | %d | %s |" % (repo.repo, repo.open_issues, repo.open_prs, repo.stars, repo.forks, repo.fetch_status))
    lines += ["", "## New alerts", ""]
    if not snapshot.events:
        lines.append("No new alerts.")
    else:
        for event in snapshot.events:
            lines.append("- **%s** %s" % (event.kind, event.message))
    lines += ["", "## Fetch status", ""]
    for key, value in sorted(snapshot.fetch_status.items()):
        lines.append("- `%s`: `%s`" % (key, value))
    return "\n".join(lines) + "\n"
