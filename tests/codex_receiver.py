#!/usr/bin/env python3
"""Exercise codex-ide-receiver apply/status/rollback on a disposable fake HOME.

Never touches the real extension, the production unit or the real update lock.
Pass a real extension.js path to qualify its spawn site inside the fixture (the
file is only read). One disposable transient user unit with a unique name is
started and stopped to check the status health gate.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import uuid

RECEIVER = Path(__file__).resolve().parents[1] / "bin/codex-ide-receiver"
IDE_ARGS = ["-c", "features.code_mode_host=true", "-c", "features.windows_sandbox_service=true",
            "app-server", "--analytics-default-enabled"]
SNIPPET = (
    'function XYt(e){let t=void 0;if(t)return t;let r=Ii("cliExecutable");if(r&&r.trim().length>0)return r;'
    'let n=j7(),o=process.platform==="win32"?"codex.exe":"codex";return n}'
    'function Z$e(e,t,r){let s=XYt(e);let u={...process.env,...o,PATH:l,RUST_LOG:"warn",'
    'CODEX_INTERNAL_ORIGINATOR_OVERRIDE:tP},c=(0,QU.spawn)(s,r,{stdio:["pipe","pipe","pipe"],env:u});'
    'if(c.pid==null)throw new Error(`Failed to spawn codex mcp process at ${s}`)}'
    'Z$e(this.extensionUri,this.homeProbe,' + json.dumps(IDE_ARGS, separators=(",", ":")) + ')'
)
FAKE_C = r'''
#include <stdio.h>
#include <string.h>
#include <unistd.h>
int main(int argc, char **argv) {
  if (argc == 2 && !strcmp(argv[1], "--version")) { puts("codex-cli 0.180.0-alpha.5.1"); return 0; }
  if (argc > 1 && !strcmp(argv[argc - 2], "--listen")) { sleep(60); return 0; }
  printf("ORIG");
  for (int i = 1; i < argc; i++) printf(" %s", argv[i]);
  putchar('\n');
  return 0;
}
'''


def run(home, *args, check=True, unit="codex-receiver-test-absent.service"):
    env = {"HOME": str(home), "CODEX_IDE_RECEIVER_HOME": str(home), "PATH": os.defpath,
           "CODEX_IDE_RECEIVER_UNIT": unit}
    for key in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"):
        if key in os.environ:
            env[key] = os.environ[key]
    result = subprocess.run([str(RECEIVER), *args], env=env, capture_output=True, text=True, timeout=60)
    if check and result.returncode:
        raise AssertionError(result)
    return result


def make_home(root, source, elf):
    home = root / "home"
    ext_root = home / ".antigravity-ide-server/extensions"
    folder = ext_root / "openai.chatgpt-26.1218.51550-linux-x64"
    (folder / "out").mkdir(parents=True)
    (folder / "bin/linux-x86_64").mkdir(parents=True)
    (ext_root / "extensions.json").write_text(json.dumps([{
        "identifier": {"id": "openai.chatgpt"}, "version": "26.1218.51550",
        "relativeLocation": folder.name}]))
    (folder / "package.json").write_text(json.dumps(
        {"publisher": "openai", "name": "chatgpt", "version": "26.1218.51550"}))
    (folder / "out/extension.js").write_bytes(source)
    binary = folder / "bin/linux-x86_64/codex"
    shutil.copy2(elf, binary)
    bridge = home / ".local/bin/codex-ide-shared"
    bridge.parent.mkdir(parents=True)
    bridge.write_text('#!/bin/sh\necho "SHARED $*"\n')
    bridge.chmod(0o755)
    return home, binary


def spawn(home, binary, args, **env):
    full = {"HOME": str(home), "PATH": os.defpath, **env}
    result = subprocess.run([str(binary), *args], env=full, capture_output=True, text=True, timeout=10)
    return (result.stdout or result.stderr).strip()


def status(home, **kw):
    result = run(home, "status", check=False, **kw)
    return result.returncode, json.loads(result.stdout)


def main():
    source = Path(sys.argv[1]).read_bytes() if len(sys.argv) > 1 else SNIPPET.encode()
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "fake.c").write_text(FAKE_C)
        elf = root / "fake-codex"
        subprocess.run(["cc", "-O0", "-o", str(elf), str(root / "fake.c")], check=True, timeout=60)
        home, binary = make_home(root, source, elf)
        bindir = binary.parent
        orig = binary.with_name("codex.samurai-orig")
        backend = home / ".local/state/codex-ide-bridge/backend"
        inode = binary.stat().st_ino

        code, report = status(home)
        assert code == 1 and report["state"] == "BUNDLED", report
        assert spawn(home, binary, IDE_ARGS) == "ORIG " + " ".join(IDE_ARGS)

        # A blocked backend path must leave the bundled binary untouched (no live shim).
        backend.mkdir(parents=True)
        held = run(home, "apply", check=False)
        assert held.returncode == 2 and "not a symlink" in held.stderr, held
        assert status(home)[1]["state"] == "BUNDLED" and not orig.exists()
        backend.rmdir()

        # An interrupted apply (orig hard link left behind) is recovered by the next apply.
        os.link(binary, orig)
        assert status(home)[1]["state"] == "STALE_ORIG"

        applied = json.loads(run(home, "apply").stdout)
        assert applied["status"] == "ACTIVE", applied
        assert orig.stat().st_ino == inode and binary.stat().st_ino != inode
        assert os.readlink(backend) == str(bindir)

        # Routing: only the exact IDE launch with the default home goes to the shared bridge.
        assert spawn(home, binary, IDE_ARGS) == "SHARED " + " ".join(IDE_ARGS)
        assert spawn(home, binary, IDE_ARGS, CODEX_HOME=str(home / ".codex")).startswith("SHARED")
        assert spawn(home, binary, IDE_ARGS, CODEX_HOME=str(root / "isolated")).startswith("ORIG")
        assert spawn(home, binary, ["--version"]) == "codex-cli 0.180.0-alpha.5.1"
        assert spawn(home, binary, IDE_ARGS[:-1]).startswith("ORIG")
        assert spawn(home, binary, ["app-server", "daemon", "version"]).startswith("ORIG")
        # The unit command (extra --listen) passes through to the original binary.
        unit_cmd = [*IDE_ARGS, "--listen", "unix:///nonexistent"]
        # Through a symlink in another directory and through the backend directory link.
        link = home / ".local/bin/codex"
        link.symlink_to(binary)
        assert spawn(home, link, ["--version"]) == "codex-cli 0.180.0-alpha.5.1"
        assert spawn(home, link, IDE_ARGS).startswith("SHARED")
        assert spawn(home, backend / "codex", ["--version"]) == "codex-cli 0.180.0-alpha.5.1"
        link.unlink()
        flag = home / ".config/codex-ide-bridge/disabled"
        flag.parent.mkdir(parents=True)
        flag.touch()
        assert spawn(home, binary, IDE_ARGS).startswith("ORIG")
        assert status(home)[0] == 1
        flag.unlink()
        (home / ".local/bin/codex-ide-shared").chmod(0o644)
        assert spawn(home, binary, IDE_ARGS).startswith("ORIG")
        code, report = status(home)
        assert code == 1 and report["bridge"] is False, report
        (home / ".local/bin/codex-ide-shared").chmod(0o755)

        # Status health gate: an absent unit is not ok; a unit on the bundled binary is ok.
        code, report = status(home)
        assert code == 1 and report["unit"]["problem"] == "unit not installed", report
        unit = "codex-receiver-test-" + uuid.uuid4().hex[:12] + ".service"
        started = subprocess.run(["systemd-run", "--user", "--quiet", "--collect", "--unit=" + unit,
                                  "--property=Type=exec", "--setenv=HOME=" + str(home),
                                  str(backend / "codex"), *unit_cmd], capture_output=True, text=True)
        if started.returncode == 0:
            try:
                for _ in range(50):
                    code, report = status(home, unit=unit)
                    if report["unit"].get("pid") and report["unit"].get("exe", "").endswith("codex.samurai-orig"):
                        break
                    time.sleep(0.1)
                assert code == 0 and report["ok"], report
            finally:
                subprocess.run(["systemctl", "--user", "stop", unit], check=False)
        else:
            print("SKIP transient unit check:", started.stderr.strip())

        again = json.loads(run(home, "apply").stdout)
        assert again["status"] == "ALREADY_ACTIVE", again

        receipt = Path(applied["receipt"])
        record = json.loads((receipt / "receipt.json").read_text())
        assert record["bundled_inode"] == inode and record["bundled_version"].startswith("codex-cli")

        # Drift: a modified shim must block rollback instead of being overwritten.
        saved = binary.read_bytes()
        binary.write_bytes(saved + b"# drift\n")
        held = run(home, "rollback", str(receipt), check=False)
        assert held.returncode == 2 and "drifted" in held.stderr, held
        binary.write_bytes(saved)

        restored = json.loads(run(home, "rollback", str(receipt)).stdout)
        assert restored["status"] == "RESTORED"
        assert binary.stat().st_ino == inode and not orig.exists()
        assert spawn(home, binary, IDE_ARGS).startswith("ORIG")
        # After rollback the unit path still reaches the bundled binary directly.
        assert spawn(home, backend / "codex", ["--version"]) == "codex-cli 0.180.0-alpha.5.1"

        # A symlink placed by an external updater and foreign files are never replaced.
        binary.rename(root / "kept")
        binary.symlink_to(root / "kept")
        held = run(home, "apply", check=False)
        assert held.returncode == 2 and "MANAGED_LINK" in held.stderr, held
        binary.unlink()
        (root / "kept").rename(binary)

        # An extension whose launch site changed is not qualified.
        js = binary.parents[2] / "out/extension.js"
        js.write_bytes(js.read_bytes().replace(b"app-server", b"app-serverX"))
        held = run(home, "apply", check=False)
        assert held.returncode == 2 and "launch arguments changed" in held.stderr, held
        js.write_bytes(source)

        # The apply lock blocks apply while held.
        lock = home / ".local/state/codex-ide-bridge/apply.lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        holder = subprocess.Popen(["flock", str(lock), "sleep", "5"])
        try:
            time.sleep(0.3)
            held = run(home, "apply", check=False)
            assert held.returncode == 2 and "apply.lock" in held.stderr, held
        finally:
            holder.terminate()
            holder.wait()
    print("PASS shim apply/rollback, ordering, stale recovery, routing via links, health gate, drift, lock")


if __name__ == "__main__":
    main()
