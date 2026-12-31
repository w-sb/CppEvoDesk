"""Explicit, narrow changes across translation units. No test files, headers or signatures are rewritten."""
from pathlib import Path
from collections import defaultdict
import re, hashlib, os
from .project import list_source_files
from .model_client import ModelUnavailable

TASK=re.compile(r"^函数\s+(?:(.+?\.(?:cc|cpp|cxx))::)?([A-Za-z_]\w*)\s*[:：]\s*(.+)$")
FUNC=re.compile(r'(?m)^[ \t]*(?:static\s+|inline\s+|constexpr\s+)*(?:int|long long|long|short|bool|double)\s+([A-Za-z_]\w*)\s*\(([^(){};]*)\)\s*(?:noexcept\s*)?\{')
MASK=re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'',re.S)
PROTECTED=re.compile(r'(?i)(?:^|/)(?:tests?|testing|fixtures|benchmarks?|build|out|debug|release|x64|vendor|third_party)(?:/|$)|(?:^|/)(?:test[s]?_|main\.)|_tests?\.')
def sha(b):return hashlib.sha256(b).hexdigest()

def source_stamp(root):
    root=Path(root)
    h=hashlib.sha256()
    from .compilation import database
    db=database(root)
    if db:
        h.update(db.relative_to(root.resolve()).as_posix().encode()+b'\0'+sha(db.read_bytes()).encode())
    extensions={'.cpp','.cc','.cxx','.c','.h','.hpp','.hh','.hxx','.inl','.ipp','.vcxproj','.cmake','.py','.cmd','.bat','.ps1'}
    from .workspace import WorkspaceManager
    for f in sorted(root.rglob('*')):
        if WorkspaceManager._ignore('',f.relative_to(root).parts):continue
        if f.suffix.lower() not in extensions and f.name!='CMakeLists.txt':continue
        if not f.is_file():continue
        if f.is_symlink() or not f.resolve().is_relative_to(root.resolve()):
            raise ValueError('拒绝工程外链接')
        h.update(f.relative_to(root).as_posix().encode()+b'\0'+sha(f.read_bytes()).encode())
    return h.hexdigest()

def check_stamp(root,stamp):
    if stamp and source_stamp(root)!=stamp:
        raise ValueError('源码、头文件或测试脚本在验收期间发生变化，请重新验收')
def mask(src):
    return MASK.sub(lambda m:re.sub(r'[^\r\n]',' ',m.group()),src)
def errors(log):
    records=[]
    for s in log.splitlines():
        m=re.search(r'([^()<>:"\n]+?\.(?:c(?:pp|c|xx)?|hpp|h))(?:\((\d+)(?:,\d+)?\)|:(\d+)(?::\d+)?):?\s*(?:fatal )?(?:error|错误)\s*([A-Z]+\d+)?',s,re.I)
        if m:records.append(dict(path=m[1].strip(),line=int(m[2] or m[3]),code=m[4] or 'error',message=s[:400]))
    return records[:12]

def retry_scope(plan,build,examples):
    """Return a narrower scope only for attributable diagnostics from this round."""
    if not build.ok:
        records=errors(build.output)
        targets=set()
        for r in records:
            path=r['path'].replace('\\','/').casefold()
            hits=[d['name'] for d in plan if (path==d['path'].casefold() or
                  path.endswith('/'+d['path'].casefold())) and d['line']==r['line']]
            if len(hits)!=1:return []
            targets.update(hits)
        return sorted(targets)
    if examples and examples.return_code==1 and not examples.timed_out:
        failed=set(re.findall(r'(?m)^Failed ([A-Za-z_]\w*)\(-?\d+,-?\d+\) expected -?\d+ actual -?\d+\s*$',examples.output))
        if failed.issubset({d['name'] for d in plan}):return sorted(failed)
    return []

