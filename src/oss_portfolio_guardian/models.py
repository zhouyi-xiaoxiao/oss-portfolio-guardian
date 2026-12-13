"""Immutable-ish data models used by the portfolio guardian."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class PRSnapshot:
    repo: str
    number: int
    title: str = ""
    url: str = ""
    state: str = "OPEN"
    is_draft: bool = False
    mergeable: str = ""
    merge_state_status: str = ""
    review_decision: str = ""
    labels: List[str] = field(default_factory=list)
    checks: Dict[str, int] = field(default_factory=dict)
    failed_checks: List[str] = field(default_factory=list)
    pending_checks: List[str] = field(default_factory=list)
    cla_not_signed: bool = False
    human_feedback: List[Dict[str, Any]] = field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""
    idle_days: int = 0
    statuses: List[str] = field(default_factory=list)
    fetch_status: str = "ok"

    @property
    def key(self) -> str:
        return "%s#%s" % (self.repo, self.number)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_mapping(cls, value: Dict[str, Any]) -> "PRSnapshot":
        aliases = {"isDraft": "is_draft", "mergeStateStatus": "merge_state_status",
                   "reviewDecision": "review_decision", "failed_checks": "failed_checks",
                   "pending_checks": "pending_checks", "cla_not_signed": "cla_not_signed",
                   "createdAt": "created_at", "updatedAt": "updated_at",
                   "idle_days": "idle_days", "fetch_status": "fetch_status"}
        data = dict(value)
        for old, new in aliases.items():
            if old in data and new not in data:
                data[new] = data.pop(old)
        data["repo"] = str(data.get("repo") or data.get("repository") or "")
        data["number"] = int(data.get("number") or 0)
        for key in ("labels", "failed_checks", "pending_checks", "statuses", "human_feedback"):
            if not isinstance(data.get(key), list):
                data[key] = []
        if not isinstance(data.get("checks"), dict):
            data["checks"] = {}
        allowed = {f.name for f in cls.__dataclass_fields__.values()}
        return cls(**{key: data[key] for key in allowed if key in data})


@dataclass
class RepoSnapshot:
    repo: str
    open_issues: int = 0
    open_prs: int = 0
    stars: int = 0
    forks: int = 0
    fetched_at: str = ""
    fetch_status: str = "ok"
    error: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_mapping(cls, value: Dict[str, Any]) -> "RepoSnapshot":
        allowed = {f.name for f in cls.__dataclass_fields__.values()}
        data = {key: value[key] for key in allowed if key in value}
        data["repo"] = str(data.get("repo") or "")
        return cls(**data)


@dataclass
class AlertEvent:
    key: str
    kind: str
    message: str
    repo: str = ""
    number: Optional[int] = None
    created_at: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_mapping(cls, value: Dict[str, Any]) -> "AlertEvent":
        allowed = {f.name for f in cls.__dataclass_fields__.values()}
        return cls(**{key: value[key] for key in allowed if key in value})


@dataclass
class PortfolioSnapshot:
    generated_at: str
    prs: List[PRSnapshot] = field(default_factory=list)
    repositories: List[RepoSnapshot] = field(default_factory=list)
    events: List[AlertEvent] = field(default_factory=list)
    fetch_status: Dict[str, str] = field(default_factory=dict)
    version: int = 1

    def to_dict(self) -> Dict[str, Any]:
        return {
            "version": self.version,
            "generated_at": self.generated_at,
            "prs": [item.to_dict() for item in self.prs],
            "repositories": [item.to_dict() for item in self.repositories],
            "events": [item.to_dict() for item in self.events],
            "fetch_status": dict(self.fetch_status),
        }

    @classmethod
    def from_mapping(cls, value: Dict[str, Any]) -> "PortfolioSnapshot":
        return cls(
            generated_at=str(value.get("generated_at") or ""),
            prs=[PRSnapshot.from_mapping(item) for item in value.get("prs", [])],
            repositories=[RepoSnapshot.from_mapping(item) for item in value.get("repositories", [])],
            events=[AlertEvent.from_mapping(item) for item in value.get("events", [])],
            fetch_status=dict(value.get("fetch_status") or {}),
            version=int(value.get("version") or 1),
        )
