"""Isolated task workspaces, snapshots, and transactional selective writeback."""
from __future__ import annotations

from pathlib import Path
import os
import shutil
import uuid

from .config import ensure_data_dirs


class WriteBackConflictError(RuntimeError):
    """Raised when a project file changed after the task snapshot was taken."""


class WorkspaceManager:
    def __init__(self, data_root: str | Path | None = None):
        self.data_root = ensure_data_dirs(data_root)
        self.workspace_root = self.data_root / "workspaces"
        self.snapshot_root = self.data_root / "snapshots"

    @staticmethod
    def _ignore(directory: str, names: list[str]) -> set[str]:
        ignored = {".git", ".vs", ".idea", "__pycache__", ".pytest_cache", ".mypy_cache", "node_modules",
                   "x64", "win32", "debug", "release", "build", "out", "bin", "obj"}
        skip = {name for name in names if name.lower() in ignored}
        # Resource trees can contain an upstream output directory needed by tests.
        if Path(directory).name.casefold() in {"resources", "fixtures", "testdata"}:
            skip = {n for n in skip if n.casefold() != "out"}
        return skip

    def create_workspace(self, project_root: str | Path, task_id: str | None = None) -> Path:
        source = Path(project_root).resolve()
        if not source.is_dir():
            raise ValueError(f"项目目录不存在：{source}")
        task = task_id or uuid.uuid4().hex
        target = self.workspace_root / task / source.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, target, ignore=self._ignore, dirs_exist_ok=True)
        from .compilation import copy_database
        copy_database(source,target)
        return target

    def create_snapshot(self, project_root: str | Path, label: str) -> Path:
        source = Path(project_root).resolve()
        target = self.snapshot_root / label / source.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(source, target, ignore=self._ignore, dirs_exist_ok=True)
        from .compilation import copy_database
        copy_database(source,target)
        return target

    @staticmethod
    def _checked_path(root: Path, relative: str) -> tuple[str, Path]:
        normalized = relative.replace("\\", "/")
        rel = Path(normalized)
        if not rel.parts or ":" in normalized or rel.anchor or any(part in {"", ".", ".."} for part in rel.parts):
            raise ValueError(f"写回路径不安全：{relative}")
        if any(part.lower() in {".git", ".vs", ".idea"} for part in rel.parts):
            raise ValueError(f"不能写回工程元数据目录：{relative}")
        target = root.joinpath(*rel.parts)
        resolved = target.resolve(strict=False)
        if resolved != root and root not in resolved.parents:
            raise ValueError(f"写回路径越界：{relative}")
        return rel.as_posix(), target

    @staticmethod
    def _files(root: Path) -> set[str]:
        if not root.exists():
            return set()
        return {
            path.relative_to(root).as_posix()
            for path in root.rglob("*")
            if path.is_file() and not any(part.lower() in {
                ".git", ".vs", ".idea", "__pycache__", "node_modules",
                "x64", "win32", "debug", "release", "build", "out", "bin", "obj"
            } for part in path.relative_to(root).parts)
        }

    def write_back(
        self,
        workspace: str | Path,
        project_root: str | Path,
        paths: list[str] | None = None,
        base_snapshot: str | Path | None = None,
    ) -> list[str]:
        source = Path(workspace).resolve()
        target = Path(project_root).resolve()
        base = Path(base_snapshot).resolve() if base_snapshot else None
        if not source.is_dir() or not target.is_dir():
            raise ValueError("写回路径不存在")

        requested = set(paths) if paths is not None else self._files(source) | self._files(target)
        changes: list[tuple[str, Path, Path, bytes | None, bytes | None]] = []
        for relative in sorted(requested):
            rel, source_file = self._checked_path(source, relative)
            _, target_file = self._checked_path(target, relative)
            base_file = self._checked_path(base, relative)[1] if base else None
            source_exists = source_file.is_file()
            target_exists = target_file.is_file()
            source_bytes = source_file.read_bytes() if source_exists else None
            target_bytes = target_file.read_bytes() if target_exists else None
            if source_bytes == target_bytes:
                continue

            if base_file is not None:
                base_exists = base_file.is_file()
                base_bytes = base_file.read_bytes() if base_exists else None
                if (target_exists != base_exists) or (target_exists and target_bytes != base_bytes):
                    raise WriteBackConflictError(f"项目文件在任务运行期间发生变化，未覆盖：{rel}")

            changes.append((rel, source_file, target_file, source_bytes, target_bytes))

        applied: list[tuple[Path, bytes | None]] = []
        try:
            for rel, _source_file, target_file, source_bytes, target_bytes in changes:
                target_file.parent.mkdir(parents=True, exist_ok=True)
                if source_bytes is None:
                    if target_file.exists():
                        target_file.unlink()
                else:
                    temporary = target_file.with_name(target_file.name + f".agent-{uuid.uuid4().hex}.tmp")
                    temporary.write_bytes(source_bytes)
                    os.replace(temporary, target_file)
                applied.append((target_file, target_bytes))
        except Exception:
            for target_file, old_bytes in reversed(applied):
                try:
                    if old_bytes is None:
                        target_file.unlink(missing_ok=True)
                    else:
                        temporary = target_file.with_name(target_file.name + f".rollback-{uuid.uuid4().hex}.tmp")
                        temporary.write_bytes(old_bytes)
                        os.replace(temporary, target_file)
                except OSError:
                    pass
            raise
        return [rel for rel, *_ in changes]

    def restore_snapshot(
        self,
        snapshot: str | Path,
        project_root: str | Path,
        paths: list[str] | None = None,
        expected_current: str | Path | None = None,
    ) -> list[str]:
        """Restore selected files from a snapshot with an optional ownership check.

        When ``expected_current`` is provided, every target file must still match
        that workspace before any file is changed. This prevents a regression
        rollback from overwriting a user's edit made after task write-back.
        """
        source = Path(snapshot).resolve()
        target = Path(project_root).resolve()
        expected = Path(expected_current).resolve() if expected_current else None
        if not source.is_dir() or not target.is_dir():
            raise ValueError("快照或项目目录不存在")
        requested = set(paths) if paths is not None else self._files(source) | self._files(target)
        entries: list[tuple[str, Path, Path, bytes | None]] = []
        for relative in sorted(requested):
            rel, snapshot_file = self._checked_path(source, relative)
            _, target_file = self._checked_path(target, relative)
            if expected is not None:
                _, expected_file = self._checked_path(expected, relative)
                expected_bytes = expected_file.read_bytes() if expected_file.is_file() else None
                current_bytes = target_file.read_bytes() if target_file.is_file() else None
                if current_bytes != expected_bytes:
                    raise WriteBackConflictError(f"回归恢复前发现外部修改，未覆盖：{rel}")
            old_bytes = snapshot_file.read_bytes() if snapshot_file.is_file() else None
            entries.append((rel, snapshot_file, target_file, old_bytes))

        applied: list[tuple[Path, bytes | None]] = []
        try:
            for rel, _snapshot_file, target_file, old_bytes in entries:
                current_bytes = target_file.read_bytes() if target_file.is_file() else None
                if current_bytes == old_bytes:
                    continue
                target_file.parent.mkdir(parents=True, exist_ok=True)
                if old_bytes is None:
                    if target_file.exists():
                        target_file.unlink()
                else:
                    temporary = target_file.with_name(target_file.name + f".restore-{uuid.uuid4().hex}.tmp")
                    temporary.write_bytes(old_bytes)
                    os.replace(temporary, target_file)
                applied.append((target_file, current_bytes))
        except Exception:
            for target_file, current_bytes in reversed(applied):
                try:
                    if current_bytes is None:
                        target_file.unlink(missing_ok=True)
                    else:
                        temporary = target_file.with_name(target_file.name + f".rollback-{uuid.uuid4().hex}.tmp")
                        temporary.write_bytes(current_bytes)
                        os.replace(temporary, target_file)
                except OSError:
                    pass
            raise
        return [rel for rel, *_ in entries]

    def remove_workspace(self, workspace: str | Path) -> None:
        target = Path(workspace).resolve()
        if target.exists() and self.workspace_root.resolve() in target.parents:
            shutil.rmtree(target.parent, ignore_errors=True)
