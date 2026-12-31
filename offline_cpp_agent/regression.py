"""Fixed regression cases for candidate versions and startup safety."""
from __future__ import annotations

from dataclasses import dataclass, asdict, field
from pathlib import Path
import json
import time
import uuid
from typing import Any, TYPE_CHECKING

from .config import ensure_data_dirs, write_json_atomic
from .evolution import tree_sha256
from .models import AcceptanceCriterion, ProjectConfig, TaskOutcome

if TYPE_CHECKING:
    from .task_engine import AgentTaskEngine


@dataclass
class RegressionCase:
    case_id: str
    project_root: str
    requirement: str
    acceptance: list[dict[str, Any]]
    config: dict[str, Any]
    source_task_id: str = ""
    created_at: str = ""
    enabled: bool = True
    # Metrics captured when the case was accepted. These are lower bounds for
    # future runs, so a case can detect a silent behavior regression.
    baseline_metrics: dict[str, float] = field(default_factory=dict)
    baseline_tree_sha256: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RegressionCase":
        fields = {key: value for key, value in data.items() if key in cls.__dataclass_fields__}
        return cls(**fields)


class RegressionSuite:
    """Stores immutable-by-default task cases and executes them in isolation."""

    def __init__(self, data_root: str | Path | None = None):
        self.data_root = ensure_data_dirs(data_root)
        self.case_root = self.data_root / "regression" / "cases"
        self.result_root = self.data_root / "regression" / "results"
        self.case_root.mkdir(parents=True, exist_ok=True)
        self.result_root.mkdir(parents=True, exist_ok=True)

    def list_cases(self, enabled_only: bool = True) -> list[RegressionCase]:
        cases: list[RegressionCase] = []
        for path in sorted(self.case_root.glob("*.json")):
            try:
                case = RegressionCase.from_dict(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError, TypeError, ValueError):
                continue
            if enabled_only and not case.enabled:
                continue
            cases.append(case)
        return cases

    @staticmethod
    def _safe_case_id(case_id: str) -> str:
        value = str(case_id).strip()
        if not value or value in {".", ".."} or Path(value).name != value:
            raise ValueError(f"非法回归用例 ID：{case_id}")
        return value

    def get_case(self, case_id: str) -> RegressionCase | None:
        try:
            safe_id = self._safe_case_id(case_id)
        except ValueError:
            return None
        path = self.case_root / f"{safe_id}.json"
        if not path.exists():
            return None
        try:
            return RegressionCase.from_dict(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError, TypeError, ValueError):
            return None

    def save_case(self, case: RegressionCase) -> Path:
        safe_id = self._safe_case_id(case.case_id)
        case.case_id = safe_id
        path = self.case_root / f"{safe_id}.json"
        write_json_atomic(path, case.to_dict())
        return path

    def add_from_outcome(self, outcome: TaskOutcome) -> RegressionCase:
        case_id = f"case_{outcome.task_id}"
        case = RegressionCase(
            case_id=case_id,
            project_root=outcome.project_root,
            requirement=outcome.requirement,
            acceptance=[item.to_dict() for item in outcome.acceptance],
            config=outcome.config_snapshot or {
                "project_root": outcome.project_root,
                "simulation_seconds": 60.0,
                "max_repair_rounds": 1,
                "timeout_seconds": 1200,
            },
            source_task_id=outcome.task_id,
            created_at=outcome.created_at or str(time.time()),
            baseline_metrics={
                key: float(outcome.metrics.get(key, 0.0))
                for key in (
                    "requirements_completed",
                    "build_pass_rate",
                    "test_pass_rate",
                    "simulation_pass_rate",
                )
                if key in outcome.metrics
            },
            baseline_tree_sha256=tree_sha256(outcome.project_root),
        )
        self.save_case(case)
        return case

    def disable_case(self, case_id: str) -> bool:
        case = self.get_case(case_id)
        if not case:
            return False
        case.enabled = False
        self.save_case(case)
        return True

    def run(
        self,
        engine: "AgentTaskEngine",
        limit: int | None = None,
        case_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        cases = self.list_cases()
        if case_ids is not None:
            wanted = set(case_ids)
            cases = [case for case in cases if case.case_id in wanted]
        if limit is not None:
            cases = cases[:max(0, limit)]
        run_id = f"reg_{uuid.uuid4().hex[:12]}"
        case_results: list[dict[str, Any]] = []

        for case in cases:
            result: dict[str, Any] = {
                "case_id": case.case_id,
                "source_task_id": case.source_task_id,
                "project_root": case.project_root,
                "requirement": case.requirement,
                "baseline_metrics": case.baseline_metrics,
                "baseline_tree_sha256": case.baseline_tree_sha256,
            }
            project = Path(case.project_root)
            if not project.is_dir():
                result.update({"passed": False, "status": "missing_project", "error": "固定回归项目目录不存在"})
                case_results.append(result)
                continue
            try:
                config = ProjectConfig.from_dict(case.config)
                config.project_root = str(project.resolve())
                # A fixed regression is one deterministic validation pass. It
                # never asks the model for a new patch and never writes back.
                config.max_repair_rounds = 1
                acceptance = [AcceptanceCriterion(**item) for item in case.acceptance]
                # Use a fresh engine so the caller's task lock and stop flag cannot
                # affect a regression run. reusable=False prevents recursive case creation.
                regression_engine = engine.__class__(engine.data_root, model_client=engine.model_client)
                outcome = regression_engine.run_task(
                    project,
                    case.requirement,
                    config,
                    acceptance=acceptance,
                    write_back=False,
                    reusable=False,
                    human_confirmation=False,
                    dry_run=True,
                )
                current_metrics = outcome.metrics if isinstance(outcome.metrics, dict) else {}
                metric_regressions: dict[str, dict[str, float]] = {}
                for key, baseline in case.baseline_metrics.items():
                    current = float(current_metrics.get(key, 0.0))
                    if current < float(baseline):
                        metric_regressions[key] = {
                            "baseline": float(baseline),
                            "current": current,
                        }
                case_passed = outcome.status == "passed" and not metric_regressions
                result.update({
                    "passed": case_passed,
                    "status": (
                        "metric_regression"
                        if outcome.status == "passed" and metric_regressions
                        else outcome.status
                    ),
                    "task_id": outcome.task_id,
                    "metrics": current_metrics,
                    "metric_regressions": metric_regressions,
                    "error": outcome.error,
                    "record_path": outcome.record_path,
                })
            except Exception as exc:
                result.update({"passed": False, "status": "exception", "error": str(exc)})
            case_results.append(result)

        passed = all(item["passed"] for item in case_results) if case_results else False
        metrics_list: list[dict[str, Any]] = []
        for item in case_results:
            metrics = item.get("metrics", {})
            metrics = metrics if isinstance(metrics, dict) else {}
            # A failed case is a zero for every gating metric, even when it
            # produced partial metrics before failing.
            metrics_list.append(metrics if item.get("passed") else {})
        aggregate = {
            "requirements_completed": min(
                (float(item.get("requirements_completed", 0.0)) for item in metrics_list),
                default=1.0 if passed else 0.0,
            ),
            "build_pass_rate": min(
                (float(item.get("build_pass_rate", 0.0)) for item in metrics_list),
                default=1.0 if passed else 0.0,
            ),
            "test_pass_rate": min(
                (float(item.get("test_pass_rate", 0.0)) for item in metrics_list),
                default=1.0 if passed else 0.0,
            ),
            "simulation_pass_rate": min(
                (float(item.get("simulation_pass_rate", 0.0)) for item in metrics_list),
                default=1.0 if passed else 0.0,
            ),
        }
        report = {
            "run_id": run_id,
            "created_at": time.time(),
            "passed": passed,
            "case_count": len(cases),
            "case_pass_rate": sum(bool(c["passed"]) for c in case_results) / len(cases) if cases else None,
            "passed_count": sum(bool(c["passed"]) for c in case_results),
            "failed_case_ids": [item["case_id"] for item in case_results if not item["passed"]],
            "cases": case_results,
            "metrics": aggregate,
        }
        result_path = self.result_root / f"{run_id}.json"
        record_path = self.data_root / "tasks" / f"{run_id}.json"
        report["result_path"] = str(result_path)
        report["record_path"] = str(record_path)
        write_json_atomic(result_path, report)
        # Keep a task-shaped JSON record so the desktop history and operators'
        # audit workflow can see fixed-regression runs next to ordinary tasks.
        write_json_atomic(record_path, {
            "task_id": run_id,
            "record_type": "fixed_regression",
            "project_root": "",
            "requirement": "运行固定回归集",
            "status": "passed" if passed else "failed",
            "created_at": report["created_at"],
            "record_path": str(record_path),
            "metrics": report["metrics"],
            "regression": report,
        })
        return report

    def latest_result(self) -> dict[str, Any] | None:
        reports = sorted(self.result_root.glob("*.json"), key=lambda path: path.stat().st_mtime, reverse=True)
        if not reports:
            return None
        try:
            return json.loads(reports[0].read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
