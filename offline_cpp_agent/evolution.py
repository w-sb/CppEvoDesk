"""Candidate version evaluation and local self-evolution policy."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import hashlib
import json
import shutil
import uuid
from datetime import datetime, timezone
from typing import Any

from .config import ensure_data_dirs, write_json_atomic
from .experience import ExperienceStore


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def tree_sha256(root: str | Path) -> str:
    target = Path(root)
    digest = hashlib.sha256()
    if not target.exists():
        return ""
    for path in sorted(item for item in target.rglob("*") if item.is_file()):
        relative = path.relative_to(target).as_posix().encode("utf-8")
        digest.update(relative)
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


@dataclass
class EvolutionPolicy:
    requirement_completion_delta: float = 0.05
    no_regression_keys: tuple[str, ...] = (
        "build_pass_rate",
        "test_pass_rate",
        "simulation_pass_rate",
    )

    def should_promote(self, baseline: dict[str, float], candidate: dict[str, float]) -> tuple[bool, str]:
        if not bool(candidate.get("regression_passed", True)):
            return False, "固定回归集未通过"
        base_completion = float(baseline.get("requirements_completed", 0.0))
        candidate_completion = float(candidate.get("requirements_completed", 0.0))
        if candidate_completion - base_completion < self.requirement_completion_delta:
            return False, "需求完成率提升未达到阈值"
        for key in self.no_regression_keys:
            if float(candidate.get(key, 0.0)) < float(baseline.get(key, 0.0)):
                return False, f"关键指标回归：{key}"
        return True, "满足晋级阈值"


class VersionManager:
    def __init__(self, data_root: str | Path | None = None, store: ExperienceStore | None = None):
        self.data_root = ensure_data_dirs(data_root)
        self.version_root = self.data_root / "versions"
        self.active_path = self.version_root / "active.json"
        self.history_path = self.version_root / "active_history.json"
        self.lock_path = self.version_root / "locks.json"
        self.store = store or ExperienceStore(self.data_root)
        self.policy = EvolutionPolicy()

    @staticmethod
    def _safe_version_id(version_id: str) -> str:
        """Reject path-like IDs before they are joined with the version root."""
        value = str(version_id).strip()
        if not value or value in {".", ".."} or Path(value).name != value:
            raise ValueError(f"非法候选版本 ID：{version_id}")
        return value

    @staticmethod
    def _metrics(metrics: dict[str, Any]) -> dict[str, float]:
        keys = (
            "requirements_completed",
            "build_pass_rate",
            "test_pass_rate",
            "simulation_pass_rate",
        )
        return {key: float(metrics.get(key, 0.0)) for key in keys}

    def create_candidate(self, kind: str, manifest: dict[str, Any], source_dir: str | Path | None = None) -> Path:
        version_id = manifest.get("version_id") or f"{kind}_{uuid.uuid4().hex[:12]}"
        version_id = self._safe_version_id(version_id)
        candidate = self.version_root / version_id
        candidate.mkdir(parents=True, exist_ok=True)
        full_manifest = {**manifest, "version_id": version_id, "kind": kind, "created_at": utc_now()}
        if source_dir:
            payload = candidate / "payload"
            shutil.copytree(source_dir, payload, dirs_exist_ok=True)
            full_manifest["payload_sha256"] = tree_sha256(payload)
        write_json_atomic(candidate / "manifest.json", full_manifest)
        self.store.add_version(version_id, kind, "candidate", full_manifest)
        return candidate

    def create_task_candidate(self, task_id: str, project_root: str, metrics: dict[str, Any], requirement: str,
                              regression: dict[str, Any] | None = None) -> Path:
        compact = self._metrics(metrics)
        compact["regression_passed"] = bool((regression or {}).get("passed", True))
        manifest = {
            "source_task_id": task_id,
            "project_root": project_root,
            "requirement": requirement,
            "candidate_metrics": compact,
            "regression": regression or {"passed": True, "case_count": 0, "reason": "未建立固定回归集"},
            "scope": "project:" + project_root,
        }
        return self.create_candidate("task-experience", manifest)

    def _read_manifest(self, version_id: str) -> dict[str, Any] | None:
        try:
            safe_id = self._safe_version_id(version_id)
        except ValueError:
            return None
        path = self.version_root / safe_id / "manifest.json"
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None

    def _active_history(self) -> list[str]:
        if not self.history_path.exists():
            return []
        try:
            data = json.loads(self.history_path.read_text(encoding="utf-8"))
            return [str(item) for item in data.get("version_ids", []) if item]
        except (OSError, json.JSONDecodeError, TypeError):
            return []

    def _record_active_history(self, version_id: str) -> None:
        history = [item for item in self._active_history() if item != version_id]
        history.insert(0, version_id)
        write_json_atomic(self.history_path, {"version_ids": history[:30]})

    def _activate(self, version_id: str, reason: str, previous_version_id: str | None = None) -> None:
        version_id = self._safe_version_id(version_id)
        manifest = self._read_manifest(version_id)
        if manifest is None:
            raise ValueError(f"候选版本不存在或 manifest 无效：{version_id}")
        if previous_version_id is None:
            current = self.active_version()
            previous_version_id = current.get("version_id") if current else None
        manifest["promotion_status"] = "active"
        manifest["promotion_reason"] = reason
        manifest["previous_version_id"] = previous_version_id
        write_json_atomic(self.version_root / version_id / "manifest.json", manifest)
        self._record_active_history(version_id)
        write_json_atomic(self.active_path, {
            "version_id": version_id,
            "manifest": manifest,
            "previous_version_id": previous_version_id,
            "activated_at": utc_now(),
            "status": "active",
        })
        self.store.add_version(version_id, manifest.get("kind", "unknown"), "active", manifest)

    def promote_first(self, version_id: str) -> tuple[bool, str]:
        version_id = self._safe_version_id(version_id)
        manifest = self._read_manifest(version_id) or {}
        if not bool(manifest.get("candidate_metrics", {}).get("regression_passed", True)):
            reason = "固定回归集未通过"
            manifest["promotion_status"] = "rejected"
            manifest["promotion_reason"] = reason
            write_json_atomic(self.version_root / version_id / "manifest.json", manifest)
            self.store.add_version(version_id, manifest.get("kind", "unknown"), "rejected", manifest)
            return False, reason
        self._activate(version_id, "首个已验收本地版本已启用", previous_version_id=None)
        return True, "首个已验收本地版本已启用"

    def promote_if_better(self, baseline: dict[str, float], candidate: dict[str, float], version_id: str) -> tuple[bool, str]:
        version_id = self._safe_version_id(version_id)
        promoted, reason = self.policy.should_promote(baseline, candidate)
        manifest_path = self.version_root / version_id / "manifest.json"
        manifest = self._read_manifest(version_id) or {}
        manifest.update({
            "baseline": baseline,
            "candidate_metrics": candidate,
            "promotion_reason": reason,
            "promotion_status": "active" if promoted else "rejected",
        })
        write_json_atomic(manifest_path, manifest)
        self.store.add_version(version_id, manifest.get("kind", "unknown"), "active" if promoted else "rejected", manifest)
        if promoted:
            self._activate(version_id, reason)
        return promoted, reason

    def record_verified_task(
        self,
        task_id: str,
        project_root: str,
        metrics: dict[str, Any],
        requirement: str,
        regression: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create a candidate after acceptance and promote only if policy and regression allow it."""
        candidate = self.create_task_candidate(task_id, project_root, metrics, requirement, regression)
        candidate_id = candidate.name
        compact = self._metrics(metrics)
        compact["regression_passed"] = bool((regression or {}).get("passed", True))
        active = self.active_version()
        if not active:
            promoted, reason = self.promote_first(candidate_id)
        else:
            baseline = active.get("manifest", {}).get("candidate_metrics", {})
            promoted, reason = self.promote_if_better(baseline, compact, candidate_id)
        self.prune_versions()
        return {
            "version_id": candidate_id,
            "promoted": promoted,
            "reason": reason,
            "metrics": compact,
            "regression": regression or {"passed": True, "case_count": 0},
        }

    def active_version(self) -> dict[str, Any] | None:
        if not self.active_path.exists():
            return None
        try:
            data = json.loads(self.active_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None

    def validate_version(self, version_id: str) -> tuple[bool, str]:
        try:
            safe_id = self._safe_version_id(version_id)
        except ValueError as exc:
            return False, str(exc)
        version_dir = self.version_root / safe_id
        manifest = self._read_manifest(safe_id)
        if manifest is None:
            return False, "manifest 不存在或不是合法 JSON"
        if manifest.get("version_id") != safe_id:
            return False, "manifest version_id 不匹配"
        if manifest.get("promotion_status") in {"quarantined", "rejected", "pruned"}:
            return False, f"版本状态不可启动：{manifest.get('promotion_status')}"
        payload = version_dir / "payload"
        requires_payload = manifest.get("kind") in {"agent-program", "agent-self"}
        expected_hash = manifest.get("payload_sha256")
        if requires_payload and not payload.is_dir():
            return False, "Agent 程序候选缺少 payload 目录"
        if payload.exists() or requires_payload:
            if not payload.is_dir():
                return False, "候选 payload 不是目录"
            if not expected_hash:
                return False, "候选 payload 缺少哈希"
            actual_hash = tree_sha256(payload)
            if actual_hash != expected_hash:
                return False, "候选 payload 哈希不匹配"
            entrypoint = manifest.get("entrypoint")
            if requires_payload and not entrypoint:
                return False, "Agent 程序候选缺少启动入口"
            if entrypoint:
                target = (payload / str(entrypoint)).resolve()
                if target != payload and payload not in target.parents:
                    return False, "启动入口越界"
                if not target.is_file():
                    return False, f"启动入口不存在：{entrypoint}"
        return True, "版本完整性校验通过"

    def rollback_to(self, version_id: str, reason: str) -> dict[str, Any]:
        version_id = self._safe_version_id(version_id)
        old = self.active_version() or {}
        old_id = old.get("version_id")
        valid, validation_reason = self.validate_version(version_id)
        if not valid:
            raise ValueError(f"不能回滚到无效版本：{validation_reason}")
        self._activate(version_id, f"启动失败自动回滚：{reason}", previous_version_id=old_id)
        if old_id and old_id != version_id:
            try:
                safe_old_id = self._safe_version_id(str(old_id))
            except ValueError:
                safe_old_id = None
            if safe_old_id:
                old_manifest = self._read_manifest(safe_old_id) or {}
                old_manifest["promotion_status"] = "quarantined"
                old_manifest["quarantine_reason"] = reason
                write_json_atomic(self.version_root / safe_old_id / "manifest.json", old_manifest)
                self.store.add_version(safe_old_id, old_manifest.get("kind", "unknown"), "quarantined", old_manifest)
        return {"rolled_back_from": old_id, "rolled_back_to": version_id, "reason": reason}

    def rollback_candidates(self, current_id: str | None = None) -> list[str]:
        active = self.active_version() or {}
        candidates: list[str] = []
        for item in (active.get("previous_version_id"), *(self._active_history())):
            if item and item != current_id and item not in candidates:
                candidates.append(item)
        for path in sorted(self.version_root.iterdir(), key=lambda item: item.stat().st_mtime, reverse=True):
            if not path.is_dir() or path.name in candidates or path.name == current_id:
                continue
            manifest = self._read_manifest(path.name) or {}
            if manifest.get("promotion_status") == "active":
                candidates.append(path.name)
        return candidates

    def prune_versions(self, keep: int = 10) -> None:
        candidates = sorted(
            (path for path in self.version_root.iterdir() if path.is_dir() and (path / "manifest.json").exists()),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        active = (self.active_version() or {}).get("version_id")
        locked = self._locks()
        retained = {path.name for path in candidates[:keep]} | locked | ({active} if active else set())
        for path in candidates:
            if path.name not in retained:
                shutil.rmtree(path, ignore_errors=True)
                self.store.add_version(path.name, "unknown", "pruned", {"version_id": path.name})

    def _locks(self) -> set[str]:
        if not self.lock_path.exists():
            return set()
        try:
            data = json.loads(self.lock_path.read_text(encoding="utf-8"))
            return set(data.get("version_ids", []))
        except (OSError, json.JSONDecodeError):
            return set()

    def set_locked(self, version_id: str, locked: bool = True) -> None:
        locks = self._locks()
        if locked:
            locks.add(version_id)
        else:
            locks.discard(version_id)
        write_json_atomic(self.lock_path, {"version_ids": sorted(locks)})
