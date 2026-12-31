"""Read compile_commands.json as data. Never execute the recorded compiler or expand response files."""
import ctypes,json,os,re,shlex
from pathlib import Path

LOCATIONS=('compile_commands.json','build/compile_commands.json')

def database(root):
    root=Path(root).resolve()
    for name in LOCATIONS:
        f=root/name
        if not f.is_file():continue
        if not f.resolve().is_relative_to(root) or f.is_symlink() or f.stat().st_size>32*1024*1024:
            raise ValueError('编译数据库路径不安全或文件超过 32 MiB')
        return f

def copy_database(root,target):
    import shutil
    f=database(root)
    if f:
        dest=Path(target)/f.relative_to(Path(root).resolve())
        if not dest.exists():
            dest.parent.mkdir(exist_ok=True)
            shutil.copyfile(f,dest)

def split(command):
    if not isinstance(command,str) or not command.strip():raise ValueError('编译记录为空')
    if os.name!='nt':return shlex.split(command)
    parse=ctypes.windll.shell32.CommandLineToArgvW
    parse.argtypes=[ctypes.c_wchar_p,ctypes.POINTER(ctypes.c_int)]
    parse.restype=ctypes.POINTER(ctypes.c_wchar_p)
    n=ctypes.c_int()
    argv=parse(command.strip(),ctypes.byref(n))
    if not argv:raise ValueError('编译参数解析失败')
    try:return list(argv[:n.value])
    finally:
        release=ctypes.windll.kernel32.LocalFree
        release.argtypes=[ctypes.c_void_p]
        release.restype=ctypes.c_void_p
        release(argv)

class Database:
    def __init__(self,root,origin=None):
        self.root=Path(root).resolve()
        self.origin=Path(origin or root).resolve()
        self.records={}
        self.file=database(self.root)
        if not self.file:return
        data=json.loads(self.file.read_text(encoding='utf-8-sig'))
        if not isinstance(data,list):raise ValueError('编译数据库必须是数组')
        for row in data:
            if not isinstance(row,dict) or not all(isinstance(row.get(k),str) and row[k] for k in ['file','directory']):
                raise ValueError('编译数据库缺少文件或工作目录')
            if any(row[k].startswith(('//','\\\\')) for k in ('directory','file')):
                raise ValueError('离线索引拒绝网络共享路径')
            directory=self.file.parent/row['directory']
            path=self.translate(directory/row['file'])
            if path is not None:self.records.setdefault(path,[]).append((directory,row))

    def translate(self,path):
        path=path.resolve()
        for base in [self.root,self.origin]:
            if path.is_relative_to(base):
                candidate=(self.root/path.relative_to(base)).resolve()
                if candidate.is_relative_to(self.root):return candidate

    def flags(self,path):
        records=self.records.get(path.resolve(),[])
        choices={tuple(self._flags(directory,row)) for directory,row in records}
        if len(choices)>1:raise ValueError('同一源文件存在冲突的编译配置，请保留一个构建目标 '+path.name)
        return list(next(iter(choices),())),bool(records)

    def _flags(self,directory,row):
        args=row['arguments'] if 'arguments' in row else split(row.get('command'))
        if not isinstance(args,list) or not args or not all(isinstance(a,str) for a in args):
            raise ValueError('编译参数无效')
        it=iter(args[1:])
        result=[]
        for a in it:
            if a.startswith(('-std=','/std:')):
                version=a[5:]
                if version not in ('c++11','c++14','c++17','c++20','c++23','gnu++11','gnu++14','gnu++17','gnu++20','gnu++23'):
                    raise ValueError('不支持的 C++ 标准 '+version)
                result.append('-std='+version)
                continue
            if a.startswith(('@','-Xclang','-fplugin','-include','/FI','-imacros','--config','-load','-ivfsoverlay')):
                raise ValueError('不支持响应文件、编译器扩展或强制包含参数')
            if a.startswith(('/DEBUG','/INCREMENTAL','/IMPLIB','/DLL','/DYNAMICBASE','/INCLUDE:')):continue
            key=next((k for k in ('-isystem','-iquote','/external:I','-I','/I','-D','/D','-U','/U') if a.startswith(k)),None)
            if not key:continue
            val=a[len(key):] or next(it,'')
            if not val:raise ValueError('编译参数缺少值')
            if key[-1] in 'DU':
                if not re.fullmatch(r'[A-Za-z_]\w*(?:=[A-Za-z0-9_+.-]+)?',val):
                    raise ValueError('仅支持标识符和简单宏常量')
                result.append('-'+key[-1]+val)
            else:
                if val.startswith(('//','\\\\')):raise ValueError('离线索引拒绝网络共享路径')
                local=self.translate(directory/val)
                if local is None:continue
                prefix={'-isystem':'-isystem','/external:I':'-isystem','-iquote':'-iquote'}.get(key,'-I')
                result.extend([prefix,str(local)])
        return result
