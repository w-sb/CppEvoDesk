"""One module per generation. Only development feedback is used to synthesize programs."""
import difflib,json,os,sys,subprocess,uuid,threading
from pathlib import Path
from . import corecode as cc

_lock=threading.Lock()
TITLES={'file':'目标文件排序','context':'配套上下文','feedback':'修复诊断排序'}
def assess(codes,splits,seed):
    for code in codes:cc.Program(code)
    env={k:v for k,v in os.environ.items() if k.upper() in
         {'PATH','SYSTEMROOT','TEMP','TMP','USERPROFILE','LOCALAPPDATA','WINDIR','COMSPEC'}}
    proc=subprocess.run([sys.executable,'-I','-B',str(Path(__file__).with_name('coreworker.py'))],
        input=cc.canonical(dict(codes=codes,splits=splits,seed=seed)),capture_output=True,env=env,
        timeout=120,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if proc.returncode:raise RuntimeError(proc.stderr.decode(errors='replace')[-900:])
    return json.loads(proc.stdout)

def improves(old,new,strict=True):
    return (new['total']==old['total'] and set(old['good'])<=set(new['good'])
            and (not strict or new['passed']>old['passed']))
def gate(report):
    return all(improves(*report[s],strict=s!='regression') for s in ('dev','validation','regression','final')) and (
        report['regression'][1]['passed']==report['regression'][1]['total'])
def ask(model,k,program,result):
    prompt=('Rewrite just the return expression of rank_'+k+' in this Python source. Larger scores win.\n'
        +cc.source(program)+'\nDevelopment failures: '+json.dumps(result['failures'][k])+
        '\nFeature differences (correct minus wrongly preferred): '+json.dumps(result['gaps'][k])+
        '\nPreserve useful terms of the old expression. Reward positive differences and penalize negative ones.'
        ' Only use the named parameters of that function, numbers 0 to 100, +, -, multiplication by constants,'
        ' comparisons and Python conditional expressions. Never subtract stem, overlap, definitions, prior, live_def,'
        ' shares_symbol, included or diagnostic. Keep the original expression and add a correction.'
        ' Output exactly one short Python expression. No assignment, calls or prose.')
    schema={'type':'object','properties':{'expression':{'type':'string'}}}
    answer=model.infer('Optimize pure numeric Python scoring functions. Respond with the requested JSON only.',prompt,schema)
    return answer['expression'].strip()
def propose(k,program,result,model,seen):
    suggestions=[]
    errors=[]
    def add(origin,expr):
        try:
            changed={**program,k:expr}
            cc.Program(changed)
            key=cc.digest(changed)
            if key not in seen:
                suggestions.append(dict(origin=origin,code=changed))
                seen.add(key)
        except ValueError as e:errors.append(str(e))
    if model is not None:
        try:add('7B',ask(model,k,program,result))
        except (ValueError,TypeError,RuntimeError,KeyError,AttributeError) as exc:errors.append(str(exc)[:200])
    # Program mutations are synthesized from measured errors, not copied from a candidate catalogue.
    gaps=result['gaps'][k]
    features=sorted((f for f in gaps if gaps[f]>0.01 or (gaps[f]<-0.01 and f in ('test_file','summary'))),
                    key=lambda f:(-abs(gaps[f]),f))
    for n in (1,2,3):
        if not features or len(suggestions)>=3:break
        tests=features[:n]
        value='('+program[k]+')'
        for f in tests:
            sign='+' if gaps[f]>0 else '-'
            value+=f' {sign} (48 if {f} > 0 else 0)'
        add('branch',value)
    for scale in (24,64,96,128):
        if len(suggestions)>=3 or not features:break
        value='('+program[k]+')'
        for f in features[:4]:
            weight=max(1,round(scale*abs(gaps[f])/abs(gaps[features[0]])))
            value+=(' + ' if gaps[f]>0 else ' - ')+f'{weight} * {f}'
        add('contrast',value)
    return suggestions,errors

def run(data,model=None,notify=print,stop=lambda:False,generations=10):
    if not _lock.acquire(False):raise RuntimeError('已有演进或切换操作')
    try:
        def check():
            if stop():raise InterruptedError('已停止，未切换版本')
        if not 1<=generations<=10:raise ValueError('代数应为 1 到 10')
        parent,parent_id=cc.snapshot(data)
        if parent_id.startswith('builtin '):raise ValueError('当前版本损坏，请先恢复内置版本')
        original=parent.code
        version=uuid.uuid4().hex[:16]
        root=cc.folder(data,version)
        root.mkdir(parents=True,exist_ok=False)
        seed=uuid.uuid4().hex
        (root/'parent.py.txt').write_text(cc.source(original),encoding='utf8')
        notify('开始实验 '+version+'，基线 '+parent_id)
        check()
        score=assess([original],['dev'],seed)['dev'][0]
        notify(f"开发组基线 {score['passed']}/{score['total']}")
        best=original
        seen={cc.digest(best)}
        stagnant=0
        history=[]
        cc.atomic(root/'history.json',history)
        asked=set()
        for g in range(1,generations+1):
            check()
            remaining=score['failures']
            if not remaining:
                notify('当前开发组已全部通过，没有可改进项。')
                break
            if stagnant>=3:break
            order=sorted(remaining,key=lambda k:(-sum(remaining[k].values()),k))
            k=order[stagnant%len(order)]
            notify(f'第 {g} 代，分析{TITLES[k]}')
            shared=best
            opts,errors=propose(k,shared,score,model if k not in asked else None,seen)
            asked.add(k)
            check()
            if opts:
                reports=assess([x['code'] for x in opts],['dev'],seed)['dev']
                for x,r in zip(opts,reports):
                    x.update(passed=r['passed'],lost=sorted(set(score['good'])-set(r['good'])))
            winners=[i for i,x in enumerate(opts) if not x['lost'] and x['passed']>score['passed']]
            selected=None
            if winners:
                selected=max(winners,key=lambda i:(opts[i]['passed'],opts[i]['origin']=='7B',-len(opts[i]['code'][k])))
                best=opts[selected]['code']
                score=reports[selected]
                stagnant=0
            else:stagnant+=1
            record=dict(generation=g,parent=cc.digest(shared),module=k,candidates=opts,rejected=errors,
                        selected=selected,passed=score['passed'],winner=cc.digest(best))
            history.append(record)
            cc.atomic(root/'history.json',history)
            notify(f"开发通过 {score['passed']}/100，"+(opts[selected]['origin']+' 候选入选' if selected is not None else '保留父版本'))
        check()
        cc.atomic(root/'frozen.json',best)
        (root/'candidate.py.txt').write_text(cc.source(best),encoding='utf8')
        (root/'changes.diff').write_text(''.join(difflib.unified_diff(cc.source(original).splitlines(True),
            cc.source(best).splitlines(True),'before.py','after.py')),encoding='utf8')
        check()
        notify('源码已冻结，独立进程核验开发、验证、回归、留出四组')
        reports=assess([original,best],['dev','validation','regression','final'],seed)
        check()
        eligible=gate(reports) and best!=original
        result=dict(id=version,parent=parent_id,engine=cc.fingerprint(),seed=seed,original=original,code=best,
                    eligible=eligible,history=cc.digest(history),reports=reports)
        cc.atomic(root/'result.json',result)
        notify('达到启用条件，等待选择' if eligible else '未达到启用条件，维持当前版本')
        return result
    finally:_lock.release()

def reproduce(data,model=None,notify=print,stop=lambda:False):
    """Start from built-in logic in a fresh directory without switching the live version."""
    import tempfile,shutil
    cc.home(data).mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cc.home(data),prefix='trial-') as tmp:
        m=run(tmp,model,notify,stop)
        target=cc.folder(data,m['id'])
        if target.exists():raise FileExistsError(target)
        shutil.move(cc.folder(tmp,m['id']),target)
        return m

def verify(data,version):
    p=cc.folder(data,version)
    m=cc.read(p/'result.json')
    entry=dict(id=version,digest=cc.digest(m))
    cc.load_entry(data,entry)
    if cc.digest(cc.read(p/'history.json'))!=m['history']:raise ValueError('演进历史校验失败')
    base,base_id=cc.snapshot(data)
    if base_id!=m['parent'] or base.code!=m['original']:raise ValueError('基线已变化，请重新生成或先回退')
    check=assess([base.code,m['code']],['dev','validation','regression','final'],m['seed'])
    if not gate(check) or check!=m['reports']:raise ValueError('验收无法复现')
    return entry

def activate(data,version):
    with _lock:
        entry=verify(data,version)
        history=cc.state(data)['history']
        cc.atomic(cc.home(data)/'active.json',dict(history=history+[entry]))
        return version

def rollback(data,reset=False):
    with _lock:
        items=[] if reset else cc.state(data)['history'][:-1]
        if items:cc.load_entry(data,items[-1])
        cc.atomic(cc.home(data)/'active.json',dict(history=items))
        return cc.snapshot(data)[1]
