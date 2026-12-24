# Changelog

## 0.2.0

### Fixed

- `sync` could not read any repository in `owned_repositories`, because it asked `gh` for fields that do not exist (`openIssues`, `openPRs`). Every such row was marked `stale_error` with zeros.
- `sync --json` printed Markdown.
- A repository that has never been read shows `unknown` instead of zeros. An incomplete response from `gh` is an error instead of a zero.
- A pull request with a failed commit status, as opposed to a failed check run, was reported as `ALL_GREEN`.
- When there were more pull requests than `max_prs`, the rest were dropped without a word. Fetch status now says `truncated`.
- The same alert came back on every second run, and `STALE_nD` came back daily.
- The README said that CI covered Python 3.9. It did not; now it does.

### Added

- `owned_user` includes all public non-fork repositories of an account.
- Nine checks for maintained repositories, each with a switch: CI result, disabled workflows, homepage, secret scanning, unanswered threads, license, README links, release or tag, and share of bot commits.
- Checks that cannot be read are reported as `unreadable` or `partial` and keep their last result.
- Limits per run: `max_api_calls` and `max_links`. `max_repositories` now takes effect.
- Error messages in the `Fetch status` section and in `fetch_errors` in the JSON output.

### Changed

- The homepage and README link checks send requests to other websites. Set `hygiene.homepage` and `hygiene.readme_links` to `false` to prevent this.
- Every `gh` command is compared with a list of read commands before it starts.
- Counts in the JSON output can be `null`. The state file has version 2; version 1 files are still read.
- Configuration values of the wrong type are rejected.

## 0.1.0

First release.
