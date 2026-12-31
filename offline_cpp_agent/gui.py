"""Small Chinese Tk desktop shell for the offline C++ agent."""
from __future__ import annotations

import json
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from .acceptance import AcceptanceEngine
from .config import ensure_data_dirs, load_project_config
from .models import AcceptanceCriterion, ProjectConfig, TaskOutcome
from .project import scan_project
from .task_engine import AgentTaskEngine


class AgentApp:
    def __init__(self, data_root: str | Path | None = None):
        self.data_root = ensure_data_dirs(data_root)
        self.engine = AgentTaskEngine(self.data_root)
        self.acceptance_engine = AcceptanceEngine()
        self.root = tk.Tk()
        self.root.tk.call('tk', 'scaling', min(1.48, float(self.root.tk.call('tk', 'scaling'))))
        skin = ttk.Style(self.root)
        skin.theme_use("clam")
        skin.configure(".", font=("Microsoft YaHei UI", 10), background="#f3f7fa", foreground="#152f41")
        skin.configure("TButton", padding=(7, 4), background="#e2eef2", bordercolor="#bad1db")
        skin.map("TButton", background=[("active", "#bbe3e3")])
        skin.configure("Primary.TButton", background="#006f69", foreground="white")
        skin.map("Primary.TButton", background=[("active", "#005451")])
        self.root.option_add("*Text.font", ("Microsoft YaHei UI", 10))
        self.root.option_add("*Listbox.font", ("Microsoft YaHei UI", 10))
        self.root.title("CppEvoDesk   /   C++ 工程助手     ·     本地 CPU")
        self.seconds_var = tk.StringVar(value="60")
        self.root.geometry(f"{min(1160,self.root.winfo_screenwidth()-30)}x{min(850,self.root.winfo_screenheight()-88)}")
        self.project_var = tk.StringVar()
        self.build_var = tk.StringVar()
        self.run_var = tk.StringVar()
        self.test_var = tk.StringVar()
        self.human_var = tk.BooleanVar(value=True)
        self.reuse_var = tk.BooleanVar(value=False)
        self.status_var = tk.StringVar(value="就绪")
        self.pending: list[TaskOutcome] = []
        self.task_queue: queue.Queue[tuple[str, str, ProjectConfig, list[AcceptanceCriterion] | None,bool]] = queue.Queue()
        self.queue_lock = threading.Lock()
        self.worker_active = False
        self.regression_active = False
        self._build_ui()
        self._refresh_history()

    def _build_ui(self) -> None:
        main = ttk.Frame(self.root, padding=12)
        main.pack(fill=tk.BOTH, expand=True)
        tk.Label(main, text="  CppEvoDesk    /    本地 C++ 工程助手", anchor="w", bg="#102f42", fg="#f4ffff",
                 font=("Microsoft YaHei UI",11,"bold"),pady=5).pack(fill=tk.X,pady=(0,4))
        project_row = ttk.Frame(main)
        project_row.pack(fill=tk.X, pady=4)
        ttk.Label(project_row, text="项目目录").pack(side=tk.LEFT)
        ttk.Entry(project_row, textvariable=self.project_var).pack(side=tk.LEFT, fill=tk.X, expand=True, padx=8)
        ttk.Button(project_row, text="选择", command=self.choose_project).pack(side=tk.LEFT)
        command_frame = ttk.LabelFrame(main, text="命令和运行环境（自动识别后可修改）", padding=8)
        command_frame.pack(fill=tk.X, pady=8)
        for label, variable in (("构建", self.build_var), ("运行（可选）", self.run_var), ("测试", self.test_var)):
            row = ttk.Frame(command_frame)
            row.pack(fill=tk.X, pady=2)
            ttk.Label(row, text=label, width=12).pack(side=tk.LEFT)
            ttk.Entry(row, textvariable=variable).pack(side=tk.LEFT, fill=tk.X, expand=True)
        row = ttk.Frame(command_frame)
        row.pack(fill=tk.X, pady=2)
        ttk.Label(row, text="时长参数（秒）", width=12).pack(side=tk.LEFT)
        ttk.Entry(row, textvariable=self.seconds_var, width=12).pack(side=tk.LEFT)
        row=ttk.Frame(command_frame)
        row.pack(fill=tk.X,pady=4)
        ttk.Checkbutton(row, text="写回前人工确认", variable=self.human_var).pack(side=tk.LEFT)
        ttk.Checkbutton(row, text="记录经验并复用修复规则", variable=self.reuse_var).pack(side=tk.LEFT,padx=12)
        ttk.Button(row,text="预览函数修改计划",command=self.preview).pack(side=tk.RIGHT)
        ttk.Button(row,text="代码自演进",command=self.open_code_lab).pack(side=tk.RIGHT,padx=6)
        ttk.Label(main, text="中文需求").pack(anchor=tk.W)
        self.requirement = tk.Text(main, height=3, wrap=tk.WORD, padx=6, pady=3)
        self.requirement.pack(fill=tk.BOTH, expand=False, pady=4)
        criteria_row = ttk.Frame(main)
        criteria_row.pack(fill=tk.X, pady=2)
        ttk.Label(criteria_row, text="验收条件（JSON，可查看/修改/补充）").pack(side=tk.LEFT)
        ttk.Button(criteria_row, text="生成验收条件", command=self.generate_criteria).pack(side=tk.RIGHT)
        self.criteria_text = tk.Text(main, height=4, wrap=tk.WORD, padx=6, pady=3)
        self.criteria_text.pack(fill=tk.BOTH, expand=False, pady=4)
        actions = ttk.Frame(main)
        actions.pack(fill=tk.X, pady=6)
        ttk.Button(actions, text="扫描项目", command=self.scan).pack(side=tk.LEFT, padx=3)
        ttk.Button(actions, text="开始任务 / 排队", style="Primary.TButton", command=self.start_task).pack(side=tk.LEFT, padx=3)
        ttk.Button(actions, text="停止当前任务", command=self.stop_task).pack(side=tk.LEFT, padx=3)
        ttk.Button(actions, text="写回一个待确认结果", command=self.commit_pending).pack(side=tk.LEFT, padx=3)
        ttk.Button(actions, text="运行固定回归", command=self.run_regression).pack(side=tk.LEFT, padx=3)
        ttk.Button(actions, text="自演进版本", command=self.show_evolution).pack(side=tk.LEFT, padx=3)
        ttk.Label(actions, textvariable=self.status_var).pack(side=tk.RIGHT)
        history_frame = ttk.LabelFrame(main, text="历史任务（双击查看记录）", padding=6)
        history_frame.pack(fill=tk.BOTH, expand=True, pady=8)
        self.history = tk.Listbox(history_frame, height=8)
        self.history.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.history.bind("<Double-Button-1>", self.open_history)
        scrollbar = ttk.Scrollbar(history_frame, orient=tk.VERTICAL, command=self.history.yview)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.history.configure(yscrollcommand=scrollbar.set)

    def open_code_lab(self):
        from .corepanel import CodePanel
        window=getattr(self,'code_window',None)
        if window and window.winfo_exists():
            window.lift()
            return
        self.code_window=tk.Toplevel(self.root)
        self.code_window.panel=CodePanel(self.code_window,self.data_root)


    def preview(self):
        from .changes import locate
        try:
            directory=self.project_var.get().strip()
            if not directory:raise ValueError('请先选择项目')
            plan=locate(directory,self.requirement.get('1.0',tk.END))
            if not plan:raise ValueError('请填写函数路径、名称和具体需求。')
        except Exception as exc:
            messagebox.showinfo('函数计划',str(exc))
            return
        messagebox.showinfo('已定位的函数', '\n\n'.join(
            f"{x['path']}  第 {x['line']} 行  {x['signature']}\n{x['goal']}\n相关文件  "+'、'.join((x['headers']+x['references'])[:5])+
            ('\n依赖  '+'、'.join(x['dependencies']) if x.get('dependencies') else '')+
            ('\n已匹配编译数据库' if x.get('compile_database') else '') for x in plan))

    def choose_project(self) -> None:
        selected = filedialog.askdirectory(title="选择 C++ 项目目录")
        if selected:
            self.project_var.set(selected)
            self.scan()


    def scan(self) -> None:
        if not self.project_var.get():
            return
        try:
            config = scan_project(self.project_var.get())
            saved = load_project_config(self.project_var.get(), self.data_root)
            if saved:
                config.build_command = saved.build_command or config.build_command
                config.run_command = saved.run_command or config.run_command
                config.test_command = saved.test_command
                config.simulation_seconds = saved.simulation_seconds
                config.human_confirmation = saved.human_confirmation
                config.max_repair_rounds = saved.max_repair_rounds
                config.timeout_seconds = saved.timeout_seconds
        except Exception as exc:
            messagebox.showerror("扫描失败", str(exc))
            return
        self.build_var.set(config.build_command)
        self.run_var.set(config.run_command)
        self.test_var.set(config.test_command)
        self.seconds_var.set(str(config.simulation_seconds))
        self.human_var.set(config.human_confirmation)
        self.status_var.set(f"已识别：{config.build_system}")

    def generate_criteria(self) -> None:
        requirement = self.requirement.get("1.0", tk.END).strip()
        if not requirement:
            messagebox.showwarning("缺少需求", "请先输入中文需求。")
            return
        criteria = self.acceptance_engine.generate(requirement,
            tests_only=bool((self.test_var.get().strip() or any(line.strip().startswith('样例 ') for line in requirement.splitlines())) and not self.run_var.get().strip()))
        self.criteria_text.delete("1.0", tk.END)
        self.criteria_text.insert("1.0", json.dumps([item.to_dict() for item in criteria], ensure_ascii=False, indent=2))

    def _read_criteria(self) -> list[AcceptanceCriterion] | None:
        raw = self.criteria_text.get("1.0", tk.END).strip()
        if not raw:
            return None
        try:
            data = json.loads(raw)
            if not isinstance(data, list):
                raise ValueError("验收条件必须是 JSON 数组")
            return [AcceptanceCriterion(**item) for item in data]
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            messagebox.showerror("验收条件格式错误", str(exc))
            return None

    def start_task(self) -> None:
        if self.regression_active:
            self.status_var.set("固定回归运行中，请结束后再提交任务")
            return
        project = self.project_var.get().strip()
        requirement = self.requirement.get("1.0", tk.END).strip()
        if not project or not requirement:
            messagebox.showwarning("缺少输入", "请选择项目并输入中文需求。")
            return
        try:
            seconds = float(self.seconds_var.get() or "60")
            if seconds <= 0:
                raise ValueError
        except ValueError:
            messagebox.showwarning("参数错误", "时长参数必须是大于 0 的数字。")
            return
        criteria = self._read_criteria()
        if self.criteria_text.get("1.0", tk.END).strip() and criteria is None:
            return
        try:
            config = scan_project(project)
        except Exception as exc:
            messagebox.showerror("项目配置失败", str(exc))
            return
        config.build_command = self.build_var.get().strip()
        config.run_command = self.run_var.get().strip()
        config.test_command = self.test_var.get().strip()
        config.simulation_seconds = seconds
        config.human_confirmation = self.human_var.get()
        self.task_queue.put((project, requirement, config, criteria,self.reuse_var.get()))
        with self.queue_lock:
            should_start = not self.worker_active
            if should_start:
                self.worker_active = True
        if should_start:
            threading.Thread(target=self._run_queue, daemon=True).start()
        self.status_var.set(f"任务已加入串行队列，待执行 {self.task_queue.qsize()} 项")

    def _run_queue(self) -> None:
        while True:
            with self.queue_lock:
                try:
                    project, requirement, config, criteria, reusable = self.task_queue.get_nowait()
                except queue.Empty:
                    self.worker_active = False
                    self.root.after(0, self._queue_idle)
                    return
            self.root.after(0, lambda: self.status_var.set("任务执行中"))
            outcome = self.engine.run_task(
                project,
                requirement,
                config,
                acceptance=criteria,
                reusable=reusable,
                write_back=True,
                human_confirmation=config.human_confirmation,
            )
            self.root.after(0, lambda result=outcome: self._task_finished(result))
            self.task_queue.task_done()

    def _queue_idle(self) -> None:
        if not self.worker_active and self.task_queue.empty():
            self.status_var.set("就绪")

    def _task_finished(self, outcome: TaskOutcome) -> None:
        if outcome.status == "awaiting_confirmation":
            self.pending.append(outcome)
        self.status_var.set(f"{outcome.status}（待确认写回 {len(self.pending)} 项）" if self.pending else outcome.status)
        self._refresh_history()
        if outcome.status == "model_unavailable":
            messagebox.showwarning("模型不可用", outcome.error)

    def stop_task(self) -> None:
        self.engine.stop()
        self.status_var.set("正在停止当前任务")

    def commit_pending(self) -> None:
        if not self.pending:
            messagebox.showinfo("没有待确认任务", "当前没有等待写回的验收通过结果。")
            return
        if self.worker_active or self.regression_active:
            self.status_var.set("请在当前任务完成后确认写回")
            return
        outcome = self.pending.pop(0)
        outcome = self.engine.commit_pending(outcome)
        self.status_var.set(f"{outcome.status}（剩余待确认写回 {len(self.pending)} 项）")
        self._refresh_history()

    def run_regression(self) -> None:
        if self.regression_active:
            self.status_var.set("固定回归已经在运行")
            return
        with self.queue_lock:
            if self.worker_active or not self.task_queue.empty():
                self.status_var.set("当前有任务正在运行或排队，固定回归将在任务结束后手动启动")
                return
            self.worker_active = True
            self.regression_active = True
        self.status_var.set("固定回归运行中，详细结果写入任务记录")
        threading.Thread(target=self._run_regression, daemon=True).start()

    def _run_regression(self) -> None:
        try:
            report = self.engine.regression_suite.run(self.engine)
            self.root.after(0, lambda result=report: self._regression_finished(result, ""))
        except Exception as exc:
            self.root.after(0, lambda error=str(exc): self._regression_finished(None, error))

    def _regression_finished(self, report: dict | None, error: str) -> None:
        with self.queue_lock:
            self.worker_active = False
            self.regression_active = False
        if error:
            self.status_var.set(f"固定回归异常：{error}")
        elif report is not None:
            state = "通过" if report.get("passed") else "失败"
            if not report.get("case_count"):
                self.status_var.set("没有已启用的固定回归用例")
                return
            self.status_var.set(
                f"固定回归{state}：{report.get('case_count', 0)} 个用例；结果已写入任务记录"
            )
        self._refresh_history()

    def show_evolution(self) -> None:
        active = self.engine.version_manager.active_version()
        versions = []
        for path in sorted(self.data_root.joinpath("versions").glob("*/manifest.json"), reverse=True)[:30]:
            try:
                versions.append(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError):
                continue
        viewer = tk.Toplevel(self.root)
        viewer.title("本地自演进版本")
        viewer.geometry("900x650")
        text = tk.Text(viewer, wrap=tk.WORD)
        text.pack(fill=tk.BOTH, expand=True)
        text.insert("1.0", json.dumps({
            "active_version": active,
            "recent_candidates": versions,
            "policy": {
                "requirement_completion_delta": self.engine.version_manager.policy.requirement_completion_delta,
                "no_regression_keys": self.engine.version_manager.policy.no_regression_keys,
            },
        }, ensure_ascii=False, indent=2))
        text.configure(state=tk.DISABLED)

    def _refresh_history(self) -> None:
        self.history.delete(0, tk.END)
        self.history_paths=[]
        for path in sorted((self.data_root / "tasks").glob("*.json"),key=lambda p:p.stat().st_mtime_ns, reverse=True)[:50]:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                self.history.insert(tk.END, f"{data.get('created_at', '')} | {data.get('status', '')} | {data.get('requirement', '')[:70]}")
                self.history_paths.append(path)
            except (OSError, json.JSONDecodeError):
                continue

    def open_history(self, _event=None) -> None:
        selection = self.history.curselection()
        if not selection:
            return
        paths = self.history_paths
        if selection[0] >= len(paths):
            return
        path = paths[selection[0]]
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            messagebox.showerror("读取失败", str(exc))
            return
        viewer = tk.Toplevel(self.root)
        viewer.title("任务记录")
        tools=ttk.Frame(viewer)
        tools.pack(fill=tk.X)
        def include(value):
            self.engine.store.set_excluded(data['task_id'],not value)
            messagebox.showinfo('经验检索','已允许检索该任务已有经验' if value else '本任务经验已从检索中排除')
        ttk.Button(tools,text='排除此经验',command=lambda:include(False)).pack(side=tk.LEFT)
        ttk.Button(tools,text='恢复检索',command=lambda:include(True)).pack(side=tk.LEFT)
        def check_memory():
            try:status=self.engine.store.memory_status(data['task_id'],data['project_root'])
            except Exception as exc:status=str(exc)
            messagebox.showinfo('经验版本',status,parent=viewer)
        ttk.Button(tools,text='核对经验版本',command=check_memory).pack(side=tk.LEFT)
        def show_rules():
            labels={'modulo_equivalence':'同余比较','positive_divisor_ceil':'正除数向上取整'}
            rules=self.engine.store.active_rules()
            msg='、'.join(labels[x] for x in rules) or '暂无已启用的数值修复规则'
            messagebox.showinfo('跨项目数值规则',msg+'\n只在当前样例能验证时尝试。排除来源任务即可撤销它的贡献。',parent=viewer)
        ttk.Button(tools,text='查看数值规则',command=show_rules).pack(side=tk.LEFT)
        viewer.geometry("900x650")
        text = tk.Text(viewer, wrap=tk.WORD)
        text.pack(fill=tk.BOTH, expand=True)
        text.insert("1.0", json.dumps(data, ensure_ascii=False, indent=2))
        text.configure(state=tk.DISABLED)

    def run(self) -> None:
        self.root.mainloop()


def main() -> None:
    AgentApp().run()
