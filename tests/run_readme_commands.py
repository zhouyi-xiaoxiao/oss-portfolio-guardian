"""Run every bash command block of README.md, in order, in a copy of the repository.

Usage: python tests/run_readme_commands.py

Use a fresh virtual environment: the first block installs the package. ``sync``
needs ``gh``; without a login it reports ``stale_error`` and still succeeds.
"""
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    blocks = re.findall(r"^```bash\n(.*?)^```", (ROOT / "README.md").read_text(encoding="utf-8"), re.M | re.S)
    if len(blocks) < 3:
        print("README.md has fewer command blocks than expected")
        return 1
    with tempfile.TemporaryDirectory() as folder:
        copy = Path(folder) / "repository"
        shutil.copytree(ROOT, copy, ignore=shutil.ignore_patterns(".git", ".venv", "build", "*.egg-info", "__pycache__"))
        for block in blocks:
            print("$ " + block.strip().replace("\n", "\n$ "), flush=True)
            result = subprocess.run(["bash", "-euo", "pipefail", "-c", block], cwd=copy)
            if result.returncode:
                print("failed with exit code %d" % result.returncode)
                return 1
        json.loads((copy / "report.json").read_text(encoding="utf-8"))
        if not (copy / "report.md").read_text(encoding="utf-8").startswith("# OSS portfolio report"):
            print("report.md is not a report")
            return 1
    print("all README commands ran")
    return 0


if __name__ == "__main__":
    sys.exit(main())
