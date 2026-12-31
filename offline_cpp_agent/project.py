"""Project discovery and build-system adapters for Windows C++ projects."""
from __future__ import annotations

from pathlib import Path
import re
import os
import shutil
import subprocess
from typing import Iterable

from .models import ProjectConfig


IGNORE_DIRS = {".git", ".vs", ".idea", "__pycache__", "node_modules", ".pytest_cache", ".mypy_cache"}
VENDOR_DIRS = {"eigen337", "third_party", "third-party", "vendor", "vendors", "external"}


def _relative(path: Path, root: Path) -> str:
    return str(path.resolve().relative_to(root.resolve()))


def _first_file(root: Path, pattern: str) -> Path | None:
    for path in root.rglob(pattern):
        relative = path.relative_to(root)
        if not any(part.lower() in IGNORE_DIRS for part in relative.parts):
            return path
    return None


def detect_build_system(root: str | Path) -> tuple[str, Path | None]:
    project_root = Path(root).resolve()
    solution = _first_file(project_root, "*.sln")
    if solution:
        return "visual_studio", solution
    vcxproj = _first_file(project_root, "*.vcxproj")
    if vcxproj:
        return "visual_studio", vcxproj
    cmake = project_root / "CMakeLists.txt"
    if cmake.exists():
        return "cmake", cmake
    makefile = next((project_root / name for name in ("Makefile", "makefile") if (project_root / name).exists()), None)
    if makefile:
        return "make", makefile
    return "unknown", None


