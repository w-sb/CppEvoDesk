"""SQLite task history and verified experience retrieval."""
from __future__ import annotations

from pathlib import Path
import hashlib
import json
import contextlib
import re
import sqlite3
from typing import Any

from .config import ensure_data_dirs
from .models import TaskOutcome, utc_now


class ExperienceStore:
    def __init__(self, data_root: str | Path | None = None):
        self.data_root = ensure_data_dirs(data_root)
        self.db_path = self.data_root / "experience.db"
        self._initialize()

    @contextlib.contextmanager
    def _connection(self):
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._connection() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY,
                    project_root TEXT NOT NULL,
                    requirement TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    record_path TEXT NOT NULL,
                    metrics_json TEXT NOT NULL,
                    reusable INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS experiences (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope TEXT NOT NULL,
                    title TEXT NOT NULL,
                    content_json TEXT NOT NULL,
                    source_task_id TEXT,
                    score REAL NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS templates (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    project_root TEXT NOT NULL,
                    title TEXT NOT NULL,
                    criteria_json TEXT NOT NULL,
                    source_task_id TEXT,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS versions (
                    version_id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    status TEXT NOT NULL,
                    manifest_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_recall ON experiences(scope,id);
                CREATE TABLE IF NOT EXISTS excluded_tasks (task_id TEXT PRIMARY KEY);
                """
            )

    def save_task(self, outcome: TaskOutcome, reusable: bool = True) -> None:
        with self._connection() as db:
            db.execute(
                """INSERT OR REPLACE INTO tasks
                   (task_id, project_root, requirement, status, created_at, record_path, metrics_json, reusable)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    outcome.task_id,
                    outcome.project_root,
                    outcome.requirement,
                    outcome.status,
                    outcome.created_at,
                    outcome.record_path,
                    json.dumps(outcome.metrics, ensure_ascii=False),
                    int(reusable),
                ),
            )

    @staticmethod
    def project_scope(project_root: str | Path) -> str:
        normalized = str(Path(project_root).resolve()).casefold()
        return "project:" + hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:20]

    def add_experience(self, scope: str, title: str, content: dict[str, Any], source_task_id: str, score: float = 0.0) -> int:
        with self._connection() as db:
            cursor = db.execute(
                """INSERT INTO experiences(scope, title, content_json, source_task_id, score, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (scope, title, json.dumps(content, ensure_ascii=False), source_task_id, score, utc_now()),
            )
            return int(cursor.lastrowid)

    def remember_success(self, outcome: TaskOutcome) -> list[int]:
        """Add only verified, reusable tasks to experience retrieval."""
        if outcome.status not in {"passed", "written_back"} or outcome.metrics.get("regression",{}).get("passed") is False:
            return []
        content: dict[str, Any] = {
            "requirement": outcome.requirement,
            "acceptance": [item.to_dict() for item in outcome.acceptance],
            "metrics": {k:outcome.metrics[k] for k in ('first_build_pass','requirements_completed',
                        'validated_functions','validation_seconds','model_name') if k in outcome.metrics},
            "schema": 2,
            "source_versions": [outcome.metrics[k] for k in ('original_stamp','workspace_stamp') if outcome.metrics.get(k)],
            "changed_files": outcome.changed_files,
            "workspace": outcome.workspace,
        }
        content["dependencies"] = [
            {"symbol":d['name'],"depends_on":d.get('dependencies',[])}
            for d in outcome.metrics.get('function_plan',[]) if d.get('kind')=='body']
        project_scope = self.project_scope(outcome.project_root)
        score = float(outcome.metrics.get("requirements_completed", 0.0))
        identifiers = [
            self.add_experience(
                project_scope,
                outcome.requirement[:120] or "已验收 C++ 任务",
                content,
                outcome.task_id,
                score,
            )
        ]
        if outcome.requirement.strip():
            identifiers.append(
                self.add_experience(
                    "cpp:generic",
                    outcome.requirement[:120] or "已验收 C++ 任务",
                    {"requirement":outcome.requirement,"changed_files":outcome.changed_files,
                     "language":"cpp","origin":project_scope,"first_build_pass":outcome.metrics.get("first_build_pass")},
                    outcome.task_id,
                    score,
                )
            )
        return identifiers

    def remember_rules(self,outcome):
        from .numeric import LEARNABLE
        if outcome.status!='written_back' or not outcome.config_snapshot.get('reusable',True):return
        if not outcome.metrics.get('regression',{}).get('passed'):return
        for d in outcome.metrics.get('function_plan',[]):
            name=d.get('numeric_repair')
            if name in LEARNABLE and d.get('repair_source')=='failed_example':
                self.add_experience('cpp:repair',name,{'rule':name},outcome.task_id,1.0)

    def active_rules(self):
        from .numeric import LEARNABLE
        with self._connection() as db:
            rows=db.execute("SELECT DISTINCT title FROM experiences WHERE scope='cpp:repair' AND NOT EXISTS "
                            "(SELECT 1 FROM excluded_tasks WHERE task_id=experiences.source_task_id)").fetchall()
        return sorted(r[0] for r in rows if r[0] in LEARNABLE)

    @staticmethod
    def _tokens(text: str) -> set[str]:
        words = {item.lower() for item in re.findall(r"[A-Za-z_][A-Za-z_0-9]*", text)}
        for run in re.findall(r"[\u4e00-\u9fff]+", text):
            words.update(run[index:index + 2] for index in range(max(1, len(run) - 1)))
        return words

    def set_excluded(self,task_id: str,exclude=True):
        with self._connection() as db:
            if exclude:db.execute("INSERT OR IGNORE INTO excluded_tasks VALUES (?)",(task_id,))
            else:db.execute("DELETE FROM excluded_tasks WHERE task_id=?",(task_id,))

    def memory_status(self,task_id,project):
        scope=self.project_scope(project)
        with self._connection() as db:
            row=db.execute('SELECT content_json FROM experiences WHERE scope=? AND source_task_id=? ORDER BY id DESC LIMIT 1',
                (scope,task_id)).fetchone()
            if not row:return '没有可复用的项目经验'
            if db.execute('SELECT 1 FROM excluded_tasks WHERE task_id=?',(task_id,)).fetchone():return '已手动排除'
        from .changes import source_stamp
        content=json.loads(row[0])
        versions=content.get('source_versions')
        if not versions:return '仅供检索，无版本绑定'
        return '版本匹配，可供检索' if source_stamp(project) in versions else '版本已变化，已暂停检索'

    def search_experiences(self, query: str, project_root: str | Path, limit: int = 4) -> list[dict[str, Any]]:
        scopes = (self.project_scope(project_root), "cpp:generic")
        with self._connection() as db:
            rows=[]
            for scope in scopes:
                rows.extend(db.execute("SELECT * FROM experiences WHERE scope=? AND NOT EXISTS "
                    "(SELECT 1 FROM excluded_tasks WHERE task_id=experiences.source_task_id) "
                    "ORDER BY id DESC LIMIT 400",(scope,)).fetchall())
        query_tokens = self._tokens(query)
        current=None
        local_ids={r['source_task_id'] for r in rows if r['scope']==scopes[0]}
        ranked: list[tuple[float, int, dict[str, Any]]] = []
        for row in rows:
            try:
                content = json.loads(row["content_json"])
            except json.JSONDecodeError:
                continue
            if not isinstance(content,dict):continue
            if row['scope']==scopes[1] and (content.get('origin')==scopes[0] or row['source_task_id'] in local_ids):
                continue
            if row['scope']==scopes[0]:
                content.pop('verified_file_samples',None)
                versions=content.get('source_versions')
                if versions:
                    from .changes import source_stamp
                    if current is None:current=source_stamp(project_root)
                    if current not in versions:continue
                else:
                    content['metrics']={k:v for k,v in content.get('metrics',{}).items() if k in ('first_build_pass','requirements_completed')}
            haystack = row["title"]+" "+str(content.get("requirement",""))+" "+" ".join(content.get("changed_files",[]))
            terms=self._tokens(haystack)
            overlap = len(query_tokens & terms)
            score = float(row["score"]) + 3*overlap/max(1,len(query_tokens|terms)) + (0.75 if row["scope"]==scopes[0] else 0)
            if overlap == 0:
                continue
            ranked.append((score, int(row["id"]), {
                "title": row["title"],
                "scope": row["scope"],
                "source_task_id": row["source_task_id"],
                "content": content if row["scope"]==scopes[0] else {k:content[k] for k in ("requirement","changed_files","first_build_pass") if k in content},
            }))
        ranked.sort(key=lambda item: (-item[0], -item[1]))
        unique={}
        for _,_,entry in ranked:
            ident=entry['source_task_id'] or entry['title']
            unique.setdefault(ident,entry)
        return list(unique.values())[:limit]

    def save_template(self, project_root: str, title: str, criteria: list[dict[str, Any]], source_task_id: str) -> int:
        with self._connection() as db:
            cursor = db.execute(
                """INSERT INTO templates(project_root, title, criteria_json, source_task_id, created_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (project_root, title, json.dumps(criteria, ensure_ascii=False), source_task_id, utc_now()),
            )
            return int(cursor.lastrowid)

    def list_tasks(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._connection() as db:
            rows = db.execute("SELECT * FROM tasks ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [dict(row) for row in rows]

    def add_version(self, version_id: str, kind: str, status: str, manifest: dict[str, Any]) -> None:
        with self._connection() as db:
            db.execute(
                "INSERT OR REPLACE INTO versions(version_id, kind, status, manifest_json, created_at) VALUES (?, ?, ?, ?, ?)",
                (version_id, kind, status, json.dumps(manifest, ensure_ascii=False), utc_now()),
            )
