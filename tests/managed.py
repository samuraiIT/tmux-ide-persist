"""Real PTY hangup, replacement client and accelerated detached TTL in a disposable cgroup."""
import os
import pty
import runpy
import tempfile
import subprocess as sp
import time
from pathlib import Path

root = Path(__file__).resolve().parents[1]
wrapper = str(root / "bin/agent-ssh")
fixture = tempfile.TemporaryDirectory()
project = Path(fixture.name)
agent = "codex"
name = runpy.run_path(wrapper)["agent_session_name"](agent, project)
unit = "ide-agent-" + name
env = dict(os.environ, TERM="xterm-256color", XDG_RUNTIME_DIR=f"/run/user/{os.getuid()}")
env.pop("TMUX", None)
socket = Path(env["XDG_RUNTIME_DIR"]) / unit / "socket"
tm = ["tmux", "-S", str(socket)]
clients = []
child_file = project / "child"
program = project / "fixture-agent"
program.write_text(f"""#!/usr/bin/python3
from pathlib import Path
import subprocess
import time

child = subprocess.Popen(["/usr/bin/sleep", "240"], start_new_session=True)
with Path({str(child_file)!r}).open("x") as marker:
    marker.write(str(child.pid))
time.sleep(240)
""")
program.chmod(0o700)


def attach():
    master, slave = pty.openpty()
    proc = sp.Popen([wrapper, "--agent", agent], cwd=project,
                    stdin=slave, stdout=slave, stderr=slave, env=env)
    os.close(slave)
    clients.append((proc, master))
    for _ in range(60):
        listing = sp.run(tm + ["list-clients", "-F", "#{client_pid}"], capture_output=True, text=True)
        if str(proc.pid) in listing.stdout.splitlines():
            return proc, master
        assert proc.poll() is None, "client exited before attach"
        time.sleep(.1)
    raise TimeoutError("attach")


def field(fmt):
    return sp.check_output(tm + ["display-message", "-p", "-t", "="+name+":", fmt], text=True).strip()


try:
    # Same supervisor as production, with three seconds substituted for 5400.
    code = (
        "import runpy,sys; m=runpy.run_path(sys.argv[1]);"
        "m['AGENTS'][sys.argv[3]]=sys.argv[4]; m['serve'](sys.argv[2],3,sys.argv[3])"
    )
    sp.run(["systemd-run", "--user", "--quiet", "--collect", "--unit="+unit,
            "--property=RuntimeDirectory="+unit, "--property=RuntimeDirectoryMode=0700",
            "--property=KillMode=control-group", "--working-directory="+str(project),
            "/usr/bin/python3", "-c", code, wrapper, name, agent, str(program)],
           check=True, env=env)
    for _ in range(40):
        if socket.exists(): break
        time.sleep(.05)
    first, fd = attach()
    pane = field("#{pane_pid}")
    assert unit+".service" in Path("/proc",pane,"cgroup").read_text(), Path("/proc",pane,"cgroup").read_text()
    for _ in range(30):
        if child_file.exists() and child_file.stat().st_size: break
        time.sleep(.05)
    assert child_file.exists()
    os.close(fd); clients.pop(); first.wait(timeout=4)
    assert field("#{session_attached}") == "0"
    second, fd = attach()
    assert field("#{pane_pid}") == pane
    third, _ = attach(); second.wait(timeout=3)
    time.sleep(4)
    assert field("#{pane_pid}") == pane and field("#{session_attached}")=="1"
    third.terminate(); third.wait(timeout=4)
    for _ in range(150):
        if not socket.exists() and not Path("/proc",pane).exists(): break
        time.sleep(.1)
    assert not socket.exists() and not Path("/proc",pane).exists()
    assert child_file.exists() and not Path("/proc",child_file.read_text()).exists()
    print("PASS: orphaned child reaped, PTY loss, same running PID after reconnect, single attached client, attached sessions survive TTL, detached process and socket expire")
finally:
    for proc, fd in clients:
        os.close(fd)
        if proc.poll() is None: proc.terminate()
    sp.run(["systemctl","--user","stop",unit],env=env,capture_output=True)
    fixture.cleanup()
