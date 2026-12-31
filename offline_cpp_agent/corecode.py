"""Small executable subset of Python. Candidate programs never reach exec, eval or imports."""
import ast, hashlib, json, operator, re, os, uuid
from pathlib import Path
from contextvars import ContextVar
from contextlib import contextmanager

ARGS={
 'file':'definitions stem overlap diagnostic prior source live_def owner test_file qualified_error',
 'context':'included header shares_symbol same_stem diagnostic source test_file',
 'feedback':'specific primary linker summary relevant error_code'}
BASE={'file':'20 * definitions + 6 * stem + overlap + 8 * diagnostic + prior * 0.5 + source',
      'context':'0','feedback':'0'}
current=ContextVar('active_core',default=None)
observer=ContextVar('dev_trace',default=None)
OPS={ast.Add:operator.add,ast.Sub:operator.sub,ast.Mult:operator.mul,
     ast.Gt:operator.gt,ast.Lt:operator.lt,ast.GtE:operator.ge,ast.LtE:operator.le,ast.Eq:operator.eq,ast.NotEq:operator.ne}
def canonical(obj):
    return json.dumps(obj,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()
def digest(obj):return hashlib.sha256(canonical(obj)).hexdigest()
def source(program):
    return '\n\n'.join('def rank_'+k+'('+', '.join(ARGS[k].split())+'):\n    return '+program[k] for k in ARGS)+'\n'

def parse(k,expr):
    if not isinstance(expr,str) or not re.fullmatch(r'[A-Za-z_0-9 +-.*()<>=!]{1,384}',expr):
        raise ValueError('候选只能是单行数值表达式')
    try:tree=ast.parse(expr,mode='eval').body
    except (SyntaxError,ValueError,RecursionError) as e:raise ValueError('表达式语法错误') from e
    if sum(1 for _ in ast.walk(tree))>110:raise ValueError('表达式太复杂')
    def build(n,depth=1):
        if depth>17:raise ValueError('表达式嵌套过深')
        child=lambda x:build(x,depth+1)
        if isinstance(n,ast.Constant) and type(n.value) in (int,float) and abs(n.value)<=512:
            return lambda x:n.value
        if isinstance(n,ast.Name) and n.id in ARGS[k].split():return lambda x:x[n.id]
        if isinstance(n,ast.UnaryOp) and isinstance(n.op,ast.USub):
            a=child(n.operand)
            return lambda x:-a(x)
        if isinstance(n,ast.IfExp):
            test,yes,no=map(child,(n.test,n.body,n.orelse))
            return lambda x:yes(x) if test(x) else no(x)
        if isinstance(n,ast.BinOp) and type(n.op) in OPS:
            if isinstance(n.op,ast.Mult) and not any(isinstance(x,ast.Constant) for x in (n.left,n.right)):
                raise ValueError('只支持乘以常量')
            a,b,op=child(n.left),child(n.right),OPS[type(n.op)]
            return lambda x:op(a(x),b(x))
        if isinstance(n,ast.Compare) and len(n.ops)==1 and type(n.ops[0]) in OPS:
            a,b,op=child(n.left),child(n.comparators[0]),OPS[type(n.ops[0])]
            return lambda x:op(a(x),b(x))
        raise ValueError('存在未授权节点 '+type(n).__name__)
    return build(tree)
class Program:
    def __init__(self,code):
        if type(code)!=dict or set(code)!=set(BASE):raise ValueError('模块集合错误')
        self.code=code.copy()
        self.fn={k:parse(k,code[k]) for k in ARGS}
        # Local ordering invariants, separate from the development distribution.
        for k,names in [('file','stem definitions live_def diagnostic owner prior qualified_error'),
                        ('context','included shares_symbol'),('feedback','specific relevant')]:
            for feature in names.split():
                for background in (0,1):
                    row=dict.fromkeys(ARGS[k].split(),background)
                    values=[self.score(k,{**row,feature:i}) for i in (0,1,2)]
                    if values!=sorted(values) or (k=='file' and feature in ('stem','definitions','prior') and values[1]<=values[0]):
                        raise ValueError('违反排序保护条件 '+feature)
    def score(self,k,signals):
        return max(-1000000,min(1000000,self.fn[k](signals)))
DEFAULT=Program(BASE)
def score(k,label=None,**signals):
    value=(current.get() or DEFAULT).score(k,signals)
    if observer.get() is not None:observer.get().append((k,label,signals,value))
    return value
@contextmanager
def using(program):
    token=current.set(program)
    try:yield
    finally:current.reset(token)
def home(data):return Path(data).resolve()/'code_evolution'
def atomic(path,obj):
    path.parent.mkdir(exist_ok=True,parents=True)
    tmp=path.with_name(uuid.uuid4().hex+'.part')
    tmp.write_bytes(canonical(obj))
    os.replace(tmp,path)
def read(path,limit=1000000):
    if path.is_symlink() or path.stat().st_size>limit:raise ValueError('非法版本文件')
    return json.loads(path.read_text(encoding='utf8'))
def fingerprint():
    root=Path(__file__).parent
    return digest({n:hashlib.sha256((root/n).read_text(encoding="utf8").encode("utf8")).hexdigest() for n in
                   ['corecode.py','project.py','focus.py','corebench.py','coresearch.py','coreworker.py']})
def folder(data,version):
    if not re.fullmatch(r'[a-f0-9]{16}',version):raise ValueError('非法版本号')
    p=home(data)/version
    if p.resolve().parent!=home(data):raise ValueError('版本路径越界')
    return p
def load_entry(data,entry):
    if not entry:return Program(BASE)
    p=folder(data,entry['id'])
    manifest=read(p/'result.json')
    if (digest(manifest)!=entry['digest'] or manifest['id']!=entry['id'] or not manifest['eligible']
            or manifest['engine']!=fingerprint()):raise ValueError('版本校验不通过')
    code=manifest['code']
    if (read(p/'frozen.json')!=code or (p/'candidate.py.txt').stat().st_size>8192 or
            (p/'candidate.py.txt').read_text(encoding='utf8')!=source(code)):
        raise ValueError('候选已变化')
    return Program(code)
def state(data):
    path=home(data)/'active.json'
    return read(path,32768) if path.exists() else {'history':[]}
def snapshot(data):
    try:
        entries=state(data)['history']
        entry=entries[-1] if entries else None
        return load_entry(data,entry),entry['id'] if entry else 'builtin'
    except (OSError,ValueError,KeyError,IndexError,TypeError,RecursionError):
        return Program(BASE),'builtin (校验失败，已安全回退)'
