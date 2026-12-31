"""Core data models for the offline C++ agent."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
import json


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class ProjectConfig:
    project_root: str
    build_system: str = "unknown"
    solution: str = ""
    project_file: str = ""
    build_command: str = ""
    run_command: str = ""
    test_command: str = ""
    simulation_seconds: float = 60.0
    vs_configuration: str = "Debug"
    vs_platform: str = "x64"
    human_confirmation: bool = True
    max_repair_rounds: int = 5
    timeout_seconds: int = 1200

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ProjectConfig":
        fields = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**fields)


@dataclass
class AcceptanceCriterion:
    criterion_id: str
    description: str
    criterion_type: str
    required: bool = True
    expected: Any = True
    user_edited: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class CommandResult:
    command: str
    cwd: str
    return_code: int | None
    output: str
    duration_seconds: float
    timed_out: bool = False
    stopped: bool = False
    log_path: str = ""

    @property
    def ok(self) -> bool:
        return self.return_code == 0 and not self.timed_out and not self.stopped

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class TaskOutcome:
    task_id: str
    project_root: str
    requirement: str
    status: str
    acceptance: list[AcceptanceCriterion] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    changed_files: list[str] = field(default_factory=list)
    workspace: str = ""
    snapshot_path: str = ""
    config_snapshot: dict[str, Any] = field(default_factory=dict)
    record_path: str = ""
    error: str = ""
    rounds: list[dict[str, Any]] = field(default_factory=list)
    created_at: str = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["acceptance"] = [criterion.to_dict() for criterion in self.acceptance]
        return data

    def write_json(self, path: str | Path) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
