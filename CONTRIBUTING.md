# Contributing

Thank you for improving OSS Portfolio Guardian.

## Before opening a change

1. Keep runtime code within the Python 3.9+ standard library.
2. Keep GitHub access read-only. New read commands or endpoints belong in the list in `github_client.py`; field names must exist in the lists under `tests/fixtures`.
3. Add focused unittest coverage for behavior and edge cases.
4. A read that fails must never be reported as `ok` or as a zero.
5. Use synthetic organizations, repositories, and identities in tests and examples.
6. Run the local checks shown below.

```bash
python3 -m unittest discover -s tests -v
python3 -m compileall src tests
PYTHONPATH=src python3 -m oss_portfolio_guardian.cli demo
```

In a fresh virtual environment, this installs the package and runs every command in the README:

```bash
python tests/run_readme_commands.py
```

Please explain user-visible behavior and failure handling in the pull request description. Never include credentials or private machine paths.
