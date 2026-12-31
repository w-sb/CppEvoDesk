"""Startup integrity checks, active-version delegation, and automatic rollback."""
from __future__ import annotations

from dataclasses import dataclass, asdict
from pathlib import Path
import json
import os
import subprocess
import sys
import time
import uuid
from typing import Any

from .config import ensure_data_dirs, write_json_atomic
from .evolution import VersionManager


@dataclass
class StartupDecision:
    status: str
    version_id: str | None = None
    rolled_back_from: str | None = None
    reason: str = ""
    entrypoint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class StartupGuard:
    def __init__(self, data_root: str | Path | None = None):
        self.data_root = ensure_data_dirs(data_root)
        self.version_manager = VersionManager(self.data_root)
        self.event_root = self.data_root / "startup"
        self.event_root.mkdir(parents=True, exist_ok=True)

    def _record(self, decision: StartupDecision) -> None:
        path = self.event_root / f"{int(time.time() * 1000)}_{os.getpid()}_{uuid.uuid4().hex[:8]}.json"
        write_json_atomic(path, {
            "created_at": time.time(),
            **decision.to_dict(),
        })

    def check(self) -> StartupDecision:
        active = self.version_manager.active_version()
        if not active or not active.get("version_id"):
            decision = StartupDecision("no_active_version", reason="当前使用安装目录中的基础程序")
            self._record(decision)
            return decision

        version_id = str(active["version_id"])
        valid, reason = self.version_manager.validate_version(version_id)
        if valid:
            decision = StartupDecision("ready", version_id=version_id, reason=reason)
            self._record(decision)
            return decision

        rollback_reason = f"活动版本启动前校验失败：{reason}"
        for candidate in self.version_manager.rollback_candidates(version_id):
            candidate_valid, candidate_reason = self.version_manager.validate_version(candidate)
            if not candidate_valid:
                continue
            try:
                result = self.version_manager.rollback_to(candidate, rollback_reason)
            except ValueError:
                continue
            decision = StartupDecision(
                "rolled_back",
                version_id=candidate,
                rolled_back_from=result.get("rolled_back_from"),
                reason=rollback_reason,
            )
            self._record(decision)
            return decision

        # No known candidate is safe. Keep the installation directory active and
        # quarantine the bad candidate so the next startup will not select it.
        safe_version_id: str | None
        try:
            safe_version_id = self.version_manager._safe_version_id(version_id)
        except ValueError:
            safe_version_id = None
        if safe_version_id:
            manifest = self.version_manager._read_manifest(safe_version_id) or {}
            manifest["promotion_status"] = "quarantined"
            manifest["quarantine_reason"] = rollback_reason
            write_json_atomic(self.version_manager.version_root / safe_version_id / "manifest.json", manifest)
        write_json_atomic(self.version_manager.active_path, {
            "version_id": None,
            "status": "safe_fallback",
            "quarantined_version_id": version_id,
            "reason": rollback_reason,
        })
        decision = StartupDecision("safe_fallback", rolled_back_from=version_id, reason=rollback_reason)
        self._record(decision)
        return decision

    def active_entrypoint(self) -> Path | None:
        if os.environ.get("OFFLINE_CPP_AGENT_DELEGATED") == "1":
            return None
        active = self.version_manager.active_version()
        if not active or not active.get("version_id"):
            return None
        version_id = str(active["version_id"])
        try:
            version_id = self.version_manager._safe_version_id(version_id)
        except ValueError:
            return None
        manifest = self.version_manager._read_manifest(version_id) or {}
        if manifest.get("kind") not in {"agent-program", "agent-self"}:
            return None
        entrypoint = str(manifest.get("entrypoint", "app.py"))
        payload = self.version_manager.version_root / version_id / "payload"
        target = (payload / entrypoint).resolve()
        if target != payload and payload not in target.parents and target != payload:
            return None
        return target if target.is_file() else None

    def delegate_to_active(self, argv: list[str] | None = None) -> int | None:
        entrypoint = self.active_entrypoint()
        if entrypoint is None:
            return None
        payload = entrypoint.parent
        child_env = os.environ.copy()
        child_env["OFFLINE_CPP_AGENT_DELEGATED"] = "1"
        try:
            result = subprocess.run(
                [sys.executable, str(entrypoint), *(argv or [])],
                cwd=str(payload),
                env=child_env,
                timeout=60 * 60 * 12,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            self._rollback_after_launch_failure(str(exc))
            return None
        if result.returncode != 0:
            self._rollback_after_launch_failure(f"活动 Agent 程序退出码：{result.returncode}")
            return None
        return result.returncode

    def _rollback_after_launch_failure(self, reason: str) -> None:
        active = self.version_manager.active_version() or {}
        current = active.get("version_id")
        if not current:
            return
        for candidate in self.version_manager.rollback_candidates(str(current)):
            valid, _ = self.version_manager.validate_version(candidate)
            if valid:
                try:
                    result = self.version_manager.rollback_to(candidate, reason)
                except ValueError:
                    continue
                self._record(StartupDecision(
                    "rolled_back",
                    version_id=candidate,
                    rolled_back_from=result.get("rolled_back_from"),
                    reason=reason,
                ))
                return
        try:
            safe_current = self.version_manager._safe_version_id(str(current))
        except ValueError:
            safe_current = None
        if safe_current:
            manifest = self.version_manager._read_manifest(safe_current) or {}
            manifest["promotion_status"] = "quarantined"
            manifest["quarantine_reason"] = reason
            write_json_atomic(self.version_manager.version_root / safe_current / "manifest.json", manifest)
        # Clear the pointer immediately. Otherwise the next launch could see
        # the quarantined candidate as the active version again.
        write_json_atomic(self.version_manager.active_path, {
            "version_id": None,
            "status": "safe_fallback",
            "quarantined_version_id": current,
            "reason": reason,
        })
        self._record(StartupDecision("safe_fallback", rolled_back_from=str(current), reason=reason))