EXAMPLE=re.compile(r'样例\s+([A-Za-z_]\w*)\(\s*(-?\d{1,10})\s*,\s*(-?\d{1,10})\s*\)\s*=\s*(-?\d{1,10})')
def examples(req):
    result={}
    for s in req.splitlines():
        if s.strip().startswith("样例 "):
            m=EXAMPLE.fullmatch(s.strip())
            if not m:raise ValueError("样例格式为 样例 函数名(整数,整数)=期望整数")
            x,y,z=map(int,m.groups()[1:])
            if not all(-2147483648<=n<=2147483647 for n in (x,y,z)):raise ValueError('样例超出 int 范围')
            if result.setdefault((m[1],x,y),z)!=z:raise ValueError('样例期望值冲突')
    return [(f,x,y,z) for (f,x,y),z in result.items()]

def parse(req):
    if re.search(r'(?m)^\s*函数体',req):
        from . import bodies
        return bodies.parse(req)
    rows=[]
    for s in req.splitlines():
        s=s.strip()
        if s.startswith('函数 ') or s.startswith('函数\t'):
            m=TASK.fullmatch(s)
            if not m:raise ValueError('请使用 函数 文件.cpp::函数名：需求')
            rows.append((m[1],m[2],m[3]))
    cases=examples(req)
    if any(f not in {n for _,n,_ in rows} for f,*_ in cases):raise ValueError('样例未指向指定函数')
    if not rows:return []
    for s in req.splitlines():
        if s.strip() and not TASK.fullmatch(s.strip()) and not EXAMPLE.fullmatch(s.strip()) and not re.fullmatch(r'验收输出[：:]\s*\S.*',s.strip()):
            raise ValueError('请把约束写入对应函数行，不能忽略额外需求')
    if len(rows)>16 or len(set(n for _,n,_ in rows))!=len(rows):
        raise ValueError('单次最多 16 个不同的函数名')
    return rows

def locate(root,req,stop=None,origin=None):
    rows=parse(req)
    if re.search(r'(?m)^\s*函数体',req):
        from . import bodies
        return bodies.locate(root,rows,stop,origin)
    if not rows:return []
    root=Path(root).resolve()
    names={n for _,n,_ in rows}
    found=defaultdict(list)
    declarations=defaultdict(list)
    callers=defaultdict(list)
    for path in list_source_files(root,('.cpp','.cc','.cxx','.h','.hpp')):
        rel=Path(path).as_posix()
        f=root/path
        if not f.resolve().is_relative_to(root) or f.is_symlink():continue
        try:
            if f.stat().st_size>8_000_000:continue
            raw=f.read_bytes()
            src=raw.decode('utf-8-sig')
        except (OSError,UnicodeError):continue
        if not any(n in src for n in names):continue
        stripped=mask(src)
        for n in names:
            hits=list(re.finditer(r'\b'+re.escape(n)+r'\s*\(',stripped))
            if hits:
                if f.suffix.lower() in {'.h','.hpp'}:declarations[n].append(rel)
                else:callers[n].append(rel)
        if f.suffix.lower() in {'.h','.hpp'} or PROTECTED.search(rel):continue
        for m in FUNC.finditer(stripped):
            if m[1] not in names:continue
            end=stripped.find('}',m.end())
            if end<0 or '{' in stripped[m.end():end] or not re.fullmatch(r'\s*return\s+[^;#]+;\s*',stripped[m.end():end]):continue
            if src[m.end():end].strip()!=stripped[m.end():end].strip():continue
            args=[];valid=True
            for arg in m[2].split(','):
                a=re.fullmatch(r'\s*(?:const\s+)?(?:int|long long|long|short|double|bool)\s+([A-Za-z_]\w*)\s*',arg)
                if not a:valid=False;break
                args.append(a[1])
            if not valid:continue
            found[m[1]].append(dict(path=rel,name=m[1],signature=src[m.start():m.end()-1].strip(),
                args=args,start=m.end(),end=end,line=src.count('\n',0,m.start())+1,hash=sha(raw),
                old=src[m.end():end].strip(),includes=re.findall(r'(?m)^\s*#\s*include\s*"([^"\n]+)"',src)[:20]))
    plan=[]
    for path,n,goal in rows:
        matches=[d for d in found[n] if not path or d['path']==path.replace('\\','/')]
        if len(matches)!=1:raise ValueError(f'{n} 未唯一定位到受支持的单返回值函数，匹配 {len(matches)} 处')
        item=matches[0]
        item.update(goal=goal,headers=declarations[n][:12],references=[r for r in callers[n] if r!=item['path']][:16])
        plan.append(item)
    return plan

