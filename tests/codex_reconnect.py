#!/usr/bin/env python3
"""Exercise real Codex app-server reconnect with a loopback Responses fixture."""

import argparse
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
import tempfile
from threading import Event, Thread
import time


@contextmanager
def process(args, env, cwd):
    proc = subprocess.Popen(
        args, env=env, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True,
    )
    try:
        yield proc
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            stream.close()


class Rpc:
    def __init__(self, proc):
        self.proc = proc
        self.messages = Queue()
        self.request_id = 0
        Thread(target=self.read, daemon=True).start()
        self.call("initialize", {
            "clientInfo": {"name": "codex_vscode", "version": "1.0.0"},
            "capabilities": {"experimentalApi": True},
        })
        self.send({"method": "initialized"})

    def read(self):
        try:
            for line in self.proc.stdout:
                self.messages.put(json.loads(line))
        finally:
            self.messages.put(None)

    def send(self, message):
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()

    def receive(self, predicate, timeout=20):
        end = time.monotonic() + timeout
        while (remaining := end - time.monotonic()) > 0:
            try:
                message = self.messages.get(timeout=remaining)
            except Empty:
                break
            if message is None:
                raise RuntimeError(f"RPC connection closed (exit={self.proc.poll()})")
            if predicate(message):
                return message
        raise TimeoutError("expected JSON-RPC event did not arrive")

    def call(self, method, params, allow_error=False):
        self.request_id += 1
        request_id = self.request_id
        self.send({"id": request_id, "method": method, "params": params})
        response = self.receive(lambda message: message.get("id") == request_id)
        if "error" in response:
            if allow_error:
                return response["error"]
            raise RuntimeError(f"{method}: {response['error']}")
        return response["result"]


def fixture(started, finish, other_started, other_finish):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            if self.path != "/v1/responses":
                self.send_error(404)
                return
            request = self.rfile.read(int(self.headers["Content-Length"]))
            keep_running = b"keep the other thread active" in request
            running = other_started if keep_running else started
            finish_turn = other_finish if keep_running else finish
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.event("response.created", response={"id": "resp_fixture"})
            running.set()
            if finish_turn.wait(timeout=30):
                self.event("response.output_item.done", item={
                    "id": "msg_fixture", "type": "message", "role": "assistant",
                    "status": "completed", "content": [
                        {"type": "output_text", "text": "fixture complete", "annotations": []},
                    ],
                }, output_index=0)
                self.event("response.completed", response={
                    "id": "resp_fixture", "usage": {
                        "input_tokens": 1, "output_tokens": 1, "total_tokens": 2,
                    },
                })

        def event(self, kind, **data):
            self.wfile.write(("data: " + json.dumps({"type": kind, **data}) + "\n\n").encode())
            self.wfile.flush()

    return ThreadingHTTPServer(("127.0.0.1", 0), Handler)


def wait_for_socket(socket, server):
    deadline = time.monotonic() + 10
    while not socket.is_socket():
        if server.poll() is not None:
            raise RuntimeError(server.stderr.read().strip())
        if time.monotonic() >= deadline:
            raise TimeoutError("native app-server socket not created")
        time.sleep(0.05)


def run(binary):
    with tempfile.TemporaryDirectory(prefix="codex-reconnect-") as scratch, ExitStack() as stack:
        root = Path(scratch)
        state = root / "state"
        state.mkdir(mode=0o700)
        started, finish = Event(), Event()
        other_started, other_finish = Event(), Event()
        http = stack.enter_context(fixture(started, finish, other_started, other_finish))
        Thread(target=http.serve_forever, daemon=True).start()
        stack.callback(http.shutdown)
        config = (
            'model = "fixture"\n'
            'model_provider = "fixture"\n'
            'thread_unload_delay_secs = 0\n'
            'check_for_update_on_startup = false\n'
            '[analytics]\nenabled = false\n'
            '[model_providers.fixture]\nname = "Fixture"\nwire_api = "responses"\n'
            f'base_url = "http://127.0.0.1:{http.server_port}/v1"\n'
        )
        (state / "config.toml").write_text(config)
        env = {"PATH": os.defpath, "HOME": scratch, "CODEX_HOME": str(state)}
        endpoint = root / "app.sock"
        server = stack.enter_context(process(
            [binary, "app-server", "--listen", f"unix://{endpoint}"], env, root,
        ))
        wait_for_socket(endpoint, server)
        discovery = root / "codex-discovery"
        report = json.dumps({"status": "running", "socketPath": str(endpoint)})
        discovery.write_text(
            '#!/usr/bin/python3\nimport sys\n'
            'assert sys.argv[1:] == ["app-server", "daemon", "version"]\n'
            f'print({report!r})\n'
        )
        discovery.chmod(0o700)
        env["CODEX_IDE_BRIDGE_CODEX"] = str(discovery)
        adapter = Path(__file__).resolve().parents[1] / "bin/codex-ide-bridge"
        proxy = [str(adapter), "app-server"]

        other = Rpc(stack.enter_context(process(proxy, env, root)))
        other_id = other.call("thread/start", {"cwd": scratch})["thread"]["id"]
        other_turn = other.call("turn/start", {
            "threadId": other_id,
            "input": [{"type": "text", "text": "keep the other thread active", "text_elements": []}],
        })["turn"]["id"]
        assert other_started.wait(timeout=20), "the second turn never became active"

        with process(proxy, env, root) as first:
            rpc = Rpc(first)
            thread = rpc.call("thread/start", {"cwd": scratch})["thread"]
            thread_id = thread["id"]
            params = {"threadId": thread_id, "excludeTurns": True}
            rpc.call("turn/start", {
                "threadId": thread_id, "input": [{"type": "text", "text": "test", "text_elements": []}],
            })
            assert started.wait(timeout=20), "the local Responses fixture did not receive the turn"
            with process([binary, "app-server"], env, root) as separate:
                error = Rpc(separate).call("thread/resume", params, allow_error=True)
                assert "active writer" in error.get("message", ""), error
            print("PASS independent backend reproduces the writer conflict", flush=True)

        with process(proxy, env, root) as second:
            rpc = Rpc(second)
            resumed = rpc.call("thread/resume", params)["thread"]
            assert resumed["id"] == thread_id
            assert resumed["status"]["type"] == "active", resumed["status"]
            finish.set()
            completed = rpc.receive(lambda message: message.get("method") == "turn/completed")
            assert completed["params"]["turn"]["status"] == "completed", completed
            print("PASS new client rejoined the same active thread after transport loss", flush=True)

        with process([binary, "app-server"], env, root) as separate:
            rpc = Rpc(separate)
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                result = rpc.call("thread/resume", params, allow_error=True)
                if "thread" in result:
                    assert result["thread"]["id"] == thread_id
                    break
                assert "active writer" in result.get("message", ""), result
                time.sleep(0.2)
            else:
                raise TimeoutError("idle writer retained after all subscribers disconnected")
            state = other.call("thread/read", {"threadId": other_id})["thread"]["status"]
            assert state["type"] == "active", state
            print("PASS idle writer released while a different turn stayed active", flush=True)
        other_finish.set()
        completed = other.receive(
            lambda message: message.get("method") == "turn/completed"
            and message["params"]["threadId"] == other_id,
        )
        assert completed["params"]["turn"]["id"] == other_turn, completed
        assert completed["params"]["turn"]["status"] == "completed", completed


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("codex", type=lambda value: str(Path(value).resolve(strict=True)))
    args = parser.parse_args()
    run(args.codex)
