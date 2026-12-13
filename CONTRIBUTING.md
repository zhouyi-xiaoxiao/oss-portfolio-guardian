# Contributing

Thank you for improving OSS Portfolio Guardian.

## Before opening a change

1. Keep runtime code within the Python 3.9+ standard library.
2. Preserve the read-only GitHub boundary. Do not add write commands or hidden network clients.
3. Add focused unittest coverage for behavior and edge cases.
4. Use synthetic organizations, repositories, and identities in tests and examples.
5. Run the local checks shown below.

```bash
python3 -m unittest discover -s tests -v
python3 -m compileall src tests
PYTHONPATH=src python3 -m oss_portfolio_guardian.cli demo
python3 -m pip install .
```

Please explain user-visible behavior and failure handling in the pull request description. Never include credentials or private machine paths.
