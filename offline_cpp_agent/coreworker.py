"""Isolated scorer entry point. Only data crosses the process boundary."""
import sys,json,tempfile
from pathlib import Path
if __name__=='__main__':
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    from offline_cpp_agent.corebench import measure
    def offline(name,args):
        if name.startswith(('socket.','subprocess.','os.system')):raise PermissionError(name)
    sys.addaudithook(offline)
    inp=json.loads(sys.stdin.buffer.read(65536))
    assert len(inp['codes'])<=6
    with tempfile.TemporaryDirectory(prefix='agent-score-') as tmp:
        result={key:measure(Path(tmp),key,inp['seed'],inp['codes']) for key in inp['splits']}
    sys.stdout.buffer.write(json.dumps(result).encode())
