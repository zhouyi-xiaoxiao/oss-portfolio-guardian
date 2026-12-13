import json
import os
import subprocess
import sys
import tempfile
import unittest

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from pathlib import Path

from oss_portfolio_guardian.cli import main
from oss_portfolio_guardian.models import PortfolioSnapshot
from oss_portfolio_guardian.renderer import render_json, render_markdown
from oss_portfolio_guardian.storage import LockError, StateStore


class StorageAndCliTests(unittest.TestCase):
    def test_atomic_state_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            store = StateStore(str(Path(folder) / "state.json"), str(Path(folder) / "state.lock"))
            with store:
                store.save({"value": 3})
                self.assertEqual(store.load(), {"value": 3})
            self.assertTrue((Path(folder) / "state.json").is_file())

    def test_lock_contention(self):
        with tempfile.TemporaryDirectory() as folder:
            state = str(Path(folder) / "state.json")
            lock = str(Path(folder) / "state.lock")
            first = StateStore(state, lock)
            second = StateStore(state, lock)
            first.lock()
            try:
                with self.assertRaises(LockError):
                    second.lock()
            finally:
                first.unlock()
                second.unlock()

    def test_corrupt_state_is_ignored(self):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder) / "state.json"
            state.write_text("not json", encoding="utf-8")
            store = StateStore(str(state), str(Path(folder) / "lock"))
            self.assertIsNone(store.load())

    def test_markdown_renderer(self):
        snapshot = PortfolioSnapshot(generated_at="now")
        text = render_markdown(snapshot)
        self.assertIn("# OSS portfolio report", text)
        self.assertIn("No new alerts", text)

    def test_json_renderer_is_valid(self):
        value = json.loads(render_json(PortfolioSnapshot(generated_at="now")))
        self.assertEqual(value["generated_at"], "now")

    def test_demo_cli(self):
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"))
        result = subprocess.run([sys.executable, "-m", "oss_portfolio_guardian.cli", "demo"], capture_output=True, text=True, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("OSS portfolio report", result.stdout)

    def test_init_and_validate_cli(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "config.json"
            self.assertEqual(main(["init-config", "--path", str(config)]), 0)
            self.assertEqual(main(["validate-config", "--config", str(config)]), 0)

    def test_invalid_config_exit(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "bad.json"
            config.write_text('{"repositories": ["invalid"]}', encoding="utf-8")
            self.assertEqual(main(["validate-config", "--config", str(config)]), 2)

    def test_dry_run_does_not_write_state(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "config.json"
            config.write_text(json.dumps({"state_path": str(Path(folder) / "state.json"), "lock_path": str(Path(folder) / "lock"), "repositories": []}), encoding="utf-8")
            self.assertEqual(main(["sync", "--config", str(config), "--dry-run"]), 0)
            self.assertFalse((Path(folder) / "state.json").exists())

    def test_sync_with_output(self):
        with tempfile.TemporaryDirectory() as folder:
            config = Path(folder) / "config.json"
            state = Path(folder) / "state.json"
            config.write_text(json.dumps({"state_path": str(state), "lock_path": str(Path(folder) / "lock"), "repositories": []}), encoding="utf-8")
            output = Path(folder) / "report.md"
            self.assertEqual(main(["sync", "--config", str(config), "--dry-run", "--output-md", str(output)]), 0)
            self.assertFalse(output.exists())

    def test_state_is_json_object(self):
        with tempfile.TemporaryDirectory() as folder:
            store = StateStore(str(Path(folder) / "state"), str(Path(folder) / "lock"))
            with store:
                store.save({"a": 1})
            self.assertIsInstance(json.loads((Path(folder) / "state").read_text()), dict)


if __name__ == "__main__":
    unittest.main()
