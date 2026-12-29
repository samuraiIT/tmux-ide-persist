#!/usr/bin/env python3
"""Check install.sh --codex-ide-bridge link planning, relink and undo with a stub systemctl.

Runs in a disposable HOME; the real user manager is never called.
"""
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

PROJECT = Path(__file__).resolve().parents[1]
STUB = r'''#!/bin/sh
# Minimal systemctl: LoadState/FragmentPath follow the unit link; failures on request.
unit="$HOME/.config/systemd/user/samurai-codex-ide.service"
case "$*" in
  *show-environment*) [ -e "$HOME/no-manager" ] && exit 1; exit 0 ;;
  *daemon-reload*) [ -e "$HOME/fail-reload" ] && exit 1; echo reload >> "$HOME/reloads"; exit 0 ;;
  *"-p LoadState"*) if [ -e "$unit" ]; then echo loaded; else echo not-found; fi ;;
  *"-p DropInPaths"*) [ -e "$HOME/dropin" ] && echo /etc/x.conf || echo "" ;;
  *"-p FragmentPath"*) [ -e "$HOME/bad-fragment" ] && echo /nonexistent || readlink -f "$unit" ;;
esac
'''


def install(home, check=True):
    env = {"HOME": str(home), "PATH": f"{home}/stub:{os.defpath}"}
    result = subprocess.run(["bash", str(PROJECT / "install.sh"), "--codex-ide-bridge"],
                            env=env, capture_output=True, text=True, timeout=30)
    if check and result.returncode:
        raise AssertionError(result)
    return result


with TemporaryDirectory() as tmp:
    home = Path(tmp)
    (home / "stub").mkdir()
    (home / "stub/systemctl").write_text(STUB)
    (home / "stub/systemctl").chmod(0o755)
    unit = home / ".config/systemd/user/samurai-codex-ide.service"
    bridge = home / ".local/bin/codex-ide-shared"

    # An unreachable user manager is reported before any link is planned.
    (home / "no-manager").touch()
    refused = install(home, check=False)
    assert refused.returncode == 1 and "not reachable" in refused.stderr, refused
    assert not unit.exists() and not bridge.exists()
    (home / "no-manager").unlink()

    # A leftover 1.1 link is kept and reported.
    legacy = home / ".local/bin/codex-ide-bridge"
    legacy.parent.mkdir(parents=True)
    legacy.symlink_to(PROJECT / "bin/codex-ide-bridge")
    first = install(home)  # fresh install
    assert "Version 1.1 link" in first.stderr and legacy.is_symlink(), first
    assert os.readlink(unit) == str(PROJECT / "config/samurai-codex-ide.service")
    assert os.readlink(bridge) == str(PROJECT / "bin/codex-ide-bridge")

    # Relink from a previously installed release.
    old = home / ".local/share/codex-ide-bridge/releases/old"
    (old / "config").mkdir(parents=True)
    (old / "bin").mkdir()
    (old / "config/samurai-codex-ide.service").write_text("[Service]\n")
    (old / "bin/codex-ide-bridge").write_text("")
    for link, dest in ((unit, old / "config/samurai-codex-ide.service"), (bridge, old / "bin/codex-ide-bridge")):
        link.unlink()
        link.symlink_to(dest)
    out = install(home).stdout
    assert os.readlink(unit) == str(PROJECT / "config/samurai-codex-ide.service"), out

    # A failed post-check restores the previous release links.
    for link, dest in ((unit, old / "config/samurai-codex-ide.service"), (bridge, old / "bin/codex-ide-bridge")):
        link.unlink()
        link.symlink_to(dest)
    (home / "bad-fragment").touch()
    failed = install(home, check=False)
    assert failed.returncode == 1 and "unit fragment path" in failed.stderr, failed
    assert os.readlink(unit) == str(old / "config/samurai-codex-ide.service")
    assert os.readlink(bridge) == str(old / "bin/codex-ide-bridge")
    (home / "bad-fragment").unlink()

    # Foreign links, plain files and drop-ins are refused before any change.
    unit.unlink()
    unit.symlink_to("/etc/foreign.service")
    refused = install(home, check=False)
    assert refused.returncode == 1 and "Unexpected unit link" in refused.stderr, refused
    assert os.readlink(unit) == "/etc/foreign.service"
    unit.unlink()
    unit.symlink_to(old / "config/samurai-codex-ide.service")
    (home / "dropin").touch()
    refused = install(home, check=False)
    assert refused.returncode == 1 and "Drop-ins" in refused.stderr, refused
    assert os.readlink(unit) == str(old / "config/samurai-codex-ide.service")
print("PASS install.sh manager check, 1.1 link notice, fresh install, release relink, undo on failed check, foreign and drop-in refusal")
