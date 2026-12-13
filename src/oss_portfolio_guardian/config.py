"""Configuration loading and validation."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Tuple


class ConfigError(ValueError):
    """Raised when configuration is missing or invalid."""


@dataclass(frozen=True)
class GuardianConfig:
    repositories: Tuple[str, ...] = ()
    owned_repositories: Tuple[str, ...] = ()
    github_user: str = ""
    stale_days: int = 45
    bot_logins: Tuple[str, ...] = ("github-actions", "dependabot", "codecov", "renovate")
    state_path: str = "guardian-state.json"
    lock_path: str = "guardian-state.lock"
    gh_timeout: int = 40
    max_prs: int = 100
    max_repositories: int = 100

    @classmethod
    def from_mapping(cls, raw: Dict[str, Any]) -> "GuardianConfig":
        if not isinstance(raw, dict):
            raise ConfigError("configuration must be a JSON object")
        known = {f.name for f in cls.__dataclass_fields__.values()}
        unknown = sorted(set(raw) - known)
        if unknown:
            raise ConfigError("unknown configuration keys: " + ", ".join(unknown))
        values = dict(raw)
        for key in ("repositories", "owned_repositories", "bot_logins"):
            if key in values:
                if not isinstance(values[key], list) or any(not isinstance(x, str) for x in values[key]):
                    raise ConfigError("%s must be a list of strings" % key)
                values[key] = tuple(values[key])
        config = cls(**values)
        config.validate()
        return config

    def validate(self) -> None:
        for name, items in (("repositories", self.repositories), ("owned_repositories", self.owned_repositories)):
            for repo in items:
                if not _valid_repo(repo):
                    raise ConfigError("%s contains invalid repository: %r" % (name, repo))
        if self.stale_days < 1:
            raise ConfigError("stale_days must be at least 1")
        if self.gh_timeout < 1 or self.max_prs < 1 or self.max_repositories < 1:
            raise ConfigError("timeouts and limits must be positive")
        if self.github_user and ("/" in self.github_user or any(ch.isspace() for ch in self.github_user)):
            raise ConfigError("github_user must be a login")
        if not self.state_path or not self.lock_path:
            raise ConfigError("state_path and lock_path are required")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "repositories": list(self.repositories),
            "owned_repositories": list(self.owned_repositories),
            "github_user": self.github_user,
            "stale_days": self.stale_days,
            "bot_logins": list(self.bot_logins),
            "state_path": self.state_path,
            "lock_path": self.lock_path,
            "gh_timeout": self.gh_timeout,
            "max_prs": self.max_prs,
            "max_repositories": self.max_repositories,
        }


def _valid_repo(repo: str) -> bool:
    parts = repo.split("/")
    return len(parts) == 2 and all(part and part not in (".", "..") and " " not in part for part in parts)


def load_config(path: str) -> GuardianConfig:
    source = Path(path)
    try:
        raw = json.loads(source.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigError("configuration file not found: %s" % path) from exc
    except json.JSONDecodeError as exc:
        raise ConfigError("invalid JSON at %s: %s" % (path, exc)) from exc
    return GuardianConfig.from_mapping(raw)


def template_config() -> Dict[str, Any]:
    return {
        "repositories": ["example-org/example-lib"],
        "owned_repositories": ["example-user/demo-tool"],
        "github_user": "example-user",
        "stale_days": 45,
        "bot_logins": ["github-actions", "dependabot", "codecov", "renovate"],
        "state_path": "guardian-state.json",
        "lock_path": "guardian-state.lock",
        "gh_timeout": 40,
        "max_prs": 100,
        "max_repositories": 100,
    }


def write_template(path: str) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(template_config(), indent=2) + "\n", encoding="utf-8")
