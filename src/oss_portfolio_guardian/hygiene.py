"""Read-only hygiene checks for owned repositories.

A check that cannot be read is reported as ``unreadable`` (or ``partial`` when
only some of it is missing). It is never reported as ``ok``.
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import re
from typing import Any, Callable, Dict, Iterable, List, Mapping, NamedTuple, Optional, Sequence, Tuple
from urllib.parse import quote

from .config import HYGIENE_CHECKS, GuardianConfig
from .github_client import GitHubClient, GitHubClientError
from .links import LinkChecker, LinkResult, extract_links, is_public_url, split_links
from .models import HygieneResult

FAILED = {"failure", "timed_out", "startup_failure", "action_required"}
PASSED = {"success", "neutral"}
INCONCLUSIVE = {"cancelled", "skipped"}
MAINTAINER = {"OWNER", "MEMBER", "COLLABORATOR"}
MIN_COMMITS = 20
MAX_THREADS = 50
RUNS_PER_WORKFLOW = 20
_MALFORMED = (KeyError, TypeError, ValueError, AttributeError)  # binascii.Error is a ValueError


class Outcome(NamedTuple):
    status: str
    detail: str
    items: Sequence[str] = ()
    unjudged: Sequence[str] = ()


class WebWork(NamedTuple):
    """Links that wait for the shared link check."""

    homepage: str = ""
    readme: Sequence[Tuple[str, str]] = ()
    readme_broken: Sequence[str] = ()
    readme_unverified: Sequence[str] = ()
    readme_ok: int = 0
    readme_skipped: int = 0


def _summary(items: Sequence[str], limit: int = 8) -> str:
    text = "; ".join(items[:limit])
    return text + ("; and %d more" % (len(items) - limit) if len(items) > limit else "")


def _day(value: Any) -> str:
    return _time(value).date().isoformat()


def _time(value: Any) -> dt.datetime:
    return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _conclude(problems: Sequence[Tuple[str, str]], unknown: Sequence[str], good: str) -> Outcome:
    """Combine findings. Anything unknown keeps the result away from ``ok``."""
    missing = "not verified: " + _summary(unknown) if unknown else ""
    if problems:
        text = _summary([text for _, text in problems])
        return Outcome("problem", text + (" (%s)" % missing if missing else ""), [key for key, _ in problems])
    if unknown:
        return Outcome("partial", "%s; %s" % (good, missing) if good else missing)
    return Outcome("ok", good)


class RepoReader:
    """Reads one repository and remembers responses that several checks need."""

    def __init__(self, client: GitHubClient, repo: str, view: Mapping[str, Any], config: GuardianConfig,
                 now: dt.datetime) -> None:
        self.client = client
        self.repo = repo
        self.view = view
        self.config = config
        self.now = now
        self._memo: Dict[str, Any] = {}

    def get(self, suffix: str) -> Any:
        if suffix not in self._memo:
            try:
                self._memo[suffix] = self.client.get("repos/%s%s" % (self.repo, suffix))
            except GitHubClientError as exc:
                self._memo[suffix] = exc
        value = self._memo[suffix]
        if isinstance(value, GitHubClientError):
            raise value
        return value

    def rows(self, suffix: str) -> List[Any]:
        value = self.get(suffix)
        if not isinstance(value, list):
            raise GitHubClientError("unexpected response from GitHub")
        return value

    def text(self, value: Any) -> str:
        if not isinstance(value, Mapping) or value.get("encoding") != "base64":
            raise GitHubClientError("file content was not returned")
        data = base64.b64decode("".join(value["content"].split()), validate=True)
        if value.get("size", len(data)) != len(data):
            raise GitHubClientError("file content is incomplete")
        return data.decode("utf-8", "replace")

    def workflows(self) -> Tuple[List[Mapping[str, Any]], List[str]]:
        """Usable workflows, and what could not be read."""
        value = self.get("/actions/workflows?per_page=100")
        rows = value["workflows"]
        if not isinstance(rows, list):
            raise GitHubClientError("unexpected response from GitHub")
        unknown = []
        if value["total_count"] > len(rows):
            unknown.append("only %d of %d workflows were returned" % (len(rows), value["total_count"]))
        found = []
        for number, item in enumerate(rows, 1):
            if (not isinstance(item, Mapping) or not isinstance(item.get("id"), int)
                    or not all(item.get(key) and isinstance(item[key], str) for key in ("name", "path", "state"))):
                unknown.append("workflow entry %d is damaged" % number)
            elif item["state"] != "deleted":
                found.append(item)
        return found, unknown

    def tree(self) -> Mapping[str, Any]:
        return self.get("/git/trees/%s?recursive=1" % quote(self.view["branch"], safe=""))

    # Checks -----------------------------------------------------------------

    def ci(self) -> Outcome:
        workflows, unknown = self.workflows()
        if not (workflows or unknown):
            return Outcome("not_applicable", "no GitHub Actions workflows")
        problems: List[Tuple[str, str]] = []
        passed: List[str] = []
        silent: List[str] = []
        for workflow in workflows:
            name = workflow["name"]
            try:
                state, text = self._last_run(workflow)
            except (GitHubClientError, *_MALFORMED) as exc:
                state, text = "unknown", _reason(exc)
            if workflow["state"].startswith("disabled"):
                text += " (workflow is disabled)"
            if state == "failed":
                problems.append((workflow["path"], "%s: %s" % (name, text)))
            elif state == "unknown":
                unknown.append("%s: %s" % (name, text))
            elif state == "passed":
                passed.append(text)
            else:
                silent.append(name)
        note = "no conclusive run on %s: %s" % (self.view["branch"], "; ".join(silent)) if silent else ""
        if not (problems or unknown or passed):
            return Outcome("not_applicable", note, unjudged=silent)
        result = _conclude(problems, unknown, "%d workflow(s) passed on %s" % (len(passed), self.view["branch"]) if passed else "")
        return result._replace(detail="%s; %s" % (result.detail, note), unjudged=silent) if silent else result

    def _last_run(self, workflow: Mapping[str, Any]) -> Tuple[str, str]:
        value = self.get("/actions/workflows/%d/runs?branch=%s&per_page=%d" % (
            workflow["id"], quote(self.view["branch"], safe=""), RUNS_PER_WORKFLOW))
        # A pull request from a fork can use the same branch name; it is not the default branch.
        runs = [run for run in value["workflow_runs"] if not str(run["event"]).startswith("pull_request")]
        finished = [run for run in runs if run["status"] == "completed" and run["conclusion"] not in INCONCLUSIVE]
        if not finished:
            if value["total_count"] > len(value["workflow_runs"]):
                return "unknown", "no conclusive run among the latest %d" % len(value["workflow_runs"])
            return "none", ""
        latest = finished[0]
        if latest["conclusion"] in PASSED:
            return "passed", "passed on %s" % _day(latest["created_at"])
        if latest["conclusion"] not in FAILED:
            return "unknown", "conclusion %r" % latest["conclusion"]
        streak = 0
        for run in finished:
            if run["conclusion"] not in FAILED:
                break
            streak += 1
        text = "%s on %s" % (latest["conclusion"], _day(latest["created_at"]))
        if streak > 1:
            more = streak == len(finished) and value["total_count"] > len(value["workflow_runs"])
            text += ", %s%d failures in a row" % ("at least " if more else "", streak)
        return "failed", text

    def disabled_workflows(self) -> Outcome:
        workflows, unknown = self.workflows()
        if not (workflows or unknown):
            return Outcome("not_applicable", "no GitHub Actions workflows")
        problems = [(item["path"], "%s: %s" % (item["name"], item["state"]))
                    for item in workflows if item["state"].startswith("disabled")]
        unknown += ["%s: state %s" % (item["name"], item["state"]) for item in workflows
                    if item["state"] != "active" and not item["state"].startswith("disabled")]
        return _conclude(problems, unknown, "%d workflow(s) active" % sum(item["state"] == "active" for item in workflows))

    def secret_scanning(self) -> Outcome:
        settings = self.get("").get("security_and_analysis")
        scanning = settings.get("secret_scanning") if isinstance(settings, Mapping) else None
        if not isinstance(scanning, Mapping):
            return Outcome("unreadable", "GitHub shows this setting only to repository administrators")
        if scanning["status"] == "enabled":
            return Outcome("ok", "secret scanning is on")
        if scanning["status"] == "disabled":
            return Outcome("problem", "secret scanning is off", ["secret_scanning"])
        return Outcome("unreadable", "secret scanning status is %r" % scanning["status"])

    def license(self) -> Outcome:
        key = self.view["license"]
        if not key:
            return Outcome("problem", "GitHub finds no license file", ["license"])
        return Outcome("ok", "license file present, type not recognised by GitHub" if key == "other" else key)

    def release(self) -> Outcome:
        if self.view["release"]:
            return Outcome("ok", "latest release %s" % self.view["release"])
        declared, unknown = self._declared_versions()
        if not declared:
            if unknown:
                return Outcome("unreadable", "not verified: " + _summary(unknown))
            return Outcome("not_applicable", "no version is declared")
        tags = self.rows("/tags?per_page=100")
        if tags:
            return Outcome("ok", "tag %s exists, no GitHub release" % tags[0]["name"])
        path, version = declared[0]
        return Outcome("problem", "%s declares version %s but there is no release or tag" % (path, version), ["release"])

    def _declared_versions(self) -> Tuple[List[Tuple[str, str]], List[str]]:
        names = {item["path"] for item in self.tree()["tree"] if item["type"] == "blob"}
        unknown = ["the file list is incomplete"] if self.tree().get("truncated") else []
        declared: List[Tuple[str, str]] = []
        for path, parser in VERSION_FILES:
            if path not in names or declared:
                continue
            try:
                version = parser(self.text(self.get("/contents/%s" % path)))
            except (GitHubClientError, *_MALFORMED) as exc:
                unknown.append("%s: %s" % (path, _reason(exc)))
                continue
            if version and version != "0.0.0":
                declared.append((path, version))
        return declared, unknown

    def bot_commits(self) -> Outcome:
        commits = self.rows("/commits?sha=%s&per_page=100" % quote(self.view["branch"], safe=""))
        if len(commits) < MIN_COMMITS:
            return Outcome("not_applicable", "only %d commits" % len(commits))
        bots: Dict[str, int] = {}
        for commit in commits:
            name = _bot_author(commit, self.config.bot_logins)
            if name:
                bots[name] = bots.get(name, 0) + 1
        count = sum(bots.values())
        text = "%d of the last %d commits are by bots" % (count, len(commits))
        if count / len(commits) < self.config.bot_commit_ratio:
            return Outcome("ok", text)
        names = sorted(bots, key=lambda name: -bots[name])
        return Outcome("problem", "%s (%s)" % (text, ", ".join(names)), names)

    def unanswered(self) -> Outcome:
        expected = self.view["open_issues"] + self.view["open_prs"]
        if not expected:
            return Outcome("ok", "no open issues or pull requests")
        threads: List[Mapping[str, Any]] = []
        page = 1
        while True:
            rows = self.rows("/issues?state=open&per_page=100&page=%d" % page)
            threads.extend(rows)
            if len(rows) < 100 or page == 5:
                break
            page += 1
        unknown = []
        if len(threads) < expected:
            unknown.append("only %d of %d open threads were returned" % (len(threads), expected))
        limit = dt.timedelta(days=self.config.unanswered_days)
        old = []
        for item in threads:
            try:
                if not self._ours(item) and self.now - _time(item["created_at"]) >= limit:
                    old.append((int(item["number"]), item))
            except _MALFORMED as exc:
                number = item.get("number") if isinstance(item, Mapping) else None
                unknown.append("#%s: %s" % (number or "?", _reason(exc)))
        if len(old) > MAX_THREADS:
            unknown.append("%d older threads were not opened" % (len(old) - MAX_THREADS))
        problems: List[Tuple[str, str]] = []
        for number, item in old[:MAX_THREADS]:
            label = "#%d" % number
            try:
                since = self._waiting_since(item)
            except (GitHubClientError, *_MALFORMED) as exc:
                unknown.append("%s: %s" % (label, _reason(exc)))
                continue
            if since and self.now - since >= limit:
                problems.append((label, "%s has waited %d days for a maintainer reply" % (label, (self.now - since).days)))
        return _conclude(problems, unknown, "no outside thread has waited %d days" % self.config.unanswered_days)

    def _ours(self, entry: Mapping[str, Any]) -> bool:
        """True for maintainers and bots, whose messages do not wait for a reply."""
        return self._maintainer(entry) or _is_bot(entry.get("user"), self.config.bot_logins)

    def _maintainer(self, entry: Mapping[str, Any]) -> bool:
        login = str((entry.get("user") or {}).get("login") or "").lower()
        known = {self.repo.split("/")[0].lower(), self.config.github_user.lower(), self.config.owned_user.lower()} - {""}
        return entry.get("author_association") in MAINTAINER or login in known

    def _waiting_since(self, item: Mapping[str, Any]) -> Optional[dt.datetime]:
        """Time of the oldest outside message after the last maintainer reply."""
        messages = [(_time(item["created_at"]), False)]
        sources = []
        if item["comments"]:
            sources.append(("/issues/%d/comments" % item["number"], "created_at"))
        if "pull_request" in item:
            sources.append(("/pulls/%d/reviews" % item["number"], "submitted_at"))
        for path, key in sources:
            count = 0
            for page in range(1, 11):
                rows = self.rows("%s?per_page=100&page=%d" % (path, page))
                count += len(rows)
                for row in rows:
                    if row.get("state") == "PENDING":  # a review that was not sent yet has no date
                        continue
                    when = _time(row[key])
                    if not _is_bot(row.get("user"), self.config.bot_logins):
                        messages.append((when, self._maintainer(row)))
                if len(rows) < 100:
                    break
            else:
                raise GitHubClientError("more than 1000 replies")
            if key == "created_at" and count < item["comments"]:
                raise GitHubClientError("only %d of %d replies were returned" % (count, item["comments"]))
        last_reply = max((when for when, ours in messages if ours), default=None)
        waiting = [when for when, ours in messages if not ours and (last_reply is None or when > last_reply)]
        return min(waiting) if waiting else None

    # Links ------------------------------------------------------------------

    def homepage_work(self) -> str:
        url = self.view["homepage"]
        return url if not url or re.match(r"https?://", url, re.I) else "https://" + url

    def readme_work(self) -> WebWork:
        value = self.get("/readme")
        path = value["path"]
        if not isinstance(path, str) or not path:
            raise GitHubClientError("unexpected response from GitHub")
        web, paths, skipped = split_links(extract_links(self.text(value)), self.repo, self.view["branch"], path)
        broken: List[str] = []
        unverified: List[str] = []
        good = 0
        if paths:
            try:
                tree = self.tree()
                known = {item["path"] for item in tree["tree"]} | {""}
                modules = tuple(item["path"] + "/" for item in tree["tree"] if item["type"] == "commit")
                for target, name in paths:
                    if name in known:
                        good += 1
                    elif tree.get("truncated") or name.startswith(modules or ("\0",)):
                        unverified.append(target)
                    else:
                        broken.append(target)
            except GitHubClientError as exc:
                unverified.extend("%s: %s" % (target, exc) for target, _ in paths)
        return WebWork(readme=web, readme_broken=broken, readme_unverified=unverified, readme_ok=good,
                       readme_skipped=len(skipped))


def _is_bot(user: Any, configured: Iterable[str]) -> bool:
    if not isinstance(user, Mapping):
        return False
    login = str(user.get("login") or "").lower()
    return user.get("type") == "Bot" or login.endswith("[bot]") or login in {name.lower() for name in configured}


def _bot_author(commit: Mapping[str, Any], configured: Iterable[str]) -> str:
    author = commit["author"]
    if _is_bot(author, configured):
        return str(author["login"])
    # Commits whose address is not linked to an account only carry a name.
    name = str(commit["commit"]["author"]["name"])
    if not author and (name.lower().endswith("[bot]") or name.lower() in {item.lower() for item in configured}):
        return name
    return ""


def _section_version(section: str) -> Callable[[str], str]:
    def parse(text: str) -> str:
        current = ""
        for line in text.splitlines():
            header = re.match(r"\s*\[([^\[\]]+)\]\s*(?:#.*)?$", line)
            if header:
                current = header.group(1).strip()
            elif current in section.split("|"):
                found = re.match(r"\s*version\s*=\s*[\"']?([^\"'\s#]+)", line)
                if found and not found.group(1).startswith(("attr:", "file:", "{")):
                    return found.group(1)
        return ""
    return parse


def _package_json_version(text: str) -> str:
    data = json.loads(text)
    # A private package is never published, so its version is only a placeholder.
    return "" if not isinstance(data, dict) or data.get("private") else str(data.get("version") or "")


def _pattern_version(pattern: str) -> Callable[[str], str]:
    def parse(text: str) -> str:
        found = re.search(pattern, text, re.M)
        return found.group(1) if found else ""
    return parse


VERSION_FILES: Tuple[Tuple[str, Callable[[str], str]], ...] = (
    ("pyproject.toml", _section_version("project|tool.poetry")),
    ("setup.cfg", _section_version("metadata")),
    ("setup.py", _pattern_version(r"\bversion\s*=\s*[\"']([^\"']+)[\"']")),
    ("package.json", _package_json_version),
    ("Cargo.toml", _section_version("package|workspace.package")),
    ("CITATION.cff", _pattern_version(r"^version:\s*[\"']?([^\"'\s#]+)")),
)


def _reason(exc: Exception) -> str:
    return str(exc) if isinstance(exc, GitHubClientError) else "unexpected response from GitHub (%s)" % type(exc).__name__


def _guarded(call: Callable[[], Any]) -> Any:
    try:
        return call()
    except (GitHubClientError, *_MALFORMED) as exc:
        return Outcome("unreadable", _reason(exc))


def read_repository(client: GitHubClient, repo: str, view: Mapping[str, Any], config: GuardianConfig,
                    now: dt.datetime) -> Dict[str, Any]:
    """Run the GitHub part of every enabled check. Link checks return their pending work."""
    reader = RepoReader(client, repo, view, config, now)
    results: Dict[str, Any] = {}
    for check in HYGIENE_CHECKS:
        if not config.hygiene.get(check):
            continue
        if check == "homepage":
            url = reader.homepage_work()
            if not url:
                results[check] = Outcome("not_applicable", "no homepage is set")
            elif not is_public_url(url):
                results[check] = Outcome("unreadable", "%s is not a public web address" % url)
            else:
                results[check] = WebWork(homepage=url)
        elif view["empty"] and check in ("readme_links", "release", "bot_commits", "ci", "disabled_workflows"):
            results[check] = Outcome("not_applicable", "the repository is empty")
        elif check == "readme_links":
            result = _guarded(reader.readme_work)
            results[check] = result
            error = reader._memo.get("/readme")
            if isinstance(error, GitHubClientError) and error.status == 404:
                results[check] = Outcome("not_applicable", "no README")
        else:
            results[check] = _guarded(getattr(reader, check))
    return results


def _homepage_outcome(url: str, result: LinkResult) -> Outcome:
    text = "%s: %s" % (url, result.detail)
    if result.state == "ok":
        return Outcome("ok", text)
    if result.state == "broken" or result.status >= 500:
        return Outcome("problem", text, [url])
    return Outcome("unreadable", text)


def _readme_outcome(work: WebWork, links: Mapping[str, LinkResult]) -> Outcome:
    broken = [(target, "%s: no such file" % target) for target in work.readme_broken]
    unknown = list(work.readme_unverified)
    good = work.readme_ok
    for target, url in work.readme:
        result = links[url]
        if result.state == "ok":
            good += 1
        elif result.state == "broken":
            broken.append((target, "%s: %s" % (target, result.detail)))
        else:
            unknown.append("%s: %s" % (target, result.detail))
    if not (good or broken or unknown):
        return Outcome("not_applicable", "no links to check")
    text = "%d link(s) open" % good
    if work.readme_skipped:
        text += ", %d local or example address(es) skipped" % work.readme_skipped
    return _conclude(broken, unknown, text)


def finish(collected: Mapping[str, Mapping[str, Any]], checker: LinkChecker) -> Dict[str, Dict[str, Outcome]]:
    """Check all links of all repositories together, then settle the waiting results."""
    urls: List[str] = []
    for results in collected.values():
        for value in results.values():
            if isinstance(value, WebWork):
                urls.extend([value.homepage] if value.homepage else [url for _, url in value.readme])
    links = checker.check(urls)
    done: Dict[str, Dict[str, Outcome]] = {}
    for repo, results in collected.items():
        done[repo] = {}
        for check, value in results.items():
            if isinstance(value, WebWork):
                value = _homepage_outcome(value.homepage, links[value.homepage]) if value.homepage else _readme_outcome(value, links)
            done[repo][check] = value
    return done


def to_result(check: str, outcome: Outcome, previous: Optional[HygieneResult], when: str) -> HygieneResult:
    """Attach the last readable result when this run could not read everything."""
    result = HygieneResult(check, outcome.status, outcome.detail, list(outcome.items), when, unjudged=list(outcome.unjudged))
    if previous and outcome.status in ("unreadable", "partial"):
        if previous.status in ("unreadable", "partial") and previous.last_status:
            result.last_status, result.last_detail = previous.last_status, previous.last_detail
            result.last_items, result.last_checked_at = list(previous.last_items), previous.last_checked_at
        elif previous.status != "unreadable" and not outcome.status == previous.status == "partial":
            result.last_status, result.last_detail = previous.status, previous.detail
            result.last_items, result.last_checked_at = list(previous.items), previous.checked_at
    return result
