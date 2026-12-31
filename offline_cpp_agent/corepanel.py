"""Offline control panel for versioned ranking functions."""
import queue,threading,os,difflib
from tkinter import ttk
import tkinter as tk
from tkinter.scrolledtext import ScrolledText
from . import corecode as cc,coresearch as search
from .local_cpu import LocalCPU

class CodePanel:
    def __init__(self,window,data):
        self.window,self.data=window,data
        self.cancel=threading.Event()
        self.events=queue.Queue()
        self.busy=False
        window.title('代码自演进  ·  离线实验')
        window.geometry('980x655')
        box=ttk.Frame(window,padding=15)
        box.pack(fill='both',expand=True)
        self.status=tk.StringVar()
        ttk.Label(box,textvariable=self.status,font=('Microsoft YaHei UI',13,'bold')).pack(anchor='w')
        ttk.Label(box,text='可优化文件排序、上下文选择和诊断排序。版本切换只影响新任务。').pack(anchor='w',pady=6)
        top=ttk.Frame(box)
        top.pack(fill='x')
        self.choice=ttk.Combobox(top,state='readonly',width=22)
        self.choice.pack(side='left')
        self.choice.bind('<<ComboboxSelected>>',lambda e:self.inspect())
        actions=ttk.Frame(box)
        actions.pack(fill='x',pady=4)
        for name,command in [('开始演进',lambda:self.start('search')),('从内置版复现',lambda:self.start('reproduce')),('停止搜索',self.cancel.set),
            ('复核并启用',lambda:self.start('activate')),('回退一代',lambda:self.start('rollback')),
            ('恢复内置',lambda:self.start('reset')),('记录目录',lambda:os.startfile(cc.home(data)))]:
            ttk.Button(actions,text=name,command=command).pack(side='left',padx=3)
        self.view=ScrolledText(box,wrap='word',font=('Consolas',10))
        self.view.pack(expand=True,fill='both',pady=10)
        self.refresh()
        self.window.after(120,self.poll)
        window.protocol('WM_DELETE_WINDOW',self.close)
    def show(self,msg):
        self.view.insert('end',msg+'\n')
        self.view.see('end')
    def refresh(self,select=None):
        current=cc.snapshot(self.data)[1]
        self.status.set('当前核心版本   '+current)
        folder=cc.home(self.data)
        folder.mkdir(exist_ok=True,parents=True)
        ids=[p.parent.name for p in sorted(folder.glob('*/result.json'),key=lambda x:-x.stat().st_mtime)]
        self.choice['values']=ids
        if ids:
            self.choice.set(select if select in ids else current if current in ids else ids[0])
            self.inspect()
        else:self.show('尚无记录。可直接开始程序搜索，模型为可选项。')
    def inspect(self):
        if self.busy:return
        try:
            folder=cc.folder(self.data,self.choice.get())
            m=cc.read(folder/'result.json')
            self.view.delete('1.0','end')
            self.show('父版本 '+m['parent']+'     '+('已通过四组验收' if m['eligible'] else '未获准启用'))
            for k,label in [('dev','开发'),('validation','验证'),('regression','回归'),('final','留出')]:
                a,b=m['reports'][k]
                self.show(f"{label}    {a['passed']} → {b['passed']}    共 {a['total']} 项")
            self.show('仅统计合成特征向量的排序检查，不代表真实编程任务成功率。')
            history=cc.read(folder/'history.json')
            if cc.digest(history)!=m['history']:raise ValueError('演进记录校验失败')
            if not history:self.show('开发组已经全部通过，没有可改进项。可用“从内置版复现”查看完整搜索过程。')
            for row in history:
                j=row['selected']
                name='无改进' if j is None else row['candidates'][j]['origin']
                self.show(f"第 {row['generation']} 代    {search.TITLES[row['module']]}    {name}    开发通过 {row['passed']}")
            self.show('\n源码变更\n'+''.join(difflib.unified_diff(cc.source(m['original']).splitlines(True),
                cc.source(m['code']).splitlines(True),'before.py','after.py')))
            self.view.see('1.0')
        except Exception as e:self.show(str(e))
    def start(self,action):
        if self.busy:return
        v=self.choice.get()
        if action=='activate' and not v:return
        self.cancel.clear()
        self.busy=True
        self.show('正在处理，请稍候。停止搜索会在当前推理或评测结束后生效。')
        def job():
            selected=None
            try:
                if action in ('search','reproduce'):
                    run=search.run if action=='search' else search.reproduce
                    from .local_cpu import RUNTIME
                    available = (RUNTIME/'qwen.sha256').is_file() and (RUNTIME/'qwen.gguf').is_file()
                    self.events.put('本地模型 + 程序搜索' if available else '未加载模型，使用程序搜索')
                    m=run(self.data,LocalCPU() if available else None,self.events.put,self.cancel.is_set)
                    selected=m['id']
                elif action=='activate':selected=search.activate(self.data,v)
                else:selected=search.rollback(self.data,reset=action=='reset')
                self.events.put(('done',selected))
            except Exception as e:self.events.put(('error',str(e)))
        threading.Thread(target=job,daemon=True).start()
    def poll(self):
        while not self.events.empty():
            item=self.events.get_nowait()
            if isinstance(item,str):self.show(item)
            else:
                self.busy=False
                if item[0]=='error':self.show('操作已停止，'+item[1])
                else:self.refresh(item[1])
        self.window.after(120,self.poll)
    def close(self):
        if self.busy:
            self.cancel.set()
            self.show('等待当前评测或推理结束后可关闭。')
        else:self.window.destroy()
