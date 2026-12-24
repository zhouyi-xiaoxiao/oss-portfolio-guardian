import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCAL_PATH_RE = re.compile(r"(?:/Users/[A-Za-z0-9._-]+|C:\\Users\\[A-Za-z0-9._-]+)")
SECRET_RE = re.compile(
    r"(?:gh" + r"p_[A-Za-z0-9]{20,}|github" + r"_pat_[A-Za-z0-9_]{20,}|"
    r"sk-[A-Za-z0-9_-]{24,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----)"
)
SKIP_DIRS = {".git", "__pycache__", ".venv", "build", "dist", ".pytest_cache"}


def _iter_text_files():
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS or part.endswith(".egg-info") for part in path.parts):
            continue
        if path.suffix in {".pyc", ".pyo", ".so", ".dylib", ".whl"}:
            continue
        if path.name == "test_hygiene.py":
            continue
        yield path


class HygieneTests(unittest.TestCase):
    def test_no_local_user_paths(self):
        hits = [
            str(p.relative_to(ROOT))
            for p in _iter_text_files()
            if LOCAL_PATH_RE.search(p.read_text(encoding="utf-8", errors="ignore"))
        ]
        self.assertEqual(hits, [])

    def test_no_secret_tokens(self):
        hits = [
            str(p.relative_to(ROOT))
            for p in _iter_text_files()
            if SECRET_RE.search(p.read_text(encoding="utf-8", errors="ignore"))
        ]
        self.assertEqual(hits, [])

    def test_example_config_is_valid_and_synthetic(self):
        data = json.loads((ROOT / "examples/config.example.json").read_text(encoding="utf-8"))
        self.assertIn("octocat/Hello-World", data["repositories"])
        self.assertNotIn("token", json.dumps(data).lower())

    def test_citation_file_is_cff(self):
        text = (ROOT / "CITATION.cff").read_text(encoding="utf-8")
        self.assertIn("cff-version: 1.2.0", text)
        self.assertIn("preferred-citation", text)

    def test_versions_agree(self):
        versions = {
            path: re.search(pattern, (ROOT / path).read_text(encoding="utf-8"), re.M).group(1)
            for path, pattern in (
                ("pyproject.toml", r'^version = "([^"]+)"'), ("setup.py", r'version="([^"]+)"'),
                ("CITATION.cff", r'^version: "([^"]+)"'), ("CHANGELOG.md", r"^## (\S+)"),
                ("src/oss_portfolio_guardian/__init__.py", r'__version__ = "([^"]+)"'))
        }
        self.assertEqual(len(set(versions.values())), 1, versions)

    def test_readme_names_the_python_versions_that_ci_uses(self):
        workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        tested = re.findall(r'"(3\.\d+)"', re.search(r"python-version: \[(.*)\]", workflow).group(1))
        sentence = re.search(r"CI runs the tests on Python ([^.]*\.\d+[^\n]*?), then", (ROOT / "README.md").read_text(encoding="utf-8")).group(1)
        self.assertEqual(re.findall(r"3\.\d+", sentence), tested)

    def test_readme_lists_every_setting_and_check(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        example = json.loads((ROOT / "examples/config.example.json").read_text(encoding="utf-8"))
        for name in list(example) + list(example["hygiene"]):
            self.assertIn("`%s`" % name, readme)


if __name__ == "__main__":
    unittest.main()
