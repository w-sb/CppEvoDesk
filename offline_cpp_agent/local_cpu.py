"""Local CPU inference via an ephemeral child process, without an HTTP service."""
import hashlib
import shutil
import json
import os
import re
from pathlib import Path
import subprocess
from .model_client import ModelUnavailable
from .focus import focus_context, repair_feedback, order_failures
from .signature import preserve_signature

RUNTIME = Path(__file__).resolve().parents[1] / "runtime"



class LocalCPU:
    project_context = staticmethod(focus_context)
    model = "Local GGUF · CPU"

    def __init__(self):
        self.verified = None

    @staticmethod
    def validate_sources(workspace, operations, context):
        # Replace only an existing source seen in full by this model.
        root = Path(workspace).resolve()
        seen = set()
        for op in operations:
            target = (root / op["path"]).resolve()
            if root not in target.parents or not target.is_file() or target in seen:
                raise ValueError("本地模式不能创建、重复修改或越界访问源文件")
            seen.add(target)
            original = target.read_text(encoding="utf-8")
            if not original.strip() or ("### " + op["path"] + "\n" + original) not in context[:7500]:
                raise ValueError("模型未看到完整原文件，已阻止整文件替换，请缩小项目范围")

    def complete_expression(self, item, diagnostics):
        instruction=f"Implement {item['signature']}. {item['goal']}\nUse only parameters, integer literals and operators. Return a single expression. No functions or comments. Widen before arithmetic when necessary."
        if diagnostics:
            instruction+="\nPrevious: "+item['old'][:300]+"\n"+repair_feedback(diagnostics,item['old'])
        return self.infer('You implement C++17 functions. Use only integer arithmetic, comparisons and ternary expressions. No library calls.',
            instruction,None,prefix=item['signature']+" {\n    return ").strip()

    def complete_body(self,item,diagnostics):
        prompt=(f"Implement {item['signature']}\n"
                f"Fields: {', '.join(item['fields']) or 'none'}\n"
                f"Existing helper calls: {', '.join(item['calls'].values()) or 'none'}\n"
                f"Helper contracts: {'; '.join(item['contracts'])[:1300]}\n"
                f"Current body: {{{item['old']}}}\nRequirement: {item['goal']}\n"
                "Use local variables, arithmetic, if statements and return. No new calls or loops. "
                "Return only C++ statements inside the body, without the signature.")
        if re.search('溢出|overflow',item['goal'],re.I):
            prompt+='\nUse a long long intermediate BEFORE addition or multiplication, e.g. 1LL * x + y. No narrowing before division.'
        if diagnostics:
            failures=[s.strip() for s in diagnostics.splitlines() if s.startswith('Failed ') or
                      re.search(r'(?:error|错误) [A-Z]\d{4}',s)]
            prompt+='\nRepair the current body. Preserve existing passing behavior. Every counterexample must pass:\n'+(
                '\n'.join(order_failures(failures,"### "+item['path']))[-900:] or diagnostics[-520:])
        return self.infer('You implement C++17 numeric function bodies. Output code only.',prompt,None)

    def infer(self, system, prompt, schema, prefix=None):
        try:
            weights = RUNTIME / "qwen.gguf"
            pin = RUNTIME / "qwen.sha256"
            if not weights.exists() or not pin.exists():
                raise ModelUnavailable("请先用 python configure.py 导入可信 GGUF。")
            expected = pin.read_text(encoding="ascii").strip().lower()
            if not re.fullmatch(r"[a-f0-9]{64}",expected):raise ModelUnavailable("模型摘要格式不正确")
            info = weights.stat()
            stamp = info.st_mtime_ns, info.st_size, expected
            if self.verified != stamp:
                with weights.open("rb") as stream:
                    if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                        raise ModelUnavailable("本地模型校验失败")
                self.verified = stamp
            env = {k:v for k,v in os.environ.items() if k.upper() in {
                "PATH","SYSTEMROOT","TEMP","TMP","USERPROFILE","LOCALAPPDATA","APPDATA","WINDIR","COMSPEC"}}
            proc = subprocess.run([str(RUNTIME/"node.exe") if (RUNTIME/"node.exe").is_file() else shutil.which("node") or "node", str(Path(__file__).resolve().parents[1]/"runtime"/"infer.mjs"),str(RUNTIME)], cwd=RUNTIME,
                input=json.dumps(dict(system=system,prompt=prompt,schema=schema,prefix=prefix)),
                encoding="utf-8",capture_output=True,timeout=240,env=env,
                creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            if proc.returncode or "AGENT_RESULT=" not in proc.stdout:
                raise ModelUnavailable("CPU 推理失败 " + proc.stderr[-1300:])
            return json.loads(proc.stdout.split("AGENT_RESULT=",1)[1].splitlines()[0])
        except (OSError, subprocess.TimeoutExpired, ValueError, IndexError) as exc:
            raise ModelUnavailable(str(exc)) from exc

    def propose_operations(self, requirement, context, diagnostics=""):
        operations = self._generate(requirement, context, diagnostics)
        for op in operations:
            original = context.split("### "+op["path"]+"\n",1)[-1].split("\n### ",1)[0]
            updated = preserve_signature(requirement,original,op["content"])
            if updated != op["content"]:
                op["signature_preserved"] = True
                op["content"] = updated
        return operations

    def _generate(self, requirement, context, diagnostics):
        paths = [line[4:].strip() for line in context[:7500].splitlines()
                 if line.startswith("### ") and Path(line[4:].strip()).suffix.lower()
                 in {".cpp",".cxx",".cc",".h",".hpp",".hxx",".inl",".c"}]
        if not paths:
            raise ModelUnavailable("上下文中未找到可编辑的源文件，请缩小项目范围")
        schema = {"type":"object","properties":{"operations":{"type":"array","minItems":1,
            "maxItems":min(3,len(paths)),"items":{"type":"object","properties":{
                "op":{"enum":["replace"]},"path":{"enum":paths},"content":{"type":"string"}
            }}}}}
        feedback = repair_feedback(diagnostics, context)
        prompt = (f"Buggy C++ source:\n{context[:7500]}\n{feedback}\n"
                  f"Rewrite the source to meet this specification: {requirement[:1500]}\n"
                  "Return complete corrected files. Preserve function signatures.")
        if len(paths)==1 and (not feedback or "[retry]" in diagnostics):
            # Select the only editable path locally so the model can focus on C++.
            source = context.split("### "+paths[0],1)[-1].split("\n### ",1)[0].strip()
            if len(source)>6000:
                raise ModelUnavailable("此文件可能已截断，已阻止整文件替换")
            if feedback:
                feedback += "\nWrite a fresh implementation with explicit if/else branches. No calls, comments, tests, or includes."
            response = self.infer("Write C++17 code. Respond ONLY with one cpp code block. "
                "Use built-in operators. No explanation. Keep the original signature.",
                f"{requirement}\n请重新实现以下文件，修复原实现的所有错误。\n{source}\n{feedback}",None)
            block = re.search(r"```(?:cpp|c\+\+|cxx|c)?\s*\n(.*?)```",response,re.S|re.I)
            code = (block.group(1) if block else response).strip()
            if not code or "```" in code:
                raise ModelUnavailable("模型未返回完整代码块")
            return [{"op":"replace","path":paths[0],"content":code+"\n"}]
        undeclared = re.findall(r"error C3861: [^a-zA-Z_]*([a-zA-Z_]\w*)",feedback)
        if undeclared:
            prompt += "\n不能使用以下未声明的函数，请用基本运算符和条件表达式改写：" + ", ".join(sorted(set(undeclared)))
        data = self.infer("You are a C++17 programmer. Implement the specification for all inputs. "
                          "Use standard C++ operators and conditional expressions where appropriate. "
                          "Do not call undeclared functions. Do not edit tests or add main.",prompt,schema)
        ops = data["operations"]
        if any(op["path"] not in paths or op["op"] != "replace" or not op["content"].strip()
               for op in ops):
            raise ModelUnavailable("模型输出与当前文件范围不匹配")
        if not ops or any(Path(op["path"]).suffix.lower() not in {
                ".cpp",".cxx",".cc",".h",".hpp",".hxx",".inl",".c"} for op in ops):
            raise ModelUnavailable("本地模式仅支持 C/C++ 源文件和头文件")
        return ops
