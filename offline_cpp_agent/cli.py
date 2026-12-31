"""Command-line entry points for smoke tests, regression, and offline deployment."""
from __future__ import annotations

import argparse
import json

from .acceptance import AcceptanceEngine
from .config import default_data_root, save_project_config
from .experience import ExperienceStore
from .project import list_source_files, scan_project
from .regression import RegressionSuite
from .startup import StartupGuard


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="CppEvoDesk")
    sub = parser.add_subparsers(dest="command", required=True)

    scan = sub.add_parser("scan", help="扫描 C++ 项目")
    scan.add_argument("project")
    scan.add_argument("--data-root", default=None)

    criteria = sub.add_parser("criteria", help="根据中文需求生成验收条件")
    criteria.add_argument("requirement")

    history = sub.add_parser("history", help="查看任务历史")
    history.add_argument("--data-root", default=None)

    regression = sub.add_parser("regression", help="管理固定回归集")
    regression_sub = regression.add_subparsers(dest="regression_command", required=True)
    regression_list = regression_sub.add_parser("list", help="列出固定回归用例")
    regression_list.add_argument("--data-root", default=None)
    regression_run = regression_sub.add_parser("run", help="运行固定回归集")
    regression_run.add_argument("--data-root", default=None)
    regression_run.add_argument("--limit", type=int, default=None)
    regression_disable = regression_sub.add_parser("disable", help="停用固定回归用例")
    regression_disable.add_argument("case_id")
    regression_disable.add_argument("--data-root", default=None)

    startup = sub.add_parser("startup-check", help="执行活动版本启动检查和自动回滚")
    startup.add_argument("--data-root", default=None)

    version = sub.add_parser("version", help="查看版本状态")
    version.add_argument("--data-root", default=None)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "scan":
        config = scan_project(args.project)
        save_project_config(config, args.data_root)
        print(json.dumps({**config.to_dict(), "source_file_count": len(list_source_files(args.project))}, ensure_ascii=False, indent=2))
        return 0
    if args.command == "criteria":
        engine = AcceptanceEngine()
        print(json.dumps([criterion.to_dict() for criterion in engine.generate(args.requirement)], ensure_ascii=False, indent=2))
        return 0
    if args.command == "history":
        print(json.dumps(ExperienceStore(args.data_root).list_tasks(), ensure_ascii=False, indent=2))
        return 0
    if args.command == "regression":
        suite = RegressionSuite(args.data_root)
        if args.regression_command == "list":
            print(json.dumps([case.to_dict() for case in suite.list_cases(enabled_only=False)], ensure_ascii=False, indent=2))
            return 0
        if args.regression_command == "disable":
            print(json.dumps({"disabled": suite.disable_case(args.case_id), "case_id": args.case_id}, ensure_ascii=False, indent=2))
            return 0
        if args.regression_command == "run":
            from .task_engine import AgentTaskEngine
            engine = AgentTaskEngine(args.data_root)
            report = suite.run(engine, limit=args.limit)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0 if report["passed"] else 2
    if args.command == "startup-check":
        decision = StartupGuard(args.data_root or default_data_root()).check()
        print(json.dumps(decision.to_dict(), ensure_ascii=False, indent=2))
        return 0 if decision.status in {"ready", "no_active_version", "rolled_back"} else 2
    if args.command == "version":
        from .evolution import VersionManager
        manager = VersionManager(args.data_root)
        print(json.dumps({
            "active": manager.active_version(),
            "rollback_candidates": manager.rollback_candidates(
                (manager.active_version() or {}).get("version_id")
            ),
        }, ensure_ascii=False, indent=2))
        return 0
    return 1
