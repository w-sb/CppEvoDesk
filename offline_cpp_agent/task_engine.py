"""Task orchestration for isolated C++ changes."""
from __future__ import annotations

from pathlib import Path
import json
import threading
import time
import uuid
from typing import Any, Callable

from .acceptance import AcceptanceEngine
from .config import ensure_data_dirs, save_project_config
from .experience import ExperienceStore
from .evolution import VersionManager
from .model_client import ModelUnavailable
from .models import AcceptanceCriterion, ProjectConfig, TaskOutcome
from .project import read_project_context
from .regression import RegressionSuite
from .runner import CommandRunner
from .workspace import WorkspaceManager
from . import changes
from . import corecode


class AgentTaskEngine:
    def __init__(self, data_root: str | Path | None = None, model_client: Any | None = None):
        self.data_root = ensure_data_dirs(data_root)
        self.workspace_manager = WorkspaceManager(self.data_root)
        self.store = ExperienceStore(self.data_root)
        self.version_manager = VersionManager(self.data_root, store=self.store)
        self.regression_suite = RegressionSuite(self.data_root)
        self.acceptance_engine = AcceptanceEngine()
        from .local_cpu import LocalCPU
        self.model_client = model_client if model_client is not None else LocalCPU()
        self.stop_event = threading.Event()
        self.current_task_id: str | None = None
        self._run_lock = threading.Lock()

    def stop(self) -> None:
        self.stop_event.set()

    def run_task(
        self,
        project_root: str | Path,
        requirement: str,
        config: ProjectConfig,
        acceptance: list[AcceptanceCriterion] | None = None,
        write_back: bool = True,
        reusable: bool = True,
        human_confirmation: bool | None = None,
        confirm_callback: Callable[[TaskOutcome], bool] | None = None,
        dry_run: bool = False,
    ) -> TaskOutcome:
        started = time.monotonic()
        project = Path(project_root).resolve()
        task_id = uuid.uuid4().hex[:16]
        outcome = TaskOutcome(
            task_id=task_id,
            project_root=str(project),
            requirement=requirement,
            status="running",
        )
        if not self._run_lock.acquire(blocking=False):
            outcome.status = "rejected"
            outcome.error = "已有任务正在运行，请等待当前任务结束。"
            return outcome

        self.current_task_id = task_id
        policy,policy_id=corecode.snapshot(self.data_root)
        code_token=corecode.current.set(policy)
        self.stop_event.clear()
        # Regression mode is validation-only by contract.
        if dry_run:
            write_back = False
            outcome.metrics["execution_mode"] = "fixed_regression"
        config.project_root = str(project)
        outcome.config_snapshot = config.to_dict()
        outcome.config_snapshot['core_version']=policy_id
        workspace = None
        changed_files: list[str] = []
        diagnostics = ""
        try:
            save_project_config(config, self.data_root)
            outcome.snapshot_path = str(self.workspace_manager.create_snapshot(project, f"{task_id}_before"))
            workspace = self.workspace_manager.create_workspace(project, task_id)
            outcome.workspace = str(workspace)
            criteria = acceptance or self.acceptance_engine.generate(requirement,
                tests_only=bool((config.test_command.strip() or changes.examples(requirement)) and not config.run_command.strip()))
            outcome.acceptance = criteria
            outcome.config_snapshot['reusable']=reusable
            if len(set(c.criterion_id for c in criteria))!=len(criteria):
                raise ValueError('验收条件编号重复')
            structured=bool(changes.parse(requirement))
            scoped=not dry_run and structured
            examples=changes.examples(requirement)
            if examples:
                import os
                if not os.environ.get("CPPEVODESK_EXAMPLE_TEMPLATE"):
                    raise ValueError("样例模式需要本地测试模板。可使用工程的测试命令替代样例行。")
                from .project import find_vsdevcmd
                tools=find_vsdevcmd()
                if not tools:raise ValueError('样例验收需要 VS2022 x64 工具链')
            if scoped:
                if not (examples or config.test_command.strip() or config.run_command.strip()):
                    raise ValueError('函数任务需要独立测试或运行命令')
                for c in self.acceptance_engine.generate(requirement,tests_only=True):
                    if c.criterion_type=='output_line':
                        match=next((x for x in criteria if x.criterion_id==c.criterion_id),None)
                        if not match:criteria.append(c)
                        elif not match.required or match.expected!=c.expected or match.criterion_type!=c.criterion_type:
                            raise ValueError('验收输出与需求冲突')
            plan=[]
            body_mode=False
            original_stamp=changes.source_stamp(project) if scoped else None
            if scoped:
                changes.check_stamp(outcome.snapshot_path,original_stamp)
            evidence={}
            retry_only=[]
            sample_failures=[]
            learned_rules=self.store.active_rules() if scoped and reusable and examples else []

            for round_number in range(1, max(1, config.max_repair_rounds) + 1):
                if self.stop_event.is_set():
                    outcome.status = "stopped"
                    outcome.error = "用户停止任务"
                    break

                operations = []
                targets=[]
                if scoped:
                    from . import bodies
                    if not body_mode:
                        plan=changes.locate(workspace,requirement,self.stop_event,project)
                    body_mode=plan[0].get('kind')=='body'
                    targets=[d for d in plan if not retry_only or d['name'] in retry_only]
                    if not body_mode and examples:
                        from .numeric import on_failure
                        for d in targets:
                            if any(f==d['name'] for f,*_ in examples):
                                d['learned_rules']=learned_rules
                                d['rule_samples']=[(a,b,z) for f,a,b,z in examples if f==d['name']]
                                if d['name'] in sample_failures:on_failure(d)
                    if round_number==1 and not body_mode and reusable:
                        changes.reuse(plan,self.store.search_experiences(requirement,project),
                            self.store.project_scope(project))
                    try:
                        applied=changes.apply(workspace,targets,self.model_client,diagnostics,self.stop_event)
                    except ValueError as exc:
                        if round_number==config.max_repair_rounds or '工作区' in str(exc):raise
                        diagnostics+=('\nFailed: '+str(exc) if body_mode else '\nFailed: invalid single expression. No functions, comments or extra code.')
                        continue
                    for item in applied:
                        if item not in changed_files:changed_files.append(item)
                    if not changed_files:
                        diagnostics+='\nFailed: same expression as the original implementation.'
                        continue
                elif not dry_run:
                    try:
                        selector = getattr(self.model_client, "project_context", None)
                        experiences = self.store.search_experiences(requirement, project, limit=4) if reusable else []
                        context = (selector(workspace, requirement, diagnostics, experiences) if selector
                                   else read_project_context(workspace, query=requirement))
                        if experiences and not selector:
                            context += "\n\n### 已验收的相似任务经验\n" + json.dumps(
                                experiences, ensure_ascii=False
                            )[:6000]
                        prompt_feedback = ("[retry]\n" if selector and round_number>2 else "") + diagnostics
                        operations = self.model_client.propose_operations(requirement, context, prompt_feedback)
                    except ModelUnavailable as exc:
                        outcome.status = "model_unavailable"
                        outcome.error = str(exc)
                        break
                    validator = getattr(self.model_client, "validate_sources", None)
                    if validator:
                        validator(workspace, operations, context)
                    applied = self._apply_operations(workspace, operations)
                    if not applied:
                        raise ValueError("模型未返回可执行的文件修改")
                    for item in applied:
                        if item not in changed_files:
                            changed_files.append(item)

                evidence={rel:changes.sha((workspace/rel).read_bytes()) for rel in changed_files if (workspace/rel).is_file()}
                stamp=changes.source_stamp(workspace) if scoped else None
                build = self._run_command(config.build_command, workspace, config, task_id, round_number, "build")
                changes.check_stamp(workspace,stamp)
                test = None
                example_result=None
                if build.ok and examples:
                    check=self.data_root/'logs'/task_id/f'assert_{round_number}'
                    check.mkdir(parents=True,exist_ok=False)
                    (check/'sample.cpp').write_text(changes.example_driver(workspace,requirement),encoding='utf8')
                    test=self._run_command(f'call "{tools}" -arch=x64 -host_arch=x64 && cl /nologo /std:c++17 /EHsc sample.cpp /Fe:sample.exe && sample.exe',
                        check,config,task_id,round_number,'examples')
                    example_result=test
                if build.ok and (test is None or test.ok) and config.test_command.strip():
                    test = self._run_command(config.test_command, workspace, config, task_id, round_number, "test")
                    changes.check_stamp(workspace,stamp)
                simulation = None
                if build.ok and (test is None or test.ok) and config.run_command.strip():
                    simulation = self._run_command(config.run_command, workspace, config, task_id, round_number, "simulation")
                    changes.check_stamp(workspace,stamp)
                passed, metrics = self.acceptance_engine.evaluate(criteria, build, test, simulation, {})
                passed = bool(passed and build.ok and (test is None or test.ok)
                              and (simulation is None or simulation.ok)
                              and any(c.required for c in criteria))
                metrics.update({
                    "repair_round": round_number,
                    "execution_mode": "fixed_regression" if dry_run else "task",
                    "build_pass_rate": 1.0 if build.ok else 0.0,
                    "test_pass_rate": 1.0 if metrics.get("test_pass") else 0.0,
                    "simulation_pass_rate": 1.0 if simulation and simulation.ok else 0.0,
                })
                tool_error = next((result for result in (build, test, simulation)
                                   if result is not None and (result.return_code is None or result.timed_out)), None)
                metrics["failure_kind"] = ("environment" if tool_error else "build" if not build.ok
                    else "test" if test and not test.ok else "simulation" if simulation and not simulation.ok
                    else "acceptance" if not passed else None)
                metrics["function_plan"]=plan
                metrics["examples"]=examples
                metrics["requested_functions"]=[x['name'] for x in targets]
                if body_mode:
                    plan=bodies.refresh(workspace,plan,project)
                    retry_only=bodies.retry(plan,build,test)
                    if build.ok:
                        for d in plan:
                            if d['name'] in retry_only:bodies.bounded_retry(d,test)
                else:
                    retry_only=changes.retry_scope(plan,build,example_result) if scoped else []
                metrics['original_stamp']=original_stamp
                metrics["retry_only"]=retry_only
                metrics['parameter_repairs']=[{'name':d['name'],'parameter':d['bound_tried']}
                    for d in targets if d.get('repair_source')=='failed_test_parameter_bound']
                sample_failures=retry_only if build.ok and example_result and not example_result.ok else []
                metrics['numeric_repairs']=[{'name':d['name'],'rule':d['numeric_repair'],'source':d['repair_source']}
                                             for d in targets if 'numeric_repair' in d]
                metrics["diagnostic_locations"]=changes.errors(build.output)
                metrics["validated_files"]=evidence
                if scoped and any(changes.sha((workspace/r).read_bytes())!=v for r,v in evidence.items()):
                    raise ValueError('构建或测试改写了候选文件，结果无效')
                outcome.metrics = metrics
                outcome.rounds.append({
                    "round": round_number,
                    "signature_preserved": [op["path"] for op in operations if op.get("signature_preserved")],
                    "build": build.to_dict(),
                    "test": test.to_dict() if test else None,
                    "example_test": example_result.to_dict() if example_result else None,
                    "simulation": simulation.to_dict() if simulation else None,
                    "metrics": metrics,
                    "changed_files": sorted(changed_files),
                })
                diagnostics = (diagnostics[-1200:] + "\n" + self._diagnostics(build, test, simulation, metrics))
                if metrics["diagnostic_locations"]:
                    diagnostics+='\n'+metrics["diagnostic_locations"][0]['message']
                for c in criteria:
                    if c.criterion_type=='output_line' and not metrics.get('criterion_'+c.criterion_id):
                        diagnostics+='\nFailed: expected exact output line '+str(c.expected)
                if body_mode:
                    failed_lines=[]
                    for attempt in outcome.rounds:
                        for key in ('build','test','simulation'):
                            log=(attempt.get(key) or {}).get('output','')
                            failed_lines.extend(s[:300] for s in log.splitlines() if s.startswith('Failed '))
                    diagnostics+='\n'+'\n'.join(dict.fromkeys(failed_lines))[-1600:]
                if self.stop_event.is_set():
                    outcome.status = "stopped"
                    outcome.error = "用户停止任务"
                    break
                if tool_error:
                    outcome.status = "failed"
                    outcome.error = "命令未能启动或执行超时，停止自动改码。" + tool_error.output[-500:]
                    break
                if passed:
                    outcome.status = "passed"
                    break
                if round_number == max(1, config.max_repair_rounds):
                    outcome.status = "failed"
                    outcome.error = "达到最大自动修复轮数后仍未满足验收条件"

            if outcome.status == "running":
                outcome.status = "failed"
                outcome.error = "任务未完成验收流程"

            outcome.changed_files = sorted(changed_files)
            if outcome.status == "passed":
                if scoped:
                    verified=plan if body_mode else changes.locate(workspace,requirement)
                    changes.check_stamp(project,original_stamp)
                    outcome.metrics['workspace_stamp']=changes.source_stamp(workspace)
                    outcome.metrics['validated_functions']=[dict(path=d['path'],goal=d['goal'],signature=d['signature'],
                        expr=changes.expression(d['old'],d['args'])) for d in verified if d.get('kind')!='body']
                    if body_mode and [(x['path'],x['name'],x['signature']) for x in plan]!=[(x['path'],x['name'],x['signature']) for x in verified]:
                        raise ValueError('函数签名发生变化，取消写回')
                    if any(changes.sha((workspace/r).read_bytes())!=v for r,v in evidence.items()):
                        raise ValueError('清理后函数候选内容改变，取消写回')
                if write_back:
                    needs_confirmation = config.human_confirmation if human_confirmation is None else human_confirmation
                    approve = bool(confirm_callback(outcome)) if needs_confirmation and confirm_callback else not needs_confirmation
                    if approve:
                        changes.check_stamp(project,original_stamp)
                        changes.check_stamp(workspace,outcome.metrics.get('workspace_stamp'))
                        self.workspace_manager.create_snapshot(project, f"{task_id}_before_writeback")
                        outcome.changed_files = self.workspace_manager.write_back(
                            workspace, project, paths=outcome.changed_files, base_snapshot=outcome.snapshot_path
                        )
                        outcome.status = "written_back"
                    else:
                        outcome.status = "awaiting_confirmation"
        except InterruptedError as exc:
            outcome.status='stopped'
            outcome.error=str(exc)
        except Exception as exc:
            if outcome.status in {"running", "passed", "awaiting_confirmation"}:
                outcome.status = "failed"
            outcome.error = str(exc)
        finally:
            outcome.metrics["first_build_pass"] = (
                outcome.rounds[0]["metrics"]["build_pass"] if outcome.rounds else None
            )
            outcome.metrics["validation_seconds"] = round(time.monotonic() - started, 3)
            outcome.metrics["model_name"] = None if dry_run else getattr(self.model_client, "model", None)
            outcome.changed_files = sorted(outcome.changed_files or changed_files)
            record_path = self.data_root / "tasks" / f"{task_id}.json"
            outcome.record_path = str(record_path)
            try:
                outcome.write_json(record_path)
                reusable_result = False
                if outcome.status == "written_back":
                    reusable_result = self._finalize_verified_outcome(outcome)
                    outcome.write_json(record_path)
                self.store.save_task(outcome, reusable=reusable_result)
            finally:
                self.current_task_id = None
                corecode.current.reset(code_token)
                self._run_lock.release()
        return outcome

    def _finalize_verified_outcome(self, outcome: TaskOutcome) -> bool:
        try:
            existing_cases = self.regression_suite.list_cases()
            regression = self.regression_suite.run(self, limit=max(10, len(existing_cases))) if existing_cases else None
        except Exception as exc:
            regression={"passed":False,"reason":str(exc),"metrics":{},"case_count":0,"failed_case_ids":[]}
        if regression is None:
            regression = {
                "passed": True,
                "case_count": 0,
                "failed_case_ids": [],
                "metrics": {
                    "requirements_completed": 1.0,
                    "build_pass_rate": 1.0,
                    "test_pass_rate": 1.0,
                    "simulation_pass_rate": 1.0,
                },
                "reason": "首次验收任务，用于建立固定回归集",
            }
        outcome.metrics["regression"] = regression
        regression_passed = bool(regression.get("passed"))
        if not regression_passed and outcome.status == "written_back":
            try:
                restored = self.workspace_manager.restore_snapshot(
                    outcome.snapshot_path,
                    outcome.project_root,
                    paths=outcome.changed_files,
                    expected_current=outcome.workspace,
                )
                outcome.metrics["regression_rollback"] = {
                    "status": "restored",
                    "files": restored,
                }
                outcome.status = "failed_regression"
                outcome.error = "固定回归集未通过，已恢复到任务开始前版本；失败候选和报告已保留"
            except Exception as exc:
                outcome.metrics["regression_rollback"] = {
                    "status": "conflict_or_error",
                    "error": str(exc),
                }
                outcome.status = "failed_regression"
                outcome.error = f"固定回归集未通过，恢复任务开始前版本失败：{exc}"
        if not outcome.config_snapshot.get('reusable',True):
            return False
        if regression_passed:
            self.store.remember_success(outcome)
            self.store.remember_rules(outcome)
        outcome.metrics["evolution"] = self.version_manager.record_verified_task(
            outcome.task_id,
            outcome.project_root,
            outcome.metrics,
            outcome.requirement,
            regression=regression,
        )
        # A failed regression is retained as a failed candidate, but it must
        # not silently become a new permanent benchmark case.
        if regression_passed and outcome.status in {"passed", "written_back"}:
            self.regression_suite.add_from_outcome(outcome)
        return regression_passed

    def _run_command(self, command: str, workspace: Path, config: ProjectConfig, task_id: str, round_number: int, name: str):
        command = command.replace(str(Path(config.project_root).resolve()), str(workspace))
        command = command.replace("{simulation_seconds}", str(config.simulation_seconds))
        log_path = self.data_root / "logs" / task_id / f"round_{round_number}_{name}.log"
        runner = CommandRunner(self.stop_event)
        return runner.run(command, workspace, config.timeout_seconds, log_path)

    def commit_pending(self, outcome: TaskOutcome) -> TaskOutcome:
        """Write an automatically accepted isolated workspace back after UI approval."""
        if outcome.status != "awaiting_confirmation":
            return outcome
        project = Path(outcome.project_root).resolve()
        try:
            changes.check_stamp(project,outcome.metrics.get('original_stamp'))
            changes.check_stamp(outcome.workspace,outcome.metrics.get('workspace_stamp'))
            for rel,expected in outcome.metrics.get('validated_files',{}).items():
                if changes.sha((Path(outcome.workspace)/rel).read_bytes())!=expected:
                    raise ValueError('候选文件在验收后发生变化，请重新验收')
            self.workspace_manager.create_snapshot(project, f"{outcome.task_id}_before_writeback")
            outcome.changed_files = self.workspace_manager.write_back(
                outcome.workspace,
                project,
                paths=outcome.changed_files,
                base_snapshot=outcome.snapshot_path,
            )
            outcome.status = "written_back"
            outcome.error = ""
        except Exception as exc:
            outcome.status = "failed"
            outcome.error = f"写回失败，原项目已回滚保护：{exc}"
        outcome.write_json(outcome.record_path)
        reusable_result=False
        if outcome.status=="written_back":
            reusable_result = self._finalize_verified_outcome(outcome)
            outcome.write_json(outcome.record_path)
        self.store.save_task(outcome, reusable=reusable_result)
        return outcome

    @staticmethod
    def _diagnostics(build: Any, test: Any, simulation: Any, metrics: dict[str, Any]) -> str:
        parts = [f"metrics={json.dumps(metrics, ensure_ascii=False)}", "build=" + build.output[-6000:]]
        if test:
            parts.append("test=" + test.output[-4000:])
        if simulation:
            parts.append("simulation=" + simulation.output[-6000:])
        return "\n".join(parts)


    @staticmethod
    def _apply_operations(workspace: Path, operations: list[dict[str, Any]]) -> list[str]:
        changed: list[str] = []
        root = workspace.resolve()
        for operation in operations:
            relative = str(operation.get("path", "")).replace("\\", "/")
            parts = Path(relative).parts
            if not parts or ":" in relative or Path(relative).anchor or Path(relative).is_absolute() or any(part in {"", ".", ".."} for part in parts):
                raise ValueError(f"模型返回了不安全路径：{relative}")
            if any(part.lower() in {".git", ".vs", ".idea"} for part in parts):
                raise ValueError(f"模型不能修改工程元数据目录：{relative}")
            target = (root / relative).resolve()
            if root not in target.parents and target != root:
                raise ValueError(f"模型返回了越界路径：{relative}")
            kind = operation.get("op", "replace")
            if kind not in {"replace", "create", "delete"}:
                raise ValueError(f"模型返回了不支持的操作：{kind}")
            if kind == "delete":
                if target.exists() and target.is_file():
                    target.unlink()
                    changed.append(relative)
                continue
            content = operation.get("content")
            if not isinstance(content, str):
                raise ValueError(f"文件操作缺少完整 content：{relative}")
            target.parent.mkdir(parents=True, exist_ok=True)
            # Existing VS/C++ files in the first project use UTF-8 with BOM.
            # Preserve that marker when the model replaces a file; otherwise
            # MSVC may parse non-ASCII comments in the wrong code page.
            existing_bytes = target.read_bytes() if target.exists() else b""
            if content.startswith("\ufeff"):
                content = content[1:]
            encoding = "utf-8-sig" if existing_bytes.startswith(b"\xef\xbb\xbf") else "utf-8"
            crlf_count = existing_bytes.count(b"\r\n")
            lf_count = existing_bytes.count(b"\n") - crlf_count
            newline = "\r\n" if crlf_count and crlf_count >= lf_count else "\n"
            content = content.replace("\r\n", "\n").replace("\r", "\n")
            if newline == "\r\n":
                content = content.replace("\n", "\r\n")
            target.write_text(content, encoding=encoding, newline="\n")
            changed.append(relative)
        return changed
