"""Command execution with logs and cooperative cancellation."""
from __future__ import annotations

from pathlib import Path
import os
import queue
import re
import subprocess
import threading
import time
from typing import Callable

from .models import CommandResult


class CommandRunner:
    def __init__(self, stop_event: threading.Event | None = None, output_callback: Callable[[str], None] | None = None):
        self.stop_event = stop_event or threading.Event()
        self.output_callback = output_callback

    def run(self, command: str, cwd: str | Path, timeout_seconds: int, log_path: str | Path | None = None) -> CommandResult:
        started = time.monotonic()
        output_lines: list[str] = []
        workdir = str(Path(cwd).resolve())
        log_file = Path(log_path) if log_path else None
        if log_file:
            log_file.parent.mkdir(parents=True, exist_ok=True)
        if not command.strip():
            return CommandResult(command, workdir, None, "未配置命令，不能作为验收通过证据。", 0.0, log_path=str(log_file or ""))
        native_command = self._native_windows_command(command)
        executable = native_command[0] if native_command else command
        environment = native_command[1] if native_command else None
        try:
            process = subprocess.Popen(
                executable,
                cwd=workdir,
                shell=native_command is None,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                env=environment,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
            )
        except OSError as exc:
            result = CommandResult(command, workdir, None, str(exc), time.monotonic() - started, log_path=str(log_file or ""))
            self._write_log(log_file, result.output)
            return result

        lines: queue.Queue[str] = queue.Queue()

        def reader() -> None:
            assert process.stdout is not None
            for line in process.stdout:
                lines.put(line)
            process.stdout.close()

        reader_thread = threading.Thread(target=reader, daemon=True)
        reader_thread.start()
        timed_out = False
        stopped = False
        while process.poll() is None:
            try:
                line = lines.get(timeout=0.15)
                output_lines.append(line)
                if self.output_callback:
                    self.output_callback(line)
            except queue.Empty:
                pass
            elapsed = time.monotonic() - started
            if self.stop_event.is_set():
                stopped = True
                self._terminate(process)
                break
            if elapsed > timeout_seconds:
                timed_out = True
                self._terminate(process)
                break
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self._kill(process)
        reader_thread.join(timeout=1)
        while True:
            try:
                line = lines.get_nowait()
            except queue.Empty:
                break
            output_lines.append(line)
            if self.output_callback:
                self.output_callback(line)
        output = "".join(output_lines)
        if timed_out:
            output += f"\n[Agent] 命令超过 {timeout_seconds} 秒，已终止。\n"
        if stopped:
            output += "\n[Agent] 用户停止了命令。\n"
        result = CommandResult(
            command=command,
            cwd=workdir,
            return_code=process.returncode,
            output=output,
            duration_seconds=time.monotonic() - started,
            timed_out=timed_out,
            stopped=stopped,
            log_path=str(log_file or ""),
        )
        self._write_log(log_file, output)
        return result

    @staticmethod
    def _native_windows_command(command: str) -> tuple[list[str], dict[str, str]] | None:
        """Run the project's PATH-prefixed simulator command without cmd.exe."""
        if os.name != "nt":
            return None
        match = re.fullmatch(
            r'\s*set\s+"PATH=([^;"]+);%PATH%"\s*&&\s*"([^"]+\.exe)"(?:\s+(.*?))?\s*',
            command,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if not match:
            return None
        runtime_dir, executable, raw_arguments = match.groups()
        arguments = re.findall(r'"[^"]*"|\S+', raw_arguments or "")
        argv = [executable]
        argv.extend(
            argument[1:-1] if argument.startswith('"') and argument.endswith('"') else argument
            for argument in arguments
        )
        environment = os.environ.copy()
        environment["PATH"] = runtime_dir + ";" + environment.get("PATH", "")
        return argv, environment

    @staticmethod
    def _write_log(path: Path | None, text: str) -> None:
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", errors="replace")

    @staticmethod
    def _terminate(process: subprocess.Popen[str]) -> None:
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=8,
                    check=False,
                )
            else:
                process.terminate()
        except (OSError, subprocess.SubprocessError):
            try:
                process.terminate()
            except OSError:
                pass

    @staticmethod
    def _kill(process: subprocess.Popen[str]) -> None:
        try:
            if os.name == "nt":
                CommandRunner._terminate(process)
            else:
                process.kill()
        except OSError:
            pass
