"""Command-line interface for the read-only guardian."""
from __future__ import annotations

import argparse
import base64
import sys
from pathlib import Path
from typing import Optional, Sequence

from .analyzer import analyze
from .config import ConfigError, GuardianConfig, load_config, write_template
from .github_client import FakeGitHubClient, GhCliClient
from .models import PortfolioSnapshot
from .renderer import render_json, render_markdown
from .storage import LockError, StateStore


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="oss-guardian", description="Read-only open-source portfolio health reports")
    sub = parser.add_subparsers(dest="command", required=True)
    sync = sub.add_parser("sync", help="fetch a report and update local state")
    sync.add_argument("--config", default="guardian-config.json")
    sync.add_argument("--dry-run", action="store_true", help="do not write state or output files")
    sync.add_argument("--output-md", help="write the Markdown report to this path")
    sync.add_argument("--json", action="store_true", help="print JSON instead of Markdown")
    init = sub.add_parser("init-config", help="write a synthetic configuration template")
    init.add_argument("--path", default="guardian-config.json")
    validate = sub.add_parser("validate-config", help="validate a configuration file")
    validate.add_argument("--config", default="guardian-config.json")
    sub.add_parser("demo", help="render a deterministic offline example")
    return parser


def _demo_snapshot() -> PortfolioSnapshot:
    repo = "example-user/demo-tool"
    api = "repos/%s" % repo
    config = GuardianConfig.from_mapping({
        "repositories": ["example-org/example-lib"], "owned_repositories": [repo], "github_user": "example-user"})
    readme = base64.b64encode(b"[guide](docs/guide.md) and [notes](docs/missing.md)").decode("ascii")
    client = FakeGitHubClient(
        prs=[{"repo": "example-org/example-lib", "number": 7, "title": "Improve docs", "url": "https://github.com/example-org/example-lib/pull/7", "updatedAt": "2099-01-01T00:00:00Z", "state": "OPEN"}],
        repositories={repo: {
            "nameWithOwner": repo, "issues": {"totalCount": 0}, "pullRequests": {"totalCount": 0},
            "stargazerCount": 12, "forkCount": 2, "defaultBranchRef": {"name": "main"}, "isArchived": False,
            "isEmpty": False, "homepageUrl": "", "licenseInfo": {"key": "mit"}, "latestRelease": {"tagName": "v1.0.0"}}},
        api={
            api: {},
            api + "/actions/workflows?per_page=100": {"total_count": 1, "workflows": [
                {"id": 1, "name": "tests", "path": ".github/workflows/tests.yml", "state": "active"}]},
            api + "/actions/workflows/1/runs?branch=main&per_page=20": {"total_count": 1, "workflow_runs": [
                {"event": "push", "status": "completed", "conclusion": "failure", "created_at": "2026-01-02T00:00:00Z"}]},
            api + "/git/trees/main?recursive=1": {"truncated": False, "tree": [
                {"path": "README.md", "type": "blob"}, {"path": "docs/guide.md", "type": "blob"}]},
            api + "/readme": {"path": "README.md", "encoding": "base64", "content": readme},
            api + "/commits?sha=main&per_page=100": [],
        },
    )
    return analyze(client, config)


def _print_snapshot(snapshot: PortfolioSnapshot, as_json: bool = False) -> None:
    sys.stdout.write(render_json(snapshot) if as_json else render_markdown(snapshot))


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "init-config":
            write_template(args.path)
            print("wrote %s" % args.path)
            return 0
        if args.command == "validate-config":
            config = load_config(args.config)
            print("valid configuration: %d tracked repositories, %d owned repositories%s" % (
                len(config.repositories), len(config.owned_repositories),
                ", plus all public repositories of %s" % config.owned_user if config.owned_user else ""))
            return 0
        if args.command == "demo":
            _print_snapshot(_demo_snapshot())
            return 0
        config = load_config(args.config)
        client = GhCliClient(timeout=config.gh_timeout, max_calls=config.max_api_calls)
        state = StateStore(config.state_path, config.lock_path, timeout=0)
        with state:
            previous_raw = state.load()
            previous = PortfolioSnapshot.from_mapping(previous_raw) if previous_raw else None
            snapshot = analyze(client, config, previous=previous)
            if not args.dry_run:
                state.save(snapshot.to_dict())
        if args.output_md and not args.dry_run:
            Path(args.output_md).parent.mkdir(parents=True, exist_ok=True)
            Path(args.output_md).write_text(render_markdown(snapshot), encoding="utf-8")
        _print_snapshot(snapshot, args.json)
        return 0
    except (ConfigError, LockError) as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
