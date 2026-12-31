"""Requirement criteria, runtime assertions, and test metrics."""
from __future__ import annotations

from pathlib import Path
import re
from typing import Any

from .models import AcceptanceCriterion, CommandResult


class AcceptanceEngine:
    def generate(self, requirement: str, project_summary: str = "", *, tests_only: bool = False) -> list[AcceptanceCriterion]:
        text = requirement.strip()
        criteria = [
            AcceptanceCriterion("build", "项目必须成功编译。", "build"),
            AcceptanceCriterion("test", "自动测试命令或需求对应的运行日志断言必须通过。", "test"),
            AcceptanceCriterion("simulation", "运行程序必须正常退出。", "simulation"),
        ]
        for i,line in enumerate(text.splitlines()):
            m=re.fullmatch(r'验收输出[：:]\s*(.+)',line.strip())
            if m:
                criteria.append(AcceptanceCriterion(f'output_{i}', '测试或运行必须完整输出指定行', 'output_line',expected=m[1].strip()))
        if tests_only:
            return criteria[:2]+criteria[3:]
        if any(word in text for word in ("日志", "输出", "记录")):
            criteria.append(AcceptanceCriterion("log", "运行日志必须满足需求要求的断言。", "log", expected=True))
        return criteria

    def evaluate(
        self,
        criteria: list[AcceptanceCriterion],
        build: CommandResult,
        test: CommandResult | None,
        simulation: CommandResult | None,
        simulation_metrics: dict[str, Any] | None = None,
    ) -> tuple[bool, dict[str, Any]]:
        simulation_metrics = simulation_metrics or {}
        simulation_output = simulation.output if simulation else ""
        rule_results: dict[str, tuple[bool, dict[str, Any]]] = {}
        for criterion in criteria:
            if criterion.criterion_type in {"log", "state_machine"} and isinstance(criterion.expected, dict):
                rule_results[criterion.criterion_id] = self._evaluate_rules(
                    simulation_output, criterion.expected, simulation_metrics
                )
        generated_tests = [
            rule_results[item.criterion_id][0]
            for item in criteria
            if item.criterion_type in {"log", "state_machine"}
            and item.criterion_id in rule_results
        ]
        generated_test_pass = (
            bool(simulation and simulation.ok)
            and (
                all(generated_tests)
                if generated_tests
                else bool(simulation_output.strip() or simulation_metrics.get("exists"))
            )
        )
        # When the project has no configured test command, the generated runtime
        # assertions and a successful bounded simulation form the first smoke test.
        test_pass = test.ok if test is not None else generated_test_pass

        metrics: dict[str, Any] = {
            "build_pass": build.ok,
            "test_pass": bool(test_pass),
            "simulation_pass": bool(simulation and simulation.ok),
            "simulation_metrics": simulation_metrics,
            "generated_test_pass": generated_test_pass,
        }
        passed = True
        for criterion in criteria:
            if not criterion.required:
                continue
            if criterion.criterion_type == "build":
                criterion_pass = build.ok
            elif criterion.criterion_type == "test":
                criterion_pass = bool(test_pass)
            elif criterion.criterion_type == "output_line":
                criterion_pass = bool(isinstance(criterion.expected,str) and criterion.expected.strip()
                    and any(r and r.ok and criterion.expected.strip() in [s.strip() for s in r.output.splitlines()]
                        for r in (test,simulation)))
            elif criterion.criterion_type == "simulation":
                criterion_pass = bool(simulation and simulation.ok)
            elif criterion.criterion_type == "log":
                if criterion.criterion_id in rule_results:
                    criterion_pass = rule_results[criterion.criterion_id][0]
                    metrics[f"assertion_{criterion.criterion_id}"] = rule_results[criterion.criterion_id][1]
                elif isinstance(criterion.expected, str):
                    criterion_pass = bool(simulation and simulation.ok and criterion.expected in simulation_output)
                elif criterion.expected is True:
                    criterion_pass = bool(simulation and simulation.ok and simulation_output.strip())
                else:
                    criterion_pass = False
            elif criterion.criterion_type == "state_machine":
                if criterion.criterion_id in rule_results:
                    criterion_pass = rule_results[criterion.criterion_id][0]
                    metrics[f"assertion_{criterion.criterion_id}"] = rule_results[criterion.criterion_id][1]
                else:
                    criterion_pass = bool(test and test.ok and simulation and simulation.ok)
            else:
                criterion_pass = False
            metrics[f"criterion_{criterion.criterion_id}"] = criterion_pass
            passed = passed and criterion_pass
        required_count = sum(1 for criterion in criteria if criterion.required)
        complete_count = sum(
            1 for key, value in metrics.items() if key.startswith("criterion_") and value
        )
        metrics["requirements_completed"] = complete_count / max(1, required_count)
        return passed, metrics

    @staticmethod
    def _evaluate_rules(
        output: str, rules: dict[str, Any], simulation_metrics: dict[str, Any]
    ) -> tuple[bool, dict[str, Any]]:
        checks: dict[str, bool] = {}
        for index, expected in enumerate(rules.get("contains_all", [])):
            checks[f"contains_all_{index}"] = str(expected) in output
        for index, forbidden in enumerate(rules.get("contains_none", [])):
            checks[f"contains_none_{index}"] = str(forbidden) not in output
        position = 0
        for index, expected in enumerate(rules.get("ordered_contains", [])):
            found = output.find(str(expected), position)
            checks[f"ordered_contains_{index}"] = found >= 0
            if found >= 0:
                position = found + len(str(expected))
        position = 0
        for index, pattern in enumerate(rules.get("ordered_regex", [])):
            try:
                match = re.search(str(pattern), output[position:], flags=re.IGNORECASE | re.DOTALL)
            except re.error:
                match = None
            checks[f"ordered_regex_{index}"] = match is not None
            if match:
                position += match.end()
        for pattern, minimum in rules.get("minimum_counts", {}).items():
            try:
                count = len(re.findall(str(pattern), output, flags=re.IGNORECASE | re.DOTALL))
            except re.error:
                count = 0
            checks[f"minimum_count_{pattern}"] = count >= int(minimum)
        last_unit_position = 0
        for unit_id, patterns in rules.get("per_unit_ordered_regex", {}).items():
            unit_position = 0
            for index, pattern in enumerate(patterns):
                try:
                    match = re.search(str(pattern), output[unit_position:], flags=re.IGNORECASE | re.DOTALL)
                except re.error:
                    match = None
                checks[f"unit_{unit_id}_state_{index}"] = match is not None
                if match:
                    unit_position += match.end()
            last_unit_position = max(last_unit_position, unit_position)
        position = last_unit_position
        for index, pattern in enumerate(rules.get("after_all_units_regex", [])):
            try:
                match = re.search(str(pattern), output[position:], flags=re.IGNORECASE | re.DOTALL)
            except re.error:
                match = None
            checks[f"after_all_units_{index}"] = match is not None
            if match:
                position += match.end()
        for key, expected in rules.get("simulation_metrics", {}).items():
            checks[f"metric_{key}"] = simulation_metrics.get(key) == expected
        minimum_duration = rules.get("duration_seconds_min")
        if minimum_duration is not None:
            checks["duration_seconds_min"] = float(simulation_metrics.get("duration_seconds", 0.0)) >= float(minimum_duration)
        maximum_duration = rules.get("duration_seconds_max")
        if maximum_duration is not None:
            checks["duration_seconds_max"] = float(simulation_metrics.get("duration_seconds", 0.0)) <= float(maximum_duration)
        return bool(checks) and all(checks.values()), checks
