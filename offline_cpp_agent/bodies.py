"""Offline, compiler-indexed body edits. All positions are byte offsets."""
from collections import defaultdict
from pathlib import Path
import re
from .project import list_source_files
from .changes import PROTECTED, sha

NAME = r'[A-Za-z_]\w*(?:::[A-Za-z_]\w*)*'
TASK = re.compile(r'函数体\s+(?:(.+?\.(?:cc|cpp|cxx))::)?('+NAME+r'(?:\([^(){};]*\)(?:\s*const)?)?)\s*(?:：|:(?!:))\s*(\S.*)')
def parse(req):
    rows=[]
    for line in map(str.strip,req.splitlines()):
        if not line or re.fullmatch(r'验收输出[：:]\s*\S.*',line):
            continue
        m=TASK.fullmatch(line)
        if not m or m[3].startswith(':'):
            raise ValueError('每行使用 函数体 文件.cpp::命名空间::类名::方法(int) const：需求，另可填写验收输出')
        rows.append(m.groups())
    if not 1<=len(rows)<=16:
        raise ValueError('请指定 1 至 16 个函数体')
    return rows

def compact(s):
    return re.sub(r'\s+','',s)

def qualified(c,K):
    parts=[c.spelling]
    parent=c.semantic_parent
    while parent and parent.kind!=K.TRANSLATION_UNIT:
        if parent.kind not in (K.NAMESPACE,K.CLASS_DECL,K.STRUCT_DECL) or not parent.spelling:
            return ''
        parts.append(parent.spelling)
        parent=parent.semantic_parent
    return '::'.join(reversed(parts))

