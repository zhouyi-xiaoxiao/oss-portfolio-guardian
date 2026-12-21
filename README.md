# OSS Portfolio Guardian

OSS Portfolio Guardian is a small, read-only monitor for open-source pull requests and maintained repositories. It turns GitHub metadata into a repeatable Markdown or JSON report with clear status labels, stale-work warnings, feedback filtering, repository count deltas, and safe local state handling.

The package uses only the Python 3.9+ standard library at runtime. GitHub access is optional and uses the installed `gh` command. The tool never writes to GitHub.

## Quickstart

```bash
python -m pip install .
oss-guardian init-config --path guardian-config.json
# Edit the synthetic example values for your own repositories.
oss-guardian validate-config --config guardian-config.json
oss-guardian sync --config guardian-config.json --output-md report.md
```

An offline report is available before any GitHub setup.

```bash
oss-guardian demo
```

Plain unittest discovery works from a checkout.

```bash
python3 -m unittest discover -s tests -v
```

## What it reports

- `ALL_GREEN` when no configured risk signal is present
- `CI_FAILURE` for failed, timed-out, or action-required checks
- `MERGE_CONFLICT` for conflicting merge state or a matching label
- `CHANGES_REQUESTED` for a requested change review
- `CLA_BLOCKED` for an unsigned contributor agreement signal
- `HUMAN_FEEDBACK` for non-bot comments and reviews, excluding the configured author
- `STALE_Nd` when the last update is at least the configured number of days old
- Issue, pull request, star, and fork counts for configured maintained repositories

Transient GitHub read failures mark the affected section as `stale_error` and retain the last successful counts. Alerts are fingerprinted so the same condition is not emitted on every run.

## Configuration

`repositories` lists repositories whose open pull requests should be inspected. `owned_repositories` lists repositories whose public counts should be tracked. All repository values use `org/name` form.

`github_user` identifies the author whose pull requests are selected. `stale_days`, `bot_logins`, `gh_timeout`, `max_prs`, and `max_repositories` control classification and bounded reads. `state_path` and `lock_path` select the local JSON state file and single-instance lock file. Relative paths are resolved by the current working directory.

See [`examples/config.example.json`](examples/config.example.json) for a complete synthetic configuration.

## Read-only and privacy boundaries

The GitHub client invokes `gh pr list` and `gh repo view` only. It does not run comment, issue, pull request, label, merge, or review mutations. No credentials are stored by this package. GitHub CLI authentication remains under the CLI's own controls.

State is written atomically, and a filesystem lock prevents overlapping syncs. Reports contain repository metadata returned by GitHub and should be handled according to the privacy policy of the environment where they are stored.

## FAQ

### Can I run it without GitHub CLI?

Yes. `demo` is fully offline, and `FakeGitHubClient` supports deterministic integration tests. A live `sync` needs a working `gh` executable and an authenticated read session.

### Does it comment on pull requests?

No. All GitHub operations are read-only.

### Why does a report say `stale_error`?

A bounded API or CLI read failed. The report keeps the last successful repository counts and marks the data as stale until a later read succeeds.

### How do I change the stale threshold?

Set `stale_days` in the JSON configuration and run `validate-config` before the next sync.

### Can I consume machine-readable output?

Use `oss-guardian sync --json` or serialize the state file. Both use stable JSON keys for snapshots, events, and fetch status.

## Development

The project has no runtime dependencies. CI tests Python 3.9, 3.11, and 3.13, runs unittest discovery, compiles source and tests, exercises the CLI, and scans tracked example and source files for accidental local paths.

Contributions should preserve the read-only boundary, standard-library runtime, atomic state semantics, and synthetic examples.

## Related Repositories & Author

Created by [Xiaoxiao Zhouyi](https://zhouyixiaoxiao.com/). Related work includes [tana-audit-harness](https://github.com/zhouyi-xiaoxiao/tana-audit-harness), [cascaded-bt-ucb-router](https://github.com/zhouyi-xiaoxiao/cascaded-bt-ucb-router), and [research-agent-skills](https://github.com/zhouyi-xiaoxiao/research-agent-skills).