def find_msbuild() -> str:
    """Find the MSBuild executable, preferring an installed VS2022 instance."""
    on_path = shutil.which("MSBuild.exe") or shutil.which("msbuild")
    if on_path:
        return str(Path(on_path).resolve())

    program_files_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    vswhere = Path(program_files_x86) / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
    if vswhere.exists():
        try:
            result = subprocess.run(
                [str(vswhere), "-latest", "-products", "*", "-requires", "Microsoft.Component.MSBuild", "-property", "installationPath"],
                check=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
            installation = Path(result.stdout.strip())
            candidates = (
                installation / "MSBuild" / "Current" / "Bin" / "MSBuild.exe",
                installation / "MSBuild" / "17.0" / "Bin" / "MSBuild.exe",
            )
            for candidate in candidates:
                if candidate.is_file():
                    return str(candidate.resolve())
        except (OSError, subprocess.SubprocessError):
            pass

    for base in (Path(os.environ.get("ProgramFiles", r"C:\Program Files")), Path(program_files_x86)):
        matches = sorted(base.glob("Microsoft Visual Studio/2022/*/MSBuild/Current/Bin/MSBuild.exe"))
        if matches:
            return str(matches[-1].resolve())
    return "msbuild"


def find_vsdevcmd() -> str:
    msbuild = Path(find_msbuild())
    if not msbuild.is_file():
        return ""
    for installation in msbuild.parents:
        candidate = installation / "Common7" / "Tools" / "VsDevCmd.bat"
        if candidate.is_file():
            return str(candidate.resolve())
    return ""


def infer_run_command(root: Path, build_system: str) -> str:
    candidates: list[Path] = []
    if build_system == "visual_studio":
        for folder in ("x64/Debug", "Debug", "x64/Release", "Release"):
            directory = root / folder
            if directory.exists():
                candidates.extend(sorted(directory.glob("*.exe")))
        for directory in root.rglob("x64"):
            candidates.extend(sorted(directory.glob("Debug/*.exe")))
    elif build_system == "cmake":
        for directory in (root / "build", root / "out", root / "build/Debug"):
            if directory.exists():
                candidates.extend(sorted(directory.glob("*.exe")))
    if candidates:
        return f'"{candidates[0]}"'
    if build_system == "visual_studio":
        project_file = _first_file(root, "*.vcxproj")
        if project_file:
            try:
                project_text = project_file.read_text(encoding="utf-8-sig", errors="replace")
            except OSError:
                project_text = ""
            target_match = re.search(r"<TargetName>([^<]+)</TargetName>", project_text)
            target_name = target_match.group(1).strip() if target_match else project_file.stem
            return f'"{root / "x64" / "Debug" / (target_name + ".exe")}"'
    if build_system == "cmake":
        cmake = root / "CMakeLists.txt"
        if cmake.is_file():
            try:
                cmake_text = cmake.read_text(encoding="utf-8", errors="replace")
            except OSError:
                cmake_text = ""
            target_match = re.search(r"add_executable\s*\(\s*([A-Za-z_][A-Za-z0-9_-]*)", cmake_text, flags=re.IGNORECASE)
            if target_match:
                return f'"{root / "build" / "Debug" / (target_match.group(1) + ".exe")}"'
    return ""


def scan_project(root: str | Path) -> ProjectConfig:
    project_root = Path(root).resolve()
    if not project_root.is_dir():
        raise ValueError(f"项目目录不存在：{project_root}")
    build_system, entry = detect_build_system(project_root)
    solution = entry if entry and entry.suffix.lower() == ".sln" else _first_file(project_root, "*.sln")
    project_file = entry if entry and entry.suffix.lower() == ".vcxproj" else _first_file(project_root, "*.vcxproj")
    if build_system == "visual_studio":
        build_target = solution or project_file
        msbuild = find_msbuild()
        devcmd = find_vsdevcmd()
        environment = f'call "{devcmd}" -arch=x64 && ' if devcmd else ""
        build_command = (
            f'{environment}"{msbuild}" "{build_target}" /m /t:Rebuild '
            "/p:Configuration=Debug /p:Platform=x64 /p:LinkIncremental=false /v:minimal"
            if build_target else ""
        )
    elif build_system == "cmake":
        build_command = "cmake -S . -B build -DCMAKE_BUILD_TYPE=Debug && cmake --build build --config Debug"
    elif build_system == "make":
        build_command = "make -j"
    else:
        build_command = ""
    return ProjectConfig(
        project_root=str(project_root),
        build_system=build_system,
        solution=str(solution or ""),
        project_file=str(project_file or ""),
        build_command=build_command,
        run_command=infer_run_command(project_root, build_system),
    )


def list_source_files(root: str | Path, extensions: Iterable[str] = (".cpp", ".h", ".hpp", ".cc", ".cxx")) -> list[str]:
    project_root = Path(root).resolve()
    allowed = {ext.lower() for ext in extensions}
    result: list[str] = []
    for path in project_root.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in allowed:
            continue
        relative = path.relative_to(project_root)
        if any(part.lower() in IGNORE_DIRS or part.lower() in VENDOR_DIRS for part in relative.parts):
            continue
        result.append(_relative(path, project_root))
    return sorted(result)


def _terms(text: str) -> set[str]:
    aliases = {
        "订单":"order", "报价":"quote", "状态":"state", "日志":"log",
        "价格":"price", "账单":"invoice", "长度":"length", "费用":"cost",
    }
    expanded: set[str] = set()
    for match in re.findall(r"[A-Za-z_][A-Za-z_0-9]*", text):
        expanded.add(match.lower())
        split = re.sub(r"([a-z])([A-Z])", r"\1 \2", match)
        expanded.update(part.lower() for part in split.split() if len(part) > 1)
    for run in re.findall(r"[\u4e00-\u9fff]+", text):
        expanded.update(run[index:index + 2] for index in range(max(1, len(run) - 1)))
        for chinese, english in aliases.items():
            if chinese in run:
                expanded.update((chinese, english))
    return expanded


def rank_source_files(root: str | Path, query: str = "", limit: int = 16) -> list[str]:
    """Rank project sources with a small local lexical index, excluding vendored code."""
    project_root = Path(root).resolve()
    query_terms = _terms(query)
    ranked: list[tuple[float, str]] = []
    for relative in list_source_files(project_root):
        path = project_root / relative
        try:
            if path.stat().st_size > 1_000_000:
                continue
            source = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        path_terms = _terms(Path(relative).stem.replace("_", " ").replace("-", " "))
        source_terms = _terms(source[:160_000])
        score = 4.0 * len(path_terms & query_terms) + len(source_terms & query_terms)
        if path.suffix.lower() in {".cpp", ".cc", ".cxx"}:
            score += 0.2
        ranked.append((score, relative))
    ranked.sort(key=lambda item: (-item[0], item[1].lower()))
    if not query_terms:
        return [relative for _, relative in ranked[:limit]]
    positive = [relative for score, relative in ranked if score > 0]
    fallback = [relative for score, relative in ranked if score <= 0]
    return (positive + fallback)[:limit]


def read_project_context(root: str | Path, max_chars: int = 16000, query: str = "") -> str:
    project_root = Path(root).resolve()
    pieces: list[str] = []
    for name in ("README.md", "README.txt", "CMakeLists.txt"):
        path = project_root / name
        if path.exists():
            pieces.append(f"### {name}\n{path.read_text(encoding='utf-8', errors='replace')[:6000]}")
    source_files = list_source_files(project_root)
    pieces.append("### source_files\n" + "\n".join(source_files[:500]))
    for relative in rank_source_files(project_root, query, limit=16):
        path = project_root / relative
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        pieces.append(f"### {relative}\n{content[:2400]}")
        if sum(len(piece) for piece in pieces) >= max_chars:
            break
    return "\n\n".join(pieces)[:max_chars]
