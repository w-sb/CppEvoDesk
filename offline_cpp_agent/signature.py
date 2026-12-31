"""Conservative signature preservation for a single integer free function."""
import re

_INTEGER = r"(?:long\s+long|int|long|short)"
_FUNC = re.compile(rf"\s*(?P<prefix>(?:(?:inline|static|constexpr)\s+)*)"
                   rf"(?P<type>{_INTEGER})\s+(?P<name>[A-Za-z_]\w*)\s*"
                   rf"\((?P<params>[^(){{}}]*)\)\s*(?P<body>\{{.*\}})\s*",re.S)


def _parse(text):
    match = _FUNC.fullmatch(text)
    if not match:
        return None
    body = match["body"]
    if any(token in body for token in ('"', "'", "#", "//", "/*")):
        return None
    depth = 0
    for i, char in enumerate(body):
        depth += int(char=="{") - int(char=="}")
        if depth<0 or (not depth and i<len(body)-1):
            return None
    if depth:
        return None
    args = []
    for item in match["params"].split(","):
        param = re.fullmatch(rf"\s*({_INTEGER})\s+([a-zA-Z_]\w*)\s*",item)
        if not param:
            return None
        args.append((" ".join(param[1].split()),param[2]))
    return match,args


def preserve_signature(requirement, source, generated):
    original, candidate = _parse(source), _parse(generated)
    if not original or not candidate:
        return generated
    old, args = original
    new, params = candidate
    header = source[:old.start("body")].strip()
    if (old["prefix"] or old["name"]!=new["name"] or
            [v for _,v in args]!=[v for _,v in params] or
            re.sub(r"\s+","",header) not in re.sub(r"\s+","",requirement)):
        return generated
    if args==params and not new["prefix"] and old["type"]==new["type"]:
        return generated
    if old["type"]!=new["type"] and not (old["type"]=="int" and new["type"]=="long long"):
        return generated
    # Keep the model's wider arithmetic in local variables while preserving the ABI.
    locals_ = []
    signature_args = []
    for (kind,name),(replacement,_) in zip(args,params):
        if replacement==kind:
            signature_args.append(f"{kind} {name}")
        elif kind=="int" and replacement=="long long":
            incoming = "agentInput_"+name
            if incoming in generated:
                return generated
            signature_args.append(f"{kind} {incoming}")
            locals_.append(f"    long long {name} = {incoming};")
        else:
            return generated
    if locals_:
        header = f"{old['type']} {old['name']}(" + ", ".join(signature_args) + ")"
        return header+" {\n"+"\n".join(locals_)+"\n"+new["body"][1:]+"\n"
    return header+" "+new["body"]+"\n"