def locate(root,rows,stop=None,origin=None):
    import sys
    vendor=str(Path(__file__).resolve().parents[1]/'vendor')
    if vendor not in sys.path:sys.path.insert(0,vendor)
    from clang import cindex as ci
    if not ci.Config.loaded and sys.platform=='win32' and (Path(vendor)/'clang'/'native'/'libclang.dll').is_file():
        ci.Config.set_library_file(str(Path(vendor)/'clang'/'native'/'libclang.dll'))
    K=ci.CursorKind
    root=Path(root).resolve()
    from .compilation import Database
    db=Database(root,origin)
    idx=ci.Index.create()
    wanted={n.split('(')[0].split('::')[-1] for _,n,_ in rows}
    sources=list_source_files(root,('.cc','.cpp','.cxx'))
    results=[]
    calls=defaultdict(set)
    inspected=0
    for path in sources:
        if stop and stop.is_set():raise InterruptedError('已停止')
        rel=Path(path).as_posix()
        file=root/path
        if file.is_symlink() or not file.resolve().is_relative_to(root) or PROTECTED.search(rel):continue
        if file.stat().st_size>16_000_000:
            raise ValueError('索引源文件超过 16 MiB，请缩小工程范围 '+rel)
        raw=file.read_bytes()
        if not any(n.encode() in raw for n in wanted):continue
        raw.decode('utf-8-sig')
        inspected+=1
        flags,recorded=db.flags(file)
        args=['-std=c++17','-fms-extensions',*flags,'-I'+str(root),'-I'+str(root/'include'),'-I'+str(file.parent)]
        tu=idx.parse(str(file),args=args)
        def local_nodes(parent):
            for child in parent.get_children():
                loc=child.location.file
                if loc and Path(loc.name)==file:
                    if child.kind in (K.FUNCTION_DECL,K.CXX_METHOD):
                        if child.is_definition():yield child
                    elif child.kind in (K.NAMESPACE,K.STRUCT_DECL,K.CLASS_DECL,K.LINKAGE_SPEC):
                        yield from local_nodes(child)
        for node in local_nodes(tu.cursor):
            name=qualified(node,K)
            if not name:continue
            used={}
            for child in node.walk_preorder():
                if child.kind==K.CALL_EXPR and child.referenced:
                    ref=child.referenced
                    if ref.kind in (K.FUNCTION_DECL,K.CXX_METHOD):
                        used[ref.get_usr()]=ref.spelling
                        calls[ref.get_usr()].add((rel,name))
            if node.spelling not in wanted:continue
            blocks=[x for x in node.get_children() if x.kind==K.COMPOUND_STMT]
            if len(blocks)!=1:continue
            block=blocks[0]
            a,b=block.extent.start.offset,block.extent.end.offset
            first=node.extent.start.offset
            if raw[a:a+1]!=b'{' or raw[b-1:b]!=b'}' or not first<a<b:continue
            old=raw[a+1:b-1].decode()
            signature=raw[first:a].decode().strip()
            if '#' in old or '#' in signature or len(old)>4500 or len(signature)>500:continue
            fatal=[d for d in tu.diagnostics if d.severity>=ci.Diagnostic.Fatal or
                   (d.severity>=ci.Diagnostic.Error and ('file not found' in d.spelling or '#error' in d.spelling))]
            if fatal:raise ValueError('无法完整解析 '+rel+' '+fatal[0].spelling)
            params=list(node.get_arguments())
            types=','.join(p.type.spelling for p in params)
            const=node.kind==K.CXX_METHOD and node.is_const_method()
            full=f"{name}({types})"+(' const' if const else '')
            fields=[]
            if node.kind==K.CXX_METHOD:
                fields=[f'{x.type.spelling} {x.spelling}' for x in node.semantic_parent.get_children() if x.kind==K.FIELD_DECL]
            headers=[]
            decl=node.canonical.location.file
            if decl and Path(decl.name)!=file and Path(decl.name).resolve().is_relative_to(root):
                headers.append(Path(decl.name).resolve().relative_to(root).as_posix())
            results.append(dict(kind='body',path=rel,name=full,qualified=name,signature=signature,
                line=block.extent.start.line,start=a+1,end=b-1,old=old,hash=sha(raw),args=[p.spelling for p in params],
                fields=fields[:40],headers=headers,usr=node.get_usr(),calls=used,
                compile_database=recorded,compile_args=[v.replace(str(root),'.') for v in flags]))
    selected=[]
    for path,n,goal in rows:
        hits=[x for x in results if (not path or x['path']==path.replace('\\','/'))
              and compact(n) in (compact(x['name']),x['qualified'],x['qualified'].split('::')[-1])]
        if len(hits)!=1:
            raise ValueError(f'{n} 匹配 {len(hits)} 处，请指定完整路径、限定名与参数类型')
        d=hits[0]
        if any(x['usr']==d['usr'] for x in selected):raise ValueError('重复的函数体目标')
        d.update(goal=goal,references=sorted({r for r,_ in calls[d['usr']] if r!=d['path']})[:16],
            callers=sorted({s for _,s in calls[d['usr']]})[:16],scanned=len(sources),parsed=inspected)
        selected.append(d)
    by_id={x['usr']:x for x in selected}
    for x in selected:
        x['dependencies']=[by_id[k]['name'] for k in x['calls'] if k in by_id and k!=x['usr']]
        x['contracts']=[by_id[k]['signature']+' — '+by_id[k]['goal'] for k in x['calls'] if k in by_id and k!=x['usr']]
    return order(selected)

def order(items):
    """Stable dependency-first ordering. Mutual recursion stays in one batch."""
    remaining={x['name']:x for x in items}
    result=[]
    while remaining:
        ready=[d for d in remaining.values() if not set(d['dependencies']).intersection(remaining)]
        if not ready:
            ready=[next(iter(remaining.values()))]
            ready[0]['cycle_break']=True
        for d in ready:
            result.append(remaining.pop(d['name']))
    return result

def refresh(root,plan,origin=None):
    """Keep the initial call graph and contracts even if a draft drops a call."""
    rows=[(d['path'],d['name'],d['goal']) for d in plan]
    current={x['usr']:x for x in locate(root,rows,origin=origin)}
    updated=[]
    for d in plan:
        new=current.get(d['usr'])
        if not new or new['signature']!=d['signature'] or new['path']!=d['path']:
            raise ValueError('签名或目标发生变化')
        updated.append({**d,**{k:new[k] for k in ('hash','start','end','old','line')}})
    return updated

def retry(plan,build,test):
    from .changes import errors
    if not build.ok:
        names=set()
        for r in errors(build.output):
            path=r['path'].replace('\\','/').casefold()
            hits=[d['name'] for d in plan if (path==d['path'].casefold() or
                path.endswith('/'+d['path'].casefold()) or d['path'].casefold().endswith('/'+path))
                and d['line']<=r['line']<=d['line']+d['old'].count('\n')]
            if len(hits)!=1:return []
            names.update(hits)
        return sorted(names)
    if test and not test.ok and not test.timed_out:
        names=set(re.findall(r'(?m)^Failed ([^\r\n|]+?) \|',test.output))
        if names.issubset({d['name'] for d in plan}):return sorted(names)
    return []

