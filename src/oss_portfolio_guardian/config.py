"""Configuration loading and validation."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Tuple


# Hygiene checks for owned repositories, most urgent first. Each has a switch.
HYGIENE_CHECKS = (
    "ci", "disabled_workflows", "homepage", "secret_scanning", "unanswered",
    "license", "readme_links", "release", "bot_commits",
)
_INTEGERS = ("stale_days", "gh_timeout", "max_prs", "max_repositories", "unanswered_days",
             "link_timeout", "max_links", "max_api_calls")
_STRINGS = ("github_user", "owned_user", "state_path", "lock_path")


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
    owned_user: str = ""
    hygiene: Dict[str, bool] = field(default_factory=lambda: {name: True for name in HYGIENE_CHECKS})
    unanswered_days: int = 14
    bot_commit_ratio: float = 0.5
    link_timeout: int = 15
    max_links: int = 1000
    max_api_calls: int = 2000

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
        for key in _INTEGERS:
            if key in values and type(values[key]) is not int:
                raise ConfigError("%s must be an integer" % key)
        for key in _STRINGS:
            if key in values and not isinstance(values[key], str):
                raise ConfigError("%s must be a string" % key)
        if "bot_commit_ratio" in values and type(values["bot_commit_ratio"]) not in (int, float):
            raise ConfigError("bot_commit_ratio must be a number")
        if "hygiene" in values:
            switches = values["hygiene"]
            if not isinstance(switches, dict) or any(type(value) is not bool for value in switches.values()):
                raise ConfigError("hygiene must map check names to true or false")
            extra = sorted(set(switches) - set(HYGIENE_CHECKS))
            if extra:
                raise ConfigError("unknown hygiene checks: " + ", ".join(extra))
            values["hygiene"] = {name: switches.get(name, True) for name in HYGIENE_CHECKS}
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
        if min(self.gh_timeout, self.max_prs, self.max_repositories, self.unanswered_days,
               self.link_timeout, self.max_links, self.max_api_calls) < 1:
            raise ConfigError("timeouts and limits must be positive")
        if not 0 < self.bot_commit_ratio <= 1:
            raise ConfigError("bot_commit_ratio must be above 0 and at most 1")
        # An app such as "name[bot]" can write pull requests but cannot own repositories.
        if self.github_user and not _LOGIN.fullmatch(re.sub(r"\[bot\]$", "", self.github_user)):
            raise ConfigError("github_user must be a login")
        if self.owned_user and not _LOGIN.fullmatch(self.owned_user):
            raise ConfigError("owned_user must be a login")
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
            "owned_user": self.owned_user,
            "hygiene": dict(self.hygiene),
            "unanswered_days": self.unanswered_days,
            "bot_commit_ratio": self.bot_commit_ratio,
            "link_timeout": self.link_timeout,
            "max_links": self.max_links,
            "max_api_calls": self.max_api_calls,
        }


_LOGIN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]*")
_REPO_PART = re.compile(r"[A-Za-z0-9._][A-Za-z0-9._-]*")


def _valid_repo(repo: str) -> bool:
    parts = repo.split("/")
    return len(parts) == 2 and all(_REPO_PART.fullmatch(part) and part not in (".", "..") for part in parts)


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
    return GuardianConfig(repositories=("example-org/example-lib",), owned_repositories=("example-user/demo-tool",),
                          github_user="example-user").to_dict()


def write_template(path: str) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(template_config(), indent=2) + "\n", encoding="utf-8")
