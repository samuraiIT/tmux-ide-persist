"""Offline rejection cases. Never start the production backend."""
from pathlib import Path
import os
import runpy
import socket
import subprocess
from tempfile import TemporaryDirectory

bridge = Path(__file__).resolve().parents[1] / "bin/codex-ide-bridge"
module = runpy.run_path(str(bridge))
with TemporaryDirectory() as tmp:
    root = Path(tmp)
    env = {"HOME": tmp, "CODEX_HOME": str(root / "isolated"), "PATH": os.defpath}
    for args, expected in [
        (["--test-socket", str(root / "socket")], b"unsupported launch arguments"),
        (["app-server", "daemon", "version"], b"unsupported launch arguments"),
        (module["IDE_ARGS"], b"non-default CODEX_HOME"),
    ]:
        result = subprocess.run([bridge, *args], env=env, capture_output=True, timeout=5)
        assert result.returncode and expected in result.stderr and not result.stdout, result
    sock = root / "private.sock"
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(sock))
        server.listen(1)
        for directory_mode, socket_mode in [(0o755, 0o600), (0o700, 0o660)]:
            root.chmod(directory_mode)
            sock.chmod(socket_mode)
            try:
                module["connect_socket"](sock)
            except RuntimeError as error:
                assert "not private" in str(error)
            else:
                raise AssertionError("nonprivate endpoint accepted")
        sock.chmod(0o600)
        with module["connect_socket"](sock) as peer:
            assert peer.getpeername() == str(sock)
print("PASS rejected alternate homes, argument drift, test sockets and nonprivate endpoints")
