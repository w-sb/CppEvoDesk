"""Configuration and local data directory helpers."""
from __future__ import annotations

import json
import hashlib
import os
from pathlib import Path
from typing import Any

from .models import ProjectConfig


def default_data_root() -> Path:
    explicit = os.environ.get("OFFLINE_CPP_AGENT_DATA")
    if explicit:
        return Path(explicit).expanduser().resolve()
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "CppEvoDesk"
    return Path.home() / ".cppevodesk"


def ensure_data_dirs(root: str | Path | None = None) -> Path:
    data_root = (Path(root).expanduser() if root else default_data_root()).resolve()
    for name in (
        "tasks",
        "workspaces",
        "snapshots",
        "versions",
        "models",
        "indexes",
        "logs",
        "regression/cases",
        "regression/results",
        "startup",
    ):
        (data_root / name).mkdir(parents=True, exist_ok=True)
    return data_root


def read_json(path: str | Path, default: Any = None) -> Any:
    target = Path(path)
    if not target.exists():
        return default
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def write_json_atomic(path: str | Path, value: Any) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(target.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, target)


def project_config_path(project_root: str | Path, data_root: str | Path | None = None) -> Path:
    root = ensure_data_dirs(data_root)
    digest = hashlib.sha256(os.path.normcase(str(Path(project_root).resolve())).encode("utf-8")).hexdigest()[:32]
    return root / "indexes" / f"project_{digest}.json"


def load_project_config(project_root: str | Path, data_root: str | Path | None = None) -> ProjectConfig | None:
    data = read_json(project_config_path(project_root, data_root))
    if data is None:
        legacy = str(Path(project_root).resolve()).encode("utf-8").hex()[:32]
        data = read_json(ensure_data_dirs(data_root) / "indexes" / f"project_{legacy}.json")
    if isinstance(data, dict) and Path(data.get("project_root") or ".").resolve() != Path(project_root).resolve():
        return None
    return ProjectConfig.from_dict(data) if isinstance(data, dict) else None


def save_project_config(config: ProjectConfig, data_root: str | Path | None = None) -> Path:
    path = project_config_path(config.project_root, data_root)
    write_json_atomic(path, config.to_dict())
    return path
