"""Smoke-test the package in a user namespace or a disposable Docker Compose project."""
import argparse
import base64
import http.client
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import time
from contextlib import contextmanager

ROOT = Path(__file__).resolve().parents[1]
NAME = "Fixture [0100000000010000][v0].nsp"
DATA = bytes(range(256)) * 300


@contextmanager
def sandbox(package, work, port):
    # Mirror the runtime layout using the host's Debian libraries, without
    # exposing host configuration, home, sockets or a writable root filesystem.
    args = ["bwrap", "--unshare-user", "--uid", "10001", "--gid", "10001",
            "--unshare-pid", "--die-with-parent", "--cap-drop", "ALL",
            "--ro-bind", "/usr", "/usr", "--symlink", "usr/lib", "/lib",
            "--symlink", "usr/lib64", "/lib64", "--proc", "/proc", "--dev", "/dev",
            "--tmpfs", "/tmp", "--dir", "/app",
            "--bind", str(work / "data"), "/app/data",
            "--bind", str(work / "config"), "/app/config",
            "--ro-bind", str(work / "library"), "/games",
            "--ro-bind", str(package / "ownfoil"), "/ownfoil",
            "--remount-ro", "/", "--chdir", "/app",
            "--", "/ownfoil", "--bind", f"127.0.0.1:{port}", "-l", "/games"]
    proc = subprocess.Popen(args, env={"PATH": "/usr/bin", "OWNFOIL_DISCOVERY": "false"})
    try:
        yield proc
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)


@contextmanager
def compose(package, work, port):
    # Use the same random project name for both launches to test persistence.
    env = {k: v for k, v in os.environ.items() if not k.startswith("COMPOSE_")}
    env.update(OWNFOIL_PORT=str(port), OWNFOIL_LIBRARY=str(work / "library"))
    def run(*args):
        subprocess.run(["docker", "compose", "--env-file", "/dev/null", "-f",
                        str(package / "compose.yaml"), "-p", work.name, *args],
                       cwd=package, env=env, check=True)
    @contextmanager
    def launch():
        run("up", "--build", "--wait", "--wait-timeout", "120")
        try:
            yield None
        finally:
            run("stop")
    try:
        yield launch
    finally:
        run("down", "--volumes", "--rmi", "local")


def exercise(launch, port):
    password = secrets.token_hex(16)
    token = base64.b64encode(f"operator:{password}".encode()).decode()
    auth = {"Authorization": "Basic " + token}

    def request(path, status=200, headers=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            conn.request("GET" if body is None else "POST", path, body, headers or {})
            response = conn.getresponse()
            raw = response.read()
            assert response.status == status, (path, response.status)
            return raw
        finally:
            conn.close()

    for boot in range(2):
        with launch() as proc:
            for _ in range(200):
                if proc is not None and proc.poll() is not None:
                    raise RuntimeError(f"server exited with {proc.returncode}")
                try:
                    request("/health")
                    break
                except (ConnectionRefusedError, ConnectionResetError, http.client.RemoteDisconnected):
                    time.sleep(.05)
            else:
                raise TimeoutError("health check")
            request("/api/catalog", 401)
            if boot == 0:
                body = json.dumps(dict(user="operator", password=password, admin_access=True))
                assert json.loads(request("/api/user/signup", headers={"Content-Type": "application/json"},
                                          body=body))["success"]
            entry, = json.loads(request("/api/catalog", headers=auth))["entries"]
            assert entry["name"] == NAME
            url = "/api/get_game/" + entry["id"]
            assert request(url, 206, {**auth, "Range": "bytes=4-42"}) == DATA[4:43]
            assert request(url, headers=auth) == DATA


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--package", type=Path, default=ROOT)
    parser.add_argument("--docker", action="store_true")
    args = parser.parse_args()
    package = args.package.resolve()
    with tempfile.TemporaryDirectory(prefix="ownfoiltest-") as tmp:
        work = Path(tmp)
        for folder in ("config", "data", "library"):
            (work / folder).mkdir()
        (work / "library" / NAME).write_bytes(DATA)
        (work / "library").chmod(0o755)
        (work / "library" / NAME).chmod(0o644)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        if args.docker:
            with compose(package, work, port) as launch:
                exercise(launch, port)
        else:
            exercise(lambda: sandbox(package, work, port), port)
    print("Container smoke passed", "Docker Compose" if args.docker else "Bubblewrap")
