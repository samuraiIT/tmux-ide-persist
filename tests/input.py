"""Emulate an xterm client on a private socket and inspect actual application input."""
import os
import pty
import re
import select
import shlex
import subprocess as sp
import tempfile
import time
from pathlib import Path

project = Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory() as folder:
    base = Path(folder)
    cmd = ["tmux", "-S", str(base/"tmux.sock"), "-f", str(project/"config/tmux.conf")]
    helper = base/"read.py"
    helper.write_text("""import os, sys, tty
from pathlib import Path
tty.setraw(0)
os.write(1,b'\\x1b[?2004h')
Path(sys.argv[1]).touch()
data=b''
while b'[201~' not in data:
    data+=os.read(0,4096)
Path(sys.argv[2]).write_bytes(data)
""")
    ready, output = base/"ready", base/"input"
    master, slave = pty.openpty()
    client = None
    try:
        sp.run(cmd+["new-session","-d","-s","probe",shlex.join(["python3",str(helper),str(ready),str(output)])],check=True)
        client=sp.Popen(cmd+["attach","-t","probe"],stdin=slave,stdout=slave,stderr=slave,env=dict(os.environ,TERM="xterm-256color"))
        active=sp.check_output(cmd+["show-options","-s","-v","terminal-features"],text=True)
        assert "ccolour" not in active
        data=b'';answered=set()
        until=time.monotonic()+1.5
        while time.monotonic()<until:
            if not select.select([master],[],[],.1)[0]:continue
            data+=os.read(master,16384)
            for color in (b'10',b'11'):
                if color not in answered and b'\x1b]'+color+b';?' in data:
                    time.sleep(.15)
                    os.write(master,b'\x1b]'+color+b';rgb:aaaa/bbbb/cccc\x07')
                    answered.add(color)
        assert ready.exists() and client.poll() is None
        sp.run(cmd+["set-buffer","paste-check"],check=True)
        sp.run(cmd+["paste-buffer","-p","-t","probe:"],check=True)
        for _ in range(30):
            if output.exists():break
            time.sleep(.05)
        assert output.read_bytes()==b'\x1b[200~paste-check\x1b[201~', output.read_bytes()
        print("PASS: clean startup stdin, bracketed paste intact, OSC 10/11 queries answered:",len(answered))
    finally:
        sp.run(cmd+["kill-server"],capture_output=True)
        if client is not None: client.wait(timeout=3)
        os.close(slave);os.close(master)
