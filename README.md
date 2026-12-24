# OSS Portfolio Guardian

A read-only command that reports on your open pull requests in other projects and on the state of the repositories you maintain. The report is Markdown or JSON.

It needs Python 3.9 or newer and has no other Python dependencies. Live reports use the installed [GitHub CLI](https://cli.github.com/) (`gh`) and its login.

## Quickstart

```bash
python -m pip install .
oss-guardian demo
oss-guardian init-config --path guardian-config.json
oss-guardian validate-config --config guardian-config.json
```

`demo` prints a sample report without using the network. Before the first real run, replace the example names in `guardian-config.json` with your own.

```bash
oss-guardian sync --config guardian-config.json --output-md report.md
oss-guardian sync --config guardian-config.json --json > report.json
```

To check every public repository of one account, this is a complete configuration:

```json
{"owned_user": "your-login"}
```

## Pull requests

For each repository in `repositories`, the report lists the open pull requests written by `github_user`:

- `CI_FAILURE`: a check failed, timed out or needs action
- `MERGE_CONFLICT`: GitHub reports a conflict, or the pull request has a `merge-conflict` label
- `CHANGES_REQUESTED`: a reviewer asked for changes
- `CLA_BLOCKED`: a contributor agreement is not signed
- `HUMAN_FEEDBACK`: somebody other than you or a bot commented or reviewed
- `STALE_nD`: no update for `n` days, once `n` reaches `stale_days`
- `ALL_GREEN`: none of the above

## Repositories you maintain

These are the repositories in `owned_repositories`, plus all public, non-fork repositories of `owned_user`. The report shows open issues, open pull requests, stars and forks, and runs these checks:

| Switch | Reports a problem when |
| --- | --- |
| `ci` | the latest finished GitHub Actions run of a workflow on the default branch failed (cancelled and skipped runs are passed over; a workflow with no other run is listed under "No result to judge") |
| `disabled_workflows` | a workflow is disabled, by a person or by GitHub after inactivity |
| `homepage` | the homepage set on GitHub answers 404, 410 or a server error, its host name does not exist, it refuses the connection, or its certificate is invalid |
| `secret_scanning` | GitHub secret scanning is off |
| `unanswered` | an issue or pull request from outside has waited `unanswered_days` for a maintainer |
| `license` | GitHub finds no license file |
| `readme_links` | a README link answers 404 or 410, its host name does not exist, it refuses the connection or its certificate is invalid, or a relative link points to a missing file |
| `release` | a version is declared in `pyproject.toml`, `setup.cfg`, `setup.py`, `package.json`, `Cargo.toml` or `CITATION.cff`, but there is no release and no tag |
| `bot_commits` | bots wrote at least `bot_commit_ratio` of the last 100 commits (repositories with fewer than 20 commits are not judged) |

All checks are on by default. Switch one off like this:

```json
{"owned_user": "your-login", "hygiene": {"readme_links": false, "homepage": false}}
```

Each check ends as `ok`, `problem`, `n/a`, `partial` or `unreadable`. `unreadable` means that GitHub or the website did not give an answer, for example because your login may not see the setting. `partial` means that no problem was found but part of the check could not be read. Some sites refuse automated requests, so their links stay unverified.

## When a read fails

A failed read never turns into a zero or an `ok`. The row is marked `stale_error`, the last numbers stay with the time they were read, and a check that could not be read shows its last result and date. A repository that has never been read shows `unknown`.

After a rate-limit or login error, or three network failures in a row, the run stops asking GitHub and marks the rest as not read. `sync` still exits with 0 in these cases, so scripts should look at `fetch_status` in the JSON output.

If there are more pull requests or repositories than `max_prs` or `max_repositories` allows, the report shows the first ones and Fetch status says `truncated`.

New alerts are listed once, when a condition first appears.

## Settings

| Key | Default | Meaning |
| --- | --- | --- |
| `repositories` | `[]` | repositories (`org/name`) searched for your pull requests |
| `github_user` | `""` | author of those pull requests |
| `owned_repositories` | `[]` | repositories you maintain (`org/name`) |
| `owned_user` | `""` | also include all public non-fork repositories of this account |
| `hygiene` | all `true` | switches for the checks above |
| `stale_days` | 45 | age at which a pull request is called stale |
| `unanswered_days` | 14 | waiting time before a thread counts as unanswered |
| `bot_commit_ratio` | 0.5 | share of bot commits that counts as a problem |
| `bot_logins` | four common bots | extra logins treated as bots |
| `max_api_calls` | 2000 | GitHub calls per run |
| `max_repositories` | 100 | maintained repositories per run |
| `max_prs` | 100 | pull requests per run |
| `max_links` | 1000 | web requests per run |
| `gh_timeout`, `link_timeout` | 40, 15 | seconds per call or web request |
| `state_path`, `lock_path` | `guardian-state.json`, `guardian-state.lock` | state file and lock file, relative to the current directory |

A run over 48 repositories on 2026-12-24 took 46 seconds, 372 GitHub calls and 106 web requests.

## What it sends

- To GitHub: only `gh repo view`, `gh pr list` and `gh api --method GET` on a fixed list of endpoints. Any other command is refused before `gh` starts, and the tests check this.
- To other websites: one GET request per distinct address for the homepage and README links, without your GitHub login. Local, private-network and example addresses are not requested. Web proxies are not used for these requests, because the address behind a proxy cannot be checked. If your computer reaches the web only through a proxy, the links are reported as not verified. Switch off `homepage` and `readme_links` to send none.

No credentials are stored. The state file and reports contain what GitHub returned, including names of private repositories if you list them in `owned_repositories`.

## Development

```bash
python -m unittest discover -s tests
```

CI runs the tests on Python 3.9, 3.11, 3.12 and 3.13, then installs the package and runs every command in this file. See [CONTRIBUTING.md](CONTRIBUTING.md) and [CHANGELOG.md](CHANGELOG.md).

## Author

[Xiaoxiao Zhouyi](https://zhouyixiaoxiao.com/). MIT license.
