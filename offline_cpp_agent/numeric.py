"""Bounded C++ integer repairs. Rules are shipped code. Experience stores only their names."""
import re

def signed_odd(value,args,goal):
    if not re.search(r'奇数|\bodd\b',goal,re.I) or not re.search(r'负|negative|signed',goal,re.I):return value
    if re.search(r'余数|求余|取模|取余|%\s*2|正奇数|正的奇数|正数|正整数|负奇数|大于零|大于0|positive|remainder|modulo|仅当为正|负数.{0,3}返回',goal,re.I):
        return value
    names='|'.join(re.escape(a) for a in args)
    pat=rf'(^|\&\&|\|\||\(|\?|:)\s*({names})\s*%\s*2\s*==\s*1(?=\s*(?:$|\)|\?|:|\&\&|\|\|))'
    return re.sub(pat,lambda m:m[1]+'('+m[2]+' % 2 != 0)',value)

def congruence(value,args,goal):
    """Normalize only a direct comparison modulo the same positive literal."""
    if not re.search(r'同余|congruent',goal,re.I) or len(args)!=2:return value
    if re.search(r'不同余|非同余|不为同余|not\s+congruent|不全等',goal,re.I):return value
    atom=r'(?:1LL\s*\*\s*)?([a-zA-Z_]\w*)\s*%\s*([1-9]\d{0,8})'
    m=re.fullmatch(r'\s*'+atom+r'\s*==\s*'+atom+r'\s*(?:\?\s*1\s*:\s*0)?',value)
    if not m or m[2]!=m[4] or {m[1],m[3]}!=set(args):return value
    return f'(1LL * {m[1]} - {m[3]}) % {m[2]} == 0 ? 1 : 0'

def ceil_positive(value,args,goal):
    if len(args)!=2 or not re.search('向上取整|round up',goal,re.I):return value
    a,b=args
    if not re.search(r'非负\s*'+re.escape(a)+r'|'+re.escape(a)+r'\s*非负',goal):return value
    if not re.search('正数\\s*'+re.escape(b)+'|'+re.escape(b)+'\\s*为正',goal):return value
    s=re.sub(r'\s+','',value)
    if s not in {f'({a}+{b}-1)/{b}',f'{a}<{b}?1:1+(1LL*{a}-{b})/{b}',f'{a}/{b}'}:return value
    return f'{a} / {b} + ({a} % {b} != 0)'

LEARNABLE={'modulo_equivalence':congruence,'positive_divisor_ceil':ceil_positive}

def supported(key,item,adjusted):
    """An earlier project's rule can only act when local examples support its semantics."""
    samples=item.get('rule_samples')
    if not samples:return False
    if key=='modulo_equivalence':
        m=int(re.search(r'% (\d+) ==',adjusted)[1])
        def remainder(x):return (1 if x>=0 else -1)*(abs(x)%m)
        return (all(int((a-b)%m==0)==z for a,b,z in samples)
                and any((remainder(a)==remainder(b))!=bool(z) for a,b,z in samples))
    if key=='positive_divisor_ceil':
        return (all(a>=0 and b>0 and -(-a//b)==z for a,b,z in samples)
                and any(a%b and a>0 for a,b,z in samples))
    return False

def nonnegative_guard(value,args,goal):
    """Enforce an explicit two-input domain. Leave the requested arithmetic to the model."""
    if len(args)!=2:return value
    a,b=args
    pair=rf'(?:{re.escape(a)}\s*(?:和|与|、)\s*{re.escape(b)}|{re.escape(b)}\s*(?:和|与|、)\s*{re.escape(a)})'
    if not re.fullmatch(pair+r'\s*(?:均|都)(?:为)?非负(?:数)?时返回[^，,。；;\n]+[，,]\s*否则返回(?:零|0)[。.]?',goal.strip()):
        return value
    prefix=f'({a} < 0 || {b} < 0) ? 0 : '
    fixed=prefix+'('+value+')'
    if value.startswith(prefix) or len(fixed)>320:return value
    return fixed

def refine(item,value):
    args,goal=item['args'],item['goal']
    if not re.fullmatch(r'(?:static |inline |constexpr )*int\s+\w+\s*\(\s*int\s+\w+\s*,\s*int\s+\w+\s*\)\s*(?:noexcept)?',item['signature']):
        return value
    adjusted=nonnegative_guard(value,args,goal)
    if adjusted!=value:
        item['numeric_repair']='nonnegative_guard'
        item['repair_source']='builtin'
        return adjusted
    adjusted=signed_odd(value,args,goal)
    if adjusted!=value:
        item['numeric_repair']='signed_odd'
        item['repair_source']='builtin'
        return adjusted
    for key,rule in LEARNABLE.items():
        if key not in item.get('learned_rules',()) and not item.get('retry_from_sample'):continue
        adjusted=rule(value,args,goal)
        if adjusted!=value and supported(key,item,adjusted):
            item['numeric_repair']=key
            item['repair_source']='verified_history' if key in item.get('learned_rules',()) else 'failed_example'
            return adjusted
    return value

def on_failure(item):
    """Reuse a failing candidate once if a bounded change is applicable."""
    old=item['old'].strip().removeprefix('return ').removesuffix(';').strip()
    trial={**item,'retry_from_sample':True}
    replacement=refine(trial,old)
    if replacement!=old and trial.get('numeric_repair') in LEARNABLE:
        item.update(retry_from_sample=True,failed_expr=old)