def validate(text,d):
    s=text.strip()
    fence=re.fullmatch(r'```(?:cpp|c\+\+)?\s*(.*?)\s*```',s,re.S)
    if fence:s=fence[1].strip()
    if s.startswith(d['signature']):s=s[len(d['signature']):].strip()
    s=re.sub(r'//[^\n]*|/\*.*?\*/',' ',s,flags=re.S).strip()
    if s.startswith('{') and s.endswith('}'):s=s[1:-1].strip()
    if not re.fullmatch(r'[a-zA-Z_0-9 \r\t\n{}();,.+*/%?:<>=!&|^~-]{1,3200}',s):
        raise ValueError('仅支持受限的数值和条件逻辑')
    if re.search(r'\b(?:asm|__asm|goto|new|delete|throw|try|catch|static|extern|using|class|struct|union|namespace|typedef|template|volatile|while|do|for|reinterpret_cast|const_cast|main)\b|::|->|<%|%>|<:|:>|\?\?|//|/\*|\*/|\)\s*\(',s):
        raise ValueError('函数体包含未许可操作')
    depth=0
    for ch in s:
        depth+=(ch=='{')-(ch=='}')
        if depth<0:raise ValueError('函数体越界')
    if depth or not re.search(r'\breturn\b',s):raise ValueError('缺少返回值或括号不匹配')
    allowed=set(d['calls'].values())|{'if','return','switch','int','long','double','bool','short'}
    if set(re.findall(r'\b([a-zA-Z_]\w*)\s*\(',s))-allowed:
        raise ValueError('不能新增函数调用')
    return s

def bounded_retry(d,test):
    """Only try the zero lower bound for a value parameter after an attributed failed test."""
    if not test or test.ok or test.timed_out or d.get('bound_tried'):return
    prefix='Failed '+d['name']+' |'
    if not any(line.startswith(prefix) and re.search(r'=\s*-[1-9]\d*\b',line[len(prefix):].split('expected')[0])
               for line in test.output.splitlines()):return
    if re.search('非法|拒绝|报错|抛出|负.{0,4}返回|无效|错误码',d['goal']):return
    options=[x for x in d['args'] if re.fullmatch(r'[A-Za-z_]\w*',x) and
             re.search(r'(?:\(|,)\s*int\s+'+re.escape(x)+r'\s*[,)]',d['signature']) and
             re.search(r'(?<![a-zA-Z_0-9])'+re.escape(x)+r'\s*(?:不能为负|不得为负|最低为零|最低为0)',d['goal'])]
    if len(options)!=1:return
    x=options[0]
    if not re.search(r'\b'+re.escape(x)+r'\b',d['old']):return
    d['pending_bound']=x

def prepare(root,plan,model,diagnostics,stop):
    groups=defaultdict(list)
    for d in plan:
        if stop.is_set():raise InterruptedError('已停止')
        param=d.pop('pending_bound',None)
        if param:
            d['bound_tried']=param
            d['repair_source']='failed_test_parameter_bound'
            value=validate(f'if ({param} < 0) {param} = 0;\n'+d['old'].strip(),d)
        else:
            d.pop('repair_source',None)
            value=validate(model.complete_body(d,diagnostics),d)
        groups[d['path']].append((d,value))
    ops=[]
    for rel,edits in groups.items():
        raw=(root/rel).read_bytes()
        if any(sha(raw)!=d['hash'] for d,_ in edits):raise ValueError('工作区在推理期间已变化')
        out=raw
        pos=len(raw)
        nl=b'\r\n' if b'\r\n' in raw else b'\n'
        for d,s in sorted(edits,key=lambda pair:-pair[0]['start']):
            if d['end']>=pos:raise ValueError('函数体范围重叠')
            body=nl+nl.join(b'    '+line.rstrip().encode() for line in s.splitlines())+nl
            out=out[:d['start']]+body+out[d['end']:]
            pos=d['start']
        if out!=raw:ops.append((rel,raw,out))
    return ops