def example_driver(workspace,req):
    """Render an operator-owned local test harness. No project code in this distribution."""
    import json,os,string
    path=os.getenv("CPPEVODESK_EXAMPLE_TEMPLATE")
    if not path:
        raise ValueError("样例模式需要本地测试模板。也可改用工程的测试命令并移除样例行。")
    spec=json.loads(Path(path).read_text(encoding="utf8"))
    case=string.Template(spec["case"])
    keys=set(case.get_identifiers())
    if not {"expr","a","b","x","y","z","name"} <= keys:
        raise ValueError("本地样例模板缺少测试参数")
    items={x["name"]:x for x in locate(workspace,req)}
    lines=[spec["begin"]]
    for name,x,y,z in examples(req):
        item=items[name]
        if len(item["args"])!=2 or not re.fullmatch(r"(?:static |inline |constexpr )*int\s+\w+\s*\(\s*int\s+\w+\s*,\s*int\s+\w+\s*\)\s*(?:noexcept)?",item["signature"]):
            raise ValueError("样例验收仅适用于两个 int 参数、返回 int 的简单函数")
        a,b=item["args"]
        lines.append(case.substitute(name=name,a=a,b=b,x=x,y=y,z=z,expr=expression(item["old"],item["args"])))
    return "\n".join(lines+[spec["end"]])

def expression(text,args):
    s=text.strip().removeprefix('return ').removesuffix(';').strip()
    if not re.fullmatch(r'[0-9a-zA-Z_ \t().+*/%?:<>=!&|^~-]{1,320}',s) or re.search(
        r'//|/\*|\*/|\+\+|--|(?<![=!<>])=(?!=)|<<=|>>=|[a-zA-Z_]\w*\s*\(|\)\s*\(|->|\.\.|::',s):
        raise ValueError('仅允许无副作用的算术或条件表达式')
    identifiers=set(re.findall(r'\b[A-Za-z_]\w*',s))
    if not identifiers<=set(args)|{'true','false'}:raise ValueError('表达式引用了未知标识符')
    return s
def apply(root,plan,model,diagnostics,stop):
    root=Path(root)
    if plan and plan[0].get('kind')=='body':
        from . import bodies
        return commit(root,bodies.prepare(root,plan,model,diagnostics,stop))
    groups=defaultdict(list)
    for item in plan:
        if stop.is_set():raise InterruptedError('已停止')
        from .numeric import refine
        value=expression(item.get('failed_expr') or item.get('verified_expr') or model.complete_expression(item,diagnostics),item['args'])
        value=expression(refine(item,value),item['args'])
        groups[item['path']].append((item,value))
    ops=[]
    for rel,edits in groups.items():
        raw=(root/rel).read_bytes()
        if sha(raw)!=edits[0][0]['hash']:raise ValueError('工作区在推理期间已变化')
        source=raw.decode('utf-8-sig')
        for d,expr in sorted(edits,key=lambda x:-x[0]['start']):
            source=source[:d['start']]+' return '+expr+'; '+source[d['end']:]
        encoded=(b'\xef\xbb\xbf' if raw.startswith(b'\xef\xbb\xbf') else b'')+source.encode()
        if encoded!=raw:ops.append((rel,raw,encoded))
    return commit(root,ops)

def commit(root,ops):
    written=[]
    try:
        for rel,old,new in ops:
            if (root/rel).read_bytes()!=old:raise ValueError('工作区在写入前已变化')
            written.append((rel,old))
            (root/rel).write_bytes(new)
    except Exception:
        for rel,old in reversed(written):(root/rel).write_bytes(old)
        raise
    return [r for r,_ in written]

def reuse(plan,entries,scope):
    """Exact contract reuse only in the original project. Never reuse full source."""
    for d in plan:
        for e in entries:
            if e['scope']!=scope:continue
            records=e['content'].get('metrics',{}).get('validated_functions',[])
            hit=next((r for r in records if all(d[k]==r.get(k) for k in ('path','goal','signature'))),None)
            if hit:
                try:d['verified_expr']=expression(hit['expr'],d['args'])
                except (ValueError,KeyError,TypeError,AttributeError):continue
                d['experience_id']=e['source_task_id']
                break
