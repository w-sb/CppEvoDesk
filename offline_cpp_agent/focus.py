"""Short, source-first context and evidence-based compiler feedback."""
from pathlib import Path
import re
from .project import list_source_files, _terms
from .model_client import ModelUnavailable
from . import corecode

EXT = (".cpp", ".cxx", ".cc", ".h", ".hpp", ".hxx", ".inl", ".c")
LIMIT = 7500
HEADER = re.compile(r"(?m)^### ([^\r\n]+)$")


def focus_context(workspace, requirement, diagnostics="", experiences=()):
    root = Path(workspace).resolve()
    text = requirement.replace("\\", "/").casefold()
    terms = _terms(requirement)
    prior = {Path(filename).as_posix().casefold() for entry in experiences
             for filename in entry.get("content",{}).get("changed_files",[]) if isinstance(filename,str)}
    ranked = []
    for relative in list_source_files(root, EXT):
        path = root / relative
        rel = Path(relative).as_posix()
        if not path.resolve().is_relative_to(root):
            continue
        def mentioned(name):
            return re.search(r"(?<![a-z0-9_.-])" + re.escape(name.casefold()) + r"(?![a-z0-9_.-])", text)
        exact = 2 if mentioned(rel) else int(bool(mentioned(path.name)))
        if any(part.casefold() in {"build","out","debug","release","x64","obj"} for part in Path(rel).parts):
            continue
        try:
            if path.stat().st_size > LIMIT * 4:
                raise ValueError("large")
            source = path.read_text(encoding="utf-8")
            if not source.strip() or len(source)>6000 or HEADER.search(source):
                raise ValueError("incomplete")
        except (ValueError, OSError):
            if exact:
                raise ModelUnavailable(f"指定文件无法完整读取或超出本地模式限制：{rel}")
            continue
        from .changes import mask,PROTECTED
        pattern=r"\b([a-zA-Z_]\w*)\s*\([^;{}]*\)\s*(?:const\s*)?(?:noexcept\s*)?\{"
        def definitions(s):return len({f.lower() for f in re.findall(pattern,s)} & terms)
        stripped=mask(source)
        log=diagnostics.replace('\\','/').casefold()
        signals=dict(definitions=definitions(source),stem=len(_terms(path.stem)&terms),
            overlap=len(_terms(source)&terms),diagnostic=int(path.name.casefold() in log),
            prior=int(rel.casefold() in prior),source=int(path.suffix.lower() in {".cc",".cpp",".cxx",".c"}),
            live_def=definitions(stripped),test_file=int(bool(PROTECTED.search(rel))),
            owner=int(any(a.lower() in terms and b.lower() in terms for a,b in
                       re.findall(r'\b(\w+)::(\w+)\s*\(',stripped))),
            qualified_error=int(bool(re.search(r'(?<![\w.-])'+re.escape(rel.casefold())+r'(?:\(|:\d)',log))))
        ranked.append((exact,corecode.score('file',label=rel,**signals),rel,source,signals))
    ranked.sort(key=lambda x:(-x[0],-x[1],x[2]))
    if not ranked:
        raise ModelUnavailable("没有找到完整可读的 C/C++ 文件")
    explicit = [r for r in ranked if r[0]]
    primary=explicit
    if not explicit:
        first=ranked[0]
        includes={Path(h).name.casefold() for h in re.findall(r'(?m)^\s*#\s*include\s*["<]([^>"]+)[">]',first[3])}
        def secondary(row):
            path=Path(row[2])
            f=row[4]
            bonus=corecode.score('context',label=row[2],included=int(path.name.casefold() in includes),
                header=1-f['source'],shares_symbol=int(f['overlap']>0),
                same_stem=int(path.stem==Path(first[2]).stem),diagnostic=f['diagnostic'],
                source=f['source'],test_file=f['test_file'])
            return -(row[1]+bonus)
        primary=[first]+sorted(ranked[1:],key=secondary)[:2]
    if len(explicit)>3:
        raise ModelUnavailable("请将本地任务拆为最多三个指定文件")
    parts = []
    used = 0
    for _,_,rel,source,_ in primary:
        block = f"### {rel}\n{source}\n\n"
        if used + len(block)>LIMIT:
            if explicit:
                raise ModelUnavailable("指定文件合计超过本地上下文，未截断或替换")
            continue
        parts.append(block)
        used += len(block)
    return "".join(parts)


def order_failures(lines,context):
    names={Path(x).name.casefold() for x in HEADER.findall(context)}
    def priority(line):
        return corecode.score('feedback',label=line,
            specific=int(bool(re.search(r'expected .+ actual |\.c(?:pp|xx|c)(?:\(\d+|:\d+)',line,re.I))),
            primary=int(bool(re.search(r'^(?:Failed \w+\(|.*fatal error)',line,re.I))),
            linker=int('undefined reference' in line.lower() or 'LNK' in line),
            summary=int(bool(re.search('summary|汇总|build failed|errors generated',line,re.I))),
            relevant=int(any(n in line.casefold() for n in names)),
            error_code=int(bool(re.search(r'\b[A-Z]+\d{4}\b',line))))
    return sorted(dict.fromkeys(lines),key=priority)

def repair_feedback(diagnostics, context):
    if not diagnostics:
        return ""
    failures = []
    for line in diagnostics.splitlines():
        if re.search(r"\berror\b|failed\b|错误|失败|undefined reference",line,re.I):
            failures.append(line.strip()[:260])
    # Prefer actual failed checks. 'Checking ... expected ...' includes passing tests too.
    evidence = "\n".join(order_failures(failures,context))[-950:] or diagnostics[-550:]
    advice = ["Correct the failed cases, preserving the existing signature. Do not repeat the previous expression."]
    if "C3861" in evidence:
        advice.append("Use inline comparisons and arithmetic only. No function calls or headers.")
    if re.search(r"\b(?:214748364[78]|[1-9]\d{9})\b",evidence):
        advice.append("Promote operands to long long BEFORE arithmetic. Casting the result is too late.")
    if "%" in context and re.search(r"-\d",evidence):
        advice.append("C++ remainders may be negative. For a boolean result, compare the remainder with zero instead of returning it directly. For a residue, normalize its sign.")
    if re.search(r"(?:[(,]\s*0\s*[,)]|[<>]=\s*0)",evidence):
        advice.append("Handle zero separately with an explicit branch. Check strict versus inclusive comparisons.")
    return "\nObserved failures:\n"+evidence+"\n"+"\n".join(advice)
